"""Actual core observations with authored fixture judgments, not model quality."""

import copy
import json
from pathlib import Path
from types import SimpleNamespace as Args
import pytest
import yaml
from lib import hierarchy as org, storage, host_protocol as host
from tests.test_revision1_core_smoke import orch_state
from tests.test_hierarchy import (
    setup,
    prepare_reviewed,
    spec,
    EditFixture,
    authored_member_inspection,
    review_member_fixture,
)
from tests.test_host_protocol import initial, turn, AuthoredMockModel


def returned(tmp):
    request, policy = setup(tmp)
    rid = prepare_reviewed(request, policy)["room"]
    hid = org.delegate(rid, "dev", "dev-lead", [spec("dev")])["children"][0]
    org.execute_member(hid, "dev-lead", EditFixture({"dev.txt": "interface=v2"}))
    context = org.member_review_context(hid, "dev-lead")
    return rid, hid, context


def test_accept_requires_independent_inspection_even_when_artifact_assertions_pass(
    orch_state, tmp_path
):
    rid, hid, context = returned(tmp_path)
    with pytest.raises(ValueError, match="inspection receipt is required"):
        org.review_member(hid, "dev-lead", True, "Cannot substitute a completion note")
    assert org._read(hid)["handoff"]["status"] == "claimed" and not org._read(hid).get(
        "internal_review"
    )
    receipt = authored_member_inspection(context)
    saved = org.review_member(
        hid, "dev-lead", True, "Independent observed version inspected", receipt
    )
    assert saved["inspection"]["by"] == "dev-lead" and saved["inspection"]["at"]
    assert saved["inspection"]["context_sha256"] == context["context_sha256"]
    assert (
        org._member_proof(org._read(hid))["inspection_sha256"]
        == saved["inspection"]["receipt_sha256"]
    )
    again = org.review_member(
        hid, "dev-lead", True, "Independent observed version inspected", receipt
    )
    assert again == saved
    event = next(e for e in org.report_goal(rid)["events"] if e["kind"] == "member_accepted")
    assert event["details"]["inspection"] == saved["inspection"]
    assert (
        event["details"]["attempt_id"]
        == org._read(hid)["execution"]["cto"]["runtime"]["attempt_id"]
    )
    for room in (rid, event["team_room"]):
        assert (
            saved["inspection"]["receipt_sha256"] in Path(storage.room_log_path(room)).read_text()
        )


@pytest.mark.parametrize(
    "damage",
    [
        "wrong-target",
        "stale-context",
        "missing-requirement",
        "missing-artifact-source",
        "claim-only-criterion",
        "unknown-source",
        "blank-observation",
        "failed-check",
        "unresolved-finding",
    ],
)
def test_invalid_inspection_cannot_authorize_member_completion(orch_state, tmp_path, damage):
    rid, hid, context = returned(tmp_path)
    receipt = authored_member_inspection(context)
    if damage == "wrong-target":
        receipt["handoff_id"] = "another-handoff"
    elif damage == "stale-context":
        receipt["context_sha256"] = "0" * 64
    elif damage == "missing-requirement":
        receipt["checks"].pop()
    elif damage == "missing-artifact-source":
        for check in receipt["checks"]:
            check["sources"] = ["worker-report"]
    elif damage == "claim-only-criterion":
        receipt["checks"][0]["sources"] = ["worker-report"]
    elif damage == "unknown-source":
        receipt["checks"][0]["sources"] = ["invented"]
    elif damage == "blank-observation":
        receipt["checks"][0]["observation"] = " "
    elif damage == "failed-check":
        receipt["checks"][0]["passed"] = False
    else:
        receipt["findings"] = authored_member_inspection(context, False, "Observed fixture defect")[
            "findings"
        ]
    with pytest.raises(ValueError):
        org.review_member(hid, "dev-lead", True, "Invalid receipt cannot pass", receipt)
    assert (
        not org._read(hid).get("internal_review")
        and org._read(hid)["handoff"]["status"] == "claimed"
    )
    assert org._root(rid)[1]["dispatches"] == 1


def test_wrong_actor_cannot_supply_valid_receipt_or_read_other_team_context(orch_state, tmp_path):
    rid, hid, context = returned(tmp_path)
    receipt = authored_member_inspection(context)
    for by in ("dev-member", "design-lead", "dot"):
        with pytest.raises(ValueError):
            org.review_member(hid, by, True, "Impersonated inspection", receipt)
        with pytest.raises(ValueError):
            org.member_review_context(hid, by)
    assert not org._read(hid).get("internal_review")


