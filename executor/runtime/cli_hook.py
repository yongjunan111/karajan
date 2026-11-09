"""Call-local Claude command hook; no permanent settings or permission grants."""

import argparse, hashlib, json, os, sys, time, uuid
from pathlib import Path


def handle(binding, event, raw_stdin=None):
    kind = event.get("hook_event_name")
    tool = event.get("tool_name")
    data = event.get("tool_input") or {}
    result = {"hookSpecificOutput": {"hookEventName": kind}}
    denied = None
    observed = {}
    recoverable = False
    feedback = None
    read_facts = None
    read_input_sha = None
    if __package__:
        from .stdout_contract import OutputFeedback, validate_bound, digest, feedback_evidence
    else:
        from stdout_contract import OutputFeedback, validate_bound, digest, feedback_evidence
    try:
        if kind != "SessionStart" and event.get("session_id") != binding.get("expected_session_id"):
            raise PermissionError("Tool session differs from startup binding")
        if kind == "SessionStart":
            if event.get("model") and event["model"] != binding["model"]:
                raise PermissionError("Startup model differs from explicit role binding")
            if (
                binding.get("expected_session_id")
                and event.get("session_id") != binding["expected_session_id"]
            ):
                raise PermissionError("Startup session differs from fresh bound UUID")
        elif kind == "PreToolUse":
            if tool == "StructuredOutput":
                if not event.get("tool_use_id"):
                    raise PermissionError("Formatter tool identity missing")
                observed = {
                    "output_payload_sha256": digest(data),
                    "schema_sha256": binding["output_contract"]["schema_sha256"],
                }
                validate_bound(data, binding)
            elif tool not in {
                "Read",
                "Write",
                "Edit",
                "Glob",
                "Grep",
                "mcp__f0_checks__public_test",
                "mcp__f0_checks__integration_test",
            }:
                raise PermissionError("Tool outside scoped F0 tools")
            if tool == "StructuredOutput":
                pass
            elif tool.startswith("mcp__"):
                if data:
                    raise PermissionError("Check tools take no arbitrary argv or path input")
            else:
                if binding.get("output_contract") and tool in {"Write", "Edit"}:
                    raise PermissionError("Model output must use bound stdout transport")
                for key in ["pattern"] if tool == "Glob" else ["glob"] if tool == "Grep" else []:
                    pattern = data.get(key)
                    if key == "glob" and pattern is None:
                        continue
                    if (
                        not isinstance(pattern, str)
                        or not pattern
                        or pattern.startswith(("/", "~"))
                        or ".." in pattern
                        or any(c in pattern for c in ["\\", ":", "{", "}", "\x00"])
                    ):
                        raise PermissionError("Escaping or unsupported file glob rejected")
                raw = data.get("file_path", data.get("path", event.get("cwd")))
                if not isinstance(raw, str):
                    raise PermissionError("Explicit path required")
                path = Path(raw) if Path(raw).is_absolute() else Path(event["cwd"]) / raw
                if ".." in path.parts or any(x.is_symlink() for x in [path, *path.parents]):
                    raise PermissionError("Traversal/symlink path rejected")
                if any(
                    path.is_relative_to(Path(root)) or Path(root).is_relative_to(path)
                    for root in binding.get("private_roots", [])
                ):
                    raise PermissionError(
                        "Read path overlaps protected evaluator or collector root"
                    )
                if not any(path.is_relative_to(Path(root)) for root in binding["visible_roots"]):
                    raise PermissionError("Path outside role-visible roots")
                if tool in {"Write", "Edit"} and str(path) not in binding["writable_files"]:
                    raise PermissionError("Write outside exact role ownership")
                if path.is_file() and path.stat().st_nlink != 1:
                    raise PermissionError("Hardlink rejected")
                observed = {
                    "path": str(path),
                    "sha256": hashlib.sha256(path.read_bytes()).hexdigest()
                    if path.is_file()
                    else None,
                }
                if path.is_dir():
                    for child in path.rglob("*"):
                        if child.is_symlink():
                            raise PermissionError("Recursive read could follow a symlink")
                        if child.is_file() and child.stat().st_nlink != 1:
                            raise PermissionError("Recursive read could follow a hardlink")
        elif kind in {"PostToolUse", "PostToolUseFailure"}:
            if tool == "Read":
                raw = data.get("file_path", data.get("path"))
                if not isinstance(raw, str):
                    raise PermissionError("Read post event lacks its input path")
                path = Path(raw) if Path(raw).is_absolute() else Path(event["cwd"]) / raw
                observed = {
                    "path": str(path),
                    "sha256": hashlib.sha256(path.read_bytes()).hexdigest()
                    if path.is_file()
                    else None,
                }
        else:
            raise PermissionError("Unknown hook event")
        if tool == "Read" and kind in {"PreToolUse", "PostToolUse", "PostToolUseFailure"}:
            if __package__:
                from .read_usage_evidence import target_facts, digest as read_digest
            else:
                from read_usage_evidence import target_facts, digest as read_digest
            read_facts = target_facts(observed["path"], binding)
            read_input_sha = read_digest(data)
    except OutputFeedback as error:
        # Typed feedback is possible only after the session/tool binding passed.
        if (
            kind == "PreToolUse"
            and tool == "StructuredOutput"
            and binding.get("output_contract", {}).get("feedback_policy") == "schema-feedback-v1"
        ):
            feedback = feedback_evidence(data, binding, error)
            recoverable = True
            denied = "Recoverable output validation: " + error.category + " at " + error.field_path
        else:
            denied = "Output validation failed without recoverable policy"
    except (PermissionError, ValueError, TypeError, OSError, KeyError) as error:
        denied = str(error)
    record = {
        "actor": binding["actor"],
        "role": binding["role"],
        "native_attempt": binding["attempt_id"],
        "hook_event": kind,
        "session_id": event.get("session_id"),
        "tool_use_id": event.get("tool_use_id"),
        "tool": tool,
        "observed": observed,
        "denied": denied,
        "recorded_ns": time.time_ns(),
        "recoverable": recoverable,
        "output_feedback": feedback,
        "model_observed": event.get("model"),
        "effort_observed": event.get("effort"),
        "inference_by_hook": False,
    }
    if read_facts is not None:
        record["read_target_facts"] = read_facts
        record["read_input_sha256"] = read_input_sha
        record["read_usage_recovery"] = binding.get(
            "read_usage_recovery",
            {"reason": "legacy_binding; eligibility requires the strict classifier"},
        )
    if tool in {"mcp__f0_checks__public_test", "mcp__f0_checks__integration_test"}:
        record["tool_input"] = data
        if raw_stdin is not None:
            path = Path(binding["capture_root"]) / ("mcp-hook-stdin-" + uuid.uuid4().hex + ".bin")
            with path.open("xb") as stream:
                stream.write(raw_stdin)
            record["raw_stdin"] = {
                "path": str(path),
                "sha256": hashlib.sha256(raw_stdin).hexdigest(),
                "bytes": len(raw_stdin),
                "normalization": False,
            }
    # Raw tool output stays private; do not collect thoughts or environment secrets.
    if kind in {"PostToolUse", "PostToolUseFailure"}:
        record["tool_response"] = event.get("tool_response")
        record["tool_error"] = event.get("error")
    with (Path(binding["capture_root"]) / ("hook-" + uuid.uuid4().hex + ".json")).open(
        "x"
    ) as stream:
        json.dump(record, stream)
    if denied:
        if kind == "PreToolUse":
            result["hookSpecificOutput"].update(
                permissionDecision="deny", permissionDecisionReason=denied
            )
        else:
            result = {"continue": False, "stopReason": denied}
    return result, 2 if denied else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--binding", required=True)
    parser.add_argument("--sha256", required=True)
    args = parser.parse_args()
    try:
        raw = Path(args.binding).read_bytes()
        if hashlib.sha256(raw).hexdigest() != args.sha256:
            raise PermissionError("Call hook binding changed")
        event_bytes = sys.stdin.buffer.read()
        output, code = handle(json.loads(raw), json.loads(event_bytes), raw_stdin=event_bytes)
        print(json.dumps(output))
        raise SystemExit(code)
    except (OSError, ValueError, KeyError, PermissionError) as error:
        print(
            json.dumps(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "permissionDecision": "deny",
                        "permissionDecisionReason": str(error),
                    }
                }
            )
        )
        raise SystemExit(2)
