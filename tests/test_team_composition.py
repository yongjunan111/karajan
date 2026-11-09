"""Exact observed team compositions with explicit authored fixture inspections."""

import json
from pathlib import Path
import pytest
import yaml
from lib import hierarchy as org, storage, host_protocol as host
from tests.test_revision1_core_smoke import orch_state
from tests.test_hierarchy import (
    setup,
    prepare_reviewed,
    spec,
    EditFixture,
    review_member_fixture,
    authored_member_inspection,
    submit_team_fixture,
    run_team,
)
from tests.test_member_inspections import invoke_native_cli
from tests.test_host_protocol import initial, turn


def composition(tmp):
    request, policy = setup(tmp)
    rid = prepare_reviewed(request, policy)["room"]
    hid = org.delegate(rid, "dev", "dev-lead", [spec("dev")])["children"][0]
    org.execute_member(hid, "dev-lead", EditFixture({"dev.txt": "interface=v2"}))
    review_member_fixture(hid, "dev-lead", True, "Actual dev artifact independently checked")
    return rid, hid, org.team_review_context(rid, "dev", "dev-lead")


def test_team_submission_requires_separate_composition_inspection(orch_state, tmp_path):
    rid, hid, context = composition(tmp_path)
    parent = org._root(rid)[1]["teams"]["dev"]["handoff"]
    before = Path(storage.handoff_path(parent)).read_bytes()
    with pytest.raises(ValueError, match="team inspection receipt is required"):
        org.submit_team(
            rid, "dev", "dev-lead", "Accepted member proofs alone do not inspect composition"
        )
    assert Path(storage.handoff_path(parent)).read_bytes() == before
    assert (
        context["interfaces"][0]["owner"] == "dev"
        and context["manifest"]["children"][hid]["inspection_sha256"]
    )
    note = "Authored current combined interface and member reports checked"
    receipt = authored_member_inspection(context)
    assert org.submit_team(rid, "dev", "dev-lead", note, receipt)["status"] == "submitted"
    saved = org._read(parent)["team_submission"]
    organization = org._root(rid)[1]
    proof = org._team_proof(organization["teams"]["dev"], organization)
    assert proof[hid]["team_inspection_sha256"] == saved["inspection"]["receipt_sha256"]
    assert proof[hid]["team_manifest_sha256"] == saved["manifest"]["sha256"]
    assert org.submit_team(rid, "dev", "dev-lead", note, receipt)["status"] == "existing"
    event = next(e for e in org.report_goal(rid)["events"] if e["kind"] == "team_submitted")
    assert event["details"] == {"manifest": saved["manifest"], "inspection": saved["inspection"]}
    for room in (rid, event["team_room"]):
        text = Path(storage.room_log_path(room)).read_text()
        assert saved["manifest"]["sha256"] in text and saved["inspection"]["receipt_sha256"] in text


@pytest.mark.parametrize(
    "damage",
    [
        "wrong-scope",
        "wrong-target",
        "stale-context",
        "missing-composition",
        "claim-only",
        "failed-check",
        "finding",
        "unknown-source",
    ],
)
def test_invalid_team_inspection_cannot_submit_accepted_children(orch_state, tmp_path, damage):
    rid, hid, context = composition(tmp_path)
    receipt = authored_member_inspection(context)
    if damage == "wrong-scope":
        receipt["scope"] = "member"
    elif damage == "wrong-target":
        receipt["handoff_id"] = hid
    elif damage == "stale-context":
        receipt["context_sha256"] = "0" * 64
    elif damage == "missing-composition":
        receipt["checks"] = [c for c in receipt["checks"] if c["requirement"] != "composition"]
    elif damage == "claim-only":
        for check in receipt["checks"]:
            check["sources"] = ["member:" + hid]
    elif damage == "failed-check":
        receipt["checks"][-1]["passed"] = False
    elif damage == "finding":
        receipt["findings"] = authored_member_inspection(
            context, False, "Observed unresolved interface conflict"
        )["findings"]
    else:
        receipt["checks"][0]["sources"] = ["invented"]
    parent = org._root(rid)[1]["teams"]["dev"]["handoff"]
    before = Path(storage.handoff_path(parent)).read_bytes()
    with pytest.raises(ValueError):
        org.submit_team(rid, "dev", "dev-lead", "Invalid composition cannot be submitted", receipt)
    assert Path(storage.handoff_path(parent)).read_bytes() == before


