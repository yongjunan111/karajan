"""Offline hierarchy contract/authority/evidence tests. No model calls."""

import copy
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace as Args
import pytest
from lib import hierarchy as org, storage
from lib.init import cmd_init
from lib.handoffs import cmd_handoff_claim, cmd_handoff_approve
from tests.test_revision1_core_smoke import orch_state, add_peer


def setup(tmp):
    cmd_init(Args())
    actors = []
    for name, role, caps in [
        ("dot", "cto", "review"),
        ("dev-lead", "lead", "team-lead,dev"),
        ("design-lead", "lead", "team-lead,design"),
        ("dev-member", "member", "dev"),
        ("design-member", "member", "design"),
    ]:
        add_peer(name, "reviewer" if role == "cto" else "worker", tmp, caps)
        actors.append(
            dict(
                peer=name,
                roles=[role],
                tier="small" if role == "member" else "judgment",
                capabilities=caps.split(","),
                available=True,
                remaining_minutes=60,
            )
        )
    p = dict(
        actors=actors,
        limits=dict(max_dispatches=8, max_minutes=30, max_member_reworks=1, max_team_reworks=1),
    )
    r = dict(
        request_id="demo",
        cwd=str(tmp),
        description="Ship compatible implementation and design",
        acceptance_criteria=["API and UI agree"],
        validation=["Compare actual files"],
        teams=[
            dict(
                id=t,
                description=t + " deliverable",
                acceptance_criteria=["Interface available"],
                validation=["Read interface"],
                covers_goal=[1],
                capabilities=[t],
                depends_on=[] if t == "dev" else ["dev"],
            )
            for t in ["dev", "design"]
        ],
        interfaces=[
            dict(
                name="api",
                owner="dev",
                consumers=["design"],
                contract="The interface=<version> string is owned by dev and consumed by design",
            )
        ],
        integration_checks=[
            dict(
                criterion=1,
                team="dev",
                path="dev.txt",
                equals=dict(team="design", path="design.txt"),
            )
        ],
    )
    for team in r["teams"]:
        team.update(
            scope="Own "
            + team["id"]
            + " deliverable; dev owns the API interface, design consumes it",
            owned_files=[team["id"] + ".txt"],
        )
    return r, p


def allocation_receipt(rid, tid, outcome="accept", conflicts=None):
    # Explicit test-authored public observations; not a claim about model judgment.
    allocation = org._root(rid)[1]["allocation"]
    return dict(
        version=allocation["version"],
        allocation_sha256=allocation["sha256"],
        outcome=outcome,
        checks=[
            dict(
                team=other,
                team_sha256=org.digest(team),
                scope="Fixture inspected scope: " + team["task"]["scope"],
                ownership="Fixture inspected declared files: " + repr(team["owned_files"]),
                interfaces="Fixture inspected owner/consumers/contract: "
                + repr(allocation["snapshot"]["interfaces"]),
                dependencies="Fixture inspected dependencies: " + repr(team["depends_on"]),
            )
            for other, team in allocation["snapshot"]["teams"].items()
        ],
        conflicts=conflicts or [],
    )


def prepare_reviewed(request, policy, by="dot"):
    prepared = org.prepare_goal(request, policy, by)
    for tid, team in prepared["teams"].items():
        org.review_allocation(
            prepared["room"],
            tid,
            team["lead"],
            allocation_receipt(prepared["room"], tid),
            "Authored fixture independently compared this allocation",
        )
    return prepared


def spec(t, id="one", source=None):
    d = dict(
        id=id,
        description="Implement " + t,
        acceptance_criteria=["Local interface present"],
        validation=["Assert content"],
        covers_team=[1],
        covers_validation=[1],
        capabilities=[t],
        evidence_checks=[dict(path=t + ".txt", contains="interface=", criterion=1, validation=1)],
    )
    if source:
        d["rework_of"] = source
    return d


