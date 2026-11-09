"""Native-bound inspection continuation; test-author endpoints, no model."""

from pathlib import Path
from types import SimpleNamespace
import ast
import copy
import hashlib
import json
import uuid
import pytest
import yaml
from executor.bridge import provider_bridge_core as core, stage_inputs as stage
from tests.test_executor_run import ROOT, setup_run, invoke, rows, sha, verify_synthetic
from tests.test_executor_decisions import answer


def save(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, sort_keys=True, indent=2) + "\n")
    return {"path": str(path), "sha256": sha(path)}


def authored(tmp):
    """Explicit unit evidence, not a claim that these historical sessions ran."""
    run = tmp / "run"
    task = run / "task"
    task.mkdir(parents=True)
    (task / "REQUIREMENTS.md").write_text("Fixed synthetic requirements\n")
    (task / "summarize.py").write_text("def summarize(xs): return len(xs), sum(xs)\n")
    receipt = {"status": "PASS", "candidate_sha256": sha(task / "summarize.py"), "count": 6}
    save(task / ".validation/receipt.json", receipt)
    save(run / "oracle-stdout.txt", receipt)
    save(
        run / "oracle-ready-input.json",
        {
            "receipt_path": str(task / ".validation/receipt.json"),
            "receipt_sha256": sha(task / ".validation/receipt.json"),
            "candidate_sha256": receipt["candidate_sha256"],
            "oracle_stdout_sha256": sha(run / "oracle-stdout.txt"),
        },
    )
    old = "a" * 32
    new = "b" * 32
    phase = "cto-evaluate"
    turn = phase + "-answer-" + "c" * 32
    sid = "fixture-host"
    room = "fixture-room"
    policysha = "d" * 64
    source = "e" * 64
    policy = {
        "approval": {"policy_sha256": policysha},
        "budget": {"counters_path": str(tmp / "counter.jsonl")},
    }
    policyref = save(tmp / "policy.json", policy)
    save(run / "manifest.json", {"binding": {"policy": policyref, "source_sha256": source}})
    original = {
        "peer": "wire-cto",
        "cwd": str(task / ".karajan-host-output" / sid / phase),
        "task": {"description": "Synthetic inspection"},
        "execution": {},
        "host_protocol": {"role": "cto", "session": sid, "root_room": room},
    }
    order = copy.deepcopy(original)
    order["cwd"] = str(Path(original["cwd"]).with_name(turn))
    Path(original["cwd"]).mkdir(parents=True)
    Path(order["cwd"]).mkdir()
    view, staged = stage.prepare_inputs(original, task, run, old)
    native = run / "state/runtime/cto-invocations" / (old + "-wire-cto") / "work-order.json"
    native_ref = save(native, original)
    capture = run / "private-provider-capture" / old
    binding = {
        "actor": "wire-cto",
        "role": "cto",
        "attempt_id": old,
        "expected_session_id": "old-session",
        "readable_files": staged["readable_files"] + [str(Path(original["cwd"]) / "decision.json")],
        "visible_roots": [str(task), staged["public_root"]],
    }
    bindingref = save(capture / "hook-binding.json", binding)
    commandref = save(
        capture / "command.json",
        {"binding_sha256": bindingref["sha256"], "native_work_order_sha256": native_ref["sha256"]},
    )
    stageref = save(capture / "input-lifecycle.json", staged)
    outboundref = save(capture / "outbound-work-order.json", view)
    (run / "provider-ledger.jsonl").write_text(
        json.dumps(
            {
                "event": "start",
                "attempt": old,
                "candidate_sha256": source,
                "raw_refs": [commandref, stageref, outboundref],
            }
        )
        + "\n"
        + json.dumps({"event": "finish", "attempt": old, "success": True, "stopped": True})
        + "\n"
    )
    host = {
        "root_room": room,
        "turns": {
            phase: {
                "state": "applied",
                "attempt_id": old,
                "actor": "wire-cto",
                "scope": "cto",
                "error": None,
            },
            turn: {"state": "started", "attempt_id": new, "actor": "wire-cto", "scope": "cto"},
        },
    }
    hostpath = run / "state/runtime/host-sessions" / (sid + ".yaml")
    save(hostpath, host)
    org = {
        "status": "active",
        "pending_question": None,
        "events": [
            {"id": "question", "kind": "decision_required", "details": {"target": "user"}},
            {
                "id": "resumed",
                "kind": "goal_resumed",
                "references": ["directive", "question"],
                "actor": "executor-inbox",
                "details": {"budget_reset": False, "quality_decision": "not_performed"},
            },
        ],
        "decisions": [
            {"event_id": "question", "answered": True, "answer": {"directive_id": "directive"}}
        ],
        "user_directives": [{"id": "directive", "reply_to": "question", "by": "executor-inbox"}],
        "policy": {
            "user_authority": True,
            "actors": [{"peer": "executor-inbox", "roles": ["user"]}],
        },
    }
    orgpath = run / "state/rooms" / room / "state.yaml"
    save(orgpath, {"context": {"organization": org}})
    registrypath = run / "state/peer_registry.yaml"
    save(registrypath, {"peers": [{"id": "executor-inbox"}]})
    record = {
        "logical_phase": phase,
        "original_attempt": old,
        "original_turn": phase,
        "question_event_id": "question",
        "directive_id": "directive",
        "resumed_event_id": "resumed",
        "room": room,
        "host_session": sid,
        "run_id": run.name,
        "policy_sha256": policysha,
        "source_sha256": source,
        "actor": "wire-cto",
        "role": "cto",
        "utc": "2026-10-27T00:00:00+00:00",
    }
    recordpath = run / "phase-continuation" / (new + ".json")
    reference = save(recordpath, record)
    counter = core.BudgetCounters(tmp / "counter.jsonl", "d1-summarize", run.name, policysha)
    counter.initialize([])
    counter.reserve(
        old, {"per_run_sessions": 15, "per_goal_sessions": 40, "total_sessions": 50}, [native_ref]
    )
    counter.note_outcome(old, [commandref])
    before = counter.snapshot()
    counter.note_continuation(new, reference)
    assert counter.snapshot() == before
    return SimpleNamespace(**locals())


