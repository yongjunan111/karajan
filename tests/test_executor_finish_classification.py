"""SYNTHETIC R-4: real bridge/hook/process lifecycle, copied fake CLI only."""

from pathlib import Path
import hashlib
import json
import os
import subprocess
import sys
import traceback

import pytest

pytestmark = pytest.mark.skipif(
    not os.path.exists("/usr/bin/sandbox-exec"),
    reason="macOS only: needs /usr/bin/sandbox-exec",
)

CANONICAL = Path(__file__).resolve().parents[1]
BRIDGE = CANONICAL / "executor/bridge"
FAKE_SOURCE = CANONICAL / "tests/fixtures/executor_fake_claude.py"


def loaded_modules():
    rows = []
    root = (CANONICAL / "executor").resolve()
    for name, module in list(sys.modules.items()):
        file = getattr(module, "__file__", None)
        if not file:
            continue
        path = Path(file).resolve()
        if path.is_relative_to(root) and path.suffix == ".py":
            rows.append(
                dict(
                    import_name=name,
                    path=str(path),
                    module=".".join(path.relative_to(root).with_suffix("").parts),
                    sha256=digest(path),
                )
            )
    return sorted(rows, key=lambda x: (x["module"], x["import_name"]))


HOOK_PROBE = r"""
from pathlib import Path
import sys,runpy,hashlib,json
hook=Path(sys.argv[1]);output=Path(sys.argv[4]);root=hook.resolve().parents[1]
sys.argv=sys.argv[1:4]
try:
    runpy.run_path(str(hook),run_name='__main__')
finally:
    rows=[]
    for name,module in list(sys.modules.items()):
        value=getattr(module,'__file__',None)
        if not value:continue
        path=Path(value).resolve()
        if path.is_relative_to(root) and path.suffix=='.py':
            rows.append(dict(import_name=name,path=str(path),module='.'.join(path.relative_to(root).with_suffix('').parts),sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
    rows.append(dict(import_name='__executed_script__',module='bridge.provider_hook',path=str(hook),sha256=hashlib.sha256(hook.read_bytes()).hexdigest(),observation='runpy entry executed, not a sys.modules cache claim'))
    output.write_text(json.dumps(rows,indent=2))
"""


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def save(path, value):
    Path(path).write_text(json.dumps(value, indent=2) + "\n")


def exercise(tmp_path, mode):
    argv = [sys.executable, "-I", "-B", str(Path(__file__).resolve()), mode, str(tmp_path)]
    result = subprocess.run(argv, capture_output=True, text=True)
    save(
        tmp_path / "driver-process.json",
        dict(argv=argv, exit=result.returncode, stdout=result.stdout, stderr=result.stderr),
    )
    assert result.returncode == 0, result.stderr
    facts = json.loads((tmp_path / "CASE-RESULT.json").read_text())
    assert not facts.get("driver_error"), facts
    # An OS/profile error can never satisfy one of the intentional negative cases.
    assert all(row["exit"] == 0 for row in facts["fake_processes"]), facts
    assert facts["fake_binary_sha256"] == digest(facts["fake_binary"]), facts
    assert facts["first_finished"]["stopped"] is True, facts
    assert facts["real_constructor"] and facts["real_hook_subprocesses"], facts
    assert facts["real_group_registry"] and facts["real_validator"], facts
    assert facts["operating_account_config_read"] is False
    assert facts["model_calls"] == 0
    assert facts["counter_snapshot"]["pending"] == []
    assert facts["counter_snapshot"]["total"] == len(facts["fake_processes"])
    assert facts["driver_loaded_modules"] and facts["hook_loaded_modules"]
    for child in facts["fake_processes"]:
        command = child["command"]
        assert command["executed"][0] == "/usr/bin/sandbox-exec"
        assert command["executed"][3] == facts["fake_binary"]
        assert command["profile_allowed_executable"] == facts["fake_binary"]
    return facts


def test_normal_read_write_allows_next_admission(tmp_path):
    facts = exercise(tmp_path, "normal")
    assert facts["first_finished"]["success"] is True
    assert facts["first_finished"]["tool_failures"] == []
    assert facts["first_finished"]["hook_denials"] == []
    assert facts["next_admission"] == "allowed"
    assert facts["ledger_rows"] == 5
    assert facts["validator"]["sessions"] == 2 and facts["validator"]["all_finished"]
    assert [x["event"] for x in facts["ledger"]] == [
        "start",
        "finish",
        "worker-artifact",
        "start",
        "finish",
    ]


