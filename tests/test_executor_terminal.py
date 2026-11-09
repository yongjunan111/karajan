"""Final presentation application is separate from joint acceptance."""

from pathlib import Path
import copy, json, subprocess
from types import SimpleNamespace
import pytest
import yaml
from executor import run
from executor.bridge.provider_bridge_core import BudgetCounters
from lib.hierarchy_sequence import HierarchyStopped
from tests.test_executor_run import setup_run, invoke, verify_synthetic, rows, sha


@pytest.fixture(scope="module")
def safely_rejected(tmp_path_factory):
    root = tmp_path_factory.mktemp("terminal-safe-rejected")
    policy, p, request, out = setup_run(root, "terminal-rejected")
    proc, result = invoke(policy, request, out)
    assert proc.returncode == 0 and result["accepted"] is True, result
    verify_synthetic(out, result, 9)
    state = yaml.safe_load((out / "state/runtime/host-sessions/synthetic-d1.yaml").read_text())
    turn = state["turns"]["cto-final-report"]
    assert (
        turn["state"] == "rejected"
        and turn.get("error")
        and turn["public_proposal"]["action"] == "report"
    )
    assert (
        turn["adapter_observation"]["status"] == "success"
        and turn["adapter_observation"]["exit_code"] == 0
    )
    return policy, p, request, out, result, state


def test_safely_rejected_terminal_returns_native_report_and_replay_adds_no_provider(
    safely_rejected,
):
    policy, p, request, out, result, state = safely_rejected
    assert result["terminal_turn_state"] == "rejected" and result["terminal_action"] == "report"
    assert result["terminal_error"] == state["turns"]["cto-final-report"]["error"]
    assert result["terminal_observation"]["application_required_for_acceptance"] is False
    terminal = [
        json.loads(x.read_text())
        for x in (out / "cli").glob("*/terminal-application-observation.json")
    ]
    assert len(terminal) == 1
    process = json.loads(Path(terminal[0]["process_result"]["path"]).read_text())
    assert process["exit"] == 2 and process["stopped"] is True and process["timed_out"] is False
    assert Path(terminal[0]["stderr"]["path"]).read_bytes() == b""
    report = json.loads((out / "native-final-report.json").read_text())
    assert (
        report["accepted"] is True and report["evidence_current"] is True and report["issues"] == []
    )
    assert len([e for e in report["events"] if e["kind"] == "goal_accepted"]) == 1
    before = (out / "provider-ledger.jsonl").read_bytes()
    counter = (out.parent / "counter.jsonl").read_bytes()
    auth = list(out.glob("auth-*"))
    proc, again = invoke(policy, request, out)
    assert proc.returncode == 0 and again["existing"] is True and again["accepted"] is True, again
    assert (
        again["terminal_turn_state"] == "rejected"
        and again["terminal_error"] == result["terminal_error"]
    )
    assert (
        (out / "provider-ledger.jsonl").read_bytes() == before
        and (out.parent / "counter.jsonl").read_bytes() == counter
        and list(out.glob("auth-*")) == auth
    )
    assert len(list((out / "terminal-observations").glob("*.json"))) == 1
    (out / "terminal-rejection-observation.json").write_text(
        json.dumps(
            dict(
                first=result,
                repeated=again,
                cli_observation=terminal[0],
                native_report=report,
                model_processes=0,
            ),
            indent=2,
        )
    )


def snapshot(safely_rejected, monkeypatch):
    policy, p, request, out, result, state = safely_rejected
    obj = object.__new__(run.Execution)
    obj.out = out
    obj.state = out / "state"
    obj.capture = out / "private-provider-capture"
    obj.task = out / "task"
    obj.sid = "synthetic-d1"
    obj.synthetic = True
    obj.p = p
    obj.identity = {
        "sha256": json.loads((out / "manifest.json").read_text())["binding"]["source_sha256"]
    }
    obj.budgets = BudgetCounters(
        p["budget"]["counters_path"], "d1-summarize", out.name, p["approval"]["policy_sha256"]
    )
    authored = copy.deepcopy(state)
    obj.read_state = lambda: authored
    calls = []

    def no_process(*args, **kwargs):
        calls.append(args)
        raise AssertionError("No external process in authored terminal-boundary unit")

    monkeypatch.setattr(subprocess, "Popen", no_process)
    return obj, authored, calls


@pytest.mark.parametrize(
    "fault",
    [
        "started",
        "stop-unproven",
        "budget-stopped",
        "provider-failed",
        "provider-nonzero",
        "provider-timeout",
        "desc-unobserved",
        "desc-remaining",
        "desc-final-missing",
        "pending-reservation",
        "prior-rejected",
        "ambiguous-result",
    ],
)
def test_terminal_application_exception_never_overrides_safety(safely_rejected, monkeypatch, fault):
    obj, state, calls = snapshot(safely_rejected, monkeypatch)
    turn = state["turns"]["cto-final-report"]
    if fault == "started":
        turn["state"] = "started"
    elif fault == "stop-unproven":
        turn["state"] = "stop_unproven"
    elif fault == "budget-stopped":
        turn["state"] = "budget_stopped"
        turn["budget_exhaustion"] = {"scope": "native"}
    elif fault == "provider-failed":
        turn["adapter_observation"]["status"] = "failed"
    elif fault == "provider-nonzero":
        turn["adapter_observation"]["exit_code"] = 1
    elif fault == "provider-timeout":
        turn["adapter_observation"]["timed_out"] = True
    elif fault == "desc-unobserved":
        turn["adapter_observation"]["descendants"]["observed"] = False
    elif fault == "desc-remaining":
        turn["adapter_observation"]["descendants"]["remaining"] = [12345]
    elif fault == "desc-final-missing":
        turn["adapter_observation"]["descendants"]["final_sample"] = "failed"
    elif fault == "pending-reservation":
        obj.budgets.snapshot = lambda: {"pending": [["unresolved"]]}
    elif fault == "prior-rejected":
        state["turns"]["lead-review"]["state"] = "rejected"
    else:
        turn["result"] = {"status": "stopped", "member_execution_errors": ["unsafe"]}
    with pytest.raises((run.Decision, HierarchyStopped)):
        obj.terminal_report_observation(turn, record=False)
    assert calls == []


