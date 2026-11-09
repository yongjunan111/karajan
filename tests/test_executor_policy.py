"""Signed local content bindings and append-only admission accounting, no model."""

from pathlib import Path
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor
import copy
import hashlib
import json
import pytest
from executor.bridge.provider_bridge_core import BudgetCounters, load_policy, policy_digest


def write_policy(root, binary, *, mode="dry_run"):
    root = Path(root)
    p = {
        "version": 1,
        "mode": mode,
        "approval": {
            "by": "test-author",
            "at": datetime.now(timezone.utc).isoformat(),
            "policy_sha256": "",
        },
        "execution_profile": "d1-development-v1",
        "live": {
            "enabled": mode == "live",
            "binary": {
                "path": str(binary),
                "sha256": hashlib.sha256(Path(binary).read_bytes()).hexdigest(),
            },
            "models": {k: "synthetic-model" for k in ["cto", "lead", "member"]},
        },
        "auth": {"max_age_minutes": 60},
        "budget": {
            "per_run_sessions": 3,
            "per_goal_sessions": 9,
            "total_sessions": 12,
            "counters_path": str(root / "counter.jsonl"),
            "baseline_refs": [],
        },
        "limits": {"per_call_seconds": 180, "overall_seconds": 1800, "max_tool_failures": 3},
        "retry": {"member_rework_max": 0, "same_cause_consecutive_max": 2},
        "validation": {"oracle": {"path": None, "sha256": None}},
    }
    p["approval"]["policy_sha256"] = policy_digest(p)
    path = root / "signed-policy.json"
    path.write_text(json.dumps(p, indent=2))
    return path, p


def resave(path, p):
    p["approval"]["policy_sha256"] = policy_digest(p)
    path.write_text(json.dumps(p))


@pytest.fixture
def signed(tmp_path):
    binary = tmp_path / "identity-only"
    binary.write_text("test-author, never execute this identity\n")
    return write_policy(tmp_path, binary)


def test_exact_signed_policy_and_source_hash(signed):
    path, p = signed
    assert load_policy(path, hashlib.sha256(path.read_bytes()).hexdigest()) == p
    assert p["approval"]["policy_sha256"] == policy_digest(p)


@pytest.mark.parametrize(
    "field,value",
    [
        ("per_call_seconds", 181),
        ("overall_seconds", 1801),
        ("max_tool_failures", 4),
        ("per_call_seconds", True),
        ("overall_seconds", 0),
    ],
)
def test_limits_cannot_be_missing_weak_or_coerced(signed, field, value):
    path, p = signed
    p["limits"][field] = value
    resave(path, p)
    with pytest.raises(ValueError, match="limit"):
        load_policy(path)


@pytest.mark.parametrize("change", ["hash", "unknown", "profile", "mode", "timestamp", "missing"])
def test_policy_rejection_before_any_execution(signed, change):
    path, p = signed
    if change == "hash":
        p["approval"]["policy_sha256"] = "f" * 64
    elif change == "unknown":
        p["extra"] = 1
    elif change == "profile":
        p["execution_profile"] = "unreviewed"
    elif change == "mode":
        p["live"]["enabled"] = True
    elif change == "timestamp":
        p["approval"]["at"] = "2020-01-01"
    else:
        p["limits"].pop("overall_seconds")
    if change != "hash":
        p["approval"]["policy_sha256"] = policy_digest(p)
    path.write_text(json.dumps(p))
    with pytest.raises(ValueError):
        load_policy(path)


def test_policy_duplicate_keys_and_source_drift(signed):
    path, p = signed
    old = hashlib.sha256(path.read_bytes()).hexdigest()
    path.write_text("version: 1\nversion: 1\n")
    with pytest.raises(ValueError, match="Duplicate"):
        load_policy(path)
    with pytest.raises(ValueError, match="source hash"):
        load_policy(path, old)


def admission_file(root, count, name="admissions.jsonl", goal="d1-summarize"):
    path = root / name
    path.write_text(
        "".join(
            json.dumps(
                {
                    "monotonic": i + 1,
                    "actor": "fixture-member",
                    "native": str(root / ("attempt-" + str(i))),
                }
            )
            + "\n"
            for i in range(count)
        )
    )
    return {
        "path": str(path),
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "rows": count,
        "goal_id": goal,
        "run_id": name,
    }


