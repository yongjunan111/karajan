"""Failure review checks evidence integrity, never the desired model answer.

No failed-to-success promotion, authored judgment, or content eligibility gate.
The collection-time negative_observations helper remains a separate contract.
"""

import copy
import json
from pathlib import Path

if __package__:
    from .evidence_files import regular
else:
    from evidence_files import regular
if __package__:
    from .stdout_contract import digest, safe_path, validate_bound
else:
    from stdout_contract import digest, safe_path, validate_bound
if __package__:
    from .post_apply_readback import read_ref
else:
    from post_apply_readback import read_ref
if __package__:
    from .fixed_check_evidence import verified_checks, unittest_verdict
else:
    from fixed_check_evidence import verified_checks, unittest_verdict

VERSION = "verified-negative-readback-review-v1"


def negative_observations(binding, payload, reads, checks, stop_ref):
    c = binding["output_contract"]
    ctx = c["readback_versions"]
    if (
        binding["role"] != "member"
        or c["kind"] != "readback"
        or c["readback_phase"] != "verification"
        or payload["status"] not in {"failed", "blocked"}
        or payload["artifacts"]
        or payload["tests"]
    ):
        raise PermissionError(
            "Only a stopped, structured negative verification report is reviewable"
        )
    stop = read_ref(stop_ref)
    if (
        stop.get("actor") != binding["actor"]
        or stop.get("attempt_id") != binding["attempt_id"]
        or stop.get("captured_groups_stopped") is not True
        or stop.get("process_exit_codes", [None])[0] != 0
    ):
        raise PermissionError("Negative report requires matching exit0 provider stop")
    app = read_ref(ctx["implementation_application"])
    rows = payload["readback_observations"]
    names = [r["path"] for r in rows]
    if (
        len(names) != len(set(names))
        or set(names) != set(ctx["files"])
        or not any(r["matches_contract"] is False for r in rows)
    ):
        raise PermissionError(
            "Negative report must observe every owned version and an owned defect"
        )
    observed = []
    for row in rows:
        version = ctx["files"][row["path"]]
        path = safe_path(binding["output_cwd"], row["path"])
        if (
            row["sha256"] != version["after_sha256"]
            or regular(path)[2] != row["sha256"]
            or not row["observation"].strip()
        ):
            raise PermissionError("Negative observation differs from current owned version")
        paired = [
            r
            for r in reads
            if r["path"] == str(path)
            and r["sha256"] == row["sha256"]
            and r["attempt_id"] == binding["attempt_id"]
            and r["session_id"] == binding["expected_session_id"]
            and r["actual"] is True
            and r["source_kind"] == "paired_successful_pre_and_post_tool_read"
            and r["pre_recorded_ns"] > app["completed_ns"]
            and r["post_recorded_ns"] > r["pre_recorded_ns"]
        ]
        if not paired:
            raise PermissionError("Negative report lacks actual post-apply owned Read")
        observed.append(
            {
                "path": row["path"],
                "sha256": row["sha256"],
                "actual_read": paired[-1],
                "model_comparison": copy.deepcopy(row),
            }
        )
    attributable = []
    for check in checks:
        proof = check["raw"]
        inventory = proof.get("unittest_execution", {})
        if proof.get("check") != "public_test" or proof.get("exit") != 1:
            continue
        owned = sorted(ctx["files"])
        outcome = unittest_verdict(
            inventory, proof["source_sha256"].get("test_public.py"), 1, owned
        )
        if outcome != "CANDIDATE_ERROR" or not inventory["errors"]:
            continue
        if inventory["candidate_files"] != owned or any(
            proof["source_sha256"].get(name) != ctx["files"][name]["after_sha256"] for name in owned
        ):
            raise PermissionError("Failed fixed check differs from current owned candidate scope")
        attributable.append(
            {
                k: copy.deepcopy(check[k])
                for k in ("path", "sha256", "execution_receipt", "execution_sha256")
            }
        )
    if not attributable:
        raise PermissionError(
            "Negative review route needs a verified attributable owned candidate error"
        )
    return observed, attributable


