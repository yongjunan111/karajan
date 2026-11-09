"""Actual pre-submit composition failure and controlled correction loop."""

import copy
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
)
from tests.test_member_inspections import invoke_native_cli


def incompatible(tmp):
    request, policy = setup(tmp)
    dev = request["teams"][0]
    dev["owned_files"].append("usage.txt")
    dev["acceptance_criteria"].append("Usage agrees with API")
    dev["validation"].append("Compare actual usage")
    rid = prepare_reviewed(request, policy)["room"]
    usage = spec("dev", "usage")
    usage.update(
        covers_team=[2],
        covers_validation=[2],
        evidence_checks=[dict(path="usage.txt", contains="interface=", criterion=1, validation=1)],
    )
    children = org.delegate(rid, "dev", "dev-lead", [spec("dev"), usage])["children"]
    for hid, path, text in zip(
        children, ["dev.txt", "usage.txt"], ["interface=v2", "interface=v1"]
    ):
        org.execute_member(hid, "dev-lead", EditFixture({path: text}))
        review_member_fixture(hid, "dev-lead", True, "Actual local presence assertion inspected")
    context = org.team_review_context(rid, "dev", "dev-lead")
    note = "Usage must reflect the actual API interface=v2"
    negative = authored_member_inspection(context, False, note)
    for check in negative["checks"]:
        check["passed"] = check["requirement"] != "composition"
        if check["requirement"] == "composition":
            check["observation"] = (
                "Read actual API interface=v2 and usage interface=v1; the combined output is inconsistent."
            )
    negative["findings"][0].update(
        requirement="composition",
        sources=["artifact:dev.txt", "artifact:usage.txt"],
        observation="Actual API and usage declare different interface versions.",
        requested_change=note,
    )
    return rid, children, negative, note


def test_presubmit_composition_failure_recovers_through_real_corrected_worker_results(
    orch_state, tmp_path
):
    rid, prior, negative, note = incompatible(tmp_path)
    old = org._root(rid)[1]["teams"]["dev"]["handoff"]
    original = {hid: Path(storage.handoff_path(hid)).read_bytes() for hid in prior}
    with pytest.raises(ValueError):
        org.submit_team(rid, "dev", "dev-lead", note, negative)
    result = org.revise_composition(rid, "dev", "dev-lead", note, negative)
    new = result["handoff"]
    assert result["status"] == "revision_created" and new != old
    assert org.revise_composition(rid, "dev", "dev-lead", note, negative)["handoff"] == new
    source = org._read(old)
    successor = org._read(new)
    assert (
        source["rework_children"] == [new]
        and successor["rework"]["inspection_source_sha256"]
        == source["composition_refusal"]["inspection"]["receipt_sha256"]
    )
    assert all(Path(storage.handoff_path(hid)).read_bytes() == original[hid] for hid in prior)
    assert (
        org._root(rid)[1]["dispatches"] == 2 and org._root(rid)[1]["teams"]["dev"]["reworks"] == 1
    )
    first = spec("dev", "corrected-api")
    first["evidence_checks"][0]["contains"] = "interface=v2"
    usage = spec("dev", "corrected-usage")
    usage.update(
        covers_team=[2],
        covers_validation=[2],
        evidence_checks=[
            dict(path="usage.txt", contains="interface=v2", criterion=1, validation=1)
        ],
    )
    children = org.delegate(rid, "dev", "dev-lead", [first, usage])["children"]
    for hid, path in zip(children, ["dev.txt", "usage.txt"]):
        assert any(note in constraint for constraint in org._read(hid)["task"]["constraints"])
        org.execute_member(hid, "dev-lead", EditFixture({path: "interface=v2"}))
        review_member_fixture(
            hid, "dev-lead", True, "Fresh corrected output assertion independently checked"
        )
    context = org.team_review_context(rid, "dev", "dev-lead")
    assert "must_address:1" in {r["id"] for r in context["requirements"]}
    assert set(context["manifest"]["children"]) == set(children) and not set(prior) & set(children)
    assert (
        submit_team_fixture(
            rid,
            "dev",
            "dev-lead",
            "Corrected actual API and usage recomposed and independently inspected",
        )["status"]
        == "submitted"
    )
    organization = org._root(rid)[1]
    assert set(org._team_proof(organization["teams"]["dev"], organization)) == set(children)
    assert (tmp_path / "usage.txt").read_bytes() == (tmp_path / "dev.txt").read_bytes()
    assert all(Path(storage.handoff_path(hid)).read_bytes() == original[hid] for hid in prior)
    for room in (rid, organization["teams"]["dev"]["room"]):
        text = Path(storage.room_log_path(room)).read_text()
        assert (
            "team_composition_rejected" in text
            and "team_composition_revision_assigned" in text
            and source["composition_refusal"]["inspection"]["receipt_sha256"] in text
        )
    # Continue across the whole boundary: local design acceptance, actual
    # integration rejection, targeted team revision, fresh inspection, final goal.
    from tests.test_hierarchy import run_team, evaluate_goal_fixture

    run_team(rid, "design", "interface=v1")
    decision = evaluate_goal_fixture(
        rid, "dot", "Actual design v1 differs from corrected API v2", "design"
    )
    assert not decision["integration"]["evidence"]["passed"]
    replacement = org.rework_team(rid, "design", "dot")["handoff"]
    run_team(rid, "design", "interface=v2")
    assert (
        evaluate_goal_fixture(
            rid, "dot", "Actual corrected API, usage and design independently reinspected"
        )["status"]
        == "accepted"
    )
    assert org.report_goal(rid)["accepted"] and org._root(rid)[1]["dispatches"] == 6


