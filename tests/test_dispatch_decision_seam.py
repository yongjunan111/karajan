import pytest

from lib import dispatch


TARGET_PEER = "worker-a"
ROOM_ID = "room-a"
HANDOFF_ID = "handoff-a"
DEFAULT_PEER = object()


def handoff(status="open"):
    return {
        "id": HANDOFF_ID,
        "to": TARGET_PEER,
        "room_id": ROOM_ID,
        "status": status,
    }


def peer_entry():
    return {"id": TARGET_PEER, "type": "worker", "cwd": "/tmp/project"}


def session_state(
    session_id,
    *,
    status="idle",
    handoff_id="",
    tmux_session=None,
    tmux_target="%1",
    room_id=ROOM_ID,
):
    return {
        "session": {
            "id": session_id,
            "peer_id": TARGET_PEER,
            "status": status,
            "room_id": room_id,
            "handoff_id": handoff_id,
            "dirty": False,
            "lease_until": "",
            "tmux_session": tmux_session or f"tmux-{session_id}",
            "tmux_target": tmux_target,
        }
    }


def evaluation(state, verdict, reason="test reason"):
    return {"state": state, "verdict": verdict, "reason": reason}


def decide(
    *,
    h=None,
    peer=DEFAULT_PEER,
    handoff_status="open",
    review_state="none",
    peer_sessions=None,
    evaluations=None,
    parse_errors=None,
    blocker_summary="",
    blocked_by="",
):
    h = h or handoff(status=handoff_status)
    return dispatch._compute_dispatch_decision(
        h=h,
        peer_entry=peer_entry() if peer is DEFAULT_PEER else peer,
        target_peer=h.get("to", ""),
        handoff_room=h.get("room_id", ROOM_ID),
        handoff_id=h.get("id", HANDOFF_ID),
        handoff_status=handoff_status,
        handoff_kind="implementation",
        review_state=review_state,
        peer_sessions=peer_sessions or [],
        session_evaluations=evaluations or [],
        session_parse_errors=parse_errors or [],
        room_blocker_summary=blocker_summary,
        room_blocked_by=blocked_by,
    )


def test_four_outcomes_are_pinned(monkeypatch):
    monkeypatch.setattr(dispatch, "_tmux_session_exists", lambda _name: True)

    fresh = decide()
    assert fresh["outcome"] == "fresh_session"
    assert "No existing sessions" in fresh["reasons"][0]

    reusable = session_state("reuse")
    reuse = decide(
        peer_sessions=[reusable],
        evaluations=[evaluation(reusable, "eligible", "clean")],
    )
    assert reuse["outcome"] == "reuse_existing_session"
    assert reuse["chosen_session"] == reusable

    busy = session_state("busy", status="busy", handoff_id=HANDOFF_ID)
    wait = decide(
        peer_sessions=[busy],
        evaluations=[evaluation(busy, "ineligible", "busy")],
    )
    assert wait["outcome"] == "wait_for_existing_assignment"

    missing_peer = decide(peer=None)
    assert missing_peer["outcome"] == "cannot_allocate"
    assert "not found in peer registry" in missing_peer["reasons"][0]


@pytest.mark.parametrize(
    ("status", "review_state", "reason"),
    [
        ("completed", "pending_review", "pending review"),
        ("completed", "approved", "completed and approved"),
        ("completed", "changes_requested", "changes_requested"),
        ("blocked", "none", "Handoff is blocked"),
    ],
)
def test_non_dispatchable_statuses_fail_closed(status, review_state, reason):
    decision = decide(handoff_status=status, review_state=review_state)

    assert decision["outcome"] == "cannot_allocate"
    assert any(reason in r for r in decision["reasons"])


def test_room_blocker_is_hard_stop():
    decision = decide(blocker_summary="waiting for human approval", blocked_by="owner")

    assert decision["outcome"] == "cannot_allocate"
    assert decision["reasons"][0] == "Room is blocked"
    assert "blocker_summary: waiting for human approval" in decision["reasons"]
    assert "blocked_by: owner" in decision["reasons"]


def test_session_parse_errors_fail_closed_before_allocation():
    decision = decide(parse_errors=["bad-session.yaml"])

    assert decision["outcome"] == "cannot_allocate"
    assert "bad-session.yaml" in decision["reasons"][0]
    assert "Cannot trust runtime state" in decision["reasons"][1]


def test_stale_same_handoff_binding_skips_to_reuse(monkeypatch):
    monkeypatch.setattr(dispatch, "_tmux_session_exists", lambda name: name != "dead-tmux")
    stale = session_state(
        "stale",
        status="busy",
        handoff_id=HANDOFF_ID,
        tmux_session="dead-tmux",
    )
    reusable = session_state("reuse", status="idle", handoff_id="", tmux_session="live-tmux")

    decision = decide(
        peer_sessions=[stale, reusable],
        evaluations=[
            evaluation(stale, "ineligible", "dead tmux"),
            evaluation(reusable, "eligible", "clean"),
        ],
    )

    assert decision["outcome"] == "reuse_existing_session"
    assert decision["chosen_session"] == reusable
    assert any("stale session binding" in r for r in decision["reasons"])


def test_stale_same_handoff_binding_skips_to_fresh(monkeypatch):
    monkeypatch.setattr(dispatch, "_tmux_session_exists", lambda _name: False)
    stale = session_state(
        "stale",
        status="busy",
        handoff_id=HANDOFF_ID,
        tmux_session="dead-tmux",
    )

    decision = decide(
        peer_sessions=[stale],
        evaluations=[evaluation(stale, "ineligible", "dead tmux")],
    )

    assert decision["outcome"] == "fresh_session"
    assert any("stale session binding" in r for r in decision["reasons"])
    assert any("none eligible for reuse" in r for r in decision["reasons"])
