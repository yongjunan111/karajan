"""Keep model-owned files outside the operator's orchestration state."""

from pathlib import Path

from . import storage


def _require_outside(path, roots):
    """Reject the actual state root selected by storage's environment/default.

    Resolve aliases and absent descendants; containment is component-based, not
    a string prefix. Existing artifact/output checks still own traversal, file
    type, symlink and hardlink validation.
    """
    target = Path(path).resolve()

    # storage selects KARAJAN_STATE_ROOT or the product's default .orchestrator.
    # A similarly named, inactive task directory is not automatically state.
    def within(root):
        if target == root or target.is_relative_to(root):
            return True
        # resolve() preserves spelling on case-insensitive macOS volumes.
        # Compare existing ancestors by identity without lowercasing paths on
        # case-sensitive filesystems or creating a filesystem probe.
        for ancestor in (target, *target.parents):
            try:
                if ancestor.samefile(root):
                    return True
            except FileNotFoundError:
                pass
        return False

    if any(within(root) for root in roots):
        raise PermissionError(
            "Model ownership/output cannot target orchestration state or host judgment output"
        )
    return path


def require_model_target(path, cwd):
    """Model-named ownership/output excludes both operator-owned namespaces."""
    return _require_outside(
        path,
        (Path(storage.ORCHESTRATOR_DIR).resolve(), (Path(cwd) / ".karajan-host-output").resolve()),
    )


def require_host_decision_target(path):
    """Host-chosen decision.json storage; callers must not pass source targets.

    The host fixes the path before a model starts. The stdout decision contract
    lets the model return an object, never choose a directory or filename.
    Authoritative orchestration state remains forbidden for host artifacts too.
    """
    if Path(path).name != "decision.json":
        raise PermissionError("Host judgment output must be decision.json")
    return _require_outside(path, (Path(storage.ORCHESTRATOR_DIR).resolve(),))
