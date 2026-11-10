"""A lead decides whether a member task is small. Authored fixtures; no model calls.

Member tasks go to the small tier by default. For a task that cannot be split into
small-model tasks, the lead may assign a judgment-tier member with a public reason, where
the operator's policy provides one. The choice is recorded in the Room and counted apart
in the report.
"""

import copy
from pathlib import Path

import pytest

from lib import hierarchy as org, host_protocol as host, storage
from lib.allocations import BASIS_SECTIONS
from tests.test_hierarchy import (
    EditFixture,
    allocation_receipt,
    prepare_reviewed,
    review_member_fixture,
    setup,
    spec,
    submit_team_fixture,
)
from tests.test_host_protocol import AuthoredMockModel
from tests.test_revision1_core_smoke import add_peer, orch_state

REASON = "One parser state machine; splitting it would break the invariant it holds as a whole"


def with_judgment_member(tmp_path):
    request, policy = setup(tmp_path)
    add_peer("dev-senior", "worker", tmp_path, "dev")
    policy["actors"].append(
        dict(
            peer="dev-senior",
            roles=["member"],
            tier="judgment",
            capabilities=["dev"],
            available=True,
            remaining_minutes=60,
        )
    )
    return request, policy


def judgment_spec(id="one", source=None):
    return dict(spec("dev", id, source), tier="judgment", tier_reason=REASON)


def assignment_events(rid):
    return [
        event
        for event in org.report_goal(rid)["events"]
        if event["kind"] in ("member_assigned", "member_rework_assigned")
    ]


def test_member_is_small_by_default_and_its_records_are_unchanged(orch_state, tmp_path):
    rid = prepare_reviewed(*with_judgment_member(tmp_path))["room"]
    hid = org.delegate(rid, "dev", "dev-lead", [spec("dev")])["children"][0]
    state = org._read(hid)
    assert state["handoff"]["to"] == "dev-member"
    assert "member_tier" not in state["execution"]["hierarchy"]
    assert "tier_reason" not in state["execution"]["hierarchy"]
    (event,) = assignment_events(rid)
    assert "member_tier" not in event["details"] and "tier_reason" not in event["details"]
    assert org.report_goal(rid)["member_tiers"] == {
        "small": {"assigned": 1, "accepted": 0, "current": [hid]},
        "judgment": {"assigned": 0, "accepted": 0, "current": []},
    }


def test_lead_gives_an_unsplittable_task_to_a_judgment_member_with_a_recorded_reason(
    orch_state, tmp_path
):
    rid = prepare_reviewed(*with_judgment_member(tmp_path))["room"]
    hid = org.delegate(rid, "dev", "dev-lead", [judgment_spec()])["children"][0]
    state = org._read(hid)
    assert state["handoff"]["to"] == "dev-senior"
    assert state["execution"]["hierarchy"]["member_tier"] == "judgment"
    assert state["execution"]["hierarchy"]["tier_reason"] == REASON
    (event,) = assignment_events(rid)
    assert event["details"]["member_tier"] == "judgment"
    assert event["details"]["tier_reason"] == REASON
    assert event["details"]["member"] == "dev-senior"
    # The same event, reason included, is in the goal Room and the team Room.
    for room in (rid, event["team_room"]):
        log = Path(storage.room_log_path(room)).read_text()
        assert event["id"] in log and REASON in log
    org.execute_member(hid, "dev-lead", EditFixture({"dev.txt": "interface=v2"}))
    review_member_fixture(hid, "dev-lead", True, "Actual interface verified")
    assert org.report_goal(rid)["member_tiers"] == {
        "small": {"assigned": 0, "accepted": 0, "current": []},
        "judgment": {"assigned": 1, "accepted": 1, "current": [hid]},
    }
    submit_team_fixture(rid, "dev", "dev-lead", "Accepted member evidence submitted")
    team_handoff = org._read(org._root(rid)[1]["teams"]["dev"]["handoff"])
    (ledger,) = team_handoff["execution"]["child_handoffs"]
    assert ledger["id"] == hid and ledger["model_target"] == "configured-judgment-tier"


