"""Native planning Room failure records and artifact-failure recovery boundaries."""

import copy
from pathlib import Path
import pytest
from lib import hierarchy as org, storage, host_protocol as host
from tests.test_revision1_core_smoke import orch_state
from tests.test_hierarchy import (
    setup,
    allocation_receipt,
    spec,
    EditFixture,
    review_member_fixture,
    authored_member_inspection,
    submit_team_fixture,
)
from tests.test_host_protocol import AuthoredMockModel, initial


def prepared(tmp):
    request, policy = setup(tmp)
    seed = dict(request_id="demo", message="Plan compatible API and design", cwd=str(tmp))
    result = host.prepare(seed, policy, "dot")
    return request, policy, seed, result


def planning_events():
    room = storage.read_state(storage.room_state_path("goal-demo"))
    return room["context"].get("organization", room["context"]["preplanning"])["events"]


def test_native_room_precedes_plan_and_valid_plan_preserves_invalid_plan_events(
    orch_state, tmp_path
):
    request, policy, seed, result = prepared(tmp_path)
    rid = result["room"]
    assert rid == "goal-demo"
    state = host._read("demo")
    assert state["root_room"] is None and state["trajectory_room"] == rid
    room = storage.read_state(storage.room_state_path(rid))
    created = room["room"]["created_at"]
    assert room["room"]["id"] == rid and room["context"]["execution_cwd"] == str(tmp_path)
    assert "Created room" in Path(storage.room_log_path(rid)).read_text()
    bad = copy.deepcopy(request)
    bad["teams"] = []
    model = AuthoredMockModel("prepare", {"goal": bad})
    rejected = host.step("demo", "invalid-plan", "dot", adapter=model)
    assert rejected["state"] == "rejected" and model.calls == 1
    previous = copy.deepcopy(planning_events())
    prefix = Path(storage.room_log_path(rid)).read_text()
    assert [e["kind"] for e in previous] == [
        "host_request_prepared",
        "host_turn_started",
        "host_proposal_rejected",
    ]
    assert host.contract("demo", "dot")["context"]["events"] == previous
    assert rejected["rejection"]["proposal_sha256"] in prefix
    valid = AuthoredMockModel("prepare", {"goal": request})
    assert host.step("demo", "valid-plan", "dot", adapter=valid)["state"] == "applied"
    room = storage.read_state(storage.room_state_path(rid))
    assert (
        room["room"]["created_at"] == created
        and room["context"]["organization"]["events"][: len(previous)] == previous
    )
    assert Path(storage.room_log_path(rid)).read_text().startswith(prefix)
    assert (
        len({e["id"] for e in planning_events()}) == len(planning_events())
        and host._read("demo")["root_room"] == rid
    )


def test_preflight_failure_records_no_invocation_or_budget_and_explicit_fresh_plan(
    orch_state, tmp_path
):
    request, policy, seed, result = prepared(tmp_path)

    class Preflight:
        calls = 0
        checks = 0

        def preflight(self):
            self.checks += 1
            raise ValueError("Authored fixture preflight failure")

        def execute(self, *args):
            self.calls += 1
            raise AssertionError("Must not invoke after preflight failure")

    adapter = Preflight()
    with pytest.raises(ValueError, match="preflight failure"):
        host.step("demo", "preflight", "dot", adapter=adapter)
    assert host._read("demo")["dispatches"] == 0 and adapter.calls == 0 and adapter.checks == 1
    assert (
        planning_events()[-1]["kind"] == "host_preflight_failed"
        and not planning_events()[-1]["details"]["budget_consumed"]
    )
    assert (
        host.step("demo", "preflight", "dot", adapter=adapter)["turn"]["state"]
        == "preflight_failed"
        and adapter.checks == 1
    )
    assert (
        host.step(
            "demo", "fresh-plan", "dot", adapter=AuthoredMockModel("prepare", {"goal": request})
        )["state"]
        == "applied"
    )
    assert org._root("goal-demo")[1]["dispatches"] == 1


