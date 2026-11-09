"""Explicit native user authority; authored inputs, no model or process launch."""

import copy
import hashlib
import json
import subprocess
from pathlib import Path

import pytest
from lib import hierarchy as org, host_protocol as host, storage
from lib.allocations import BASIS_SECTIONS
from tests.test_hierarchy import setup
from tests.test_host_protocol import AuthoredMockModel
from tests.test_revision1_core_smoke import add_peer, orch_state

MISSING = object()


@pytest.fixture(autouse=True)
def no_process(monkeypatch):
    calls = []

    def reject(*args, **kwargs):
        calls.append(repr(args))
        raise AssertionError("Native authority tests must never launch a process")

    monkeypatch.setattr(subprocess, "Popen", reject)
    yield calls
    assert calls == []


def inputs(tmp, flag=MISSING, *, user=True, options=False):
    request, policy = setup(tmp)
    policy.update(failure_policy="strict", budget_mode="overall")
    policy["limits"] = dict(max_dispatches=60, max_minutes=30)
    if flag is not MISSING:
        policy["user_authority"] = flag
    if options:
        choice = dict(models=["authored-model"], efforts=["low"], tools=["Read", "Write"])
        policy["options"] = dict(judgment=copy.deepcopy(choice), small=copy.deepcopy(choice))
        policy["cto_profile"] = dict(model="authored-model", effort="low", tools=["Read", "Write"])
        policy["limits"]["max_consecutive_failures"] = 2
        request["basis_markdown"] = "\n".join(
            "## " + s + "\nTest-author explicit planning basis.\n" for s in BASIS_SECTIONS
        )
        for team in request["teams"]:
            team["role_spec"] = dict(
                capabilities=[team["id"]],
                model="authored-model",
                effort="low",
                tools=["Read", "Write"],
                rationale="Test-author role selection",
            )
    elif user:
        add_peer("inbox", "specialist", tmp, "")
        policy["actors"].append(
            dict(
                peer="inbox",
                roles=["user"],
                tier="judgment",
                available=True,
                remaining_minutes=60,
                capabilities=[],
            )
        )
    return request, policy


def prepare(entry, tmp, request, policy):
    if entry == "core":
        return org.prepare_goal(request, policy, "dot")["room"], None
    host.prepare(
        dict(request_id="demo", message="Test-author native user authority", cwd=str(tmp)),
        policy,
        "dot",
    )
    planner = AuthoredMockModel("prepare", {"goal": request})
    result = host.step("demo", "plan", "dot", adapter=planner)
    assert result["state"] == "applied" and planner.calls == 1
    return host._read("demo")["root_room"], "demo"


def state_bytes():
    return {
        str(p): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in Path(storage.ORCHESTRATOR_DIR).rglob("*")
        if p.is_file() and p.suffix in (".yaml", ".md")
    }


def question(rid):
    result = org.escalate(rid, "dot", "Test-author asks which supported interpretation to use")
    root, organization = org._root(rid)
    assert organization["status"] == "needs_user"
    return root, organization, result["decision"]["event_id"]


@pytest.mark.parametrize("entry", ["core", "org"])
def test_fixed_strict_user_answer_closes_question_without_quality_or_budget_reset(
    orch_state, tmp_path, entry
):
    request, policy = inputs(tmp_path, True)
    rid, sid = prepare(entry, tmp_path, request, policy)
    root, before, qid = question(rid)
    assert before["pending_question"] == qid
    assert before["decisions"][-1]["answered"] is False
    counters = (
        before["dispatches"],
        {k: (v["dispatches"], v["reworks"]) for k, v in before["teams"].items()},
    )
    original_policy = copy.deepcopy(before["policy"])
    if sid:
        # Explicit fixture precondition to exercise the existing ready transition.
        # The fixed-profile escalate return itself does not sync host.status.
        state = host._read(sid)
        state["status"] = "needs_user"
        host._save(sid, state)
    directive = org.user_directive(
        rid, "Use the supported existing interpretation", {"scope": "cto"}, reply_to=qid, by="inbox"
    )
    result = org.resume_goal(
        rid,
        "inbox",
        "Answer recorded; perform the normal independent review",
        user_answer=directive["id"],
    )
    root, after = org._root(rid)
    assert result["status"] == after["status"] == "active"
    assert "pending_question" not in after
    saved = next(d for d in after["decisions"] if d["event_id"] == qid)
    assert saved["answered"] is True and saved["answer"]["directive_id"] == directive["id"]
    event = after["events"][-1]
    assert event["kind"] == "goal_resumed" and event["actor"] == "inbox"
    assert event["references"] == [directive["id"], qid]
    assert event["details"] == dict(budget_reset=False, quality_decision="not_performed")
    assert (
        after["dispatches"],
        {k: (v["dispatches"], v["reworks"]) for k, v in after["teams"].items()},
    ) == counters
    assert after["policy"] == original_policy and not after.get("integration")
    if sid:
        assert host._read(sid)["status"] == "ready"
    (tmp_path / "authority-observation.json").write_text(
        json.dumps(
            dict(
                entry=entry,
                question=qid,
                directive=directive["id"],
                resumed=event,
                counters_before=counters,
                counters_after=(
                    after["dispatches"],
                    {k: (v["dispatches"], v["reworks"]) for k, v in after["teams"].items()},
                ),
                quality_accepted=False,
                provider_processes=0,
            ),
            ensure_ascii=False,
            indent=2,
        )
    )


