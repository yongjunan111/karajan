"""orchctl doctor — environment and configuration health check."""

import os
import shutil
import subprocess
import sys

from . import storage
from .config import CONFIG_PATH, load_config, ConfigError


def cmd_doctor(args):
    """Run core health checks plus optional runtime readiness checks."""
    core_checks = [
        ("Python version", _check_python),
        ("PyYAML importable", _check_pyyaml),
        ("State root directory", _check_orchestrator_dir),
        ("Room template", _check_template),
        ("Peer registry", _check_peer_registry),
        ("Handoffs directory", _check_handoffs_dir),
        ("Runtime directories", _check_runtime_dirs),
        ("Config file", _check_config),
    ]
    runtime_checks = [
        ("tmux available", _check_tmux),
        ("claude CLI available", _check_claude),
    ]
    core_only = getattr(args, "core", False)
    runtime = getattr(args, "runtime", None)
    if core_only and runtime:
        print("Error: --core and --runtime are mutually exclusive.", file=sys.stderr)
        sys.exit(2)
    enforce_runtime = runtime == "tmux-claude"

    print("orchctl doctor")
    print("=" * 50)
    print()

    core_result = _run_check_group("Core checks", core_checks)
    runtime_result = None
    if not core_only:
        runtime_result = _run_check_group(
            "Runtime checks: tmux-claude",
            runtime_checks,
            optional=not enforce_runtime,
            require_ok=enforce_runtime,
        )

    print()
    _print_result("Core result", core_result)
    if runtime_result:
        _print_result("Runtime result", runtime_result)

    core_failed = core_result["failed"] > 0
    runtime_failed = bool(runtime_result and runtime_result["failed"] > 0)
    if core_failed or runtime_failed:
        print()
        if core_failed:
            print(
                "Fix the core FAIL items above to use orchctl. Run 'orchctl init' to set up missing directories."
            )
        if runtime_failed:
            print("Fix the runtime FAIL items above to use the tmux-claude reference deployment.")
        sys.exit(1)
    if core_result["warnings"] > 0 or (runtime_result and runtime_result["warnings"] > 0):
        print()
        print("Warnings are non-blocking but may affect some features.")


def _run_check_group(title, checks, optional=False, require_ok=False):
    print(title)
    print("-" * len(title))

    result = {"total": len(checks), "passed": 0, "warnings": 0, "failed": 0}
    for name, check_fn in checks:
        status, detail = check_fn()
        if optional and status == "fail":
            status = "warn"
        if require_ok and status != "ok":
            status = "fail"

        icon = {"ok": "OK", "warn": "WARN", "fail": "FAIL"}[status]
        print(f"  [{icon:4s}] {name}")
        if detail:
            for line in detail.splitlines():
                print(f"         {line}")

        if status == "ok":
            result["passed"] += 1
        elif status == "warn":
            result["warnings"] += 1
        else:
            result["failed"] += 1

    print()
    return result


def _print_result(label, result):
    print(
        f"{label}: {result['passed']} passed, {result['warnings']} warnings, "
        f"{result['failed']} failed (of {result['total']})"
    )


def _check_python():
    v = sys.version_info
    if v >= (3, 11):
        return "ok", f"Python {v.major}.{v.minor}.{v.micro}"
    return "fail", f"Python {v.major}.{v.minor}.{v.micro} — requires 3.11+"


def _check_pyyaml():
    try:
        import yaml

        return "ok", f"PyYAML {yaml.__version__}"
    except ImportError:
        return "fail", "PyYAML not installed. Run: uv sync"


def _check_tmux():
    path = shutil.which("tmux")
    if not path:
        return "fail", "tmux not found in PATH. Install: apt install tmux (or brew install tmux)"
    try:
        result = subprocess.run(["tmux", "-V"], capture_output=True, text=True, timeout=5)
        version = result.stdout.strip() if result.returncode == 0 else "unknown version"
        return "ok", f"{version} ({path})"
    except Exception:
        return "warn", f"tmux found at {path} but version check failed"


_CLAUDE_COMMON_PATHS = [
    os.path.expanduser("~/.local/bin/claude"),
    "/usr/local/bin/claude",
]


