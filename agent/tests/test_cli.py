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
