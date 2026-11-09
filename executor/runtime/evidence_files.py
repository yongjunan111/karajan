"""No-follow regular bytes and the single command-bound CLI debug alias.

This authenticates capture topology, never judgments or workflow acceptance.
"""

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import uuid


def plain(path):
    path = Path(path).absolute()
    if ".." in path.parts or "." in path.parts:
        raise PermissionError("Noncanonical evidence path")
    for parent in reversed(path.parents):
        if not stat.S_ISDIR(parent.lstat().st_mode):
            raise PermissionError("Aliased/non-directory evidence parent: " + str(parent))
    return path


def identity(st):
    return (
        st.st_dev,
        st.st_ino,
        st.st_mode,
        st.st_nlink,
        st.st_size,
        st.st_mtime_ns,
        st.st_ctime_ns,
    )


def regular(path):
    path = plain(path)
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
        raise PermissionError("Unaliased regular evidence required: " + str(path))
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        if identity(os.fstat(fd)) != identity(before):
            raise PermissionError("Evidence identity changed before reading")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            data = stream.read()
        if identity(os.fstat(fd)) != identity(before):
            raise PermissionError("Evidence changed during reading")
    finally:
        os.close(fd)
    if identity(path.lstat()) != identity(before):
        raise PermissionError("Evidence path changed during reading")
    return data, identity(before), hashlib.sha256(data).hexdigest()


def cli_debug_alias(path, work):
    """Inspect readlink text; target bytes are read through their regular path."""
    path, work = plain(path), plain(work)
    relative = path.relative_to(work)
    parts = relative.parts
    if (
        len(parts) != 5
        or parts[:3] != ("collector-private", "raw", "role-captures")
        or parts[4] != "latest"
        or not re.fullmatch("[0-9a-f]{32}", parts[3])
    ):
        raise PermissionError("Unknown evidence alias is not followed: " + str(path))
    attempt = parts[3]
    before = path.lstat()
    if not stat.S_ISLNK(before.st_mode):
        raise PermissionError("Expected CLI debug link")
    text = os.readlink(path)
    target = path.parent / "cli-debug.txt"
    if text != str(target):
        raise PermissionError("CLI debug alias target differs from exact capture path")
    command_path = work / "collector-private/raw" / attempt / "command.json"
    command_bytes, command_id, command_sha = regular(command_path)
    command = json.loads(command_bytes)
    argv = command.get("actual_role_argv", [])
    if (
        command.get("synthetic") is not False
        or argv.count("--debug-file") != 1
        or argv[argv.index("--debug-file") + 1] != str(target)
    ):
        raise PermissionError("CLI debug alias lacks exact actual command binding")
    hook_path = path.parent / "hook-binding.json"
    hook_bytes, hook_id, hook_sha = regular(hook_path)
    hook = json.loads(hook_bytes)
    session = str(uuid.UUID(attempt))
    if (
        command.get("hook_binding") != str(hook_path)
        or command.get("hook_binding_sha256") != hook_sha
        or command.get("expected_session_id") != session
        or hook.get("expected_session_id") != session
        or hook.get("attempt_id") != attempt
        or hook.get("capture_root") != str(path.parent)
        or hook.get("actor") != command.get("actor")
        or hook.get("role") != command.get("role")
    ):
        raise PermissionError("CLI debug alias hook/session binding mismatch")
    stop_binding_path = command_path.parent / "stop-binding.json"
    stop_binding_bytes, _, stop_binding_sha = regular(stop_binding_path)
    stop_binding = json.loads(stop_binding_bytes)
    stop_path = command_path.parent / ("stop-" + attempt + ".json")
    stop_bytes, _, stop_sha = regular(stop_path)
    stop = json.loads(stop_bytes)
    if (
        stop_binding.get("attempt_id") != attempt
        or stop_binding.get("stop_receipt") != str(stop_path)
        or stop_binding.get("stop_sha256") != stop_sha
        or stop.get("attempt_id") != attempt
        or stop.get("actor") != command.get("actor")
        or stop.get("captured_groups_stopped") is not True
    ):
        raise PermissionError("CLI debug alias owned stop binding mismatch")
    _, target_id, target_sha = regular(target)
    if identity(path.lstat()) != identity(before) or os.readlink(path) != text:
        raise PermissionError("CLI debug alias changed during observation")
    return {
        "original": str(path),
        "target_text": text,
        "followed": False,
        "attempt_id": attempt,
        "command_sha256": command_sha,
        "hook_binding_sha256": hook_sha,
        "stop_binding_sha256": stop_binding_sha,
        "stop_sha256": stop_sha,
        "target_original": str(target),
        "target_sha256": target_sha,
        "link_identity": identity(before),
        "target_identity": target_id,
        "command_identity": command_id,
        "hook_identity": hook_id,
        "link_topology_verified": True,
    }


def inventory(work, exclude=None):
    work = plain(work)
    regulars, aliases = set(), []
    for path in sorted(work.rglob("*")):
        if exclude and path.is_relative_to(exclude):
            continue
        st = path.lstat()
        if stat.S_ISLNK(st.st_mode):
            aliases.append(cli_debug_alias(path, work))
        elif stat.S_ISDIR(st.st_mode):
            plain(path)
        else:
            regular(path)
            regulars.add(path)
    return regulars, aliases


def copy_regular(path, target):
    data, observed, digest = regular(path)
    with Path(target).open("xb") as stream:
        stream.write(data)
    _, after, after_sha = regular(path)
    if observed != after or digest != after_sha or regular(target)[2] != digest:
        raise PermissionError("Evidence changed during preservation")
    return digest


def verify_aliases(aliases, work, sources):
    for receipt in aliases:
        if cli_debug_alias(receipt["original"], work) != receipt:
            raise PermissionError("CLI debug alias/metadata changed during preservation")
        saved = sources.get(receipt["target_original"])
        if not saved or saved["sha256"] != receipt["target_sha256"]:
            raise PermissionError("CLI debug alias target bytes not separately preserved")
        receipt["target_copy"] = saved["file"]
