"""Stage-only presentation of existing verified inputs. Never changes native decisions/state."""

from pathlib import Path
import copy, json, hashlib

PUBLIC_RECEIPT = ".validation/receipt.json"


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def regular(p):
    p = Path(p)
    return (
        p.is_file() and not any(x.is_symlink() for x in [p, *p.parents]) and p.stat().st_nlink == 1
    )


def ready_receipt(task, run):
    task = Path(task)
    run = Path(run)
    public = task / PUBLIC_RECEIPT
    binding = run / "oracle-ready-input.json"
    code = task / "summarize.py"
    stdout = run / "oracle-stdout.txt"
    if not all(regular(p) for p in [public, binding, code, stdout]):
        return None
    b = json.loads(binding.read_text())
    value = json.loads(public.read_text())
    observed = json.loads(stdout.read_text())
    if (
        set(value) != {"status", "candidate_sha256", "count"}
        or value["status"] != "PASS"
        or type(value["count"]) is not int
        or value["count"] < 1
    ):
        return None
    if value != observed or value["candidate_sha256"] != sha(code):
        return None
    if b != {
        "receipt_path": str(public),
        "receipt_sha256": sha(public),
        "candidate_sha256": sha(code),
        "oracle_stdout_sha256": sha(stdout),
    }:
        return None
    return {
        "path": str(public),
        "sha256": sha(public),
        "candidate_sha256": sha(code),
        "status": "PASS",
    }


def scrub(value, task):
    if isinstance(value, str):
        return value.replace(
            str(Path(task) / PUBLIC_RECEIPT),
            "host independent validation, supplied only after production",
        ).replace(PUBLIC_RECEIPT, "host independent validation, supplied only after production")
    if isinstance(value, list):
        return [scrub(x, task) for x in value]
    if isinstance(value, dict):
        return {k: scrub(v, task) for k, v in value.items()}
    return value


def prepare_inputs(order, task, run, attempt):
    task = Path(task)
    run = Path(run)
    protocol = order.get("host_protocol") or {}
    role = protocol.get("role", "member")
    turn = Path(order["cwd"]).name
    continued = phase_continuation(order, task, run, attempt)
    if continued:
        old = continued["stage"]
        view = copy.deepcopy(order) if old["receipt_exposed"] else scrub(copy.deepcopy(order), task)
        view["runtime_inputs"] = json.loads(Path(old["manifest"]).read_text())
        return view, {
            **old,
            "source_order_sha256": hashlib.sha256(
                json.dumps(order, sort_keys=True).encode()
            ).hexdigest(),
            "view_sha256": hashlib.sha256(json.dumps(view, sort_keys=True).encode()).hexdigest(),
        }
    inspection = role != "member" and (
        turn in ("lead-review", "lead-submit", "cto-evaluate", "cto-final-report")
        or bool(protocol.get("member_inspection_contexts"))
    )
    receipt = ready_receipt(task, run) if inspection else None
    # Keep canonical order intact. This is only the outbound stage projection.
    view = copy.deepcopy(order) if receipt else scrub(copy.deepcopy(order), task)
    public = run / "stage-inputs" / attempt
    public.mkdir(parents=True, exist_ok=False)
    original = task / "REQUIREMENTS.md"
    requirements = (
        original.read_text()
        if regular(original)
        else json.dumps(view.get("task", {}), ensure_ascii=False)
    )
    if not receipt:
        requirements = scrub(requirements, task)
    req = public / "requirements.md"
    req.write_text(requirements)
    inputs = [{"path": str(req), "sha256": sha(req), "kind": "requirements"}]
    code = task / "summarize.py"
    if regular(code):
        inputs.append({"path": str(code), "sha256": sha(code), "kind": "current-worker-artifact"})
    if receipt:
        inputs.append(
            {"path": receipt["path"], "sha256": receipt["sha256"], "kind": "independent-validation"}
        )
    view["runtime_inputs"] = {
        "readable_inputs": inputs,
        "independent_validation_available": receipt is not None,
        "input_rule": "Read only verified readable_inputs. Planned outputs are not current inputs.",
    }
    manifest = public / "manifest.json"
    manifest.write_text(json.dumps(view["runtime_inputs"], indent=2))
    return view, {
        "public_root": str(public),
        "manifest": str(manifest),
        "requirements": str(req),
        "readable_files": [r["path"] for r in inputs],
        "receipt_exposed": receipt is not None,
        "source_order_sha256": hashlib.sha256(
            json.dumps(order, sort_keys=True).encode()
        ).hexdigest(),
        "view_sha256": hashlib.sha256(json.dumps(view, sort_keys=True).encode()).hexdigest(),
    }


