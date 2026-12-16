"""The UnderCover claims API."""

import json
import os
import re
import threading
import uuid
from datetime import UTC, datetime
from http import HTTPStatus
from pathlib import Path
from typing import Annotated, Literal

import httpx
from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field, field_validator

from agent.main import CLAIM_PROMPT
from backend.auth import verify_supabase_token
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
    DB.execute(
        "CREATE TABLE IF NOT EXISTS model_usage ("
        "id TEXT PRIMARY KEY, claim_id TEXT NOT NULL, "
        "run_id TEXT, model TEXT NOT NULL, input_tokens INTEGER NOT NULL, "
        "output_tokens INTEGER NOT NULL, cost REAL NOT NULL, seconds REAL NOT NULL)"
    )
    DB.execute(
        "CREATE TABLE IF NOT EXISTS evaluation_answers ("
        "evaluation_id TEXT NOT NULL, claim_id TEXT NOT NULL, answer TEXT NOT NULL, "
        "PRIMARY KEY (evaluation_id, claim_id))"
    )
    DB.execute(
        "CREATE TABLE IF NOT EXISTS held_out_claims (id TEXT PRIMARY KEY, "
        "payload TEXT NOT NULL)"
    )
    DB.execute(
        "CREATE TABLE IF NOT EXISTS answer_key (dataset TEXT NOT NULL, "
        "id TEXT NOT NULL, "
        "payload TEXT NOT NULL, PRIMARY KEY (dataset, id))"
    )
    DB.execute(
        "CREATE TABLE IF NOT EXISTS handlers (email TEXT PRIMARY KEY, "
        "payload TEXT NOT NULL)"
    )
    handlers = json.loads(
        (ROOT / "data" / "handlers.json").read_text(encoding="utf-8-sig")
    )
    for handler in handlers:
        DB.execute(
            "INSERT INTO handlers VALUES (?, ?) ON CONFLICT(email) DO UPDATE "
            "SET payload = excluded.payload",
            (handler["email"], json.dumps(handler)),
        )
    if reset:
        RUNS.clear()
        DB.execute("DELETE FROM claims")
        DB.execute("DELETE FROM runs")
        DB.execute("DELETE FROM model_usage")
        DB.execute("DELETE FROM evaluation_answers")
        DB.execute("DELETE FROM held_out_claims")
        DB.execute("DELETE FROM answer_key")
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
    eval_root = ROOT / "data" / "evals"
    for claim in json.loads(
        (eval_root / "held_out_claims.json").read_text(encoding="utf-8")
    ):
        DB.execute(
            "INSERT INTO held_out_claims VALUES (?, ?) ON CONFLICT(id) DO NOTHING",
            (claim["claim_id"], json.dumps(claim)),
        )
    for dataset, filename in (
        ("queue", "decisions.json"),
        ("held_out", "held_out_decisions.json"),
    ):
        for decision in json.loads((eval_root / filename).read_text(encoding="utf-8")):
            DB.execute(
                "INSERT INTO answer_key VALUES (?, ?, ?) "
                "ON CONFLICT(dataset, id) DO NOTHING",
                (dataset, decision["claim_id"], json.dumps(decision)),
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
    concurrency: int = Field(ge=1, le=25)


class RunItemUpdate(BaseModel):
    status: Literal["to_do", "in_progress", "done", "handler"]


class ModelUsage(BaseModel):
    claim_id: str
    run_id: str | None
    model: str
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    cost: float = Field(ge=0)
    seconds: float = Field(ge=0)


class DispatchStart(BaseModel):
    concurrency: int = Field(ge=1, le=25)


class EvaluationStart(BaseModel):
    dataset: Literal["queue", "held_out"]
    size: Literal["whole", "tiny"]
    concurrency: int = Field(ge=1, le=25)


app = FastAPI(title="UnderCover")
seed(reset=False)


def get_handler(email: Annotated[str, Depends(verify_supabase_token)]) -> dict:
    """Resolve a verified Supabase email to a seeded UnderCover handler."""
    row = DB.execute(
        "SELECT payload FROM handlers WHERE email = ?", (email,)
    ).fetchone()
    if row is None:
        raise HTTPException(403, "Your account is not an UnderCover handler")
    return json.loads(row["payload"])


@app.get("/api/health", operation_id="health")
def health() -> dict[str, str]:
    """Check that the backend is running."""
    return {"status": "ok"}


@app.get("/api/auth/me", operation_id="get_signed_in_handler")
def signed_in_handler(handler: Annotated[dict, Depends(get_handler)]) -> dict:
    """Read the signed-in handler's profile and permissions."""
    return handler


@app.get("/api/claims", operation_id="list_claims")
def list_claims() -> list[dict]:
    """List claims in queue order."""
    with DB_LOCK:
        return [
            claim
            for claim in (
                json.loads(row[0])
                for row in DB.execute("SELECT payload FROM claims ORDER BY id")
            )
            if not claim.get("evaluation_id")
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
    """Read the claim worker instructions."""
    return {"claim_instructions": CLAIM_PROMPT}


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
def work_claim(
    claim_id: str,
    background_tasks: BackgroundTasks,
    handler: Annotated[dict, Depends(get_handler)],
) -> dict:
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
def sign_off(
    claim_id: str,
    background_tasks: BackgroundTasks,
    handler: Annotated[dict, Depends(get_handler)],
) -> dict:
    """Record handler sign-off for an approved claim."""
    with CLAIM_LOCK:
        claim = get_claim(claim_id)
        if claim.get("evaluation_id"):
            raise HTTPException(409, "Evaluation claims cannot be signed off")
        if claim.get("signed_off"):
            return claim
        if claim["status"] != "waiting_for_signoff":
            raise HTTPException(409, "Claim does not need sign-off")
        if (
            claim["decision"]["payout"] > COMPANY["payout_approval_limit"]
            and not handler["can_approve_over_limit"]
        ):
            raise HTTPException(403, "Only a senior handler can sign off this payout")
        claim["signed_off"] = True
        claim["signed_off_by"] = handler["name"]
        claim["signed_off_at"] = datetime.now(UTC).isoformat()
        claim["status"] = "in_progress"
        claim["activity"].append(f"Signed off by {handler['name']}.")
        save(claim)
        background_tasks.add_task(notify_agent_resume, claim_id, handler["name"])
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
def pay_claim(
    claim_id: str,
    amount: Amount,
) -> dict:
    """Record a claim payment after eligibility checks."""
    with CLAIM_LOCK:
        claim = get_claim(claim_id)
        if claim.get("evaluation_id"):
            raise HTTPException(409, "Evaluation claims cannot be paid")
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
    """Read the latest dispatch and its claim statuses."""
    row = DB.execute(
        "SELECT payload FROM runs ORDER BY created_at DESC LIMIT 1"
    ).fetchone()
    if not row:
        return None
    run = json.loads(row["payload"])
    usage = DB.execute(
        "SELECT COALESCE(SUM(cost), 0) AS cost, COALESCE(SUM(seconds), 0) AS seconds "
        "FROM model_usage WHERE run_id = ?",
        (run["run_id"],),
    ).fetchone() or {"cost": 0, "seconds": 0}
    run["model_cost"] = usage["cost"]
    run["work_seconds"] = usage["seconds"]
    return run


@app.post("/api/model-usage", operation_id="record_model_usage")
def record_model_usage(usage: ModelUsage) -> dict[str, str]:
    """Record reported model usage for a claim and run."""
    DB.execute(
        "INSERT INTO model_usage VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            str(uuid.uuid4()),
            usage.claim_id,
            usage.run_id,
            usage.model,
            usage.input_tokens,
            usage.output_tokens,
            usage.cost,
            usage.seconds,
        ),
    )
    return {"status": "recorded"}


@app.post("/api/dispatch", operation_id="start_dispatch")
def start_dispatch(
    request: DispatchStart, handler: Annotated[dict, Depends(get_handler)]
) -> dict:
    """Ask the agent service to create and start a queue dispatch."""
    url = os.getenv("UNDERCOVER_AGENT", "http://127.0.0.1:8002")
    try:
        response = httpx.post(
            f"{url.rstrip('/')}/dispatch", json=request.model_dump(), timeout=30
        )
    except httpx.HTTPError as error:
        raise HTTPException(
            HTTPStatus.SERVICE_UNAVAILABLE, "The agent service is unavailable"
        ) from error
    if response.status_code == HTTPStatus.CONFLICT:
        raise HTTPException(
            HTTPStatus.CONFLICT, "A dispatch or evaluation is already running"
        )
    if response.is_error:
        raise HTTPException(502, "The agent service could not start the dispatch")
    return response.json()


@app.post("/api/evaluations/start", operation_id="start_evaluation")
def start_evaluation(
    request: EvaluationStart, handler: Annotated[dict, Depends(get_handler)]
) -> dict:
    """Ask the agent service to start an isolated evaluation."""
    url = os.getenv("UNDERCOVER_AGENT", "http://127.0.0.1:8002")
    try:
        response = httpx.post(
            f"{url.rstrip('/')}/evaluations", json=request.model_dump(), timeout=60
        )
    except httpx.HTTPError as error:
        raise HTTPException(
            HTTPStatus.SERVICE_UNAVAILABLE, "The agent service is unavailable"
        ) from error
    if response.status_code == HTTPStatus.CONFLICT:
        raise HTTPException(
            HTTPStatus.CONFLICT, "A dispatch or evaluation is already running"
        )
    if response.is_error:
        raise HTTPException(HTTPStatus.BAD_GATEWAY, "The evaluation could not start")
    return response.json()


@app.post("/api/runs", operation_id="create_run")
def create_run(plan: RunPlan) -> dict:
    """Create a run with an ordered list of claim tasks."""
    active = DB.execute("SELECT payload FROM runs ORDER BY created_at DESC")
    if any(json.loads(row["payload"]).get("status") == "in_progress" for row in active):
        raise HTTPException(409, "A run is already in progress")
    run_id = str(uuid.uuid4())
    RUNS[run_id] = {
        "run_id": run_id,
        "created_at": datetime.now(UTC).isoformat(),
        "status": "in_progress",
        "concurrency": plan.concurrency,
        "model": os.getenv("MODEL_NAME") or "openai/gpt-6-luna",
        "reasoning_effort": None if os.getenv("MODEL_NAME") else "low",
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
    run["completed_at"] = datetime.now(UTC).isoformat()
    run["run_seconds"] = max(
        0,
        (
            datetime.fromisoformat(run["completed_at"])
            - datetime.fromisoformat(run["created_at"])
        ).total_seconds(),
    )
    save_run(run)
    return run


@app.post("/api/runs/stop-active", operation_id="stop_active_runs")
def stop_active_runs() -> dict[str, int]:
    """Mark runs left active by an agent service restart as stopped."""
    stopped = 0
    for row in DB.execute("SELECT payload FROM runs"):
        run = json.loads(row["payload"])
        if run.get("status") == "in_progress":
            run["status"] = "stopped"
            save_run(run)
            stopped += 1
    return {"stopped": stopped}


@app.post("/api/evaluations/create", operation_id="create_evaluation")
def create_evaluation(request: EvaluationStart) -> dict:
    """Create isolated claim copies and store their answer key separately."""
    if any(
        json.loads(row["payload"]).get("status") == "in_progress"
        for row in DB.execute("SELECT payload FROM runs")
    ):
        raise HTTPException(409, "A dispatch or evaluation is already running")
    claims = (
        list(CLAIMS.values())
        if request.dataset == "queue"
        else [
            json.loads(row["payload"])
            for row in DB.execute("SELECT payload FROM held_out_claims ORDER BY id")
        ]
    )
    answers = [
        json.loads(row["payload"])
        for row in DB.execute(
            "SELECT payload FROM answer_key WHERE dataset = ? ORDER BY id",
            (request.dataset,),
        )
    ]
    answer_by_id = {answer["claim_id"]: answer for answer in answers}
    if request.size == "tiny":
        claims = [
            claim for claim in claims if answer_by_id[claim["claim_id"]].get("tiny")
        ]
    run_id = str(uuid.uuid4())
    copies: list[dict] = []
    for source in claims:
        claim_id = f"EVAL-{uuid.uuid4().hex[:10]}"
        copy = {
            **source,
            "claim_id": claim_id,
            "evaluation_id": run_id,
            "status": "waiting",
            "decision": None,
            "activity": [],
            "evidence_read": [],
            "signed_off": False,
            "paid_amount": None,
            "attempts": 0,
            "thread_id": str(uuid.uuid4()),
        }
        DB.execute(
            "INSERT INTO claims (id, payload) VALUES (?, ?)",
            (claim_id, json.dumps(copy)),
        )
        DB.execute(
            "INSERT INTO evaluation_answers VALUES (?, ?, ?)",
            (run_id, claim_id, json.dumps(answer_by_id[source["claim_id"]])),
        )
        copies.append(copy)
    run = {
        "run_id": run_id,
        "created_at": datetime.now(UTC).isoformat(),
        "status": "in_progress",
        "run_type": "evaluation",
        "dataset": request.dataset,
        "size": request.size,
        "concurrency": request.concurrency,
        "model": os.getenv("MODEL_NAME") or "openai/gpt-6-luna",
        "reasoning_effort": None if os.getenv("MODEL_NAME") else "low",
        "items": [
            {
                "claim_id": copy["claim_id"],
                "description": "Evaluation copy",
                "status": "to_do",
            }
            for copy in copies
        ],
        "summary": "",
    }
    save_run(run)
    return {"run_id": run_id, "claim_ids": [copy["claim_id"] for copy in copies]}


@app.get("/api/evaluations", operation_id="list_evaluations")
def list_evaluations() -> list[dict]:
    """List saved evaluations with their result measures."""
    rows = DB.execute("SELECT payload FROM runs ORDER BY created_at DESC")
    return [
        score_evaluation(json.loads(row["payload"]))
        for row in rows
        if json.loads(row["payload"]).get("run_type") == "evaluation"
    ]


@app.get("/api/evaluations/{evaluation_id}", operation_id="get_evaluation")
def get_evaluation(evaluation_id: str) -> dict:
    """Read one evaluation's comparisons and aggregate measures."""
    run = get_run(evaluation_id)
    if run is None or run.get("run_type") != "evaluation":
        raise HTTPException(404, "Evaluation not found")
    return score_evaluation(run)


@app.get(
    "/api/evaluations/{evaluation_id}/claims", operation_id="list_evaluation_claims"
)
def list_evaluation_claims(evaluation_id: str) -> list[dict]:
    """List isolated evaluation claim copies without exposing their answer key."""
    if get_run(evaluation_id) is None:
        raise HTTPException(404, "Evaluation not found")
    return [
        json.loads(row["payload"])
        for row in DB.execute("SELECT payload FROM claims ORDER BY id")
        if json.loads(row["payload"]).get("evaluation_id") == evaluation_id
    ]


@app.post(
    "/api/evaluations/{evaluation_id}/clear", operation_id="clear_evaluation_progress"
)
def clear_evaluation_progress(evaluation_id: str) -> dict[str, int]:
    """Clear saved activity and evidence from completed evaluation copies."""
    cleared = 0
    for row in DB.execute("SELECT id, payload FROM claims"):
        claim = json.loads(row["payload"])
        if claim.get("evaluation_id") == evaluation_id:
            claim["activity"] = []
            claim["evidence_read"] = []
            save(claim)
            cleared += 1
    return {"cleared": cleared}


def score_evaluation(run: dict) -> dict:
    """Score stored agent results against the separate answer-key table."""
    rows = DB.execute(
        "SELECT claim_id, answer FROM evaluation_answers WHERE evaluation_id = ?",
        (run["run_id"],),
    )
    comparisons = []
    for row in rows:
        expected = json.loads(row["answer"])
        claim = get_claim(row["claim_id"])
        actual = claim.get("decision") or {
            "decision": "refer",
            "payout": 0,
            "reason": "",
        }
        same_decision = actual["decision"] == expected["decision"]
        same_amount = abs(actual["payout"] - expected["payout"]) <= 1
        mistake_cost = 0
        if not same_decision:
            mistake_cost = (
                1500
                if actual["decision"] == "decline" and expected["decision"] == "approve"
                else actual["payout"]
                if actual["decision"] == "approve"
                else 50
                if actual["decision"] == "refer"
                else 0
            )
        elif actual["decision"] == "approve" and not same_amount:
            mistake_cost = abs(actual["payout"] - expected["payout"])
        comparisons.append(
            {
                "claim": claim,
                "agent": actual,
                "handler": expected,
                "decision_accuracy": same_decision,
                "accuracy": same_decision
                and (same_amount if actual["decision"] == "approve" else True),
                "mistake_cost": mistake_cost,
            }
        )
    count = len(comparisons)
    usage = DB.execute(
        "SELECT COALESCE(SUM(cost), 0) AS cost, COALESCE(SUM(seconds), 0) AS seconds "
        "FROM model_usage WHERE run_id = ?",
        (run["run_id"],),
    ).fetchone() or {"cost": 0, "seconds": 0}
    run["claims"] = comparisons
    run["metrics"] = {
        "decision_accuracy": sum(item["decision_accuracy"] for item in comparisons)
        / count
        if count
        else 0,
        "accuracy": sum(item["accuracy"] for item in comparisons) / count
        if count
        else 0,
        "cost_of_mistakes": sum(item["mistake_cost"] for item in comparisons),
        "straight_through": sum(
            item["agent"]["decision"] != "refer" for item in comparisons
        )
        / count
        if count
        else 0,
        "model_cost_per_claim": usage["cost"] / count if count else 0,
        "time_per_claim": usage["seconds"] / count if count else 0,
        "run_seconds": run.get("run_seconds", 0),
    }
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