def observed_review(f):
    """Execute the actual finish_lifecycle review branch, without spawning."""
    tree = ast.parse(Path(core.__file__).read_text())
    install = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "install")
    cls = next(n for n in install.body if isinstance(n, ast.ClassDef))
    finish = next(
        n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == "finish_lifecycle"
    )
    success = next(
        n for n in finish.body if isinstance(n, ast.If) and ast.unparse(n.test) == "success"
    )
    branch = next(
        n
        for n in success.body
        if isinstance(n, ast.If) and "self.actor == 'wire-cto'" in ast.unparse(n.test)
    )
    # Import + assignment + original review-read block, with exact current hooks.
    body = success.body[success.body.index(branch) - 2 : success.body.index(branch) + 1]
    scope = {
        "Path": Path,
        "json": json,
        "sha": sha,
        "self": SimpleNamespace(
            actor="wire-cto", order=f.order, attempt=f.new, call=f.run / "current-call"
        ),
        "task": f.task,
        "run": f.run,
        "end": f.run / "unit-finished.json",
    }
    save(scope["self"].call / "hook-binding.json", {"expected_session_id": "current-session"})
    hooks = []
    for i, name in enumerate(["summarize.py", ".validation/receipt.json"]):
        for phase in ["PreToolUse", "PostToolUse"]:
            hooks.append(
                (
                    f.run / (name.replace("/", "-") + phase),
                    dict(
                        tool="Read",
                        hook_event=phase,
                        session_id="current-session",
                        tool_use_id="tool-" + str(i),
                        observed={"path": str(f.task / name), "sha256": sha(f.task / name)},
                    ),
                )
            )
    output = []
    scope.update(hooks=hooks, append=lambda row, refs: output.append(row))
    exec(compile(ast.Module(body=body, type_ignores=[]), core.__file__, "exec"), scope)
    return output