@pytest.mark.parametrize("damage", ["artifact", "worker-report", "task"])
def test_inspection_binds_current_artifact_report_and_task_versions(orch_state, tmp_path, damage):
    rid, hid, context = returned(tmp_path)
    receipt = authored_member_inspection(context)
    if damage == "artifact":
        (tmp_path / "dev.txt").write_text("interface=v3")
    else:
        state = org._read(hid)
        if damage == "worker-report":
            state["execution"]["cto"]["runtime"]["result"]["risks"] = ["New risk after inspection"]
        else:
            state["task"]["description"] = "Different unreviewed task"
        storage.write_state(storage.handoff_path(hid), state)
    with pytest.raises(ValueError, match="Stale/wrong"):
        org.review_member(
            hid, "dev-lead", True, "Old observations cannot accept changed evidence", receipt
        )
    assert not org._read(hid).get("internal_review")


def test_changed_saved_review_blocks_later_aggregation(orch_state, tmp_path):
    rid, hid, context = returned(tmp_path)
    review_member_fixture(hid, "dev-lead", True, "Actual owned fixture accepted")
    state = org._read(hid)
    state["internal_review"]["inspection"]["checks"][0]["observation"] = (
        "Changed after recorded independent decision"
    )
    storage.write_state(storage.handoff_path(hid), state)
    with pytest.raises(ValueError, match="record changed"):
        org._member_proof(org._read(hid))
    with pytest.raises(ValueError):
        org.submit_team(rid, "dev", "dev-lead", "Cannot aggregate changed review")


def test_rework_keeps_targeted_finding_and_corrected_inspection_lineage(orch_state, tmp_path):
    request, policy = setup(tmp_path)
    rid = prepare_reviewed(request, policy)["room"]
    bad = org.delegate(rid, "dev", "dev-lead", [spec("dev", "bad")])["children"][0]
    org.execute_member(bad, "dev-lead", EditFixture({"dev.txt": "broken"}, "failed"))
    context = org.member_review_context(bad, "dev-lead")
    negative = authored_member_inspection(
        context, False, "Implement actual interface and run content assertion"
    )
    with pytest.raises(ValueError):
        org.review_member(bad, "dev-lead", False, "A rejection note alone is insufficient")
    rejected = org.review_member(
        bad, "dev-lead", False, "Implement actual interface and run content assertion", negative
    )
    successor = org.delegate(rid, "dev", "dev-lead", [spec("dev", "fix", bad)])["children"][0]
    child = org._read(successor)
    assert child["rework"]["inspection_source_sha256"] == rejected["inspection"]["receipt_sha256"]
    assert child["rework"]["inspection_findings"] == negative["findings"]
    assert any("requested change:" in text for text in child["task"]["constraints"])
    org.execute_member(successor, "dev-lead", EditFixture({"dev.txt": "interface=v2"}))
    corrected = org.member_review_context(successor, "dev-lead")
    assert any(item["id"] == "must_address:1" for item in corrected["requirements"])
    with pytest.raises(ValueError, match="Stale/wrong"):
        org.review_member(
            successor, "dev-lead", True, "Old rejected receipt cannot accept new artifact", negative
        )
    assert (
        review_member_fixture(
            successor, "dev-lead", True, "Corrected requirement independently checked"
        )["outcome"]
        == "accepted"
    )


def test_host_exposes_current_context_but_never_authors_missing_inspection(orch_state, tmp_path):
    initial(tmp_path)
    turn("inspect-plan", "dev-lead", "delegate", {"tasks": [spec("dev")]}, "dev")
    hid = org._root("goal-demo")[1]["teams"]["dev"]["children"][0]
    turn(
        "inspect-worker",
        "dev-lead",
        "execute",
        {"handoff": hid},
        "dev",
        EditFixture({"dev.txt": "interface=v2"}),
    )
    context = host.contract("demo", "dev-lead", "dev")["member_inspection_contexts"][hid]
    assert (
        context["sources"]["artifact:dev.txt"]["sha256"]
        and context["sources"]["worker-report"]["report"]["status"] == "success"
    )

    class Missing:
        calls = 0

        def execute(self, order, attempt):
            self.calls += 1
            (Path(order["cwd"]) / "decision.json").write_text(
                json.dumps(
                    dict(
                        attempt_id=attempt,
                        action="review",
                        arguments={"handoff": hid, "accept": True},
                        note="Missing independent evidence",
                    )
                )
            )
            return dict(
                status="success", exit_code=0, attempt_id=attempt, artifacts=["decision.json"]
            )

    missing = Missing()
    rejected = host.step("demo", "inspect-missing", "dev-lead", "dev", adapter=missing)
    assert (
        rejected["state"] == "rejected" and "inspection" in rejected["error"] and missing.calls == 1
    )
    assert not org._read(hid).get("internal_review")
    assert (
        host.step("demo", "inspect-missing", "dev-lead", "dev", adapter=missing)["status"]
        == "existing"
        and missing.calls == 1
    )
    turn(
        "inspect-valid",
        "dev-lead",
        "review",
        {"handoff": hid, "accept": True, "inspection": authored_member_inspection(context)},
        "dev",
    )
    assert (
        org._read(hid)["internal_review"]["inspection"]["context_sha256"]
        == context["context_sha256"]
    )


