"""Real public CLI, bridge, hook and native state; external endpoint is test-author."""

from pathlib import Path
import hashlib, json, os, subprocess, sys
import pytest
from lib.cli_pinned import BINARY, CHECKSUM, VERSION, POLICY, ENDPOINT
from tests.test_executor_policy import write_policy, resave

ROOT = Path(__file__).resolve().parents[1]


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def rows(p):
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


def setup_run(tmp, case="normal"):
    binary = Path(BINARY)
    assert binary.is_file() and not binary.is_symlink() and sha(binary) == CHECKSUM, (
        "Pinned identity bytes required; never executed by synthetic test"
    )
    private = tmp / "private"
    private.mkdir()
    oracle = private / "oracle.py"
    oracle.write_bytes((ROOT / "tests/fixtures/executor_run_oracle.py").read_bytes())
    readiness = tmp / "readiness.json"
    readiness.write_text(
        json.dumps(
            {
                "test_author": True,
                "policy": POLICY,
                "version": VERSION,
                "binary": BINARY,
                "binary_sha256": CHECKSUM,
                "official_checksum_verified": True,
                "manifest": {"endpoint": ENDPOINT},
                "update_controls": {"DISABLE_AUTOUPDATER": "1", "DISABLE_UPDATES": "1"},
                "readiness_inputs_sha256": "a" * 64,
                "cli_identity": {
                    "configured_binary": BINARY,
                    "resolved_entrypoint": BINARY,
                    "version": VERSION,
                    "entrypoint_sha256": CHECKSUM,
                },
            }
        )
    )
    policy, p = write_policy(tmp, binary)
    p["live"]["binary"]["readiness_ref"] = {"path": str(readiness), "sha256": sha(readiness)}
    p["budget"].update(per_run_sessions=15, per_goal_sessions=40, total_sessions=50)
    p["retry"]["member_rework_max"] = 0
    p["validation"]["oracle"] = {"path": str(oracle), "sha256": sha(oracle)}
    resave(policy, p)
    req = tmp / "requirements.md"
    req.write_text(
        "Implement summarize(numbers) returning count and sum. Keep requirements immutable.\n"
    )
    request = tmp / "request.json"
    request.write_text(
        json.dumps(
            {
                "version": 1,
                "request_id": "synthetic-d1",
                "goal_id": "d1-summarize",
                "goal": "Implement summarize.py from requirements",
                "requirements_file": str(req),
                "acceptance": ["Count and sum are correct"],
                "dry_run_case": case,
            }
        )
    )
    return policy, p, request, tmp / "run"


