"""Tests for claims data and payment controls."""

from concurrent.futures import ThreadPoolExecutor
from importlib import import_module

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy.pool import QueuePool

from backend import auth, main
from backend.database import create_database
from backend.payout import Line, work_out_payout

client = TestClient(main.app)
get_handler = main.get_handler
AUTH_HANDLER = {
    "handler_id": "HND-01",
    "name": "Dana Whitfield",
    "email": "dana.whitfield@undercover.example",
    "can_approve_over_limit": True,
}
MARCUS_EMAIL = "marcus.oyelaran@undercover.example"


@pytest.fixture(autouse=True)
def reset_data():
    main.app.dependency_overrides[get_handler] = lambda: AUTH_HANDLER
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
    client.post("/api/runs", json={"items": [], "concurrency": 3})
    main.seed()
    claim = client.get("/api/claims/CLM-1001").json()
    assert claim["status"] == "waiting"
    assert claim["attempts"] == 0
    assert client.get("/api/runs/current").json() is None
    assert "evals" not in repr(client.get("/api/claims").json()).lower()


def test_startup_seed_does_not_overwrite_persisted_claims_or_runs():
    client.post("/api/claims/CLM-1001/start")
    run = client.post("/api/runs", json={"items": [], "concurrency": 3}).json()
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


def test_dispatch_handoffs_allow_remote_database_startup_time(monkeypatch):
    calls = []

    class Accepted:
        status_code = 200
        is_error = False

        def json(self):
            return {"run_id": "run-live", "status": "in_progress"}

    def accept(url, **kwargs):
        calls.append((url, kwargs))
        return Accepted()

    monkeypatch.setattr(main.httpx, "post", accept)
    assert (
        main.start_dispatch(main.DispatchStart(concurrency=3), AUTH_HANDLER)["status"]
        == "in_progress"
    )
    assert calls[-1][1]["timeout"] == 30
    assert (
        main.start_evaluation(
            main.EvaluationStart(dataset="held_out", size="tiny", concurrency=5),
            AUTH_HANDLER,
        )["status"]
        == "in_progress"
    )
    assert calls[-1][1]["timeout"] == 60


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
    assert payment.json()["paid_by"] == "Dana Whitfield"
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


def test_handler_authentication_and_over_limit_permission():
    main.app.dependency_overrides.pop(get_handler)
    assert client.get("/api/auth/me").status_code == 401
    main.app.dependency_overrides[get_handler] = lambda: AUTH_HANDLER
    decide("CLM-1001", "approve", 1200)
    AUTH_HANDLER["can_approve_over_limit"] = False
    response = client.post("/api/claims/CLM-1001/signoff")
    AUTH_HANDLER["can_approve_over_limit"] = True
    assert response.status_code == 403


def test_supabase_token_signature_audience_and_handler_resolution(monkeypatch):
    main.app.dependency_overrides.pop(get_handler)
    monkeypatch.setenv("VITE_SUPABASE_URL", "https://auth.example")
    private_key = ec.generate_private_key(ec.SECP256R1())

    class PublicKeys:
        def get_signing_key_from_jwt(self, token):
            return type("SigningKey", (), {"key": private_key.public_key()})()

    monkeypatch.setattr(auth, "_jwks_client", lambda _: PublicKeys())

    def token(audience: str, email: str = AUTH_HANDLER["email"]) -> str:
        return jwt.encode(
            {"aud": audience, "email": email},
            private_key,
            algorithm="ES256",
            headers={"kid": "test-key"},
        )

    valid = client.get(
        "/api/auth/me", headers={"Authorization": f"Bearer {token('authenticated')}"}
    )
    assert valid.status_code == 200
    assert valid.json()["name"] == "Dana Whitfield"
    marcus = client.get(
        "/api/auth/me",
        headers={"Authorization": f"Bearer {token('authenticated', MARCUS_EMAIL)}"},
    )
    assert marcus.status_code == 200
    assert marcus.json()["can_approve_over_limit"] is False
    assert (
        client.get(
            "/api/auth/me", headers={"Authorization": f"Bearer {token('wrong')}"}
        ).status_code
        == 401
    )
    assert (
        client.get(
            "/api/auth/me", headers={"Authorization": "Bearer invalid-token"}
        ).status_code
        == 401
    )
    assert client.post("/api/claims/CLM-1001/start").status_code == 200
    assert client.post("/api/claims/CLM-1002/work").status_code == 401
    assert client.post("/api/dispatch", json={"concurrency": 3}).status_code == 401
    assert (
        client.post(
            "/api/evaluations/start",
            json={"dataset": "queue", "size": "tiny", "concurrency": 3},
        ).status_code
        == 401
    )
    claim_decision = client.post(
        "/api/claims/CLM-1001/decision",
        json={
            "decision": "approve",
            "payout": 1200,
            "reason": "Section 3 supports this claim. The receipts support the amount.",
        },
    )
    assert claim_decision.status_code == 200
    refused = client.post(
        "/api/claims/CLM-1001/signoff",
        headers={"Authorization": f"Bearer {token('authenticated', MARCUS_EMAIL)}"},
    )
    assert refused.status_code == 403
    main.app.dependency_overrides[get_handler] = lambda: AUTH_HANDLER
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
            ],
            "concurrency": 3,
        },
    ).json()
    assert [item["claim_id"] for item in created["items"]] == ["CLM-1002", "CLM-1001"]
    updated = client.post(
        f"/api/runs/{created['run_id']}/items/CLM-1002", json={"status": "done"}
    ).json()
    assert updated["items"][0]["status"] == "done"
    current = client.get("/api/runs/current").json()
    assert current["run_id"] == updated["run_id"]
    assert current["model_cost"] == 0
    assert current["work_seconds"] == 0
    assert (
        client.post(
            f"/api/runs/{created['run_id']}/complete", json={"message": "Two reviewed."}
        ).json()["status"]
        == "complete"
    )


