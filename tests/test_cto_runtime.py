from types import SimpleNamespace

import pytest

from lib import cto, storage
from lib import cto_runtime as runtime
from lib.handoffs import (
    cmd_handoff_approve,
    cmd_handoff_claim,
    cmd_handoff_complete,
    cmd_handoff_request_changes,
    cmd_handoff_rework,
)
from tests.test_cto import orch_state, contract, policy, setup


def task(tmp_path):
    setup(tmp_path)
    return cto.prepare(contract(tmp_path), policy())["handoff"]


class ClaimedSuccess:
    def __init__(self, artifacts=None):
        self.artifacts = artifacts if artifacts is not None else ["fixture.txt"]
        self.calls = 0

    def execute(self, order, attempt_id):
        self.calls += 1
        return {
            "status": "success",
            "exit_code": 0,
            "attempt_id": attempt_id,
            "artifacts": self.artifacts,
            "summary": "Claims complete",
        }


def test_disabled_is_default_and_has_no_mutation(orch_state, tmp_path):
    h = task(tmp_path)
    before = storage.read_state(storage.handoff_path(h))
    with pytest.raises(ValueError, match="disabled"):
        runtime.execute(h)
    assert storage.read_state(storage.handoff_path(h)) == before
    with pytest.raises(ValueError, match="Unsupported"):
        runtime.adapter_from_config({"kind": "claude", "enabled": True})


@pytest.mark.parametrize(
    "content,artifacts",
    [(None, ["fixture.txt"]), ("wrong", ["fixture.txt"]), ("expected content", [])],
)
def test_fake_completion_or_missing_evidence_cannot_verify(
    orch_state, tmp_path, content, artifacts
):
    h = task(tmp_path)
    if content is not None:
        (tmp_path / "fixture.txt").write_text(content)
    runtime.execute(h, ClaimedSuccess(artifacts))
    with pytest.raises(ValueError):
        runtime.verify(h, "reviewer-a")
    assert storage.read_state(storage.handoff_path(h))["handoff"]["status"] == "claimed"
    with pytest.raises(SystemExit):
        cmd_handoff_approve(
            SimpleNamespace(handoff_id=h, by="reviewer-a", note="claims are insufficient")
        )


def test_direct_forged_completion_without_runtime_is_denied(orch_state, tmp_path):
    h = task(tmp_path)
    cmd_handoff_claim(SimpleNamespace(handoff_id=h, by="worker-a"))
    cmd_handoff_complete(
        SimpleNamespace(
            handoff_id=h,
            by="worker-a",
            summary="Done allegedly",
            files=[],
            verifications=[],
            risks=[],
            validation_covers=["1:tests passed"],
            task_criterion_covers=["1:claim"],
        )
    )
    with pytest.raises(SystemExit):
        cmd_handoff_approve(
            SimpleNamespace(handoff_id=h, by="reviewer-a", note="Reject forged evidence")
        )
    assert not runtime.report(h)["accepted"]


def test_failed_worker_is_recorded_and_never_automatically_retried(orch_state, tmp_path):
    h = task(tmp_path)

    class Failed:
        calls = 0

        def execute(self, order, attempt_id):
            self.calls += 1
            raise RuntimeError("offline worker crashed")

    worker = Failed()
    assert runtime.execute(h, worker)["state"] == "failed"
    assert runtime.execute(h, worker)["status"] == "existing"
    assert worker.calls == 1
    assert runtime.report(h)["needs_decision"]
    with pytest.raises(ValueError):
        runtime.verify(h, "reviewer-a")


def test_nonzero_exit_is_failure(orch_state, tmp_path):
    h = task(tmp_path)

    class Failed:
        def execute(self, order, attempt_id):
            return {"status": "success", "exit_code": 1, "attempt_id": attempt_id, "artifacts": []}

    assert runtime.execute(h, Failed())["state"] == "failed"


def test_resume_after_uncertain_start_does_not_invoke_worker(orch_state, tmp_path):
    h = task(tmp_path)
    state = storage.read_state(storage.handoff_path(h))
    state["execution"]["cto"]["runtime"] = {"state": "started", "attempt_id": "uncertain"}
    storage.write_state(storage.handoff_path(h), state)
    worker = ClaimedSuccess()
    assert runtime.execute(h, worker)["status"] == "existing"
    assert worker.calls == 0 and runtime.report(h)["needs_decision"]


