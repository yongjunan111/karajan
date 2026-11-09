"""Product, state and execution paths remain independent at worker boundaries."""

import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from lib import bootstrap, dispatch, handoffs, storage
from lib.validators import is_slug_safe
from tests.test_dispatch_reuse_race import _build_session_state


def commands(text):
    return [
        c
        for c in re.findall(r"`([^`\n]+)`", text)
        if " handoff claim " in c or " handoff complete " in c
    ]


def test_invocation_falls_back_to_running_python_without_local_venv(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "REPO_ROOT", str(tmp_path / "product"))
    python, cli = dispatch._get_orchctl_invocation()
    assert python == os.path.abspath(sys.executable)
    assert cli == str(tmp_path / "product" / "orchctl")


def test_invocation_prefers_existing_product_venv(tmp_path, monkeypatch):
    product = tmp_path / "product"
    python = product / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.touch(mode=0o755)
    monkeypatch.setattr(storage, "REPO_ROOT", str(product))
    assert dispatch._get_orchctl_invocation() == (str(python), str(product / "orchctl"))


@pytest.mark.parametrize("renderer", ["brief", "bootstrap"])
def test_completion_commands_pin_product_state_and_ids(tmp_path, monkeypatch, renderer):
    state = str(tmp_path / "state with spaces")
    monkeypatch.setattr(storage, "ORCHESTRATOR_DIR", state)
    if renderer == "brief":
        text = handoffs._build_official_completion_steps("handoff-a", "worker-a")
    else:
        text = bootstrap._render_bootstrap(
            "session-a",
            {"peer_id": "worker-a", "handoff_id": "handoff-a"},
            {},
            {"handoff": {"id": "handoff-a"}},
            None,
            None,
            "now",
        )
    rendered = commands(text)
    assert len(rendered) == 2
    python, cli = dispatch._get_orchctl_invocation()
    for command in rendered:
        tokens = shlex.split(command)
        assert tokens[:4] == ["env", f"KARAJAN_STATE_ROOT={state}", python, cli]
        assert tokens[4:6] in [["handoff", "claim"], ["handoff", "complete"]]
        assert tokens[6:9] == ["handoff-a", "--by", "worker-a"]
        assert "$" not in command


def test_hooks_pin_state_even_with_conflicting_tmux_environment(tmp_path, monkeypatch):
    state = str(tmp_path / "resolved state")
    monkeypatch.setattr(storage, "ORCHESTRATOR_DIR", state)
    monkeypatch.setenv("KARAJAN_STATE_ROOT", "/wrong/tmux/state")
    monkeypatch.setattr(dispatch, "_tmux_target_exists", lambda _: True)
    monkeypatch.setattr(dispatch, "_install_session_hook_file", lambda: ("/tmp/hooks.sh", True, ""))
    sent = []
    monkeypatch.setattr(dispatch, "_tmux_send_keys", lambda target, cmd: sent.append(cmd) or True)
    assert dispatch._inject_session_hooks("%1", "session-a", "handoff-a", "room-a")[0]
    assert f"KARAJAN_STATE_ROOT={state}" in shlex.split(sent[0])


def test_worker_launch_pins_state_without_successful_hook_injection(tmp_path, monkeypatch):
    monkeypatch.setattr("lib.cli_latest.preflight_cli", lambda *args: {"cli": {"version": "9.8.7"}})
    state = str(tmp_path / "resolved state")
    packet = tmp_path / "bootstrap.md"
    packet.write_text("assignment")
    monkeypatch.setattr(storage, "ORCHESTRATOR_DIR", state)
    monkeypatch.setenv("KARAJAN_STATE_ROOT", "/wrong/tmux/state")
    monkeypatch.setattr(dispatch, "_tmux_target_exists", lambda _: True)
    monkeypatch.setattr(dispatch, "_pane_has_worker", lambda _: False)
    monkeypatch.setattr(dispatch, "load_config", lambda: {})
    monkeypatch.setattr(dispatch, "prepare_worker_attempt", lambda *args: "attempt-token")
    sent = []
    monkeypatch.setattr(dispatch, "_tmux_send_keys", lambda target, cmd: sent.append(cmd) or True)
    assert dispatch._launch_worker("%1", "session-a", str(packet))[0] == "starting"
    tokens = shlex.split(sent[0])
    assert tokens[:3] == [
        "env",
        f"KARAJAN_STATE_ROOT={state}",
        dispatch._get_orchctl_invocation()[0],
    ]
    assert os.path.isabs(tokens[3])