class EditFixture:
    """Only test-owned fixture paths; intentionally edit an artifact on rework."""

    def __init__(self, files, status="success"):
        self.files = files
        self.status = status

    def execute(self, order, attempt_id):
        assert set(self.files) <= set(order["execution"]["hierarchy"]["owned_files"])
        for path, content in self.files.items():
            (Path(order["cwd"]) / path).write_text(content)
        return dict(
            status=self.status,
            exit_code=0 if self.status == "success" else 1,
            attempt_id=attempt_id,
            artifacts=list(self.files),
            summary="Offline fixture",
            risks=[],
            descendants=dict(
                observed=True,
                seen=0,
                stopped=[],
                remaining=[],
                final_sample="not_applicable",
                coverage="synthetic test double; no subprocess spawned",
            ),
        )


def authored_member_inspection(
    context, accept=True, reason="Authored fixture criterion inspection"
):
    """Test author's explicit observations; never imported by production code."""
    sources = sorted(context["sources"])
    facts = []
    for key, source in context["sources"].items():
        if source["kind"] == "artifact":
            facts.append(
                key + " sha256=" + str(source["sha256"]) + " missing=" + str(source["missing"])
            )
        elif source["kind"] == "collected_worker_report":
            facts.append(
                key
                + " state="
                + str(source["runtime_state"])
                + " status="
                + str(source["report"]["status"])
            )
        else:
            facts.append(
                key
                + " observed version="
                + str(source.get("inspection_sha256") or source.get("evidence"))
            )
    observed = "; ".join(facts)
    return dict(
        version=1,
        scope=context["scope"],
        handoff_id=context["handoff_id"],
        context_sha256=context["context_sha256"],
        conclusion="accept" if accept else "rework",
        checks=[
            dict(
                requirement=item["id"],
                sources=sources,
                observation=("Authored fixture checked " + item["text"] + "; " + observed)[:1000],
                passed=accept,
            )
            for item in context["requirements"]
        ],
        findings=[]
        if accept
        else [
            dict(
                id="fixture-defect",
                requirement=context["requirements"][0]["id"],
                sources=sources,
                observation=("Authored fixture observed failure: " + reason + "; " + observed)[
                    :1000
                ],
                requested_change=reason,
            )
        ],
    )


def review_member_fixture(hid, by, accept, note):
    context = org.member_review_context(hid, by)
    return org.review_member(
        hid, by, accept, note, authored_member_inspection(context, accept, note)
    )


def submit_team_fixture(rid, tid, by, note):
    context = org.team_review_context(rid, tid, by)
    return org.submit_team(rid, tid, by, note, authored_member_inspection(context, True, note))


def authored_goal_inspection(context, rework_team=None, note="Authored overall fixture inspection"):
    receipt = authored_member_inspection(
        {**context, "handoff_id": context["root_room"]}, True, note
    )
    receipt["root_room"] = receipt.pop("handoff_id")
    if rework_team is not None:
        receipt["conclusion"] = "rework"
        requirement = "team:" + rework_team
        next(check for check in receipt["checks"] if check["requirement"] == requirement)[
            "passed"
        ] = False
        receipt["findings"] = [
            dict(
                id="targeted-overall-defect",
                requirement=requirement,
                sources=context["requirement_sources"][requirement],
                observation="Authored overall inspection observed: " + note,
                requested_change=note,
            )
        ]
    return receipt


def evaluate_goal_fixture(rid, by, note, rework_team=None):
    context = org.goal_review_context(rid, by)
    return org.evaluate_goal(
        rid, by, note, rework_team, authored_goal_inspection(context, rework_team, note)
    )


def run_team(rid, t, content):
    h = org.delegate(rid, t, t + "-lead", [spec(t)])["children"][0]
    org.execute_member(h, t + "-lead", EditFixture({t + ".txt": content}))
    review_member_fixture(h, t + "-lead", True, "Local artifact assertion passed")
    submit_team_fixture(rid, t, t + "-lead", "Members accepted; submit actual proofs")
    return h