@pytest.mark.parametrize("entry", ["core", "org"])
@pytest.mark.parametrize("flag", [MISSING, False], ids=["absent", "false"])
def test_fixed_policy_without_authority_preserves_original_user_resume_refusal(
    orch_state, tmp_path, entry, flag
):
    request, policy = inputs(tmp_path, flag, user=False)
    rid, sid = prepare(entry, tmp_path, request, policy)
    root, organization, qid = question(rid)
    assert "pending_question" not in organization
    before = state_bytes()
    with pytest.raises(
        ValueError, match="^User decision requires a new authorized goal; no automatic resume$"
    ):
        org.resume_goal(rid, "dot", "Test-author answer cannot add authority")
    assert state_bytes() == before


@pytest.mark.parametrize("entry", ["core", "org"])
@pytest.mark.parametrize("flag", [0, 1, 1.0, "true", None, []])
def test_non_boolean_authority_rejected_before_native_mutation(orch_state, tmp_path, entry, flag):
    request, policy = inputs(tmp_path, flag, user=False)
    before = state_bytes()
    with pytest.raises(ValueError, match="^user_authority must be a boolean$"):
        prepare(entry, tmp_path, request, policy)
    assert state_bytes() == before


@pytest.mark.parametrize("entry", ["core", "org"])
def test_flag_does_not_create_an_unregistered_user_actor(orch_state, tmp_path, entry):
    request, policy = inputs(tmp_path, True, user=False)
    rid, sid = prepare(entry, tmp_path, request, policy)
    root, organization, qid = question(rid)
    before = state_bytes()
    with pytest.raises(ValueError, match="^Actor lacks the required scoped role$"):
        org.user_directive(rid, "Test-author answer", {"scope": "cto"}, reply_to=qid, by="inbox")
    with pytest.raises(ValueError, match="^Actor lacks the required scoped role$"):
        org.resume_goal(rid, "inbox", "Test-author answer", user_answer="missing-directive")
    assert state_bytes() == before


@pytest.mark.parametrize("entry", ["core", "org"])
@pytest.mark.parametrize("when", ["directive", "resume"])
def test_answer_must_reference_current_pending_question(orch_state, tmp_path, entry, when):
    request, policy = inputs(tmp_path, True)
    rid, sid = prepare(entry, tmp_path, request, policy)
    root, organization, qid = question(rid)
    if when == "directive":
        before = state_bytes()
        with pytest.raises(
            org.DirectiveInputError, match="^Answer must reference the pending question$"
        ):
            org.user_directive(
                rid,
                "Test-author stale reply",
                {"scope": "cto"},
                reply_to="stale-question",
                by="inbox",
            )
    else:
        directive = org.user_directive(
            rid, "Test-author first reply", {"scope": "cto"}, reply_to=qid, by="inbox"
        )
        org.escalate(rid, "dot", "Test-author second distinct pending question")
        before = state_bytes()
        with pytest.raises(ValueError, match="^User answer must reference the pending question$"):
            org.resume_goal(
                rid, "inbox", "Do not reuse the old answer", user_answer=directive["id"]
            )
    assert state_bytes() == before


@pytest.mark.parametrize("entry", ["core", "org"])
@pytest.mark.parametrize("flag", [MISSING, False, True], ids=["absent", "false", "true"])
def test_options_policy_user_authority_remains_enabled(orch_state, tmp_path, entry, flag):
    request, policy = inputs(tmp_path, flag, options=True)
    rid, sid = prepare(entry, tmp_path, request, policy)
    root, organization, qid = question(rid)
    assert organization["pending_question"] == qid
    directive = org.user_directive(
        rid, "Test-author options reply", {"scope": "cto"}, reply_to=qid, by="user"
    )
    count = organization["dispatches"]
    assert (
        org.resume_goal(rid, "user", "Existing options resume", user_answer=directive["id"])[
            "status"
        ]
        == "active"
    )
    root, after = org._root(rid)
    assert after["dispatches"] == count
    assert after["events"][-1]["kind"] == "goal_resumed"
    assert after["events"][-1]["details"] == dict(
        budget_reset=False, quality_decision="not_performed"
    )


@pytest.mark.parametrize("entry", ["core", "org"])
def test_non_boolean_flag_rejected_in_options_before_actor_registration(
    orch_state, tmp_path, entry
):
    request, policy = inputs(tmp_path, 1, options=True)
    before = state_bytes()
    with pytest.raises(ValueError, match="^user_authority must be a boolean$"):
        prepare(entry, tmp_path, request, policy)
    assert state_bytes() == before