def test_bootstrap_subprocess_pins_resolved_state(tmp_path, monkeypatch):
    state = str(tmp_path / "resolved state")
    monkeypatch.setattr(storage, "ORCHESTRATOR_DIR", state)
    monkeypatch.setenv("KARAJAN_STATE_ROOT", "relative-wrong-state")
    run = Mock(return_value=SimpleNamespace(returncode=1, stderr="unavailable"))
    monkeypatch.setattr(dispatch.subprocess, "run", run)
    assert dispatch._run_bootstrap_and_display("%1", "session-a") == ""
    assert run.call_args.kwargs["env"]["KARAJAN_STATE_ROOT"] == state


def test_valid_long_handoff_id_stays_valid_after_session_truncation():
    handoff_id = "a" * 29 + "-tail"
    assert is_slug_safe(handoff_id)
    assert is_slug_safe(dispatch._generate_session_id("worker-a", handoff_id))


@pytest.mark.parametrize("generated_kind", ["session", "tmux"])
def test_bad_generated_ids_rejected_before_runtime_side_effects(monkeypatch, generated_kind):
    monkeypatch.setattr(
        dispatch,
        f"_generate_{generated_kind}_id" if generated_kind == "session" else "_generate_tmux_name",
        lambda *args: "bad-",
    )
    if generated_kind == "tmux":
        monkeypatch.setattr(dispatch, "_generate_tmux_name", lambda *args: "bad/name")
    create = Mock(return_value=(False, "runtime should not be reached"))
    monkeypatch.setattr(dispatch, "_tmux_create_session", create)
    monkeypatch.setattr(dispatch, "_tmux_session_exists", lambda _: False)
    result = dispatch._execute_fresh_dispatch(
        {"handoff": {"id": "handoff-a"}},
        {},
        "worker-a",
        "handoff-a",
        "room-a",
        "implementation",
        "/tmp",
        "now",
        "later",
    )
    assert not result["ok"]
    create.assert_not_called()


@pytest.mark.parametrize("operation", ["plan", "dispatch"])
def test_room_peer_cwd_conflict_fails_before_allocation(tmp_path, monkeypatch, capsys, operation):
    intended = tmp_path / "intended"
    actual = tmp_path / "other"
    intended.mkdir()
    actual.mkdir()
    h = {"handoff": {"id": "handoff-a", "room_id": "room-a", "to": "worker-a", "status": "open"}}
    room = {"context": {"execution_cwd": str(intended)}}
    peer = {"id": "worker-a", "cwd": str(actual), "type": "worker"}
    monkeypatch.setattr(dispatch, "_load_handoff_with_room", lambda _: (h, room))
    monkeypatch.setattr(dispatch, "_load_peer_entry", lambda _: peer)
    monkeypatch.setattr(dispatch, "load_config", lambda: {})
    monkeypatch.setattr(dispatch, "_scan_sessions", lambda: ([], []))
    allocate = Mock(return_value={"ok": False, "error": "allocation reached"})
    monkeypatch.setattr(dispatch, "_execute_fresh_dispatch", allocate)
    if operation == "dispatch":
        with pytest.raises(SystemExit):
            dispatch.cmd_handoff_dispatch(SimpleNamespace(handoff_id="handoff-a"))
    else:
        dispatch.cmd_handoff_dispatch_plan(SimpleNamespace(handoff_id="handoff-a"))
    output = capsys.readouterr()
    assert "cwd" in output.out + output.err
    assert "conflict" in output.out + output.err
    allocate.assert_not_called()


