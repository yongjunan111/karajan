from pathlib import Path
import json, os, sys, subprocess, hashlib, uuid, time, threading, fcntl, shlex, re


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def save(p, value):
    with Path(p).open("w") as stream:
        stream.write(json.dumps(value, indent=2))
        stream.flush()
        os.fsync(stream.fileno())


def canonical_policy(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def policy_digest(value):
    import copy

    value = copy.deepcopy(value)
    value["approval"].pop("policy_sha256", None)
    return hashlib.sha256(canonical_policy(value)).hexdigest()


def load_policy(path, expected_sha256=None):
    import yaml
    from datetime import datetime, timezone, timedelta

    class UniqueLoader(yaml.SafeLoader):
        pass

    def mapping(loader, node):
        out = {}
        for key, value in node.value:
            k = loader.construct_object(key)
            if k in out:
                raise ValueError("Duplicate policy key")
            out[k] = loader.construct_object(value)
        return out

    UniqueLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, mapping)
    path = Path(path)
    if not path.is_absolute() or path.is_symlink():
        raise ValueError("Explicit regular policy path required")
    raw = path.read_bytes()
    if (
        len(raw) > 1048576
        or expected_sha256 is not None
        and hashlib.sha256(raw).hexdigest() != expected_sha256
    ):
        raise ValueError("Policy source hash changed")
    p = yaml.load(raw, Loader=UniqueLoader)

    def exact(v, keys):
        if not isinstance(v, dict) or set(v) != set(keys.split()):
            raise ValueError("Exact policy fields required: " + keys)

    def positive(v, maximum=None):
        if type(v) is not int or v < 1 or maximum is not None and v > maximum:
            raise ValueError("Policy limit invalid or looser than reviewed safety")

    exact(p, "version mode approval execution_profile live auth budget limits retry validation")
    if (
        p["version"] != 1
        or type(p["version"]) is not int
        or p["execution_profile"] != "d1-development-v1"
    ):
        raise ValueError("Unsupported policy/profile")
    exact(p["approval"], "by at policy_sha256")
    if (
        not isinstance(p["approval"]["by"], str)
        or not p["approval"]["by"].strip()
        or p["approval"]["policy_sha256"] != policy_digest(p)
    ):
        raise ValueError("Signed policy content binding missing")
    try:
        stamp = datetime.fromisoformat(p["approval"]["at"].replace("Z", "+00:00"))
    except (TypeError, ValueError, AttributeError):
        raise ValueError("Policy approval UTC timestamp required")
    if stamp.utcoffset() != timedelta(0) or stamp > datetime.now(timezone.utc) + timedelta(
        seconds=10
    ):
        raise ValueError("Policy approval UTC timestamp invalid")
    exact(p["live"], "enabled binary models")
    exact(
        p["live"]["binary"],
        "path sha256 readiness_ref" if "readiness_ref" in p["live"]["binary"] else "path sha256",
    )
    exact(p["live"]["models"], "cto lead member")
    if (
        type(p["live"]["enabled"]) is not bool
        or p["mode"] not in ("live", "dry_run")
        or p["live"]["enabled"] != (p["mode"] == "live")
    ):
        raise ValueError("Live/synthetic policy mixed")
    binary = p["live"]["binary"]
    if (
        not isinstance(binary["path"], str)
        or not Path(binary["path"]).is_absolute()
        or not isinstance(binary["sha256"], str)
        or re.fullmatch("[0-9a-f]{64}", binary["sha256"]) is None
    ):
        raise ValueError("Bound binary path/hash required")
    if "readiness_ref" in binary:
        r = binary["readiness_ref"]
        exact(r, "path sha256")
        if (
            not isinstance(r["path"], str)
            or not Path(r["path"]).is_absolute()
            or not isinstance(r["sha256"], str)
            or re.fullmatch("[0-9a-f]{64}", r["sha256"]) is None
        ):
            raise ValueError("Bound readiness path/hash required")
    if any(not isinstance(x, str) or not x for x in p["live"]["models"].values()):
        raise ValueError("Explicit role models required")
    exact(p["auth"], "max_age_minutes")
    positive(p["auth"]["max_age_minutes"], 60)
    exact(
        p["budget"], "per_run_sessions per_goal_sessions total_sessions counters_path baseline_refs"
    )
    for k in ("per_run_sessions", "per_goal_sessions", "total_sessions"):
        positive(p["budget"][k])
    if (
        not isinstance(p["budget"]["counters_path"], str)
        or not Path(p["budget"]["counters_path"]).is_absolute()
        or not isinstance(p["budget"]["baseline_refs"], list)
    ):
        raise ValueError("Counter path/baseline required")
    for ref in p["budget"]["baseline_refs"]:
        if (
            not isinstance(ref, dict)
            or not {"path", "sha256", "rows"} <= set(ref)
            or set(ref) - {"path", "sha256", "rows", "goal_id", "run_id"}
            or not isinstance(ref["path"], str)
            or not Path(ref["path"]).is_absolute()
            or not isinstance(ref["sha256"], str)
            or re.fullmatch("[0-9a-f]{64}", ref["sha256"]) is None
            or type(ref["rows"]) is not int
            or ref["rows"] < 0
        ):
            raise ValueError("Exact admission baseline reference required")
    exact(p["limits"], "per_call_seconds overall_seconds max_tool_failures")
    for k, maximum in [
        ("per_call_seconds", 180),
        ("overall_seconds", 1800),
        ("max_tool_failures", 3),
    ]:
        positive(p["limits"][k], maximum)
    exact(p["retry"], "member_rework_max same_cause_consecutive_max")
    if type(p["retry"]["member_rework_max"]) is not int or p["retry"]["member_rework_max"] < 0:
        raise ValueError("member_rework_max must be a nonnegative integer")
    positive(p["retry"]["same_cause_consecutive_max"])
    exact(p["validation"], "oracle")
    exact(p["validation"]["oracle"], "path sha256")
    return p


