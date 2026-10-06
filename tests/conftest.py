"""Keep unit/CLI tests from accidentally invoking the operator's runtimes.

This is a tripwire for direct subprocesses, not a security sandbox. Deliberate
live-runtime integration tests belong in a separate, explicitly isolated suite.
"""
import os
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
