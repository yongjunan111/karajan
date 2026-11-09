"""A sent command is not a started worker; attempts are fenced and recoverable."""

import argparse
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock
from unittest import mock

import pytest

from lib import dispatch, sessions, storage
from tests.test_session_upsert_target import _make_args
from tests.test_dispatch_exact_target import FreshDispatchTestBase
from tests.test_dispatch_reuse_race import _build_session_state

REAL_LAUNCH = dispatch._launch_worker


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    state = tmp_path / "state"
    for name, path in {
        "ORCHESTRATOR_DIR": state,
        "RUNTIME_DIR": state / "runtime",
        "SESSIONS_DIR": state / "runtime" / "sessions",
    }.items():
        path.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(storage, name, str(path))
    monkeypatch.setattr(dispatch, "LOCKS_DIR", str(state / "runtime" / "locks"))
    monkeypatch.setenv("KARAJAN_STATE_ROOT", str(state))
    token = "11111111-1111-4111-8111-111111111111"
    s = {
        "id": "worker-session",
        "peer_id": "worker-a",
        "room_id": "room-a",
        "handoff_id": "task-a",
        "cwd": str(tmp_path),
        "status": "busy",
        "tmux_session": "worker",
        "tmux_target": "%1",
        "dirty": False,
        "launch_attempt": {"token": token, "state": "starting", "handoff_id": "task-a"},
        "launch_attempts": [],
    }
    storage.write_state(storage.session_path(s["id"]), {"session": s})
    return s


def test_duplicate_or_stale_launcher_cannot_start(runtime):
    claim = getattr(sessions, "claim_worker_attempt", None)
    assert callable(claim)
    assert claim(runtime["id"], runtime["launch_attempt"]["token"], os.getpid())
    assert not claim(runtime["id"], runtime["launch_attempt"]["token"], os.getpid())
    assert not claim(runtime["id"], "different-token", os.getpid())


def test_upsert_cannot_reset_or_rebind_managed_attempt(runtime):
    before = Path(storage.session_path(runtime["id"])).read_bytes()
    with pytest.raises(SystemExit):
        sessions.cmd_session_upsert(_make_args(runtime["id"], status="idle"))
    assert Path(storage.session_path(runtime["id"])).read_bytes() == before


def test_heartbeat_preserves_attempt_and_binding(runtime):
    sessions.cmd_session_upsert(_make_args(runtime["id"], heartbeat_at="2030-01-01T00:00:00Z"))
    current = storage.read_state(storage.session_path(runtime["id"]))["session"]
    assert current["launch_attempt"] == runtime["launch_attempt"]
    assert current["handoff_id"] == "task-a"


def test_stale_parent_cannot_prepare_fail_or_stamp_newer_attempt(runtime):
    old_token = runtime["launch_attempt"]["token"]
    runtime["launch_attempt"] = {"token": "new-token", "state": "reserved", "handoff_id": "task-b"}
    runtime["handoff_id"] = "task-b"
    path = Path(storage.session_path(runtime["id"]))
    storage.write_state(str(path), {"session": runtime})
    before = path.read_bytes()
    with pytest.raises(ValueError):
        sessions.prepare_worker_attempt(runtime["id"], old_token)
    assert sessions.fail_unstarted_attempt(runtime["id"], old_token, "old failure") is False
    dispatch._update_last_launch_status(runtime["id"], "degraded", old_token)
    assert path.read_bytes() == before


def test_release_refuses_running_worker_and_preserves_binding(runtime, monkeypatch):
    release = getattr(sessions, "cmd_session_release", None)
    assert callable(release)
    monkeypatch.setattr(
        dispatch, "_idle_shell_ready", lambda *args: (False, "worker still running"), raising=False
    )
    monkeypatch.setattr(dispatch, "_pane_presence", lambda *args: "unknown")
    before = Path(storage.session_path(runtime["id"])).read_bytes()
    with pytest.raises(SystemExit):
        release(argparse.Namespace(session_id=runtime["id"]))
    assert Path(storage.session_path(runtime["id"])).read_bytes() == before


def test_release_fences_queued_command_and_clears_binding(runtime, monkeypatch):
    release = getattr(sessions, "cmd_session_release", None)
    assert callable(release)
    monkeypatch.setattr(dispatch, "_idle_shell_ready", lambda *args: (True, ""), raising=False)
    release(argparse.Namespace(session_id=runtime["id"]))
    current = storage.read_state(storage.session_path(runtime["id"]))["session"]
    assert current["status"] == "idle"
    assert current["handoff_id"] is None
    assert current["launch_attempt"]["state"] == "released"
    assert not sessions.claim_worker_attempt(
        runtime["id"], runtime["launch_attempt"]["token"], os.getpid()
    )