def invoke(policy, request, out):
    env = {
        **os.environ,
        "DISABLE_AUTOUPDATER": "1",
        "DISABLE_UPDATES": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    env.pop("KJ_BRIDGE_CONFIG", None)
    env.pop("KARAJAN_STATE_ROOT", None)
    p = subprocess.run(
        [
            sys.executable,
            "-B",
            "-m",
            "executor.run",
            "--policy",
            str(policy),
            "--request",
            str(request),
            "--out",
            str(out),
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert not p.stderr, p.stderr
    result = json.loads(p.stdout)
    return p, result


def verify_synthetic(out, result, count):
    ledger = rows(out / "provider-ledger.jsonl")
    starts = [r for r in ledger if r["event"] == "start"]
    finishes = [r for r in ledger if r["event"] == "finish"]
    assert len(starts) == len(finishes) == count
    assert all(r["synthetic"] is True for r in ledger)
    assert result["synthetic"] is True and result["remaining_owned_pids"] == []
    assert result["counter"]["run"] == count and result["counter"]["pending"] == []
    counters = rows(out.parent / "counter.jsonl")
    assert len(counters) == 1 + 2 * count + sum(r["kind"] == "continuation" for r in counters)
    assert all(
        set(r)
        == {
            "version",
            "seq",
            "prev_sha256",
            "record_sha256",
            "kind",
            "goal_id",
            "run_id",
            "attempt_id",
            "policy_sha256",
            "source_refs",
            "utc",
        }
        for r in counters
    )
    assert counters[0]["kind"] == "baseline" and counters[0]["source_refs"] == []
    assert (
        sum(r["kind"] == "reserve" for r in counters)
        == sum(r["kind"] == "outcome" for r in counters)
        == count
    )
    assert {r["attempt_id"] for r in counters if r["kind"] == "reserve"} == {
        r["attempt_id"] for r in counters if r["kind"] == "outcome"
    }
    config = json.loads(next((out / "control").glob("bridge-*.json")).read_text())
    fake = Path(config["dry_run_binary"])
    from executor.bridge.provider_bridge_core import load_policy

    bound = json.loads((out / "manifest.json").read_text())["binding"]["policy"]
    approved = load_policy(bound["path"], bound["sha256"])
    assert config["policy_ref"] == bound and sha(bound["path"]) == bound["sha256"]
    assert all(
        row["policy_sha256"] == approved["approval"]["policy_sha256"]
        for row in counters
        if row["kind"] == "reserve"
    )
    native = json.loads(next((out / "control").glob("native-policy-*.json")).read_text())
    assert native["limits"]["max_dispatches"] == approved["budget"]["per_run_sessions"]
    workers = [actor for actor in native["actors"] if actor["roles"] != ["user"]]
    assert len(workers) == 3 and all(
        actor["adapter"]["timeout_seconds"] == approved["limits"]["per_call_seconds"]
        for actor in workers
    )
    users = [actor for actor in native["actors"] if actor["roles"] == ["user"]]
    assert (
        native["user_authority"] is True
        and len(users) == 1
        and users[0]["peer"] == "executor-inbox"
        and users[0]["tools"] == []
        and "adapter" not in users[0]
    )
    assert (
        fake != Path(BINARY)
        and sha(fake) == config["dry_run_binary_sha256"]
        and sha(fake) != CHECKSUM
    )
    for command in (out / "private-provider-capture").glob("*/command.json"):
        c = json.loads(command.read_text())
        assert c["original"][0] == BINARY and c["executed"][3] == str(fake) and c["dry_run"] is True
    for command in result["commands"]:
        assert command["execution"] == "fresh-process-public-cli-with-startup-assertion"
        assert command["public_entrypoint"] == str(ROOT / "orchctl")
    assert all(
        json.loads(p.read_text())["stopped"]
        for p in (out / "private-provider-capture").glob("*/finished.json")
    )
    return ledger


def test_single_entry_reaches_native_acceptance_and_safe_existing_resume(tmp_path):
    policy, p, request, out = setup_run(tmp_path)
    proc, result = invoke(policy, request, out)
    assert proc.returncode == 0, result
    assert result["status"] == "DRY_RUN_ACCEPTED" and result["accepted"] is True
    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["binding"]["oracle"]["sha256"] == p["validation"]["oracle"]["sha256"]
    ledger = verify_synthetic(out, result, 9)
    assert sum(r["event"] == "worker-artifact" for r in ledger) == 1
    review = [r for r in ledger if r["event"] == "review-read"]
    assert len(review) == 1
    receipt = json.loads((out / "task/.validation/receipt.json").read_text())
    assert (
        receipt["status"] == "PASS"
        and receipt["count"] == 6
        and receipt["candidate_sha256"] == sha(out / "task/summarize.py")
    )
    assert review[0]["artifact_sha256"] == receipt["candidate_sha256"] and review[0][
        "oracle_receipt_sha256"
    ] == sha(out / "task/.validation/receipt.json")
    native = json.loads((out / "native-final-report.json").read_text())
    assert native["accepted"] is True and native["evidence_current"] is True
    auth = list(out.glob("auth-*"))
    assert len(auth) == 1
    filtered = json.loads((auth[0] / "process/stdout-filtered.json").read_text())
    assert set(filtered["fields"]) == {"loggedIn", "authMethod", "subscriptionType", "apiProvider"}
    assert (
        not (auth[0] / "process/stdout.txt").exists()
        and "accountUuid" not in json.dumps(filtered)
        and "@" not in json.dumps(filtered)
    )
    before = (out / "provider-ledger.jsonl").read_bytes()
    counter = (tmp_path / "counter.jsonl").read_bytes()
    again, resume = invoke(policy, request, out)
    assert again.returncode == 0 and resume["existing"] is True, resume
    assert (out / "provider-ledger.jsonl").read_bytes() == before and (
        tmp_path / "counter.jsonl"
    ).read_bytes() == counter
    assert list(out.glob("auth-*")) == auth and resume["remaining_owned_pids"] == []


def test_independent_rework_stops_without_overwrite_or_more_calls(tmp_path):
    policy, p, request, out = setup_run(tmp_path, "rework")
    proc, result = invoke(policy, request, out)
    assert proc.returncode == 3, result
    assert result["status"] == "decision_required" and result["accepted"] is False
    assert (
        result["question"]
        == "rework requires overwrite of owned artifact; not supported in this profile version"
    )
    assert result["options"] == ["stop", "manual"] and result["evidence_refs"]
    verify_synthetic(out, result, 6)
    expected = json.loads((ROOT / "tests/fixtures/executor_run_scenario.json").read_text())["code"]
    assert (out / "task/summarize.py").read_text() == expected
    import yaml

    state = yaml.safe_load((out / "state/runtime/host-sessions/synthetic-d1.yaml").read_text())
    assert set(state["turns"]) == {
        "cto-plan",
        "lead-allocation",
        "lead-delegate",
        "lead-execute",
        "lead-review",
    }
    assert state["turns"]["lead-review"]["proposal"]["arguments"]["accept"] is False


@pytest.mark.parametrize(
    "case,count,reason",
    [
        ("provider-error", 1, "failed"),
        ("oracle-error", 5, "Process failed"),
        ("missing-receipt", 8, "Read proof missing"),
        ("stderr-error", 1, "stderr"),
    ],
)
def test_normal_error_branches_are_decisions_and_never_false_accept(tmp_path, case, count, reason):
    policy, p, request, out = setup_run(tmp_path, case)
    proc, result = invoke(policy, request, out)
    assert (
        proc.returncode == 3
        and result["status"] == "decision_required"
        and result["accepted"] is False
    ), result
    assert reason.lower() in result["question"].lower(), result
    assert result["evidence_refs"]
    verify_synthetic(out, result, count)
    assert not (out / "native-final-report.json").exists()
    if case in ("provider-error", "stderr-error"):
        stderr = list((out / "state/runtime/cto-invocations").glob("*/stderr.log"))
        assert len(stderr) == 1
        assert stderr[0].read_text() == "synthetic provider " + (
            "failure\n" if case == "provider-error" else "stderr failure\n"
        )
    if case == "oracle-error":
        assert not (out / "task/.validation/receipt.json").exists()
        oracle = next(out.glob("oracle-*/result.json"))
        observed = json.loads(oracle.read_text())
        assert (
            observed["exit"] == 1 and observed["stopped"] is True and observed["timed_out"] is False
        )
        stderr = (oracle.parent / "stderr.txt").read_text()
        assert "ValueError: Independent fixture oracle result differs" in stderr


@pytest.mark.parametrize("invalid", [-1, True, "1", 1.5])
def test_invalid_rework_policy_is_rejected_before_any_run(tmp_path, invalid):
    policy, p, request, out = setup_run(tmp_path)
    p["retry"]["member_rework_max"] = invalid
    resave(policy, p)
    proc, result = invoke(policy, request, out)
    assert (
        proc.returncode == 2
        and result["status"] == "REJECTED"
        and "member_rework_max must be a nonnegative integer" in result["error"]
    )
    assert not out.exists() and not (tmp_path / "counter.jsonl").exists()


@pytest.mark.parametrize("kind", ["empty", "genesis", "synthetic-only"])
def test_live_history_rejected_before_auth_with_counter_unchanged(tmp_path, kind):
    from executor.bridge.provider_bridge_core import BudgetCounters

    policy, p, request, out = setup_run(tmp_path)
    counter = Path(p["budget"]["counters_path"])
    if kind == "empty":
        counter.write_bytes(b"")
    else:
        c = BudgetCounters(counter, "d1-summarize", "synthetic-old", "a" * 64)
        c.initialize([])
        if kind == "synthetic-only":
            c.reserve("synthetic", p["budget"], [])
            c.note_outcome("synthetic", [])
    before = counter.read_bytes()
    p["mode"] = "live"
    p["live"]["enabled"] = True
    resave(policy, p)
    request_data = json.loads(request.read_text())
    request_data.pop("dry_run_case")
    request.write_text(json.dumps(request_data))
    proc, result = invoke(policy, request, out)
    assert proc.returncode == 2 and result["status"] == "REJECTED", result
    assert "historical admission baseline required" in result["error"]
    assert counter.read_bytes() == before and not out.exists()
    # Refusal precedes the pin/auth stage, using the real policy/baseline code.
    # No normal pin/route function is replaced and no account query is made.


@pytest.mark.parametrize(
    "fault",
    [
        "first-stop",
        "ps",
        "registry-json",
        "registry-read",
        "counter",
        "registry-type",
        "registry-event",
        "registry-shape",
        "registry-remaining",
    ],
)
def test_finish_failures_continue_safe_cleanup_and_return_decision(
    tmp_path, monkeypatch, capsys, fault
):
    from executor import run

    obj = run.Execution.__new__(run.Execution)
    obj.out = tmp_path / "run"
    obj.out.mkdir()
    obj.prepared = True
    obj.synthetic = True
    obj.commands = []
    obj.identity = {"sha256": "a" * 64}
    obj.run_lock = None
    obj.binding = {"test_author": True}
    obj.sid = "finalization-fixture"
    obj.state = obj.out / "state"
    obj.p = {"limits": {"overall_seconds": 1800}}
    (obj.out / "manifest.json").write_text(
        json.dumps({"started_utc": run.datetime.now(run.timezone.utc).isoformat()})
    )
    registries = []
    for name in ["first", "second"]:
        folder = obj.out / name
        folder.mkdir()
        path = folder / "own-process-groups.jsonl"
        path.write_text(
            json.dumps(
                {
                    "event": "created",
                    "owner": name,
                    "group": 10000,
                    "birth": "test-author-no-real-process",
                    "token": name,
                }
            )
            + "\n"
        )
        registries.append(path)
    if fault == "registry-json":
        registries[0].write_text("{invalid-test-author-json\n")
    if fault == "registry-type":
        registries[0].write_text("[]\n")
    if fault == "registry-event":
        registries[0].write_text("{}\n")
    if fault == "registry-shape":
        registries[0].write_text('{"event":"stopped"}\n')
    if fault == "registry-remaining":
        registries[0].write_text(
            json.dumps(
                {
                    "event": "stopped",
                    "owner": "first",
                    "group": 10000,
                    "token": "first",
                    "remaining_pids": None,
                }
            )
            + "\n"
        )
    original = [p.read_bytes() for p in registries]
    calls = []
    provider_calls = []

    def stop(registry, owner, reason):
        calls.append(owner)
        if fault == "first-stop" and len(calls) == 1:
            raise RuntimeError("test-author stop observation failure")
        return True

    def no_process(*args, **kwargs):
        provider_calls.append(args)
        raise AssertionError(
            "Finalization must not launch a provider or other process in this isolated test"
        )

    monkeypatch.setattr(run.subprocess, "Popen", no_process)
    monkeypatch.setattr(run.GroupRegistry, "stop_owner", stop)

    def snapshot():
        if fault == "ps":
            raise RuntimeError("test-author ps unavailable")
        return {}

    monkeypatch.setattr(run, "snapshot", snapshot)
    if fault == "registry-read":
        original_read = Path.read_text

        def read(path, *args, **kwargs):
            if path == registries[0]:
                raise PermissionError("test-author registry unreadable")
            return original_read(path, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", read)

    class Counter:
        path = tmp_path / "counter.jsonl"

        def snapshot(self):
            if fault == "counter":
                raise ValueError("test-author counter unreadable")
            return {"run": 0, "goal": 0, "total": 0, "pending": []}

    obj.budgets = Counter()
    obj.execute = lambda: {"status": "DRY_RUN_ACCEPTED", "accepted": True}
    # Isolated finalization/main contract test. No process exists, so ownership
    # operations are observed rather than signalling fabricated fixture PIDs.
    monkeypatch.setattr(run, "Execution", lambda *args: obj)
    code = run.main(["--policy", "unused", "--request", "unused", "--out", str(obj.out)])
    result = json.loads(capsys.readouterr().out)
    assert code == 3 and result["status"] == "decision_required" and result["accepted"] is False
    assert (
        result["options"] == ["stop", "manual"]
        and result["evidence_refs"]
        and result["remaining_owned_pids"] is None
    )
    assert calls == (
        ["second"]
        if fault
        in (
            "registry-json",
            "registry-read",
            "registry-type",
            "registry-event",
            "registry-shape",
            "registry-remaining",
        )
        else ["first", "second"]
    )
    facts = json.loads(Path(result["evidence_refs"][0]["path"]).read_text())
    assert facts["errors"] and facts["previous_result"]["accepted"] is True
    phase = {"first-stop": "owned-stop", "ps": "ps-observation", "counter": "counter-audit"}.get(
        fault, "registry-read"
    )
    error_type = {
        "first-stop": "RuntimeError",
        "ps": "RuntimeError",
        "counter": "ValueError",
        "registry-json": "JSONDecodeError",
        "registry-read": "PermissionError",
    }.get(fault, "ValueError")
    assert any(e["phase"] == phase and e["error_type"] == error_type for e in facts["errors"])
    if fault in ("registry-type", "registry-event", "registry-shape"):
        assert any(e["error"] == "Malformed process registry record" for e in facts["errors"])
    if fault == "registry-remaining":
        assert any(
            e["error"] == "Unproven process registry remaining list" for e in facts["errors"]
        )
    assert [p.read_bytes() for p in registries] == original and provider_calls == []


@pytest.mark.parametrize("when", ["before", "after"])
def test_oracle_source_drift_cannot_publish_receipt(tmp_path, when):
    from executor import run

    obj = run.Execution.__new__(run.Execution)
    obj.out = tmp_path / "run"
    obj.out.mkdir()
    obj.task = obj.out / "task"
    obj.task.mkdir()
    obj.private = tmp_path / "private"
    obj.private.mkdir()
    obj.python = str(Path(sys.executable).resolve())
    obj.oracle = obj.private / "oracle.py"
    obj.p = {"limits": {"per_call_seconds": 10}}
    obj.oracle_summary = None
    code = obj.task / "summarize.py"
    code.write_text("def summarize(values): return values\n")
    script = "from pathlib import Path\nimport hashlib,json,sys\np=Path(__file__)\np.write_text(p.read_text()+'# changed during oracle execution\\n')\nprint(json.dumps({'status':'PASS','candidate_sha256':hashlib.sha256((Path(sys.argv[1])/'summarize.py').read_bytes()).hexdigest(),'count':1}))\n"
    obj.oracle.write_text(script)
    obj.binding = {"oracle": {"sha256": sha(obj.oracle)}}

    def ledger():
        return [{"event": "worker-artifact", "sha256": sha(code)}]

    obj.ledger = ledger
    if when == "before":
        obj.oracle.write_text(script + "# host change before invocation\n")
    with pytest.raises(run.Decision, match="Oracle source drift " + when):
        obj.run_oracle()
    assert (
        not (obj.task / ".validation/receipt.json").exists()
        and not (obj.out / "oracle-ready-input.json").exists()
    )
    if when == "before":
        assert not list(obj.out.glob("oracle-*"))
    else:
        result = json.loads(next(obj.out.glob("oracle-*/result.json")).read_text())
        assert result["stopped"] is True and result["exit"] == 0


@pytest.mark.parametrize("window", ["source", "binding"])
def test_constructor_never_adopts_changed_oracle_as_approved(tmp_path, monkeypatch, window):
    from executor import run

    policy, p, request, out = setup_run(tmp_path)
    oracle = Path(p["validation"]["oracle"]["path"])
    approved = p["validation"]["oracle"]["sha256"]
    actual_source, actual_ref, actual_popen = run.source, run.ref, run.subprocess.Popen
    git_calls = []
    mutations = []

    def change_oracle():
        oracle.write_bytes(
            oracle.read_bytes() + b"\n# test-author constructor-window host change\n"
        )
        mutations.append(sha(oracle))

    def source():
        value = actual_source()
        if window == "source":
            change_oracle()
        return value

    def reference(path):
        value = actual_ref(path)
        if window == "binding" and Path(path).resolve() == request.resolve():
            change_oracle()
        return value

    def observe_process(argv, *args, **kwargs):
        git_calls.append(list(argv))
        if (
            not isinstance(argv, (list, tuple))
            or list(argv[:4]) != ["git", "--no-optional-locks", "-C", str(ROOT)]
            or argv[4] not in ("ls-files", "rev-parse", "status")
        ):
            raise AssertionError(
                "Constructor may only run actual read-only git; no oracle/provider/auth process"
            )
        return actual_popen(argv, *args, **kwargs)

    monkeypatch.setattr(run, "source", source)
    monkeypatch.setattr(run, "ref", reference)
    monkeypatch.setattr(run.subprocess, "Popen", observe_process)
    with pytest.raises(
        ValueError, match="Oracle source hash mismatch during initialization"
    ) as error:
        run.Execution(policy, request, out)
    assert len(mutations) == 1 and mutations[0] != approved
    assert [argv[4] for argv in git_calls] == ["ls-files", "rev-parse", "status"]
    assert not out.exists() and not Path(p["budget"]["counters_path"]).exists()
    observation = {
        "window": window,
        "approved_sha256": approved,
        "changed_sha256": sha(oracle),
        "rejection": str(error.value),
        "actual_read_only_git_argv": git_calls,
        "normal_pin_route_functions_not_replaced": True,
        "oracle_provider_auth_executions": 0,
        "run_created": False,
        "receipt_created": False,
        "ready_created": False,
    }
    (tmp_path / "constructor-observation.json").write_text(json.dumps(observation, indent=2))


@pytest.mark.parametrize("window", ["reference-load", "source", "binding"])
def test_constructor_rejects_valid_resigned_policy_replacement(tmp_path, monkeypatch, window):
    from executor import run

    policy, p, request, out = setup_run(tmp_path)
    approved = run.ref(policy)
    original = policy.read_bytes()
    (tmp_path / "approved-policy-A.json").write_bytes(original)
    actual_load, actual_source, actual_ref, actual_popen = (
        run.load_policy,
        run.source,
        run.ref,
        run.subprocess.Popen,
    )
    mutations = []
    git_calls = []
    loads = []

    def change_policy():
        replacement = json.loads(json.dumps(p))
        replacement["budget"]["per_run_sessions"] = 3
        replacement["limits"]["per_call_seconds"] = 2
        resave(policy, replacement)
        loaded = actual_load(policy)
        assert (
            loaded["budget"]["per_run_sessions"] == 3 and loaded["limits"]["per_call_seconds"] == 2
        )
        assert (
            loaded["live"] == p["live"]
            and loaded["budget"]["counters_path"] == p["budget"]["counters_path"]
            and loaded["mode"] == p["mode"]
        )
        mutations.append(actual_ref(policy))

    def load(path, *args, **kwargs):
        expected = kwargs.get("expected_sha256", args[0] if args else None)
        loads.append(expected)
        if window == "reference-load":
            change_policy()
        return actual_load(path, *args, **kwargs)

    def source():
        value = actual_source()
        if window == "source":
            change_policy()
        return value

    def reference(path):
        value = actual_ref(path)
        if window == "binding" and Path(path).resolve() == request.resolve():
            change_policy()
        return value

    def observe_process(argv, *args, **kwargs):
        git_calls.append(list(argv))
        assert list(argv[:4]) == ["git", "--no-optional-locks", "-C", str(ROOT)] and argv[4] in (
            "ls-files",
            "rev-parse",
            "status",
        ), "No provider/auth/oracle process allowed"
        return actual_popen(argv, *args, **kwargs)

    inputs = {
        str(f): sha(f)
        for f in [
            request,
            Path(p["validation"]["oracle"]["path"]),
            Path(p["live"]["binary"]["readiness_ref"]["path"]),
        ]
    }
    monkeypatch.setattr(run, "load_policy", load)
    monkeypatch.setattr(run, "source", source)
    monkeypatch.setattr(run, "ref", reference)
    monkeypatch.setattr(run.subprocess, "Popen", observe_process)
    message = "Policy source hash changed" + (
        "" if window == "reference-load" else " during initialization"
    )
    with pytest.raises(ValueError, match="^" + message + "$") as error:
        run.Execution(policy, request, out)
    assert loads == [approved["sha256"]] and len(mutations) == 1 and mutations[0] != approved
    assert [argv[4] for argv in git_calls] == (
        [] if window == "reference-load" else ["ls-files", "rev-parse", "status"]
    )
    assert (
        all(sha(path) == digest for path, digest in inputs.items())
        and not out.exists()
        and not Path(p["budget"]["counters_path"]).exists()
    )
    (tmp_path / "policy-constructor-observation.json").write_text(
        json.dumps(
            {
                "window": window,
                "approved_A": approved,
                "valid_replacement_B": mutations[0],
                "load_expected_sha256": loads,
                "rejection": str(error.value),
                "read_only_git": git_calls,
                "provider_auth_oracle_executions": 0,
                "run_created": False,
                "counter_created": False,
                "other_inputs_unchanged": inputs,
            },
            indent=2,
        )
    )


@pytest.mark.parametrize("entry", ["prepare", "observe_auth", "configure"])
def test_policy_drift_stops_before_stage_side_effects(tmp_path, monkeypatch, entry):
    from executor import run

    policy, p, request, out = setup_run(tmp_path)
    obj = run.Execution(policy, request, out)
    approved = dict(obj.policy_ref)
    if entry != "prepare":
        obj.prepare()
    # The direct configure-negative case never queries auth or creates a route.
    # A None field keeps unrelated missing-attribute errors from masking drift.
    obj.route = None
    replacement = json.loads(json.dumps(p))
    replacement["budget"]["per_run_sessions"] = 3
    replacement["limits"]["per_call_seconds"] = 2
    resave(policy, replacement)
    assert run.load_policy(policy)["budget"]["per_run_sessions"] == 3
    before = {str(f.relative_to(tmp_path)): sha(f) for f in tmp_path.rglob("*") if f.is_file()}
    calls = []

    def no_process(*args, **kwargs):
        calls.append(args)
        raise AssertionError("No process after policy drift")

    monkeypatch.setattr(run.subprocess, "Popen", no_process)
    try:
        with pytest.raises(run.Decision, match="^Signed policy source changed$") as error:
            getattr(obj, entry)()
    finally:
        if getattr(obj, "run_lock", None) is not None:
            obj.run_lock.close()
    after = {str(f.relative_to(tmp_path)): sha(f) for f in tmp_path.rglob("*") if f.is_file()}
    assert (
        before == after
        and calls == []
        and obj.policy_ref == approved
        and obj.binding["policy"] == approved
    )
    assert (
        obj.p["budget"]["per_run_sessions"] == 15
        and obj.p["limits"]["per_call_seconds"] == p["limits"]["per_call_seconds"]
    )
    assert (
        not list(out.glob("auth-*"))
        and not list(out.glob("control/bridge-*.json"))
        and not (out / "provider-ledger.jsonl").exists()
    )
    (tmp_path / "policy-stage-observation.json").write_text(
        json.dumps(
            {
                "entry": entry,
                "approved_A": approved,
                "replacement_B": run.ref(policy),
                "rejection": str(error.value),
                "before": before,
                "after": after,
                "process_calls": calls,
                "prepared_before_change": entry != "prepare",
                "route_issued": False,
            },
            indent=2,
        )
    )
