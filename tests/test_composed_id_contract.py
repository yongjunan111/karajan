"""Offline authored boundary controls; never model assignment or quality evidence."""

import copy
import pickle
from pathlib import Path
import pytest
from lib import host_protocol as host, hierarchy as org, storage
from lib.validators import (
    child_slug_contract,
    compose_child_slug,
    ComposedSlugValidationError,
    _SLUG_RE,
)
from tests.test_revision1_core_smoke import orch_state
from tests.test_hierarchy import setup, spec, allocation_receipt, EditFixture
from tests.test_host_protocol import AuthoredMockModel, initial, team_flow, turn


@pytest.mark.parametrize("parent_length", [8, 59, 62])
def test_native_max_valid_and_one_too_long(parent_length):
    parent = "p" * parent_length
    contract = child_slug_contract(parent)
    budget = contract["maximum_child_id_length"]
    assert budget == 64 - parent_length - 1
    assert len(compose_child_slug(parent, "a" * budget, "member handoff")) == 64
    with pytest.raises(ComposedSlugValidationError) as caught:
        compose_child_slug(
            parent,
            "a" * (budget + 1),
            "member handoff",
            field_path="decision.arguments.tasks[0].id",
        )
    error = caught.value
    assert error.code == 1 and error.diagnostics["composed_id_length"] == 65
    assert error.diagnostics["maximum_child_id_length"] == budget
    assert error.diagnostics["field_path"] == "decision.arguments.tasks[0].id"
    assert "at most " + str(budget) + " chars" in str(error)
    for restored in [copy.deepcopy(error), pickle.loads(pickle.dumps(error))]:
        assert restored.diagnostics == error.diagnostics and str(restored) == str(error)


@pytest.mark.parametrize("child", ["UPPER", "under_score", "-start", "end-", "", "a\n"])
def test_composition_retains_native_slug_rules(child):
    with pytest.raises(SystemExit):
        compose_child_slug("parent", child, "member handoff")


def long_parent_setup(tmp):
    request, policy = setup(tmp)
    sid = "q" * 45
    request["request_id"] = sid
    policy["limits"]["max_dispatches"] = 60
    host.prepare(
        dict(request_id=sid, cwd=str(tmp), message="Authored ID boundary control"), policy, "dot"
    )
    assert (
        host.step(sid, "plan", "dot", adapter=AuthoredMockModel("prepare", {"goal": request}))[
            "state"
        ]
        == "applied"
    )
    for team in ("dev", "design"):
        receipt = allocation_receipt("goal-" + sid, team)
        assert (
            host.step(
                sid,
                "allocation-" + team,
                team + "-lead",
                team,
                adapter=AuthoredMockModel("allocation-review", {"receipt": receipt}),
            )["state"]
            == "applied"
        )
    return sid


def test_actual_contract_native_feedback_and_next_depth(orch_state, tmp_path):
    sid = long_parent_setup(tmp_path)
    contract = host.contract(sid, "dev-lead", "dev")
    ids = contract["delegation_guidance"]["child_id_contract"]
    assert len(ids["parent_handoff"]) == 59 and ids["maximum_child_id_length"] == 4
    branch = next(
        b
        for b in contract["output_schema"]["oneOf"]
        if b["properties"]["action"]["const"] == "delegate"
    )
    schema = branch["properties"]["arguments"]["properties"]["tasks"]["items"]["properties"]["id"]
    assert (
        schema["maxLength"] == 4
        and schema["minLength"] == 1
        and schema["pattern"] == _SLUG_RE.pattern
    )
    host.validate_schema("aaaa", schema)
    with pytest.raises(host.SchemaValidationError):
        host.validate_schema("aaaaa", schema)
    bad = host.step(
        sid,
        "too-long",
        "dev-lead",
        "dev",
        adapter=AuthoredMockModel("delegate", {"tasks": [spec("dev", "aaaaa")]}),
    )
    assert bad["state"] == "rejected" and bad["rejection"]["kind"] == "slug_composition"
    assert bad["rejection"]["field_path"] == "decision.arguments.tasks[0].id"
    assert bad["rejection"]["maximum_child_id_length"] == 4
    feedback = host.contract(sid, "dev-lead", "dev")["recent_rejections"][-1]
    assert feedback["composed_id_length"] == 65 and feedback["message"] == bad["error"]
    assert "Choose your own fresh slug" in feedback["requested_change"]
    assert org._root("goal-" + sid)[1]["teams"]["dev"]["children"] == []
    good = host.step(
        sid,
        "maximum-valid",
        "dev-lead",
        "dev",
        adapter=AuthoredMockModel("delegate", {"tasks": [spec("dev", "aaaa")]}),
    )
    assert good["state"] == "applied"
    original = ids["prefix"] + "aaaa"
    assert len(original) == 64

    class RecordingWorker(EditFixture):
        def execute(self, order, attempt):
            self.observed_handoff = order["handoff_id"]
            return super().execute(order, attempt)

    worker = RecordingWorker({"dev.txt": "broken"})
    executed = host.step(
        sid,
        "worker",
        "dev-lead",
        "dev",
        adapter=AuthoredMockModel("execute", {"handoff": original}),
        member_adapter=worker,
    )
    assert executed["state"] == "applied" and worker.observed_handoff == original
    rejected = host.step(
        sid,
        "reject",
        "dev-lead",
        "dev",
        adapter=AuthoredMockModel(
            "review",
            {"handoff": original, "accept": False},
            "Authored actual broken artifact control",
        ),
    )
    assert rejected["state"] == "applied"
    rework = host.step(
        sid,
        "rework",
        "dev-lead",
        "dev",
        adapter=AuthoredMockModel("delegate", {"tasks": [spec("dev", "bbbb", original)]}),
    )
    assert rework["state"] == "applied"
    successor = ids["prefix"] + "bbbb"
    child = storage.read_state(storage.handoff_path(successor))
    assert len(successor) == 64 and not successor.startswith(original + "-")
    assert child["rework"]["source_handoff"] == original
    assert child["execution"]["hierarchy"]["rework_depth"] == 1
    assert org._read(original)["rework_children"] == [successor]


def test_changed_team_rework_parent_recomputes_model_budget(orch_state, tmp_path):
    initial(tmp_path)
    team_flow("dev", "dev", "interface=v2")
    team_flow("design", "design", "interface=v1")
    previous = host.contract("demo", "design-lead", "design")["delegation_guidance"][
        "child_id_contract"
    ]
    turn(
        "refuse",
        "dot",
        "evaluate",
        {"rework_team": "design"},
        note="Authored actual mismatching interfaces",
    )
    turn("rework-team", "dot", "rework-team", {"team": "design"})
    current = host.contract("demo", "design-lead", "design")["delegation_guidance"][
        "child_id_contract"
    ]
    assert current["parent_handoff"] != previous["parent_handoff"]
    assert current["maximum_child_id_length"] == 64 - len(current["parent_handoff"]) - 1
    assert current["maximum_child_id_length"] < previous["maximum_child_id_length"]
    assert (
        len(
            compose_child_slug(
                current["parent_handoff"],
                "x" * current["maximum_child_id_length"],
                "member handoff",
            )
        )
        == 64
    )


def test_no_suffix_budget_exposes_impossible_schema_without_relaxing_limit():
    assert child_slug_contract("p" * 63)["maximum_child_id_length"] == 0
    with pytest.raises(ComposedSlugValidationError):
        compose_child_slug("p" * 63, "a", "member handoff")