def counter(root, refs=()):
    c = BudgetCounters(root / "counter.jsonl", "d1-summarize", "new-run", "a" * 64)
    c.initialize(list(refs))
    return c


def outcome(root):
    p = root / "finished.json"
    p.write_text(json.dumps({"success": False, "stopped": True}))
    return [{"path": str(p), "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}]


def test_baseline_rows_and_unmapped_are_consumed_without_rewrite(tmp_path):
    ref = admission_file(tmp_path, 3, goal="ambiguous")
    before = Path(ref["path"]).read_bytes()
    c = counter(tmp_path, [ref])
    assert c.snapshot() == {"run": 0, "goal": 3, "total": 3, "pending": []}
    records = [json.loads(x) for x in c.path.read_text().splitlines()]
    assert records[0]["goal_id"] == "unmapped"
    assert Path(ref["path"]).read_bytes() == before


@pytest.mark.parametrize("scope", ["run", "goal", "total"])
def test_each_scope_really_prevents_reservation(tmp_path, scope):
    refs = [admission_file(tmp_path, 1)] if scope != "run" else []
    c = counter(tmp_path, refs)
    limits = {"per_run_sessions": 3, "per_goal_sessions": 9, "total_sessions": 12}
    if scope == "run":
        limits["per_run_sessions"] = 1
        c.reserve("first", limits, [])
        c.note_outcome("first", outcome(tmp_path))
    elif scope == "goal":
        limits["per_goal_sessions"] = 1
    else:
        limits["total_sessions"] = 1
    before = c.path.read_bytes()
    with pytest.raises(PermissionError, match=scope + " provider session budget"):
        c.reserve("next", limits, [])
    assert c.path.read_bytes() == before


def test_failed_outcome_does_not_refund_or_replay(tmp_path):
    c = counter(tmp_path)
    caps = {"per_run_sessions": 3, "per_goal_sessions": 9, "total_sessions": 12}
    c.reserve("first", caps, [])
    c.note_outcome("first", outcome(tmp_path))
    before = c.path.read_bytes()
    c.note_outcome("first", outcome(tmp_path))
    assert c.path.read_bytes() == before
    assert c.snapshot()["total"] == 1
    with pytest.raises(PermissionError, match="duplicate"):
        c.reserve("first", caps, [])


def test_pending_and_concurrent_admission_have_no_second_launch(tmp_path):
    c = counter(tmp_path)
    caps = {"per_run_sessions": 1, "per_goal_sessions": 1, "total_sessions": 1}

    def reserve(i):
        try:
            c.reserve(str(i), caps, [])
            return "reserved"
        except PermissionError:
            return "blocked"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(reserve, range(2)))
    assert sorted(results) == ["blocked", "reserved"] and c.snapshot()["total"] == 1
    assert len(c.snapshot()["pending"]) == 1


@pytest.mark.parametrize("kind", ["source", "chain", "tail", "duplicate-baseline", "row-count"])
def test_corrupt_counter_or_baseline_fails_closed(tmp_path, kind):
    ref = admission_file(tmp_path, 2)
    if kind == "duplicate-baseline":
        with pytest.raises(ValueError, match="Duplicate"):
            counter(tmp_path, [ref, ref])
        return
    if kind == "row-count":
        ref["rows"] = 1
        with pytest.raises(ValueError, match="count"):
            counter(tmp_path, [ref])
        return
    c = counter(tmp_path, [ref])
    if kind == "source":
        Path(ref["path"]).write_text("{}\n")
    elif kind == "tail":
        with c.path.open("a") as f:
            f.write("{")
    else:
        row = json.loads(c.path.read_text().splitlines()[0])
        row["goal_id"] = "changed"
        c.path.write_text(json.dumps(row) + "\n")
    with pytest.raises((ValueError, json.JSONDecodeError)):
        c.snapshot()


def test_same_baseline_is_not_counted_twice(tmp_path):
    ref = admission_file(tmp_path, 2)
    c = counter(tmp_path, [ref])
    before = c.path.read_bytes()
    c.initialize([ref])
    assert c.path.read_bytes() == before and c.snapshot()["goal"] == 2


@pytest.mark.parametrize("mode,include_fake", [("live", True), ("dry_run", False)])
def test_install_mode_binding_rejects_before_counter_or_process(
    signed, mode, include_fake, tmp_path
):
    from executor.bridge.provider_bridge_core import install

    path, p = signed
    p["mode"] = mode
    p["live"]["enabled"] = mode == "live"
    resave(path, p)
    cfg = {
        "policy_ref": {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()},
        "goal_id": "d1-summarize",
        "binary": p["live"]["binary"]["path"],
        "binary_sha256": p["live"]["binary"]["sha256"],
        "models": {"fixture": "synthetic-model"},
    }
    if include_fake:
        cfg["dry_run_binary"] = str(tmp_path / "fake")
    config = tmp_path / "bridge.json"
    config.write_text(json.dumps(cfg))
    with pytest.raises(PermissionError, match="Live/synthetic bridge mixed"):
        install(config)
    assert not Path(p["budget"]["counters_path"]).exists()
    assert not (tmp_path / "provider-admissions.jsonl").exists()


@pytest.mark.parametrize("maximum", [0, 1, 3])
def test_reviewed_rework_policy_limit_is_explicit(signed, maximum):
    path, p = signed
    p["retry"]["member_rework_max"] = maximum
    resave(path, p)
    assert load_policy(path)["retry"]["member_rework_max"] == maximum


@pytest.mark.parametrize("operation", ["initialize", "reserve", "snapshot"])
def test_missing_final_lf_rejected_before_any_counter_append(tmp_path, operation):
    c = counter(tmp_path)
    before = c.path.read_bytes()[:-1]
    c.path.write_bytes(before)
    with pytest.raises(ValueError, match="incomplete tail: LF"):
        if operation == "initialize":
            c.initialize([])
        elif operation == "reserve":
            c.reserve(
                "not-launched",
                {"per_run_sessions": 3, "per_goal_sessions": 9, "total_sessions": 12},
                [],
            )
        else:
            c.snapshot()
    assert c.path.read_bytes() == before


def test_live_history_requires_verified_admissions_and_preserves_failed_consumption(tmp_path):
    ref = admission_file(tmp_path, 26)
    c = BudgetCounters(
        tmp_path / "historical-counter.jsonl",
        "d1-summarize",
        "live-new",
        "a" * 64,
        require_history=True,
    )
    assert not c.path.exists()
    c.validate_history([ref])
    assert not c.path.exists()
    c.initialize([ref])
    before = c.path.read_bytes()
    c.validate_history([])
    assert c.path.read_bytes() == before
    assert c.snapshot() == {"run": 0, "goal": 26, "total": 26, "pending": []}
    assert min(15, 40 - c.snapshot()["goal"], 50 - c.snapshot()["total"]) == 14
    c.reserve("failed", {"per_run_sessions": 15, "per_goal_sessions": 40, "total_sessions": 50}, [])
    c.note_outcome("failed", outcome(tmp_path))
    assert c.snapshot() == {"run": 1, "goal": 27, "total": 27, "pending": []}
    data = c.path.read_bytes()
    c.initialize([ref])
    assert c.path.read_bytes() == data
    assert all(line.endswith(b"\n") for line in data.splitlines(keepends=True))


@pytest.mark.parametrize("operation", ["initialize", "reserve", "snapshot"])
def test_live_counter_zero_history_never_mutates_or_reserves(tmp_path, operation):
    path = tmp_path / "live-counter.jsonl"
    path.write_bytes(b"")
    c = BudgetCounters(path, "d1-summarize", "live-new", "a" * 64, require_history=True)
    with pytest.raises(ValueError, match="historical admission baseline required"):
        if operation == "initialize":
            c.initialize([])
        elif operation == "reserve":
            c.reserve(
                "never-launched",
                {"per_run_sessions": 3, "per_goal_sessions": 9, "total_sessions": 12},
                [],
            )
        else:
            c.snapshot()
    assert path.read_bytes() == b""


def validator_rows(root, count, seconds):
    capture = root / "evidence-capture"
    capture.mkdir()
    rows = []
    for i in range(count):
        proof = capture / (str(i) + ".json")
        proof.write_text(json.dumps({"test_author": True, "component_fixture": i}))
        r = {"path": str(proof), "sha256": hashlib.sha256(proof.read_bytes()).hexdigest()}
        rows.extend(
            [
                {
                    "event": "start",
                    "attempt": "attempt-" + str(i),
                    "candidate_sha256": "a" * 64,
                    "synthetic": True,
                    "raw_refs": [r],
                },
                {
                    "event": "finish",
                    "attempt": "attempt-" + str(i),
                    "candidate_sha256": "a" * 64,
                    "synthetic": True,
                    "raw_refs": [r],
                    "seconds": seconds,
                    "success": True,
                    "stopped": True,
                },
            ]
        )
    return capture, rows


@pytest.mark.parametrize("n", [3, 11, 12, 14, 15])
def test_same_signed_policy_cap_controls_reserve_and_ledger(tmp_path, monkeypatch, n):
    from executor.bridge.evidence_contract import validate, InvalidEvidence
    from executor.bridge import provider_bridge_core as core

    binary = tmp_path / "identity-only"
    binary.write_text("test-author identity, never executed")
    policy, p = write_policy(tmp_path, binary)
    p["budget"].update(per_run_sessions=n, per_goal_sessions=2 * n, total_sessions=3 * n)
    p["limits"]["per_call_seconds"] = 3
    resave(policy, p)
    approved = load_policy(policy)
    limits = {
        "per_run_sessions": approved["budget"]["per_run_sessions"],
        "per_call_seconds": approved["limits"]["per_call_seconds"],
    }
    capture, allrows = validator_rows(tmp_path, n + 1, limits["per_call_seconds"])
    ledger = tmp_path / "provider-ledger-test-only.jsonl"
    ledger.write_bytes(b"")
    c = BudgetCounters(
        Path(approved["budget"]["counters_path"]),
        "d1-summarize",
        "test-only",
        approved["approval"]["policy_sha256"],
    )
    c.initialize([])
    simulated_starts = []
    unexpected_processes = []

    def no_process(*args, **kwargs):
        unexpected_processes.append(args)
        raise AssertionError("Component admission/validator test must not spawn")

    monkeypatch.setattr(core.subprocess, "Popen", no_process)

    def reserve_then_record(index):
        pair = allrows[index * 2 : index * 2 + 2]
        c.reserve(pair[0]["attempt"], approved["budget"], pair[0]["raw_refs"])
        simulated_starts.append(pair[0]["attempt"])
        with ledger.open("a") as out:
            for row in pair:
                out.write(json.dumps(row) + "\n")
        c.note_outcome(pair[0]["attempt"], pair[1]["raw_refs"])

    for i in range(n):
        reserve_then_record(i)
    rows = [json.loads(line) for line in ledger.read_text().splitlines()]
    observed = validate(rows, capture, "a" * 64, limits=limits, require_real=False)
    assert observed == {"sessions": n, "raw_refs": 2 * n, "all_finished": True}
    before_counter = c.path.read_bytes()
    before_ledger = ledger.read_bytes()
    with pytest.raises(PermissionError, match="run provider session budget exhausted"):
        reserve_then_record(n)
    assert (
        c.path.read_bytes() == before_counter
        and ledger.read_bytes() == before_ledger
        and len(simulated_starts) == n
        and unexpected_processes == []
    )
    with pytest.raises(InvalidEvidence, match="Session cap"):
        validate(allrows, capture, "a" * 64, limits=limits, require_real=False)
    (tmp_path / "policy-cap-observation.json").write_text(
        json.dumps(
            {
                "test_author": True,
                "policy": {
                    "path": str(policy),
                    "sha256": hashlib.sha256(policy.read_bytes()).hexdigest(),
                },
                "limits": limits,
                "n_completed_ledger": observed,
                "n_plus_one_reserve_rejected_before_record": True,
                "persisted_starts": len(simulated_starts),
                "injected_n_plus_one_ledger_rejected": True,
                "actual_processes": unexpected_processes,
            },
            indent=2,
        )
    )


@pytest.mark.parametrize("limit", [0.25, 3, 180])
def test_call_seconds_bound_is_exact_policy_value(tmp_path, limit):
    from executor.bridge.evidence_contract import validate, InvalidEvidence

    capture, rows = validator_rows(tmp_path, 1, limit)
    limits = {"per_run_sessions": 1, "per_call_seconds": limit}
    assert validate(rows, capture, "a" * 64, limits=limits, require_real=False)["sessions"] == 1
    rows[1]["seconds"] = limit + 0.01
    with pytest.raises(InvalidEvidence, match="Timeout/failure/stop unproven"):
        validate(rows, capture, "a" * 64, limits=limits, require_real=False)


def test_validator_limits_keyword_has_no_default(tmp_path):
    import inspect
    from executor.bridge.evidence_contract import validate

    assert inspect.signature(validate).parameters["limits"].default is inspect.Parameter.empty
    with pytest.raises(TypeError):
        validate([], tmp_path, "a" * 64)


@pytest.mark.parametrize(
    "limits",
    [
        None,
        {},
        {"per_run_sessions": 1},
        {"per_call_seconds": 3},
        {"per_run_sessions": 1, "per_call_seconds": 3, "extra": 1},
        {"per_run_sessions": True, "per_call_seconds": 3},
        {"per_run_sessions": 0, "per_call_seconds": 3},
        {"per_run_sessions": -1, "per_call_seconds": 3},
        {"per_run_sessions": 1.5, "per_call_seconds": 3},
        {"per_run_sessions": "3", "per_call_seconds": 3},
        {"per_run_sessions": 1, "per_call_seconds": True},
        {"per_run_sessions": 1, "per_call_seconds": 0},
        {"per_run_sessions": 1, "per_call_seconds": -1},
        {"per_run_sessions": 1, "per_call_seconds": float("nan")},
        {"per_run_sessions": 1, "per_call_seconds": float("inf")},
        {"per_run_sessions": 1, "per_call_seconds": "3"},
    ],
)
def test_validator_rejects_absent_or_invalid_policy_limits(tmp_path, limits):
    from executor.bridge.evidence_contract import validate, InvalidEvidence

    with pytest.raises(InvalidEvidence, match="policy .*limit"):
        validate([], tmp_path, "a" * 64, limits=limits)


@pytest.mark.parametrize(
    "change,reason",
    [
        ("candidate", "Candidate drift"),
        ("duplicate", "Duplicate reservation"),
        ("missing-finish", "Uncertain provider call"),
        ("unknown-finish", "Unknown/duplicate completion"),
        ("failed", "Timeout/failure/stop unproven"),
        ("stop", "Timeout/failure/stop unproven"),
        ("missing-raw", "No underlying evidence"),
        ("raw-drift", "Raw evidence absent/drift/outside capture"),
        ("outside", "Raw evidence absent/drift/outside capture"),
        ("synthetic", "Real receipt required"),
        ("unfinished-artifact", "Artifact/read lacks completed native attempt"),
        ("nan", "Timeout/failure/stop unproven"),
        ("bool-seconds", "Timeout/failure/stop unproven"),
    ],
)
def test_other_evidence_rules_still_reject_beyond_old_eleven(tmp_path, change, reason):
    from executor.bridge.evidence_contract import validate, InvalidEvidence

    capture, rows = validator_rows(tmp_path, 12, 3)
    require_real = False
    if change == "candidate":
        rows[0]["candidate_sha256"] = "b" * 64
    elif change == "duplicate":
        rows.append(dict(rows[0]))
    elif change == "missing-finish":
        rows.pop()
    elif change == "unknown-finish":
        rows.append(dict(rows[-1], attempt="unknown"))
    elif change == "failed":
        rows[-1]["success"] = False
    elif change == "stop":
        rows[-1]["stopped"] = False
    elif change == "missing-raw":
        rows[0]["raw_refs"] = []
    elif change == "raw-drift":
        Path(rows[0]["raw_refs"][0]["path"]).write_text("changed test-author proof")
    elif change == "outside":
        p = tmp_path / "outside.json"
        p.write_text("{}")
        rows[0]["raw_refs"] = [
            {"path": str(p), "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
        ]
    elif change == "synthetic":
        require_real = True
    elif change == "unfinished-artifact":
        rows.append(dict(rows[0], event="worker-artifact", attempt="unfinished"))
    elif change == "nan":
        rows[-1]["seconds"] = float("nan")
    else:
        rows[-1]["seconds"] = True
    with pytest.raises(InvalidEvidence, match=reason):
        validate(
            rows,
            capture,
            "a" * 64,
            limits={"per_run_sessions": 14, "per_call_seconds": 3},
            require_real=require_real,
        )
