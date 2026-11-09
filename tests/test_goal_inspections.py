"""Actual whole-goal evidence with explicitly authored offline judgments."""

import json
from pathlib import Path
import pytest
import yaml
from lib import hierarchy as org, storage, host_protocol as host, handoffs
from tests.test_revision1_core_smoke import orch_state
from tests.test_hierarchy import (
    setup,
    prepare_reviewed,
    run_team,
    authored_goal_inspection,
    evaluate_goal_fixture,
)
from tests.test_member_inspections import invoke_native_cli
from tests.test_host_protocol import initial, team_flow, turn


def ready(tmp):
    request, policy = setup(tmp)
    rid = prepare_reviewed(request, policy)["room"]
    run_team(rid, "dev", "interface=v2")
    run_team(rid, "design", "interface=v2")
    return rid, org.goal_review_context(rid, "dot")


def test_whole_goal_requires_real_independent_inspection_without_synthetic_markdown(
    orch_state, tmp_path, monkeypatch
):
    rid, context = ready(tmp_path)

    def forbidden(*args, **kwargs):
        raise AssertionError("Synthetic approval writer must never run")

    monkeypatch.setattr(handoffs, "_write_adversarial_review_atomic", forbidden)
    with pytest.raises(ValueError, match="goal inspection receipt is required"):
        org.evaluate_goal(rid, "dot", "Completion note cannot replace independent inspection")
    assert not org.report_goal(rid)["accepted"] and not org._root(rid)[1].get("integration")
    receipt = authored_goal_inspection(context)
    note = "Actual whole goal and team versions independently inspected"
    assert org.evaluate_goal(rid, "dot", note, inspection=receipt)["status"] == "accepted"
    root, organization = org._root(rid)
    saved = organization["integration"]["inspection"]
    assert (
        org.report_goal(rid)["accepted"]
        and org.evaluate_goal(rid, "dot", note, inspection=receipt)["status"] == "existing"
    )
    assert not (Path(storage.RUNTIME_DIR) / "adversarial-reviews").exists()
    event = next(e for e in organization["events"] if e["kind"] == "goal_inspection_accepted")
    assert (
        event["details"]["inspection"] == saved
        and event["details"]["manifest"] == context["manifest"]
    )
    for team in organization["teams"].values():
        assert org._read(team["handoff"])["review"]["reviewed_by"] == "dot"
        assert saved["receipt_sha256"] in Path(storage.room_log_path(team["room"])).read_text()


@pytest.mark.parametrize(
    "damage",
    [
        "wrong-scope",
        "wrong-room",
        "stale",
        "missing-team",
        "missing-integration",
        "failed",
        "finding",
    ],
)
def test_invalid_overall_receipt_cannot_accept_current_team_outputs(orch_state, tmp_path, damage):
    rid, context = ready(tmp_path)
    receipt = authored_goal_inspection(context)
    if damage == "wrong-scope":
        receipt["scope"] = "team"
    elif damage == "wrong-room":
        receipt["root_room"] = "other-room"
    elif damage == "stale":
        receipt["context_sha256"] = "0" * 64
    elif damage == "missing-team":
        receipt["checks"] = [c for c in receipt["checks"] if c["requirement"] != "team:design"]
    elif damage == "missing-integration":
        receipt["checks"] = [c for c in receipt["checks"] if c["requirement"] != "integration"]
    elif damage == "failed":
        receipt["checks"][0]["passed"] = False
    else:
        receipt["findings"] = authored_goal_inspection(
            context, "design", "Unresolved observed interface defect"
        )["findings"]
    with pytest.raises(ValueError):
        org.evaluate_goal(rid, "dot", "Cannot accept invalid overall evidence", inspection=receipt)
    assert not org.report_goal(rid)["accepted"] and not org._root(rid)[1].get("integration")


@pytest.mark.parametrize(
    "damage",
    [
        "receipt-recomputed",
        "original-reviewer",
        "original-target",
        "original-context",
        "original-version",
        "original-digest",
        "missing-event",
    ],
)
def test_consumed_overall_acceptance_must_match_original_room_decision(
    orch_state, tmp_path, damage
):
    rid, context = ready(tmp_path)
    evaluate_goal_fixture(rid, "dot", "Original independent whole-goal decision")
    root, organization = org._root(rid)
    if damage == "receipt-recomputed":
        packet = organization["integration"]["inspection"]
        packet["checks"][0]["observation"] = "Unrecorded replacement overall judgment"
        packet["receipt_sha256"] = org.digest(
            {k: v for k, v in packet.items() if k != "receipt_sha256"}
        )
    else:
        event = next(e for e in organization["events"] if e["kind"] == "goal_inspection_accepted")
        if damage == "original-reviewer":
            event["actor"] = "dev-lead"
        elif damage == "original-target":
            event["root_room"] = "other-room"
        elif damage == "missing-event":
            organization["events"].remove(event)
        else:
            key = {
                "original-context": "context_sha256",
                "original-version": "version",
                "original-digest": "receipt_sha256",
            }[damage]
            event["details"]["inspection"][key] = 2 if key == "version" else "0" * 64
    org._save(rid, root)
    from lib import inspections

    with pytest.raises(ValueError):
        inspections.require_saved_goal(*org._root(rid))
    assert not org.report_goal(rid)["accepted"]