@pytest.mark.parametrize(
    "executable,exit_code,state",
    [("success", 0, "stopped"), ("failure", 1, "failed"), ("missing", 127, "failed")],
)
def test_real_launcher_reports_child_start_and_exit(
    runtime, tmp_path, executable, exit_code, state
):
    fake = tmp_path / "fake-worker"
    if executable != "missing":
        fake.write_text(
            f"#!{sys.executable}\nimport sys\nif '--version' in sys.argv:\n print('9.8.7 (Claude Code)'); sys.exit(0)\nsys.exit({exit_code})\n"
        )
        fake.chmod(0o755)
    storage.write_state(
        str(Path(storage.ORCHESTRATOR_DIR) / "config.yaml"), {"worker": {"claude_bin": str(fake)}}
    )
    packet = tmp_path / "packet.md"
    packet.write_text("fake assignment")
    result = subprocess.run(
        [
            sys.executable,
            str(Path(storage.REPO_ROOT) / "tests" / "helpers" / "offline_worker_launcher.py"),
            str(packet),
            "--session-id",
            runtime["id"],
            "--attempt-token",
            runtime["launch_attempt"]["token"],
        ],
        capture_output=True,
        text=True,
        env=os.environ.copy(),
        cwd=tmp_path,
        timeout=10,
    )
    assert result.returncode == exit_code, result.stderr
    current = storage.read_state(storage.session_path(runtime["id"]))["session"]
    assert current["launch_attempt"]["state"] == state
    assert current["status"] == "offline"
    if executable == "missing":
        assert current["launch_attempt"]["reason"]
        assert "worker_pid" not in current["launch_attempt"]
    else:
        assert current["launch_attempt"]["exit_code"] == exit_code
    if executable != "missing":
        assert current["launch_attempt"]["worker_pid"] > 0
        assert current["launch_attempt"]["running_at"]


def test_stale_real_launcher_never_executes_child(runtime, tmp_path):
    fake = tmp_path / "fake-worker"
    marker = tmp_path / "unexpected-worker-start"
    fake.write_text(
        f"#!{sys.executable}\nimport sys\nfrom pathlib import Path\nif '--version' in sys.argv:\n print('9.8.7 (Claude Code)'); sys.exit(0)\nPath({str(marker)!r}).touch()\n"
    )
    fake.chmod(0o755)
    storage.write_state(
        str(Path(storage.ORCHESTRATOR_DIR) / "config.yaml"), {"worker": {"claude_bin": str(fake)}}
    )
    packet = tmp_path / "packet.md"
    packet.write_text("fake assignment")
    result = subprocess.run(
        [
            sys.executable,
            str(Path(storage.REPO_ROOT) / "tests" / "helpers" / "offline_worker_launcher.py"),
            str(packet),
            "--session-id",
            runtime["id"],
            "--attempt-token",
            "wrong-token",
        ],
        capture_output=True,
        text=True,
        env=os.environ.copy(),
        cwd=tmp_path,
        timeout=10,
    )
    assert result.returncode != 0
    assert not marker.exists()
    current = storage.read_state(storage.session_path(runtime["id"]))["session"]
    assert "worker_pid" not in current["launch_attempt"]


@pytest.mark.parametrize(
    "presence,allowed", [("missing", True), ("unknown", False), ("alive", False)]
)
def test_dead_pane_release_requires_known_stopped_attempt(runtime, monkeypatch, presence, allowed):
    runtime["launch_attempt"]["state"] = "failed"
    runtime["status"] = "offline"
    storage.write_state(storage.session_path(runtime["id"]), {"session": runtime})
    monkeypatch.setattr(dispatch, "_idle_shell_ready", lambda *args: (False, "no idle shell"))
    monkeypatch.setattr(dispatch, "_pane_presence", lambda *args: presence)
    if not allowed:
        with pytest.raises(SystemExit):
            sessions.cmd_session_release(argparse.Namespace(session_id=runtime["id"]))
        return
    sessions.cmd_session_release(argparse.Namespace(session_id=runtime["id"]))
    s = storage.read_state(storage.session_path(runtime["id"]))["session"]
    assert s["status"] == "offline"
    assert s["handoff_id"] is None
    assert s["launch_attempt"]["state"] == "released"
    assert s["launch_attempt"]["outcome"] == "failed"


