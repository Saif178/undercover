"""The UnderCover claims API."""

import json
import re
import sqlite3
import threading
import uuid
from pathlib import Path
from typing import Literal

from fastapi import BackgroundTasks, FastAPI, HTTPException
from pydantic import BaseModel, Field, field_validator

from agent.main import SYSTEM_PROMPT
from agent.main import run as run_claim_agent

ROOT = Path(__file__).resolve().parent.parent
DB = sqlite3.connect(":memory:", check_same_thread=False)
DB.row_factory = sqlite3.Row
CLAIM_LOCK = threading.Lock()
CLAIMS: dict[str, dict] = {}
POLICIES: dict[str, dict] = {}
CUSTOMERS: dict[str, dict] = {}
PLANS: dict[str, dict] = {}
COMPANY: dict = {}
WORDING = [""]
MIN_REASON_SENTENCES = 2
MAX_REASON_SENTENCES = 3


def seed() -> None:
    """Load operational seed data into the pilot database."""
    for name, target in (
        ("claims", CLAIMS),
        ("policies", POLICIES),
        ("customers", CUSTOMERS),
        ("plans", PLANS),
    ):
        target.clear()
        rows = json.loads((ROOT / "data" / f"{name}.json").read_text(encoding="utf-8"))
        if isinstance(rows, dict):
            rows = rows["plans"]
        key = {
            "claims": "claim_id",
            "policies": "policy_id",
            "customers": "customer_id",
            "plans": "plan",
        }[name]
        target.update({row[key]: row for row in rows})
    COMPANY.clear()
    COMPANY.update(
        json.loads((ROOT / "data" / "company.json").read_text(encoding="utf-8"))
    )
    WORDING[0] = (ROOT / "data" / "policy_wording.md").read_text(encoding="utf-8")
    DB.execute(
        "CREATE TABLE IF NOT EXISTS claims (id TEXT PRIMARY KEY, payload TEXT NOT NULL)"
    )
    DB.execute("DELETE FROM claims")
    for claim in CLAIMS.values():
        claim.update(
            status="waiting",
            decision=None,
            activity=["Claim received and ready for review."],
            signed_off=False,
            paid_amount=None,
        )
        DB.execute(
            "INSERT INTO claims VALUES (?, ?)", (claim["claim_id"], json.dumps(claim))
        )
    DB.commit()


def save(claim: dict) -> None:
    """Persist a changed claim record."""
    DB.execute(
        "UPDATE claims SET payload = ? WHERE id = ?",
        (json.dumps(claim), claim["claim_id"]),
    )
    DB.commit()