def test_reuse_cwd_conflict_rejected_before_lock(tmp_path, monkeypatch):
    snap = _build_session_state()
    room = {"context": {"execution_cwd": str(tmp_path)}}
    lock = Mock(return_value=(False, "lock should not be reached"))
    monkeypatch.setattr(dispatch, "_acquire_session_lock", lock)
    result = dispatch._execute_reuse_dispatch(
        {"handoff": {"id": "hf-test"}},
        room,
        snap,
        "peer-test",
        "hf-test",
        "room-test",
        "implementation",
        "now",
        "later",
    )
    assert not result["ok"]
    assert "cwd" in result["error"]
    lock.assert_not_called()


def test_reuse_cwd_drift_under_lock_preserves_idle_session(tmp_path, monkeypatch):
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    monkeypatch.setattr(storage, "SESSIONS_DIR", str(sessions))
    monkeypatch.setattr(storage, "RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(storage, "ORCHESTRATOR_DIR", str(tmp_path))
    monkeypatch.setattr(dispatch, "_idle_shell_ready", lambda *args: (True, ""))
    monkeypatch.setattr(dispatch, "LOCKS_DIR", str(tmp_path / "locks"))
    monkeypatch.setattr(dispatch, "_tmux_session_exists", lambda _: True)
    monkeypatch.setattr(dispatch, "_tmux_target_exists", lambda _: True)
    monkeypatch.setattr(dispatch, "_tmux_pane_cwd", lambda _: (True, "/tmp"))
    snap = _build_session_state()
    drifted = _build_session_state()
    drifted["session"]["cwd"] = str(tmp_path)
    path = storage.session_path("sess-test")
    storage.write_state(path, drifted)
    before = Path(path).read_bytes()
    result = dispatch._execute_reuse_dispatch(
        {"handoff": {"id": "hf-test"}},
        {},
        snap,
        "peer-test",
        "hf-test",
        "room-test",
        "implementation",
        "now",
        "later",
    )
    assert not result["ok"]
    assert "execution cwd conflict" in result["error"]
    assert Path(path).read_bytes() == before
    assert not list((tmp_path / "locks").glob("*.lock"))


def test_equivalent_directory_spelling_does_not_conflict(tmp_path):
    actual = tmp_path / "project"
    actual.mkdir()
    alias = tmp_path / "project-link"
    alias.symlink_to(actual, target_is_directory=True)
    room = {"context": {"execution_cwd": str(alias)}}
    peer = {"cwd": str(actual)}
    session = {"session": {"cwd": str(actual)}}
    assert dispatch._dispatch_cwd_conflict(room, peer, session) == ""


def test_rendered_completion_commands_work_from_unrelated_cwd(tmp_path, monkeypatch):
    state = tmp_path / "external state"
    unrelated = tmp_path / "work folder"
    unrelated.mkdir()
    monkeypatch.setattr(storage, "ORCHESTRATOR_DIR", str(state))
    env = os.environ.copy()
    env["KARAJAN_STATE_ROOT"] = str(state)
    cli = str(Path(storage.REPO_ROOT) / "orchctl")
    for args in [
        ["init"],
        ["peer", "add", "worker-a", "--type", "worker", "--cwd", str(unrelated)],
        [
            "room",
            "create",
            "room-a",
            "--name",
            "Identity test",
            "--goal",
            "Check execution identity",
        ],
        [
            "handoff",
            "create",
            "handoff-a",
            "--room",
            "room-a",
            "--to",
            "worker-a",
            "--task",
            "Check command identity",
        ],
    ]:
        result = subprocess.run(
            [sys.executable, cli, *args], cwd=unrelated, env=env, capture_output=True, text=True
        )
        assert result.returncode == 0, result.stderr
    env["KARAJAN_STATE_ROOT"] = str(tmp_path / "wrong state")
    for cmd in commands(handoffs._build_official_completion_steps("handoff-a", "worker-a")):
        result = subprocess.run(
            ["/bin/sh", "-eu", "-c", cmd], cwd=unrelated, env=env, capture_output=True, text=True
        )
        assert result.returncode == 0, result.stderr
    final = storage.read_state(str(state / "handoffs" / "handoff-a.yaml"))
    assert final["handoff"]["status"] == "completed"
    assert final["resolution"]["completed_by"] == "worker-a"
    assert not (tmp_path / "wrong state").exists()


@pytest.fixture
def reuse_fixture(tmp_path, monkeypatch):
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    monkeypatch.setattr(storage, "SESSIONS_DIR", str(sessions))
    monkeypatch.setattr(storage, "RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(storage, "ORCHESTRATOR_DIR", str(tmp_path))
    monkeypatch.setattr(dispatch, "_idle_shell_ready", lambda *args: (True, ""))
    monkeypatch.setattr(dispatch, "LOCKS_DIR", str(tmp_path / "locks"))
    monkeypatch.setattr(dispatch, "_tmux_session_exists", lambda _: True)
    monkeypatch.setattr(dispatch, "_tmux_target_exists", lambda _: True)
    unexpected = Mock(side_effect=AssertionError("unexpected real subprocess"))
    monkeypatch.setattr(dispatch.subprocess, "run", unexpected)
    hooks, launch, artifact = Mock(), Mock(), Mock(return_value="artifact.md")
    monkeypatch.setattr(dispatch, "_inject_session_hooks", hooks)
    monkeypatch.setattr(dispatch, "_run_bootstrap_and_display", lambda *args: "")
    monkeypatch.setattr(dispatch, "_launch_worker", launch)
    monkeypatch.setattr(dispatch, "_write_dispatch_artifact", artifact)
    snap = _build_session_state()
    path = Path(storage.session_path("sess-test"))
    storage.write_state(str(path), snap)
    before = path.read_bytes()

    def call():
        return dispatch._execute_reuse_dispatch(
            {"handoff": {"id": "hf-test"}},
            {},
            snap,
            "peer-test",
            "hf-test",
            "room-test",
            "implementation",
            "now",
            "later",
        )

    yield SimpleNamespace(
        call=call,
        path=path,
        before=before,
        hooks=hooks,
        launch=launch,
        artifact=artifact,
        locks=tmp_path / "locks",
    )
    unexpected.assert_not_called()


@pytest.mark.parametrize("observed", [(True, "/wrong/project"), (False, "observation unavailable")])
def test_reuse_actual_pane_cwd_must_match_before_lock(reuse_fixture, monkeypatch, observed):
    read = Mock(return_value=observed)
    monkeypatch.setattr(dispatch, "_tmux_pane_cwd", read)
    lock = Mock(return_value=(False, "lock should not be reached"))
    monkeypatch.setattr(dispatch, "_acquire_session_lock", lock)
    result = reuse_fixture.call()
    assert not result["ok"]
    assert "pane cwd" in result["error"]
    read.assert_called_once_with("%12")
    lock.assert_not_called()
    assert reuse_fixture.path.read_bytes() == reuse_fixture.before
    reuse_fixture.hooks.assert_not_called()
    reuse_fixture.launch.assert_not_called()


@pytest.mark.parametrize("observed", [(True, "/wrong/project"), (False, "observation unavailable")])
def test_reuse_actual_pane_cwd_is_rechecked_under_lock(reuse_fixture, monkeypatch, observed):
    def read(target):
        assert target == "%12"
        if (reuse_fixture.locks / "session-sess-test.lock").exists():
            return observed
        return True, "/tmp"

    read_mock = Mock(side_effect=read)
    monkeypatch.setattr(dispatch, "_tmux_pane_cwd", read_mock)
    result = reuse_fixture.call()
    assert not result["ok"]
    assert "pane cwd" in result["error"]
    assert read_mock.call_count == 2
    assert reuse_fixture.path.read_bytes() == reuse_fixture.before
    reuse_fixture.hooks.assert_not_called()
    reuse_fixture.launch.assert_not_called()
    reuse_fixture.artifact.assert_not_called()
    assert not list(reuse_fixture.locks.glob("*.lock"))


@pytest.mark.parametrize("auto_register", [False, True])
def test_relative_execution_cwd_rejected_before_registration_or_allocation(
    tmp_path, monkeypatch, auto_register
):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "relative-task").mkdir()
    room = {"context": {"execution_cwd": "relative-task"}}
    peer = {"id": "worker-a", "cwd": "relative-task"}
    monkeypatch.setattr(dispatch, "_load_peer_entry", lambda _: None if auto_register else peer)
    monkeypatch.setattr(dispatch, "load_config", lambda: {})
    monkeypatch.setattr(storage, "PEER_REGISTRY_PATH", str(tmp_path / "registry.yaml"))
    write = Mock()
    monkeypatch.setattr(storage, "write_state", write)
    _, error = dispatch._ensure_peer("worker-a", room)
    assert error and "absolute" in error
    write.assert_not_called()


@pytest.mark.parametrize("operation", ["plan", "dispatch"])
def test_relative_execution_cwd_never_reaches_tmux(tmp_path, monkeypatch, capsys, operation):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "relative-task").mkdir()
    h = {"handoff": {"id": "handoff-a", "room_id": "room-a", "to": "worker-a", "status": "open"}}
    room = {"context": {"execution_cwd": "relative-task"}}
    peer = {"id": "worker-a", "cwd": "relative-task", "type": "worker"}
    monkeypatch.setattr(dispatch, "_load_handoff_with_room", lambda _: (h, room))
    monkeypatch.setattr(dispatch, "_load_peer_entry", lambda _: peer)
    monkeypatch.setattr(dispatch, "load_config", lambda: {})
    monkeypatch.setattr(dispatch, "_scan_sessions", lambda: ([], []))
    allocate = Mock(return_value={"ok": False, "error": "allocation reached"})
    monkeypatch.setattr(dispatch, "_execute_fresh_dispatch", allocate)
    if operation == "dispatch":
        with pytest.raises(SystemExit):
            dispatch.cmd_handoff_dispatch(SimpleNamespace(handoff_id="handoff-a"))
    else:
        dispatch.cmd_handoff_dispatch_plan(SimpleNamespace(handoff_id="handoff-a"))
    output = capsys.readouterr()
    assert "absolute" in output.out + output.err
    allocate.assert_not_called()