def _paired_reads(hooks, binding):
    reads = []
    for pre in hooks:
        if pre.get("hook_event") != "PreToolUse" or pre.get("tool") != "Read":
            continue
        ident = pre.get("tool_use_id")
        posts = [
            h
            for h in hooks
            if h.get("tool_use_id") == ident
            and h.get("tool") == "Read"
            and h.get("hook_event") in {"PostToolUse", "PostToolUseFailure"}
        ]
        if len(posts) != 1:
            continue
        post = posts[0]
        response = post.get("tool_response")
        if (
            not ident
            or pre.get("denied")
            or post.get("denied")
            or post.get("tool_error")
            or post["hook_event"] != "PostToolUse"
            or response is None
            or isinstance(response, dict)
            and (
                response.get("isError")
                or response.get("is_error")
                or response.get("error")
                or response.get("success") is False
            )
            or pre.get("observed") != post.get("observed")
            or post["recorded_ns"] <= pre["recorded_ns"]
        ):
            continue
        observation = pre.get("observed", {})
        if not observation.get("sha256"):
            continue
        reads.append(
            {
                "tool": "Read",
                "path": observation["path"],
                "sha256": observation["sha256"],
                "attempt_id": binding["attempt_id"],
                "actual": True,
                "tool_use_id": ident,
                "session_id": binding["expected_session_id"],
                "source_kind": "paired_successful_pre_and_post_tool_read",
                "pre_recorded_ns": pre["recorded_ns"],
                "post_recorded_ns": post["recorded_ns"],
            }
        )
    return reads


class ReviewIntegrityError(PermissionError):
    """A recorded unavailable review; the scheduler may still ask the lead."""


def _json_or_none(data):
    try:
        return json.loads(data)
    except (ValueError, UnicodeError):
        return None


def _proof_references(value, raw):
    """Immutable proof references, excluding historical workspace Read hashes."""
    if isinstance(value, dict):
        if isinstance(value.get("path"), str) and isinstance(value.get("sha256"), str):
            path = Path(value["path"])
            if path.is_absolute() and ".." not in path.parts and path.is_relative_to(raw):
                yield {"path": str(path), "sha256": value["sha256"]}
        for child in value.values():
            yield from _proof_references(child, raw)
    elif isinstance(value, list):
        for child in value:
            yield from _proof_references(child, raw)


def _applied_versions(value):
    if isinstance(value, dict):
        if isinstance(value.get("target"), str) and isinstance(value.get("after_sha256"), str):
            yield {"path": value["target"], "sha256": value["after_sha256"]}
        for child in value.values():
            yield from _applied_versions(child)
    elif isinstance(value, list):
        for child in value:
            yield from _applied_versions(child)


