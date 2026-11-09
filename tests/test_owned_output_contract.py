"""Offline authored contracts and replayed failure; no real model calls."""

import copy
import json
from pathlib import Path
import pytest
from lib import hierarchy as org, host_protocol as host
from tests.test_host_protocol import initial as original_initial, AuthoredMockModel, child, turn
from tests.test_hierarchy import spec, EditFixture
from tests.test_revision1_core_smoke import orch_state
from lib.hierarchy_sequence import run_sequence, HierarchyStopped


def initial(tmp):
    from tests.test_hierarchy import setup, allocation_receipt

    r, p = setup(tmp)
    p["limits"]["max_dispatches"] = 60
    p["failure_policy"] = "strict"
    seed = dict(
        request_id="demo",
        message="Build compatible API and design; delegate details",
        cwd=str(tmp),
        constraints=["Preserve unrelated files"],
    )
    host.prepare(seed, p, "dot")
    model = AuthoredMockModel("prepare", {"goal": r})
    assert host.step("demo", "plan", "dot", adapter=model)["state"] == "applied"
    assert (
        host.step("demo", "plan", "dot", adapter=model)["status"] == "existing" and model.calls == 1
    )
    for tid in ("dev", "design"):
        turn(
            "allocation-" + tid,
            tid + "-lead",
            "allocation-review",
            {"receipt": allocation_receipt("goal-demo", tid)},
            tid,
            note="Authored fixture independent allocation check",
        )
    return r, p, model


def delegate_schema(protocol):
    branch = next(
        b
        for b in protocol["output_schema"]["oneOf"]
        if b["properties"]["action"]["const"] == "delegate"
    )
    return branch["properties"]["arguments"]["properties"]["tasks"]["items"]


def test_lead_contract_separates_readonly_inputs_from_owned_outputs(orch_state, tmp_path):
    initial(tmp_path)
    for team in ("dev", "design"):
        p = host.contract("demo", team + "-lead", team)
        owned = [team + ".txt"]
        rule = p["delegation_guidance"]["owned_output_contract"]
        assert (
            rule["allowed_paths"] == owned and "readonly inputs are not outputs" in rule["meaning"]
        )
        assert "never claim" in rule["readonly_inputs"] and "escalate" in rule["child_requirements"]
        assert (
            delegate_schema(p)["properties"]["evidence_checks"]["items"]["properties"]["path"][
                "enum"
            ]
            == owned
        )
    assert (
        "enum"
        not in host.MEMBER_SCHEMA["properties"]["evidence_checks"]["items"]["properties"]["path"]
    )
    assert org._root("goal-demo")[1]["dispatches"] == 3


def test_normal_delegation_retains_input_invariant_without_owning_input(orch_state, tmp_path):
    initial(tmp_path)
    input_file = tmp_path / "input.json"
    raw = b'{"source":"offline fixture input"}\n'
    input_file.write_bytes(raw)
    task = spec("dev")
    task["invariants"] = ["input.json remains byte-for-byte unchanged"]
    turn("valid-output", "dev-lead", "delegate", {"tasks": [task]}, "dev")
    member = org._read(child("dev", "one"))
    assert member["execution"]["hierarchy"]["owned_files"] == ["dev.txt"]
    assert member["task"]["invariants"] == task["invariants"]
    turn(
        "valid-execute",
        "dev-lead",
        "execute",
        {"handoff": child("dev", "one")},
        "dev",
        EditFixture({"dev.txt": "interface=v2"}),
    )
    assert input_file.read_bytes() == raw and (tmp_path / "dev.txt").read_text() == "interface=v2"
    context = org.member_review_context(child("dev", "one"), "dev-lead")
    assert set(context["sources"]) == {"worker-report", "artifact:dev.txt"}
    assert context["contract"]["invariants"] == task["invariants"]


def test_readonly_input_assertion_rejected_before_child_and_direct_core_still_guards(
    orch_state, tmp_path
):
    initial(tmp_path)
    (tmp_path / "input.json").write_bytes(b"private fixture input")
    before = (tmp_path / "input.json").read_bytes()
    task = spec("dev")
    task["validation"].append("Input unchanged")
    task["evidence_checks"].append(dict(path="input.json", contains="private", validation=2))
    model = AuthoredMockModel("delegate", {"tasks": [task]})
    result = host.step("demo", "bad-input-owner", "dev-lead", "dev", adapter=model)
    assert result["state"] == "rejected" and "enum mismatch" in result["error"]
    assert org._root("goal-demo")[1]["teams"]["dev"]["children"] == [] and model.calls == 1
    with pytest.raises(ValueError, match="outside reviewed team ownership"):
        org.delegate("goal-demo", "dev", "dev-lead", [task])
    assert (tmp_path / "input.json").read_bytes() == before
    assert org._root("goal-demo")[1]["teams"]["dev"]["owned_files"] == ["dev.txt"]