@pytest.mark.parametrize(
    "inventory,expected",
    [
        ("%1\n%20\n", "missing"),
        ("%1\n%2\n", "alive"),
        ("", "missing"),
        ("%1\nnot-a-pane\n", "unknown"),
        ("%1\n\n%2\n", "unknown"),
    ],
)
def test_pane_presence_uses_validated_exact_inventory(monkeypatch, inventory, expected):
    def observe(command, **kwargs):
        # Real tmux can return success + empty output for a missing display target.
        stdout = inventory if command[1] == "list-panes" else ""
        return argparse.Namespace(returncode=0, stdout=stdout, stderr="")

    run = Mock(side_effect=observe)
    monkeypatch.setattr(dispatch.subprocess, "run", run)
    assert dispatch._pane_presence("%2") == expected
    run.assert_called_once_with(
        ["tmux", "list-panes", "-a", "-F", "#{pane_id}"],
        capture_output=True,
        text=True,
        timeout=5,
    )


@pytest.mark.parametrize(
    "error,expected",
    [
        ("no server running on /tmp/private-socket", "missing"),
        ("no sessions", "missing"),
        ("permission denied", "unknown"),
        ("can't find pane: %2", "unknown"),
    ],
)
def test_pane_presence_inventory_errors_fail_closed(monkeypatch, error, expected):
    monkeypatch.setattr(
        dispatch.subprocess,
        "run",
        Mock(
            return_value=argparse.Namespace(
                returncode=1,
                stdout="",
                stderr=error,
            )
        ),
    )
    assert dispatch._pane_presence("%2") == expected


def test_dead_pane_release_handles_successful_empty_display(runtime, monkeypatch):
    runtime["launch_attempt"]["state"] = "failed"
    runtime["status"] = "offline"
    storage.write_state(storage.session_path(runtime["id"]), {"session": runtime})

    def observe(command, **kwargs):
        # The recorded pane has gone; another pane keeps the tmux server alive.
        stdout = "%999\n" if command[1] == "list-panes" else ""
        return argparse.Namespace(returncode=0, stdout=stdout, stderr="")

    monkeypatch.setattr(dispatch.subprocess, "run", Mock(side_effect=observe))
    sessions.cmd_session_release(argparse.Namespace(session_id=runtime["id"]))
    current = storage.read_state(storage.session_path(runtime["id"]))["session"]
    assert current["status"] == "offline"
    assert current["handoff_id"] is None
    assert current["launch_attempt"]["state"] == "released"


def test_lost_launcher_without_ack_is_not_released_as_idle(runtime, monkeypatch):
    runtime["launch_attempt"]["launcher_pid"] = 99999999
    storage.write_state(storage.session_path(runtime["id"]), {"session": runtime})
    monkeypatch.setattr(sessions, "_pid_alive", lambda _: False)
    monkeypatch.setattr(dispatch, "_idle_shell_ready", lambda *args: (True, ""))
    with pytest.raises(SystemExit):
        sessions.cmd_session_release(argparse.Namespace(session_id=runtime["id"]))
    assert (
        storage.read_state(storage.session_path(runtime["id"]))["session"]["handoff_id"] == "task-a"
    )


@pytest.mark.parametrize("command", ["claude", "python", "unknown", ""])
def test_non_shell_foreground_is_not_reusable(monkeypatch, command):
    monkeypatch.setattr(dispatch, "_tmux_pane_cwd", lambda _: (True, "/tmp"))
    run = Mock(return_value=argparse.Namespace(returncode=0, stdout=command))
    monkeypatch.setattr(dispatch.subprocess, "run", run)
    assert not dispatch._idle_shell_ready("%1", "/tmp")[0]