def capture_review_integrity(order, attempts, *, raw):
    """Freeze existing proof bytes after member phases, even after an exception."""
    from lib import hierarchy as org

    raw = Path(raw)
    directories = [raw / attempt for attempt in attempts if (raw / attempt).is_dir()]
    paths, references, applied = set(), [], []
    roots = set(directories)
    for directory in directories:
        command_path = directory / "command.json"
        if not command_path.is_file():
            continue
        command = _json_or_none(regular(command_path)[0]) or {}
        for key in ("hook_binding", "fixed_check_supervisor_stop"):
            if command.get(key):
                paths.add(Path(command[key]))
        if command.get("hook_binding"):
            binding_path = Path(command["hook_binding"])
            if binding_path.is_file():
                binding = _json_or_none(regular(binding_path)[0]) or {}
                if binding.get("capture_root"):
                    roots.add(Path(binding["capture_root"]))
    for root in roots:
        paths.update(path for path in root.rglob("*") if path.is_file() and not path.is_symlink())
    rows, stops = [], []
    # Discover referenced immutable files without interpreting result quality.
    pending = list(paths)
    seen = set()
    while pending:
        path = pending.pop()
        if path in seen:
            continue
        seen.add(path)
        try:
            data, _, checksum = regular(path)
        except (OSError, ValueError) as error:
            rows.append({"path": str(path), "sha256": None, "error": str(error)})
            continue
        rows.append({"path": str(path), "sha256": checksum})
        value = _json_or_none(data) if path.suffix == ".json" else None
        if isinstance(value, dict):
            if "captured_groups_stopped" in value or "owned_groups_stopped" in value:
                stops.append(str(path))
            if path.name == "transport-envelope.json":
                reference = value.get("provider_stdout")
                if isinstance(reference, dict):
                    references.append(reference)
                    pending.append(Path(reference["path"]))
            if path.name == "primary-invocation-outcome.json":
                logs = (value.get("result") or {}).get("logs") or {}
                pending.extend(Path(logs[key]) for key in ("stdout", "stderr") if logs.get(key))
        for reference in _proof_references(value, raw):
            references.append(reference)
            pending.append(Path(reference["path"]))
        applied.extend(_applied_versions(value))
    directory = raw / attempts[0]
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "review-integrity.json"
    manifest = {
        "version": 1,
        "native_attempt": attempts[0],
        "handoff": order["handoff_id"],
        "actor": order["peer"],
        "invocations": [p.name for p in directories if (p / "command.json").is_file()],
        "files": sorted(rows, key=lambda row: row["path"]),
        "recorded_references": references,
        "applied_versions": applied,
        "stop_evidence": sorted(stops),
        "quality_decision": "not_performed",
    }
    with path.open("x") as stream:
        json.dump(manifest, stream, sort_keys=True)
    reference = {"path": str(path), "sha256": regular(path)[2]}
    hierarchy = order["execution"]["hierarchy"]
    with org.storage.transaction():
        root, _ = org._root(hierarchy["root"])
        org._event(
            hierarchy["root"],
            root,
            "member_review_evidence_recorded",
            "runtime",
            "Existing member evidence hashes recorded without a quality judgment",
            team=hierarchy["team"],
            handoff=order["handoff_id"],
            details={
                "native_attempt": attempts[0],
                "integrity_manifest": reference,
                "quality_decision": "not_performed",
            },
        )


def validate_negative_evidence(runtime, state, *, raw):
    """Validate bytes and stopped processes; no status/content eligibility tests."""
    from lib import hierarchy as org

    hierarchy = state["execution"]["hierarchy"]
    _, organization = org._root(hierarchy["root"])
    records = [
        event
        for event in organization["events"]
        if event["kind"] == "member_review_evidence_recorded"
        and event.get("handoff") == state["handoff"]["id"]
        and event.get("details", {}).get("native_attempt") == runtime["attempt_id"]
    ]
    if len(records) != 1:
        raise PermissionError("Unique recorded member evidence inventory missing")
    reference = records[0]["details"]["integrity_manifest"]
    expected = Path(raw) / runtime["attempt_id"] / "review-integrity.json"
    if Path(reference["path"]) != expected:
        raise PermissionError("Review evidence inventory is outside the native attempt")
    manifest = read_ref(reference)
    if (
        manifest["native_attempt"] != runtime["attempt_id"]
        or manifest["handoff"] != state["handoff"]["id"]
        or manifest["actor"] != state["handoff"]["to"]
    ):
        raise PermissionError("Review evidence inventory identity differs")
    for item in manifest["files"] + manifest["recorded_references"] + manifest["applied_versions"]:
        if not item.get("sha256") or regular(item["path"])[2] != item["sha256"]:
            raise PermissionError(
                "Recorded evidence bytes changed or are unreadable: " + item["path"]
            )
    for path in manifest["stop_evidence"]:
        proof = json.loads(regular(path)[0])
        for flag in ("captured_groups_stopped", "owned_groups_stopped"):
            if flag in proof and proof[flag] is not True:
                raise PermissionError("Recorded process stop remains unproven: " + path)
    return manifest


