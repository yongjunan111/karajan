import copy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from lib import cto, storage
from lib.handoffs import (
    cmd_handoff_claim,
    cmd_handoff_complete,
    cmd_handoff_approve,
    cmd_handoff_request_changes,
    cmd_handoff_rework,
)
from lib.init import cmd_init
from tests.test_revision1_core_smoke import orch_state, add_peer


def contract(tmp_path):
    return {
        "request_id": "cto-demo",
        "message": "Update a local fixture",
        "cwd": str(tmp_path),
        "acceptance_criteria": ["Fixture contains expected content"],
        "validation": ["Read fixture and check content"],
        "capabilities": ["implement"],
        "evidence_checks": [
            {"path": "fixture.txt", "contains": "expected content", "criterion": 1, "validation": 1}
        ],
    }


def policy():
    return {
        "limits": {"max_reworks": 1, "max_dispatches": 2, "max_minutes": 30},
        "workers": [
            {
                "peer": "worker-a",
                "capabilities": ["implement"],
                "available": True,
                "remaining_minutes": 60,
                "model": "replaceable-name",
            },
            {
                "peer": "reviewer-a",
                "capabilities": ["review", "design"],
                "available": True,
                "remaining_minutes": 60,
            },
        ],
    }


def setup(tmp_path):
    cmd_init(SimpleNamespace())
    add_peer("worker-a", "worker", tmp_path, "implement")
    add_peer("reviewer-a", "reviewer", tmp_path, "review,design")


def test_prepare_and_offline_completion(orch_state, tmp_path):
    setup(tmp_path)
    result = cto.prepare(contract(tmp_path), policy())
    assert result["status"] == "prepared" and not result["design_required"]
    assert cto.prepare(contract(tmp_path), policy())["status"] == "existing"
    changed = contract(tmp_path)
    changed["message"] = "different"
    with pytest.raises(ValueError, match="different"):
        cto.prepare(changed, policy())
    h = result["handoff"]
    from lib.cto_runtime import execute, verify, OfflineFixtureAdapter

    execute(h, OfflineFixtureAdapter({"fixture.txt": "expected content"}))
    verify(h, "reviewer-a")
    cmd_handoff_approve(SimpleNamespace(handoff_id=h, by="reviewer-a", note="Read actual fixture"))
    state = storage.read_state(storage.handoff_path(h))
    assert state["handoff"]["status"] == "completed"
    assert state["review"]["outcome"] == "approved"
    assert state["resolution"]["contract_sha256"]


def test_stops_and_design_blocker(orch_state, tmp_path):
    setup(tmp_path)
    req = contract(tmp_path)
    req["open_questions"] = ["Destructive operation authorized?"]
    assert cto.prepare(req, policy())["status"] == "needs_user"
    assert not __import__("os").path.exists(storage.room_state_path("task-cto-demo"))
    req.pop("open_questions")
    req["judgment"] = True
    result = cto.prepare(req, policy())
    assert result["designer"] == "reviewer-a"
    assert storage.read_state(storage.room_state_path(result["room"]))["lifecycle"][
        "blocker_summary"
    ]


def test_no_model_name_inference(orch_state, tmp_path):
    setup(tmp_path)
    reg = storage.read_state(storage.PEER_REGISTRY_PATH)
    p = policy()
    p["workers"][0]["available"] = False
    assert cto.plan(contract(tmp_path), p, reg)["status"] == "needs_user"
    p = policy()
    p["workers"][0]["remaining_minutes"] = 10
    assert cto.plan(contract(tmp_path), p, reg)["status"] == "needs_user"
    req = contract(tmp_path)
    req["acceptance_criteria"] = []
    with pytest.raises(ValueError, match="required"):
        cto.plan(req, policy(), reg)


def test_dispatch_budget_and_deadline(orch_state, tmp_path):
    setup(tmp_path)
    result = cto.prepare(contract(tmp_path), policy())
    state = storage.read_state(storage.handoff_path(result["handoff"]))
    with storage.transaction():
        cto.reserve_dispatch(state)
        cto.reserve_dispatch(state)
    with pytest.raises(ValueError, match="exhausted"):
        cto.reserve_dispatch(state)
    state["execution"]["cto"]["dispatches"] = 0
    state["execution"]["cto"]["prepared_at"] = (
        datetime.now(timezone.utc) - timedelta(hours=1)
    ).isoformat()
    with pytest.raises(ValueError, match="expired"):
        cto.check_budget(state)


def test_rework_limit_and_resume_child(orch_state, tmp_path):
    setup(tmp_path)
    result = cto.prepare(contract(tmp_path), policy())
    h = result["handoff"]
    cmd_handoff_claim(SimpleNamespace(handoff_id=h, by="worker-a"))
    cmd_handoff_complete(
        SimpleNamespace(
            handoff_id=h,
            by="worker-a",
            summary="Needs revision",
            files=[],
            verifications=[],
            risks=[],
        )
    )
    cmd_handoff_request_changes(
        SimpleNamespace(
            handoff_id=h, by="reviewer-a", note="Fix fixture", must_address=["Add missing fixture"]
        )
    )
    cmd_handoff_rework(SimpleNamespace(handoff_id=h, by="reviewer-a", to=None))
    state = storage.read_state(storage.handoff_path(h))
    child = state["rework_children"][0]
    with pytest.raises(SystemExit):
        cmd_handoff_rework(SimpleNamespace(handoff_id=h, by="reviewer-a", to=None))
    cmd_handoff_claim(SimpleNamespace(handoff_id=child, by="worker-a"))
    cmd_handoff_complete(
        SimpleNamespace(
            handoff_id=child,
            by="worker-a",
            summary="Still incomplete",
            files=[],
            verifications=[],
            risks=[],
        )
    )
    cmd_handoff_request_changes(
        SimpleNamespace(
            handoff_id=child, by="reviewer-a", note="Still missing", must_address=["Add fixture"]
        )
    )
    with pytest.raises(SystemExit):
        cmd_handoff_rework(SimpleNamespace(handoff_id=child, by="reviewer-a", to=None))


def test_budget_blocks_plan_and_runtime_before_launch(orch_state, tmp_path, monkeypatch, capsys):
    from lib import dispatch

    setup(tmp_path)
    result = cto.prepare(contract(tmp_path), policy())
    h = result["handoff"]
    state = storage.read_state(storage.handoff_path(h))
    state["execution"]["cto"]["dispatches"] = 2
    storage.write_state(storage.handoff_path(h), state)
    monkeypatch.setattr(dispatch, "_scan_sessions", lambda: ([], []))

    def forbidden(*args, **kwargs):
        pytest.fail("budget stop must precede runtime creation")

    monkeypatch.setattr(dispatch, "_tmux_create_session", forbidden)
    dispatch.cmd_handoff_dispatch_plan(SimpleNamespace(handoff_id=h))
    assert "budget exhausted" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        dispatch.cmd_handoff_dispatch(SimpleNamespace(handoff_id=h))
