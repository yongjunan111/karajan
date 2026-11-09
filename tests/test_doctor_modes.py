import os
import types

import pytest
import yaml

from lib import config, doctor, storage


def _write_yaml(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        yaml.safe_dump(data, f)


@pytest.fixture
def doctor_state(tmp_path, monkeypatch):
    orch_dir = tmp_path / ".orchestrator"
    rooms_dir = orch_dir / "rooms"
    template_dir = rooms_dir / "TEMPLATE"
    handoffs_dir = orch_dir / "handoffs"
    runtime_dir = orch_dir / "runtime"
    sessions_dir = runtime_dir / "sessions"

    template_dir.mkdir(parents=True)
    handoffs_dir.mkdir(parents=True)
    sessions_dir.mkdir(parents=True)

    _write_yaml(
        template_dir / "state.yaml",
        {"room": {"id": "TEMPLATE"}, "context": {}, "lifecycle": {}},
    )
    _write_yaml(
        orch_dir / "peer_registry.yaml",
        {"peers": [{"id": "worker-1", "type": "worker"}]},
    )
    _write_yaml(
        orch_dir / "config.yaml",
        {"worker": {"permissions_mode": "normal", "claude_bin": "claude"}},
    )

    monkeypatch.setattr(storage, "ORCHESTRATOR_DIR", str(orch_dir))
    monkeypatch.setattr(storage, "ROOMS_DIR", str(rooms_dir))
    monkeypatch.setattr(storage, "TEMPLATE_DIR", str(template_dir))
    monkeypatch.setattr(storage, "HANDOFFS_DIR", str(handoffs_dir))
    monkeypatch.setattr(storage, "RUNTIME_DIR", str(runtime_dir))
    monkeypatch.setattr(storage, "SESSIONS_DIR", str(sessions_dir))
    monkeypatch.setattr(storage, "PEER_REGISTRY_PATH", str(orch_dir / "peer_registry.yaml"))
    monkeypatch.setattr(config, "CONFIG_PATH", str(orch_dir / "config.yaml"))
    monkeypatch.setattr(doctor, "CONFIG_PATH", str(orch_dir / "config.yaml"))
    monkeypatch.setattr(doctor, "_CLAUDE_COMMON_PATHS", [])

    return orch_dir


def test_default_doctor_keeps_missing_runtime_non_blocking(doctor_state, monkeypatch, capsys):
    monkeypatch.setattr(doctor.shutil, "which", lambda name: None)

    doctor.cmd_doctor(types.SimpleNamespace(core=False, runtime=None))

    out = capsys.readouterr().out
    assert "Core checks" in out
    assert "Runtime checks: tmux-claude" in out
    assert "[WARN] tmux available" in out
    assert "[WARN] claude CLI available" in out
    assert "Core result: 8 passed, 0 warnings, 0 failed" in out
    assert "Runtime result: 0 passed, 2 warnings, 0 failed" in out


def test_core_mode_skips_runtime_checks(doctor_state, monkeypatch, capsys):
    def fail_if_called():
        raise AssertionError("runtime check should not run in --core mode")

    monkeypatch.setattr(doctor, "_check_tmux", fail_if_called)
    monkeypatch.setattr(doctor, "_check_claude", fail_if_called)

    doctor.cmd_doctor(types.SimpleNamespace(core=True, runtime=None))

    out = capsys.readouterr().out
    assert "Core checks" in out
    assert "Runtime checks" not in out
    assert "Core result: 8 passed, 0 warnings, 0 failed" in out


def test_runtime_mode_fails_when_required_runtime_is_missing(doctor_state, monkeypatch, capsys):
    monkeypatch.setattr(doctor.shutil, "which", lambda name: None)

    with pytest.raises(SystemExit) as exc:
        doctor.cmd_doctor(types.SimpleNamespace(core=False, runtime="tmux-claude"))

    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert "Runtime checks: tmux-claude" in out
    assert "[FAIL] tmux available" in out
    assert "[FAIL] claude CLI available" in out
    assert "Runtime result: 0 passed, 0 warnings, 2 failed" in out


def test_core_failure_is_hard_failure(doctor_state, monkeypatch, capsys):
    monkeypatch.setattr(doctor, "_check_python", lambda: ("fail", "bad python"))
    monkeypatch.setattr(doctor.shutil, "which", lambda name: None)

    with pytest.raises(SystemExit) as exc:
        doctor.cmd_doctor(types.SimpleNamespace(core=False, runtime=None))

    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert "[FAIL] Python version" in out
    assert "Core result: 7 passed, 0 warnings, 1 failed" in out


def test_core_and_runtime_modes_are_mutually_exclusive(doctor_state, capsys):
    with pytest.raises(SystemExit) as exc:
        doctor.cmd_doctor(types.SimpleNamespace(core=True, runtime="tmux-claude"))

    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "--core and --runtime are mutually exclusive" in err


def test_relative_claude_found_on_path_warns_with_absolute_path(doctor_state, monkeypatch, capsys):
    monkeypatch.setattr(doctor.shutil, "which", lambda name: f"/opt/tools/bin/{name}")
    monkeypatch.setattr(doctor, "_check_tmux", lambda: ("ok", "tmux 3.4 (/opt/tools/bin/tmux)"))
    monkeypatch.setattr(
        doctor, "_check_claude_version", lambda path, note: ("ok", f"2.1.0 ({path})")
    )

    doctor.cmd_doctor(types.SimpleNamespace(core=False, runtime=None))

    out = capsys.readouterr().out
    assert "[WARN] claude CLI available" in out
    assert "set worker.claude_bin: /opt/tools/bin/claude in config" in out
    assert "Runtime result: 1 passed, 1 warnings, 0 failed" in out


def test_runtime_mode_fails_when_claude_bin_is_relative(doctor_state, monkeypatch, capsys):
    monkeypatch.setattr(doctor.shutil, "which", lambda name: f"/opt/tools/bin/{name}")
    monkeypatch.setattr(doctor, "_check_tmux", lambda: ("ok", "tmux 3.4 (/opt/tools/bin/tmux)"))
    monkeypatch.setattr(
        doctor, "_check_claude_version", lambda path, note: ("ok", f"2.1.0 ({path})")
    )

    with pytest.raises(SystemExit) as exc:
        doctor.cmd_doctor(types.SimpleNamespace(core=False, runtime="tmux-claude"))

    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert "[FAIL] claude CLI available" in out