def test_returned_result_resume_is_idempotent(orch_state, tmp_path):
    h = task(tmp_path)
    worker = ClaimedSuccess()
    runtime.execute(h, worker)
    runtime.execute(h, worker)
    assert worker.calls == 1
    assert runtime.report(h)["dispatches"] == 1


def test_artifact_mutation_after_verify_blocks_acceptance(orch_state, tmp_path):
    h = task(tmp_path)
    runtime.execute(h, runtime.OfflineFixtureAdapter({"fixture.txt": "expected content"}))
    runtime.verify(h, "reviewer-a")
    (tmp_path / "fixture.txt").write_text("expected content changed after inspection")
    with pytest.raises(SystemExit):
        cmd_handoff_approve(SimpleNamespace(handoff_id=h, by="reviewer-a", note="Must reverify"))
    assert not runtime.report(h)["evidence_current"]


def test_reviewer_refusal_rework_and_final_report(orch_state, tmp_path):
    h = task(tmp_path)
    runtime.execute(h, runtime.OfflineFixtureAdapter({"fixture.txt": "expected content"}))
    runtime.verify(h, "reviewer-a")
    cmd_handoff_request_changes(
        SimpleNamespace(
            handoff_id=h,
            by="reviewer-a",
            note="Add revised artifact",
            must_address=["Revised fixture required"],
        )
    )
    assert not runtime.report(h)["accepted"]
    cmd_handoff_rework(SimpleNamespace(handoff_id=h, by="reviewer-a", to=None))
    child = runtime.report(h)["rework_children"][0]
    state = storage.read_state(storage.handoff_path(child))
    assert not state["execution"]["cto"].get("runtime")
    runtime.set_checks(
        child,
        "reviewer-a",
        [
            {
                "path": "revised.txt",
                "contains": "expected content revised",
                "criterion": 1,
                "validation": 1,
                "must_address": 1,
            }
        ],
    )
    runtime.execute(
        child, runtime.OfflineFixtureAdapter({"revised.txt": "expected content revised"})
    )
    runtime.verify(child, "reviewer-a")
    cmd_handoff_approve(
        SimpleNamespace(handoff_id=child, by="reviewer-a", note="Revised fixture inspected")
    )
    report = runtime.report(child)
    assert report["accepted"] and report["rework_depth"] == 1 and report["dispatches"] == 2


def test_budget_exhaustion_precedes_adapter(orch_state, tmp_path):
    h = task(tmp_path)
    state = storage.read_state(storage.handoff_path(h))
    state["execution"]["cto"]["dispatches"] = 2
    storage.write_state(storage.handoff_path(h), state)
    worker = ClaimedSuccess()
    with pytest.raises(ValueError, match="budget exhausted"):
        runtime.execute(h, worker)
    assert worker.calls == 0


def test_paths_and_check_coverage_fail_closed(orch_state, tmp_path):
    h = task(tmp_path)
    with pytest.raises(ValueError):
        runtime.set_checks(
            h,
            "reviewer-a",
            [{"path": "../escape", "contains": "x", "criterion": 1, "validation": 1}],
        )
    with pytest.raises(ValueError, match="Missing evidence checks; validation: 1") as missing:
        runtime.set_checks(
            h, "reviewer-a", [{"path": "fixture.txt", "contains": "x", "criterion": 1}]
        )
    assert missing.value.diagnostics["missing_requirements"]["validation"][0]["index"] == 1
    (tmp_path / "fixture.txt").symlink_to(tmp_path / "outside")
    runtime.execute(h, ClaimedSuccess())
    with pytest.raises(ValueError, match="symlink"):
        runtime.verify(h, "reviewer-a")


def test_reference_dispatch_cannot_duplicate_adapter_invocation(
    orch_state, tmp_path, monkeypatch, capsys
):
    from lib import dispatch

    h = task(tmp_path)
    runtime.execute(h, ClaimedSuccess())
    monkeypatch.setattr(dispatch, "_scan_sessions", lambda: ([], []))
    dispatch.cmd_handoff_dispatch_plan(SimpleNamespace(handoff_id=h))
    assert "adapter invocation already exists" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        dispatch.cmd_handoff_dispatch(SimpleNamespace(handoff_id=h))
