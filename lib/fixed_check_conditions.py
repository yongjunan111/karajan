"""Declared fixed-check facts; independent judgments remain in inspections.

Only the protected collector records verified observations through this module.
There is no CLI/model action for recording or editing these observations.
"""

import copy
import hashlib
import json
from pathlib import Path

from . import storage


FIELD = "fixed_check_conditions"
EVIDENCE = "fixed_check_evidence"


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def declarations(task):
    """No natural-language inference, and no default mechanical certification."""
    if FIELD not in task:
        return []
    items = task[FIELD]
    if not isinstance(items, list) or not items:
        raise ValueError("Declared fixed-check conditions cannot be empty")
    seen = set()
    for row in items:
        required = {
            "requirement_id",
            "check_id",
            "scope",
            "test_ids",
            "source_paths",
            "expected_exit",
        }
        if not isinstance(row, dict) or set(row) != required:
            raise ValueError(
                "Fixed-check condition requires exact requirement/check/scope/test/source/expect fields"
            )
        rid = row["requirement_id"]
        ids = {f"validation:{i}" for i in range(1, len(task.get("validation", [])) + 1)}
        if rid not in ids or rid in seen:
            raise ValueError("Unknown or duplicate contract-local fixed-check requirement ID")
        seen.add(rid)
        if not isinstance(row["check_id"], str) or not row["check_id"].strip():
            raise ValueError("Fixed-check ID is required")
        for key in ("test_ids", "source_paths"):
            values = row[key]
            if (
                not isinstance(values, list)
                or any(not isinstance(v, str) or not v.strip() for v in values)
                or len(values) != len(set(values))
            ):
                raise ValueError("Fixed-check test/source IDs must be unique text lists")
        for name in row["source_paths"]:
            path = Path(name)
            if path.is_absolute() or ".." in path.parts or name in (".", ""):
                raise ValueError("Fixed-check sources must be relative artifact paths")
        if row["scope"] == "whole_check":
            if row["test_ids"] or row["source_paths"] or type(row["expected_exit"]) is not int:
                raise ValueError("Whole-check scope requires an integer process exit and no subset")
        elif row["scope"] == "exact_tests":
            if not row["test_ids"] or not row["source_paths"] or row["expected_exit"] is not None:
                raise ValueError(
                    "Exact tests require explicit IDs/sources; overall exit is recorded, not relabelled"
                )
        else:
            raise ValueError("Unknown fixed-check scope")
    return copy.deepcopy(items)


def seal(task):
    items = declarations(task)
    return digest(items) if items else None


def require_seal(task, anchor):
    if seal(task) != anchor:
        raise ValueError(
            "Fixed-check contract declaration changed; use a formal successor/revision"
        )


def context_fields(task, anchor, cwd):
    require_seal(task, anchor)
    items = declarations(task)
    if not items:
        return {}  # Preserve legacy inspection digests and record-only queries.
    all_ids = [f"validation:{i}" for i in range(1, len(task.get("validation", [])) + 1)]
    return {
        "fixed_check_binding": {
            "declared": [r["requirement_id"] for r in items],
            "model_judged": [i for i in all_ids if i not in {r["requirement_id"] for r in items}],
            "legacy_unbound": FIELD not in task,
        },
        **({"check_execution_cwd": str(cwd)} if items else {}),
    }


def _path(packet):
    key = digest(packet)
    return Path(storage.RUNTIME_DIR) / "fixed-check-observations" / (key + ".yaml")


def record_verified(context, packet, actor, attempt, task_root, checks):
    """Called only after the existing collector has verified raw checks/hooks.

    Preserve negative facts too. No acceptance, retry or budget mutation here.
    The cache is protected native state, not an author-supplied proof flag.
    """
    if not declarations(context["contract"]):
        return
    rows = []
    for check in checks:
        raw = check["raw"]
        if raw["actor"] != actor or raw["native_attempt"] != attempt:
            raise ValueError("Fixed-check producer actor/attempt differs from this inspection")
        references = []
        for path, checksum in [
            (check["path"], check["sha256"]),
            (check["execution_receipt"], check["execution_sha256"]),
        ]:
            p = Path(path)
            if (
                p.is_symlink()
                or not p.is_file()
                or hashlib.sha256(p.read_bytes()).hexdigest() != checksum
            ):
                raise ValueError("Verified fixed-check original changed before binding")
            references.append({"path": str(p), "sha256": checksum})
        proof = raw.get("unittest_execution") or {}
        rows.append(
            {
                "check_id": raw["check"],
                "exit": raw["exit"],
                "source_sha256": copy.deepcopy(raw["task_file_sha256"]),
                "test_results": copy.deepcopy(proof.get("test_results")),
                "suite_paths": [proof["module"].replace(".", "/") + ".py"]
                if isinstance(proof.get("module"), str)
                and proof["module"].replace(".", "/") + ".py" in raw["task_file_sha256"]
                else [],
                "producer_actor": actor,
                "producer_attempt": attempt,
                "references": references,
            }
        )
    value = {
        "version": 1,
        "packet_sha256": digest(packet),
        "context_sha256": context["context_sha256"],
        "contract_conditions_sha256": seal(context["contract"]),
        "actor": actor,
        "attempt_id": attempt,
        "task_root": str(task_root),
        "checks": rows,
    }
    path = _path(packet)
    with storage.transaction():
        storage.ensure_safe_runtime_dir(str(path.parent))
        if path.exists():
            if storage.read_state(str(path)) != value:
                raise ValueError(
                    "Inspection packet already bound to another check attempt; preserve it"
                )
        else:
            storage.write_state(str(path), value)