@pytest.mark.parametrize(
    "change,message",
    [
        (dict(tier="judgment"), "requires tier_reason"),
        (dict(tier="judgment", tier_reason="   "), "requires tier_reason"),
        (dict(tier="judgment", tier_reason="x" * 1001), "requires tier_reason"),
        (dict(tier="judgment", tier_reason=["not text"]), "requires tier_reason"),
        (dict(tier="small", tier_reason=REASON), "only to a judgment-tier member"),
        (dict(tier_reason=REASON), "only to a judgment-tier member"),
        (dict(tier="large", tier_reason=REASON), "small or judgment"),
        (dict(tier=None), "small or judgment"),
    ],
)
def test_tier_choice_is_refused_without_its_reason_or_with_a_stray_one(
    orch_state, tmp_path, change, message
):
    rid = prepare_reviewed(*with_judgment_member(tmp_path))["room"]
    with pytest.raises(ValueError, match=message):
        org.delegate(rid, "dev", "dev-lead", [dict(spec("dev"), **change)])
    assert org._root(rid)[1]["teams"]["dev"]["children"] == []
    assert assignment_events(rid) == []


def test_explicit_small_tier_is_the_default(orch_state, tmp_path):
    rid = prepare_reviewed(*with_judgment_member(tmp_path))["room"]
    hid = org.delegate(rid, "dev", "dev-lead", [dict(spec("dev"), tier="small")])["children"][0]
    assert org._read(hid)["handoff"]["to"] == "dev-member"
    assert "member_tier" not in org._read(hid)["execution"]["hierarchy"]
    assert org.report_goal(rid)["member_tiers"]["small"]["current"] == [hid]


def test_without_a_judgment_member_in_the_policy_members_stay_small(orch_state, tmp_path):
    request, policy = setup(tmp_path)
    assert not org.judgment_members_allowed(policy)
    rid = prepare_reviewed(request, policy)["room"]
    with pytest.raises(ValueError, match="No available member.*tier"):
        org.delegate(rid, "dev", "dev-lead", [judgment_spec()])
    assert org._root(rid)[1]["teams"]["dev"]["children"] == []
    # A judgment-tier lead is not a judgment-tier member.
    assert "member" not in next(a for a in policy["actors"] if a["peer"] == "design-lead")["roles"]


def test_small_tier_request_never_falls_back_to_a_judgment_member(orch_state, tmp_path):
    request, policy = with_judgment_member(tmp_path)
    next(a for a in policy["actors"] if a["peer"] == "dev-member")["available"] = False
    rid = prepare_reviewed(request, policy)["room"]
    with pytest.raises(ValueError, match="No available member"):
        org.delegate(rid, "dev", "dev-lead", [spec("dev")])
    assert org._root(rid)[1]["teams"]["dev"]["children"] == []


def test_rework_can_move_a_failed_small_task_to_the_judgment_tier(orch_state, tmp_path):
    rid = prepare_reviewed(*with_judgment_member(tmp_path))["room"]
    bad = org.delegate(rid, "dev", "dev-lead", [spec("dev", "bad")])["children"][0]
    org.execute_member(bad, "dev-lead", EditFixture({"dev.txt": "broken"}, "failed"))
    review_member_fixture(bad, "dev-lead", False, "Member failed; implement interface")
    fix = org.delegate(rid, "dev", "dev-lead", [judgment_spec("fix", bad)])["children"][0]
    assert org._read(bad)["handoff"]["to"] == "dev-member"
    assert org._read(fix)["handoff"]["to"] == "dev-senior"
    org.execute_member(fix, "dev-lead", EditFixture({"dev.txt": "interface=v2"}))
    review_member_fixture(fix, "dev-lead", True, "Actual interface verified")
    first, second = assignment_events(rid)
    assert first["kind"] == "member_assigned" and "member_tier" not in first["details"]
    assert second["kind"] == "member_rework_assigned"
    assert second["details"]["member_tier"] == "judgment"
    # The replaced small attempt still counts as assigned; only the judgment one was accepted.
    assert org.report_goal(rid)["member_tiers"] == {
        "small": {"assigned": 1, "accepted": 0, "current": []},
        "judgment": {"assigned": 1, "accepted": 1, "current": [fix]},
    }


