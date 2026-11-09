"""Post-acceptance fixed-profile user questions cannot reopen quality."""

import copy
import hashlib
import json
import subprocess
from pathlib import Path
import pytest
from lib import hierarchy as org, host_protocol as host, storage
from tests.test_revision1_core_smoke import orch_state
from tests.test_user_authority import inputs, prepare, state_bytes
from tests.test_hierarchy import allocation_receipt, run_team, evaluate_goal_fixture
from tests.test_host_protocol import AuthoredMockModel


@pytest.fixture(autouse=True)
def no_provider_process(monkeypatch):
    calls = []

    def forbidden(*args, **kwargs):
        calls.append(args)
        raise AssertionError("W14 native authored fixture must not spawn provider/auth/network")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    yield calls
    assert calls == []


def accepted_goal(tmp_path, entry):
    request, policy = inputs(tmp_path, True)
    rid, sid = prepare(entry, tmp_path, request, policy)
    for tid, team in org._root(rid)[1]["teams"].items():
        org.review_allocation(
            rid,
            tid,
            team["lead"],
            allocation_receipt(rid, tid),
            "Explicit authored independent allocation inspection",
        )
    run_team(rid, "dev", "interface=v2")
    run_team(rid, "design", "interface=v2")
    assert (
        evaluate_goal_fixture(rid, "dot", "Independent authored whole-goal inspection")["status"]
        == "accepted"
    )
    assert org.report_goal(rid)["accepted"] is True
    return rid, sid


def quality_snapshot(rid):
    root, organization = org._root(rid)
    teams = {
        tid: copy.deepcopy(org._read(team["handoff"]))
        for tid, team in organization["teams"].items()
    }
    return {
        "integration": copy.deepcopy(organization["integration"]),
        "teams": teams,
        "accepted_events": copy.deepcopy(
            [
                event
                for event in organization["events"]
                if event["kind"] in ("goal_inspection_accepted", "team_approved", "goal_accepted")
            ]
        ),
        "policy": copy.deepcopy(organization["policy"]),
    }


def ask(entry, rid, sid, turn, note):
    if entry == "core":
        return org.escalate(rid, "dot", note), None
    model = AuthoredMockModel("escalate", {}, note)
    result = host.step(sid, turn, "dot", adapter=model)
    assert model.calls == 1 and result["state"] == "applied"
    assert "escalate" in model.inputs[0]["host_protocol"]["allowed_actions"]
    assert "ask-user" not in model.inputs[0]["host_protocol"]["allowed_actions"]
    return result["result"], result


@pytest.mark.parametrize("entry", ["core", "org"])
def test_accepted_user_question_is_advisory_repeat_and_resume_refused_report_current(
    orch_state, tmp_path, entry
):
    rid, sid = accepted_goal(tmp_path, entry)
    before = quality_snapshot(rid)
    note = "Test-author post-acceptance suggestion: explain the delivered interface more clearly"
    result, terminal = ask(entry, rid, sid, "post-acceptance", note)
    assert result["status"] == "accepted"
    decision = result["decision"]
    assert (
        decision["advisory"] is True
        and decision["post_acceptance"] is True
        and decision["target"] == "user"
    )
    assert decision["answered"] is False and decision["repeat_count"] == 1
    organization = org._root(rid)[1]
    event = next(e for e in organization["events"] if e["id"] == decision["event_id"])
    assert event["kind"] == "decision_required" and event["details"] == dict(
        target="user", repeat_count=1, advisory=True, post_acceptance=True
    )
    assert organization["status"] == "accepted" and "pending_question" not in organization
    assert quality_snapshot(rid) == before
    assert not any(e["kind"] == "goal_resumed" for e in organization["events"])
    repeat, repeat_turn = ask(entry, rid, sid, "post-acceptance-repeat", note)
    assert repeat["status"] == "existing" and repeat["decision"] == decision
    organization = org._root(rid)[1]
    assert len([e for e in organization["events"] if e["kind"] == "decision_required"]) == 1
    assert len(organization["decisions"]) == 1 and quality_snapshot(rid) == before
    unchanged = state_bytes()
    errors = {}
    # resume_goal is intentionally unchanged: accepted never enters its
    # needs_user/pending_question branch. These are the real existing guards.
    for actor, message in [
        ("inbox", "Actor lacks the required scoped role"),
        ("dot", "User decision requires a new authorized goal; no automatic resume"),
    ]:
        with pytest.raises(ValueError, match="^" + message + "$") as error:
            org.resume_goal(
                rid,
                actor,
                "An advisory answer cannot reopen this accepted result",
                user_answer=decision["event_id"],
            )
        errors[actor] = str(error.value)
        assert state_bytes() == unchanged
    report = org.report_goal(rid)
    assert (
        report["accepted"] is True and report["evidence_current"] is True and report["issues"] == []
    )
    assert quality_snapshot(rid) == before and not any(
        e["kind"] == "goal_resumed" for e in report["events"]
    )
    (tmp_path / "post-acceptance-observation.json").write_text(
        json.dumps(
            dict(
                entry=entry,
                decision=decision,
                event=event,
                terminal_turn=terminal,
                repeat_turn=repeat_turn,
                resume_errors=errors,
                report=report,
                quality_unchanged=True,
                model_processes=0,
            ),
            ensure_ascii=False,
            indent=2,
        )
    )


@pytest.mark.parametrize("entry", ["core", "org"])
def test_pre_acceptance_user_question_keeps_existing_stop_contract(orch_state, tmp_path, entry):
    request, policy = inputs(tmp_path, True)
    rid, sid = prepare(entry, tmp_path, request, policy)
    result, turn = ask(
        entry, rid, sid, "ordinary-question", "A required clarification before any acceptance"
    )
    organization = org._root(rid)[1]
    assert result["status"] == "needs_user" and organization["status"] == "needs_user"
    assert organization["pending_question"] == result["decision"]["event_id"]
    assert not result["decision"].get("advisory") and not result["decision"].get("post_acceptance")
    assert not organization.get("integration")
    event = next(e for e in organization["events"] if e["id"] == result["decision"]["event_id"])
    assert event["details"] == dict(target="user", repeat_count=1)


@pytest.mark.parametrize("entry", ["core", "org"])
def test_cto_target_branch_is_unchanged_even_after_acceptance(orch_state, tmp_path, entry):
    rid, sid = accepted_goal(tmp_path, entry)
    before = quality_snapshot(rid)
    result = org.escalate(rid, "dev-lead", "Existing team-to-CTO escalation semantics", "dev")
    organization = org._root(rid)[1]
    decision = result["decision"]
    assert result["status"] == "needs_cto" and organization["status"] == "needs_cto"
    assert decision["target"] == "cto" and decision["team"] == "dev"
    assert not decision.get("advisory") and not decision.get("post_acceptance")
    event = next(e for e in organization["events"] if e["id"] == decision["event_id"])
    assert event["details"] == dict(target="cto", team="dev", repeat_count=1)
    assert quality_snapshot(rid) == before