CONTINUATION_PHASES = ("lead-review", "lead-submit", "cto-evaluate")
CONTINUATION_FIELDS = {
    "logical_phase",
    "original_attempt",
    "original_turn",
    "question_event_id",
    "directive_id",
    "resumed_event_id",
    "room",
    "host_session",
    "run_id",
    "policy_sha256",
    "source_sha256",
    "actor",
    "role",
    "utc",
}


def phase_continuation(
    order, task, run, attempt, *, record=None, indexed=True, seen=None, historical=False
):
    """Native authority, never a turn-name/prefix grant. Invalid means ordinary turn."""
    import re, yaml
    from datetime import datetime, timezone

    run = Path(run)
    task = Path(task)
    seen = set() if seen is None else set(seen)

    def regular_json(p):
        p = Path(p)
        if not regular(p) or p.stat().st_size > 1048576:
            raise ValueError("Continuation evidence absent/linked/oversized")
        return json.loads(p.read_text())

    def referenced(value):
        p = Path(value["path"])
        if not regular(p) or sha(p) != value["sha256"]:
            raise ValueError("Continuation source changed")
        return yaml.safe_load(p.read_text())

    def native(p):
        if not regular(p):
            raise ValueError("Native continuation authority unavailable")
        return yaml.safe_load(p.read_text())

    try:
        if attempt in seen or re.fullmatch("[0-9a-f]{32}", attempt) is None:
            return None
        seen.add(attempt)
        path = run / "phase-continuation" / (attempt + ".json")
        value = regular_json(path) if record is None else dict(record)
        if set(value) != CONTINUATION_FIELDS or value["logical_phase"] not in CONTINUATION_PHASES:
            return None
        old = value["original_attempt"]
        sid = value["host_session"]
        rid = value["room"]
        turn = Path(order["cwd"]).name
        if re.fullmatch("[0-9a-f]{32}", old) is None or any(
            not isinstance(x, str)
            or re.fullmatch("[a-z0-9]+(?:-[a-z0-9]+)*", x) is None
            or len(x) > 64
            for x in [sid, rid, value["original_turn"]]
        ):
            return None
        if datetime.fromisoformat(value["utc"]).utcoffset() != timezone.utc.utcoffset(None):
            return None
        manifest = regular_json(run / "manifest.json")
        policy = referenced(manifest["binding"]["policy"])
        if (
            value["run_id"] != run.name
            or value["policy_sha256"] != policy["approval"]["policy_sha256"]
            or value["source_sha256"] != manifest["binding"]["source_sha256"]
        ):
            return None
        rows = []
        previous = "0" * 64
        for line in (Path(policy["budget"]["counters_path"])).read_text().splitlines():
            row = json.loads(line)
            digest = hashlib.sha256(
                json.dumps(
                    {k: v for k, v in row.items() if k != "record_sha256"},
                    sort_keys=True,
                    separators=(",", ":"),
                    ensure_ascii=False,
                ).encode()
            ).hexdigest()
            if (
                row["seq"] != len(rows) + 1
                or row["prev_sha256"] != previous
                or row["record_sha256"] != digest
            ):
                return None
            rows.append(row)
            previous = digest
        old_reserve = [
            r
            for r in rows
            if r["kind"] == "reserve" and r["run_id"] == run.name and r["attempt_id"] == old
        ]
        if len(old_reserve) != 1 or old_reserve[0]["policy_sha256"] != value["policy_sha256"]:
            return None
        if indexed:
            indexed_rows = [
                r
                for r in rows
                if r["kind"] == "continuation"
                and r["run_id"] == run.name
                and r["attempt_id"] == attempt
            ]
            if (
                len(indexed_rows) != 1
                or indexed_rows[0]["policy_sha256"] != value["policy_sha256"]
                or indexed_rows[0]["source_refs"] != [{"path": str(path), "sha256": sha(path)}]
            ):
                return None
        state = native(run / "state/runtime/host-sessions" / (sid + ".yaml"))
        organization = native(run / "state/rooms" / rid / "state.yaml")["context"]["organization"]
        if (
            state["root_room"] != rid
            or organization["status"] != "active"
            or organization.get("pending_question")
        ):
            return None
        current = state["turns"][turn]
        prior = state["turns"][value["original_turn"]]
        if (
            current["attempt_id"] != attempt
            or current["state"] not in (("applied",) if historical else ("started", "applying"))
            or prior["attempt_id"] != old
            or prior["state"] != "applied"
            or prior.get("error")
        ):
            return None
        protocol = order.get("host_protocol", {})
        if (
            order["peer"] != value["actor"]
            or protocol.get("role") != value["role"]
            or protocol.get("session") != sid
            or protocol.get("root_room") != rid
        ):
            return None
        if (
            current["actor"] != value["actor"]
            or prior["actor"] != value["actor"]
            or current["scope"] != value["role"]
            or prior["scope"] != value["role"]
        ):
            return None
        q = next(e for e in organization["events"] if e["id"] == value["question_event_id"])
        decision = next(d for d in organization["decisions"] if d["event_id"] == q["id"])
        directive = next(
            d for d in organization["user_directives"] if d["id"] == value["directive_id"]
        )
        resumed = next(e for e in organization["events"] if e["id"] == value["resumed_event_id"])
        if (
            q["kind"] != "decision_required"
            or q.get("details", {}).get("target") != "user"
            or decision.get("answered") is not True
            or decision.get("answer", {}).get("directive_id") != directive["id"]
        ):
            return None
        if (
            directive.get("reply_to") != q["id"]
            or resumed["kind"] != "goal_resumed"
            or resumed["references"] != [directive["id"], q["id"]]
            or resumed["actor"] != directive["by"]
        ):
            return None
        if (
            resumed.get("details", {}).get("budget_reset") is not False
            or resumed.get("details", {}).get("quality_decision") != "not_performed"
        ):
            return None
        native_policy = organization["policy"]
        user = next(a for a in native_policy["actors"] if a["peer"] == directive["by"])
        registry = native(run / "state/peer_registry.yaml")["peers"]
        if (
            not ("options" in native_policy or native_policy.get("user_authority") is True)
            or "user" not in user["roles"]
            or not any(p["id"] == user["peer"] for p in registry)
        ):
            return None
        capture = run / "private-provider-capture" / old
        command = regular_json(capture / "command.json")
        binding = regular_json(capture / "hook-binding.json")
        old_stage = regular_json(capture / "input-lifecycle.json")
        ledger = [
            json.loads(x) for x in (run / "provider-ledger.jsonl").read_text().splitlines() if x
        ]
        start = next(r for r in ledger if r["event"] == "start" and r["attempt"] == old)
        if start["candidate_sha256"] != value["source_sha256"] or not any(
            r["event"] == "finish"
            and r["attempt"] == old
            and r["success"] is True
            and r["stopped"] is True
            for r in ledger
        ):
            return None
        if {
            "path": str(capture / "command.json"),
            "sha256": sha(capture / "command.json"),
        } not in start["raw_refs"] or command["binding_sha256"] != sha(
            capture / "hook-binding.json"
        ):
            return None
        if (
            binding["actor"] != value["actor"]
            or binding["role"] != value["role"]
            or binding["attempt_id"] != old
        ):
            return None
        originals = [
            p
            for p in (run / "state/runtime/cto-invocations").glob(old + "-*/work-order.json")
            if regular(p)
        ]
        if len(originals) != 1 or sha(originals[0]) != command["native_work_order_sha256"]:
            return None
        if {"path": str(originals[0]), "sha256": sha(originals[0])} not in old_reserve[0][
            "source_refs"
        ]:
            return None
        original = regular_json(originals[0])
        old_protocol = original["host_protocol"]
        if (
            original["peer"] != value["actor"]
            or old_protocol["role"] != value["role"]
            or old_protocol["session"] != sid
            or old_protocol["root_room"] != rid
        ):
            return None
        original_phase = Path(original["cwd"]).name
        if original_phase != value["logical_phase"]:
            parent = phase_continuation(
                original, task, run, old, indexed=True, seen=seen, historical=True
            )
            if not parent or parent["record"]["logical_phase"] != value["logical_phase"]:
                return None
        old_manifest = regular_json(old_stage["manifest"])
        inputs = old_manifest["readable_inputs"]
        outbound_path = capture / "outbound-work-order.json"
        outbound = regular_json(outbound_path)
        for original_file in [capture / "input-lifecycle.json", outbound_path]:
            if {"path": str(original_file), "sha256": sha(original_file)} not in start["raw_refs"]:
                return None
        if outbound["runtime_inputs"] != old_manifest or binding["readable_files"] != old_stage[
            "readable_files"
        ] + [str(Path(original["cwd"]) / "decision.json")]:
            return None
        if (
            binding["visible_roots"] != [str(task), old_stage["public_root"]]
            or Path(old_stage["manifest"]) != Path(old_stage["public_root"]) / "manifest.json"
        ):
            return None
        for item in inputs:
            p = Path(item["path"])
            if not regular(p) or sha(p) != item["sha256"]:
                return None
        if old_stage["readable_files"] != [x["path"] for x in inputs]:
            return None
        receipt = ready_receipt(task, run)
        if old_stage["receipt_exposed"] is True:
            if not receipt or not any(
                r["path"] == receipt["path"] and r["sha256"] == receipt["sha256"] for r in inputs
            ):
                return None
        elif value["logical_phase"] == "cto-evaluate":
            return None
        return {"record": value, "stage": old_stage, "inputs": inputs}
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        StopIteration,
        AttributeError,
        yaml.YAMLError,
    ):
        return None
