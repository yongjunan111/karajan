"""Actual failure-shaped regression inputs; authored offline decisions only."""

import copy
import json
import pickle
from pathlib import Path
import pytest
from lib import host_protocol as host, storage
from lib.validators import validate_slug, SlugValidationError, _SLUG_RE
from tests.test_hierarchy import setup
from tests.test_revision1_core_smoke import orch_state
from tests.test_host_protocol import AuthoredMockModel


def planning(tmp_path):
    _, policy = setup(tmp_path)
    goal = json.loads((Path(__file__).parent / "fixtures/model-shaped-plan.json").read_text())[
        "goal"
    ]
    goal["cwd"] = str(tmp_path)
    host.prepare(
        dict(request_id="demo", message="Implement supplied articles task", cwd=str(tmp_path)),
        policy,
        "dot",
    )
    return goal


def test_model_contract_exposes_native_hard_conditions(orch_state, tmp_path):
    planning(tmp_path)
    contract = host.contract("demo", "dot")
    rules = "\n".join(contract["rules"])
    assert _SLUG_RE.pattern in rules
    assert "1-64 chars" in rules and "my-interface" in rules
    assert "select_articles" not in rules
    assert "every 1-based goal acceptance_criteria" in rules
    assert "Multiple checks for one criterion are allowed" in rules
    assert "owned by its referenced team" in rules and "depends_on" in rules
    assert (
        _SLUG_RE.pattern
        in host.GOAL_SCHEMA["properties"]["interfaces"]["items"]["properties"]["name"][
            "description"
        ]
    )


def test_compound_defects_can_be_corrected_with_meaningful_feedback(orch_state, tmp_path):
    goal = planning(tmp_path)
    goal["interfaces"][0]["name"] = "select_articles"
    goal["integration_checks"] = goal["integration_checks"][:-1]
    first = AuthoredMockModel("prepare", {"goal": goal})
    turn = host.step("demo", "first", "dot", adapter=first)
    assert turn["state"] == "rejected"
    assert turn["rejection"]["missing_goal_criteria"] == [9]
    assert turn["rejection"]["field_path"] == "decision.arguments.goal.integration_checks"
    assert "missing criterion indices: 9" in turn["error"]
    assert host._read("demo")["root_room"] is None
    assert Path(storage.room_state_path("goal-demo")).is_file()
    feedback = host.contract("demo", "dot")["recent_rejections"][-1]
    assert feedback["requested_change"].startswith("Add an integration check")
    goal["integration_checks"].append(
        dict(criterion=9, team="design", path="cli.py", contains="--json-output")
    )
    second = AuthoredMockModel("prepare", {"goal": goal})
    turn = host.step("demo", "second", "dot", adapter=second)
    assert turn["state"] == "rejected"
    assert "select_articles" in turn["error"] and "1-64 chars" in turn["error"]
    assert turn["error"] != "1"
    assert turn["rejection"]["field_path"] == "decision.arguments.goal.interfaces[0].name"
    feedback = host.contract("demo", "dot")["recent_rejections"][-1]
    assert feedback["pattern"] == _SLUG_RE.pattern
    assert feedback["message"] == turn["error"]
    assert host._read("demo")["root_room"] is None
    assert host.step("demo", "second", "dot", adapter=second)["status"] == "existing"
    assert second.calls == 1
    goal["interfaces"][0]["name"] = "select-articles"
    goal["integration_checks"].append(copy.deepcopy(goal["integration_checks"][0]))
    turn = host.step("demo", "third", "dot", adapter=AuthoredMockModel("prepare", {"goal": goal}))
    assert turn["state"] == "applied", turn
    assert host._read("demo")["root_room"] == "goal-demo"


def test_valid_model_shaped_plan_reaches_native_prepare(orch_state, tmp_path):
    goal = planning(tmp_path)
    assert (
        host.step("demo", "valid", "dot", adapter=AuthoredMockModel("prepare", {"goal": goal}))[
            "state"
        ]
        == "applied"
    )


@pytest.mark.parametrize(
    "value",
    ["", "select_articles", "UPPER", "-start", "end-", "a" * 65, "a", "a" * 64, "a-b", "a\n"],
)
def test_slug_acceptance_and_cli_exit_contract_unchanged(value, capsys):
    accepted = bool(_SLUG_RE.match(value))
    if accepted:
        assert validate_slug(value, "interface name") is None
    else:
        with pytest.raises(SystemExit) as caught:
            validate_slug(value, "interface name", field_path="interfaces[0].name")
        assert isinstance(caught.value, SlugValidationError)
        assert caught.value.code == 1
        assert caught.value.diagnostics["field_path"] == "interfaces[0].name"
        assert capsys.readouterr().err == "Error: " + str(caught.value) + "\n"


def test_neighbor_scoped_argument_diagnostics(orch_state, tmp_path):
    goal = planning(tmp_path)
    host.step("demo", "valid", "dot", adapter=AuthoredMockModel("prepare", {"goal": goal}))
    invalid = AuthoredMockModel("lead-cycle", {"team": "bad_team"})
    rejected = host.step("demo", "bad-team", "dot", adapter=invalid)
    assert rejected["state"] == "rejected"
    assert rejected["rejection"]["field_path"] == "decision.arguments.team"
    assert "bad_team" in rejected["error"] and rejected["error"] != "1"


def test_slug_exception_copy_and_pickle_retain_cli_and_diagnostics():
    error = SlugValidationError("bad_name", "interface name", "interfaces[0].name")
    for restored in [copy.deepcopy(error), pickle.loads(pickle.dumps(error))]:
        assert restored.code == 1 and str(restored) == str(error)
        assert restored.diagnostics == error.diagnostics


def test_reallocation_diagnostics_match_proposal_schema(orch_state, tmp_path):
    goal = planning(tmp_path)
    turn = host.step("demo", "valid", "dot", adapter=AuthoredMockModel("prepare", {"goal": goal}))
    turn["public_proposal"]["action"] = "reallocate"
    error = SlugValidationError("bad_name", "interface name", "interfaces[0].name")
    rejection = host._rejection("demo", turn, error)
    assert rejection["field_path"] == "decision.arguments.proposal.interfaces[0].name"
    assert "interfaces" in host.REALLOCATION_SCHEMA["properties"]
