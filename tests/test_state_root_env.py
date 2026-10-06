import json
import os
import subprocess
import sys

from lib import dispatch, storage


REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))


def test_karajan_state_root_env_controls_storage_paths(tmp_path):
    state_root = tmp_path / "karajan-state"
    env = os.environ.copy()
    env["KARAJAN_STATE_ROOT"] = str(state_root)

    code = """
import json
from lib import storage
print(json.dumps({
    "orchestrator": storage.ORCHESTRATOR_DIR,
    "rooms": storage.ROOMS_DIR,
    "handoffs": storage.HANDOFFS_DIR,
    "peer_registry": storage.PEER_REGISTRY_PATH,
    "runtime": storage.RUNTIME_DIR,
    "sessions": storage.SESSIONS_DIR,
}))
"""
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )

    paths = json.loads(result.stdout)
    assert paths["orchestrator"] == str(state_root)
    assert paths["rooms"] == str(state_root / "rooms")
    assert paths["handoffs"] == str(state_root / "handoffs")
    assert paths["peer_registry"] == str(state_root / "peer_registry.yaml")
    assert paths["runtime"] == str(state_root / "runtime")
    assert paths["sessions"] == str(state_root / "runtime" / "sessions")


def test_init_and_core_doctor_can_use_external_state_root(tmp_path):
    state_root = tmp_path / "operator-state"
    env = os.environ.copy()
    env["KARAJAN_STATE_ROOT"] = str(state_root)

    init_result = subprocess.run(
        [sys.executable, "orchctl", "init"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "Done:" in init_result.stdout

    assert (state_root / "rooms" / "TEMPLATE" / "state.yaml").is_file()
    assert (state_root / "handoffs" / ".gitkeep").is_file()
    assert (state_root / "peer_registry.yaml").is_file()
    assert (state_root / "active_programs.yaml").is_file()
    assert (state_root / "runtime" / "sessions").is_dir()
    assert (state_root / "config.yaml").is_file()

    doctor_result = subprocess.run(
        [sys.executable, "orchctl", "doctor", "--core"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert str(state_root) in doctor_result.stdout
    assert "Runtime checks" not in doctor_result.stdout


def test_dispatch_invocation_uses_repo_root_not_external_state_root(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "ORCHESTRATOR_DIR", str(tmp_path / "state"))

    venv_python, orchctl_script = dispatch._get_orchctl_invocation()

    local_python = os.path.join(storage.REPO_ROOT, ".venv", "bin", "python")
    expected_python = (local_python if os.path.isfile(local_python) and os.access(local_python, os.X_OK)
                       else os.path.abspath(sys.executable))
    assert venv_python == expected_python
    assert orchctl_script == os.path.join(storage.REPO_ROOT, "orchctl")


def test_worker_launcher_reads_config_from_external_state_root(tmp_path, monkeypatch):
    from lib import worker_launch

    state_root = tmp_path / "state"
    state_root.mkdir()
    config_path = state_root / "config.yaml"
    config_path.write_text(
        "worker:\n"
        "  claude_bin: /tmp/fake-claude\n"
        "  permissions_mode: auto\n"
        "  model: newest\n"
    )
    monkeypatch.setenv("KARAJAN_STATE_ROOT", str(state_root))

    config = worker_launch._load_config_standalone()

    assert config["worker"]["claude_bin"] == "/tmp/fake-claude"
    assert config["worker"]["permissions_mode"] == "auto"
    assert config["worker"]["model"] == "newest"
