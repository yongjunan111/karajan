"""Preserved owned rework; synthetic subprocesses and test-author native facts."""

from pathlib import Path
import ast, copy, hashlib, json, os, re, sys, uuid
from types import SimpleNamespace
import pytest
import yaml
from executor.bridge import provider_bridge_core as core
from tests.test_executor_run import setup_run, invoke, verify_synthetic
from tests.test_executor_policy import resave

ROOT = Path(__file__).resolve().parents[1]


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def save(p, d):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(yaml.safe_dump(d, sort_keys=False))


def native_fixture(tmp):
    run = tmp / "run"
    task = run / "task"
    task.mkdir(parents=True)
    target = task / "summarize.py"
    target.write_text("test-author predecessor bytes\n")
    attempt = "b" * 32
    source_attempt = "a" * 32
    hid = "goal-fixture-dev-fix"
    source = "goal-fixture-dev-old"
    marker = {
        "root": "goal-fixture",
        "team": "dev",
        "parent": "goal-fixture-dev-lead",
        "scope": "member",
        "owned_files": ["summarize.py"],
        "rework_depth": 1,
    }
    current = {
        "handoff": {"id": hid, "to": "member"},
        "task": {"description": "test-author successor"},
        "execution": {
            "hierarchy": marker,
            "cto": {"runtime": {"state": "started", "attempt_id": attempt}},
        },
        "rework": {"source_handoff": source, "inspection_source_sha256": "c" * 64},
    }
    old = {
        "handoff": {"id": source, "to": "member"},
        "execution": {
            "hierarchy": dict(marker, rework_depth=0),
            "cto": {
                "runtime": {
                    "state": "returned",
                    "attempt_id": source_attempt,
                    "result": {"status": "success", "exit_code": 0},
                }
            },
        },
        "internal_review": {"outcome": "rework", "inspection": {"receipt_sha256": "c" * 64}},
        "rework_children": [hid],
    }
    event = {
        "id": "goal-fixture-e1",
        "kind": "member_rework_assigned",
        "handoff": hid,
        "references": [source],
        "details": {"rework": current["rework"], "owned_files": ["summarize.py"]},
    }
    root = {
        "context": {
            "organization": {
                "teams": {"dev": {"children": [hid], "handoff": marker["parent"]}},
                "events": [event],
            }
        }
    }
    paths = {
        "current": run / "state/handoffs" / (hid + ".yaml"),
        "source": run / "state/handoffs" / (source + ".yaml"),
        "root": run / "state/rooms/goal-fixture/state.yaml",
    }
    for key, d in [("current", current), ("source", old), ("root", root)]:
        save(paths[key], d)
    order = {
        "handoff_id": hid,
        "cwd": str(task),
        "peer": "member",
        "task": copy.deepcopy(current["task"]),
        "execution": copy.deepcopy(current["execution"]),
    }
    rows = [
        {
            "event": "worker-artifact",
            "attempt": source_attempt,
            "path": str(target),
            "sha256": sha(target),
        }
    ]
    capture = run / "private-provider-capture"
    call = capture / attempt
    call.mkdir(parents=True)
    return {
        "run": run,
        "task": task,
        "target": target,
        "attempt": attempt,
        "order": order,
        "rows": rows,
        "paths": paths,
        "current": current,
        "source": old,
        "root": root,
        "call": call,
        "capture": capture,
    }