def _check_claude():
    try:
        config = load_config()
    except ConfigError:
        config = {}
    claude_bin = config.get("worker", {}).get("claude_bin", "claude")

    # 1. If config specifies an absolute path, check that directly
    if os.path.isabs(claude_bin):
        if os.path.isfile(claude_bin) and os.access(claude_bin, os.X_OK):
            return _check_claude_version(claude_bin, "(from config)")
        return "fail", f"'{claude_bin}' (from config) not found or not executable"

    # 2. Worker launch accepts only an absolute path, so a relative name found
    # on PATH or in a common install location is a warning naming the path to set.
    found = shutil.which(claude_bin)
    if not found and claude_bin == "claude":
        found = next(
            (
                candidate
                for candidate in _CLAUDE_COMMON_PATHS
                if os.path.isfile(candidate) and os.access(candidate, os.X_OK)
            ),
            None,
        )
    if found:
        _, detail = _check_claude_version(found, "")
        return "warn", (
            f"{detail}; worker launch needs an absolute path: "
            f"set worker.claude_bin: {os.path.abspath(found)} in config"
        )

    if claude_bin != "claude":
        return "fail", f"'{claude_bin}' (from config) not found in PATH"
    return (
        "warn",
        "claude CLI not found in PATH or common locations. Worker dispatch will not auto-launch.",
    )


def _check_claude_version(path: str, note: str):
    """Try to get version from a claude binary at the given path."""
    try:
        result = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=10)
        version = result.stdout.strip() if result.returncode == 0 else "installed"
        suffix = f" {note}" if note else ""
        return "ok", f"{version} ({path}){suffix}"
    except Exception:
        return "ok", f"Found at {path} (version check skipped)"


def _check_orchestrator_dir():
    if os.path.isdir(storage.ORCHESTRATOR_DIR):
        return "ok", storage.ORCHESTRATOR_DIR
    return "fail", f"Missing: {storage.ORCHESTRATOR_DIR}\nRun: orchctl init"


def _check_template():
    template_state = os.path.join(storage.TEMPLATE_DIR, "state.yaml")
    if os.path.isfile(template_state):
        return "ok", storage.TEMPLATE_DIR
    return "fail", f"Missing: {template_state}\nRoom creation will fail. Run: orchctl init"


def _check_peer_registry():
    if os.path.isfile(storage.PEER_REGISTRY_PATH):
        try:
            from . import storage as st

            reg = st.read_state(storage.PEER_REGISTRY_PATH)
            peers = reg.get("peers") or []
            count = len(peers)
            if count == 0:
                return (
                    "warn",
                    "Peer registry exists but has no peers. Add one: orchctl peer add <id> --type worker",
                )
            return "ok", f"{count} peer(s) registered"
        except Exception as e:
            return "fail", f"Peer registry exists but cannot be parsed: {e}"
    return "warn", f"Missing: {storage.PEER_REGISTRY_PATH}\nRun: orchctl init"


def _check_handoffs_dir():
    if os.path.isdir(storage.HANDOFFS_DIR):
        return "ok", storage.HANDOFFS_DIR
    return (
        "warn",
        f"Missing: {storage.HANDOFFS_DIR}\nWill be created on first handoff, or run: orchctl init",
    )


def _check_runtime_dirs():
    issues = []
    for name, path in [
        ("runtime/", storage.RUNTIME_DIR),
        ("runtime/sessions/", storage.SESSIONS_DIR),
    ]:
        if not os.path.isdir(path):
            issues.append(f"Missing: {name}")
    if issues:
        return "warn", "\n".join(
            issues
        ) + "\nWill be created on first dispatch, or run: orchctl init"
    return "ok", "runtime/ and runtime/sessions/ exist"


def _check_config():
    if os.path.isfile(CONFIG_PATH):
        try:
            config = load_config()
            mode = config.get("worker", {}).get("permissions_mode", "normal")
            return "ok", f"permissions_mode={mode}"
        except Exception as e:
            return "fail", f"Config parse error: {e}"
    return (
        "warn",
        f"No config.yaml found (using defaults). Copy config.example.yaml to config.yaml to customize.",
    )
