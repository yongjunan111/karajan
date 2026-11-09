"""No filesystem writes/deletes, real CLI, tmux or inference processes."""

import sys
import pytest
from lib import dispatch, worker_launch, cli_latest, cli_preflight, config, sessions


def blocked(*a, **k):
    raise ValueError("official latest unavailable or mismatched")


@pytest.mark.parametrize("failure", [True, False])
def test_direct_launcher_gate_before_claim_and_inference(monkeypatch, failure):
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "worker_launch.py",
            "/bootstrap.md",
            "--session-id",
            "session",
            "--attempt-token",
            "token",
        ],
    )
    monkeypatch.setattr(worker_launch.os.path, "isfile", lambda *a: True)
    monkeypatch.setattr(
        config, "load_config", lambda: {"worker": {"claude_bin": "/explicit/claude"}}
    )
    monkeypatch.setattr(worker_launch, "build_cmd", lambda *a: ["/explicit/claude", "prompt"])
    gate = []
    claims = []
    processes = []
    finished = []
    unstarted = []

    def preflight(*a):
        gate.append(a)
        if failure:
            blocked()
        return {"cli": {"version": "9.8.7"}, "official_latest": {"version": "9.8.7"}}

    monkeypatch.setattr(cli_latest, "preflight_cli", preflight)
    monkeypatch.setattr(sessions, "claim_worker_attempt", lambda *a: claims.append(a) or True)
    monkeypatch.setattr(sessions, "fail_unstarted_attempt", lambda *a: unstarted.append(a) or True)
    monkeypatch.setattr(sessions, "acknowledge_worker", lambda *a: None)
    monkeypatch.setattr(sessions, "finish_worker_attempt", lambda *a: finished.append(a))

    class FakeProcess:
        pid = 123

        def __init__(self, cmd, **kwargs):
            assert kwargs["env"]["DISABLE_AUTOUPDATER"] == "1"
            processes.append(cmd)

        def wait(self):
            return 0

    monkeypatch.setattr(worker_launch.subprocess, "Popen", FakeProcess)
    assert worker_launch.main() == (127 if failure else 0)
    assert len(unstarted) == (1 if failure else 0)
    assert len(gate) == (1 if failure else 2)
    assert len(claims) == len(processes) == len(finished) == (0 if failure else 1)


def test_dispatch_gate_before_worker_reservation_or_send(monkeypatch):
    monkeypatch.setattr(dispatch.os.path, "isfile", lambda *a: True)
    monkeypatch.setattr(dispatch, "_pane_has_worker", lambda *a: False)
    monkeypatch.setattr(dispatch, "_is_safe_tmux_target", lambda *a: True)
    monkeypatch.setattr(dispatch, "_tmux_target_exists", lambda *a: True)
    monkeypatch.setattr(
        dispatch, "load_config", lambda: {"worker": {"claude_bin": "/explicit/claude"}}
    )
    monkeypatch.setattr(cli_latest, "preflight_cli", blocked)
    monkeypatch.setattr(
        dispatch, "prepare_worker_attempt", lambda *a: pytest.fail("No reservation")
    )
    monkeypatch.setattr(dispatch, "_tmux_send_keys", lambda *a: pytest.fail("No tmux command"))
    status, reason = dispatch._launch_worker("pane", "session", "/bootstrap.md")
    assert status == "failed" and "latest CLI preflight blocked" in reason


def test_shared_gate_rejects_path_default_without_lookup(monkeypatch):
    monkeypatch.setattr(
        cli_latest, "require_latest", lambda *a: pytest.fail("Path must fail first")
    )
    with pytest.raises(ValueError, match="absolute"):
        cli_latest.preflight_cli("claude", "claude")


def test_running_worker_cannot_be_reused_for_inference(monkeypatch):
    monkeypatch.setattr(dispatch, "_is_safe_tmux_target", lambda *a: True)
    monkeypatch.setattr(dispatch, "_tmux_target_exists", lambda *a: True)
    monkeypatch.setattr(
        dispatch, "load_config", lambda: {"worker": {"claude_bin": "/explicit/claude"}}
    )
    monkeypatch.setattr(cli_latest, "preflight_cli", lambda *a: {"cli": {"version": "9.8.7"}})
    monkeypatch.setattr(dispatch.os.path, "isfile", lambda *a: True)
    monkeypatch.setattr(dispatch, "_pane_has_worker", lambda *a: True)
    monkeypatch.setattr(
        dispatch, "prepare_worker_attempt", lambda *a: pytest.fail("No reservation")
    )
    monkeypatch.setattr(
        dispatch, "_tmux_send_keys", lambda *a: pytest.fail("No prompt to existing worker")
    )
    assert dispatch._launch_worker("pane", "session", "/bootstrap.md")[0] == "failed"
