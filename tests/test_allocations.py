"""Authored offline allocation judgments; no model or operating-state changes."""

import copy
import json
from pathlib import Path
from types import SimpleNamespace as Args

import pytest
import yaml

from lib import hierarchy as org, allocations, host_protocol as host, storage
from tests.test_hierarchy import setup, spec, allocation_receipt, prepare_reviewed
from tests.test_revision1_core_smoke import orch_state
from tests.test_host_protocol import AuthoredMockModel, turn


def conflict(rid, tid="dev", name="shared-file"):
    return allocation_receipt(
        rid,
        tid,
        "conflict",
        [
            dict(
                id=name,
                teams=["dev", "design"],
                evidence="Fixture observed dev.txt claimed by dev and design in the allocation",
                requested_change="Dev alone owns dev.txt; design owns design.txt and consumes the dev API",
            )
        ],
    )


def proposal(rid, correct=True):
    _, organization = org._root(rid)
    team = organization["teams"]["design"]
    task = {
        key: copy.deepcopy(team["task"][key])
        for key in (
            "description",
            "acceptance_criteria",
            "validation",
            "constraints",
            "non_goals",
            "invariants",
            "scope",
        )
    }
    task.update(
        team="design",
        scope="Design owns design.txt and consumes dev API; dev owns dev.txt"
        if correct
        else "Still ambiguous design responsibility",
        owned_files=["design.txt"] if correct else ["design.txt", "dev.txt"],
        covers_goal=copy.deepcopy(team["covers_goal"]),
        depends_on=copy.deepcopy(team["depends_on"]),
    )
    return dict(
        allocation_sha256=organization["allocation"]["sha256"],
        resolves=[c["id"] for c in allocations.conflicts(organization["allocation"])],
        changes=[task],
        interfaces=copy.deepcopy(organization["interfaces"]),
        integration_checks=copy.deepcopy(organization["integration_checks"]),
    )


def collision(tmp):
    request, policy = setup(tmp)
    request["teams"][1]["owned_files"] = ["design.txt", "dev.txt"]
    return request, policy


def confirm(rid):
    for tid, team in org._root(rid)[1]["teams"].items():
        org.review_allocation(
            rid,
            tid,
            team["lead"],
            allocation_receipt(rid, tid),
            "Fixture independently inspected corrected scope and interfaces",
        )


def test_normal_allocation_requires_each_independent_review_without_forced_reallocation(
    orch_state, tmp_path
):
    request, policy = setup(tmp_path)
    rid = org.prepare_goal(request, policy, "dot")["room"]
    with pytest.raises(ValueError, match="Independent allocation review"):
        org.delegate(rid, "dev", "dev-lead", [spec("dev")])
    receipt = allocation_receipt(rid, "dev")
    reason = "Fixture inspected allocation and actual other team"
    assert org.review_allocation(rid, "dev", "dev-lead", receipt, reason)["status"] == "accept"
    assert org.review_allocation(rid, "dev", "dev-lead", receipt, reason)["status"] == "existing"
    with pytest.raises(ValueError, match="design"):
        org.delegate(rid, "dev", "dev-lead", [spec("dev")])
    org.review_allocation(rid, "design", "design-lead", allocation_receipt(rid, "design"), reason)
    child = org.delegate(rid, "dev", "dev-lead", [spec("dev")])["children"][0]
    assert org._read(child)["handoff"]["to"] == "dev-member"
    allocation = org._root(rid)[1]["allocation"]
    assert (
        allocation["version"] == 1 and allocation["history"] == [] and allocation["resolves"] == []
    )
    assert not any(e["kind"] == "allocation_reassigned" for e in org.report_goal(rid)["events"])