@pytest.mark.parametrize("failure", ["exception", "failed-result", "malformed-decision"])
def test_planning_adapter_failures_remain_in_original_native_room(orch_state, tmp_path, failure):
    request, policy, seed, result = prepared(tmp_path)

    class Failure:
        calls = 0

        def execute(self, order, attempt):
            self.calls += 1
            if failure == "exception":
                raise RuntimeError("Authored planning adapter failure")
            if failure == "failed-result":
                return dict(status="failed", exit_code=2, attempt_id=attempt, artifacts=[])
            (Path(order["cwd"]) / "decision.json").write_text("{")
            return dict(
                status="success", exit_code=0, attempt_id=attempt, artifacts=["decision.json"]
            )

    adapter = Failure()
    failed = host.step("demo", "failure", "dot", adapter=adapter)
    assert (
        failed["state"] == "rejected" and planning_events()[-1]["kind"] == "host_proposal_rejected"
    )
    assert host._read("demo")["root_room"] is None and host._read("demo")["dispatches"] == 1
    assert (
        host.step("demo", "failure", "dot", adapter=adapter)["turn"]["state"] == "rejected"
        and adapter.calls == 1
    )
    assert failed["attempt_id"] in Path(storage.room_log_path("goal-demo")).read_text()


def test_planning_interruption_and_inspected_stop_are_retained_without_automatic_retry(
    orch_state, tmp_path
):
    request, policy, seed, result = prepared(tmp_path)

    class Interrupted:
        calls = 0

        def execute(self, *args):
            self.calls += 1
            raise KeyboardInterrupt("Authored planning interruption")

    adapter = Interrupted()
    with pytest.raises(KeyboardInterrupt):
        host.step("demo", "interrupted", "dot", adapter=adapter)
    assert planning_events()[-1]["kind"] == "host_turn_interrupted"
    assert (
        host.step("demo", "interrupted", "dot", adapter=adapter)["turn"]["state"] == "started"
        and adapter.calls == 1
    )
    with pytest.raises(ValueError, match="Uncertain"):
        host.step("demo", "fresh-uncertain", "dot", adapter=adapter)
    assert host._read("demo")["dispatches"] == 1 and adapter.calls == 1
    assert (
        host.confirm_stopped("demo", "interrupted", "dot", "Inspected fixture invocation stopped")[
            "status"
        ]
        == "stopped"
    )
    assert planning_events()[-1]["kind"] == "host_turn_stop_confirmed"
    assert (
        host.step(
            "demo",
            "explicit-fresh-plan",
            "dot",
            adapter=AuthoredMockModel("prepare", {"goal": request}),
        )["state"]
        == "applied"
    )
    assert org._root("goal-demo")[1]["dispatches"] == 2 and adapter.calls == 1


def test_planning_escalation_records_public_reason_before_organization_exists(orch_state, tmp_path):
    request, policy, seed, result = prepared(tmp_path)
    result = host.step(
        "demo",
        "ask",
        "dot",
        adapter=AuthoredMockModel(
            "escalate", note="Need explicit user judgment for unresolved goal"
        ),
    )
    assert (
        result["result"]["status"] == "needs_user"
        and planning_events()[-1]["kind"] == "host_action_applied"
    )
    assert planning_events()[-1]["reason"] == "Need explicit user judgment for unresolved goal"


def test_foreign_native_room_is_preserved_and_reserved_room_cannot_be_adopted_directly(
    orch_state, tmp_path
):
    request, policy, seed, result = prepared(tmp_path)
    room = Path(storage.room_state_path("goal-demo"))
    log = Path(storage.room_log_path("goal-demo"))
    before = (room.read_bytes(), log.read_bytes())
    with pytest.raises(ValueError, match="planning reservation"):
        org.prepare_goal(request, policy, "dot")
    assert (room.read_bytes(), log.read_bytes()) == before
    second = dict(seed, request_id="foreign")
    org._room("goal-foreign", "Existing unrelated native Room", str(tmp_path))
    state = Path(storage.room_state_path("goal-foreign"))
    original = state.read_bytes()
    with pytest.raises(ValueError, match="already exists"):
        host.prepare(second, policy, "dot")
    assert state.read_bytes() == original and not Path(host._path("foreign")).exists()