def tasks_schema(schema):
    branch = next(b for b in schema["oneOf"] if b["properties"]["action"]["const"] == "delegate")
    return branch["properties"]["arguments"]["properties"]["tasks"]["items"]


def test_host_schema_offers_the_tier_only_where_the_policy_allows_it():
    closed = tasks_schema(host.output_schema("lead"))
    assert "tier" not in closed["properties"] and "tier_reason" not in closed["properties"]
    for schema in (
        host.output_schema("lead", judgment_members=True),
        host.output_schema("lead", dynamic=True),
    ):
        offered = tasks_schema(schema)
        assert offered["properties"]["tier"]["enum"] == ["small", "judgment"]
        assert "tier_reason" in offered["properties"]
        assert "tier" not in offered["required"] and "tier_reason" not in offered["required"]
    # The shared schema object itself is never mutated.
    assert "tier" not in host.MEMBER_SCHEMA["properties"]


def host_goal(tmp_path, request, policy):
    policy["limits"]["max_dispatches"] = 60
    seed = dict(request_id="demo", message="Authored member tier fixture", cwd=str(tmp_path))
    host.prepare(seed, policy, "dot")
    plan = AuthoredMockModel("prepare", {"goal": request})
    assert host.step("demo", "plan", "dot", adapter=plan)["state"] == "applied"
    for tid in ("dev", "design"):
        review = AuthoredMockModel(
            "allocation-review", {"receipt": allocation_receipt("goal-demo", tid)}
        )
        result = host.step("demo", "allocation-" + tid, tid + "-lead", tid, adapter=review)
        assert result["state"] == "applied", result


def test_host_lead_proposal_with_a_judgment_tier_is_applied_where_allowed(orch_state, tmp_path):
    host_goal(tmp_path, *with_judgment_member(tmp_path))
    contract = host.contract("demo", "dev-lead", "dev")
    assert "tier" in tasks_schema(contract["output_schema"])["properties"]
    assert any("tier: judgment with tier_reason" in rule for rule in contract["rules"])
    model = AuthoredMockModel("delegate", {"tasks": [judgment_spec()]})
    result = host.step("demo", "dev-plan", "dev-lead", "dev", adapter=model)
    assert result["state"] == "applied", result
    hid = org._root("goal-demo")[1]["teams"]["dev"]["children"][0]
    assert org._read(hid)["handoff"]["to"] == "dev-senior"
    (event,) = assignment_events("goal-demo")
    assert event["details"]["tier_reason"] == REASON


def test_host_contract_and_proposal_stay_closed_where_the_policy_has_no_judgment_member(
    orch_state, tmp_path
):
    host_goal(tmp_path, *setup(tmp_path))
    contract = host.contract("demo", "dev-lead", "dev")
    assert "tier" not in tasks_schema(contract["output_schema"])["properties"]
    assert not any("tier: judgment" in rule for rule in contract["rules"])
    model = AuthoredMockModel("delegate", {"tasks": [judgment_spec()]})
    result = host.step("demo", "dev-plan", "dev-lead", "dev", adapter=model)
    assert result["state"] != "applied"
    assert org._root("goal-demo")[1]["teams"]["dev"]["children"] == []