@pytest.mark.parametrize(
    "damage",
    [
        "missing-team",
        "wrong-team-hash",
        "blank-observation",
        "stale-version",
        "stale-allocation",
        "no-checks",
    ],
)
def test_incomplete_or_stale_allocation_review_is_rejected(orch_state, tmp_path, damage):
    request, policy = setup(tmp_path)
    rid = org.prepare_goal(request, policy, "dot")["room"]
    receipt = allocation_receipt(rid, "dev")
    if damage == "missing-team":
        receipt["checks"].pop()
    elif damage == "wrong-team-hash":
        receipt["checks"][0]["team_sha256"] = "0" * 64
    elif damage == "blank-observation":
        receipt["checks"][0]["ownership"] = " "
    elif damage == "stale-version":
        receipt["version"] = 2
    elif damage == "stale-allocation":
        receipt["allocation_sha256"] = "0" * 64
    else:
        receipt["checks"] = []
    with pytest.raises(ValueError):
        org.review_allocation(rid, "dev", "dev-lead", receipt, "Fixture incomplete evidence")
    assert not org._root(rid)[1]["allocation"]["reviews"]
    assert not org._root(rid)[1]["teams"]["dev"]["children"]


def test_cto_and_other_lead_cannot_supply_this_leads_independent_review(orch_state, tmp_path):
    request, policy = setup(tmp_path)
    rid = org.prepare_goal(request, policy, "dot")["room"]
    for by in ("dot", "design-lead", "dev-member"):
        with pytest.raises(ValueError):
            org.review_allocation(
                rid, "dev", by, allocation_receipt(rid, "dev"), "Cannot impersonate assigned lead"
            )
    assert org._root(rid)[1]["allocation"]["reviews"] == {}


def test_precise_reallocation_keeps_lineage_and_requires_resolution_confirmation(
    orch_state, tmp_path
):
    request, policy = collision(tmp_path)
    prepared = org.prepare_goal(request, policy, "dot")
    rid = prepared["room"]
    old = copy.deepcopy(org._root(rid)[1]["allocation"])
    old_handoff = prepared["teams"]["design"]["handoff"]
    stale = allocation_receipt(rid, "design")
    with pytest.raises(ValueError, match="overlap"):
        org.review_allocation(
            rid, "design", "design-lead", stale, "Cannot accept overlapping ownership"
        )
    receipt = conflict(rid)
    recorded = org.review_allocation(
        rid, "dev", "dev-lead", receipt, "Observed collision; request precise reassignment"
    )
    conflict_id = recorded["review"]["conflicts"][0]["id"]
    before = org._root(rid)[1]
    counters = (
        before["dispatches"],
        before["teams"]["design"]["dispatches"],
        before["teams"]["design"]["reworks"],
    )
    result = org.reallocate(
        rid, "dot", proposal(rid), "Dev exclusively owns API file; design consumes it"
    )
    root, organization = org._root(rid)
    current = organization["allocation"]
    assert result["status"] == "pending_independent_confirmation" and current["version"] == 2
    assert current["previous_sha256"] == old["sha256"] and current["resolves"] == [conflict_id]
    assert current["history"][0]["snapshot"] == old["snapshot"]
    assert current["history"][0]["reviews"]["dev"] == recorded["review"]
    assert current["reviews"] == {} and organization["teams"]["design"]["owned_files"] == [
        "design.txt"
    ]
    successor = organization["teams"]["design"]["handoff"]
    assert successor != old_handoff and Path(storage.handoff_path(old_handoff)).is_file()
    assert org._read(old_handoff)["allocation_successor"] == successor
    assert (
        organization["dispatches"],
        organization["teams"]["design"]["dispatches"],
        organization["teams"]["design"]["reworks"],
    ) == counters
    with pytest.raises(ValueError, match="Stale"):
        org.review_allocation(
            rid, "design", "design-lead", stale, "Old version cannot confirm resolution"
        )
    org.review_allocation(
        rid,
        "dev",
        "dev-lead",
        allocation_receipt(rid, "dev"),
        "Fixture inspected corrected ownership",
    )
    with pytest.raises(ValueError, match="design"):
        org.delegate(rid, "dev", "dev-lead", [spec("dev")])
    org.review_allocation(
        rid,
        "design",
        "design-lead",
        allocation_receipt(rid, "design"),
        "Fixture confirmed own scope, API owner and dependency",
    )
    assert org.delegate(rid, "dev", "dev-lead", [spec("dev")])["children"]
    events = org.report_goal(rid)["events"]
    for kind in (
        "goal_planned",
        "allocation_conflict_reported",
        "allocation_reassigned",
        "team_reassigned",
        "allocation_reviewed",
    ):
        event = next(e for e in events if e["kind"] == kind)
        assert event["details"]
    event = next(e for e in events if e["kind"] == "allocation_conflict_reported")
    for room in (rid, event["team_room"]):
        text = Path(storage.room_log_path(room)).read_text()
        assert (
            event["id"] in text
            and conflict_id in text
            and recorded["review"]["receipt_sha256"] in text
        )
    reassigned = next(e for e in events if e["kind"] == "allocation_reassigned")
    assert reassigned["details"]["snapshot"] == current["snapshot"]