@pytest.mark.parametrize("damage", ["unreadable", "changed"])
def test_unreadable_approved_artifact_remains_failed_observation_and_recovers_by_explicit_revision(
    orch_state, tmp_path, monkeypatch, damage
):
    initial(tmp_path)
    rid = "goal-demo"
    hid = org.delegate(rid, "dev", "dev-lead", [spec("dev")])["children"][0]
    org.execute_member(hid, "dev-lead", EditFixture({"dev.txt": "interface=v2"}))
    review_member_fixture(hid, "dev-lead", True, "Original actual output inspected")
    original = Path(storage.handoff_path(hid)).read_bytes()
    original_read = Path.read_bytes

    def unreadable(path):
        if path == tmp_path / "dev.txt":
            raise PermissionError("Authored fixture owned artifact unreadable")
        return original_read(path)

    if damage == "unreadable":
        monkeypatch.setattr(Path, "read_bytes", unreadable)
    else:
        (tmp_path / "dev.txt").write_text("interface=v9; changed after original approval")
    lead = host.contract("demo", "dev-lead", "dev")
    cto = host.contract("demo", "dot")
    if damage == "unreadable":
        assert (
            lead["observed_artifacts"][0]["observation"] == "unreadable"
            and lead["observed_artifacts"][0]["sha256"] is None
        )
    else:
        assert (
            lead["observed_artifacts"][0]["observation"] == "read"
            and "interface=v9" in lead["observed_artifacts"][0]["preview"]
        )
    assert not cto["goal_inspection_context"]["sources"]["integration"]["evidence"]["passed"]
    context = lead["team_inspection_context"]
    assert context["manifest"]["stale_member_errors"]
    with pytest.raises((ValueError, OSError)):
        org.submit_team(
            rid,
            "dev",
            "dev-lead",
            "Unreadable output cannot pass",
            authored_member_inspection(context),
        )
    note = "Regenerate or restore the owned interface and independently recheck it"
    negative = authored_member_inspection(context, False, note)
    model = AuthoredMockModel("revise-composition", {"inspection": negative}, note)
    assert (
        host.step("demo", "unreadable-revision", "dev-lead", "dev", adapter=model)["state"]
        == "applied"
    )
    assert Path(storage.handoff_path(hid)).read_bytes() == original
    monkeypatch.setattr(Path, "read_bytes", original_read)
    new = org.delegate(rid, "dev", "dev-lead", [spec("dev", "restored")])["children"][0]
    org.execute_member(new, "dev-lead", EditFixture({"dev.txt": "interface=v2"}))
    review_member_fixture(
        new,
        "dev-lead",
        True,
        "Fresh readable interface and requested correction independently checked",
    )
    assert (
        submit_team_fixture(
            rid, "dev", "dev-lead", "Current readable corrected composition inspected"
        )["status"]
        == "submitted"
    )
    assert Path(storage.handoff_path(hid)).read_bytes() == original


def test_started_member_is_protected_stop_without_retry_or_budget_reset(orch_state, tmp_path):
    initial(tmp_path)
    hid = org.delegate("goal-demo", "dev", "dev-lead", [spec("dev")])["children"][0]

    class Interrupted:
        calls = 0

        def execute(self, *args):
            self.calls += 1
            raise KeyboardInterrupt("Authored member interruption")

    worker = Interrupted()
    with pytest.raises(KeyboardInterrupt):
        org.execute_member(hid, "dev-lead", worker)
    before = org._root("goal-demo")[1]["dispatches"]
    context = host.contract("demo", "dev-lead", "dev")
    assert context["observed_artifacts"][0]["runtime_state"] == "started"
    assert (
        org.execute_member(hid, "dev-lead", worker)["runtime"]["state"] == "started"
        and worker.calls == 1
    )
    with pytest.raises(ValueError, match="uncertain"):
        review_member_fixture(hid, "dev-lead", False, "Cannot infer terminal outcome")
    assert org._root("goal-demo")[1]["dispatches"] == before