def test_model_usage_is_attributed_and_included_in_run_totals():
    run = client.post(
        "/api/runs",
        json={
            "items": [{"claim_id": "CLM-1001", "description": "Review"}],
            "concurrency": 3,
        },
    ).json()
    response = client.post(
        "/api/model-usage",
        json={
            "claim_id": "CLM-1001",
            "run_id": run["run_id"],
            "model": "openai/gpt-6-luna",
            "input_tokens": 100,
            "output_tokens": 20,
            "cost": 0.03,
            "seconds": 4.5,
        },
    )
    assert response.json() == {"status": "recorded"}
    current = client.get("/api/runs/current").json()
    assert current["model_cost"] == 0.03
    assert current["work_seconds"] == 4.5


def test_model_usage_stores_standalone_call_without_a_run():
    response = client.post(
        "/api/model-usage",
        json={
            "claim_id": "CLM-1001",
            "run_id": None,
            "model": "openai/gpt-6-luna",
            "input_tokens": 12,
            "output_tokens": 5,
            "cost": 0.01,
            "seconds": 1.0,
        },
    )
    assert response.status_code == 200
    assert client.get("/api/runs/current").json() is None


def test_tiny_evaluation_uses_isolated_copies_and_scores_from_private_labels():
    queue_count = len(client.get("/api/claims").json())
    created = client.post(
        "/api/evaluations/create",
        json={"dataset": "queue", "size": "tiny", "concurrency": 3},
    )
    assert created.status_code == 200
    evaluation_id = created.json()["run_id"]
    copies = client.get(f"/api/evaluations/{evaluation_id}/claims").json()
    assert len(copies) == 5
    assert len(client.get("/api/claims").json()) == queue_count
    assert (
        "handler_decision"
        not in client.get(f"/api/claims/{copies[0]['claim_id']}").json()
    )
    assert (
        client.post(
            "/api/evaluations/create",
            json={"dataset": "held_out", "size": "tiny", "concurrency": 5},
        ).status_code
        == 409
    )

    for copy in copies:
        claim_id = copy["claim_id"]
        assert client.post(f"/api/claims/{claim_id}/start").status_code == 200
        scored = client.get(f"/api/evaluations/{evaluation_id}").json()
        expected = next(
            item["handler"]
            for item in scored["claims"]
            if item["claim"]["claim_id"] == claim_id
        )
        decided = client.post(
            f"/api/claims/{claim_id}/decision",
            json={
                "decision": expected["decision"],
                "payout": expected["payout"],
                "reason": (
                    "Section 3 supports this outcome. "
                    "The claim record supports the amount."
                ),
            },
        )
        assert decided.status_code == 200

    result = client.get(f"/api/evaluations/{evaluation_id}").json()
    assert result["metrics"]["decision_accuracy"] == 1
    assert result["metrics"]["accuracy"] == 1
    assert result["metrics"]["cost_of_mistakes"] == 0
    assert (
        client.post(
            f"/api/claims/{copies[0]['claim_id']}/signoff", json={"handler": "Dana"}
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"/api/claims/{copies[0]['claim_id']}/pay", json={"amount": 0}
        ).status_code
        == 409
    )
    assert len(client.get("/api/claims").json()) == queue_count
    client.post(f"/api/runs/{evaluation_id}/complete", json={"message": "Done."})
    held_out = client.post(
        "/api/evaluations/create",
        json={"dataset": "held_out", "size": "tiny", "concurrency": 5},
    ).json()
    held_out_copies = client.get(f"/api/evaluations/{held_out['run_id']}/claims").json()
    assert len(held_out_copies) == 5
    assert all(copy["evaluation_id"] == held_out["run_id"] for copy in held_out_copies)
    assert len(client.get("/api/claims").json()) == queue_count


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


def test_instructions_expose_claim_prompt_only():
    instructions = client.get("/api/instructions").json()
    assert "claims manual" in instructions["claim_instructions"]
    assert "queue_instructions" not in instructions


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
