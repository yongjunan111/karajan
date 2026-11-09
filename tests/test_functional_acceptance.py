"""Offline functional acceptance guards; authored fixtures, no provider calls."""

import copy
import pytest
from lib import hierarchy as org, host_protocol as host
from lib.cto_runtime import validate_checks
from tests.test_revision1_core_smoke import orch_state
from tests.test_hierarchy import EditFixture, spec, review_member_fixture
from tests.test_host_protocol import initial, turn


def test_coverage_rejection_identifies_all_missing_requirements():
    checks = [dict(path="result.txt", contains="done", criterion=1, validation=1)]
    with pytest.raises(ValueError) as failure:
        validate_checks(checks, ["alpha", "beta", "gamma", "delta"], ["first", "second"])
    message = str(failure.value)
    for expected in ("2 (beta)", "3 (gamma)", "4 (delta)", "2 (second)"):
        assert expected in message
    with pytest.raises(ValueError, match="out of range"):
        validate_checks([{**checks[0], "criterion": 5}], ["alpha"], ["first"])


def test_selected_action_schema_error_preserves_exact_required_field():
    bad = {
        "attempt_id": "test",
        "action": "delegate",
        "arguments": {},
        "note": "Authored schema test",
    }
    with pytest.raises(ValueError) as failure:
        host.validate_schema(bad, host.output_schema("lead"))
    assert "tasks" in str(failure.value) and "arguments" in str(failure.value)
    assert "handoff" not in str(failure.value)


def test_worker_report_and_same_scope_rejection_reach_lead_input(orch_state, tmp_path):
    initial(tmp_path)
    bad = spec("dev", "bad")
    bad["acceptance_criteria"] = ["first", "missing second"]
    from tests.test_host_protocol import AuthoredMockModel

    rejected = host.step(
        "demo",
        "bad-coverage",
        "dev-lead",
        "dev",
        adapter=AuthoredMockModel("delegate", {"tasks": [bad]}),
    )
    assert rejected["state"] == "rejected" and "2 (missing second)" in rejected["error"]
    lead = host.contract("demo", "dev-lead", "dev")
    assert lead["recent_rejections"][-1]["error"] == rejected["error"]
    assert host.contract("demo", "design-lead", "design")["recent_rejections"] == []
    turn("good-delegate", "dev-lead", "delegate", {"tasks": [spec("dev")]}, "dev")
    hid = org._root("goal-demo")[1]["teams"]["dev"]["children"][0]

    class ReportingFixture(EditFixture):
        def execute(self, order, attempt_id):
            result = super().execute(order, attempt_id)
            result.update(
                summary="Observed interface=v2 in fixture",
                tests=[
                    {
                        "command": "fixture assert interface=v2",
                        "exit_code": 0,
                        "output_summary": "Authored check passed",
                    }
                ],
                risks=["Authored fixture, not provider quality"],
            )
            return result

    org.execute_member(hid, "dev-lead", ReportingFixture({"dev.txt": "interface=v2"}))
    protocol = host.contract("demo", "dev-lead", "dev")
    collected = org._read(hid)["execution"]["cto"]["runtime"]["result"]
    report = protocol["observed_artifacts"][0]["worker_report"]
    for key in ("summary", "tests", "risks", "attempt_id", "status", "exit_code", "artifacts"):
        assert report[key] == collected[key]
    from lib.cli_worker import RESULT_SCHEMA

    host.validate_schema(report["tests"], RESULT_SCHEMA["properties"]["tests"])


@pytest.mark.parametrize("outcome", ["exception", "blocked", "failed"])
def test_failed_worker_report_keeps_both_contracts_usable_without_reexecution(
    orch_state, tmp_path, outcome
):
    initial(tmp_path)
    turn("failure-plan", "dev-lead", "delegate", {"tasks": [spec("dev")]}, "dev")
    hid = org._root("goal-demo")[1]["teams"]["dev"]["children"][0]

    class Failure:
        calls = 0

        def execute(self, order, attempt_id):
            self.calls += 1
            if outcome == "exception":
                raise RuntimeError("Authored worker exception")
            return dict(
                status=outcome,
                exit_code=2,
                attempt_id=attempt_id,
                artifacts=[],
                summary="Authored " + outcome + " outcome",
                tests=[],
                risks=["Work incomplete"],
            )

    worker = Failure()
    result = org.execute_member(hid, "dev-lead", worker)
    assert result["state"] == "failed"
    before = org._root("goal-demo")[1]["dispatches"]
    assert org.execute_member(hid, "dev-lead", worker)["status"] == "existing"
    assert worker.calls == 1 and org._root("goal-demo")[1]["dispatches"] == before
    lead = host.contract("demo", "dev-lead", "dev")
    cto = host.contract("demo", "dot")
    assert lead["contract_token"] and cto["contract_token"]
    observation = lead["observed_artifacts"][0]
    assert (
        observation["runtime_state"] == "failed" and observation["worker_error"] == result["error"]
    )
    assert observation["worker_report"]["status"] == (None if outcome == "exception" else outcome)
    if outcome == "exception":
        assert "RuntimeError: Authored worker exception" in observation["worker_error"]
    assert cto["observed_artifacts"][0]["worker_report"] == observation["worker_report"]
    turn(
        "failure-review",
        "dev-lead",
        "review",
        {"handoff": hid, "accept": False},
        "dev",
        note="Observed failure requires correction",
    )
    assert worker.calls == 1 and host.contract("demo", "dev-lead", "dev")["contract_token"]


