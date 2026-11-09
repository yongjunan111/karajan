"""Only proven, paired directory Read EISDIR under pinned CLI2.1.295.

Hook facts are captured at call time. Old records without these facts remain
fatal. Failed Read records never become successful artifact/readback receipts.
"""

import hashlib
import json
from pathlib import Path
import re
import stat

VERSION = "bound-directory-read-usage-v1"
CLI_VERSION = "2.1.295"
CLI_SHA256 = "0116ee2e0a513900b633d9951367f18747686478e2b462805b8c31609f047f70"


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def policy(binary_sha256):
    return {
        "version": VERSION,
        "cli_version": CLI_VERSION,
        "binary_sha256": binary_sha256,
        "classifier_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "failed_reads_are_success_evidence": False,
    }


def target_facts(path, binding):
    """No-follow type/identity and scoped target facts; no permissions are granted."""
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts:
        raise PermissionError("Read facts require an absolute nontraversing target")
    if any(p.is_symlink() for p in [path, *path.parents]):
        raise PermissionError("Read facts reject symlink target/ancestor")
    if not any(path.is_relative_to(Path(root)) for root in binding["visible_roots"]):
        raise PermissionError("Read facts target outside visible roots")
    if any(
        path.is_relative_to(Path(root)) or Path(root).is_relative_to(path)
        for root in binding.get("private_roots", [])
    ):
        raise PermissionError("Read facts target overlaps protected roots")
    try:
        info = path.lstat()
    except FileNotFoundError:
        return {"version": VERSION, "path": str(path), "target_kind": "absent"}
    kind = (
        "directory"
        if stat.S_ISDIR(info.st_mode)
        else "regular"
        if stat.S_ISREG(info.st_mode)
        else "other"
    )
    if kind == "regular" and info.st_nlink != 1:
        raise PermissionError("Read facts reject hardlinked regular target")
    if kind == "directory":
        for child in path.rglob("*"):
            if child.is_symlink():
                raise PermissionError("Read facts reject directory containing a symlink")
            if child.is_file() and child.stat().st_nlink != 1:
                raise PermissionError("Read facts reject directory containing a hardlink")
    return {
        "version": VERSION,
        "path": str(path),
        "target_kind": kind,
        "device": info.st_dev,
        "inode": info.st_ino,
        "mode": info.st_mode,
        "nlink": info.st_nlink,
    }


def recoverable_reads(hooks, binding):
    """Strict positive recognition; unknown/missing/changed evidence grants nothing."""
    if binding.get("read_usage_policy") != policy(CLI_SHA256):
        return []
    fields = ("actor", "role", "native_attempt", "session_id")
    expected = (
        binding["actor"],
        binding["role"],
        binding["attempt_id"],
        binding["expected_session_id"],
    )
    if any(tuple(row.get(k) for k in fields) != expected for row in hooks):
        return []
    starts = [row for row in hooks if row.get("hook_event") == "SessionStart"]
    finals = [
        row
        for row in hooks
        if row.get("hook_event") == "PreToolUse"
        and row.get("tool") == "StructuredOutput"
        and not row.get("denied")
    ]
    if len(starts) != 1 or len(finals) != 1:
        return []
    pre = [row for row in hooks if row.get("hook_event") == "PreToolUse"]
    ids = [row.get("tool_use_id") for row in pre]
    if any(not isinstance(x, str) or not x for x in ids) or len(ids) != len(set(ids)):
        return []
    recognized = []
    for first in pre:
        if first.get("tool") != "Read" or "denied" not in first or first["denied"] is not None:
            continue
        ident = first["tool_use_id"]
        completions = [
            row
            for row in hooks
            if row.get("tool_use_id") == ident and row.get("hook_event") != "PreToolUse"
        ]
        if len(completions) != 1:
            continue
        last = completions[0]
        if last.get("hook_event") != "PostToolUseFailure" or last.get("tool") != "Read":
            continue
        if (
            "denied" not in last
            or last["denied"] is not None
            or last.get("tool_response") is not None
        ):
            continue
        if not isinstance(last.get("tool_error"), str):
            continue
        match = re.fullmatch(
            r"EISDIR: illegal operation on a directory, read '([^']+)'", last["tool_error"]
        )
        if not match:
            continue
        path = match.group(1)
        if (
            first.get("observed") != {"path": path, "sha256": None}
            or last.get("observed") != first["observed"]
        ):
            continue
        facts = first.get("read_target_facts")
        postfacts = last.get("read_target_facts")
        if (
            not isinstance(facts, dict)
            or facts != postfacts
            or facts.get("target_kind") != "directory"
        ):
            continue
        if first.get("read_input_sha256") != last.get("read_input_sha256") or not re.fullmatch(
            "[0-9a-f]{64}", str(first.get("read_input_sha256"))
        ):
            continue
        times = [
            starts[0].get("recorded_ns"),
            first.get("recorded_ns"),
            last.get("recorded_ns"),
            finals[0].get("recorded_ns"),
        ]
        if any(type(t) is not int for t in times) or not times[0] < times[1] < times[2] < times[3]:
            continue
        try:
            current = target_facts(path, binding)
        except (OSError, KeyError, TypeError, ValueError, PermissionError):
            continue
        if current != facts:
            continue
        recognized.append(
            {
                "policy": VERSION,
                "classification": "readonly_directory_type_error",
                "tool_use_id": ident,
                "path": path,
                "target_facts": facts,
                "pre_record_sha256": digest(first),
                "failure_record_sha256": digest(last),
                "read_input_sha256": first["read_input_sha256"],
                "original_error": last["tool_error"],
                "pre_recorded_ns": times[1],
                "failure_recorded_ns": times[2],
                "successful_read_evidence": False,
                "retry_or_new_provider_call": False,
            }
        )
    return recognized
