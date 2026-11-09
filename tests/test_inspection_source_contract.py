"""Replay actual submission omission; fixture repairs here are offline author data only."""

import copy, json
from pathlib import Path
import pytest
from lib import host_protocol as host, inspections
from tests.test_host_protocol import initial, team_flow
from tests.test_revision1_core_smoke import orch_state


def actual():
    return json.loads(
        (Path(__file__).parent / "fixtures/submission-source-omission.json").read_text()
    )


def test_actual_submit_omission_remains_rejected_and_complete_sources_pass():
    data = actual()
    context = data["context"]
    receipt = data["receipt"]
    with pytest.raises(ValueError, match="actual artifact evidence"):
        inspections.validate_member(receipt, context, True)
    check = next(c for c in receipt["checks"] if c["requirement"] == "validation:3")
    required = context["requirement_sources"]["validation:3"]
    assert check["sources"] == ["artifact:summary.txt"]
    assert len(required) == 2 and any(k.startswith("member:") for k in required)
    # Test-author repair of the preserved receipt, never injected in a live run.
    check["sources"] = list(required)
    inspections.validate_member(receipt, context, True)


def test_current_source_contract_explains_all_required_references_without_judgment():
    context = actual()["context"]
    schema = copy.deepcopy(host.TEAM_INSPECTION_SCHEMA)
    rule = host.inspection_source_contract(context, schema)
    assert rule["required_sources"] == context["requirement_sources"]
    assert rule["allowed_sources"] == sorted(context["sources"])
    assert "format-only" in rule["rule"] and "copying keys is not review" in rule["rule"]
    assert "checks" not in rule and "observation" not in rule and "passed" not in rule
    item = schema["properties"]["checks"]["items"]["properties"]
    assert item["requirement"]["enum"] == [r["id"] for r in context["requirements"]]
    assert item["sources"]["items"]["enum"] == sorted(context["sources"])
    assert "reviewed member/team/report" in item["sources"]["description"]
    assert (
        "enum"
        not in host.TEAM_INSPECTION_SCHEMA["properties"]["checks"]["items"]["properties"][
            "sources"
        ]["items"]
    )


def test_bound_inspection_schema_rejects_unknown_source_key():
    data = actual()
    schema = copy.deepcopy(host.TEAM_INSPECTION_SCHEMA)
    host.inspection_source_contract(data["context"], schema)
    receipt = data["receipt"]
    receipt["checks"][0]["sources"] = ["invented-source"]
    with pytest.raises(ValueError, match="enum mismatch"):
        host.validate_schema(receipt, schema)


def test_normal_host_contract_binds_current_team_submission_schema(orch_state, tmp_path):
    initial(tmp_path)
    team_flow("dev", "dev", "interface=v2")
    protocol = host.contract("demo", "dev-lead", "dev")
    rule = protocol["inspection_source_contracts"]["team"]
    assert rule["context_sha256"] == protocol["team_inspection_context"]["context_sha256"]
    assert rule["required_sources"] == protocol["team_inspection_context"]["requirement_sources"]
    branch = next(
        b
        for b in protocol["output_schema"]["oneOf"]
        if b["properties"]["action"]["const"] == "submit"
    )
    refs = branch["properties"]["arguments"]["properties"]["inspection"]["properties"]["checks"][
        "items"
    ]["properties"]["sources"]
    assert refs["items"]["enum"] == rule["allowed_sources"]
    assert json.dumps(rule["required_sources"], sort_keys=True) in refs["description"]
    assert any("including format-only checks" in x for x in protocol["rules"])