def test_structured_coverage_rejection_preserves_task_field_proposal_and_room_evidence(
    orch_state, tmp_path
):
    import hashlib
    from pathlib import Path
    from tests.test_host_protocol import AuthoredMockModel

    initial(tmp_path)
    task = spec("dev", "missing")
    task["acceptance_criteria"] = ["first", "second missing"]
    model = AuthoredMockModel("delegate", {"tasks": [task]})
    rejected = host.step("demo", "coverage-details", "dev-lead", "dev", adapter=model)
    assert rejected["state"] == "rejected"
    issue = rejected["rejection"]
    assert (
        issue["kind"] == "coverage" and issue["field_path"] == "arguments.tasks[0].evidence_checks"
    )
    assert issue["task_id"] == "missing" and issue["handoff_id"] == "goal-demo-dev-lead-missing"
    assert issue["missing_requirements"]["criterion"] == [
        {"index": 2, "requirement": "second missing"}
    ]
    assert issue["proposal"]["arguments"]["tasks"][0] == task
    assert (
        issue["proposal_sha256"]
        == hashlib.sha256(Path(issue["proposal_path"]).read_bytes()).hexdigest()
    )
    assert issue["contract_token"] == rejected["contract_token"] and issue["protocol_version"] == 1
    assert issue["parent_contract_sha256"] == org.digest(
        org.brief_team("goal-demo", "dev", "dev-lead")["contract"]
    )
    feedback = host.contract("demo", "dev-lead", "dev")["recent_rejections"][-1]
    for key in issue:
        assert feedback[key] == issue[key]
    assert host.contract("demo", "design-lead", "design")["recent_rejections"] == []
    event = next(
        e for e in org.report_goal("goal-demo")["events"] if e["kind"] == "host_proposal_rejected"
    )
    assert event["details"] == issue and "second missing" in event["reason"]
    for room in ("goal-demo", "goal-demo-dev"):
        assert issue["proposal_sha256"] in Path(org.storage.room_log_path(room)).read_text()
    assert (
        host.step("demo", "coverage-details", "dev-lead", "dev", adapter=model)["status"]
        == "existing"
        and model.calls == 1
    )


def test_rejected_schema_artifact_is_hash_bound_without_private_output_in_feedback(
    orch_state, tmp_path
):
    import json, hashlib
    from pathlib import Path
    from tests.test_host_protocol import AuthoredMockModel

    initial(tmp_path)
    model = AuthoredMockModel("review", {"handoff": "unknown", "accept": "yes"})
    rejected = host.step("demo", "typed-feedback", "dev-lead", "dev", adapter=model)
    issue = rejected["rejection"]
    assert issue["kind"] == "schema" and issue["field_path"] == "decision.arguments.accept"
    assert issue["proposal"]["arguments"]["accept"] == "yes" and issue["proposal_sha256"]

    class PrivateOutput:
        def execute(self, order, attempt):
            payload = dict(
                attempt_id=attempt,
                action="report",
                arguments={},
                note="Authored output",
                private_reasoning="MUST NEVER ENTER PUBLIC FEEDBACK",
            )
            (Path(order["cwd"]) / "decision.json").write_text(json.dumps(payload))
            return dict(
                status="success", exit_code=0, attempt_id=attempt, artifacts=["decision.json"]
            )

    private = host.step("demo", "private-feedback", "dot", adapter=PrivateOutput())
    assert private["state"] == "rejected"
    public = json.dumps(host.contract("demo", "dot")["recent_rejections"])
    assert "MUST NEVER ENTER PUBLIC FEEDBACK" not in public
    assert "private_reasoning" not in json.dumps(private["rejection"]["proposal"])
    assert (
        private["decision_sha256"]
        == hashlib.sha256(Path(private["decision_path"]).read_bytes()).hexdigest()
    )


