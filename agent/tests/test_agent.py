"""Tests for the backend-connected claim agent."""

from types import SimpleNamespace

from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableConfig, RunnableLambda

from agent import main
from backend import main as api


class StubModel(GenericFakeChatModel):
    """A chat model that gives scripted replies in place of a real model."""

    def bind_tools(self, tools, **kwargs):
        return self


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
    thread_ids: dict[str, list[str]] = {}

    def work(claim_id, llm, thread_id=None):
        work_calls[claim_id] = work_calls.get(claim_id, 0) + 1
        thread_ids.setdefault(claim_id, []).append(str(thread_id))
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
    assert len(set(thread_ids["CLM-1002"])) == 2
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
    api.seed()
    monkeypatch.setattr(main, "backend", lambda: TestClient(api.app))
    tools = [
        main.get_claim_context,
        main.search_reference,
        main.read_reference_section,
        main.calculate_payout,
        main.record_progress,
    ]
    assert all(tool.name != "pay_claim" for tool in tools)
    thread_ids = []
    configs = []

    class FakeGraph:
        def get_state(self, config):
            return SimpleNamespace(values={}, interrupts=[])

        def invoke(self, state, config, **kwargs):
            thread_ids.append(config["configurable"]["thread_id"])
            configs.append(config)
            return {"messages": [AIMessage(content="done")]}

    monkeypatch.setattr(main, "build_claim_graph", lambda llm: FakeGraph())
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "stub")
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "stub")
    monkeypatch.setenv("LANGFUSE_BASE_URL", "http://langfuse.invalid")

    def stub_handler():
        return object()

    monkeypatch.setattr(main, "CallbackHandler", stub_handler)
    fake_model = StubModel(messages=iter([]))
    assert main.work_claim("CLM-1001", fake_model) == "done"
    assert main.work_claim("CLM-1002", fake_model) == "done"
    assert len(set(thread_ids)) == 2
    assert configs[0]["metadata"]["langfuse_session_id"] == "CLM-1001:CLM-1001"
    assert configs[1]["metadata"]["langfuse_session_name"] == "CLM-1002 CLM-1002"


def test_prompt_uses_wording_only_and_model_configuration(monkeypatch):
    assert "policy wording" in main.SYSTEM_PROMPT
    assert "claims manual" in main.SYSTEM_PROMPT.lower()
    assert "evals" not in main.SYSTEM_PROMPT.lower()
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.delenv("MODEL_NAME", raising=False)
    assert main.model().model_name == "deepseek/deepseek-v4.1-flash"
    monkeypatch.setenv("MODEL_NAME", "openrouter/free")
    assert main.model().model_name == "openrouter/free"


def test_graph_pays_under_limit_and_resumes_signed_off_claim_once(monkeypatch):
    api.seed()
    client = TestClient(api.app)
    monkeypatch.setattr(main, "backend", lambda: client)

    class ScriptedModel(StubModel):
        decision: main.ClaimDecision

    def with_output(self, schema, include_raw=False, **kwargs):
        return RunnableLambda(lambda _: self.decision)

    def scripted(decision):
        return ScriptedModel.model_construct(
            messages=iter([AIMessage(content="Reviewed the claim.")]),
            decision=decision,
        )

    monkeypatch.setattr(
        ScriptedModel,
        "with_structured_output",
        with_output,
        raising=False,
    )

    client.post("/api/claims/CLM-1001/start")
    low = scripted(
        main.ClaimDecision(
            decision="approve",
            payout=400,
            reason="Section 3 covers the expense. The receipt supports the amount.",
        )
    )
    main.work_claim("CLM-1001", low, "under-limit-thread")
    paid = client.get("/api/claims/CLM-1001").json()
    assert paid["paid_amount"] == 400
    assert paid["status"] == "decided"

    client.post("/api/claims/CLM-1002/start")
    high = scripted(
        main.ClaimDecision(
            decision="approve",
            payout=1200,
            reason="Section 3 covers the expense. The receipt supports the amount.",
        )
    )
    main.work_claim("CLM-1002", high, "held-claim-thread")
    held = client.get("/api/claims/CLM-1002").json()
    assert held["status"] == "waiting_for_signoff"
    assert held["paid_amount"] is None
    client.post("/api/claims/CLM-1002/signoff", json={"handler": "Dana"})
    main.work_claim("CLM-1002", high, "held-claim-thread")
    resumed = client.get("/api/claims/CLM-1002").json()
    assert resumed["paid_amount"] == 1200
    assert resumed["paid_by"] == "Dana"
    assert resumed["paid_at"]