@pytest.mark.parametrize("changed", ["handoff", "room"])
def test_reservation_rechecks_authoritative_contract(runtime, monkeypatch, changed):
    monkeypatch.setattr(storage, "HANDOFFS_DIR", str(Path(storage.ORCHESTRATOR_DIR) / "handoffs"))
    monkeypatch.setattr(storage, "ROOMS_DIR", str(Path(storage.ORCHESTRATOR_DIR) / "rooms"))
    Path(storage.HANDOFFS_DIR).mkdir()
    Path(storage.room_dir("room-a")).mkdir(parents=True)
    handoff = {"handoff": {"id": "task-a", "room_id": "room-a", "status": "open"}}
    room = {"room": {"id": "room-a"}, "lifecycle": {}}
    storage.write_state(storage.handoff_path("task-a"), handoff)
    storage.write_state(storage.room_state_path("room-a"), room)
    if changed == "handoff":
        storage.write_state(
            storage.handoff_path("task-a"),
            {"handoff": {**handoff["handoff"], "status": "completed"}},
        )
    else:
        storage.write_state(
            storage.room_state_path("room-a"), {**room, "lifecycle": {"blocked_by": "operator"}}
        )
    with storage.transaction(), pytest.raises(ValueError, match="changed"):
        dispatch._validate_reservation_contract(handoff, room)


class TestManagedDispatch(FreshDispatchTestBase):
    def test_bootstrap_failure_is_recoverable_not_permanently_busy(self):
        self.tmux_exists_return = False
        with mock.patch.object(dispatch, "_launch_worker", REAL_LAUNCH):
            result = self._call_fresh()
        s = self._read_disk_state(result["session_id"])["session"]
        self.assertEqual(s["status"], "offline")
        self.assertEqual(s["launch_attempt"]["state"], "failed")
        self.assertEqual(s["handoff_id"], "hf-test")

    def test_running_ai_reuse_sends_no_hooks_and_preserves_state(self):
        snap = _build_session_state()
        path = self._write_disk_state(snap)
        before = Path(path).read_bytes()
        with mock.patch.object(dispatch, "_idle_shell_ready", return_value=(False, "running AI")):
            result = self._call_reuse(snap)
        self.assertFalse(result["ok"])
        self.assertEqual(Path(path).read_bytes(), before)
        self.assertEqual(self.inject_calls, [])
        self.assertEqual(self.tmux_send_keys_calls, [])

    def test_dead_released_session_can_retry_with_new_token_and_history(self):
        self.tmux_exists_return = False
        with mock.patch.object(dispatch, "_launch_worker", REAL_LAUNCH):
            first = self._call_fresh()
        prior = self._read_disk_state(first["session_id"])["session"]
        first_token = prior["launch_attempt"]["token"]
        with (
            mock.patch.object(dispatch, "_idle_shell_ready", return_value=(False, "pane absent")),
            mock.patch.object(dispatch, "_pane_presence", return_value="missing"),
        ):
            sessions.cmd_session_release(argparse.Namespace(session_id=first["session_id"]))
        second = self._call_fresh()
        self.assertTrue(second["ok"], second)
        current = self._read_disk_state(second["session_id"])["session"]
        self.assertNotEqual(current["launch_attempt"]["token"], first_token)
        self.assertEqual(current["launch_attempts"][0]["token"], first_token)
        self.assertEqual(current["launch_attempts"][0]["outcome"], "failed")

    def test_early_ack_is_not_overwritten_by_parent_dispatch_stamp(self):
        self.tmux_exists_return = False

        def launch(target, session_id, packet, token):
            token = sessions.prepare_worker_attempt(session_id, token)
            self.assertTrue(sessions.claim_worker_attempt(session_id, token, os.getpid()))
            self.assertTrue(sessions.acknowledge_worker(session_id, token, os.getpid(), 12345))
            return "starting", "command sent"

        with mock.patch.object(dispatch, "_launch_worker", side_effect=launch):
            result = self._call_fresh()
        current = self._read_disk_state(result["session_id"])["session"]
        self.assertEqual(current["launch_attempt"]["state"], "running")
        self.assertEqual(current["launch_attempt"]["worker_pid"], 12345)

    def test_fresh_dispatch_holds_session_lock_until_launch_finishes(self):
        self.tmux_exists_return = False

        def launch(target, session_id, packet, token):
            self.assertTrue(Path(dispatch._session_lock_path(session_id)).exists())
            with self.assertRaises(SystemExit):
                sessions.cmd_session_release(argparse.Namespace(session_id=session_id))
            return "starting", "command sent"

        with mock.patch.object(dispatch, "_launch_worker", side_effect=launch):
            result = self._call_fresh()
        self.assertTrue(result["ok"], result)
        self.assertFalse(Path(dispatch._session_lock_path(result["session_id"])).exists())


