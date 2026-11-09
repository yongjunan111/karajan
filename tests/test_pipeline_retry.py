"""Retrying a client request must not silently create a second task/worker."""

from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lib import pipeline, storage, dispatch


@pytest.fixture
def env(tmp_path, monkeypatch):
    root = tmp_path / "state"
    for key, tail in (
        ("ORCHESTRATOR_DIR", ""),
        ("ROOMS_DIR", "rooms"),
        ("HANDOFFS_DIR", "handoffs"),
        ("TEMPLATE_DIR", "rooms/TEMPLATE"),
    ):
        path = root / tail
        path.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(storage, key, str(path))
    storage.write_state(
        str(root / "rooms/TEMPLATE/state.yaml"), {"room": {}, "context": {}, "lifecycle": {}}
    )
    (root / "rooms/TEMPLATE/log.md").write_text("# Log\n")
    cwd = tmp_path / "task"
    cwd.mkdir()
    args = SimpleNamespace(
        message="One task",
        cwd=str(cwd),
        peer="worker-1",
        priority="medium",
        request_id="client-one",
    )
    launch = Mock()
    monkeypatch.setattr(dispatch, "cmd_handoff_dispatch", launch)
    return root, args, launch


def test_same_request_does_not_duplicate_or_relaunch(env):
    root, args, launch = env
    pipeline.cmd_task_run(args)
    pipeline.cmd_task_run(args)
    assert len(list((root / "handoffs").glob("*.yaml"))) == 1
    assert launch.call_count == 1


def test_changed_payload_for_existing_request_is_rejected(env):
    root, args, launch = env
    pipeline.cmd_task_run(args)
    args.message = "A different task"
    with pytest.raises(SystemExit):
        pipeline.cmd_task_run(args)
    assert launch.call_count == 1


def test_partial_preparation_rolls_back_and_can_retry(env, monkeypatch):
    root, args, launch = env
    original = pipeline._step_create_handoff

    def fail(*a, **kw):
        original(*a, **kw)
        raise OSError("simulated disk failure")

    monkeypatch.setattr(pipeline, "_step_create_handoff", fail)
    with pytest.raises(SystemExit):
        pipeline.cmd_task_run(args)
    assert not list((root / "handoffs").glob("*.yaml"))
    assert not list((root / "rooms").glob("task-*/state.yaml"))
    launch.assert_not_called()
    monkeypatch.setattr(pipeline, "_step_create_handoff", original)
    pipeline.cmd_task_run(args)
    assert launch.call_count == 1


def test_dispatch_failure_keeps_exact_request_for_manual_recovery(env):
    root, args, launch = env
    launch.side_effect = SystemExit(1)
    with pytest.raises(SystemExit):
        pipeline.cmd_task_run(args)
    launch.side_effect = None
    pipeline.cmd_task_run(args)
    assert launch.call_count == 1
    assert len(list((root / "handoffs").glob("*.yaml"))) == 1


def test_generated_task_ids_do_not_collide_in_same_second():
    assert len({pipeline._generate_task_id() for _ in range(20)}) == 20