@pytest.mark.parametrize("damage", ["artifact", "member-receipt", "worker-report"])
def test_team_context_is_bound_to_current_accepted_member_versions(orch_state, tmp_path, damage):
    rid, hid, context = composition(tmp_path)
    if damage == "artifact":
        (tmp_path / "dev.txt").write_text("interface=v3")
    else:
        state = org._read(hid)
        if damage == "member-receipt":
            packet = state["internal_review"]["inspection"]
            packet["checks"][0]["observation"] = "Replaced after original acceptance"
            packet["receipt_sha256"] = org.digest(
                {k: v for k, v in packet.items() if k != "receipt_sha256"}
            )
        else:
            state["execution"]["cto"]["runtime"]["result"]["risks"] = ["New unreviewed risk"]
        storage.write_state(storage.handoff_path(hid), state)
    with pytest.raises(ValueError):
        org.submit_team(
            rid,
            "dev",
            "dev-lead",
            "Old team context cannot submit changed evidence",
            authored_member_inspection(context),
        )
    assert not org._read(org._root(rid)[1]["teams"]["dev"]["handoff"]).get("team_submission")


@pytest.mark.parametrize(
    "damage",
    [
        "receipt-recomputed",
        "manifest",
        "original-reviewer",
        "original-target",
        "original-context",
        "original-version",
        "original-digest",
        "original-manifest",
        "missing-event",
    ],
)
def test_consumed_team_receipt_and_manifest_match_original_room_decision(
    orch_state, tmp_path, damage
):
    rid, hid, context = composition(tmp_path)
    submit_team_fixture(rid, "dev", "dev-lead", "Original combined output inspected")
    root, organization = org._root(rid)
    parent = organization["teams"]["dev"]["handoff"]
    state = org._read(parent)
    if damage == "receipt-recomputed":
        packet = state["team_submission"]["inspection"]
        packet["checks"][0]["observation"] = "Unrecorded replacement composition judgment"
        packet["receipt_sha256"] = org.digest(
            {k: v for k, v in packet.items() if k != "receipt_sha256"}
        )
        storage.write_state(storage.handoff_path(parent), state)
    elif damage == "manifest":
        state["team_submission"]["manifest"]["artifacts"]["dev.txt"]["sha256"] = "0" * 64
        storage.write_state(storage.handoff_path(parent), state)
    else:
        event = next(e for e in organization["events"] if e["kind"] == "team_submitted")
        if damage == "original-reviewer":
            event["actor"] = "dot"
        elif damage == "original-target":
            event["handoff"] = "other-team-handoff"
        elif damage == "original-manifest":
            event["details"]["manifest"]["sha256"] = "0" * 64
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
    with pytest.raises(ValueError):
        org._team_proof(organization["teams"]["dev"], organization)
    # Planning a dependent contract may precede dependency completion; its actual
    # execution reservation is the first consumer and must fail before a call.
    child = org.delegate(rid, "design", "design-lead", [spec("design")])["children"][0]

    class ObservedFixture(EditFixture):
        calls = 0

        def execute(self, order, attempt):
            self.calls += 1
            return super().execute(order, attempt)

    worker = ObservedFixture({"design.txt": "interface=v2"})
    before_dispatches = org._root(rid)[1]["dispatches"]
    with pytest.raises(ValueError):
        org.execute_member(child, "design-lead", worker)
    assert worker.calls == 0 and org._root(rid)[1]["dispatches"] == before_dispatches
    assert not (tmp_path / "design.txt").exists()


def test_multi_output_composition_contains_every_exact_reviewed_version(orch_state, tmp_path):
    request, policy = setup(tmp_path)
    dev = request["teams"][0]
    dev["owned_files"].append("usage.txt")
    dev["acceptance_criteria"].append("Usage explains the interface")
    dev["validation"].append("Read actual usage")
    rid = prepare_reviewed(request, policy)["room"]
    second = spec("dev", "usage")
    second.update(
        description="Explain dev usage",
        covers_team=[2],
        covers_validation=[2],
        evidence_checks=[
            dict(path="usage.txt", contains="use interface=v2", criterion=1, validation=1)
        ],
    )
    children = org.delegate(rid, "dev", "dev-lead", [spec("dev"), second])["children"]
    for hid, path, text in zip(
        children, ["dev.txt", "usage.txt"], ["interface=v2", "use interface=v2"]
    ):
        org.execute_member(hid, "dev-lead", EditFixture({path: text}))
        review_member_fixture(hid, "dev-lead", True, "Actual assigned output inspected")
    context = org.team_review_context(rid, "dev", "dev-lead")
    assert set(context["manifest"]["children"]) == set(children)
    assert set(context["manifest"]["artifacts"]) == {"dev.txt", "usage.txt"}
    assert set(context["requirement_sources"]["criterion:2"]) == {
        "member:" + children[1],
        "artifact:usage.txt",
    }
    assert set(context["requirement_sources"]["composition"]) == set(context["sources"])
    submit_team_fixture(
        rid, "dev", "dev-lead", "Combined usage and interface versions independently inspected"
    )
    organization = org._root(rid)[1]
    assert set(org._team_proof(organization["teams"]["dev"], organization)) == set(children)


