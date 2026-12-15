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

from agent.main import CLAIM_PROMPT, QUEUE_PROMPT
from agent.main import run as run_claim_agent

ROOT = Path(__file__).resolve().parent.parent
DB = sqlite3.connect(":memory:", check_same_thread=False)
DB.row_factory = sqlite3.Row
DB_LOCK = threading.RLock()
CLAIM_LOCK = threading.RLock()
CLAIMS: dict[str, dict] = {}
POLICIES: dict[str, dict] = {}
CUSTOMERS: dict[str, dict] = {}
PLANS: dict[str, dict] = {}
COMPANY: dict = {}
WORDING = [""]
MANUAL = [""]
RUNS: dict[str, dict] = {}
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
    MANUAL[0] = (ROOT / "data" / "claims_manual.md").read_text(encoding="utf-8")
    RUNS.clear()
    DB.execute(
        "CREATE TABLE IF NOT EXISTS claims (id TEXT PRIMARY KEY, payload TEXT NOT NULL)"
    )
    DB.execute(
        "CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, payload TEXT NOT NULL)"
    )
    DB.execute("DELETE FROM claims")
    DB.execute("DELETE FROM runs")
    for claim in CLAIMS.values():
        claim.update(
            status="waiting",
            decision=None,
            activity=["Claim received and ready for review."],
            signed_off=False,
            paid_amount=None,
            attempts=0,
        )
        DB.execute(
            "INSERT INTO claims VALUES (?, ?)", (claim["claim_id"], json.dumps(claim))
        )
    DB.commit()


def save_run(run: dict) -> None:
    """Persist a changed run record."""
    with DB_LOCK:
        DB.execute(
            "INSERT INTO runs VALUES (?, ?) "
            "ON CONFLICT(id) DO UPDATE SET payload = excluded.payload",
            (run["run_id"], json.dumps(run)),
        )
        DB.commit()


def save(claim: dict) -> None:
    """Persist a changed claim record."""
    with DB_LOCK:
        DB.execute(
            "UPDATE claims SET payload = ? WHERE id = ?",
            (json.dumps(claim), claim["claim_id"]),
        )
        DB.commit()


def get_claim(claim_id: str) -> dict:
    """Return a claim or raise a not-found error."""
    with DB_LOCK:
        row = DB.execute(
            "SELECT payload FROM claims WHERE id = ?", (claim_id,)
        ).fetchone()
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


class RunItem(BaseModel):
    claim_id: str
    description: str


class RunPlan(BaseModel):
    items: list[RunItem]


class RunItemUpdate(BaseModel):
    status: Literal["to_do", "in_progress", "done", "handler"]


app = FastAPI(title="UnderCover")
seed()


@app.get("/api/health", operation_id="health")
def health() -> dict[str, str]:
    """Check that the backend is running."""
    return {"status": "ok"}


@app.get("/api/claims", operation_id="list_claims")
def list_claims() -> list[dict]:
    """List claims in queue order."""
    with DB_LOCK:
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
    """Read the queue and claim worker instructions."""
    return {
        "queue_instructions": QUEUE_PROMPT,
        "claim_instructions": CLAIM_PROMPT,
    }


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
    with CLAIM_LOCK:
        claim = get_claim(claim_id)
        if claim["status"] != "in_progress":
            raise HTTPException(409, "Claim is not in progress")
        claim["activity"].append(entry.message)
        save(claim)
        return claim


@app.post("/api/claims/{claim_id}/decision", operation_id="record_decision")
def record_decision(claim_id: str, decision: Decision) -> dict:
    """Record a final claim decision."""
    with CLAIM_LOCK:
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
    with CLAIM_LOCK:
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
    with CLAIM_LOCK:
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


@app.get("/api/runs/current", operation_id="get_current_run")
def current_run() -> dict | None:
    """Read the latest agent run and its to-do list."""
    row = DB.execute("SELECT payload FROM runs ORDER BY rowid DESC LIMIT 1").fetchone()
    return json.loads(row["payload"]) if row else None