@pytest.mark.parametrize(
    "missing",
    [
        "a",
        "b",
        "c",
        "d",
        "e",
        "f",
        "prefix-only",
        "stale-artifact",
        "staged-grant",
        "duplicate-counter",
        "final-report-phase",
    ],
)
def test_missing_authority_is_ordinary_no_receipt_or_review_read(tmp_path, missing):
    f = authored(tmp_path)
    assert stage.phase_continuation(f.order, f.task, f.run, f.new)
    assert observed_review(f)[0]["event"] == "review-read"
    if missing == "a":
        f.org["decisions"][0]["answered"] = False
        save(f.orgpath, {"context": {"organization": f.org}})
    elif missing == "b":
        f.org["events"][1]["references"] = ["question", "directive"]
        save(f.orgpath, {"context": {"organization": f.org}})
    elif missing == "c":
        f.org["status"] = "needs_user"
        f.org["pending_question"] = "question"
        save(f.orgpath, {"context": {"organization": f.org}})
    elif missing == "d":
        f.order["peer"] = "other-actor"
    elif missing == "e":
        f.original["cwd"] = str(Path(f.original["cwd"]).with_name("not-inspection"))
        native_ref = save(f.native, f.original)
        command = {
            "binding_sha256": sha(f.capture / "hook-binding.json"),
            "native_work_order_sha256": native_ref["sha256"],
        }
        commandref = save(f.capture / "command.json", command)
        ledger = rows(f.run / "provider-ledger.jsonl")
        ledger[0]["raw_refs"][0] = commandref
        (f.run / "provider-ledger.jsonl").write_text("".join(json.dumps(x) + "\n" for x in ledger))
        counters = rows(tmp_path / "counter.jsonl")
        previous = "0" * 64
        for row in counters:
            for reference in row["source_refs"]:
                reference["sha256"] = sha(reference["path"])
            row["prev_sha256"] = previous
            row["record_sha256"] = hashlib.sha256(
                core.canonical_policy({k: v for k, v in row.items() if k != "record_sha256"})
            ).hexdigest()
            previous = row["record_sha256"]
        (tmp_path / "counter.jsonl").write_text("".join(json.dumps(x) + "\n" for x in counters))
    elif missing == "f":
        f.org["policy"]["user_authority"] = False
        save(f.orgpath, {"context": {"organization": f.org}})
    elif missing == "prefix-only":
        f.order["cwd"] = str(Path(f.order["cwd"]).with_name("cto-evaluate-lookalike"))
    elif missing == "final-report-phase":
        value = dict(f.record, logical_phase="cto-final-report")
        save(f.recordpath, value)
    elif missing == "staged-grant":
        manifest = json.loads(Path(f.staged["manifest"]).read_text())
        extra = save(f.run / "oracle-private.json", {"must": "remain private"})
        manifest["readable_inputs"].append({**extra, "kind": "unapproved"})
        save(f.staged["manifest"], manifest)
        f.staged["readable_files"].append(extra["path"])
        save(f.capture / "input-lifecycle.json", f.staged)
    elif missing == "duplicate-counter":
        data = rows(tmp_path / "counter.jsonl")
        extra = dict(data[-1])
        extra["seq"] += 1
        extra["prev_sha256"] = extra["record_sha256"]
        extra["record_sha256"] = hashlib.sha256(
            core.canonical_policy({k: v for k, v in extra.items() if k != "record_sha256"})
        ).hexdigest()
        with (tmp_path / "counter.jsonl").open("a") as out:
            out.write(json.dumps(extra) + "\n")
    else:
        (f.task / "summarize.py").write_text("changed after oracle\n")
    assert stage.phase_continuation(f.order, f.task, f.run, f.new) is None
    outbound, staged = stage.prepare_inputs(f.order, f.task, f.run, "c" * 32)
    assert staged["receipt_exposed"] is False
    assert all(
        x["path"] != str(f.task / ".validation/receipt.json")
        for x in outbound["runtime_inputs"]["readable_inputs"]
    )
    assert observed_review(f) == []
    assert f.org["status"] != "accepted"
    save(
        tmp_path / "ordinary-rejection-observation.json",
        dict(
            case=missing,
            receipt_exposed=False,
            review_read=[],
            native_acceptance_called=False,
            synthetic_unit_evidence=True,
        ),
    )