def test_inaccurate_reallocation_stays_unresolved_and_can_be_reported_again(orch_state, tmp_path):
    request, policy = collision(tmp_path)
    rid = org.prepare_goal(request, policy, "dot")["room"]
    org.review_allocation(
        rid, "dev", "dev-lead", conflict(rid), "Initial observed ownership conflict"
    )
    org.reallocate(
        rid, "dot", proposal(rid, correct=False), "Authored deficient correction for guard test"
    )
    with pytest.raises(ValueError, match="overlap"):
        org.review_allocation(
            rid,
            "design",
            "design-lead",
            allocation_receipt(rid, "design"),
            "Incorrect correction cannot pass",
        )
    repeated = org.review_allocation(
        rid, "dev", "dev-lead", conflict(rid), "Still unresolved; evidence supports another request"
    )
    assert repeated["review"]["conflicts"][0]["id"].startswith("v2-")
    with pytest.raises(ValueError):
        org.delegate(rid, "dev", "dev-lead", [spec("dev")])
    org.reallocate(rid, "dot", proposal(rid), "Correct exact ownership and boundary now")
    confirm(rid)
    assert org.delegate(rid, "dev", "dev-lead", [spec("dev")])["children"]
    allocation = org._root(rid)[1]["allocation"]
    assert allocation["version"] == 3 and len(allocation["history"]) == 2
    assert allocation["history"][0]["reviews"]["dev"]["outcome"] == "conflict"
    assert allocation["history"][1]["reviews"]["dev"]["outcome"] == "conflict"


@pytest.mark.parametrize(
    "damage", ["stale-hash", "unrelated-conflict", "missing-scope", "changed-interface-dependency"]
)
def test_reallocation_rejects_stale_unlinked_or_incomplete_changes(orch_state, tmp_path, damage):
    request, policy = collision(tmp_path)
    rid = org.prepare_goal(request, policy, "dot")["room"]
    org.review_allocation(rid, "dev", "dev-lead", conflict(rid), "Observed conflict")
    proposed = proposal(rid)
    if damage == "stale-hash":
        proposed["allocation_sha256"] = "0" * 64
    elif damage == "unrelated-conflict":
        proposed["resolves"] = ["invented"]
    elif damage == "missing-scope":
        proposed["changes"][0].pop("scope")
    else:
        proposed["changes"][0]["depends_on"] = []
    with pytest.raises(ValueError):
        org.reallocate(rid, "dot", proposed, "Invalid change must preserve prior allocation")
    assert org._root(rid)[1]["allocation"]["version"] == 1
    assert org._root(rid)[1]["allocation"]["reviews"]["dev"]["outcome"] == "conflict"


