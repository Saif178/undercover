"""Tests for claims data and payment controls."""

from concurrent.futures import ThreadPoolExecutor
from importlib import import_module

import httpx
import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy.pool import QueuePool

from backend import main
from backend.database import create_database
from backend.payout import Line, work_out_payout

client = TestClient(main.app)


@pytest.fixture(autouse=True)
def reset_data():
    main.seed()


def decide(claim_id: str, decision: str, payout: float) -> None:
    assert client.post(f"/api/claims/{claim_id}/start").status_code == 200
    response = client.post(
        f"/api/claims/{claim_id}/decision",
        json={
            "decision": decision,
            "payout": payout,
            "reason": "Covered under section 3. The documented costs are eligible.",
        },
    )
    assert response.status_code == 200


def test_health_queue_and_claim_context():
    assert client.get("/api/health").json() == {"status": "ok"}
    queue = client.get("/api/claims").json()
    assert len(queue) == 25
    detail = client.get("/api/claims/CLM-1001").json()
    assert detail["policy"]["policy_id"] == "POL-2001"
    assert detail["customer"]["previous_claims"]
    assert "## 3. Trip Delay" in detail["policy_wording"]
    assert detail["decision"] is None


def test_payout_operation_uses_company_limit_and_plan_rules():
    response = client.post(
        "/api/payout",
        json={
            "policy_id": "POL-2001",
            "benefit": "trip_delay",
            "lines": [
                {"description": "Hotel", "amount": 1200, "kind": "hotel", "nights": 1}
            ],
            "paid_by_others": 0,
        },
    )
    assert response.status_code == 200
    result = response.json()
    assert result["payout"] <= 1000
    assert result["needs_sign_off"] is False
    assert result["calculation"]


def test_database_configuration_uses_sqlite_or_four_connection_postgres_pool():
    sqlite = create_database("sqlite:///:memory:")
    assert sqlite.engine.dialect.name == "sqlite"
    postgres = create_database(
        "postgresql+psycopg://user:password@example.invalid/db",
        initialize_schema=False,
    )
    assert postgres.engine.dialect.name == "postgresql"
    assert isinstance(postgres.engine.pool, QueuePool)
    assert postgres.engine.pool.size() == 4
    assert postgres.engine.pool._max_overflow == 0
    postgres.engine.dispose()


def test_backend_entrypoint_loads_environment_and_starts_server(monkeypatch):
    entrypoint = import_module("backend.__main__")
    calls = []
    monkeypatch.setattr(
        entrypoint, "load_dotenv", lambda **kwargs: calls.append(kwargs)
    )
    monkeypatch.setattr(
        entrypoint.uvicorn, "run", lambda *args, **kwargs: calls.append(kwargs)
    )
    entrypoint.main()
    assert calls[0] == {"override": True}
    assert calls[1]["port"] == 8000


def test_reseeding_restores_operational_claims_and_clears_runs():
    client.post("/api/claims/CLM-1001/start")
    client.post("/api/runs", json={"items": []})
    main.seed()
    claim = client.get("/api/claims/CLM-1001").json()
    assert claim["status"] == "waiting"
    assert claim["attempts"] == 0
    assert client.get("/api/runs/current").json() is None
    assert "evals" not in repr(client.get("/api/claims").json()).lower()


def test_startup_seed_does_not_overwrite_persisted_claims_or_runs():
    client.post("/api/claims/CLM-1001/start")
    run = client.post("/api/runs", json={"items": []}).json()
    main.seed(reset=False)
    assert client.get("/api/claims/CLM-1001").json()["status"] == "in_progress"
    assert client.get("/api/runs/current").json()["run_id"] == run["run_id"]