def test_native_file_backed_inspection_and_review_commands(orch_state, tmp_path, capsys):
    rid, hid, context = returned(tmp_path)
    capsys.readouterr()
    assert org.cmd_org(Args(org_command="inspect-member", handoff=hid, by="dev-lead")) == 0
    observed = yaml.safe_load(capsys.readouterr().out)
    assert observed["context_sha256"] == context["context_sha256"]
    path = tmp_path / "inspection.yaml"
    path.write_text(yaml.safe_dump(authored_member_inspection(context)))
    assert (
        org.cmd_org(
            Args(
                org_command="review",
                handoff=hid,
                by="dev-lead",
                accept=True,
                note="Native reviewed observed version",
                inspection=str(path),
            )
        )
        == 0
    )
    assert org._read(hid)["internal_review"]["inspection"]["by"] == "dev-lead"


def invoke_native_cli(monkeypatch, arguments):
    # Execute the actual entrypoint/parser/handlers under the retained fixture
    # observer in this process; no subprocess isolation or live runtime claimed.
    import runpy, sys

    cli = Path(__file__).resolve().parents[1] / "orchctl"
    monkeypatch.setattr(sys, "argv", [str(cli), *arguments])
    with pytest.raises(SystemExit) as finished:
        runpy.run_path(str(cli), run_name="__main__")
    return finished.value.code


def test_native_cli_parser_executes_inspection_and_rejects_missing_or_foreign_review(
    orch_state, tmp_path, monkeypatch, capsys
):
    rid, hid, context = returned(tmp_path)
    capsys.readouterr()
    assert invoke_native_cli(monkeypatch, ["org", "inspect-member", hid, "--by", "dev-lead"]) == 0
    assert yaml.safe_load(capsys.readouterr().out)["context_sha256"] == context["context_sha256"]
    before = Path(storage.handoff_path(hid)).read_bytes()
    assert (
        invoke_native_cli(
            monkeypatch,
            [
                "org",
                "review",
                hid,
                "--by",
                "dev-lead",
                "--accept",
                "--note",
                "CLI missing actual inspection",
            ],
        )
        == 2
    )
    assert "--inspection" in capsys.readouterr().err
    assert Path(storage.handoff_path(hid)).read_bytes() == before
    packet = tmp_path / "cli-inspection.yaml"
    packet.write_text(yaml.safe_dump(authored_member_inspection(context)))
    args = [
        "org",
        "review",
        hid,
        "--by",
        "design-lead",
        "--inspection",
        str(packet),
        "--accept",
        "--note",
        "CLI wrong assigned reviewer",
    ]
    assert invoke_native_cli(monkeypatch, args) == 2
    assert "Only this team lead" in capsys.readouterr().err
    assert Path(storage.handoff_path(hid)).read_bytes() == before
    args[args.index("design-lead")] = "dev-lead"
    assert invoke_native_cli(monkeypatch, args) == 0
    assert org._read(hid)["internal_review"]["inspection"]["by"] == "dev-lead"


def test_native_cli_parser_records_allocation_conflict_and_reallocation(
    orch_state, tmp_path, monkeypatch, capsys
):
    from tests.test_allocations import collision, conflict, proposal

    request, policy = collision(tmp_path)
    rid = org.prepare_goal(request, policy, "dot")["room"]
    capsys.readouterr()
    packet = tmp_path / "cli-allocation-review.yaml"
    packet.write_text(yaml.safe_dump(conflict(rid)))
    assert (
        invoke_native_cli(
            monkeypatch,
            [
                "org",
                "allocation-review",
                rid,
                "dev",
                "--by",
                "dev-lead",
                "--file",
                str(packet),
                "--note",
                "CLI actual ownership conflict",
            ],
        )
        == 0
    )
    assert "status: conflict" in capsys.readouterr().out
    change = tmp_path / "cli-reallocation.yaml"
    change.write_text(yaml.safe_dump(proposal(rid)))
    assert (
        invoke_native_cli(
            monkeypatch,
            [
                "org",
                "reallocate",
                rid,
                "--by",
                "dot",
                "--file",
                str(change),
                "--note",
                "CLI precise ownership and boundary correction",
            ],
        )
        == 0
    )
    organization = org._root(rid)[1]
    assert (
        organization["allocation"]["version"] == 2 and organization["allocation"]["reviews"] == {}
    )
    assert organization["allocation"]["history"][0]["reviews"]["dev"]["outcome"] == "conflict"
    assert organization["teams"]["design"]["owned_files"] == ["design.txt"]
    assert organization["dispatches"] == 0