def test_reallocation_authority_no_forced_change_and_inflight_stop(orch_state, tmp_path):
    request, policy = setup(tmp_path)
    rid = prepare_reviewed(request, policy)["room"]
    with pytest.raises(ValueError, match="scoped role|assigned CTO"):
        org.reallocate(rid, "dev-lead", proposal(rid), "Wrong authority")
    with pytest.raises(ValueError, match="unresolved"):
        org.reallocate(rid, "dot", proposal(rid), "No reported defect; do not force reallocation")
    org.delegate(rid, "dev", "dev-lead", [spec("dev")])
    with pytest.raises(ValueError, match="undelegated"):
        org.reallocate(rid, "dot", proposal(rid), "Cannot silently replace delegated work")


def test_member_delegation_cannot_escape_reviewed_team_ownership(orch_state, tmp_path):
    request, policy = setup(tmp_path)
    rid = prepare_reviewed(request, policy)["room"]
    task = spec("dev")
    task["evidence_checks"][0]["path"] = "design.txt"
    with pytest.raises(ValueError, match="outside reviewed team ownership"):
        org.delegate(rid, "dev", "dev-lead", [task])
    assert org._root(rid)[1]["teams"]["dev"]["children"] == []


@pytest.mark.parametrize("damage", ["goal", "receipt"])
def test_changed_goal_or_review_does_not_keep_delegation_authority(orch_state, tmp_path, damage):
    request, policy = setup(tmp_path)
    rid = prepare_reviewed(request, policy)["room"]
    root, organization = org._root(rid)
    if damage == "goal":
        organization["task"]["acceptance_criteria"][0] = "Unreviewed changed objective"
    else:
        organization["allocation"]["reviews"]["dev"]["checks"] = []
    org._save(rid, root)
    with pytest.raises(ValueError):
        org.delegate(rid, "dev", "dev-lead", [spec("dev")])
    report = org.report_goal(rid)
    assert not report["accepted"] and report["issues"]


def test_legacy_goal_remains_readable_but_cannot_bypass_new_review_gate(orch_state, tmp_path):
    request, policy = setup(tmp_path)
    rid = org.prepare_goal(request, policy, "dot")["room"]
    root, organization = org._root(rid)
    organization.pop("allocation")
    org._save(rid, root)
    report = org.report_goal(rid)
    assert not report["accepted"] and report["allocation"]["status"] == "unreviewed_or_invalid"
    assert org.brief_team(rid, "dev", "dev-lead")["allocation"]["pending_leads"] == [
        "dev",
        "design",
    ]
    with pytest.raises(ValueError, match="Allocation missing"):
        org.delegate(rid, "dev", "dev-lead", [spec("dev")])


def test_host_proposals_drive_conflict_resolution_and_confirmation(orch_state, tmp_path):
    request, policy = collision(tmp_path)
    policy["limits"]["max_dispatches"] = 60
    host.prepare(
        dict(
            request_id="demo",
            message="Build compatible API/design with clear ownership",
            cwd=str(tmp_path),
        ),
        policy,
        "dot",
    )
    turn("allocation-plan", "dot", "prepare", {"goal": request})
    assert host.contract("demo", "dev-lead", "dev")["context"]["allocation"]["snapshot"]["teams"][
        "design"
    ]["owned_files"] == ["design.txt", "dev.txt"]
    turn(
        "allocation-conflict",
        "dev-lead",
        "allocation-review",
        {"receipt": conflict("goal-demo")},
        "dev",
        note="Observed overlap in received allocation",
    )
    changed, _ = turn(
        "allocation-fix",
        "dot",
        "reallocate",
        {"proposal": proposal("goal-demo")},
        note="Explicit ownership/interface correction",
    )
    assert changed["result"]["version"] == 2
    for tid in ("dev", "design"):
        turn(
            "confirm-" + tid,
            tid + "-lead",
            "allocation-review",
            {"receipt": allocation_receipt("goal-demo", tid)},
            tid,
            note="Authored independent resolution confirmation",
        )
    turn("reviewed-delegation", "dev-lead", "delegate", {"tasks": [spec("dev")]}, "dev")
    assert org._root("goal-demo")[1]["dispatches"] == 6
    assert all(turn["state"] == "applied" for turn in host._read("demo")["turns"].values())


