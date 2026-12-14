"""Tests for the backend-connected claim agent."""

from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from agent import main
from backend import main as api


class StubModel(GenericFakeChatModel):
    """A chat model that gives scripted replies in place of a real model."""

    def bind_tools(self, tools, **kwargs):
        return self


def test_run_uses_api_tools_records_decision_without_payment(monkeypatch):
    api.seed()
    monkeypatch.setattr(main, "backend", lambda: TestClient(api.app))
    calls = [
        ("get_claim_context", {"claim_id": "CLM-1001"}),
        (
            "record_progress",
            {
                "claim_id": "CLM-1001",
                "message": "Reviewed section 3 and the carrier report.",
            },
        ),
        (
            "record_decision",
            {
                "claim_id": "CLM-1001",
                "decision": "approve",
                "payout": 1200,
                "reason": (
                    "Section 3 covers the delay. The documented expenses total $1,200."
                ),
            },
        ),
    ]
    replies = [
        AIMessage(
            content="", tool_calls=[{"name": name, "args": args, "id": str(index)}]
        )
        for index, (name, args) in enumerate(calls)
    ]
    replies.append(
        AIMessage(
            content=(
                "Approved under section 3. Handler sign-off is required before payment."
            )
        )
    )
    assert "Approved under section 3" in main.run(
        "CLM-1001", "thread-1", StubModel(messages=iter(replies))
    )
    claim = TestClient(api.app).get("/api/claims/CLM-1001").json()
    assert claim["status"] == "waiting_for_signoff"
    assert len(claim["activity"]) == 4
    assert claim["paid_amount"] is None


def test_prompt_uses_wording_only_and_model_configuration(monkeypatch):
    assert "policy wording" in main.SYSTEM_PROMPT
    assert "claims manual" not in main.SYSTEM_PROMPT.lower()
    assert "evals" not in main.SYSTEM_PROMPT.lower()
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.delenv("MODEL_NAME", raising=False)
    assert main.model().model_name == "openai/gpt-6-luna"
    monkeypatch.setenv("MODEL_NAME", "openrouter/free")
    assert main.model().model_name == "openrouter/free"