class BudgetCounters:
    """Append-only reservation facts; never edits the existing provider ledgers."""

    fields = {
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

    def __init__(self, path, goal_id, run_id, policy_sha256, *, require_history=False):
        self.path = Path(path)
        self.goal = goal_id
        self.run = run_id
        self.policy_sha256 = policy_sha256
        self.historical_required = require_history
        if (
            not self.path.is_absolute()
            or self.path.is_symlink()
            or not isinstance(run_id, str)
            or not run_id
        ):
            raise ValueError("Counter identity/path invalid")

    def _read(self, f):
        f.seek(0)
        rows = []
        previous = "0" * 64
        for line in f:
            if not line.endswith("\n"):
                raise ValueError("Counter incomplete tail: LF required before append")
            if not line.strip():
                raise ValueError("Counter blank/incomplete record")
            row = json.loads(line)
            if (
                not isinstance(row, dict)
                or set(row) != self.fields
                or type(row["version"]) is not int
                or row["version"] != 1
                or type(row["seq"]) is not int
                or row["seq"] != len(rows) + 1
                or row["prev_sha256"] != previous
                or row["kind"] not in ("baseline", "reserve", "outcome", "continuation")
                or not isinstance(row["source_refs"], list)
            ):
                raise ValueError("Counter chain/shape invalid")
            digest = hashlib.sha256(
                canonical_policy({k: v for k, v in row.items() if k != "record_sha256"})
            ).hexdigest()
            if row["record_sha256"] != digest:
                raise ValueError("Counter hash invalid")
            for ref in row["source_refs"]:
                data = Path(ref["path"]).read_bytes()
                if hashlib.sha256(data).hexdigest() != ref["sha256"]:
                    raise ValueError("Counter evidence changed")
                if row["kind"] == "baseline" and (
                    type(ref["rows"]) is not int or ref["rows"] != self._admissions(data)
                ):
                    raise ValueError("Baseline admission row count changed")
            rows.append(row)
            previous = digest
        return rows

    def _append(self, f, rows, kind, refs, attempt=None, goal=None, run=None):
        from datetime import datetime, timezone

        row = {
            "version": 1,
            "seq": len(rows) + 1,
            "prev_sha256": rows[-1]["record_sha256"] if rows else "0" * 64,
            "kind": kind,
            "goal_id": goal or self.goal,
            "run_id": run or self.run,
            "attempt_id": attempt,
            "policy_sha256": self.policy_sha256,
            "source_refs": refs,
            "utc": datetime.now(timezone.utc).isoformat(),
        }
        row["record_sha256"] = hashlib.sha256(canonical_policy(row)).hexdigest()
        f.seek(0, 2)
        f.write(json.dumps(row) + "\n")
        f.flush()
        os.fsync(f.fileno())
        rows.append(row)
        return row

    def _open(self):
        if self.path.is_symlink() or self.path.exists() and not self.path.is_file():
            raise ValueError("Counter must be singly linked regular file")
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        f = os.fdopen(fd, "a+")
        fcntl.flock(f, fcntl.LOCK_EX)
        if os.fstat(f.fileno()).st_nlink != 1:
            f.close()
            raise ValueError("Counter must be singly linked regular file")
        return f

    def _admissions(self, data):
        rows = [json.loads(x) for x in data.decode().splitlines() if x]
        if any(
            not isinstance(r, dict)
            or set(r) != {"monotonic", "actor", "native"}
            or type(r["monotonic"]) not in (int, float)
            or not 0 <= r["monotonic"] < float("inf")
            or not isinstance(r["actor"], str)
            or not r["actor"]
            or not isinstance(r["native"], str)
            or not Path(r["native"]).is_absolute()
            for r in rows
        ):
            raise ValueError("Actual admission records required")
        return len(rows)

    def _normalize_baseline(self, refs):
        normalized = []
        seen = set()
        for ref in refs:
            path = Path(ref["path"])
            resolved = str(path.resolve())
            if resolved in seen or ref["sha256"] in seen:
                raise ValueError("Duplicate baseline admission file")
            seen.update([resolved, ref["sha256"]])
            data = path.read_bytes()
            count = self._admissions(data)
            if (
                hashlib.sha256(data).hexdigest() != ref["sha256"]
                or type(ref.get("rows")) is not int
                or ref["rows"] != count
            ):
                raise ValueError("Baseline file hash/count mismatch")
            normalized.append(
                dict(
                    ref,
                    path=resolved,
                    goal_id=ref.get("goal_id")
                    if ref.get("goal_id") == "d1-summarize"
                    else "unmapped",
                    run_id=ref.get("run_id") or "unmapped",
                )
            )
        return normalized

    def _check_history(self, rows, normalized):
        refs = normalized + [
            ref for row in rows if row["kind"] == "baseline" for ref in row["source_refs"]
        ]
        if not any(ref["rows"] > 0 for ref in refs):
            raise ValueError(
                "Verified historical admission baseline required before live auth/provider"
            )

    def validate_history(self, refs):
        normalized = self._normalize_baseline(refs)
        rows = []
        if self.path.exists():
            if self.path.is_symlink() or not self.path.is_file():
                raise ValueError("Counter must be singly linked regular file")
            with os.fdopen(os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW), "r") as f:
                fcntl.flock(f, fcntl.LOCK_SH)
                if os.fstat(f.fileno()).st_nlink != 1:
                    raise ValueError("Counter must be singly linked regular file")
                rows = self._read(f)
        self._check_history(rows, normalized)
        return {
            "baseline_source_refs": normalized
            + [ref for row in rows if row["kind"] == "baseline" for ref in row["source_refs"]]
        }

    def initialize(self, refs):
        normalized = self._normalize_baseline(refs)
        with self._open() as f:
            rows = self._read(f)
            if self.historical_required:
                self._check_history(rows, normalized)
            existing = {
                r["source_refs"][0]["path"]: r
                for r in rows
                if r["kind"] == "baseline" and r["source_refs"]
            }
            for ref in normalized:
                if ref["path"] in existing:
                    old = existing[ref["path"]]
                    if old["source_refs"] != [ref] or old["goal_id"] != ref["goal_id"]:
                        raise ValueError("Existing baseline cannot be redefined")
                else:
                    self._append(f, rows, "baseline", [ref], goal=ref["goal_id"], run=ref["run_id"])
            if not rows:
                self._append(f, rows, "baseline", [])

    def _counts(self, rows):
        if self.historical_required:
            self._check_history(rows, [])
        result = {"run": 0, "goal": 0, "total": 0}
        reserved = {}
        finished = set()
        for row in rows:
            count = (
                sum(ref["rows"] for ref in row["source_refs"])
                if row["kind"] == "baseline"
                else 1
                if row["kind"] == "reserve"
                else 0
            )
            result["total"] += count
            if row["goal_id"] in (self.goal, "unmapped"):
                result["goal"] += count
            if row["run_id"] == self.run:
                result["run"] += count
            key = (row["run_id"], row["attempt_id"])
            if row["kind"] == "reserve":
                if key in reserved:
                    raise ValueError("Duplicate reservation in counter")
                reserved[key] = row
            if row["kind"] == "outcome":
                if key not in reserved or key in finished:
                    raise ValueError("Counter outcome without unique reservation")
                finished.add(key)
        result["pending"] = [list(k) for k in reserved if k not in finished]
        return result

    def snapshot(self):
        with self._open() as f:
            return self._counts(self._read(f))

    def note_continuation(self, attempt_id, reference):
        from executor.bridge.stage_inputs import CONTINUATION_FIELDS, CONTINUATION_PHASES

        path = Path(reference["path"])
        data = path.read_bytes()
        value = json.loads(data)
        if (
            hashlib.sha256(data).hexdigest() != reference["sha256"]
            or set(value) != CONTINUATION_FIELDS
            or value["logical_phase"] not in CONTINUATION_PHASES
            or value["run_id"] != self.run
            or value["policy_sha256"] != self.policy_sha256
            or re.fullmatch("[0-9a-f]{32}", attempt_id) is None
        ):
            raise ValueError("Invalid continuation counter evidence")
        with self._open() as f:
            rows = self._read(f)
            prior = [
                r
                for r in rows
                if r["kind"] == "continuation"
                and r["run_id"] == self.run
                and r["attempt_id"] == attempt_id
            ]
            if prior:
                if len(prior) != 1 or prior[0]["source_refs"] != [reference]:
                    raise ValueError("Conflicting continuation counter record")
                return prior[0]
            return self._append(f, rows, "continuation", [reference], attempt=attempt_id)

    def reserve(self, attempt_id, limits, refs):
        with self._open() as f:
            rows = self._read(f)
            counts = self._counts(rows)
            if counts["pending"] or any(
                r["kind"] == "reserve" and r["run_id"] == self.run and r["attempt_id"] == attempt_id
                for r in rows
            ):
                raise PermissionError("Pending/duplicate provider reservation; no replay")
            for scope, key in [
                ("run", "per_run_sessions"),
                ("goal", "per_goal_sessions"),
                ("total", "total_sessions"),
            ]:
                if counts[scope] >= limits[key]:
                    raise PermissionError(scope + " provider session budget exhausted")
            return self._append(f, rows, "reserve", refs, attempt=attempt_id)

    def note_outcome(self, attempt_id, refs):
        with self._open() as f:
            rows = self._read(f)
            self._counts(rows)
            if any(
                r["kind"] == "outcome" and r["run_id"] == self.run and r["attempt_id"] == attempt_id
                for r in rows
            ):
                return
            if not any(
                r["kind"] == "reserve" and r["run_id"] == self.run and r["attempt_id"] == attempt_id
                for r in rows
            ):
                raise ValueError("Outcome has no reservation")
            self._append(f, rows, "outcome", refs, attempt=attempt_id)