def options_inputs(tmp_path):
    request, policy = setup(tmp_path)
    policy.update(failure_policy="strict", budget_mode="overall")
    policy["limits"] = dict(max_dispatches=60, max_minutes=30, max_consecutive_failures=2)
    tools = ["Read", "Write"]
    policy["options"] = dict(
        judgment=dict(models=["authored-judgment-model"], efforts=["high"], tools=tools),
        small=dict(models=["authored-small-model"], efforts=["low"], tools=tools),
    )
    policy["cto_profile"] = dict(model="authored-judgment-model", effort="high", tools=tools)
    request["basis_markdown"] = "\n".join(
        "## " + section + "\nTest-author explicit planning basis.\n" for section in BASIS_SECTIONS
    )
    for team in request["teams"]:
        team["role_spec"] = dict(
            capabilities=[team["id"]],
            model="authored-judgment-model",
            effort="high",
            tools=tools,
            rationale="Test-author role selection",
        )
    return request, policy


def options_goal(tmp_path):
    prepared = org.prepare_goal(*options_inputs(tmp_path), "dot")
    rid = prepared["room"]
    organization = org._root(rid)[1]
    for tid, team in organization["teams"].items():
        receipt = allocation_receipt(rid, tid)
        receipt["basis_review"] = dict(
            organization["basis_ref"], observation="Authored fixture read the allocation basis"
        )
        receipt["capacity_review"] = dict(
            role_spec_sha256=org.digest(team["role_spec"]),
            within_declared_capabilities=True,
            reason="Authored fixture compared the contract with the declared capabilities",
            evidence="Authored fixture read the team contract and role specification",
        )
        org.review_allocation(rid, tid, team["lead"], receipt, "Authored fixture allocation check")
    return rid, org._root(rid)[1]["teams"]["dev"]["lead"]


def options_spec(model, effort, **extra):
    return dict(
        spec("dev"),
        model=model,
        effort=effort,
        tools=["Read", "Write"],
        model_reason="Authored fixture model selection",
        **extra,
    )


def test_options_lead_selects_a_judgment_member_within_the_judgment_options(orch_state, tmp_path):
    rid, lead = options_goal(tmp_path)
    task = options_spec("authored-judgment-model", "high", tier="judgment", tier_reason=REASON)
    hid = org.delegate(rid, "dev", lead, [task])["children"][0]
    state = org._read(hid)
    member = state["handoff"]["to"]
    actor = next(a for a in org._root(rid)[1]["policy"]["actors"] if a["peer"] == member)
    assert actor["roles"] == ["member"] and actor["tier"] == "judgment"
    assert actor["execution_profile"]["model"] == "authored-judgment-model"
    assert state["execution"]["execution_profile"]["model"] == "authored-judgment-model"
    assert state["execution"]["hierarchy"]["member_tier"] == "judgment"
    (event,) = assignment_events(rid)
    assert event["details"]["member_tier"] == "judgment"
    assert event["details"]["tier_reason"] == REASON
    assert event["details"]["execution_profile"]["model"] == "authored-judgment-model"


@pytest.mark.parametrize(
    "task",
    [
        # A judgment model cannot be taken through the default small tier.
        options_spec("authored-judgment-model", "high"),
        # A judgment-tier member selects within the judgment options, not the small ones.
        options_spec("authored-small-model", "low", tier="judgment", tier_reason=REASON),
        # The reason is required in this mode as well.
        options_spec("authored-judgment-model", "high", tier="judgment"),
    ],
)
def test_options_member_selection_stays_inside_the_tier_it_declares(orch_state, tmp_path, task):
    rid, lead = options_goal(tmp_path)
    with pytest.raises(ValueError):
        org.delegate(rid, "dev", lead, [copy.deepcopy(task)])
    assert org._root(rid)[1]["teams"]["dev"]["children"] == []


def test_options_member_is_small_by_default(orch_state, tmp_path):
    rid, lead = options_goal(tmp_path)
    hid = org.delegate(rid, "dev", lead, [options_spec("authored-small-model", "low")])["children"][
        0
    ]
    state = org._read(hid)
    actor = next(
        a for a in org._root(rid)[1]["policy"]["actors"] if a["peer"] == state["handoff"]["to"]
    )
    assert actor["tier"] == "small" and "member_tier" not in state["execution"]["hierarchy"]
    assert org.report_goal(rid)["member_tiers"]["small"] == {
        "assigned": 1,
        "accepted": 0,
        "current": [hid],
    }