@pytest.mark.parametrize("damage", ["accept", "no-finding", "passing-finding", "stale"])
def test_revision_requires_current_targeted_negative_composition_inspection(
    orch_state, tmp_path, damage
):
    rid, prior, negative, note = incompatible(tmp_path)
    parent = org._root(rid)[1]["teams"]["dev"]["handoff"]
    if damage == "accept":
        negative["conclusion"] = "accept"
    elif damage == "no-finding":
        negative["findings"] = []
    elif damage == "passing-finding":
        negative["findings"][0]["requirement"] = "criterion:1"
    else:
        negative["context_sha256"] = "0" * 64
    with pytest.raises(ValueError):
        org.revise_composition(rid, "dev", "dev-lead", note, negative)
    assert org._root(rid)[1]["teams"]["dev"]["handoff"] == parent and not org._read(parent).get(
        "rework_children"
    )


def test_composition_revision_retains_budgets_and_requires_assigned_lead(orch_state, tmp_path):
    rid, prior, negative, note = incompatible(tmp_path)
    for by in ("dot", "design-lead", "dev-member"):
        with pytest.raises(ValueError):
            org.revise_composition(rid, "dev", by, note, negative)
    root, organization = org._root(rid)
    organization["policy"]["limits"]["max_team_reworks"] = 0
    org._save(rid, root)
    with pytest.raises(ValueError, match="budget"):
        org.revise_composition(rid, "dev", "dev-lead", note, negative)
    assert (
        org._root(rid)[1]["dispatches"] == 2 and org._root(rid)[1]["teams"]["dev"]["revision"] == 0
    )


def test_native_cli_composition_revision_uses_inspection_file(
    orch_state, tmp_path, monkeypatch, capsys
):
    rid, prior, negative, note = incompatible(tmp_path)
    capsys.readouterr()
    packet = tmp_path / "negative-composition.yaml"
    packet.write_text(yaml.safe_dump(negative))
    assert (
        invoke_native_cli(
            monkeypatch,
            [
                "org",
                "revise-composition",
                rid,
                "dev",
                "--by",
                "dev-lead",
                "--note",
                note,
                "--inspection",
                str(packet),
            ],
        )
        == 0
    )
    assert yaml.safe_load(capsys.readouterr().out)["status"] == "revision_created"
    schema = host.output_schema("lead")
    payload = dict(
        attempt_id="revision-fixture",
        action="revise-composition",
        arguments={"inspection": negative},
        note=note,
    )
    host.validate_schema(payload, schema)


def test_original_refusal_digest_recomputation_cannot_authorize_repeat(orch_state, tmp_path):
    rid, prior, negative, note = incompatible(tmp_path)
    org.revise_composition(rid, "dev", "dev-lead", note, negative)
    parent = org._read(org._root(rid)[1]["teams"]["dev"]["handoff"])
    source = org._read(parent["rework"]["source_handoff"])
    packet = source["composition_refusal"]["inspection"]
    packet["findings"][0]["requested_change"] = "Unrecorded replacement"
    packet["receipt_sha256"] = org.digest(
        {k: v for k, v in packet.items() if k != "receipt_sha256"}
    )
    storage.write_state(storage.handoff_path(source["handoff"]["id"]), source)
    changed = {k: v for k, v in packet.items() if k not in ("by", "at", "reason", "receipt_sha256")}
    with pytest.raises(ValueError, match="original Room decision"):
        org.revise_composition(rid, "dev", "dev-lead", note, changed)