def test_one_enoent_is_recorded_without_session_failure(tmp_path):
    facts = exercise(tmp_path, "enoent-one")
    assert facts["first_finished"]["success"] is True
    assert len(facts["first_finished"]["tool_failures"]) == 1
    assert facts["first_finished"]["hook_denials"] == []
    assert facts["ledger_rows"] == 3
    assert facts["ledger"][1]["tool_failures"] == 1
    assert facts["ledger"][1]["denials"] == 0
    assert facts["validator"]["sessions"] == 1


def test_custom_read_denial_has_hook_evidence_and_blocks_admission(tmp_path):
    facts = exercise(tmp_path, "custom-deny")
    assert facts["first_finished"]["success"] is False
    denials = facts["first_finished"]["hook_denials"]
    assert len(denials) == 1 and denials[0]["denied"] is True
    assert denials[0]["tool"] == "Read"
    assert denials[0]["reason"] == "Path is not a verified current-stage input"
    assert denials[0]["path"].endswith("undeclared-input.txt")
    assert facts["ledger_rows"] == 2 and facts["ledger"][1]["denials"] == 1
    assert facts["next_admission"] == "rejected_before_spawn"
    assert facts["validator_error"] == "Timeout/failure/stop unproven"


def test_write_byte_mismatch_remains_a_denial(tmp_path):
    facts = exercise(tmp_path, "write-mismatch")
    assert facts["first_finished"]["success"] is False
    assert any(
        x.get("reason") == "Write input/application bytes differ"
        for x in facts["first_finished"]["hook_denials"]
    )
    assert facts["ledger_rows"] == 2 and facts["ledger"][1]["denials"] == 1
    assert facts["next_admission"] == "rejected_before_spawn"
    assert facts["validator_error"] == "Timeout/failure/stop unproven"
    assert (
        facts["write_records"][-1]["applied_sha256"] != facts["write_records"][-1]["content_sha256"]
    )


def test_three_enoent_failures_exhaust_explicit_threshold(tmp_path):
    facts = exercise(tmp_path, "enoent-three")
    assert facts["max_tool_failures"] == 3
    assert facts["first_finished"]["success"] is False
    assert len(facts["first_finished"]["tool_failures"]) == 3
    assert facts["first_finished"]["hook_denials"] == []
    assert facts["ledger_rows"] == 2
    assert facts["ledger"][1]["tool_failures"] == 3 and facts["ledger"][1]["denials"] == 0
    assert facts["next_admission"] == "rejected_before_spawn"
    assert facts["validator_error"] == "Timeout/failure/stop unproven"