def require(context, packet, actor, reference=None):
    """Same positive gate for native/host and original-proof reconsumption."""
    conditions = declarations(context["contract"])
    if not conditions:
        if reference is not None:
            raise ValueError("Fixed-check evidence lost its declared contract condition")
        return None
    path = _path(packet)
    if reference is not None and reference.get("path") != str(path):
        raise ValueError("Saved fixed-check proof belongs to another inspection")
    if not path.is_file() or path.is_symlink():
        raise ValueError("Declared fixed-check condition has no verified observation")
    checksum = hashlib.sha256(path.read_bytes()).hexdigest()
    if reference is not None and checksum != reference.get("sha256"):
        raise ValueError("Saved fixed-check observation changed")
    proof = storage.read_state(str(path))
    if (
        proof.get("version") != 1
        or proof.get("packet_sha256") != digest(packet)
        or proof.get("context_sha256") != context["context_sha256"]
        or proof.get("actor") != actor
        or proof.get("contract_conditions_sha256") != seal(context["contract"])
        or proof.get("task_root") != context.get("check_execution_cwd")
    ):
        raise ValueError("Fixed-check inspection/actor/context/contract binding differs")
    from .cto_runtime import artifact_path

    for condition in conditions:
        matches = [r for r in proof["checks"] if r.get("check_id") == condition["check_id"]]
        if len(matches) != 1:
            raise ValueError("Declared fixed-check ID has no unique verified receipt")
        row = matches[0]
        if row["producer_actor"] != actor or row["producer_attempt"] != proof["attempt_id"]:
            raise ValueError("Fixed-check producer binding differs")
        for ref in row["references"]:
            p = Path(ref["path"])
            if (
                p.is_symlink()
                or not p.is_file()
                or hashlib.sha256(p.read_bytes()).hexdigest() != ref["sha256"]
            ):
                raise ValueError("Original fixed-check receipt is missing or changed")
        paths = (
            sorted(row["source_sha256"])
            if condition["scope"] == "whole_check"
            else sorted(set(condition["source_paths"]) | set(row["suite_paths"]))
        )
        for name in paths:
            target = artifact_path(proof["task_root"], name)
            if (
                name not in row["source_sha256"]
                or not target.is_file()
                or hashlib.sha256(target.read_bytes()).hexdigest() != row["source_sha256"][name]
            ):
                raise ValueError("Contract-relevant fixed-check source is stale: " + name)
        if condition["scope"] == "whole_check":
            if row["exit"] != condition["expected_exit"]:
                raise ValueError("Declared fixed-check process exit contradicts actual receipt")
        else:
            tests = row["test_results"]
            if not isinstance(tests, list):
                raise ValueError(
                    "Partial PASS needs observed successful completion, not a start inventory"
                )
            for ident in condition["test_ids"]:
                found = [r for r in tests if isinstance(r, dict) and r.get("test_id") == ident]
                if (
                    len(found) != 1
                    or found[0].get("completed") is not True
                    or found[0].get("outcome") != "passed"
                ):
                    raise ValueError("Selected fixed test did not complete successfully: " + ident)
    return {"path": str(path), "sha256": checksum, "producer_attempt_id": proof["attempt_id"]}


def reconsume(context, packet, actor, saved):
    reference = saved.get(EVIDENCE)
    if declarations(context["contract"]) and not isinstance(reference, dict):
        raise ValueError("Saved acceptance lacks its original fixed-check evidence")
    return require(context, packet, actor, reference)