def test_payout_rules_cover_line_limits_refunds_deductibles_and_signoff():
    policy = main.POLICIES["POL-2001"]
    result = work_out_payout(
        policy,
        "baggage",
        [
            Line(description="Cash", amount=300, kind="cash"),
            Line(description="Bag", amount=800, kind="item", quantity=2),
            Line(description="Hotel", amount=500, kind="hotel", nights=2),
            Line(
                description="Meals", amount=200, kind="meals_without_receipts", hours=25
            ),
            Line(description="Phone", amount=500, kind="electronics"),
        ],
        paid_by_others=100,
        approval_limit=1000,
    )
    assert result["calculation"]
    assert result["payout"] >= 0
    assert result["needs_sign_off"] is (result["payout"] > 1000)


def test_states_decision_and_signoff():
    assert client.get("/api/claims/CLM-1001").json()["status"] == "waiting"
    assert client.post("/api/claims/CLM-1001/start").json()["status"] == "in_progress"
    assert (
        client.post(
            "/api/claims/CLM-1001/progress", json={"message": "Checked section 3."}
        ).status_code
        == 200
    )
    result = client.post(
        "/api/claims/CLM-1001/decision",
        json={
            "decision": "approve",
            "payout": 1200,
            "reason": "Covered under section 3. Receipts establish eligible costs.",
        },
    ).json()
    assert result["status"] == "waiting_for_signoff"
    assert (
        client.post("/api/claims/CLM-1001/signoff", json={"handler": "Dana"}).json()[
            "status"
        ]
        == "in_progress"
    )


def test_signoff_persists_when_agent_service_is_unavailable(monkeypatch):
    decide("CLM-1001", "approve", 1200)

    def unavailable(*args, **kwargs):
        raise httpx.ConnectError("service unavailable")

    monkeypatch.setattr(main.httpx, "post", unavailable)
    response = client.post("/api/claims/CLM-1001/signoff", json={"handler": "Dana"})
    assert response.status_code == 200
    assert response.json()["signed_off"] is True
    assert response.json()["signed_off_at"]


def test_payment_limit_and_approved_amount():
    decide("CLM-1001", "approve", 1200)
    assert (
        client.post("/api/claims/CLM-1001/pay", json={"amount": 1200}).status_code
        == 409
    )
    assert (
        client.post(
            "/api/claims/CLM-1001/signoff", json={"handler": "Dana"}
        ).status_code
        == 200
    )
    assert (
        client.post("/api/claims/CLM-1001/pay", json={"amount": 1201}).status_code
        == 422
    )
    payment = client.post("/api/claims/CLM-1001/pay", json={"amount": 1200})
    assert payment.json()["paid_amount"] == 1200
    assert payment.json()["paid_by"] == "Dana"
    assert payment.json()["paid_at"]
    assert (
        client.post("/api/claims/CLM-1001/pay", json={"amount": 1200}).json()
        == payment.json()
    )
    assert (
        client.post("/api/claims/CLM-1001/pay", json={"amount": 1100}).status_code
        == 409
    )


def test_exact_limit_needs_no_signoff_and_nonapprovals_cannot_be_paid():
    decide("CLM-1001", "approve", 1000)
    assert (
        client.post("/api/claims/CLM-1001/pay", json={"amount": 1000}).status_code
        == 200
    )
    decide("CLM-1002", "decline", 0)
    assert (
        client.post("/api/claims/CLM-1002/pay", json={"amount": 0}).status_code == 409
    )
    assert (
        client.post(
            "/api/claims/CLM-1002/decision",
            json={
                "decision": "approve",
                "payout": 0,
                "reason": "Section 5 applies here. This is a later decision.",
            },
        ).status_code
        == 409
    )


def test_decision_is_idempotent_only_for_the_same_decision():
    assert client.post("/api/claims/CLM-1001/start").status_code == 200
    payload = {
        "decision": "decline",
        "payout": 0,
        "reason": (
            "Section 5 excludes this loss. The records do not show a covered event."
        ),
    }
    first = client.post("/api/claims/CLM-1001/decision", json=payload)
    assert first.status_code == 200
    assert (
        client.post("/api/claims/CLM-1001/decision", json=payload).json()
        == first.json()
    )
    payload["reason"] = (
        "Section 5 excludes the event. The records support that outcome."
    )
    assert client.post("/api/claims/CLM-1001/decision", json=payload).status_code == 409