REWORK_DENIAL = "No overwrite/rework scope in first scenario"


def rework_scope(order, task, run, attempt, rows, maximum):
    """Read native authority only; never creates lineage or model judgments."""
    import yaml

    task = Path(task).resolve()
    run = Path(run).resolve()
    target = task / "summarize.py"

    def regular(p):
        return (
            p.is_file()
            and p.stat().st_nlink == 1
            and not any(x.is_symlink() for x in [p, *p.parents])
        )

    def state(kind, key):
        if (
            not isinstance(key, str)
            or len(key) > 64
            or re.fullmatch("[a-z0-9]+(?:-[a-z0-9]+)*", key) is None
        ):
            raise ValueError("Native lineage ID invalid")
        p = run / "state" / kind / (key + ".yaml" if kind == "handoffs" else key + "/state.yaml")
        if not regular(p):
            raise ValueError("Native lineage file absent/linked")
        value = yaml.safe_load(p.read_text())
        if not isinstance(value, dict):
            raise ValueError("Native lineage mapping required")
        return value

    try:
        marker = order["execution"]["hierarchy"]
        depth = marker["rework_depth"]
        hid = order["handoff_id"]
        if (
            order.get("host_protocol")
            or Path(order["cwd"]).resolve() != task
            or marker["scope"] != "member"
            or marker["owned_files"] != ["summarize.py"]
            or type(depth) is not int
            or not 1 <= depth <= maximum
            or re.fullmatch("[0-9a-f]{32}", attempt) is None
        ):
            raise ValueError("Exact bounded member rework required")
        current = state("handoffs", hid)
        source_id = current["rework"]["source_handoff"]
        prior = state("handoffs", source_id)
        root = state("rooms", marker["root"])
        org = root["context"]["organization"]
        if (
            current["handoff"]["id"] != hid
            or current["handoff"]["to"] != order["peer"]
            or current["task"] != order["task"]
            or current["execution"]["hierarchy"] != marker
        ):
            raise ValueError("Work order differs from native child")
        current_runtime = current["execution"]["cto"]["runtime"]
        old_runtime = prior["execution"]["cto"]["runtime"]
        old_marker = prior["execution"]["hierarchy"]
        if (
            current_runtime["state"] != "started"
            or current_runtime["attempt_id"] != attempt
            or old_runtime["state"] != "returned"
            or old_runtime["result"]["status"] != "success"
            or old_runtime["result"]["exit_code"] != 0
        ):
            raise ValueError("Strict failure is not a semantic rework")
        if (
            source_id == hid
            or prior.get("rework_children") != [hid]
            or prior["internal_review"]["outcome"] != "rework"
            or prior["internal_review"]["inspection"]["receipt_sha256"]
            != current["rework"]["inspection_source_sha256"]
        ):
            raise ValueError("Native predecessor/refusal missing")
        if (
            any(old_marker[k] != marker[k] for k in ["root", "team", "parent", "owned_files"])
            or old_marker["rework_depth"] + 1 != depth
        ):
            raise ValueError("Native ownership/lineage differs")
        team = org["teams"][marker["team"]]
        if hid not in team["children"] or team["handoff"] != marker["parent"]:
            raise ValueError("Inactive member successor")
        events = [
            e
            for e in org["events"]
            if e.get("kind") == "member_rework_assigned"
            and e.get("handoff") == hid
            and source_id in e.get("references", [])
            and e.get("details", {}).get("rework") == current["rework"]
            and e.get("details", {}).get("owned_files") == ["summarize.py"]
        ]
        if len(events) != 1 or not regular(target):
            raise ValueError("Native assignment/regular predecessor missing")
        artifacts = [
            r
            for r in rows
            if r.get("event") == "worker-artifact"
            and r.get("attempt") == old_runtime["attempt_id"]
            and r.get("path") == str(target)
        ]
        if not artifacts or artifacts[-1]["sha256"] != sha(target):
            raise ValueError("Predecessor differs from recorded worker artifact")
        return {
            "attempt": attempt,
            "handoff": hid,
            "source_handoff": source_id,
            "source_attempt": old_runtime["attempt_id"],
            "assignment_event": events[0]["id"],
            "target": str(target),
            "sha256": artifacts[-1]["sha256"],
            "depth": depth,
            "lineage": {
                "order": order,
                "current": current,
                "source": prior,
                "assignment": events[0],
            },
        }
    except (KeyError, TypeError, ValueError, OSError, yaml.YAMLError) as error:
        raise PermissionError(REWORK_DENIAL) from error


