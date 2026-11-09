#!/usr/bin/env python3
"""Worker launcher helper — launches Claude in interactive mode with bootstrap context.

Called by dispatch via tmux send-keys. Keeps the tmux command line short and
avoids quoting issues by reading the bootstrap path as a CLI argument.

Uses positional prompt (NOT -p) so Claude starts an interactive session that
stays alive after the initial response. -p is one-shot mode.

This script runs as a standalone process (not as a package import), so it keeps
its config lookup self-contained. It honors KARAJAN_STATE_ROOT when live state
is kept outside the product repo.
"""

import os
import sys
import argparse
import subprocess
import json

STATE_ROOT_ENV = "KARAJAN_STATE_ROOT"


def _load_config_standalone():
    """Load config.yaml from the active state root."""
    # Repo root is two levels up from lib/worker_launch.py
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    state_root = os.environ.get(STATE_ROOT_ENV)
    if state_root:
        state_root = os.path.abspath(os.path.expanduser(state_root))
    else:
        state_root = os.path.join(repo_root, ".orchestrator")
    config_path = os.path.join(state_root, "config.yaml")

    if repo_root not in sys.path:
        sys.path.insert(0, repo_root)
    from lib.config import load_config

    return load_config(path=config_path)


def build_cmd(bootstrap_path: str, config: dict) -> list:
    """Build the claude CLI command from config. Separated for testability."""
    from lib.config import validate_config

    validate_config(config)
    claude_bin = config.get("worker", {}).get("claude_bin", "claude") or "claude"
    mode = config.get("worker", {}).get("permissions_mode", "normal")

    cmd = [claude_bin]
    if mode == "skip-permissions":
        cmd.append("--dangerously-skip-permissions")
    elif mode == "auto":
        cmd.extend(["--permission-mode", "auto"])

    # Set model from config (e.g., "opus" for team lead sessions)
    model = config.get("worker", {}).get("model")
    if model:
        cmd.extend(["--model", str(model)])

    # MCP servers: claude-peers is typically configured globally via 'claude mcp add'.
    # Workers inherit global MCP config automatically.

    prompt = f"Read {bootstrap_path} for your assignment and execute the task described in it."
    cmd.append(prompt)
    return cmd


def main():
    parser = argparse.ArgumentParser(description="Supervise one fenced worker launch attempt")
    parser.add_argument("bootstrap_path")
    parser.add_argument("--session-id", required=True)
    parser.add_argument("--attempt-token", required=True)
    args = parser.parse_args()
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from lib.sessions import (
        claim_worker_attempt,
        acknowledge_worker,
        finish_worker_attempt,
        fail_unstarted_attempt,
    )
    from lib.config import load_config

    from lib.cli_latest import preflight_cli

    # Direct invocation must not bypass the dispatch-side gate.
    try:
        if not os.path.isfile(args.bootstrap_path):
            raise FileNotFoundError(f"bootstrap file not found: {args.bootstrap_path}")
        cmd = build_cmd(args.bootstrap_path, load_config())
        provenance = preflight_cli(cmd[0], "claude")
    except Exception as exc:
        print(f"Error: official latest CLI preflight blocked: {exc}", file=sys.stderr)
        # Atomically fail only an unclaimed matching attempt; a concurrent
        # owner is preserved and receives only the existing warning.
        fail_unstarted_attempt(args.session_id, args.attempt_token, str(exc))
        return 127

    owner = os.getpid()
    if not claim_worker_attempt(args.session_id, args.attempt_token, owner):
        print(
            "Error: stale or already claimed worker attempt; worker not started.", file=sys.stderr
        )
        return 1
    try:
        if not os.path.isfile(args.bootstrap_path):
            raise FileNotFoundError(f"bootstrap file not found: {args.bootstrap_path}")
        provenance = preflight_cli(cmd[0], "claude", provenance["cli"])
        print(json.dumps({"cli_preflight": provenance}, ensure_ascii=False), flush=True)
        # Popen returns only after exec succeeded (or raises its exec error).
        # No metadata transaction is held across spawning or waiting.
        child = subprocess.Popen(cmd, env={**os.environ, "DISABLE_AUTOUPDATER": "1"})
    except Exception as e:
        finish_worker_attempt(args.session_id, args.attempt_token, owner, 127, str(e))
        print(f"Error: worker startup failed: {e}", file=sys.stderr)
        return 127

    acknowledge_worker(args.session_id, args.attempt_token, owner, child.pid)
    returncode = child.wait()
    finish_worker_attempt(args.session_id, args.attempt_token, owner, returncode)
    return returncode if returncode >= 0 else 128 - returncode


if __name__ == "__main__":
    sys.exit(main())