def test_queue_run_resumes_interrupted_work_and_finishes_old_run(monkeypatch):
    api.seed()
    client = TestClient(api.app)
    monkeypatch.setattr(main, "backend", lambda: client)
    monkeypatch.setattr(main, "select_order", lambda ids, llm: ids)
    monkeypatch.setattr(api, "notify_agent_resume", lambda claim_id, handler: None)
    client.post("/api/claims/CLM-1001/start")
    client.post("/api/claims/CLM-1002/start")
    client.post(
        "/api/claims/CLM-1002/decision",
        json={
            "decision": "approve",
            "payout": 1200,
            "reason": "Section 3 covers this expense. The receipt supports payment.",
        },
    )
    client.post("/api/claims/CLM-1002/signoff", json={"handler": "Dana"})
    original = {
        claim_id: client.get(f"/api/claims/{claim_id}").json()
        for claim_id in ("CLM-1001", "CLM-1002")
    }
    run = client.post(
        "/api/runs",
        json={
            "items": [
                {"claim_id": claim_id, "description": "Resume"} for claim_id in original
            ]
        },
    ).json()
    for claim_id in original:
        client.post(
            f"/api/runs/{run['run_id']}/items/{claim_id}",
            json={"status": "in_progress"},
        )
    resumed = []

    def resume(claim_id, llm, thread_id=None):
        resumed.append((claim_id, thread_id))
        if claim_id == "CLM-1001":
            client.post(
                "/api/claims/CLM-1001/decision",
                json={
                    "decision": "decline",
                    "payout": 0,
                    "reason": (
                        "Section 5 excludes this event. The records "
                        "support that result."
                    ),
                },
            )
        else:
            client.post("/api/claims/CLM-1002/pay", json={"amount": 1200})
        return "resumed"

    monkeypatch.setattr(main, "work_claim", resume)
    main.run_queue(limit=0, llm=StubModel(messages=iter([])))
    assert {claim_id for claim_id, _ in resumed} == set(original)
    for claim_id, old_claim in original.items():
        updated = client.get(f"/api/claims/{claim_id}").json()
        assert updated["attempts"] == old_claim["attempts"]
        assert updated["thread_id"] == old_claim["thread_id"]
    old_run = api.get_run(run["run_id"])
    assert old_run is not None
    assert old_run["status"] == "complete"


def test_graph_restart_resumes_saved_tool_step_without_new_attempt(monkeypatch):
    api.seed()
    client = TestClient(api.app)
    monkeypatch.setattr(main, "backend", lambda: client)
    started = client.post("/api/claims/CLM-1001/start").json()
    before = client.post("/api/claims/CLM-1001/retry", json={"attempt": 1}).json()
    attempts = before["attempts"]
    thread_id = before["thread_id"]

    class RestartModel(StubModel):
        decision: main.ClaimDecision

    class MessageSequence:
        def __init__(self):
            self.messages = [
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "get_claim_context",
                            "args": {"claim_id": "CLM-1001"},
                            "id": "context-1",
                        }
                    ],
                ),
                AIMessage(content="The evidence supports a decline."),
            ]
            self.calls = 0

        def __next__(self):
            self.calls += 1
            return self.messages.pop(0)

    model_messages = MessageSequence()
    stub = RestartModel.model_construct(
        messages=model_messages,
        decision=main.ClaimDecision(
            decision="decline",
            payout=0,
            reason="Section 5 excludes this event. The records support that result.",
        ),
    )

    def with_output(self, schema, include_raw=False, **kwargs):
        return RunnableLambda(lambda _: self.decision)

    monkeypatch.setattr(
        RestartModel, "with_structured_output", with_output, raising=False
    )
    graph_config: RunnableConfig = {"configurable": {"thread_id": thread_id}}
    first_graph = main.build_claim_graph(stub)
    first_graph.invoke(
        {
            "messages": [AIMessage(content="Review the claim.")],
            "claim_id": "CLM-1001",
            "model_calls": 0,
        },
        graph_config,
        interrupt_before=["tools"],
        durability="sync",
    )
    snapshot = first_graph.get_state(graph_config)
    assert snapshot.next == ("tools",)
    restarted_graph = main.build_claim_graph(stub)
    restarted_graph.invoke(None, graph_config, durability="sync")
    result = client.get("/api/claims/CLM-1001").json()
    assert result["attempts"] == attempts
    assert result["thread_id"] == thread_id
    assert result["decision"]["decision"] == "decline"
    assert result["activity"].count("Decision recorded: decline.") == 1
    assert model_messages.calls == 2
    assert started["status"] == "in_progress"


