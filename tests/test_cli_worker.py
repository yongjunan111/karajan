import json
import signal
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from lib import cto, storage, cli_worker
from lib.cto_runtime import adapter_from_config, execute, verify, report
from lib.handoffs import cmd_handoff_approve
from tests.test_cto import orch_state, contract, policy, setup


def config(provider="codex"):
    result = {
        "kind": "cli",
        "enabled": True,
        "provider": provider,
        "timeout_seconds": 60,
        "binary": "/configured/" + provider,
        "model": "configured-model",
        "preflight_receipt": "/configured/receipt.json",
    }
    if provider == "claude":
        result["max_budget_usd"] = 1
    return result


@pytest.fixture(autouse=True)
def mock_metadata(monkeypatch):
    monkeypatch.setattr(
        "lib.cli_latest.require_latest", lambda *a: {"version": "mock", "test_only": True}
    )
    monkeypatch.setattr("lib.cli_preflight.inspect_cli", lambda *a: {"version": "mock"})
    monkeypatch.setattr(
        "lib.cli_preflight.verify_receipt",
        lambda *a: {"cli": {"version": "mock"}, "subscription_observation": "not performed"},
    )


def task(tmp_path):
    setup(tmp_path)
    return cto.prepare(contract(tmp_path), policy())["handoff"]


def fake_process(
    monkeypatch,
    *,
    provider="codex",
    exit_code=0,
    malformed=False,
    timed_out=False,
    wrong_attempt=False,
    failed_test=False,
    envelope_error=False,
    test_evidence=None,
):
    calls = []
    signals = []

    class Process:
        pid = 987654
        returncode = exit_code

        def __init__(self, command, **kwargs):
            self.command = command
            self.kwargs = kwargs
            self.communications = 0
            calls.append(self)

        def communicate(self, input=None, timeout=None):
            self.communications += 1
            if timed_out and self.communications == 1:
                raise subprocess.TimeoutExpired(self.command, timeout)
            if input:
                body = json.loads(input.split("\n", 1)[1])
                self.prompt = body
                payload = {
                    "attempt_id": "wrong" if wrong_attempt else body["attempt_id"],
                    "status": "success",
                    "summary": "mock worker wrote artifact",
                    "artifacts": ["fixture.txt"],
                    "tests": [
                        {
                            "command": "read assertion",
                            "exit_code": 1 if failed_test else 0,
                            "output_summary": "mock assertion output",
                        }
                    ],
                    "risks": [],
                }
                if test_evidence is not None:
                    payload["tests"] = test_evidence
                Path(self.kwargs["cwd"], "fixture.txt").write_text("expected content")
                text = "invalid json" if malformed else json.dumps(payload)
                if provider == "codex":
                    Path(self.command[self.command.index("--output-last-message") + 1]).write_text(
                        text
                    )
                    self.kwargs["stdout"].write('{"type":"thread.started"}\n')
                else:
                    self.kwargs["stdout"].write(
                        json.dumps(
                            {
                                "structured_output": payload,
                                "is_error": envelope_error,
                                "total_cost_usd": 0.01,
                            }
                        )
                        if not malformed
                        else text
                    )
            return None, None

    monkeypatch.setattr(cli_worker.subprocess, "Popen", Process)
    monkeypatch.setattr(cli_worker.os, "killpg", lambda pid, sig: signals.append((pid, sig)))
    return calls, signals


@pytest.mark.parametrize("provider", ["codex", "claude"])
def test_mock_cli_end_to_end(orch_state, tmp_path, monkeypatch, provider):
    h = task(tmp_path)
    calls, signals = fake_process(monkeypatch, provider=provider)
    adapter = adapter_from_config(config(provider), allow_live=True)
    result = execute(h, adapter)
    assert result["state"] == "returned" and result["result"]["exit_code"] == 0
    assert result["result"]["provider"] == provider
    assert Path(result["result"]["logs"]["stdout"]).exists()
    assert execute(h, adapter)["status"] == "existing" and len(calls) == 1
    proc = calls[0]
    assert (
        proc.kwargs["start_new_session"]
        and proc.prompt["work_order"]["task"]["acceptance_criteria"]
    )
    assert proc.kwargs.get("shell") is None
    assert not any("dangerously" in flag or "fallback" in flag for flag in proc.command)
    if provider == "codex":
        assert "--ignore-user-config" in proc.command and "--sandbox" in proc.command
    else:
        assert "--permission-prompts" in proc.command and "--max-budget-usd" in proc.command
        assert (
            "--bare" not in proc.command
        )  # Existing CLI login may be used; no new credentials configured.
    verify(h, "reviewer-a")
    cmd_handoff_approve(SimpleNamespace(handoff_id=h, by="reviewer-a", note="Inspected artifacts"))
    assert report(h)["accepted"]


