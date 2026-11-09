"""Existing scoped tool hook plus byte-binding observation; never authors decisions."""

from pathlib import Path
import sys, json, hashlib, uuid

p = Path(sys.argv[1])
raw = p.read_bytes()
assert hashlib.sha256(raw).hexdigest() == sys.argv[2]
binding = json.loads(raw)
sys.path.insert(0, binding["runtime_root"])
from cli_hook import handle

raw_event = sys.stdin.buffer.read()
event = json.loads(raw_event)
custom_denial = None
denied_path = None
if event.get("tool_name") == "StructuredOutput":
    if event.get("session_id") != binding["expected_session_id"]:
        out = {"continue": False, "stopReason": "Formatter session mismatch"}
        code = 2
        custom_denial = out["stopReason"]
    else:
        (Path(binding["capture_root"]) / ("formatter-" + uuid.uuid4().hex + ".json")).write_text(
            json.dumps(
                {
                    "session": event.get("session_id"),
                    "observer_only": True,
                    "native_validation_unchanged": True,
                    "input_sha256": hashlib.sha256(
                        json.dumps(event.get("tool_input"), sort_keys=True).encode()
                    ).hexdigest(),
                }
            )
        )
        out = {"hookSpecificOutput": {"hookEventName": event["hook_event_name"]}}
        code = 0
elif (
    event.get("hook_event_name") == "PreToolUse"
    and event.get("tool_name") in ("Read", "Glob", "Grep")
    and "readable_files" in binding
):
    data = event.get("tool_input") or {}
    value = data.get("file_path", data.get("path"))
    target = (
        Path(value)
        if isinstance(value, str) and Path(value).is_absolute()
        else Path(event.get("cwd", "")) / str(value or "")
    )
    if event.get("tool_name") == "Read" and str(target) in binding.get("readable_dirs", []):
        out, code = handle(binding, event, raw_stdin=raw_event)
    elif str(target) not in binding["readable_files"]:
        out = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": "Path is not a verified current-stage input",
            }
        }
        code = 2
        custom_denial = "Path is not a verified current-stage input"
        denied_path = str(target)
    else:
        out, code = handle(binding, event, raw_stdin=raw_event)
else:
    out, code = handle(binding, event, raw_stdin=raw_event)
if event.get("tool_name") == "Write" and event.get("hook_event_name") in (
    "PreToolUse",
    "PostToolUse",
):
    data = event.get("tool_input", {})
    target = Path(data.get("file_path", ""))
    content = data.get("content")
    ok = code == 0 and isinstance(content, str) and str(target) in binding["writable_files"]
    row = {
        "tool": "Write",
        "event": event["hook_event_name"],
        "session": event.get("session_id"),
        "tool_use_id": event.get("tool_use_id"),
        "path": str(target),
        "content_sha256": hashlib.sha256(content.encode()).hexdigest()
        if isinstance(content, str)
        else None,
        "allowed": ok,
        "applied_sha256": hashlib.sha256(target.read_bytes()).hexdigest()
        if ok and target.is_file() and event["hook_event_name"] == "PostToolUse"
        else None,
    }
    if event["hook_event_name"] == "PostToolUse" and (
        not ok or row["content_sha256"] != row["applied_sha256"]
    ):
        out = {"continue": False, "stopReason": "Write input/application bytes differ"}
        code = 2
        custom_denial = out["stopReason"]
        denied_path = str(target)
    (Path(binding["capture_root"]) / ("write-" + uuid.uuid4().hex + ".json")).write_text(
        json.dumps(row)
    )
if custom_denial:
    row = {
        "actor": binding["actor"],
        "role": binding["role"],
        "native_attempt": binding["attempt_id"],
        "hook_event": event.get("hook_event_name"),
        "session_id": event.get("session_id"),
        "tool_use_id": event.get("tool_use_id"),
        "denied": True,
        "tool": event.get("tool_name"),
        "path": denied_path,
        "reason": custom_denial,
    }
    (Path(binding["capture_root"]) / ("hook-" + uuid.uuid4().hex + ".json")).write_text(
        json.dumps(row)
    )
print(json.dumps(out))
sys.exit(code)