def test_continuation_same_inputs_chain_and_manifest_binding_golden(tmp_path):
    f = authored(tmp_path)
    counter_before = (
        Path(f.counter.path).read_bytes()
        if hasattr(f.counter, "path")
        else (tmp_path / "counter.jsonl").read_bytes()
    )
    f.counter.note_continuation(f.new, f.reference)
    assert (tmp_path / "counter.jsonl").read_bytes() == counter_before
    outbound, staged = stage.prepare_inputs(f.order, f.task, f.run, f.new)
    assert (
        staged["readable_files"] == f.staged["readable_files"]
        and staged["manifest"] == f.staged["manifest"]
    )
    assert (
        outbound["runtime_inputs"] == f.view["runtime_inputs"] and staged["receipt_exposed"] is True
    )
    assert set(f.record) == stage.CONTINUATION_FIELDS
    assert len(rows(tmp_path / "counter.jsonl")) == 4 and f.counter.snapshot()["run"] == 1
    # Actual unmodified prepare_files emits binding; exact normalized outputs.
    tree = ast.parse(Path(core.__file__).read_text())
    install = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "install")
    prepare = next(
        n for n in install.body if isinstance(n, ast.FunctionDef) and n.name == "prepare_files"
    )
    from executor.runtime.runtime_profile import build

    call = f.run / "private-provider-capture" / f.new
    call.mkdir()
    (call / "runtime-scratch").mkdir()
    private = f.run / "oracle-private"
    private.mkdir()
    cfg = {
        "models": {"wire-cto": "synthetic-fixed-model"},
        "binary": str(tmp_path / "identity-only"),
        "session_env_root": str(tmp_path / "sessions"),
    }
    native = f.run / "state/runtime/cto-invocations" / (f.new + "-wire-cto") / "work-order.json"
    save(native, f.order)
    scope = {
        **core.__dict__,
        "cfg": cfg,
        "candidate": ROOT,
        "task": f.task,
        "private": private,
        "run": f.run,
        "capture": call.parent,
        "build": build,
        "uuid": SimpleNamespace(uuid4=lambda: uuid.UUID("00000000-0000-0000-0000-000000000001")),
    }
    exec(compile(ast.Module(body=[prepare], type_ignores=[]), core.__file__, "exec"), scope)
    scope["prepare_files"](
        call,
        f.order,
        f.new,
        [cfg["binary"], "--print", "--model", "synthetic-fixed-model"],
        {"env": {}},
        native,
    )
    actual = {
        "manifest": json.loads(Path(staged["manifest"]).read_text()),
        "binding": json.loads((call / "hook-binding.json").read_text()),
    }
    actual = json.loads(
        json.dumps(actual).replace(str(tmp_path), "${CASE}").replace(str(ROOT), "${REPO}")
    )
    expected = json.loads((ROOT / "tests/fixtures/executor_continuation_golden.json").read_text())
    assert actual == expected
    assert observed_review(f)[0]["attempt"] == f.new


