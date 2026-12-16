"""Tests for no-model swarm dispatch."""

import threading
import time
from types import SimpleNamespace

from agent import dispatcher


class FakeResponse:
    def __init__(self, value):
        self.value = value

    def json(self):
        return self.value

    def raise_for_status(self):
        return None


class FakeBackend:
    def __init__(self, claims, run):
        self.claims = {claim["claim_id"]: claim for claim in claims}
        self.run = run
        self.lock = threading.Lock()

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def get(self, path):
        with self.lock:
            if path == "/api/claims":
                return FakeResponse(list(self.claims.values()))
            if path == "/api/runs/current":
                return FakeResponse(self.run)
            claim_id = path.rsplit("/", 1)[-1]
            return FakeResponse(self.claims[claim_id].copy())

    def post(self, path, json=None):
        payload = json or {}
        with self.lock:
            if path.endswith("/start"):
                claim_id = path.split("/")[-2]
                self.claims[claim_id]["status"] = "in_progress"
            elif path == "/api/model-usage":
                return FakeResponse({"status": "recorded"})
            elif "/items/" in path:
                claim_id = path.rsplit("/", 1)[-1]
                item = next(i for i in self.run["items"] if i["claim_id"] == claim_id)
                item["status"] = payload["status"]
            elif path.endswith("/complete"):
                self.run["status"] = "complete"
                self.run["summary"] = payload["message"]
            return FakeResponse({"status": "ok"})


def test_dispatcher_fans_out_oldest_claims_with_bounded_concurrency(monkeypatch):
    claims = [
        {"claim_id": f"C{i}", "status": "waiting", "submitted_on": f"2026-01-0{i}"}
        for i in range(1, 6)
    ]
    run = {
        "run_id": "run-1",
        "status": "in_progress",
        "items": [
            {"claim_id": claim["claim_id"], "description": "Review", "status": "to_do"}
            for claim in claims
        ],
    }
    fake = FakeBackend(claims, run)
    monkeypatch.setattr(dispatcher, "backend", lambda: fake)
    fake_model = SimpleNamespace(model_name="openai/gpt-6-luna")
    monkeypatch.setattr(dispatcher.agent, "model", lambda: fake_model)
    active = 0
    maximum = 0
    guard = threading.Lock()

    def work(_claim_id, _llm, _thread_id, run_id=None, evaluation=False):
        nonlocal active, maximum
        assert run_id == "run-1"
        assert not evaluation
        with guard:
            active += 1
            maximum = max(maximum, active)
        time.sleep(0.02)
        with guard:
            active -= 1
        return "done"

    monkeypatch.setattr(dispatcher.agent, "work_claim", work)
    result = dispatcher.dispatch("run-1", 2)
    assert len(result["worked"]) == 5
    assert maximum == 2
    assert all(item["status"] == "in_progress" for item in run["items"])
    assert run["status"] == "complete"


def test_dispatcher_does_not_send_claim_held_for_signoff(monkeypatch):
    claim = {
        "claim_id": "C1",
        "status": "waiting_for_signoff",
        "submitted_on": "2026-01-01",
    }
    run = {"run_id": "run-2", "items": [{"claim_id": "C1", "status": "to_do"}]}
    fake = FakeBackend([claim], run)
    monkeypatch.setattr(dispatcher, "backend", lambda: fake)
    monkeypatch.setattr(dispatcher.agent, "work_claim", lambda *_args, **_kwargs: None)
    result = dispatcher.work_one({"run_id": "run-2", "claims": [claim]})
    assert result == {"results": ["C1"]}
    assert run["items"][0]["status"] == "handler"
