"""Tests for the agent module entry point."""

import runpy

from agent import main


def test_package_entry_point_calls_main(monkeypatch):
    called = False

    def stub_main() -> None:
        nonlocal called
        called = True

    monkeypatch.setattr(main, "main", stub_main)
    runpy.run_module("agent.__main__", run_name="agent_cli_test")
    assert called


def test_cli_runs_full_and_capped_queues(monkeypatch):
    calls = []
    monkeypatch.setattr(main, "run_queue", lambda limit: calls.append(limit) or "done")
    monkeypatch.setattr(main.sys, "argv", ["agent"])
    main.main()
    monkeypatch.setattr(main.sys, "argv", ["agent", "--limit", "5"])
    main.main()
    assert calls == [None, 5]


def test_cli_runs_one_named_claim(monkeypatch):
    calls = []
    monkeypatch.setattr(
        main, "run", lambda claim_id, thread_id: calls.append(claim_id) or "done"
    )
    monkeypatch.setattr(main.sys, "argv", ["agent", "CLM-1001"])
    main.main()
    assert calls == ["CLM-1001"]
