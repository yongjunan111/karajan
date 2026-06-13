import os
import types

import pytest

from lib import config, dispatch, init as init_mod, storage
from lib.dispatch import cmd_handoff_dispatch_plan
from lib.handoffs import (
    cmd_handoff_approve,
    cmd_handoff_brief,
    cmd_handoff_claim,
    cmd_handoff_complete,
    cmd_handoff_create,
    cmd_handoff_review,
)
from lib.init import cmd_init
from lib.peers import cmd_peer_add
from lib.rooms import cmd_room_create, cmd_room_memory


def args(**kwargs):
    return types.SimpleNamespace(**kwargs)


@pytest.fixture
def orch_state(tmp_path, monkeypatch):
    orch_dir = tmp_path / ".orchestrator"
    rooms_dir = orch_dir / "rooms"
    handoffs_dir = orch_dir / "handoffs"
    runtime_dir = orch_dir / "runtime"
    sessions_dir = runtime_dir / "sessions"

    monkeypatch.setattr(storage, "ORCHESTRATOR_DIR", str(orch_dir))
    monkeypatch.setattr(storage, "ROOMS_DIR", str(rooms_dir))
    monkeypatch.setattr(storage, "TEMPLATE_DIR", str(rooms_dir / "TEMPLATE"))
    monkeypatch.setattr(storage, "HANDOFFS_DIR", str(handoffs_dir))
    monkeypatch.setattr(storage, "RUNTIME_DIR", str(runtime_dir))
    monkeypatch.setattr(storage, "SESSIONS_DIR", str(sessions_dir))
    monkeypatch.setattr(storage, "PEER_REGISTRY_PATH", str(orch_dir / "peer_registry.yaml"))
    monkeypatch.setattr(config, "CONFIG_PATH", str(orch_dir / "config.yaml"))
    monkeypatch.setattr(init_mod, "CONFIG_PATH", str(orch_dir / "config.yaml"))
    monkeypatch.setattr(init_mod, "CONFIG_EXAMPLE_PATH", str(orch_dir / "config.example.yaml"))

    return tmp_path


def add_peer(peer_id, peer_type, cwd, capabilities=""):
    cmd_peer_add(
        args(
            peer_id=peer_id,
            name=peer_id,
            peer_type=peer_type,
            cwd=str(cwd),
            capabilities=capabilities,
        )
    )


def create_core_room_and_handoff(tmp_path, capsys):
    cmd_init(args())
    add_peer("worker-a", "worker", tmp_path / "worker", "python,pytest")
    add_peer("reviewer-a", "reviewer", tmp_path / "reviewer", "review")
    capsys.readouterr()

    cmd_room_create(
        args(
            room_id="core-smoke",
            name="Core Smoke",
            goal="Prove the CLI/YAML core loop works without runtime dispatch",
        )
    )
    cmd_room_memory(
        args(
            room_id="core-smoke",
            request_summary=None,
            current_summary="Ready for core-only smoke",
            next_action=None,
            blocker_summary=None,
            blocked_by=None,
            open_questions=None,
            clear_open_questions=False,
            clear_blocker=False,
            phase="execution",
            execution_cwd=str(tmp_path / "worker"),
        )
    )
    cmd_handoff_create(
        args(
            handoff_id="core-handoff",
            room="core-smoke",
            to="worker-a",
            task="Create evidence for the core smoke test",
            priority="high",
            scope="test fixture only",
            report_back="Return files and command evidence",
            execution_mode="direct",
            kind="implementation",
            constraints=["Do not call runtime dispatch"],
            acceptance_criteria=["Core smoke evidence is recorded"],
            non_goals=["Do not start tmux"],
            invariants=["dispatch-plan remains read-only"],
            failure_examples=["Runtime dispatch is executed"],
            validation=["pytest tests/test_revision1_core_smoke.py -q"],
        )
    )
    capsys.readouterr()


def test_core_smoke_4a_init_peer_room_handoff_brief(orch_state, tmp_path, capsys):
    create_core_room_and_handoff(tmp_path, capsys)

    cmd_handoff_brief(args(handoff_id="core-handoff"))

    out = capsys.readouterr().out
    assert "core-handoff" in out
    assert "core-smoke" in out
    assert "Prove the CLI/YAML core loop works without runtime dispatch" in out
    assert "Core smoke evidence is recorded" in out
    assert "Do not start tmux" in out


def test_core_smoke_4b_dispatch_plan_claim_complete_review_approve(
    orch_state, tmp_path, monkeypatch, capsys
):
    create_core_room_and_handoff(tmp_path, capsys)

    def fail_if_tmux_is_checked(_name):
        raise AssertionError("dispatch-plan should not call tmux with no sessions")

    monkeypatch.setattr(dispatch, "_tmux_session_exists", fail_if_tmux_is_checked)

    handoff_path = storage.handoff_path("core-handoff")
    before_plan = open(handoff_path).read()
    cmd_handoff_dispatch_plan(args(handoff_id="core-handoff"))
    after_plan = open(handoff_path).read()
    plan_out = capsys.readouterr().out

    assert "fresh_session" in plan_out
    assert before_plan == after_plan

    cmd_handoff_claim(args(handoff_id="core-handoff", by="worker-a"))
    cmd_handoff_complete(
        args(
            handoff_id="core-handoff",
            by="worker-a",
            summary="Core smoke evidence recorded",
            files=["tests/test_revision1_core_smoke.py"],
            verifications=["pytest tests/test_revision1_core_smoke.py -q"],
            risks=[],
            validation_covers=["1:pytest tests/test_revision1_core_smoke.py -q passed"],
            task_criterion_covers=["1:Evidence recorded in completion payload"],
            room_criterion_covers=[],
        )
    )
    cmd_handoff_review(args(handoff_id="core-handoff"))

    cmd_handoff_create(
        args(
            handoff_id="self-review-handoff",
            room="core-smoke",
            to="reviewer-a",
            task="Prove a reviewer cannot approve their own completed work",
            priority="medium",
            scope="test fixture only",
            report_back="Return self-review rejection evidence",
            execution_mode="direct",
            kind="implementation",
            constraints=[],
            acceptance_criteria=[],
            non_goals=[],
            invariants=[],
            failure_examples=[],
            validation=[],
        )
    )
    cmd_handoff_claim(args(handoff_id="self-review-handoff", by="reviewer-a"))
    cmd_handoff_complete(
        args(
            handoff_id="self-review-handoff",
            by="reviewer-a",
            summary="Completed by the same reviewer peer",
            files=[],
            verifications=[],
            risks=[],
            validation_covers=[],
            task_criterion_covers=[],
            room_criterion_covers=[],
        )
    )
    capsys.readouterr()

    with pytest.raises(SystemExit) as exc:
        cmd_handoff_approve(
            args(
                handoff_id="self-review-handoff",
                by="reviewer-a",
                note="Reviewer self-review should be rejected",
            )
        )
    assert exc.value.code == 1
    assert "Self-review is not allowed" in capsys.readouterr().err

    cmd_handoff_approve(
        args(
            handoff_id="core-handoff",
            by="reviewer-a",
            note="Core smoke completed with explicit validation and acceptance coverage",
        )
    )

    state = storage.read_state(handoff_path)
    assert state["handoff"]["status"] == "completed"
    assert state["review"]["outcome"] == "approved"
    assert state["resolution"]["completed_by"] == "worker-a"
    assert state["resolution"]["acceptance_coverage"]["task"][0]["criterion_index"] == 1
