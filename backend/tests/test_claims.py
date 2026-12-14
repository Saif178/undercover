"""Tests for claims data and payment controls."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from backend import main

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
        == "decided"
    )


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
    assert (
        client.post("/api/claims/CLM-1001/pay", json={"amount": 1200}).json()[
            "paid_amount"
        ]
        == 1200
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