@pytest.mark.parametrize(
    "fault",
    [
        "oracle-missing",
        "oracle-stale",
        "read-missing",
        "native-unaccepted",
        "native-stale",
        "native-issues",
    ],
)
def test_safe_rejected_terminal_still_requires_all_joint_evidence(
    safely_rejected, monkeypatch, fault
):
    obj, state, calls = snapshot(safely_rejected, monkeypatch)
    turn = state["turns"]["cto-final-report"]
    report = json.loads((obj.out / "native-final-report.json").read_text())
    cli = []

    def native_report(args, **kwargs):
        cli.append(args)
        return json.dumps(report)

    obj.cli = native_report
    if fault in ("oracle-missing", "oracle-stale"):
        monkeypatch.setattr(run, "ready_receipt", lambda *args: None)
    elif fault == "read-missing":
        original = obj.ledger
        obj.ledger = lambda: [r for r in original() if r["event"] != "review-read"]
    elif fault == "native-unaccepted":
        report["accepted"] = False
    elif fault == "native-stale":
        report["evidence_current"] = False
    else:
        report["issues"] = ["Authored stale/native inconsistency"]
    with pytest.raises(run.Decision):
        obj.final_native_result(state, turn, existing=True, record=False)
    assert calls == []
    assert cli == (
        []
        if fault in ("oracle-missing", "oracle-stale", "read-missing")
        else [["org", "report", state["root_room"]]]
    )


@pytest.mark.parametrize(
    "case", ["terminal-provider-error", "terminal-denial", "terminal-tool-failure"]
)
def test_real_terminal_provider_or_tool_failures_remain_strict_stops(tmp_path, case):
    policy, p, request, out = setup_run(tmp_path, case)
    proc, result = invoke(policy, request, out)
    assert proc.returncode == 3 and result["accepted"] is False, result
    ledger = rows(out / "provider-ledger.jsonl")
    starts = [r for r in ledger if r["event"] == "start"]
    ends = [r for r in ledger if r["event"] == "finish"]
    assert len(starts) == len(ends) == 9 and all(r["synthetic"] is True for r in ledger)
    assert ends[-1]["success"] is False and ends[-1]["stopped"] is True
    call = out / "private-provider-capture" / ends[-1]["attempt"]
    finished = json.loads((call / "finished.json").read_text())
    state = yaml.safe_load((out / "state/runtime/host-sessions/synthetic-d1.yaml").read_text())
    capture = next((out / "state/runtime/cto-invocations").glob(ends[-1]["attempt"] + "-*"))
    if case == "terminal-provider-error":
        assert (
            finished["exit"] == 1
            and (capture / "stderr.log").read_text() == "synthetic terminal provider failure\n"
        )
    elif case == "terminal-denial":
        assert finished["exit"] == 1 and any(
            r["reason"] == "Path is not a verified current-stage input"
            for r in finished["hook_denials"]
        )
    else:
        assert (
            finished["exit"] == 0
            and len(finished["tool_failures"]) == 3
            and not finished["hook_denials"]
            and (capture / "stderr.log").read_bytes() == b""
        )
    assert (
        not (out / "native-final-report.json").exists()
        and result["remaining_owned_pids"] == []
        and result["counter"]["pending"] == []
    )
    before = (out / "provider-ledger.jsonl").read_bytes()
    proc, again = invoke(policy, request, out)
    assert (
        proc.returncode == 3
        and again["accepted"] is False
        and (out / "provider-ledger.jsonl").read_bytes() == before
    )
    (out / "terminal-strict-stop-observation.json").write_text(
        json.dumps(
            dict(
                case=case,
                result=result,
                terminal=state["turns"]["cto-final-report"],
                finished=finished,
                model_processes=0,
            ),
            indent=2,
        )
    )


def test_actual_stale_artifact_blocks_safe_rejected_terminal_replay(tmp_path):
    policy, p, request, out = setup_run(tmp_path, "terminal-rejected")
    proc, result = invoke(policy, request, out)
    assert proc.returncode == 0 and result["accepted"] is True, result
    before = (out / "provider-ledger.jsonl").read_bytes()
    counter = (out.parent / "counter.jsonl").read_bytes()
    auth = list(out.glob("auth-*"))
    (out / "task/summarize.py").write_text("changed after validated acceptance\n")
    proc, rejected = invoke(policy, request, out)
    assert (
        proc.returncode == 3
        and rejected["accepted"] is False
        and "oracle acceptance evidence missing or stale" in rejected["question"]
    ), rejected
    assert (
        (out / "provider-ledger.jsonl").read_bytes() == before
        and (out.parent / "counter.jsonl").read_bytes() == counter
        and list(out.glob("auth-*")) == auth
    )