@pytest.mark.parametrize(
    "damage",
    ["finding-old-digest", "finding-recomputed", "native-must-address", "original-refusal"],
)
def test_targeted_team_rework_refuses_changed_original_findings_before_successor(
    orch_state, tmp_path, damage
):
    rid, context = ready(tmp_path)
    evaluate_goal_fixture(rid, "dot", "Original design issue requires exact correction", "design")
    root, organization = org._root(rid)
    target = organization["teams"]["design"]["handoff"]
    state = org._read(target)
    if damage.startswith("finding"):
        packet = organization["integration"]["inspection"]
        packet["findings"][0]["requested_change"] = "Unrecorded alternate requested change"
        if damage == "finding-recomputed":
            packet["receipt_sha256"] = org.digest(
                {k: v for k, v in packet.items() if k != "receipt_sha256"}
            )
        org._save(rid, root)
    elif damage == "native-must-address":
        state["review"]["must_address"] = ["Changed native review instruction"]
        storage.write_state(storage.handoff_path(target), state)
    else:
        event = next(e for e in organization["events"] if e["kind"] == "integration_rejected")
        event["details"]["refusal"]["reviewed_by"] = "dev-lead"
        org._save(rid, root)
    before = Path(storage.handoff_path(target)).read_bytes()
    with pytest.raises(ValueError):
        org.rework_team(rid, "design", "dot")
    assert Path(storage.handoff_path(target)).read_bytes() == before and not org._read(target).get(
        "rework_children"
    )
    assert org._root(rid)[1]["teams"]["design"]["handoff"] == target


def test_actual_stale_output_and_targeted_corrected_rework_keep_inspection_lineage(
    orch_state, tmp_path
):
    rid, context = ready(tmp_path)
    (tmp_path / "design.txt").write_text("Changed after team acceptance")
    with pytest.raises(ValueError):
        org.evaluate_goal(
            rid,
            "dot",
            "Old overall packet cannot accept new bytes",
            inspection=authored_goal_inspection(context),
        )
    fresh = org.goal_review_context(rid, "dot")
    negative = authored_goal_inspection(
        fresh, "design", "Restore compatible interface and recheck actual output"
    )
    saved = org.evaluate_goal(
        rid, "dot", "Restore compatible interface and recheck actual output", "design", negative
    )["integration"]["inspection"]
    child = org.rework_team(rid, "design", "dot")["handoff"]
    successor = org._read(child)
    assert successor["rework"]["inspection_source_sha256"] == saved["receipt_sha256"]
    assert successor["rework"]["inspection_findings"] == saved["findings"]
    run_team(rid, "design", "interface=v2")
    assert (
        evaluate_goal_fixture(
            rid, "dot", "Corrected combined interface and rework conditions inspected"
        )["status"]
        == "accepted"
    )


def test_goal_rework_findings_must_target_the_named_team_and_failed_requirement(
    orch_state, tmp_path
):
    rid, context = ready(tmp_path)
    receipt = authored_goal_inspection(context, "dev", "Concrete dev issue")
    with pytest.raises(ValueError, match="target-team evidence"):
        org.evaluate_goal(
            rid, "dot", "Cannot rework design with dev-only finding", "design", receipt
        )
    receipt = authored_goal_inspection(context, "design", "Concrete design issue")
    receipt["checks"][-2]["passed"] = True
    with pytest.raises(ValueError):
        org.evaluate_goal(
            rid, "dot", "A passing target requirement cannot justify this rework", "design", receipt
        )


def test_native_cli_requires_file_backed_whole_goal_inspection(
    orch_state, tmp_path, monkeypatch, capsys
):
    rid, context = ready(tmp_path)
    capsys.readouterr()
    assert invoke_native_cli(monkeypatch, ["org", "inspect-goal", rid, "--by", "dot"]) == 0
    assert yaml.safe_load(capsys.readouterr().out)["context_sha256"] == context["context_sha256"]
    assert (
        invoke_native_cli(
            monkeypatch, ["org", "evaluate", rid, "--by", "dot", "--note", "Missing overall packet"]
        )
        == 2
    )
    assert "--inspection" in capsys.readouterr().err
    packet = tmp_path / "overall-inspection.yaml"
    packet.write_text(yaml.safe_dump(authored_goal_inspection(context)))
    assert (
        invoke_native_cli(
            monkeypatch,
            [
                "org",
                "evaluate",
                rid,
                "--by",
                "dot",
                "--note",
                "CLI observed whole goal",
                "--inspection",
                str(packet),
            ],
        )
        == 0
    )
    assert org.report_goal(rid)["accepted"]


def test_host_exposes_whole_goal_context_and_never_fills_missing_inspection(orch_state, tmp_path):
    initial(tmp_path)
    team_flow("dev", "overall-dev", "interface=v2")
    team_flow("design", "overall-design", "interface=v2")
    context = host.contract("demo", "dot")["goal_inspection_context"]
    assert context["manifest"]["teams"]["design"]["inspection_sha256"]

    class Missing:
        def execute(self, order, attempt):
            (Path(order["cwd"]) / "decision.json").write_text(
                json.dumps(
                    dict(
                        attempt_id=attempt,
                        action="evaluate",
                        arguments={},
                        note="Missing independent overall evidence",
                    )
                )
            )
            return dict(
                status="success", exit_code=0, attempt_id=attempt, artifacts=["decision.json"]
            )

    rejected = host.step("demo", "overall-missing", "dot", adapter=Missing())
    assert rejected["state"] == "rejected" and "inspection" in rejected["error"]
    assert not org.report_goal("goal-demo")["accepted"]
    turn(
        "overall-actual",
        "dot",
        "evaluate",
        {"inspection": authored_goal_inspection(context)},
        note="Actual overall inspection received",
    )
    assert org.report_goal("goal-demo")["accepted"]