def test_pane_cwd_reader_uses_exact_target(monkeypatch):
    run = Mock(return_value=SimpleNamespace(returncode=0, stdout="/tmp/project folder\n"))
    monkeypatch.setattr(dispatch.subprocess, "run", run)
    reader = getattr(dispatch, "_tmux_pane_cwd", None)
    assert callable(reader)
    assert reader("%12") == (True, "/tmp/project folder")
    assert run.call_args.args[0] == [
        "tmux",
        "display-message",
        "-p",
        "-t",
        "%12",
        "#{pane_current_path}",
    ]


@pytest.mark.parametrize("output", ["", "relative-task\n"])
def test_pane_cwd_reader_rejects_unknown_or_relative_result(monkeypatch, output):
    run = Mock(return_value=SimpleNamespace(returncode=0, stdout=output))
    monkeypatch.setattr(dispatch.subprocess, "run", run)
    reader = getattr(dispatch, "_tmux_pane_cwd", None)
    assert callable(reader)
    assert reader("%12")[0] is False


def test_pane_cwd_reader_rejects_unsafe_target_without_subprocess(monkeypatch):
    run = Mock()
    monkeypatch.setattr(dispatch.subprocess, "run", run)
    reader = getattr(dispatch, "_tmux_pane_cwd", None)
    assert callable(reader)
    assert reader("unsafe-target")[0] is False
    run.assert_not_called()