def test_default_provider_and_opt_in(orch_state, tmp_path):
    h = task(tmp_path)
    before = storage.read_state(storage.handoff_path(h))
    with pytest.raises(ValueError, match="allow-live"):
        adapter_from_config({"kind": "cli", "enabled": True})
    with pytest.raises(ValueError, match="binary"):
        adapter_from_config({"kind": "cli", "enabled": True}, allow_live=True)
    adapter = adapter_from_config(config(), allow_live=True)
    assert adapter.provider == "codex"
    assert storage.read_state(storage.handoff_path(h)) == before
    for bad in [{"timeout_seconds": 0}, {"fallback": "claude"}, {"max_budget_usd": 1}]:
        with pytest.raises(ValueError):
            adapter_from_config({**config(), **bad}, allow_live=True)
    with pytest.raises(ValueError, match="max_budget_usd"):
        adapter_from_config({**config("claude"), "max_budget_usd": None}, allow_live=True)


@pytest.mark.parametrize(
    "options",
    [{"exit_code": 1}, {"malformed": True}, {"wrong_attempt": True}, {"failed_test": True}],
)
def test_mock_failure_has_no_fallback_or_retry(orch_state, tmp_path, monkeypatch, options):
    h = task(tmp_path)
    calls, _ = fake_process(monkeypatch, **options)
    adapter = adapter_from_config(config(), allow_live=True)
    assert execute(h, adapter)["state"] == "failed"
    assert execute(h, adapter)["status"] == "existing"
    assert len(calls) == 1
    with pytest.raises(ValueError):
        verify(h, "reviewer-a")


def test_timeout_stops_group_and_keeps_failure_evidence(orch_state, tmp_path, monkeypatch):
    h = task(tmp_path)
    calls, signals = fake_process(monkeypatch, timed_out=True)
    result = execute(h, adapter_from_config(config(), allow_live=True))
    assert result["state"] == "failed" and result["result"]["exit_code"] == 124
    assert signals == [(987654, signal.SIGTERM), (987654, signal.SIGKILL)]
    assert len(calls) == 1 and report(h)["needs_decision"]


def test_cli_start_failure_preserved(orch_state, tmp_path, monkeypatch):
    h = task(tmp_path)

    def fail(*args, **kwargs):
        raise FileNotFoundError("test CLI absent")

    monkeypatch.setattr(cli_worker.subprocess, "Popen", fail)
    result = execute(h, adapter_from_config(config(), allow_live=True))
    assert result["state"] == "failed" and result["result"]["exit_code"] == 127
    assert result["result"]["logs"]


@pytest.mark.parametrize(
    "tools,has_tests,expected_state",
    [
        (["Read", "Write"], True, "failed"),
        (["Read", "Write"], False, "returned"),
        (["Read", "Write", "Bash"], True, "returned"),
        ([], True, "returned"),
        (["Read", "Write", "Agent"], True, "returned"),
        (["Read", "Write", "Bash(python:*)"], True, "returned"),
    ],
    ids=[
        "read-write-tests",
        "read-write-empty",
        "bash-tests",
        "unrestricted-tests",
        "agent-tests",
        "bash-pattern-tests",
    ],
)
def test_worker_test_evidence_requires_execution_tool(
    orch_state, tmp_path, monkeypatch, tools, has_tests, expected_state
):
    evidence = (
        [
            {
                "command": "authored fixture assertion",
                "exit_code": 0,
                "output_summary": "synthetic successful assertion",
            }
        ]
        if has_tests
        else []
    )
    h = task(tmp_path)
    calls, _ = fake_process(monkeypatch, provider="claude", test_evidence=evidence)
    adapter = adapter_from_config({**config("claude"), "allowed_tools": tools}, allow_live=True)
    result = execute(h, adapter)
    assert result["state"] == expected_state
    assert result["result"]["tests"] == evidence and result["result"]["risks"] == []
    assert result["result"]["exit_code"] == 0
    assert len(calls) == 1 and calls[0].prompt["attempt_id"] == result["attempt_id"]
    if expected_state == "failed":
        assert result["result"]["status"] == "failed"
        assert (
            result["result"]["summary"] == "Worker reported test evidence without an execution tool"
        )
    else:
        assert result["result"]["status"] == "success"
    if tools:
        assert calls[0].command[calls[0].command.index("--allowedTools") + 1] == ",".join(tools)
    else:
        assert "--allowedTools" not in calls[0].command
    assert execute(h, adapter)["status"] == "existing" and len(calls) == 1