@pytest.mark.parametrize("accept", [True, False])
@pytest.mark.parametrize(
    "damage",
    [
        "recomputed-observation",
        "original-reviewer",
        "original-target",
        "original-context",
        "original-version",
        "original-digest",
        "original-attempt",
        "missing-event",
    ],
)
def test_consumed_decision_must_match_original_room_record(orch_state, tmp_path, accept, damage):
    from lib import inspections

    rid, hid, context = returned(tmp_path)
    review_member_fixture(hid, "dev-lead", accept, "Original public decision retained")
    state = org._read(hid)
    if damage == "recomputed-observation":
        packet = state["internal_review"]["inspection"]
        packet["checks"][0]["observation"] = (
            "Changed judgment with a freshly recomputed local digest"
        )
        packet["receipt_sha256"] = org.digest(
            {key: value for key, value in packet.items() if key != "receipt_sha256"}
        )
        storage.write_state(storage.handoff_path(hid), state)
    else:
        root, organization = org._root(rid)
        event = next(
            item
            for item in organization["events"]
            if item["kind"] == ("member_accepted" if accept else "member_rejected")
        )
        if damage == "original-reviewer":
            event["actor"] = "design-lead"
        elif damage == "original-target":
            event["handoff"] = "different-handoff"
        elif damage == "original-attempt":
            event["details"]["attempt_id"] = "different-attempt"
        elif damage == "missing-event":
            organization["events"].remove(event)
        else:
            field = {
                "original-context": "context_sha256",
                "original-version": "version",
                "original-digest": "receipt_sha256",
            }[damage]
            event["details"]["inspection"][field] = 2 if field == "version" else "0" * 64
        org._save(rid, root)
    before = Path(storage.handoff_path(hid)).read_bytes()
    with pytest.raises(ValueError, match="original Room decision|Original Room member decision"):
        inspections.require_saved_member(org._read(hid), "dev-lead", accept)
    if accept:
        with pytest.raises(ValueError):
            org._member_proof(org._read(hid))
    else:
        successor = org._root(rid)[1]["teams"]["dev"]["handoff"] + "-fix"
        with pytest.raises(ValueError):
            org.delegate(rid, "dev", "dev-lead", [spec("dev", "fix", hid)])
        assert not Path(storage.handoff_path(successor)).exists()
        assert org._root(rid)[1]["teams"]["dev"]["children"] == [hid]
    assert Path(storage.handoff_path(hid)).read_bytes() == before


@pytest.mark.parametrize("recompute", [False, True])
def test_rework_refuses_altered_finding_before_creating_successor(orch_state, tmp_path, recompute):
    rid, hid, context = returned(tmp_path)
    saved = review_member_fixture(hid, "dev-lead", False, "Original targeted requested change")
    state = org._read(hid)
    packet = state["internal_review"]["inspection"]
    packet["findings"][0]["requested_change"] = (
        "Altered unreviewed change must never reach a successor"
    )
    if recompute:
        packet["receipt_sha256"] = org.digest(
            {key: value for key, value in packet.items() if key != "receipt_sha256"}
        )
    storage.write_state(storage.handoff_path(hid), state)
    successor = org._root(rid)[1]["teams"]["dev"]["handoff"] + "-fix"
    with pytest.raises(ValueError, match="record changed|original Room decision"):
        org.delegate(rid, "dev", "dev-lead", [spec("dev", "fix", hid)])
    assert not Path(storage.handoff_path(successor)).exists()
    assert not org._read(hid).get("rework_children")
    original = next(
        item for item in org.report_goal(rid)["events"] if item["kind"] == "member_rejected"
    )
    assert original["details"]["inspection"] == saved["inspection"]


def test_rejected_idempotent_review_refuses_recomputed_changed_decision(orch_state, tmp_path):
    rid, hid, context = returned(tmp_path)
    note = "Original rejected decision"
    review_member_fixture(hid, "dev-lead", False, note)
    state = org._read(hid)
    packet = state["internal_review"]["inspection"]
    packet["findings"][0]["requested_change"] = "Unrecorded replacement finding"
    packet["receipt_sha256"] = org.digest(
        {key: value for key, value in packet.items() if key != "receipt_sha256"}
    )
    public = {
        key: value
        for key, value in packet.items()
        if key not in ("by", "at", "reason", "receipt_sha256")
    }
    storage.write_state(storage.handoff_path(hid), state)
    with pytest.raises(ValueError, match="original Room decision"):
        org.review_member(hid, "dev-lead", False, note, public)