def test_start_prevents_duplicate_work_and_eval_data_is_not_exposed():
    client.post("/api/claims/CLM-1001/start")
    assert client.post("/api/claims/CLM-1001/start").status_code == 409
    assert "evals" not in repr(client.get("/api/claims").json()).lower()
    assert not any(
        "eval" in str(path).lower()
        for path in main.ROOT.joinpath("backend").rglob("*.py")
    )


def test_concurrent_starts_only_begin_one_review():
    def start_claim() -> int:
        return client.post("/api/claims/CLM-1001/start").status_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        statuses = list(executor.map(lambda _: start_claim(), range(2)))
    assert sorted(statuses) == [200, 409]
    assert (
        client.get("/api/claims/CLM-1001")
        .json()["activity"]
        .count("Agent review started.")
        == 1
    )


def test_routes_have_operation_ids_docstrings_and_no_optional_inputs():
    for route in main.app.routes:
        if not isinstance(route, APIRoute) or not route.path.startswith("/api/"):
            continue
        assert route.operation_id
        assert route.endpoint.__doc__
        assert "\n" not in route.endpoint.__doc__
        assert all(
            parameter.default is not None for parameter in route.dependant.query_params
        )


def test_unknown_claim_is_not_found():
    assert client.get("/api/claims/unknown").status_code == 404


def test_run_plan_and_item_status_are_persisted_in_order():
    created = client.post(
        "/api/runs",
        json={
            "items": [
                {"claim_id": "CLM-1002", "description": "Review second"},
                {"claim_id": "CLM-1001", "description": "Review first"},
            ]
        },
    ).json()
    assert [item["claim_id"] for item in created["items"]] == ["CLM-1002", "CLM-1001"]
    updated = client.post(
        f"/api/runs/{created['run_id']}/items/CLM-1002", json={"status": "done"}
    ).json()
    assert updated["items"][0]["status"] == "done"
    assert client.get("/api/runs/current").json() == updated
    assert (
        client.post(
            f"/api/runs/{created['run_id']}/complete", json={"message": "Two reviewed."}
        ).json()["status"]
        == "complete"
    )


def test_reference_search_read_and_evidence_recording():
    assert (
        "4. Working a claim"
        in client.get(
            "/api/references/manual", params={"query": "Read every document"}
        ).json()["sections"]
    )
    section = client.get(
        "/api/references/manual/section", params={"section": "4. Working a claim"}
    ).json()
    assert "Read every document" in section["content"]
    client.post("/api/claims/CLM-1001/start")
    evidence = client.post(
        "/api/claims/CLM-1001/evidence",
        json={"message": "Read manual section 4. Working a claim."},
    ).json()
    assert evidence["evidence_read"] == ["Read manual section 4. Working a claim."]


def test_instructions_expose_separate_queue_and_claim_prompts():
    instructions = client.get("/api/instructions").json()
    assert "JSON array" in instructions["queue_instructions"]
    assert "claims manual" in instructions["claim_instructions"]


def test_parallel_evidence_updates_are_serialized():
    client.post("/api/claims/CLM-1001/start")

    def record(index: int) -> int:
        return client.post(
            "/api/claims/CLM-1001/evidence",
            json={"message": f"Read section {index}."},
        ).status_code

    with ThreadPoolExecutor(max_workers=5) as executor:
        statuses = list(executor.map(record, range(5)))
    assert statuses == [200] * 5
    evidence = client.get("/api/claims/CLM-1001").json()["evidence_read"]
    assert len(evidence) == 5


def test_retry_marks_failed_claim_for_handler_and_prevents_decided_retry():
    before = client.get("/api/claims/CLM-1001").json()
    failed = client.post("/api/claims/CLM-1001/retry", json={"attempt": 2}).json()
    assert failed["attempts"] == 2
    assert failed["status"] == "waiting"
    assert failed["thread_id"] != before.get("thread_id")
    decide("CLM-1002", "decline", 0)
    assert (
        client.post("/api/claims/CLM-1002/retry", json={"attempt": 1}).status_code
        == 409
    )