@app.post("/api/runs", operation_id="create_run")
def create_run(plan: RunPlan) -> dict:
    """Create a run with an ordered list of claim tasks."""
    run_id = str(uuid.uuid4())
    RUNS[run_id] = {
        "run_id": run_id,
        "status": "in_progress",
        "items": [
            {
                "claim_id": item.claim_id,
                "description": item.description,
                "status": "to_do",
            }
            for item in plan.items
        ],
        "summary": "",
    }
    save_run(RUNS[run_id])
    return RUNS[run_id]


@app.post("/api/runs/{run_id}/items/{claim_id}", operation_id="update_run_item")
def update_run_item(run_id: str, claim_id: str, update: RunItemUpdate) -> dict:
    """Update the status of one claim task in a run."""
    run = RUNS.get(run_id)
    if run is None:
        raise HTTPException(404, "Run not found")
    item = next((item for item in run["items"] if item["claim_id"] == claim_id), None)
    if item is None:
        raise HTTPException(404, "Run item not found")
    item["status"] = update.status
    save_run(run)
    return run


@app.post("/api/runs/{run_id}/complete", operation_id="complete_run")
def complete_run(run_id: str, summary: Progress) -> dict:
    """Mark a run complete with its short handler summary."""
    run = RUNS.get(run_id)
    if run is None:
        raise HTTPException(404, "Run not found")
    run["status"] = "complete"
    run["summary"] = summary.message
    save_run(run)
    return run


@app.get("/api/references/{source}", operation_id="search_reference")
def search_reference(source: Literal["policy", "manual"], query: str) -> dict:
    """Find relevant sections in the policy wording or claims manual."""
    document = WORDING[0] if source == "policy" else MANUAL[0]
    sections = re.split(r"(?=^## )", document, flags=re.MULTILINE)
    matches = [section for section in sections if query.lower() in section.lower()]
    return {"sections": [section.splitlines()[0].lstrip("# ") for section in matches]}


@app.get("/api/references/{source}/section", operation_id="read_reference_section")
def read_reference_section(source: Literal["policy", "manual"], section: str) -> dict:
    """Read one named section from the policy wording or claims manual."""
    document = WORDING[0] if source == "policy" else MANUAL[0]
    sections = re.split(r"(?=^## )", document, flags=re.MULTILINE)
    match = next((part for part in sections if part.startswith(f"## {section}")), None)
    if match is None:
        raise HTTPException(404, "Section not found")
    return {"source": source, "section": section, "content": match}


@app.post("/api/claims/{claim_id}/evidence", operation_id="record_evidence")
def record_evidence(claim_id: str, evidence: Progress) -> dict:
    """Record a policy or manual section read during claim review."""
    with CLAIM_LOCK:
        claim = get_claim(claim_id)
        if claim["status"] != "in_progress":
            raise HTTPException(409, "Claim is not in progress")
        claim.setdefault("evidence_read", []).append(evidence.message)
        claim["activity"].append(evidence.message)
        save(claim)
        return claim


class RetryAttempt(BaseModel):
    attempt: int = Field(ge=1, le=2)


@app.post("/api/claims/{claim_id}/retry", operation_id="retry_claim")
def retry_claim(claim_id: str, retry: RetryAttempt) -> dict:
    """Return an undecided failed claim for retry or handler review."""
    with CLAIM_LOCK:
        claim = get_claim(claim_id)
        if claim["decision"] is not None:
            raise HTTPException(409, "A decided claim cannot be retried")
        claim["attempts"] = retry.attempt
        claim["status"] = "in_progress" if retry.attempt == 1 else "waiting"
        claim["activity"].append(
            "Review will be retried."
            if retry.attempt == 1
            else "Two attempts failed; handler review is needed."
        )
        save(claim)
        return claim


@app.post("/api/runs/{run_id}/items", operation_id="add_run_item")
def add_run_item(run_id: str, item: RunItem) -> dict:
    """Add a missed waiting claim to an active run plan."""
    run = RUNS.get(run_id)
    if run is None:
        raise HTTPException(404, "Run not found")
    if any(existing["claim_id"] == item.claim_id for existing in run["items"]):
        return run
    run["items"].append({**item.model_dump(), "status": "to_do"})
    save_run(run)
    return run