def test_full_development_design_trajectory(orch_state, tmp_path):
    r, p = setup(tmp_path)
    prepared = prepare_reviewed(r, p)
    rid = prepared["room"]
    assert org.prepare_goal(r, p, "dot")["status"] == "existing"
    bad = org.delegate(rid, "dev", "dev-lead", [spec("dev", "bad")])["children"][0]
    out = org.execute_member(bad, "dev-lead", EditFixture({"dev.txt": "broken"}, "failed"))
    assert out["state"] == "failed"
    with pytest.raises(ValueError):
        review_member_fixture(bad, "dev-lead", True, "Pretend success")
    review_member_fixture(bad, "dev-lead", False, "Member failed; implement interface")
    good = org.delegate(rid, "dev", "dev-lead", [spec("dev", "fix", bad)])["children"][0]
    org.execute_member(good, "dev-lead", EditFixture({"dev.txt": "interface=v2"}))
    review_member_fixture(good, "dev-lead", True, "Actual interface verified")
    submit_team_fixture(rid, "dev", "dev-lead", "Corrected member evidence accepted")
    design = run_team(rid, "design", "interface=v1")
    decision = evaluate_goal_fixture(
        rid, "dot", "Design differs from current API", rework_team="design"
    )
    assert decision["integration"]["evidence"]["passed"] is False
    replacement = org.rework_team(rid, "design", "dot")["handoff"]
    assert replacement != prepared["teams"]["design"]["handoff"]
    run_team(rid, "design", "interface=v2")
    assert (
        evaluate_goal_fixture(rid, "dot", "Actual API and design bytes agree")["status"]
        == "accepted"
    )
    report = org.report_goal(rid)
    assert report["accepted"] and report["dispatches"] == 4
    assert (
        evaluate_goal_fixture(rid, "dot", "Actual API and design bytes agree")["status"]
        == "existing"
    )
    import os, shutil

    if os.environ.get("KARAJAN_HIERARCHY_EVIDENCE"):
        target = Path(os.environ["KARAJAN_HIERARCHY_EVIDENCE"])
        target.mkdir(parents=True, exist_ok=False)
        (target / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
        shutil.copytree(tmp_path / ".orchestrator", target / "state")
        for filename in ["dev.txt", "design.txt"]:
            shutil.copy2(tmp_path / filename, target / filename)
        (target / "README.txt").write_text(
            "Offline fixture evidence. Authored mock data, not AI model performance. report.json was captured before stale-artifact tampering test. State execution_cwd records original temporary test directory. SHA-256 evidence matches the preserved files. No live model invocation."
        )
    kinds = [e["kind"] for e in report["events"]]
    for expected in [
        "member_failed",
        "member_rejected",
        "member_rework_assigned",
        "member_accepted",
        "team_submitted",
        "integration_rejected",
        "team_rework_assigned",
        "goal_accepted",
    ]:
        assert expected in kinds
    for e in report["events"]:
        if e["team_room"]:
            assert e["id"] in Path(storage.room_log_path(rid)).read_text()
            assert e["id"] in Path(storage.room_log_path(e["team_room"])).read_text()
    (tmp_path / "design.txt").write_text("forged later")
    assert not org.report_goal(rid)["accepted"]


def test_authority_dependency_budget_and_resume(orch_state, tmp_path):
    r, p = setup(tmp_path)
    rid = prepare_reviewed(r, p)["room"]
    with pytest.raises(ValueError):
        org.delegate(rid, "dev", "design-lead", [spec("dev")])
    d = org.delegate(rid, "design", "design-lead", [spec("design")])["children"][0]
    with pytest.raises(ValueError, match="not submitted"):
        org.execute_member(d, "design-lead", EditFixture({"design.txt": "interface=v2"}))
    h = org.delegate(rid, "dev", "dev-lead", [spec("dev")])["children"][0]
    assert org.delegate(rid, "dev", "dev-lead", [spec("dev")])["children"] == [h]
    with pytest.raises(SystemExit):
        cmd_handoff_claim(Args(handoff_id=h, by="dev-member"))
    with pytest.raises(ValueError):
        org.execute_member(h, "design-lead", EditFixture({"dev.txt": "interface=v2"}))
    org.execute_member(h, "dev-lead", EditFixture({"dev.txt": "interface=v2"}))
    assert (
        org.execute_member(h, "dev-lead", EditFixture({"dev.txt": "SHOULD NOT WRITE"}))["runtime"][
            "state"
        ]
        == "returned"
    )
    assert org.report_goal(rid)["dispatches"] == 1
    with pytest.raises(ValueError):
        submit_team_fixture(rid, "dev", "dev-lead", "Fabricated completion")
    with pytest.raises(SystemExit):
        cmd_handoff_approve(Args(handoff_id=h, by="dot", note="Bypass"))
    review_member_fixture(h, "dev-lead", True, "Evidence read")
    submit_team_fixture(rid, "dev", "dev-lead", "Accepted child proof")
    root, o = org._root(rid)
    o["policy"]["limits"]["max_dispatches"] = 1
    org._save(rid, root)
    with pytest.raises(ValueError, match="budget"):
        org.execute_member(d, "design-lead", EditFixture({"design.txt": "interface=v2"}))
    assert org.report_goal(rid)["dispatches"] == 1


def test_missing_evidence_cannot_be_accepted(orch_state, tmp_path):
    r, p = setup(tmp_path)
    rid = prepare_reviewed(r, p)["room"]
    h = org.delegate(rid, "dev", "dev-lead", [spec("dev")])["children"][0]

    class Forged:
        def execute(self, order, attempt_id):
            return dict(status="success", exit_code=0, attempt_id=attempt_id, artifacts=["dev.txt"])

    org.execute_member(h, "dev-lead", Forged())
    with pytest.raises((ValueError, OSError)):
        review_member_fixture(h, "dev-lead", True, "Trust claimed result")
    assert not org._read(h).get("internal_review")


def test_team_budget_deadline_uncertain_and_escalation(orch_state, tmp_path):
    from datetime import datetime, timedelta, timezone

    r, p = setup(tmp_path)
    r["teams"][0]["max_dispatches"] = 1
    rid = prepare_reviewed(r, p)["room"]
    h = org.delegate(rid, "dev", "dev-lead", [spec("dev", "bad")])["children"][0]
    org.execute_member(h, "dev-lead", EditFixture({"dev.txt": "bad"}, "failed"))
    review_member_fixture(h, "dev-lead", False, "Fix concrete interface")
    fix = spec("dev", "fix", h)
    successor = org.delegate(rid, "dev", "dev-lead", [fix])["children"][0]
    assert org.delegate(rid, "dev", "dev-lead", [fix])["children"] == [successor]
    with pytest.raises(ValueError, match="Team dispatch budget"):
        org.execute_member(successor, "dev-lead", EditFixture({"dev.txt": "interface=v2"}))
    assert org.report_goal(rid)["dispatches"] == 1
    assert (
        org.escalate(rid, "dev-lead", "Team budget exhausted; CTO judgment required", "dev")[
            "status"
        ]
        == "needs_cto"
    )
    with pytest.raises(ValueError):
        org.execute_member(successor, "dev-lead", EditFixture({"dev.txt": "interface=v2"}))
    assert (
        org.resume_goal(rid, "dot", "Stop dev execution; inspect existing evidence")["status"]
        == "active"
    )
    root, o = org._root(rid)
    o["prepared_at"] = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    org._save(rid, root)
    with pytest.raises(ValueError, match="deadline"):
        org.execute_member(successor, "dev-lead", EditFixture({"dev.txt": "interface=v2"}))
    assert (
        org.escalate(rid, "dot", "Deadline exceeded; authorize a new goal")["status"]
        == "needs_user"
    )
    with pytest.raises(ValueError, match="User decision"):
        org.resume_goal(rid, "dot", "Pretend user agreed")


def test_dependency_mutation_and_forged_ledger(orch_state, tmp_path):
    r, p = setup(tmp_path)
    rid = prepare_reviewed(r, p)["room"]
    dev = run_team(rid, "dev", "interface=v2")
    design = run_team(rid, "design", "interface=v2")
    parent = org._read(org._root(rid)[1]["teams"]["design"]["handoff"])
    parent["execution"]["child_handoffs"][0]["id"] = "forged-child"
    storage.write_state(storage.handoff_path(parent["handoff"]["id"]), parent)
    with pytest.raises(ValueError, match="ledger"):
        evaluate_goal_fixture(rid, "dot", "Forged ledger cannot approve")
    (tmp_path / "dev.txt").write_text("interface=v3")
    with pytest.raises(ValueError):
        org._member_proof(org._read(design))


def test_uncertain_started_no_repeat_and_no_accept(orch_state, tmp_path):
    r, p = setup(tmp_path)
    rid = prepare_reviewed(r, p)["room"]
    h = org.delegate(rid, "dev", "dev-lead", [spec("dev")])["children"][0]

    class Interrupted:
        def execute(self, order, attempt_id):
            raise KeyboardInterrupt("simulated host death")

    with pytest.raises(KeyboardInterrupt):
        org.execute_member(h, "dev-lead", Interrupted())
    assert (
        org.execute_member(h, "dev-lead", EditFixture({"dev.txt": "interface=v2"}))["runtime"][
            "state"
        ]
        == "started"
    )
    assert not (tmp_path / "dev.txt").exists()
    assert org.report_goal(rid)["dispatches"] == 1
    with pytest.raises(ValueError, match="uncertain"):
        review_member_fixture(h, "dev-lead", True, "Trust uncertain run")


def test_configured_member_adapter_and_role_selection(orch_state, tmp_path):
    r, p = setup(tmp_path)
    p["actors"][3]["adapter"] = {
        "kind": "offline-fixture",
        "enabled": True,
        "files": {"dev.txt": "interface=v2"},
    }
    rid = prepare_reviewed(r, p)["room"]
    h = org.delegate(rid, "dev", "dev-lead", [spec("dev")])["children"][0]
    assert org.execute_member(h, "dev-lead")["state"] == "returned"
    assert (tmp_path / "dev.txt").read_text() == "interface=v2"
    r2 = copy.deepcopy(r)
    r2["request_id"] = "disabled"
    p["actors"][1]["tier"] = "small"
    with pytest.raises(ValueError, match="No available lead"):
        org.prepare_goal(r2, p, "dot")


def test_cto_can_reject_stale_team_and_resume_targeted_rework(orch_state, tmp_path):
    r, p = setup(tmp_path)
    rid = prepare_reviewed(r, p)["room"]
    run_team(rid, "dev", "interface=v2")
    run_team(rid, "design", "interface=v2")
    (tmp_path / "design.txt").write_text("changed after internal acceptance")
    result = evaluate_goal_fixture(
        rid, "dot", "Stale design evidence requires correction", rework_team="design"
    )
    assert result["status"] == "rework" and not result["integration"]["evidence"]["passed"]
    successor = org.rework_team(rid, "design", "dot")["handoff"]
    assert org.rework_team(rid, "design", "dot")["handoff"] == successor
    with pytest.raises(ValueError):
        submit_team_fixture(
            rid, "design", "design-lead", "Ledger alone is not fresh delegated work"
        )
    brief = org.brief_team(rid, "design", "design-lead")
    assert brief["team_rework"]["must_address"] == ["Stale design evidence requires correction"]


@pytest.mark.parametrize("rework", [False, True], ids=["member-assigned", "member-rework-assigned"])
def test_delegation_events_preserve_long_contract_description(orch_state, tmp_path, rework):
    r, p = setup(tmp_path)
    rid = prepare_reviewed(r, p)["room"]
    source = None
    if rework:
        source = org.delegate(rid, "dev", "dev-lead", [spec("dev", "initial")])["children"][0]
        org.execute_member(source, "dev-lead", EditFixture({"dev.txt": "broken"}, "failed"))
        review_member_fixture(source, "dev-lead", False, "Implement the required interface")
    description = "가" * 1500
    contract = spec("dev", "long-description", source)
    contract["description"] = description
    child = org.delegate(rid, "dev", "dev-lead", [contract])["children"][0]
    saved = org._read(child)["task"]
    assert saved["description"].encode("utf-8") == description.encode("utf-8")
    kind = "member_rework_assigned" if rework else "member_assigned"
    events = [
        event
        for event in org._root(rid)[1]["events"]
        if event["kind"] == kind and event["handoff"] == child
    ]
    assert len(events) == 1
    event = events[0]
    assert event["reason"] == (
        "Member rework assigned under team contract"
        if rework
        else "Member task assigned under team contract"
    )
    assert 0 < len(event["reason"]) <= 200
    assert event["details"]["description_chars"] == 1500
    assert (
        event["details"]["description_sha256"]
        == hashlib.sha256(description.encode("utf-8")).hexdigest()
    )
    assert event["details"]["contract"] == saved
    assert event["details"]["contract"]["description"].encode("utf-8") == description.encode(
        "utf-8"
    )
    assert event["details"]["contract_sha256"] == org.digest(saved)
    assert event["details"]["owned_files"] == ["dev.txt"]
