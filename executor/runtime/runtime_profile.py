"""Reviewed OAuth-preserving per-call profile; no persistent policy change."""

import json, os
from pathlib import Path


def build(call, task, cwd, native, *, bindings, trusted_code, binary, writes, network):
    call, task, cwd, native = map(lambda p: Path(p).resolve(), [call, task, cwd, native])
    if (
        call.is_relative_to(task)
        or task.is_relative_to(call)
        or call.is_relative_to(cwd)
        or cwd.is_relative_to(call)
    ):
        raise PermissionError("Public workspace and private collector must be separate")
    reads = [
        (task, True),
        (cwd, True),
        (native, True),
        (call / "runtime-scratch", True),
        (Path(binary).resolve(), False),
        (Path.home() / ".claude.json", False),
        (Path.home() / ".claude/settings.json", False),
        (Path.home() / ".claude/settings.local.json", False),
        (Path.home() / ".claude/.credentials.json", False),
        (Path.home() / "Library/Keychains/login.keychain-db", False),
        (Path("/private/tmp/claude-" + str(os.getuid())), False),
        (Path("/tmp/claude-" + str(os.getuid())), False),
    ]
    reads += [(Path(p).resolve(), False) for p in [*bindings, *trusted_code]]
    # Python's importer lists the trusted source directory before opening an
    # allowlisted module. Permit that directory only, never its file subtree.
    reads += [(Path(p).resolve().parent, False) for p in trusted_code]
    own = (
        "(require-any "
        + "".join(
            "(" + ("subpath" if subtree else "literal") + " " + json.dumps(str(path)) + ")"
            for path, subtree in reads
        )
        + ")"
    )
    userdata = '(require-any (subpath "/Users") (subpath "/Volumes") (subpath "/private/tmp") (subpath "/private/var/folders"))'
    allowed_writes = (
        "(require-any (subpath "
        + json.dumps(str(call))
        + ") (subpath "
        + json.dumps(str(native))
        + ") "
        + "".join("(literal " + json.dumps(str(Path(p).resolve())) + ")" for p in writes)
        + ")"
    )
    return (
        "(version 1)\n(allow default)\n"
        + ("" if network else "(deny network*)\n")
        + "(deny file-read-data (require-all "
        + userdata
        + " (require-not "
        + own
        + ")))\n(deny file-write* (require-not "
        + allowed_writes
        + "))\n(deny file-write-unlink)\n"
    )