@pytest.mark.parametrize(
    "missing", ["event", "source", "version", "owned", "history", "strict", "yaml"]
)
def test_missing_native_rework_condition_refuses_before_preservation(
    tmp_path, monkeypatch, missing
):
    f = native_fixture(tmp_path)
    calls = []

    def no_process(*a, **kw):
        calls.append(a)
        raise AssertionError("No process for refused native rework")

    monkeypatch.setattr(core.subprocess, "Popen", no_process)
    if missing == "event":
        f["root"]["context"]["organization"]["events"] = []
        save(f["paths"]["root"], f["root"])
    elif missing == "source":
        f["current"].pop("rework")
        save(f["paths"]["current"], f["current"])
    elif missing == "version":
        f["target"].write_text("Changed after recorded predecessor\n")
    elif missing == "owned":
        f["order"]["execution"]["hierarchy"]["owned_files"] = ["summarize.py", "other.py"]
    elif missing == "history":
        f["rows"] = []
    elif missing == "yaml":
        f["paths"]["root"].write_text("context: [unterminated\n")
    else:
        f["source"]["execution"]["cto"]["runtime"]["state"] = "failed"
        save(f["paths"]["source"], f["source"])
    before = f["target"].read_bytes()
    with pytest.raises(PermissionError, match="^No overwrite/rework scope in first scenario$"):
        core.rework_scope(f["order"], f["task"], f["run"], f["attempt"], f["rows"], 1)
    assert (
        f["target"].read_bytes() == before and not (f["run"] / "evidence").exists() and calls == []
    )


def preserved(tmp):
    f = native_fixture(tmp)
    scope = core.rework_scope(f["order"], f["task"], f["run"], f["attempt"], f["rows"], 1)
    proof = core.preserve_rework(scope, f["call"], f["run"])
    refs = [
        {"path": str(p), "sha256": sha(p)}
        for p in [f["call"] / "rework-predecessor.json", f["call"] / "rework-lineage.json"]
    ]
    event = {"event": "rework-predecessor", **proof, "raw_refs": refs}
    return f, proof, event


@pytest.mark.parametrize("missing", ["ledger", "copy", "receipt", "current-version"])
def test_preserved_bytes_event_and_last_moment_version_are_required(tmp_path, missing):
    f, proof, event = preserved(tmp_path)
    before = Path(proof["path"]).read_bytes()
    rows = [event]
    if missing == "ledger":
        rows = []
    elif missing == "copy":
        Path(proof["path"]).write_bytes(b"Changed test-author preserved copy")
    elif missing == "receipt":
        (f["call"] / "rework-predecessor.json").write_text("{}")
    else:
        f["target"].write_bytes(b"Changed test-author live target")
    with pytest.raises(PermissionError, match="^No overwrite/rework scope in first scenario$"):
        core.confirm_rework(proof, f["call"], rows)
    if missing != "copy":
        assert Path(proof["path"]).read_bytes() == before


def ledger_fixture(tmp):
    f, proof, event = preserved(tmp)
    anchor = f["capture"] / "test-author.json"
    anchor.write_text("{}")
    refs = [{"path": str(anchor), "sha256": sha(anchor)}]
    common = {"candidate_sha256": "d" * 64, "synthetic": True, "raw_refs": refs}
    old = f["rows"][0]["attempt"]
    new = f["attempt"]
    rows = [
        dict(common, event="start", attempt=old),
        dict(common, event="finish", attempt=old, seconds=1, success=True, stopped=True),
        dict(common, **f["rows"][0]),
        dict(event, candidate_sha256="d" * 64, synthetic=True),
        dict(common, event="start", attempt=new),
        dict(common, event="finish", attempt=new, seconds=1, success=True, stopped=True),
    ]
    return f, proof, rows


def test_predecessor_event_keeps_old_bytes_after_owned_overwrite(tmp_path):
    from executor.bridge.evidence_contract import validate

    f, proof, rows = ledger_fixture(tmp_path)
    before = f["target"].read_bytes()
    f["target"].write_text("new successor bytes\n")
    assert (
        validate(
            rows,
            f["capture"],
            "d" * 64,
            limits={"per_run_sessions": 2, "per_call_seconds": 2},
            require_real=False,
        )["sessions"]
        == 2
    )
    assert Path(proof["path"]).read_bytes() == before and sha(proof["path"]) == rows[3][
        "sha256"
    ] != sha(f["target"])