def preserve_rework(scope, call, run):
    """Exclusive host-private byte copy. No model read permission is added."""
    target = Path(scope["target"])
    destination = Path(run) / "evidence/predecessors" / scope["attempt"] / target.name
    if (
        not target.is_file()
        or target.stat().st_nlink != 1
        or any(p.is_symlink() for p in [target, *target.parents])
    ):
        raise PermissionError(REWORK_DENIAL)
    destination.parent.mkdir(parents=True, exist_ok=False)
    data = target.read_bytes()
    if hashlib.sha256(data).hexdigest() != scope["sha256"]:
        raise PermissionError(REWORK_DENIAL)
    fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    if sha(destination) != scope["sha256"] or sha(target) != scope["sha256"]:
        raise PermissionError(REWORK_DENIAL)
    proof = {k: v for k, v in scope.items() if k != "lineage"}
    proof["path"] = str(destination)
    save(Path(call) / "rework-lineage.json", scope["lineage"])
    save(Path(call) / "rework-predecessor.json", proof)
    return proof


def confirm_rework(proof, call, rows):
    try:
        record = Path(call) / "rework-predecessor.json"
        p = Path(proof["path"])
        target = Path(proof["target"])
        if (
            json.loads(record.read_text()) != proof
            or not p.is_file()
            or p.stat().st_nlink != 1
            or not target.is_file()
            or target.stat().st_nlink != 1
            or any(x.is_symlink() for q in [p, target] for x in [q, *q.parents])
            or sha(p) != proof["sha256"]
            or sha(target) != proof["sha256"]
        ):
            raise ValueError("Preserved/current version differs")
        events = [
            r
            for r in rows
            if r.get("event") == "rework-predecessor" and r.get("attempt") == proof["attempt"]
        ]
        if (
            len(events) != 1
            or any(
                events[0].get(k) != proof[k] for k in ["path", "sha256", "source_handoff", "target"]
            )
            or {"path": str(record), "sha256": sha(record)} not in events[0].get("raw_refs", [])
        ):
            raise ValueError("Preservation ledger event absent/drift")
    except (OSError, KeyError, TypeError, ValueError) as error:
        raise PermissionError(REWORK_DENIAL) from error


def bound_policy(cfg):
    ref = cfg["policy_ref"]
    p = load_policy(ref["path"], ref["sha256"])
    if (
        cfg.get("goal_id") != "d1-summarize"
        or cfg["binary"] != p["live"]["binary"]["path"]
        or cfg["binary_sha256"] != p["live"]["binary"]["sha256"]
    ):
        raise PermissionError("Policy goal/binary binding mismatch")
    if set(cfg["models"].values()) - set(p["live"]["models"].values()):
        raise PermissionError("Policy role model binding mismatch")
    if (
        p["mode"] == "live"
        and "dry_run_binary" in cfg
        or p["mode"] == "dry_run"
        and "dry_run_binary" not in cfg
    ):
        raise PermissionError("Live/synthetic bridge mixed")
    return p


def session_limit(cfg, reservations):
    return bound_policy(cfg)["budget"]["per_run_sessions"]