def _require_reviewable(runtime, state, *, raw):
    """Stopped failures may be refused; this never certifies their output or quality."""
    if runtime != state.get("execution", {}).get("cto", {}).get("runtime"):
        raise PermissionError("Review target differs from current native runtime")
    if runtime.get("state") == "returned":
        return "returned"
    if runtime.get("state") != "failed":
        raise PermissionError("Member stop remains unproven")
    raw = Path(raw)
    if (raw.parent / "case-invalid.json").exists():
        raise PermissionError("Interrupted application or unproven stop; preserve case")
    manifest = validate_negative_evidence(runtime, state, raw=raw)
    native_attempt = runtime["attempt_id"]
    matched = []
    for invocation in manifest["invocations"]:
        directory = raw / invocation
        command = json.loads(regular(directory / "command.json")[0])
        if command.get("native_handoff") != state["handoff"]["id"]:
            continue
        if command.get("actor") != state["handoff"]["to"] or command.get("role") != "member":
            raise PermissionError("Member invocation identity differs from native assignment")
        binding = read_ref(
            {"path": command["hook_binding"], "sha256": command["hook_binding_sha256"]}
        )
        versions = binding.get("output_contract", {}).get("readback_versions")
        if versions and (
            versions["native_attempt"] != native_attempt
            or versions["task_sha256"] != digest(state["task"])
        ):
            raise PermissionError("Member verification differs from native attempt/task")
        supervisor_path = command.get("fixed_check_supervisor_stop")
        if not supervisor_path:
            raise PermissionError("Fixed check supervisor stop missing")
        supervisor = json.loads(regular(supervisor_path)[0])
        if (
            supervisor.get("actor") != state["handoff"]["to"]
            or supervisor.get("native_attempt") != directory.name
            or supervisor.get("owned_groups_stopped") is not True
        ):
            raise PermissionError("Fixed check supervisor stop remains unproven")
        stop_binding = json.loads(regular(directory / "stop-binding.json")[0])
        proof = read_ref(
            {"path": stop_binding["stop_receipt"], "sha256": stop_binding["stop_sha256"]}
        )
        if (
            stop_binding["attempt_id"] != directory.name
            or proof.get("attempt_id") != directory.name
            or proof.get("actor") != state["handoff"]["to"]
            or proof.get("captured_groups_stopped") is not True
            or not proof.get("process_exit_codes")
            or any(type(code) is not int for code in proof["process_exit_codes"])
        ):
            raise PermissionError("Member stop remains unproven")
        matched.append(directory.name)
    if native_attempt not in matched:
        raise PermissionError("Native member invocation stop missing")
    return "stopped-failure"


def require_reviewable(runtime, state, *, raw):
    try:
        return _require_reviewable(runtime, state, raw=raw)
    except (OSError, ValueError, KeyError, TypeError) as error:
        hierarchy = state.get("execution", {}).get("hierarchy")
        if hierarchy and hierarchy.get("root"):
            from lib import hierarchy as org

            reason = str(error) or type(error).__name__
            details = {
                "native_attempt": runtime.get("attempt_id"),
                "review_available": False,
                "quality_decision": "not_performed",
            }
            with org.storage.transaction():
                root, organization = org._root(hierarchy["root"])
                previous = [
                    event
                    for event in organization["events"]
                    if event["kind"] == "member_review_integrity_rejected"
                    and event.get("handoff") == state["handoff"]["id"]
                    and event.get("reason") == reason
                    and event.get("details") == details
                ]
                if not previous:
                    org._event(
                        hierarchy["root"],
                        root,
                        "member_review_integrity_rejected",
                        "runtime",
                        reason,
                        team=hierarchy["team"],
                        handoff=state["handoff"]["id"],
                        details=details,
                    )
        raise ReviewIntegrityError(str(error) or type(error).__name__) from error


def install_projection(inspections, *, raw):
    """S11: no runtime projection. The product member_context itself carries the
    read-back observations and collection receipts (inspections.READBACK_REPORT_FIELDS),
    so receipts keep the same context meaning in every process and after the run.
    Kept only as a compatible no-op for older harnesses; returns the current function.
    """
    if "readback_observations" not in getattr(inspections, "READBACK_REPORT_FIELDS", ()):
        raise RuntimeError(
            "Product member_context lacks read-back report fields; no runtime projection is installed"
        )
    return inspections.member_context
