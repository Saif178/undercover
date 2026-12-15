"""The UnderCover claims API."""

import json
import os
import re
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import httpx
from fastapi import BackgroundTasks, FastAPI, HTTPException
from pydantic import BaseModel, Field, field_validator

from agent.main import CLAIM_PROMPT, QUEUE_PROMPT
from backend.database import create_database
from backend.payout import Benefit, Line, work_out_payout

ROOT = Path(__file__).resolve().parent.parent
DB = create_database()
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


def seed(reset: bool = True) -> None:
    """Load operational data and optionally reset the claim queue and runs."""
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
    DB.execute(
        "CREATE TABLE IF NOT EXISTS claims (id TEXT PRIMARY KEY, payload TEXT NOT NULL)"
    )
    DB.execute(
        "CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, payload TEXT NOT NULL, "
        "created_at TEXT NOT NULL)"
    )
    if reset:
        RUNS.clear()
        DB.execute("DELETE FROM claims")
        DB.execute("DELETE FROM runs")
    for claim in CLAIMS.values():
        existing = DB.execute(
            "SELECT payload FROM claims WHERE id = ?", (claim["claim_id"],)
        ).fetchone()
        if existing is not None:
            continue
        seeded_claim = {
            **claim,
            "status": "waiting",
            "decision": None,
            "activity": ["Claim received and ready for review."],
            "signed_off": False,
            "paid_amount": None,
            "attempts": 0,
        }
        DB.execute(
            "INSERT INTO claims VALUES (?, ?)",
            (claim["claim_id"], json.dumps(seeded_claim)),
        )
    DB.commit()


def save_run(run: dict) -> None:
    """Persist a changed run record."""
    with DB_LOCK:
        DB.execute(
            "INSERT INTO runs (id, payload, created_at) VALUES (?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET payload = excluded.payload",
            (run["run_id"], json.dumps(run), run["created_at"]),
        )
        DB.commit()
        RUNS[run["run_id"]] = run


def get_run(run_id: str) -> dict | None:
    """Load a run from persistent storage, even after a backend restart."""
    row = DB.execute("SELECT payload FROM runs WHERE id = ?", (run_id,)).fetchone()
    return json.loads(row["payload"]) if row else None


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
        claim.setdefault("thread_id", str(uuid.uuid4()))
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


class PayoutRequest(BaseModel):
    policy_id: str
    benefit: Benefit
    lines: list[Line]
    paid_by_others: float = Field(ge=0)


class RunItem(BaseModel):
    claim_id: str
    description: str


class RunPlan(BaseModel):
    items: list[RunItem]


class RunItemUpdate(BaseModel):
    status: Literal["to_do", "in_progress", "done", "handler"]


app = FastAPI(title="UnderCover")
seed(reset=False)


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


@app.post("/api/payout", operation_id="calculate_payout")
def calculate_payout(request: PayoutRequest) -> dict:
    """Calculate an approved claim payout under company rules."""
    if request.policy_id not in POLICIES:
        raise HTTPException(404, "Policy not found")
    return dict(
        work_out_payout(
            POLICIES[request.policy_id],
            request.benefit,
            request.lines,
            request.paid_by_others,
            COMPANY["payout_approval_limit"],
        )
    )


@app.post("/api/claims/{claim_id}/start", operation_id="start_claim")
def start_claim(claim_id: str) -> dict:
    """Move a waiting claim into agent review."""
    return begin_review(claim_id)


@app.post("/api/claims/{claim_id}/work", operation_id="work_claim")
def work_claim(claim_id: str, background_tasks: BackgroundTasks) -> dict:
    """Start an agent run for a waiting claim."""
    begin_review(claim_id)
    background_tasks.add_task(notify_agent_work, claim_id)
    return {"status": "queued"}


def run_agent(claim_id: str) -> None:
    """Run the claim agent after the API response is sent."""
    notify_agent_work(claim_id)


def notify_agent_work(claim_id: str) -> None:
    """Ask the separate agent service to start a claim thread."""
    url = os.getenv("UNDERCOVER_AGENT", "http://127.0.0.1:8002")
    try:
        httpx.post(
            f"{url.rstrip('/')}/claims/{claim_id}/run", timeout=2
        ).raise_for_status()
    except httpx.HTTPError:
        return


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
        if claim["decision"] is not None:
            if claim["decision"] == decision.model_dump():
                return claim
            raise HTTPException(409, "A different decision is already recorded")
        if claim["status"] != "in_progress":
            raise HTTPException(409, "Claim is not in progress")
        if decision.decision != "approve" and decision.payout != 0:
            raise HTTPException(422, "Only approved claims can have a payout")
        claim["decision"] = decision.model_dump()
        claim["status"] = (
            "waiting_for_signoff"
            if decision.decision == "approve"
            and decision.payout > COMPANY["payout_approval_limit"]
            else "in_progress"
            if decision.decision == "approve"
            else "decided"
        )
        claim["activity"].append(f"Decision recorded: {decision.decision}.")
        save(claim)
        return claim


@app.post("/api/claims/{claim_id}/signoff", operation_id="sign_off_claim")
def sign_off(claim_id: str, entry: SignOff, background_tasks: BackgroundTasks) -> dict:
    """Record handler sign-off for an approved claim."""
    with CLAIM_LOCK:
        claim = get_claim(claim_id)
        if claim.get("signed_off"):
            return claim
        if claim["status"] != "waiting_for_signoff":
            raise HTTPException(409, "Claim does not need sign-off")
        claim["signed_off"] = True
        claim["signed_off_by"] = entry.handler
        claim["signed_off_at"] = datetime.now(UTC).isoformat()
        claim["status"] = "in_progress"
        claim["activity"].append(f"Signed off by {entry.handler}.")
        save(claim)
        background_tasks.add_task(notify_agent_resume, claim_id, entry.handler)
        return claim


def notify_agent_resume(claim_id: str, handler: str) -> None:
    """Ask the separate agent service to resume a saved claim thread."""
    url = os.getenv("UNDERCOVER_AGENT", "http://127.0.0.1:8002")
    try:
        httpx.post(
            f"{url.rstrip('/')}/claims/{claim_id}/resume",
            json={"handler": handler},
            timeout=2,
        ).raise_for_status()
    except httpx.HTTPError:
        return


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
            if claim["paid_amount"] == amount.amount:
                return claim
            raise HTTPException(409, "Claim has already been paid")
        claim["paid_amount"] = amount.amount
        claim["paid_at"] = datetime.now(UTC).isoformat()
        claim["paid_by"] = claim.get("signed_off_by")
        claim["status"] = "decided"
        claim["activity"].append(f"Payment recorded: ${amount.amount:,.2f}.")
        save(claim)
        return claim


@app.get("/api/runs/current", operation_id="get_current_run")
def current_run() -> dict | None:
    """Read the latest agent run and its to-do list."""
    row = DB.execute(
        "SELECT payload FROM runs ORDER BY created_at DESC LIMIT 1"
    ).fetchone()
    return json.loads(row["payload"]) if row else None


@app.post("/api/runs", operation_id="create_run")
def create_run(plan: RunPlan) -> dict:
    """Create a run with an ordered list of claim tasks."""
    run_id = str(uuid.uuid4())
    RUNS[run_id] = {
        "run_id": run_id,
        "created_at": datetime.now(UTC).isoformat(),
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
    run = RUNS.get(run_id) or get_run(run_id)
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
    run = RUNS.get(run_id) or get_run(run_id)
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
        claim["thread_id"] = str(uuid.uuid4())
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
