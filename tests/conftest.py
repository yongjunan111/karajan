"""Keep unit/CLI tests from accidentally invoking the operator's runtimes.

This is a tripwire for direct subprocesses, not a security sandbox. Deliberate
live-runtime integration tests belong in a separate, explicitly isolated suite.
"""

import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess

import pytest


@pytest.fixture(autouse=True)
def no_live_worker_runtime(monkeypatch):
    real_popen = subprocess.Popen
    attempted = []

    def guarded_popen(args, *positional, **kwargs):
        tokens = shlex.split(args) if isinstance(args, str) else args
        executable = kwargs.get("executable") or (tokens[0] if tokens else "")
        name = os.path.basename(os.fsdecode(executable))
        if name in {"tmux", "claude", "codex"}:
            attempted.append(name)
            raise AssertionError(f"Unmocked runtime subprocess in test: {name}")
        return real_popen(args, *positional, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", guarded_popen)
    yield
    assert not attempted, f"Tests attempted live runtime subprocesses: {attempted}"


# Exact node IDs frozen from an empty-HOME baseline run, not a file-wide skip.
_PINNED_CLI_TEST_IDS = frozenset(
    json.loads(Path(__file__).with_name("pinned_cli_test_ids.json").read_text(encoding="utf-8"))
)
_PINNED_CLI_SKIP_REASON = (
    "pinned Claude CLI 2.1.302 not installed at ~/.local/share/claude/versions/2.1.302"
)


def _pinned_claude_identity_available():
    from lib.cli_pinned import BINARY, CHECKSUM

    binary = Path(BINARY)
    try:
        return (
            binary.is_file()
            and not binary.is_symlink()
            and hashlib.sha256(binary.read_bytes()).hexdigest() == CHECKSUM
        )
    except OSError:
        return False


# This file also runs itself as a plain script (python -I), so its skip lives here
# and the file itself stays free of pytest imports.
_SANDBOX_TEST_FILE = "tests/test_executor_finish_classification.py"
_SANDBOX_SKIP_REASON = "macOS only: needs /usr/bin/sandbox-exec"


def pytest_collection_modifyitems(items):
    if not os.path.exists("/usr/bin/sandbox-exec"):
        for item in items:
            if item.nodeid.startswith(_SANDBOX_TEST_FILE + "::"):
                item.add_marker(pytest.mark.skip(reason=_SANDBOX_SKIP_REASON))
    selected = [item for item in items if item.nodeid in _PINNED_CLI_TEST_IDS]
    if not selected or _pinned_claude_identity_available():
        return
    # Skip before even module-scoped fixtures can try to use the missing identity.
    for item in selected:
        item.add_marker(pytest.mark.skip(reason=_PINNED_CLI_SKIP_REASON))