@pytest.mark.parametrize("kind", ["composition", "overall"])
def test_changed_copied_rework_finding_cannot_reach_new_member_contract(orch_state, tmp_path, kind):
    rid, prior, negative, note = incompatible(tmp_path)
    if kind == "composition":
        org.revise_composition(rid, "dev", "dev-lead", note, negative)
        tid = "dev"
    else:
        from tests.test_hierarchy import run_team, evaluate_goal_fixture

        # For this lineage test the first composition is explicitly accepted as
        # a versioned packet; overall detects the actual dev/design mismatch.
        submit_team_fixture(
            rid, "dev", "dev-lead", "Observed fixture packet for overall lineage check"
        )
        run_team(rid, "design", "interface=v1")
        evaluate_goal_fixture(rid, "dot", "Correct actual design version", "design")
        org.rework_team(rid, "design", "dot")
        tid = "design"
    parent = org._read(org._root(rid)[1]["teams"][tid]["handoff"])
    parent["rework"]["inspection_findings"][0]["requested_change"] = (
        "Unrecorded alternate copied change"
    )
    storage.write_state(storage.handoff_path(parent["handoff"]["id"]), parent)
    with pytest.raises(ValueError, match="original Room decision"):
        org.delegate(rid, tid, tid + "-lead", [spec(tid, "unreviewed-change")])
    assert not org._root(rid)[1]["teams"][tid]["children"]


@pytest.mark.parametrize("kind", ["composition", "overall"])
@pytest.mark.parametrize("damage", ["removed", "empty", "all-new-fields-removed"])
def test_missing_inspection_based_rework_provenance_cannot_bypass_guard(
    orch_state, tmp_path, kind, damage
):
    rid, prior, negative, note = incompatible(tmp_path)
    if kind == "composition":
        org.revise_composition(rid, "dev", "dev-lead", note, negative)
        tid = "dev"
    else:
        from tests.test_hierarchy import run_team, evaluate_goal_fixture

        submit_team_fixture(
            rid, "dev", "dev-lead", "Actual fixture packet retained for provenance guard"
        )
        run_team(rid, "design", "interface=v1")
        evaluate_goal_fixture(rid, "dot", "Correct actual incompatible design version", "design")
        org.rework_team(rid, "design", "dot")
        tid = "design"
    parent = org._read(org._root(rid)[1]["teams"][tid]["handoff"])
    if damage == "empty":
        parent["rework"]["inspection_source_sha256"] = ""
    else:
        parent["rework"].pop("inspection_source_sha256")
    if damage == "all-new-fields-removed":
        parent["rework"].pop("inspection_findings")
        parent["rework"].pop("kind", None)
        parent["execution"]["hierarchy"].pop("inspection_rework_required", None)
    storage.write_state(storage.handoff_path(parent["handoff"]["id"]), parent)
    before = org._root(rid)[1]["dispatches"]
    with pytest.raises(ValueError, match="provenance is missing"):
        org.delegate(rid, tid, tid + "-lead", [spec(tid, "missing-proof")])
    assert (
        not org._root(rid)[1]["teams"][tid]["children"]
        and org._root(rid)[1]["dispatches"] == before
    )


def test_legacy_native_rework_without_inspection_origin_keeps_explicit_distinction(
    orch_state, tmp_path
):
    from lib import inspections

    rid, prior, negative, note = incompatible(tmp_path)
    parent = org._read(org._root(rid)[1]["teams"]["dev"]["handoff"])
    # Read-only guard semantics for a legacy native successor; this fixture does
    # not certify legacy acceptance or bypass the new mandatory review gates.
    legacy = copy.deepcopy(parent)
    legacy["handoff"]["id"] = "legacy-native-successor"
    legacy["handoff"]["rework_of"] = "legacy-original"
    legacy["rework"] = {
        "review_note": "Legacy native refusal",
        "must_address": ["Legacy explicit correction"],
    }
    assert inspections.require_rework_lineage(rid, legacy, "dev-lead") is None
