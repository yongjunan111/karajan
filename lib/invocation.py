"""Keep product and state identity explicit when crossing process boundaries."""

import os
import shlex
import sys

from . import storage


def get_orchctl_invocation() -> tuple:
    """Use the product venv when available, otherwise the running interpreter."""
    repo_root = os.path.abspath(storage.REPO_ROOT)
    local_python = os.path.join(repo_root, ".venv", "bin", "python")
    python = (
        local_python
        if os.path.isfile(local_python) and os.access(local_python, os.X_OK)
        else os.path.abspath(sys.executable)
    )
    return python, os.path.join(repo_root, "orchctl")


def child_env() -> dict:
    """Pin the already-resolved state root, independent of a child's cwd."""
    env = os.environ.copy()
    env[storage.STATE_ROOT_ENV] = os.path.abspath(storage.ORCHESTRATOR_DIR)
    return env


def pinned_shell_command(argv) -> str:
    """A self-contained shell command, safe even in an existing tmux server."""
    return shlex.join(
        [
            "env",
            f"{storage.STATE_ROOT_ENV}={os.path.abspath(storage.ORCHESTRATOR_DIR)}",
            *argv,
        ]
    )


def shell_command(*args: str) -> str:
    """Render an absolute CLI command without depending on shell variables."""
    return pinned_shell_command([*get_orchctl_invocation(), *args])