def test_graph_stops_after_thirty_model_calls(monkeypatch):
    api.seed()
    client = TestClient(api.app)
    monkeypatch.setattr(main, "backend", lambda: client)
    client.post("/api/claims/CLM-1001/start")

    class LimitedModel(StubModel):
        decision: main.ClaimDecision

    class MessageSequence:
        def __init__(self):
            self.messages = [
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "record_progress",
                            "args": {
                                "claim_id": "CLM-1001",
                                "message": f"Step {index}",
                            },
                            "id": f"step-{index}",
                        }
                    ],
                )
                for index in range(main.MAX_MODEL_CALLS - 1)
            ]
            self.calls = 0

        def __next__(self):
            self.calls += 1
            return self.messages.pop(0)

    sequence = MessageSequence()
    model = LimitedModel.model_construct(
        messages=sequence,
        decision=main.ClaimDecision(
            decision="refer",
            payout=0,
            reason=(
                "Section 5 does not settle this loss. A handler should review "
                "the records."
            ),
        ),
    )

    def with_output(self, schema, include_raw=False, **kwargs):
        return RunnableLambda(lambda _: self.decision)

    monkeypatch.setattr(
        LimitedModel, "with_structured_output", with_output, raising=False
    )
    graph = main.build_claim_graph(model)
    result = graph.invoke(
        {
            "messages": [AIMessage(content="Review claim CLM-1001.")],
            "claim_id": "CLM-1001",
            "model_calls": 0,
        },
        {"configurable": {"thread_id": "model-limit-test"}},
        durability="sync",
    )
    assert sequence.calls == main.MAX_MODEL_CALLS - 1
    assert result["model_calls"] == main.MAX_MODEL_CALLS
    assert result["decision"]["decision"] == "refer"


def test_backend_tool_refusal_is_returned_to_the_model(monkeypatch):
    api.seed()
    client = TestClient(api.app)
    monkeypatch.setattr(main, "backend", lambda: client)
    client.post("/api/claims/CLM-1001/start")

    class RefusalModel(StubModel):
        decision: main.ClaimDecision

    class ModelRunnable:
        def __init__(self):
            self.replies = iter(
                [
                    AIMessage(
                        content="",
                        tool_calls=[
                            {
                                "name": "record_progress",
                                "args": {
                                    "claim_id": "CLM-9999",
                                    "message": "Progress for an unknown claim.",
                                },
                                "id": "invalid-claim",
                            }
                        ],
                    ),
                    AIMessage(content="The tool refused the invalid claim id."),
                ]
            )
            self.prompts = []

        def invoke(self, messages):
            self.prompts.append(messages)
            return next(self.replies)

    runnable = ModelRunnable()
    stub = RefusalModel.model_construct(
        messages=iter([]),
        decision=main.ClaimDecision(
            decision="refer",
            payout=0,
            reason=(
                "Section 5 does not settle the loss. A handler should review the claim."
            ),
        ),
    )

    def bind_tools(self, tools, **kwargs):
        return runnable

    def with_output(self, schema, include_raw=False, **kwargs):
        return RunnableLambda(lambda _: self.decision)

    monkeypatch.setattr(RefusalModel, "bind_tools", bind_tools, raising=False)
    monkeypatch.setattr(
        RefusalModel, "with_structured_output", with_output, raising=False
    )
    graph = main.build_claim_graph(stub)
    config: RunnableConfig = {"configurable": {"thread_id": "tool-refusal-test"}}
    result = graph.invoke(
        {
            "messages": [AIMessage(content="Review claim CLM-1001.")],
            "claim_id": "CLM-1001",
            "model_calls": 0,
        },
        config,
        durability="sync",
    )
    returned_messages = runnable.prompts[1]
    assert any(
        "404" in str(message.content)
        for message in returned_messages
        if hasattr(message, "content")
    )
    assert result["decision"]["decision"] == "refer"