def test_native_org_command_records_file_backed_allocation_review(orch_state, tmp_path, capsys):
    request, policy = setup(tmp_path)
    rid = org.prepare_goal(request, policy, "dot")["room"]
    path = tmp_path / "allocation-review.yaml"
    path.write_text(yaml.safe_dump(allocation_receipt(rid, "dev")))
    code = org.cmd_org(
        Args(
            org_command="allocation-review",
            room=rid,
            team="dev",
            by="dev-lead",
            file=str(path),
            note="Native command fixture independent review",
        )
    )
    assert code == 0 and "status: accept" in capsys.readouterr().out
    assert org._root(rid)[1]["allocation"]["reviews"]["dev"]["by"] == "dev-lead"


def test_first_delegate_input_explains_exhaustive_child_coverage_without_generating_evidence(
    orch_state, tmp_path
):
    request, policy = setup(tmp_path)
    policy["limits"]["max_dispatches"] = 60
    request["teams"][0]["acceptance_criteria"] = [
        "First team requirement",
        "Second team requirement",
    ]
    request["teams"][0]["validation"] = ["First team check", "Second team check"]
    host.prepare(
        dict(
            request_id="demo",
            message="Separate parent mappings from exhaustive child evidence",
            cwd=str(tmp_path),
        ),
        policy,
        "dot",
    )
    turn("guidance-plan", "dot", "prepare", {"goal": request})
    first = host.contract("demo", "dev-lead", "dev")
    assert first["recent_rejections"] == []
    guidance = first["delegation_guidance"]
    assert "Every 1-based" in guidance["child_evidence_coverage"]["criterion"]
    assert "Every 1-based" in guidance["child_evidence_coverage"]["validation"]
    assert guidance["team_criteria"] == [
        {"index": 1, "requirement": "First team requirement"},
        {"index": 2, "requirement": "Second team requirement"},
    ]
    assert guidance["team_validation"][1]["index"] == 2
    assert "do not replace" in guidance["parent_mapping"]
    assert "evidence_checks" not in guidance
    assert org._root("goal-demo")[1]["teams"]["dev"]["children"] == []
    assert org._root("goal-demo")[1]["dispatches"] == 1


def test_lead_cycle_yields_after_allocation_review_for_cto_coordination(orch_state, tmp_path):
    request, policy = setup(tmp_path)
    policy["limits"]["max_dispatches"] = 60
    host.prepare(
        dict(
            request_id="demo",
            message="Coordinate independent scope review before member work",
            cwd=str(tmp_path),
        ),
        policy,
        "dot",
    )
    turn("conference-plan", "dot", "prepare", {"goal": request})
    for tid in ("dev", "design"):
        child = AuthoredMockModel(
            "allocation-review",
            {"receipt": allocation_receipt("goal-demo", tid)},
            note="Fixture independently checked team comparison",
        )
        result = host.step(
            "demo",
            "conference-" + tid,
            "dot",
            adapter=AuthoredMockModel("lead-cycle", {"team": tid}),
            adapter_factory=lambda protocol: child,
        )
        assert result["state"] == "applied" and result["result"]["status"] == "allocation-review"
        assert child.calls == 1 and len(result["result"]["turns"]) == 1
        assert not org._root("goal-demo")[1]["teams"][tid]["children"]
    assert org._root("goal-demo")[1]["dispatches"] == 5
    assert org._root("goal-demo")[1]["status"] == "active"
    assert allocations.require_accepted(org._root("goal-demo")[1])["version"] == 1
    assert all(item["state"] == "applied" for item in host._read("demo")["turns"].values())