def test_reservation_rechecks_current_peer(runtime, monkeypatch):
    h = {"handoff": {"id": "task-a", "room_id": "room-a", "to": "worker-a", "status": "open"}}
    room = {"room": {"id": "room-a"}, "lifecycle": {}}

    def read(path):
        return h if path.endswith("task-a.yaml") else room

    monkeypatch.setattr(storage, "read_state", read)
    original = {"id": "worker-a", "type": "worker", "cwd": "/original"}
    monkeypatch.setattr(dispatch, "_load_peer_entry", lambda _: {**original, "cwd": "/changed"})
    with pytest.raises(ValueError, match="peer changed"):
        dispatch._validate_reservation_contract(h, room, original)


@pytest.mark.parametrize("owned_state", ["starting", "running"])
def test_preflight_failure_preserves_same_token_concurrent_owner(runtime, monkeypatch, owned_state):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from lib import worker_launch, cli_latest, config

    entered = threading.Event()
    owned = threading.Event()
    token = runtime["launch_attempt"]["token"]

    def other_launcher():
        assert entered.wait(5)
        assert sessions.claim_worker_attempt(runtime["id"], token, 987654)
        if owned_state == "running":
            assert sessions.acknowledge_worker(runtime["id"], token, 987654, 876543)
        before = storage.read_state(storage.session_path(runtime["id"]))
        owned.set()
        return before

    def fail_preflight(*args):
        entered.set()
        assert owned.wait(5)
        raise ValueError("offline latest rejected")

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "worker_launch.py",
            "/fake-packet",
            "--session-id",
            runtime["id"],
            "--attempt-token",
            token,
        ],
    )
    monkeypatch.setattr(worker_launch.os.path, "isfile", lambda *args: True)
    monkeypatch.setattr(config, "load_config", lambda: {"worker": {"claude_bin": "/explicit/fake"}})
    monkeypatch.setattr(cli_latest, "preflight_cli", fail_preflight)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(other_launcher)
        assert worker_launch.main() == 127
        before = future.result(timeout=5)
    after = storage.read_state(storage.session_path(runtime["id"]))
    assert after["session"]["launch_attempt"].pop("dispatch_warning") == "offline latest rejected"
    assert after == before
    # True means a warning was written, not that a claimed attempt failed.
    assert sessions.fail_unstarted_attempt(runtime["id"], token, "same warning") is True
    current = storage.read_state(storage.session_path(runtime["id"]))["session"]
    assert current["launch_attempt"]["state"] == owned_state
    assert current["status"] == "busy"


def test_unclaimed_failure_precedes_claim_and_stale_tuple_is_not_authority(runtime):
    token = runtime["launch_attempt"]["token"]
    assert sessions._attempt_state(runtime["id"], "stale") == (None, None, None)
    assert sessions.fail_unstarted_attempt(runtime["id"], "stale", "ignored") is False
    assert sessions.fail_unstarted_attempt(runtime["id"], token, "preflight failed") is True
    assert not sessions.claim_worker_attempt(runtime["id"], token, 987654)
    current = storage.read_state(storage.session_path(runtime["id"]))["session"]
    assert current["status"] == "offline"
    assert current["launch_attempt"]["state"] == "failed"


@pytest.mark.parametrize("failure_stage", [1, 2])
def test_preflight_rejection_records_failure_without_spawning(runtime, monkeypatch, failure_stage):
    from lib import worker_launch, cli_latest, config

    calls = []

    def gate(*args):
        calls.append(args)
        if len(calls) == failure_stage:
            raise ValueError("offline identity/latest rejection")
        return {"cli": {"version": "9.8.7"}}

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "worker_launch.py",
            "/fake-packet",
            "--session-id",
            runtime["id"],
            "--attempt-token",
            runtime["launch_attempt"]["token"],
        ],
    )
    monkeypatch.setattr(worker_launch.os.path, "isfile", lambda *args: True)
    monkeypatch.setattr(config, "load_config", lambda: {"worker": {"claude_bin": "/explicit/fake"}})
    monkeypatch.setattr(cli_latest, "preflight_cli", gate)
    monkeypatch.setattr(
        worker_launch.subprocess, "Popen", lambda *a, **k: pytest.fail("must not spawn assignment")
    )
    assert worker_launch.main() == 127
    current = storage.read_state(storage.session_path(runtime["id"]))["session"]
    assert current["status"] == "offline"
    assert current["launch_attempt"]["state"] == "failed"
    assert current["launch_attempt"]["reason"] == "offline identity/latest rejection"