def test_wrong_actor_and_changed_repeat_cannot_author_team_submission(orch_state, tmp_path):
    rid, hid, context = composition(tmp_path)
    receipt = authored_member_inspection(context)
    for by in ("dot", "design-lead", "dev-member"):
        with pytest.raises(ValueError):
            org.team_review_context(rid, "dev", by)
        with pytest.raises(ValueError):
            org.submit_team(rid, "dev", by, "Foreign composition decision", receipt)
    note = "Original combined judgment"
    org.submit_team(rid, "dev", "dev-lead", note, receipt)
    receipt["checks"][0]["observation"] = "Changed repeat judgment"
    with pytest.raises(ValueError, match="decision already recorded"):
        org.submit_team(rid, "dev", "dev-lead", note, receipt)


def test_native_cli_team_inspection_and_required_file_backed_submission(
    orch_state, tmp_path, monkeypatch, capsys
):
    rid, hid, context = composition(tmp_path)
    capsys.readouterr()
    assert (
        invoke_native_cli(monkeypatch, ["org", "inspect-team", rid, "dev", "--by", "dev-lead"]) == 0
    )
    assert yaml.safe_load(capsys.readouterr().out)["manifest"] == context["manifest"]
    parent = org._root(rid)[1]["teams"]["dev"]["handoff"]
    before = Path(storage.handoff_path(parent)).read_bytes()
    assert (
        invoke_native_cli(
            monkeypatch,
            ["org", "submit", rid, "dev", "--by", "dev-lead", "--note", "No actual inspection"],
        )
        == 2
    )
    assert (
        "--inspection" in capsys.readouterr().err
        and Path(storage.handoff_path(parent)).read_bytes() == before
    )
    packet = tmp_path / "team-inspection.yaml"
    packet.write_text(yaml.safe_dump(authored_member_inspection(context)))
    assert (
        invoke_native_cli(
            monkeypatch,
            [
                "org",
                "submit",
                rid,
                "dev",
                "--by",
                "dev-lead",
                "--note",
                "Actual CLI combined observation",
                "--inspection",
                str(packet),
            ],
        )
        == 0
    )
    assert org._read(parent)["team_submission"]["inspection"]["scope"] == "team"


def test_host_requires_authored_team_inspection_and_exposes_dependency_versions(
    orch_state, tmp_path
):
    initial(tmp_path)
    rid = "goal-demo"
    hid = org.delegate(rid, "dev", "dev-lead", [spec("dev")])["children"][0]
    org.execute_member(hid, "dev-lead", EditFixture({"dev.txt": "interface=v2"}))
    review_member_fixture(hid, "dev-lead", True, "Actual owned dev output inspected")
    context = host.contract("demo", "dev-lead", "dev")["team_inspection_context"]
    assert context["scope"] == "team"

    class Missing:
        def execute(self, order, attempt):
            (Path(order["cwd"]) / "decision.json").write_text(
                json.dumps(
                    dict(
                        attempt_id=attempt,
                        action="submit",
                        arguments={},
                        note="Missing independent team inspection",
                    )
                )
            )
            return dict(
                status="success", exit_code=0, attempt_id=attempt, artifacts=["decision.json"]
            )

    missing = host.step("demo", "team-missing-inspection", "dev-lead", "dev", adapter=Missing())
    assert missing["state"] == "rejected" and "inspection" in missing["error"]
    turn(
        "team-actual-inspection",
        "dev-lead",
        "submit",
        {"inspection": authored_member_inspection(context)},
        "dev",
    )
    run_team(rid, "design", "interface=v2")
    dependency = org.team_review_context(rid, "design", "design-lead")["dependency_reviews"]["dev"]
    submission = org._read(org._root(rid)[1]["teams"]["dev"]["handoff"])["team_submission"]
    assert dependency["manifest_sha256"] == submission["manifest"]["sha256"]
    assert dependency["inspection_sha256"] == submission["inspection"]["receipt_sha256"]