@pytest.mark.parametrize("case,count,continuations", [("inspection-question", 10, 1)])
def test_in_turn_question_new_attempt_fresh_read_and_native_acceptance(
    tmp_path, case, count, continuations
):
    policy, p, request, out = setup_run(tmp_path, case)
    proc, waiting = invoke(policy, request, out)
    assert (
        proc.returncode == 3
        and waiting["status"] == "decision_required"
        and waiting["options"] == ["stop", "resume"]
    ), waiting
    before = rows(out / "provider-ledger.jsonl")
    oldreads = [r for r in before if r["event"] == "review-read"]
    assert oldreads and waiting["accepted"] is False
    packet = json.loads(Path(waiting["decision_ref"]["path"]).read_text())
    assert packet["phase"] in ("cto-evaluate", "cto-final-report") and packet["resumable"] is True
    answer(out, waiting)
    proc, accepted = invoke(policy, request, out)
    assert proc.returncode == 0 and accepted["accepted"] is True, accepted
    ledger = verify_synthetic(out, accepted, count)
    records = list((out / "phase-continuation").glob("*.json"))
    assert len(records) == continuations
    evalrecord = next(
        x for x in records if json.loads(x.read_text())["logical_phase"] == "cto-evaluate"
    )
    attempt = evalrecord.stem
    row = next(r for r in ledger if r["event"] == "review-read" and r["attempt"] == attempt)
    assert row not in oldreads and row["attempt"] != oldreads[0]["attempt"]
    hooks = [
        json.loads(Path(ref["path"]).read_text())
        for ref in row["raw_refs"]
        if Path(ref["path"]).name.startswith("hook-")
    ]
    current = json.loads(
        (out / "private-provider-capture" / attempt / "hook-binding.json").read_text()
    )
    assert len(hooks) == 4 and {x["session_id"] for x in hooks} == {current["expected_session_id"]}
    assert len({x["tool_use_id"] for x in hooks}) == 2
    for path in records:
        record = json.loads(path.read_text())
        original = out / "private-provider-capture" / record["original_attempt"]
        first = json.loads((original / "input-lifecycle.json").read_text())
        continued = json.loads(
            (out / "private-provider-capture" / path.stem / "input-lifecycle.json").read_text()
        )
        assert (
            continued["readable_files"] == first["readable_files"]
            and continued["manifest"] == first["manifest"]
        )
        counter = next(
            r
            for r in rows(out.parent / "counter.jsonl")
            if r["kind"] == "continuation" and r["attempt_id"] == path.stem
        )
        assert counter["source_refs"] == [dict(path=str(path), sha256=sha(path))]
    native = yaml.safe_load((out / "state/rooms/goal-synthetic-d1/state.yaml").read_text())[
        "context"
    ]["organization"]
    assert native["status"] == "accepted" and native["decisions"][-1]["answered"] is True
    save(
        out / "continuation-acceptance-observation.json",
        dict(
            accepted=accepted,
            continuations=[dict(path=str(x), sha256=sha(x)) for x in records],
            new_review_read=row,
            old_review_read=oldreads,
            model_calls=0,
        ),
    )
    before = (out / "provider-ledger.jsonl").read_bytes()
    proc, again = invoke(policy, request, out)
    assert (
        proc.returncode == 0
        and again["existing"] is True
        and (out / "provider-ledger.jsonl").read_bytes() == before
    )


def test_prior_read_cannot_replace_current_attempt_receipt_read(tmp_path):
    policy, p, request, out = setup_run(tmp_path, "inspection-missing-read")
    proc, waiting = invoke(policy, request, out)
    assert proc.returncode == 3 and waiting["options"] == ["stop", "resume"], waiting
    old = [r for r in rows(out / "provider-ledger.jsonl") if r["event"] == "review-read"]
    assert len(old) == 1
    answer(out, waiting)
    proc, rejected = invoke(policy, request, out)
    assert (
        proc.returncode == 3
        and rejected["accepted"] is False
        and "Current CTO code/oracle receipt Read proof missing" in rejected["question"]
    ), rejected
    continuation = next((out / "phase-continuation").glob("*.json"))
    assert not any(
        r["event"] == "review-read" and r["attempt"] == continuation.stem
        for r in rows(out / "provider-ledger.jsonl")
    )
    assert (
        not (out / "native-final-report.json").exists() and rejected["remaining_owned_pids"] == []
    )
    assert rejected["counter"]["run"] == 9 and rejected["counter"]["pending"] == []
    assert all(
        r["success"] is True and r["stopped"] is True
        for r in rows(out / "provider-ledger.jsonl")
        if r["event"] == "finish"
    )
    before = (out / "provider-ledger.jsonl").read_bytes()
    proc, again = invoke(policy, request, out)
    assert (
        proc.returncode == 3
        and again["accepted"] is False
        and (out / "provider-ledger.jsonl").read_bytes() == before
    )


def test_continuation_writer_requires_no_new_human_input():
    from tests.test_human_touchpoints import inventory

    actual, forbidden = inventory((ROOT / "executor/run.py").read_text())
    assert not forbidden
    writer = next(
        n
        for n in ast.parse((ROOT / "executor/run.py").read_text()).body
        if isinstance(n, ast.FunctionDef) and n.name == "install_continuation_writer"
    )
    assert not any(
        isinstance(n, ast.Call) and ast.unparse(n.func) in ("input", "getpass.getpass")
        for n in ast.walk(writer)
    )
    assert any(x["owner"] == "write" and x["expression"] == "path.exists()" for x in actual)