@pytest.mark.parametrize(
    "invalid", ["copy-drift", "wrong-path", "orphan", "duplicate", "source-attempt", "raw-drift"]
)
def test_rework_event_invalidity_is_not_accepted(tmp_path, invalid):
    from executor.bridge.evidence_contract import validate, InvalidEvidence

    f, proof, rows = ledger_fixture(tmp_path)
    if invalid == "copy-drift":
        Path(proof["path"]).write_text("drift")
    elif invalid == "wrong-path":
        rows[3]["path"] = str(f["target"])
    elif invalid == "orphan":
        rows = rows[:4]
    elif invalid == "duplicate":
        rows.insert(4, dict(rows[3]))
    elif invalid == "source-attempt":
        p = f["call"] / "rework-predecessor.json"
        d = json.loads(p.read_text())
        d["source_attempt"] = "e" * 32
        p.write_text(json.dumps(d))
        rows[3]["raw_refs"][0]["sha256"] = sha(p)
    else:
        (f["call"] / "rework-lineage.json").write_text("{}")
    with pytest.raises(InvalidEvidence):
        validate(
            rows,
            f["capture"],
            "d" * 64,
            limits={"per_run_sessions": 2, "per_call_seconds": 2},
            require_real=False,
        )


@pytest.mark.parametrize(
    "case,count,status",
    [
        ("rework-success", 13, "DRY_RUN_ACCEPTED"),
        ("rework-repeat", 10, "decision_required"),
        ("rework-outside", 9, "decision_required"),
    ],
)
def test_real_synthetic_rework_flow_preserves_and_obeys_policy(tmp_path, case, count, status):
    policy, p, request, out = setup_run(tmp_path, case)
    p["retry"]["member_rework_max"] = 3 if case == "rework-repeat" else 1
    resave(policy, p)
    proc, result = invoke(policy, request, out)
    assert proc.returncode == (0 if status == "DRY_RUN_ACCEPTED" else 3), result
    assert result["status"] == status and result["accepted"] == (status == "DRY_RUN_ACCEPTED")
    ledger = verify_synthetic(out, result, count)
    predecessors = [r for r in ledger if r["event"] == "rework-predecessor"]
    assert len(predecessors) == 1
    predecessor = predecessors[0]
    data = Path(predecessor["path"]).read_bytes()
    assert sha(predecessor["path"]) == predecessor["sha256"]
    assert (
        data
        == json.loads((ROOT / "tests/fixtures/executor_run_scenario.json").read_text())[
            "bad_code"
        ].encode()
    )
    assert not (out / "task/other.py").exists() and result["remaining_owned_pids"] == []
    state = yaml.safe_load((out / "state/runtime/host-sessions/synthetic-d1.yaml").read_text())
    root = yaml.safe_load((out / "state/rooms" / state["root_room"] / "state.yaml").read_text())
    events = root["context"]["organization"]["events"]
    assignment = [e for e in events if e["kind"] == "member_rework_assigned"]
    assert len(assignment) == 1 and predecessor["source_handoff"] in assignment[0]["references"]
    if case == "rework-success":
        assert data != (out / "task/summarize.py").read_bytes() and result["oracle"][
            "candidate_sha256"
        ] == sha(out / "task/summarize.py")
        assert any(
            r.get("event") == "review-read"
            and r["oracle_receipt_sha256"] == sha(out / "task/.validation/receipt.json")
            for r in ledger
        )
        assert json.loads((out / "native-final-report.json").read_text())["accepted"] is True
    elif case == "rework-repeat":
        assert (
            result["question"] == "Same cause consecutive rework limit reached"
            and not (out / "task/.validation/receipt.json").exists()
        )
        assert not any(k.startswith("lead-rework-delegate-2") for k in state["turns"])
    else:
        assert (
            not (out / "native-final-report.json").exists()
            and not (out / "task/.validation/receipt.json").exists()
        )
        assert data == (out / "task/summarize.py").read_bytes()
        finished = [
            json.loads(p.read_text())
            for p in (out / "private-provider-capture").glob("*/finished.json")
        ]
        assert any(r["success"] is False and r["hook_denials"] for r in finished)
    (tmp_path / "rework-acceptance-observation.json").write_text(
        json.dumps(
            {
                "test_author": True,
                "case": case,
                "starts": count,
                "result": result,
                "predecessor": predecessor,
                "copy_sha256": sha(predecessor["path"]),
                "assignment_event": assignment[0],
            },
            indent=2,
        )
    )