@pytest.mark.parametrize("failure", ["returned-failure", "exception", "timeout", "invalid-exit"])
def test_member_failure_stops_cycle_before_another_lead_or_cto(orch_state, tmp_path, failure):
    initial(tmp_path)
    models = []
    member_calls = []

    class FailedMember:
        def execute(self, order, attempt):
            member_calls.append(attempt)
            if failure == "exception":
                raise RuntimeError("Authored member error")
            if failure == "timeout":
                raise TimeoutError("Authored timeout; no real process")
            return dict(
                status="failed" if failure == "returned-failure" else "success",
                exit_code=1,
                attempt_id=attempt,
                artifacts=[],
            )

    def factory(protocol):
        actions = [
            ("delegate", {"tasks": [spec("dev")]}),
            ("execute", {"handoff": child("dev", "one")}),
        ]
        assert len(models) < 2, "A failed member must not cause another lead judgment"
        a, args = actions[len(models)]
        m = AuthoredMockModel(a, args)
        models.append(m)
        return m

    result = host.step(
        "demo",
        "failure-cycle",
        "dot",
        adapter=AuthoredMockModel("lead-cycle", {"team": "dev"}),
        adapter_factory=factory,
        member_adapter=FailedMember(),
    )
    assert result["state"] == "applied" and result["result"]["status"] == "stopped"
    observed = result["result"]["turns"][-1]
    assert (
        observed["action"] == "execute"
        and observed["member_execution"]["state"] == "failed"
        and observed["error"]
    )
    assert len(models) == 2 and len(member_calls) == 1
    next_calls = []
    with pytest.raises(HierarchyStopped):
        run_sequence(["next-cto"], lambda name: next_calls.append(name), lambda: host._read("demo"))
    assert next_calls == []


def replay():
    return json.loads(
        (Path(__file__).parent / "fixtures/hierarchy-nested-rejected.json").read_text()
    )


def test_actual_outer_applied_exit_zero_failure_stops_sequence_and_retains_original_error():
    actual = replay()
    calls = []
    state = {"status": "active", "turns": {}}

    def invoke(name):
        calls.append(name)
        state["turns"][name] = actual
        return 0  # Actual normal CLI returned zero for this outer applied action.

    with pytest.raises(HierarchyStopped, match="outside reviewed team ownership") as caught:
        run_sequence(["route-execution", "next-cto"], invoke, lambda: copy.deepcopy(state))
    assert calls == ["route-execution"]
    assert caught.value.evidence["state"] == "rejected"
    assert caught.value.evidence["error"] == actual["result"]["turns"][0]["error"]


@pytest.mark.parametrize(
    "state_name", ["rejected", "started", "applying", "budget_stopped", "error", "timeout"]
)
def test_uncertain_or_failed_nested_turn_never_invokes_next_cto(state_name):
    actual = replay()
    item = actual["result"]["turns"][0]
    item.update(state=state_name, error="authored " + state_name)
    state = {"status": "active", "turns": {}}
    calls = []

    def invoke(name):
        calls.append(name)
        state["turns"][name] = actual

    with pytest.raises(HierarchyStopped):
        run_sequence(["first", "forbidden"], invoke, lambda: copy.deepcopy(state))
    assert calls == ["first"]


@pytest.mark.parametrize("cycle_status", ["stopped", "cycle_limit", "escalate", "unknown"])
def test_nonterminal_cycle_never_invokes_next_cto(cycle_status):
    actual = replay()
    actual["result"] = {
        "status": cycle_status,
        "turns": [{"state": "applied", "action": "delegate", "error": None}],
    }
    state = {"status": "active", "turns": {}}
    calls = []

    def invoke(name):
        calls.append(name)
        state["turns"][name] = actual

    with pytest.raises(HierarchyStopped):
        run_sequence(["first", "forbidden"], invoke, lambda: copy.deepcopy(state))
    assert calls == ["first"]


def test_completed_allocation_and_submission_allow_normal_next_turns():
    state = {"status": "active", "turns": {}}
    calls = []

    def invoke(name):
        calls.append(name)
        action = {"allocation": "allocation-review", "execution": "submit"}.get(name)
        state["turns"][name] = {
            "state": "applied",
            "proposal": {"action": "lead-cycle" if action else "report"},
            "result": {
                "status": action,
                "turns": [{"state": "applied", "action": action, "error": None}],
            }
            if action
            else {},
        }

    assert (
        len(
            run_sequence(
                ["allocation", "execution", "report"], invoke, lambda: copy.deepcopy(state)
            )
        )
        == 3
    )
    assert calls == ["allocation", "execution", "report"]
