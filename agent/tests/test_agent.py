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


def test_reference_tools_return_sections_and_record_reads(monkeypatch):
    api.seed()
    monkeypatch.setattr(main, "backend", lambda: TestClient(api.app))
    client = TestClient(api.app)
    client.post("/api/claims/CLM-1001/start")
    found = main.search_reference.invoke({"source": "policy", "query": "Trip Delay"})
    assert "Trip Delay" in found
    policy_section = main.read_reference_section.invoke(
        {
            "claim_id": "CLM-1001",
            "source": "policy",
            "section": "3. Trip Delay",
        }
    )
    assert "Trip Delay" in policy_section
    section = main.read_reference_section.invoke(
        {"claim_id": "CLM-1001", "source": "manual", "section": "4. Working a claim"}
    )
    assert "Read every document" in section
    detail = client.get("/api/claims/CLM-1001").json()
    assert detail["evidence_read"] == [
        "Read policy section 3. Trip Delay.",
        "Read manual section 4. Working a claim.",
    ]
    context = main.get_claim_context.invoke({"claim_id": "CLM-1001"})
    assert "policy_wording" not in context
    assert "UnderCover Claims Handling Manual" not in context


def test_queue_run_respects_cap_and_recovers_failures(monkeypatch):
    api.seed()
    client = TestClient(api.app)
    monkeypatch.setattr(main, "backend", lambda: TestClient(api.app))
    monkeypatch.setattr(main, "select_order", lambda ids, llm: ids)
    work_calls: dict[str, int] = {}

    def work(claim_id, llm):
        work_calls[claim_id] = work_calls.get(claim_id, 0) + 1
        if claim_id == "CLM-1002":
            raise RuntimeError("provider unavailable")
        client.post(
            "/api/claims/" + claim_id + "/decision",
            json={
                "decision": "approve",
                "payout": 20,
                "reason": "Section 3 covers the cost. The receipt supports payment.",
            },
        )
        return "Approved."

    monkeypatch.setattr(main, "work_claim", work)
    summary = main.run_queue(limit=2, llm=StubModel(messages=iter([])))
    assert "CLM-1001: approve $20.00" in summary
    assert work_calls["CLM-1002"] == 2
    assert client.get("/api/claims/CLM-1002").json()["status"] == "waiting"
    run = client.get("/api/runs/current").json()
    assert len(run["items"]) == 2
    assert (
        next(item for item in run["items"] if item["claim_id"] == "CLM-1002")["status"]
        == "handler"
    )
    queue = {claim["claim_id"]: claim for claim in client.get("/api/claims").json()}
    assert queue["CLM-1003"]["status"] == "waiting"


def test_dispatcher_order_includes_claims_omitted_by_model():
    dispatcher = StubModel(messages=iter([AIMessage(content='["CLM-1002"]')]))
    assert main.select_order(["CLM-1001", "CLM-1002", "CLM-1003"], dispatcher) == [
        "CLM-1002",
        "CLM-1001",
        "CLM-1003",
    ]


def test_claim_worker_uses_a_fresh_thread_and_has_no_payment_tool(monkeypatch):
    tools = [
        main.get_claim_context,
        main.search_reference,
        main.read_reference_section,
        main.record_progress,
        main.record_decision,
    ]
    assert all("pay" not in tool.name for tool in tools)
    thread_ids = []

    class FakeAgent:
        def invoke(self, state, config):
            thread_ids.append(config["configurable"]["thread_id"])
            return {"messages": [AIMessage(content="done")]}

    monkeypatch.setattr(main, "create_agent", lambda *args, **kwargs: FakeAgent())
    fake_model = StubModel(messages=iter([]))
    assert main.work_claim("CLM-1001", fake_model) == "done"
    assert main.work_claim("CLM-1002", fake_model) == "done"
    assert len(set(thread_ids)) == 2


def test_prompt_uses_wording_only_and_model_configuration(monkeypatch):
    assert "policy wording" in main.SYSTEM_PROMPT
    assert "claims manual" in main.SYSTEM_PROMPT.lower()
    assert "evals" not in main.SYSTEM_PROMPT.lower()
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.delenv("MODEL_NAME", raising=False)
    assert main.model().model_name == "deepseek/deepseek-v4.1-flash"
    monkeypatch.setenv("MODEL_NAME", "openrouter/free")
    assert main.model().model_name == "openrouter/free"