def test_nested_lead_rejection_reaches_cto_result_and_current_context(orch_state, tmp_path):
    from tests.test_host_protocol import AuthoredMockModel

    initial(tmp_path)
    task = spec("dev", "nested-bad")
    task["validation"] = ["first", "second validation missing"]
    child = AuthoredMockModel("delegate", {"tasks": [task]})
    parent = AuthoredMockModel("lead-cycle", {"team": "dev"})
    result = host.step(
        "demo", "nested-rejection", "dot", adapter=parent, adapter_factory=lambda protocol: child
    )
    assert result["state"] == "applied" and result["result"]["status"] == "stopped"
    nested = result["result"]["turns"][0]
    assert nested["state"] == "rejected" and nested["rejection"]["task_id"] == "nested-bad"
    assert "second validation missing" in nested["error"]
    events = host.contract("demo", "dot")["context"]["events"]
    assert (
        next(e for e in events if e["kind"] == "host_proposal_rejected")["details"]
        == nested["rejection"]
    )
    assert parent.calls == child.calls == 1


def test_malformed_decision_retains_exact_artifact_hash_without_retry(orch_state, tmp_path):
    import hashlib
    from pathlib import Path

    initial(tmp_path)

    class Malformed:
        calls = 0

        def execute(self, order, attempt):
            self.calls += 1
            (Path(order["cwd"]) / "decision.json").write_text("{")
            return dict(
                status="success", exit_code=0, attempt_id=attempt, artifacts=["decision.json"]
            )

    model = Malformed()
    rejected = host.step("demo", "malformed", "dev-lead", "dev", adapter=model)
    assert rejected["state"] == "rejected"
    issue = rejected["rejection"]
    assert issue["kind"] == "decision_json" and issue["field_path"] == "decision.json"
    assert issue["proposal"] is None
    assert (
        issue["proposal_sha256"]
        == hashlib.sha256(Path(issue["proposal_path"]).read_bytes()).hexdigest()
    )
    assert (
        host.contract("demo", "dev-lead", "dev")["recent_rejections"][-1]["proposal_sha256"]
        == issue["proposal_sha256"]
    )
    assert (
        host.step("demo", "malformed", "dev-lead", "dev", adapter=model)["status"] == "existing"
        and model.calls == 1
    )


@pytest.mark.parametrize("extra", ["design.txt", "undeclared.txt", "../outside"])
def test_entire_returned_artifact_list_stays_inside_reviewed_member_ownership(
    orch_state, tmp_path, extra
):
    initial(tmp_path)
    turn("returned-files-plan", "dev-lead", "delegate", {"tasks": [spec("dev")]}, "dev")
    hid = org._root("goal-demo")[1]["teams"]["dev"]["children"][0]
    (tmp_path / "design.txt").write_text("Other team fixture file; not this member output")

    class ExtraArtifact(EditFixture):
        calls = 0

        def execute(self, order, attempt_id):
            self.calls += 1
            result = super().execute(order, attempt_id)
            result["artifacts"].append(extra)
            return result

    worker = ExtraArtifact({"dev.txt": "interface=v2"})
    org.execute_member(hid, "dev-lead", worker)
    with pytest.raises(ValueError, match="outside approved member ownership"):
        review_member_fixture(hid, "dev-lead", True, "Required dev assertion alone is insufficient")
    assert org._read(hid)["handoff"]["status"] == "claimed"
    assert not org._read(hid).get("internal_review")
    assert worker.calls == 1 and (tmp_path / "design.txt").read_text().startswith("Other team")
    assert host.contract("demo", "dev-lead", "dev")["contract_token"]


def test_legitimate_returned_artifact_remains_acceptable(orch_state, tmp_path):
    initial(tmp_path)
    turn("legitimate-files-plan", "dev-lead", "delegate", {"tasks": [spec("dev")]}, "dev")
    hid = org._root("goal-demo")[1]["teams"]["dev"]["children"][0]
    org.execute_member(hid, "dev-lead", EditFixture({"dev.txt": "interface=v2"}))
    assert (
        review_member_fixture(hid, "dev-lead", True, "Only assigned actual dev artifact returned")[
            "outcome"
        ]
        == "accepted"
    )
    assert org._member_proof(org._read(hid))["records"][0]["path"] == "dev.txt"
