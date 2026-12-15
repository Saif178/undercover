"""Tests for the agent service boundary."""

import httpx
from fastapi.testclient import TestClient

from agent import service


def test_agent_service_accepts_work_and_resume(monkeypatch):
    calls = []
    monkeypatch.setattr(
        service, "run_thread", lambda claim_id: calls.append(claim_id) or "resumed"
    )
    client = TestClient(service.app)
    assert client.post("/claims/CLM-1001/run").json() == {"result": "resumed"}
    assert client.post("/claims/CLM-1001/resume", json={"handler": "Dana"}).json() == {
        "result": "resumed"
    }
    assert calls == ["CLM-1001", "CLM-1001"]


def test_agent_service_reads_thread_and_returns_backend_errors(monkeypatch):
    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {"thread_id": "thread-1"}

    class Client:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def get(self, path):
            return Response()

    calls = []
    monkeypatch.setattr(service.httpx, "Client", lambda **kwargs: Client())

    def stub_model():
        return object()

    monkeypatch.setattr(service.agent, "model", stub_model)
    monkeypatch.setattr(
        service.agent,
        "work_claim",
        lambda claim_id, llm, thread_id: calls.append(thread_id) or "ok",
    )
    assert service.run_thread("CLM-1001") == "ok"
    assert calls == ["thread-1"]

    monkeypatch.setattr(
        service,
        "run_thread",
        lambda claim_id: (_ for _ in ()).throw(httpx.ConnectError("offline")),
    )
    assert TestClient(service.app).post("/claims/CLM-1001/run").status_code == 502


def test_agent_service_main_loads_env_and_uses_configured_port(monkeypatch):
    calls = []
    monkeypatch.setattr(service, "load_dotenv", lambda **kwargs: None)
    monkeypatch.setattr(
        service.uvicorn, "run", lambda *args, **kwargs: calls.append(kwargs)
    )
    monkeypatch.setenv("UNDERCOVER_AGENT_PORT", "8003")
    service.main()
    assert calls[0]["port"] == 8003