def install(config_path):
    cfg = json.loads(Path(config_path).read_text())
    policy = bound_policy(cfg)
    candidate = Path(cfg["candidate"])
    task = Path(cfg["task"])
    private = Path(cfg["oracle_private"])
    run = task.parent
    capture = run / "private-provider-capture"
    capture.mkdir(exist_ok=True)
    sys.path.insert(0, str(candidate / "executor" / "runtime"))
    from runtime_profile import build
    from process_groups_frozen import GroupRegistry, birth
    from preserve_cleanup import PreservationObserver, create_root

    # No file deletion; state cleanup uses the unchanged approved archive observer.
    archive = run / "state-cleanup-preserved"
    archive.mkdir(exist_ok=True)
    state = run / "state"
    receipt = archive / (
        "root-" + hashlib.sha256(str(state.resolve()).encode()).hexdigest() + ".json"
    )
    if not receipt.exists():
        save(receipt, {"path": str(state.resolve()), "inode": state.stat().st_ino})
    PreservationObserver(archive, [state], [candidate]).install()
    budgets = BudgetCounters(
        policy["budget"]["counters_path"],
        cfg["goal_id"],
        cfg["run_id"],
        policy["approval"]["policy_sha256"],
        require_history=policy["mode"] == "live",
    )
    budgets.initialize(policy["budget"]["baseline_refs"])
    raw = subprocess.Popen
    ledger = run / "provider-ledger.jsonl"
    ledger.touch(exist_ok=True)

    def append(row, refs):
        row.update(
            candidate_sha256=cfg["candidate_sha256"],
            synthetic=bool(cfg.get("dry_run_binary")),
            raw_refs=[{"path": str(p), "sha256": sha(p)} for p in refs],
        )
        with ledger.open("a") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            f.write(json.dumps(row) + "\n")
            f.flush()
            os.fsync(f.fileno())

    def prepare_files(call, order, attempt, tokens, kw, work_order_path, rework=None):
        actor = order["peer"]
        model = cfg["models"][actor]
        protocol = order.get("host_protocol")
        role = protocol["role"] if protocol else "member"
        cwd = Path(order["cwd"])
        target = cwd / "decision.json" if protocol else task / "summarize.py"
        from executor.bridge.stage_inputs import prepare_inputs

        outbound, stage = prepare_inputs(order, task, run, attempt)
        save(call / "outbound-work-order.json", outbound)
        save(call / "input-lifecycle.json", stage)
        sid = str(uuid.uuid4())
        native_session = (
            Path(cfg.get("session_env_root", str(Path.home() / ".claude" / "session-env"))) / sid
        )
        binding = {
            "actor": actor,
            "role": role,
            "attempt_id": attempt,
            "expected_session_id": sid,
            "model": model,
            "capture_root": str(call),
            "visible_roots": [str(task), stage["public_root"]],
            "readable_files": stage["readable_files"] + [str(target)],
            "readable_dirs": [str(task), str(cwd)],
            "private_roots": [
                str(private),
                str(run / "state"),
                str(capture),
                str(Path(__file__).parent),
            ],
            "writable_files": [str(target)],
            "runtime_root": str(candidate / "executor" / "runtime"),
        }
        bp = call / "hook-binding.json"
        save(bp, binding)
        hook = Path(__file__).parent / "provider_hook.py"
        handler = {
            "type": "command",
            "command": shlex.join([sys.executable, "-I", "-B", str(hook), str(bp), sha(bp)]),
            "timeout": 10,
        }
        settings = call / "settings.json"
        save(
            settings,
            {
                "env": {"DISABLE_AUTOUPDATER": "1", "DISABLE_UPDATES": "1"},
                "cleanupPeriodDays": 999999,
                "fastMode": False,
                "hooks": {
                    e: [{"hooks": [handler]}]
                    for e in ["SessionStart", "PreToolUse", "PostToolUse", "PostToolUseFailure"]
                },
                "permissions": {"deny": ["Bash", "Agent", "WebFetch", "WebSearch", "Edit"]},
            },
        )
        profile_binary = cfg.get("dry_run_binary", cfg["binary"])
        dry_run_trusted = [Path(cfg["dry_run_binary"])] if cfg.get("dry_run_binary") else []
        profile = build(
            call,
            task,
            cwd,
            native_session,
            bindings=[
                bp,
                settings,
                *[Path(p) for p in stage["readable_files"]],
                Path(stage["manifest"]),
            ],
            trusted_code=[
                hook,
                *dry_run_trusted,
                *[
                    candidate / "executor" / "runtime" / n
                    for n in ["cli_hook.py", "stdout_contract.py", "read_usage_evidence.py"]
                ],
            ],
            binary=profile_binary,
            writes=[target],
            network=True,
        )
        # Preserve existing exact-file + atomic temp pattern, including unlink exception only for its temp.
        expression = "^" + re.escape(str(target) + ".tmp.") + "[0-9]+\\.[0-9a-f]+$"
        line = next(x for x in profile.splitlines() if x.startswith("(deny file-write* "))
        profile = profile.replace(
            line, line[:-3] + " (regex " + json.dumps(expression) + ")" + line[-3:], 1
        ).replace(
            "(deny file-write-unlink)\n",
            "(deny file-write-unlink (require-not (regex " + json.dumps(expression) + ")))\n",
        )
        for p in task.rglob("*"):
            if p.is_file() and not (rework and str(p) == rework["target"]):
                profile += "(deny file-write* (literal " + json.dumps(str(p)) + "))\n"
        allowed_paths = stage["readable_files"] + [str(target)]
        allowed_paths += [str(task), str(task / ".karajan-host-output"), str(cwd.parent), str(cwd)]
        allowed_reads = (
            "(require-any "
            + "".join("(literal " + json.dumps(p) + ")" for p in allowed_paths)
            + ")"
        )
        profile += (
            "(deny file-read-data (require-all (subpath "
            + json.dumps(str(task))
            + ") (require-not "
            + allowed_reads
            + ")))\n"
        )
        sb = call / "role.sb"
        sb.write_text(profile)
        actual = [
            "/usr/bin/sandbox-exec",
            "-f",
            str(sb),
            *tokens,
            "--strict-mcp-config",
            "--mcp-config",
            '{"mcpServers":{}}',
            "--setting-sources",
            "",
            "--settings",
            str(settings),
            "--session-id",
            sid,
            "--disable-slash-commands",
            "--tools",
            "Read,Write",
        ]
        command = call / "command.json"
        save(
            command,
            {
                "original": tokens,
                "executed": actual,
                "binding_sha256": sha(bp),
                "profile_sha256": sha(sb),
                "settings_sha256": sha(settings),
                "native_work_order_sha256": sha(work_order_path),
                "profile_allowed_executable": str(Path(profile_binary).resolve()),
            },
        )
        kw["env"] = {
            **kw["env"],
            "TMPDIR": str(call / "runtime-scratch"),
            "TMP": str(call / "runtime-scratch"),
            "TEMP": str(call / "runtime-scratch"),
        }
        return actual, kw, command

    class Protected(raw):
        def __init__(self, argv, *args, **kw):
            tokens = list(argv)
            self.is_provider = False
            if tokens[0] != cfg["binary"]:
                super().__init__(argv, *args, **kw)
                return
            if bound_policy(cfg) != policy:
                raise PermissionError("Policy changed during run")
            from executor.bridge.evidence_contract import validate

            prior_ledger = [json.loads(x) for x in ledger.read_text().splitlines() if x]
            validate(
                prior_ledger,
                capture,
                cfg["candidate_sha256"],
                limits={
                    "per_run_sessions": policy["budget"]["per_run_sessions"],
                    "per_call_seconds": policy["limits"]["per_call_seconds"],
                },
                require_real=policy["mode"] == "live",
            )
            if list(capture.glob("*/lifecycle-abort.json")):
                raise PermissionError("Unresolved bridge lifecycle failure; no new admission")
            if (
                args
                or kw.get("shell")
                or "--print" not in tokens
                or any(x in tokens for x in ["--max-budget-usd", "--fallback-model"])
            ):
                raise PermissionError("Only exact Max provider command")
            if sha(cfg["binary"]) != cfg["binary_sha256"]:
                raise PermissionError("Provider binary drift")
            from lib.execution_context import max_environment

            max_environment(kw["env"])
            if (
                json.loads(
                    Path(
                        cfg.get("account_config_path", str(Path.home() / ".claude.json"))
                    ).read_text()
                )["oauthAccount"]["hasExtraUsageEnabled"]
                is not False
            ):
                raise PermissionError("Extra usage must stay OFF")
            native = Path(kw["stdout"].name).parent
            order = json.loads((native / "work-order.json").read_text())
            actor = order["peer"]
            model = cfg["models"][actor]
            if tokens[tokens.index("--model") + 1] != model:
                raise PermissionError("Actor model mismatch")
            if str(private) in json.dumps(order) or cfg["oracle_canary"] in json.dumps(order):
                raise PermissionError("Private oracle leaked to work-order")
            attempt = native.name.split("-", 1)[0]
            writer = getattr(type(self), "write_phase_continuation", None)
            if writer is not None:
                writer(order, attempt)
            # Reserve globally before spawning. No reset/replay after any failed admission.
            reservations = run / "provider-admissions.jsonl"
            budgets.reserve(
                native.name.split("-", 1)[0],
                policy["budget"],
                [
                    {
                        "path": str(native / "work-order.json"),
                        "sha256": sha(native / "work-order.json"),
                    }
                ],
            )
            with reservations.open("a+") as f:
                fcntl.flock(f, fcntl.LOCK_EX)
                f.seek(0)
                prior = [json.loads(x) for x in f if x]
                if len(prior) != len([r for r in prior_ledger if r["event"] == "start"]):
                    raise PermissionError("Admission/launch ledger incomplete; no new admission")
                if len(prior) >= session_limit(cfg, reservations):
                    raise PermissionError("Remaining scenario session cap")
                began = prior[0]["monotonic"] if prior else time.monotonic()
                if time.monotonic() - began >= policy["limits"]["overall_seconds"]:
                    raise PermissionError("Overall policy deadline")
                f.seek(0, 2)
                f.write(
                    json.dumps(
                        {"monotonic": time.monotonic(), "actor": actor, "native": str(native)}
                    )
                    + "\n"
                )
                f.flush()
                os.fsync(f.fileno())
            attempt = native.name.split("-", 1)[0]
            call = capture / attempt
            call.mkdir(exist_ok=False)
            (call / "runtime-scratch").mkdir()
            protocol = order.get("host_protocol")
            role = protocol["role"] if protocol else "member"
            cwd = Path(order["cwd"])
            target = cwd / "decision.json" if protocol else task / "summarize.py"
            rework = None
            if target.exists():
                try:
                    scope = rework_scope(
                        order,
                        task,
                        run,
                        attempt,
                        prior_ledger,
                        policy["retry"]["member_rework_max"],
                    )
                    rework = preserve_rework(scope, call, run)
                    append(
                        {"event": "rework-predecessor", **rework},
                        [call / "rework-predecessor.json", call / "rework-lineage.json"],
                    )
                except (OSError, ValueError, KeyError, TypeError) as error:
                    save(
                        call / "rework-refused.json",
                        {
                            "reason": REWORK_DENIAL,
                            "error_type": type(error).__name__,
                            "error": str(error),
                        },
                    )
                    raise PermissionError(REWORK_DENIAL) from error
            actual, kw, command = prepare_files(
                call, order, attempt, tokens, kw, native / "work-order.json", rework=rework
            )
            if "dry_run_binary" in cfg:
                fake = cfg["dry_run_binary"]
                if policy["mode"] != "dry_run":
                    raise PermissionError("Synthetic execution requires explicit dry-run policy")
                if (
                    not isinstance(fake, str)
                    or not Path(fake).is_absolute()
                    or not Path(fake).is_file()
                ):
                    raise ValueError("Explicit dry-run fake binary required")
                if (
                    Path(fake).resolve() == Path(cfg["binary"]).resolve()
                    or sha(fake) == cfg["binary_sha256"]
                ):
                    raise PermissionError("Dry-run must never execute the live binary")
                if sha(fake) != cfg["dry_run_binary_sha256"]:
                    raise PermissionError("Dry-run binary checksum drift")
                actual = [fake if token == cfg["binary"] else token for token in actual]
                observed = json.loads(command.read_text())
                observed.update(
                    dry_run=True,
                    executed_binary=fake,
                    original_binary=cfg["binary"],
                    executed=actual,
                )
                save(command, observed)
            # Every path/record dependency is resolved BEFORE the real child exists.
            start_refs = [
                command,
                call / "hook-binding.json",
                call / "role.sb",
                call / "settings.json",
                call / "outbound-work-order.json",
                call / "input-lifecycle.json",
            ]
            for ref in start_refs:
                if ref.is_symlink() or not ref.is_file():
                    raise PermissionError("Missing/linked launch evidence: " + str(ref))
                sha(ref)
            with ledger.open("a") as ready:
                ready.flush()
                os.fsync(ready.fileno())
            if rework:
                confirm_rework(
                    rework, call, [json.loads(x) for x in ledger.read_text().splitlines() if x]
                )
            self.call = call
            self.order = order
            self.actor = actor
            self.attempt = attempt
            self.role = role
            self.started = time.monotonic()
            self.group_registry = GroupRegistry(call)
            self.group = None
            self.command = command
            self.stopped = False
            self.stop_lock = threading.Lock()
            self.watchdog = None
            self.communication_error = False
            save(
                call / "launch-intent.json",
                {
                    "attempt": attempt,
                    "actor": actor,
                    "reservation_count": len(prior) + 1,
                    "state": "reserved_before_spawn",
                    "start_refs": [{"path": str(r), "sha256": sha(r)} for r in start_refs],
                },
            )
            try:
                if rework:
                    confirm_rework(
                        rework, call, [json.loads(x) for x in ledger.read_text().splitlines() if x]
                    )
                super().__init__(actual, **kw)
                self.is_provider = True
                save(
                    call / "spawned-pid.json",
                    {
                        "pid": self.pid,
                        "attempt": attempt,
                        "owner": actor + ":" + attempt,
                        "start_new_session": kw.get("start_new_session") is True,
                    },
                )
                self.group = self.group_registry.register(
                    self, "actual-Max-role", actor + ":" + attempt
                )
                save(call / "registered-group.json", self.group)
                self.watchdog = threading.Timer(
                    min(
                        policy["limits"]["per_call_seconds"],
                        policy["limits"]["overall_seconds"] - (time.monotonic() - began),
                    ),
                    self.stop_owned,
                )
                self.watchdog.daemon = True
                self.watchdog.start()
                append(
                    {"event": "start", "attempt": attempt, "role": role},
                    start_refs
                    + [
                        call / "launch-intent.json",
                        call / "spawned-pid.json",
                        call / "registered-group.json",
                    ],
                )
            except BaseException as error:
                self.abort_lifecycle("constructor", error)
                raise

        def abort_lifecycle(self, phase, error):
            if self.watchdog is not None:
                self.watchdog.cancel()
            pid = getattr(self, "pid", None)
            cleanup_error = None
            try:
                if pid:
                    if self.group is None:
                        # Popen PID plus its just-created session must both be observed, never guessed.
                        if os.getpgid(pid) != pid:
                            raise RuntimeError("Own session identity unavailable")
                        observed = birth(pid)
                        if observed is None:
                            raise RuntimeError("Own birth observation unavailable")
                        self.group = {
                            "group": pid,
                            "birth": observed,
                            "token": uuid.uuid4().hex,
                            "owner": self.actor + ":" + self.attempt,
                        }
                    self.stop_owned()
            except BaseException as stop_error:
                cleanup_error = type(stop_error).__name__ + ": " + str(stop_error)
                # Even if group observation fails, terminate/reap only this direct Popen child.
                if pid:
                    try:
                        try:
                            self.terminate()
                        except ProcessLookupError:
                            pass
                        try:
                            self.wait(timeout=2)
                        except subprocess.TimeoutExpired:
                            self.kill()
                            self.wait(timeout=2)
                    except BaseException:
                        pass
            finally:
                fact = {
                    "phase": phase,
                    "pid": pid,
                    "attempt": self.attempt,
                    "error_type": type(error).__name__,
                    "error": str(error),
                    "stop_proven": self.stopped,
                    "cleanup_error": cleanup_error,
                    "reservation_preserved": True,
                    "retry_allowed": False,
                }
                try:
                    save(self.call / "lifecycle-abort.json", fact)
                    budgets.note_outcome(
                        self.attempt,
                        [
                            {
                                "path": str(self.call / "lifecycle-abort.json"),
                                "sha256": sha(self.call / "lifecycle-abort.json"),
                            }
                        ],
                    )
                except BaseException:
                    sys.stderr.write("BRIDGE_LIFECYCLE_ABORT " + json.dumps(fact) + "\n")
                    sys.stderr.flush()

        def stop_owned(self):
            with self.stop_lock:
                if not self.stopped:
                    self.stopped = self.group_registry.stop(
                        self.group, "provider-watchdog-or-finally", self
                    )

        def communicate(self, *args, **kw):
            if not self.is_provider:
                return super().communicate(*args, **kw)
            try:
                limit = policy["limits"]["per_call_seconds"]
                timeout = kw.get("timeout", limit)
                if type(timeout) not in (int, float) or not 0 < timeout <= limit:
                    raise PermissionError("Requested timeout looser than policy")
                kw["timeout"] = timeout
                if kw.get("input") is not None:
                    prefix, payload = kw["input"].split("\n", 1)
                    envelope = json.loads(payload)
                    if envelope.get("work_order") != self.order:
                        raise PermissionError(
                            "Original native work order drift before input presentation"
                        )
                    envelope["work_order"] = json.loads(
                        (self.call / "outbound-work-order.json").read_text()
                    )
                    original_input_sha256 = hashlib.sha256(kw["input"].encode()).hexdigest()
                    kw["input"] = prefix + "\n" + json.dumps(envelope, ensure_ascii=False)
                    save(
                        self.call / "input-presentation.json",
                        {
                            "original_input_sha256": original_input_sha256,
                            "sent_input_sha256": hashlib.sha256(kw["input"].encode()).hexdigest(),
                            "native_order_unchanged": True,
                            "view_sha256": sha(self.call / "outbound-work-order.json"),
                        },
                    )
                return super().communicate(*args, **kw)
            except BaseException as error:
                self.communication_error = True
                self.abort_lifecycle("communicate", error)
                raise
            finally:
                try:
                    self.finish_lifecycle()
                except BaseException as error:
                    self.abort_lifecycle("finish-or-ledger", error)
                    raise

        def finish_lifecycle(self):
            if self.watchdog is not None:
                self.watchdog.cancel()
            self.stop_owned()
            hooks = [(p, json.loads(p.read_text())) for p in self.call.glob("hook-*.json")]
            denials = [r for p, r in hooks if r.get("denied")]
            tool_failures = [r for p, r in hooks if r.get("hook_event") == "PostToolUseFailure"]
            try:
                envelope = json.loads((Path(self.order_capture()) / "stdout.log").read_text())
                worker = envelope.get("structured_output", {})
                success = (
                    not self.communication_error
                    and self.returncode == 0
                    and not envelope.get("is_error")
                    and worker.get("status") == "success"
                    and self.stopped
                    and not denials
                    and len(tool_failures) < policy["limits"]["max_tool_failures"]
                )
            except Exception:
                success = False
            end = self.call / "finished.json"
            save(
                end,
                {
                    "exit": self.returncode,
                    "stopped": self.stopped,
                    "seconds": time.monotonic() - self.started,
                    "success": success,
                    "hook_denials": denials,
                    "tool_failures": tool_failures,
                },
            )
            registry = self.call / "own-process-groups.jsonl"
            stop_snapshot = self.call / "stopped-group.json"
            save(
                stop_snapshot,
                {
                    "raw_registry": str(registry),
                    "sha256_at_stop": sha(registry),
                    "raw_records": [json.loads(x) for x in registry.read_text().splitlines() if x],
                },
            )
            append(
                {
                    "event": "finish",
                    "attempt": self.attempt,
                    "seconds": time.monotonic() - self.started,
                    "success": success,
                    "stopped": self.stopped,
                    "tool_failures": len(tool_failures),
                    "denials": len(denials),
                },
                [end, stop_snapshot],
            )
            budgets.note_outcome(self.attempt, [{"path": str(end), "sha256": sha(end)}])
            if success:
                writes = [(p, json.loads(p.read_text())) for p in self.call.glob("write-*.json")]
                for p, w in writes:
                    pre = next(
                        (
                            q
                            for q, v in writes
                            if v["event"] == "PreToolUse"
                            and v["tool_use_id"] == w["tool_use_id"]
                            and v["session"] == w["session"]
                            and v["content_sha256"] == w["content_sha256"]
                        ),
                        None,
                    )
                    if (
                        self.role == "member"
                        and w["event"] == "PostToolUse"
                        and pre
                        and w["allowed"]
                        and w["applied_sha256"] == w["content_sha256"]
                        and w["path"] == str(task / "summarize.py")
                    ):
                        append(
                            {
                                "event": "worker-artifact",
                                "attempt": self.attempt,
                                "role": "member",
                                "path": w["path"],
                                "sha256": w["applied_sha256"],
                            },
                            [pre, p, end],
                        )
                from executor.bridge.stage_inputs import phase_continuation

                continued = phase_continuation(self.order, task, run, self.attempt)
                if self.actor == "wire-cto" and (
                    Path(self.order["cwd"]).name == "cto-evaluate"
                    or continued
                    and continued["record"]["logical_phase"] == "cto-evaluate"
                ):
                    matched = []
                    expected_session = json.loads((self.call / "hook-binding.json").read_text())[
                        "expected_session_id"
                    ]
                    for name in ["summarize.py", ".validation/receipt.json"]:
                        target = task / name
                        post = next(
                            (
                                (p, r)
                                for p, r in hooks
                                if r.get("tool") == "Read"
                                and r.get("hook_event") == "PostToolUse"
                                and r.get("session_id") == expected_session
                                and r.get("observed")
                                == {"path": str(target), "sha256": sha(target)}
                            ),
                            None,
                        )
                        if post:
                            pre = next(
                                (
                                    p
                                    for p, r in hooks
                                    if r.get("hook_event") == "PreToolUse"
                                    and r.get("tool_use_id") == post[1].get("tool_use_id")
                                    and r.get("session_id") == post[1].get("session_id")
                                    and r.get("observed") == post[1]["observed"]
                                ),
                                None,
                            )
                            if pre:
                                matched.extend([pre, post[0]])
                    if len(matched) == 4:
                        append(
                            {
                                "event": "review-read",
                                "attempt": self.attempt,
                                "role": "cto",
                                "phase": "cto-evaluate",
                                "artifact_sha256": sha(task / "summarize.py"),
                                "oracle_receipt_sha256": sha(task / ".validation/receipt.json"),
                            },
                            matched + [end],
                        )
            if not self.stopped:
                raise PermissionError("Owned provider stop unproven; no next call")

        def order_capture(self):
            return str(next((run / "state/runtime/cto-invocations").glob(self.attempt + "-*")))

    subprocess.Popen = Protected
    return prepare_files