def get_claim(claim_id: str) -> dict:
    """Return a claim or raise a not-found error."""
    row = DB.execute("SELECT payload FROM claims WHERE id = ?", (claim_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "Claim not found")
    return json.loads(row["payload"])


def begin_review(claim_id: str) -> dict:
    """Atomically move a waiting claim into agent review."""
    with CLAIM_LOCK:
        claim = get_claim(claim_id)
        if claim["status"] != "waiting":
            raise HTTPException(409, "Claim is not waiting")
        claim["status"] = "in_progress"
        claim["activity"].append("Agent review started.")
        save(claim)
        return claim


class Decision(BaseModel):
    decision: Literal["approve", "decline", "refer"]
    payout: float = Field(ge=0)
    reason: str = Field(min_length=1)

    @field_validator("reason")
    @classmethod
    def explain_in_two_or_three_sentences(cls, value: str) -> str:
        """Require a concise decision explanation."""
        if (
            not MIN_REASON_SENTENCES
            <= len([part for part in re.split(r"(?<=[.!?])\s+", value.strip()) if part])
            <= MAX_REASON_SENTENCES
        ):
            raise ValueError("Reason must contain two or three sentences")
        if re.search(r"section\s+\d+", value, re.IGNORECASE) is None:
            raise ValueError("Reason must cite a policy section")
        return value


class Progress(BaseModel):
    message: str = Field(min_length=1)


class Amount(BaseModel):
    amount: float = Field(ge=0)


class SignOff(BaseModel):
    handler: str = Field(min_length=1)


app = FastAPI(title="UnderCover")
seed()


@app.get("/api/health", operation_id="health")
def health() -> dict[str, str]:
    """Check that the backend is running."""
    return {"status": "ok"}


@app.get("/api/claims", operation_id="list_claims")
def list_claims() -> list[dict]:
    """List claims in queue order."""
    return [
        json.loads(row[0])
        for row in DB.execute("SELECT payload FROM claims ORDER BY id")
    ]


@app.get("/api/claims/{claim_id}", operation_id="get_claim_detail")
def claim_detail(claim_id: str) -> dict:
    """Read the claim and its policy context."""
    claim = get_claim(claim_id)
    policy = POLICIES[claim["policy_id"]]
    return {
        **claim,
        "policy": policy,
        "customer": CUSTOMERS[claim["customer_id"]],
        "plan": PLANS[policy["plan"]],
        "policy_wording": WORDING[0],
    }


@app.get("/api/instructions", operation_id="get_instructions")
def instructions() -> dict[str, str]:
    """Read the agent instructions."""
    return {"instructions": SYSTEM_PROMPT}


@app.post("/api/claims/{claim_id}/start", operation_id="start_claim")
def start_claim(claim_id: str) -> dict:
    """Move a waiting claim into agent review."""
    return begin_review(claim_id)


@app.post("/api/claims/{claim_id}/work", operation_id="work_claim")
def work_claim(claim_id: str, background_tasks: BackgroundTasks) -> dict:
    """Start an agent run for a waiting claim."""
    begin_review(claim_id)
    background_tasks.add_task(run_agent, claim_id)
    return {"status": "queued"}


def run_agent(claim_id: str) -> None:
    """Run the claim agent after the API response is sent."""
    run_claim_agent(claim_id, str(uuid.uuid4()), already_started=True)


@app.post("/api/claims/{claim_id}/progress", operation_id="record_progress")
def record_progress(claim_id: str, entry: Progress) -> dict:
    """Record an agent activity step."""
    claim = get_claim(claim_id)
    if claim["status"] != "in_progress":
        raise HTTPException(409, "Claim is not in progress")
    claim["activity"].append(entry.message)
    save(claim)
    return claim


@app.post("/api/claims/{claim_id}/decision", operation_id="record_decision")
def record_decision(claim_id: str, decision: Decision) -> dict:
    """Record a final claim decision."""
    claim = get_claim(claim_id)
    if claim["status"] != "in_progress":
        raise HTTPException(409, "Claim is not in progress")
    if decision.decision != "approve" and decision.payout != 0:
        raise HTTPException(422, "Only approved claims can have a payout")
    claim["decision"] = decision.model_dump()
    claim["status"] = (
        "waiting_for_signoff"
        if decision.decision == "approve"
        and decision.payout > COMPANY["payout_approval_limit"]
        else "decided"
    )
    claim["activity"].append(f"Decision recorded: {decision.decision}.")
    save(claim)
    return claim


@app.post("/api/claims/{claim_id}/signoff", operation_id="sign_off_claim")
def sign_off(claim_id: str, entry: SignOff) -> dict:
    """Record handler sign-off for an approved claim."""
    claim = get_claim(claim_id)
    if claim["status"] != "waiting_for_signoff":
        raise HTTPException(409, "Claim does not need sign-off")
    claim["signed_off"] = True
    claim["signed_off_by"] = entry.handler
    claim["status"] = "decided"
    claim["activity"].append(f"Signed off by {entry.handler}.")
    save(claim)
    return claim


@app.post("/api/claims/{claim_id}/pay", operation_id="pay_claim")
def pay_claim(claim_id: str, amount: Amount) -> dict:
    """Record a claim payment after eligibility checks."""
    claim = get_claim(claim_id)
    decision = claim["decision"]
    if not decision or decision["decision"] != "approve":
        raise HTTPException(409, "Only approved claims can be paid")
    if (
        decision["payout"] > COMPANY["payout_approval_limit"]
        and not claim["signed_off"]
    ):
        raise HTTPException(409, "Handler sign-off is required")
    if amount.amount > decision["payout"]:
        raise HTTPException(422, "Payment exceeds approved payout")
    if claim["paid_amount"] is not None:
        raise HTTPException(409, "Claim has already been paid")
    claim["paid_amount"] = amount.amount
    claim["activity"].append(f"Payment recorded: ${amount.amount:,.2f}.")
    save(claim)
    return claim
