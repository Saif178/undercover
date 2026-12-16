"""HTTP service for durable claim graph work and resumption."""

import os
import threading
from http import HTTPStatus

import httpx
import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from agent import dispatcher
from agent import main as agent

app = FastAPI(title="UnderCover Agent")
BACKEND_URL = "http://127.0.0.1:8000"
RUN_LOCK = threading.Lock()
RUN_ACTIVE = {"value": False}


class DispatchRequest(BaseModel):
    """Concurrency requested for the next queue dispatch."""

    concurrency: int = Field(ge=1, le=25)


class EvaluationRequest(BaseModel):
    """Evaluation set, sample size and dispatcher concurrency."""

    dataset: str = Field(pattern="^(queue|held_out)$")
    size: str = Field(pattern="^(whole|tiny)$")
    concurrency: int = Field(ge=1, le=25)


class ResumeRequest(BaseModel):
    """Handler identity for a previously interrupted claim."""

    handler: str = Field(min_length=1)


def run_thread(claim_id: str) -> str:
    """Continue or start one claim using the thread id stored by the backend."""
    with agent.ACTIVE_CLAIMS_LOCK:
        agent.ACTIVE_CLAIMS.add(claim_id)
    try:
        with httpx.Client(base_url=BACKEND_URL, timeout=10) as client:
            claim = client.get(f"/api/claims/{claim_id}")
            claim.raise_for_status()
            thread_id = claim.json().get("thread_id", claim_id)
        return agent.work_claim(claim_id, agent.model(), thread_id)
    finally:
        with agent.ACTIVE_CLAIMS_LOCK:
            agent.ACTIVE_CLAIMS.discard(claim_id)


@app.post("/claims/{claim_id}/run", operation_id="run_claim_thread")
def run_claim_thread(claim_id: str) -> dict[str, str]:
    """Start a claim graph thread after the backend has queued it."""
    try:
        return {"result": run_thread(claim_id)}
    except httpx.HTTPError as error:
        raise HTTPException(502, "The backend could not be reached") from error


@app.post("/claims/{claim_id}/resume", operation_id="resume_claim_thread")
def resume_claim_thread(claim_id: str, request: ResumeRequest) -> dict[str, str]:
    """Resume a claim graph thread after handler sign-off is saved."""
    try:
        return {"result": run_thread(claim_id)}
    except httpx.HTTPError as error:
        raise HTTPException(502, "The backend could not be reached") from error


def run_dispatch(run_id: str, concurrency: int) -> None:
    """Work a created dispatch in the service background."""
    try:
        dispatcher.dispatch(run_id, concurrency)
    finally:
        with RUN_LOCK:
            RUN_ACTIVE["value"] = False


def run_evaluation(run_id: str, claim_ids: list[str], concurrency: int) -> None:
    """Work evaluation copies using the regular claim worker."""
    global_active = RUN_ACTIVE
    try:
        dispatcher.dispatch(run_id, concurrency, claim_ids, evaluation=True)
    finally:
        with RUN_LOCK:
            global_active["value"] = False


@app.post("/dispatch", operation_id="start_queue_dispatch")
def start_queue_dispatch(request: DispatchRequest) -> dict:
    """Create and start one background dispatch or refuse a concurrent run."""
    with RUN_LOCK:
        if RUN_ACTIVE["value"]:
            raise HTTPException(409, "A dispatch or evaluation is already running")
        RUN_ACTIVE["value"] = True
    try:
        run_id = dispatcher.new_run(request.concurrency)
    except httpx.HTTPError as error:
        with RUN_LOCK:
            RUN_ACTIVE["value"] = False
        raise HTTPException(502, "The backend could not create the dispatch") from error
    thread = threading.Thread(
        target=run_dispatch, args=(run_id, request.concurrency), daemon=True
    )
    thread.start()
    return {"run_id": run_id, "status": "in_progress"}


@app.post("/evaluations", operation_id="start_evaluation")
def start_evaluation(request: EvaluationRequest) -> dict:
    """Create evaluation copies and run them in the background."""
    with RUN_LOCK:
        if RUN_ACTIVE["value"]:
            raise HTTPException(409, "A dispatch or evaluation is already running")
        RUN_ACTIVE["value"] = True
    try:
        with httpx.Client(base_url=BACKEND_URL, timeout=10) as client:
            response = client.post("/api/evaluations/create", json=request.model_dump())
            response.raise_for_status()
            run = response.json()
    except httpx.HTTPError as error:
        with RUN_LOCK:
            RUN_ACTIVE["value"] = False
        if (
            isinstance(error, httpx.HTTPStatusError)
            and error.response.status_code == HTTPStatus.CONFLICT
        ):
            raise HTTPException(
                HTTPStatus.CONFLICT, "A dispatch or evaluation is already running"
            ) from error
        raise HTTPException(
            502, "The backend could not create the evaluation"
        ) from error
    thread = threading.Thread(
        target=run_evaluation,
        args=(run["run_id"], run["claim_ids"], request.concurrency),
        daemon=True,
    )
    thread.start()
    return {"run_id": run["run_id"], "status": "in_progress"}


@app.on_event("startup")
def stop_interrupted_runs() -> None:
    """Close stale run records before accepting new work after a restart."""
    try:
        with httpx.Client(base_url=BACKEND_URL, timeout=5) as client:
            client.post("/api/runs/stop-active").raise_for_status()
    except httpx.HTTPError:
        return


def main() -> None:
    """Load local environment and run the agent service."""
    load_dotenv(override=True)
    uvicorn.run(
        "agent.service:app",
        host="127.0.0.1",
        port=int(os.getenv("UNDERCOVER_AGENT_PORT", "8002")),
        reload=True,
    )


if __name__ == "__main__":
    main()