@pytest.mark.skipif(
    sys.platform != "darwin",
    reason="golden profile follows macOS directory order; the executor runs only on macOS",
)
@pytest.mark.parametrize("rework", [False, True])
def test_rework_profile_exact_golden_preserves_all_other_rules(tmp_path, rework):
    from executor.runtime.runtime_profile import build

    golden = json.loads((ROOT / "tests/fixtures/executor_prepare_rework_golden.json").read_text())
    task = tmp_path / "run/task"
    task.mkdir(parents=True)
    (task / "REQUIREMENTS.md").write_text("Synthetic rework requirements\n")
    (task / "summarize.py").write_text("Synthetic predecessor\n")
    (task / "other.txt").write_text("Protected other file\n")
    run = task.parent
    capture = run / "private-provider-capture"
    call = capture / ("b" * 32)
    call.mkdir(parents=True)
    (call / "runtime-scratch").mkdir()
    private = run / "oracle-private"
    private.mkdir()
    cfg = {
        "models": {"fixture": "synthetic-fixed-model"},
        "binary": str(tmp_path / "synthetic-bin/claude"),
        "session_env_root": str(tmp_path / "synthetic-session-env"),
    }
    order = {
        "peer": "fixture",
        "cwd": str(task),
        "task": {"description": "Synthetic rework golden"},
        "execution": {},
    }
    work = call / "native-work-order.json"
    work.write_text(json.dumps(order, indent=2))
    tree = ast.parse(Path(core.__file__).read_text())
    install = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "install")
    prepare = next(
        n for n in install.body if isinstance(n, ast.FunctionDef) and n.name == "prepare_files"
    )
    ns = {
        **core.__dict__,
        "cfg": cfg,
        "candidate": ROOT,
        "task": task,
        "private": private,
        "run": run,
        "capture": capture,
        "build": build,
        "uuid": SimpleNamespace(uuid4=lambda: uuid.UUID("00000000-0000-0000-0000-000000000001")),
    }
    exec(compile(ast.Module(body=[prepare], type_ignores=[]), core.__file__, "exec"), ns)
    argv, kw, _ = ns["prepare_files"](
        call,
        order,
        "b" * 32,
        [
            cfg["binary"],
            "--print",
            "--model",
            "synthetic-fixed-model",
            "--allowedTools",
            "Read,Write",
        ],
        {"env": {"DISABLE_AUTOUPDATER": "1", "DISABLE_UPDATES": "1"}},
        work,
        rework={"target": str(task / "summarize.py")} if rework else None,
    )

    def render(value):
        return (
            value.replace("${CASE_REGEX_JSON}", json.dumps(re.escape(str(tmp_path)))[1:-1])
            .replace("${CASE}", str(tmp_path))
            .replace("${REPO}", str(ROOT))
            .replace("${HOME}", str(Path.home()))
            .replace("${PYTHON}", sys.executable)
            # The golden was recorded as uid 501; the profile names the current user's dirs.
            .replace("/claude-501", f"/claude-{os.getuid()}")
        )

    binding = render(golden["binding"]).encode()
    assert (call / "hook-binding.json").read_bytes() == binding
    assert (call / "settings.json").read_bytes() == render(golden["settings"]).replace(
        "${BINDING_SHA}", hashlib.sha256(binding).hexdigest()
    ).encode()
    assert (call / "role.sb").read_bytes() == render(
        golden["rework_profile" if rework else "no_exception_profile"]
    ).encode()
    assert argv == [render(x) for x in golden["argv"]] and kw["env"] == {
        k: render(v) for k, v in golden["env"].items()
    }
