"""HTTP service for durable claim graph work and resumption."""

import os

import httpx
import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from agent import main as agent

app = FastAPI(title="UnderCover Agent")
BACKEND_URL = "http://127.0.0.1:8000"


class ResumeRequest(BaseModel):
    """Handler identity for a previously interrupted claim."""

    handler: str = Field(min_length=1)


def run_thread(claim_id: str) -> str:
    """Continue or start one claim using the thread id stored by the backend."""
    with httpx.Client(base_url=BACKEND_URL, timeout=10) as client:
        claim = client.get(f"/api/claims/{claim_id}")
        claim.raise_for_status()
        thread_id = claim.json().get("thread_id", claim_id)
    return agent.work_claim(claim_id, agent.model(), thread_id)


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