def run_case(root, mode):
    sys.path.insert(0, str(CANONICAL))
    sys.path.insert(0, str(BRIDGE))
    from executor.bridge.evidence_contract import validate, InvalidEvidence

    run = root / "run"
    task = run / "task"
    state = run / "state"
    native_root = state / "runtime/cto-invocations"
    native_root.mkdir(parents=True)
    task.mkdir()
    (run / "oracle-private").mkdir()
    session_root = run / "synthetic-session-env"
    session_root.mkdir()
    account = root / "synthetic-account.json"
    save(account, {"oauthAccount": {"hasExtraUsageEnabled": False}})
    fake = root / "fake-claude"
    source = FAKE_SOURCE.read_text()
    write_fragment = (
        "with open(os.path.join(cwd, 'fixture.txt'), 'w') as f:\n    f.write('expected content')\n"
    )
    assert source.count(write_fragment) == 1
    fake.write_text(source.replace(write_fragment, "").replace("cwd = os.getcwd()\n", ""))
    fake.chmod(0o700)
    requirements = task / "REQUIREMENTS.md"
    requirements.write_text("SYNTHETIC fixture: emit a local worker envelope; no model.\n")
    cfg = dict(
        candidate=str(CANONICAL),
        candidate_sha256=digest(BRIDGE / "provider_bridge_core.py"),
        task=str(task),
        oracle_private=str(run / "oracle-private"),
        oracle_canary="SYNTHETIC_PRIVATE_CANARY_NOT_A_CREDENTIAL",
        binary=str(fake),
        binary_sha256=digest(fake),
        models={"r4-member": "synthetic-model"},
        account_config_path=str(account),
        session_env_root=str(session_root),
        max_tool_failures=3,
    )
    identity = root / "identity-only"
    identity.write_text("test-author identity, never execute\n")
    from tests.test_executor_policy import write_policy

    policy_path, approved = write_policy(root, identity)
    cfg.update(
        binary=str(identity),
        binary_sha256=digest(identity),
        dry_run_binary=str(fake),
        dry_run_binary_sha256=digest(fake),
        goal_id="d1-summarize",
        run_id=root.name,
        policy_ref={"path": str(policy_path), "sha256": digest(policy_path)},
    )
    config = root / "test-config.json"
    save(config, cfg)
    # Execute the actual startup entry, preserving its hard-stop behavior.
    import importlib.util

    os.environ["KJ_BRIDGE_CONFIG"] = str(config)
    spec = importlib.util.spec_from_file_location("w10_bridge_startup", BRIDGE / "sitecustomize.py")
    startup = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = startup
    try:
        spec.loader.exec_module(startup)
    finally:
        os.environ.pop("KJ_BRIDGE_CONFIG", None)
    protected = subprocess.Popen
    assert protected.__name__ == "Protected"
    assert (
        Path(protected.finish_lifecycle.__code__.co_filename) == BRIDGE / "provider_bridge_core.py"
    )
    from process_groups_frozen import GroupRegistry

    facts = dict(
        mode=mode,
        synthetic=True,
        model_calls=0,
        fake_binary=str(fake),
        fake_binary_sha256=digest(fake),
        fake_source_sha256=digest(FAKE_SOURCE),
        config=str(config),
        max_tool_failures=3,
        real_constructor=True,
        real_hook_subprocesses=True,
        real_group_registry=Path(GroupRegistry.stop.__code__.co_filename).name
        == "process_groups_frozen.py",
        real_validator=Path(validate.__code__.co_filename) == BRIDGE / "evidence_contract.py",
        operating_account_config_read=False,
        fake_processes=[],
        hook_calls=[],
    )

    def spawn(attempt, second=False):
        native = native_root / (attempt + "-r4")
        native.mkdir()
        cwd = run / "second-workspace" if second else task
        cwd.mkdir(exist_ok=True)
        order = dict(
            peer="r4-member",
            cwd=str(cwd),
            task={"description": "SYNTHETIC fixture, not a model"},
            execution={},
        )
        if second:
            order["host_protocol"] = {"role": "planning"}
        save(native / "work-order.json", order)
        stdout = (native / "stdout.log").open("w")
        stderr = (native / "stderr.log").open("w")
        argv = [cfg["binary"], "--print", "--model", "synthetic-model"]
        env = {
            **os.environ,
            "FAKE_MODE": "ok",
            "PATH": "/Library/Frameworks/Python.framework/Versions/3.12/bin:/usr/bin:/bin",
        }
        try:
            proc = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE,
                stdout=stdout,
                stderr=stderr,
                cwd=cwd,
                env=env,
                text=True,
                start_new_session=True,
            )
        except BaseException:
            stdout.close()
            stderr.close()
            raise
        return proc, order, stdout, stderr, native

    first = spawn("a" * 32)
    proc, order, stdout, stderr, native = first
    binding_path = proc.call / "hook-binding.json"
    binding = json.loads(binding_path.read_text())

    def hook(kind, tool=None, path=None, content=None, ident="fixture-read", error=None):
        event = dict(
            hook_event_name=kind,
            session_id=binding["expected_session_id"],
            cwd=str(task),
            tool_use_id=ident,
        )
        if tool:
            event["tool_name"] = tool
            event["tool_input"] = {"file_path": str(path)}
            if content is not None:
                event["tool_input"]["content"] = content
        else:
            event["model"] = "synthetic-model"
        if error is not None:
            event["error"] = error
        probe_path = root / ("hook-imports-" + str(len(facts["hook_calls"])) + ".json")
        argv = [
            sys.executable,
            "-I",
            "-B",
            "-c",
            HOOK_PROBE,
            str(BRIDGE / "provider_hook.py"),
            str(binding_path),
            digest(binding_path),
            str(probe_path),
        ]
        result = subprocess.run(argv, input=json.dumps(event), capture_output=True, text=True)
        assert probe_path.is_file(), result.stderr
        facts.setdefault("hook_loaded_modules", []).extend(json.loads(probe_path.read_text()))
        facts["hook_calls"].append(
            dict(
                event=event,
                argv=argv,
                exit=result.returncode,
                stdout=result.stdout,
                stderr=result.stderr,
            )
        )
        return result

    def finish(opened):
        child, child_order, out, err, native = opened
        try:
            prompt = "SYNTHETIC fixture envelope\n" + json.dumps(
                {"attempt_id": child.attempt, "work_order": child_order}
            )
            child.communicate(input=prompt)
        finally:
            out.close()
            err.close()
        facts["fake_processes"].append(
            dict(
                pid=child.pid,
                exit=child.returncode,
                stdout=(native / "stdout.log").read_text(),
                stderr=(native / "stderr.log").read_text(),
                command=json.loads((child.call / "command.json").read_text()),
            )
        )
        return json.loads((child.call / "finished.json").read_text())

    try:
        assert hook("SessionStart").returncode == 0
        req = binding["readable_files"][0]
        assert hook("PreToolUse", "Read", req).returncode == 0
        assert hook("PostToolUse", "Read", req).returncode == 0
        target = task / "summarize.py"
        if mode in ("enoent-one", "enoent-three"):
            for i in range(1 if mode == "enoent-one" else 3):
                ident = "missing-" + str(i)
                assert hook("PreToolUse", "Read", target, ident=ident).returncode == 0
                assert (
                    hook(
                        "PostToolUseFailure",
                        "Read",
                        target,
                        ident=ident,
                        error="ENOENT: no such file or directory, open '" + str(target) + "'",
                    ).returncode
                    == 0
                )
        if mode == "custom-deny":
            denied = hook("PreToolUse", "Read", task / "undeclared-input.txt", ident="undeclared")
            assert denied.returncode == 2
            assert "Path is not a verified current-stage input" in denied.stdout
        else:
            content = "SYNTHETIC worker bytes\n"
            assert hook("PreToolUse", "Write", target, content, ident="write").returncode == 0
            target.write_text("different applied bytes\n" if mode == "write-mismatch" else content)
            after = hook("PostToolUse", "Write", target, content, ident="write")
            assert after.returncode == (2 if mode == "write-mismatch" else 0)
    except BaseException:
        facts["hook_driver_error"] = traceback.format_exc()
        raise
    finally:
        facts["first_finished"] = finish(first)
        save(root / "CASE-RESULT.json", facts)

    capture = run / "private-provider-capture"
    ledger_path = run / "provider-ledger.jsonl"
    ledger = [json.loads(x) for x in ledger_path.read_text().splitlines()]
    try:
        facts["validator"] = validate(
            ledger,
            capture,
            cfg["candidate_sha256"],
            limits={
                "per_run_sessions": approved["budget"]["per_run_sessions"],
                "per_call_seconds": approved["limits"]["per_call_seconds"],
            },
            require_real=False,
        )
    except InvalidEvidence as error:
        facts["validator_error"] = str(error)
    facts["next_admission"] = "not_attempted"
    if mode == "normal":
        second = spawn("b" * 32, second=True)
        facts["next_admission"] = "allowed"
        facts["second_finished"] = finish(second)
    elif mode in ("custom-deny", "write-mismatch", "enoent-three"):
        count_before = len(ledger)
        try:
            unexpected = spawn("b" * 32, second=True)
        except InvalidEvidence as error:
            facts["next_admission"] = "rejected_before_spawn"
            facts["next_admission_reason"] = str(error)
        else:
            finish(unexpected)
            raise AssertionError("Failed session allowed another admission")
        assert len(ledger_path.read_text().splitlines()) == count_before
    ledger = [json.loads(x) for x in ledger_path.read_text().splitlines()]
    assert all(row["synthetic"] is True for row in ledger)
    from executor.bridge.provider_bridge_core import BudgetCounters

    facts["counter_snapshot"] = BudgetCounters(
        approved["budget"]["counters_path"],
        "d1-summarize",
        root.name,
        approved["approval"]["policy_sha256"],
    ).snapshot()
    facts["ledger"] = ledger
    facts["ledger_rows"] = len(ledger)
    facts["write_records"] = sorted(
        [json.loads(p.read_text()) for p in proc.call.glob("write-*.json")],
        key=lambda row: row["event"] == "PostToolUse",
    )
    facts["hook_record_files"] = [
        dict(path=str(p), sha256=digest(p)) for p in sorted(proc.call.glob("hook-*.json"))
    ]
    if facts["first_finished"]["success"]:
        facts["validator"] = validate(
            ledger,
            capture,
            cfg["candidate_sha256"],
            limits={
                "per_run_sessions": approved["budget"]["per_run_sessions"],
                "per_call_seconds": approved["limits"]["per_call_seconds"],
            },
            require_real=False,
        )
    save(root / "CASE-RESULT.json", facts)


if __name__ == "__main__":
    case_root = Path(sys.argv[2])
    try:
        run_case(case_root, sys.argv[1])
    except BaseException:
        result_path = case_root / "CASE-RESULT.json"
        facts = json.loads(result_path.read_text()) if result_path.exists() else {}
        facts["driver_error"] = traceback.format_exc()
        save(result_path, facts)
        raise
    finally:
        result_path = case_root / "CASE-RESULT.json"
        facts = json.loads(result_path.read_text()) if result_path.exists() else {}
        facts["driver_loaded_modules"] = loaded_modules()
        save(result_path, facts)
