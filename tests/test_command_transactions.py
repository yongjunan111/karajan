"""Command-level rollback and concurrency, beyond storage helper coverage."""

from pathlib import Path
import sys
import threading
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lib import storage, rooms, peers, log


@pytest.fixture
def state(tmp_path, monkeypatch):
    root = tmp_path / "state"
    for key, tail in (
        ("ORCHESTRATOR_DIR", ""),
        ("ROOMS_DIR", "rooms"),
        ("TEMPLATE_DIR", "rooms/TEMPLATE"),
        ("HANDOFFS_DIR", "handoffs"),
    ):
        path = root / tail
        path.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(storage, key, str(path))
    monkeypatch.setattr(storage, "PEER_REGISTRY_PATH", str(root / "peer_registry.yaml"))
    storage.write_state(
        str(root / "rooms/TEMPLATE/state.yaml"), {"room": {}, "context": {}, "lifecycle": {}}
    )
    (root / "rooms/TEMPLATE/log.md").write_text("# Log\n")
    return root


def test_room_creation_failure_can_be_retried_without_partial_template(state, monkeypatch):
    original = storage.append_log

    def fail(*args):
        raise OSError("simulated log failure")

    monkeypatch.setattr(storage, "append_log", fail)
    args = SimpleNamespace(room_id="retry-room", name="Retry", goal="Atomic creation")
    with pytest.raises(OSError):
        rooms.cmd_room_create(args)
    assert not list((state / "rooms/retry-room").rglob("*.*"))
    monkeypatch.setattr(storage, "append_log", original)
    rooms.cmd_room_create(args)
    assert storage.read_state(storage.room_state_path("retry-room"))["room"]["id"] == "retry-room"


def test_log_append_is_rolled_back_if_state_update_fails(state, monkeypatch):
    rooms.cmd_room_create(SimpleNamespace(room_id="log-room", name="Log", goal="Atomic log"))
    path = Path(storage.room_log_path("log-room"))
    before = path.read_bytes()

    def fail(*args):
        raise OSError("simulated YAML failure")

    monkeypatch.setattr(storage, "update_state", fail)
    with pytest.raises(OSError):
        log.cmd_log_append(
            SimpleNamespace(room_id="log-room", actor="test", message="must rollback")
        )
    assert path.read_bytes() == before


def test_parallel_peer_registrations_do_not_lose_entries(state):
    errors = []
    barrier = threading.Barrier(6)

    def add(index):
        try:
            barrier.wait(timeout=5)
            peers.cmd_peer_add(
                SimpleNamespace(
                    peer_id=f"worker-{index}",
                    peer_type="worker",
                    name=None,
                    cwd=None,
                    capabilities=None,
                )
            )
        except BaseException as error:
            errors.append(error)

    threads = [threading.Thread(target=add, args=(index,)) for index in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert not errors
    assert all(not thread.is_alive() for thread in threads)
    assert {p["id"] for p in storage.read_state(storage.PEER_REGISTRY_PATH)["peers"]} == {
        f"worker-{index}" for index in range(6)
    }


def test_init_rejects_symlinked_runtime_before_creating_outside_directories(
    state, tmp_path, monkeypatch
):
    from lib import init

    outside = tmp_path / "outside"
    outside.mkdir()
    (state / "runtime").symlink_to(outside, target_is_directory=True)
    monkeypatch.setattr(storage, "RUNTIME_DIR", str(state / "runtime"))
    monkeypatch.setattr(storage, "SESSIONS_DIR", str(state / "runtime/sessions"))
    monkeypatch.setattr(init, "CONFIG_PATH", str(state / "config.yaml"))
    monkeypatch.setattr(init, "CONFIG_EXAMPLE_PATH", str(state / "config.example.yaml"))
    with pytest.raises((ValueError, OSError)):
        init.cmd_init(SimpleNamespace())
    assert not list(outside.iterdir())
