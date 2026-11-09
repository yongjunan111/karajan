"""ID validation and referential integrity."""

import os
import re
import sys

from . import storage

# Slug: lowercase letters, digits, hyphens. 1-64 chars. No leading/trailing hyphen.
_SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")
SLUG_CONSTRAINTS = "lowercase letters, digits, and hyphens (1-64 chars, no leading/trailing hyphen)"
SLUG_MAX_LENGTH = 64


class SlugValidationError(SystemExit):
    """Retain CLI exit code 1 while preserving library diagnostics for hosts."""

    def __init__(self, value, label, field_path=None):
        super().__init__(1)
        self.value, self.label, self.field_path = value, label, field_path
        self.message = f"{label} '{value}' is invalid. Use {SLUG_CONSTRAINTS}."
        self.diagnostics = {
            "kind": "slug",
            "field_path": field_path,
            "value": value,
            "constraint": SLUG_CONSTRAINTS,
            "pattern": _SLUG_RE.pattern,
        }

    def __str__(self):
        return self.message

    def __reduce__(self):
        return type(self), (self.value, self.label, self.field_path)


def child_slug_contract(parent: str) -> dict:
    """Describe the exact native parent + '-' + child composition, without naming a child."""
    validate_slug(parent, "parent handoff")
    prefix = parent + "-"
    return {
        "parent_handoff": parent,
        "prefix": prefix,
        "composition": 'parent_handoff + "-" + tasks[].id',
        "maximum_handoff_length": SLUG_MAX_LENGTH,
        "minimum_child_id_length": 1,
        "maximum_child_id_length": SLUG_MAX_LENGTH - len(prefix),
        "slug_constraint": SLUG_CONSTRAINTS,
        "slug_pattern": _SLUG_RE.pattern,
    }


class ComposedSlugValidationError(SlugValidationError):
    """Preserve CLI exit1 and specific model-visible composition feedback."""

    def __init__(self, parent, child, label, field_path=None):
        self.parent, self.child = parent, child
        contract = child_slug_contract(parent)
        super().__init__(contract["prefix"] + child, label, field_path)
        self.message += (
            f" Parent '{parent}' is {len(parent)} chars; child ID may use at most "
            f"{contract['maximum_child_id_length']} chars; composed ID is {len(self.value)} chars."
        )
        self.diagnostics.update(
            kind="slug_composition",
            **contract,
            child_id=child,
            child_id_length=len(child),
            composed_id=self.value,
            composed_id_length=len(self.value),
            requested_change="Choose your own fresh slug within maximum_child_id_length; preserve the task and rework_of lineage. If no legal child ID fits, escalate the parent ID constraint.",
        )

    def __reduce__(self):
        return type(self), (self.parent, self.child, self.label, self.field_path)


def compose_child_slug(parent: str, child: str, label: str, *, field_path=None) -> str:
    """Use the unchanged native slug validator boundary for every composed child ID."""
    contract = child_slug_contract(parent)
    validate_slug(child, "child task id", field_path=field_path)
    value = contract["prefix"] + child
    if len(value) > SLUG_MAX_LENGTH or not _SLUG_RE.fullmatch(value):
        error = ComposedSlugValidationError(parent, child, label, field_path)
        print("Error: " + str(error), file=sys.stderr)
        raise error
    return value


# tmux pane target: pane id format `%N` where N is one or more digits.
# Mirrors lib/dispatch.py's _TMUX_TARGET_RE — both must stay in sync.
_TMUX_TARGET_RE = re.compile(r"^%[0-9]+$")

# tmux session name: letters, digits, underscore, hyphen. Must be non-empty.
# Mirrors lib/dispatch.py's _TMUX_NAME_RE — both must stay in sync.
_TMUX_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def is_slug_safe(value: str) -> bool:
    """Return True if value matches the slug pattern, False otherwise."""
    return bool(value) and bool(_SLUG_RE.match(value))


def validate_slug(value: str, label: str, *, field_path=None) -> None:
    """Exit with error if value is not a valid slug."""
    if not _SLUG_RE.match(value):
        error = SlugValidationError(value, label, field_path)
        print("Error: " + str(error), file=sys.stderr)
        raise error


def validate_tmux_target(value: str, label: str) -> None:
    """Exit with error if value is not a safe tmux pane target.

    A safe tmux pane target is `%N` where N is one or more digits (e.g. `%12`).
    Anything else — slugs, shell metacharacters, bare `%`, `%abc` — is rejected
    at the CLI boundary so authoritative session state never holds a structurally
    invalid tmux_target.
    """
    if not value or not _TMUX_TARGET_RE.match(value):
        print(
            f"Error: {label} '{value}' is invalid. "
            f"Use the tmux pane id format '%N' where N is one or more digits "
            f"(e.g. '%12').",
            file=sys.stderr,
        )
        sys.exit(1)


def is_tmux_name_safe(value: str) -> bool:
    """Return True if value is a safe tmux session name, False otherwise."""
    return bool(value) and bool(_TMUX_NAME_RE.match(value))


def validate_tmux_session(value: str, label: str) -> None:
    """Exit with error if value is not a safe tmux session name.

    A safe tmux session name contains only letters, digits, underscore, and
    hyphen. Anything with shell metacharacters, whitespace, or empty values is
    rejected at the CLI boundary so authoritative session state never holds a
    structurally unsafe tmux_session that later feeds tmux subprocess calls.
    """
    if not value or not _TMUX_NAME_RE.match(value):
        print(
            f"Error: {label} '{value}' is invalid. "
            f"Use letters, digits, underscore, and hyphen only (non-empty).",
            file=sys.stderr,
        )
        sys.exit(1)


def require_room(room_id: str) -> None:
    """Exit if room doesn't exist or has no valid state.yaml."""
    validate_slug(room_id, "room_id")
    d = storage.room_dir(room_id)
    sp = storage.room_state_path(room_id)
    if not os.path.isdir(d):
        print(f"Error: room '{room_id}' does not exist.", file=sys.stderr)
        sys.exit(1)
    if not os.path.isfile(sp):
        print(f"Error: room '{room_id}' has no state.yaml.", file=sys.stderr)
        sys.exit(1)
    # Validate YAML is loadable
    try:
        state = storage.read_state(sp)
        if not isinstance(state, dict) or "room" not in state:
            raise ValueError("missing 'room' section")
    except Exception as e:
        print(f"Error: room '{room_id}' has invalid state.yaml: {e}", file=sys.stderr)
        sys.exit(1)


def require_handoff(handoff_id: str) -> None:
    """Exit if handoff doesn't exist."""
    validate_slug(handoff_id, "handoff_id")
    p = storage.handoff_path(handoff_id)
    if not os.path.isfile(p):
        print(f"Error: handoff '{handoff_id}' does not exist.", file=sys.stderr)
        sys.exit(1)


def require_peer(peer_id: str) -> None:
    """Exit if peer_id is not in peer_registry.yaml."""
    validate_slug(peer_id, "peer_id")
    if not os.path.isfile(storage.PEER_REGISTRY_PATH):
        print(f"Error: peer registry not found.", file=sys.stderr)
        sys.exit(1)
    reg = storage.read_state(storage.PEER_REGISTRY_PATH)
    peers = reg.get("peers") or []
    known_ids = {p.get("id") for p in peers if isinstance(p, dict)}
    if peer_id not in known_ids:
        print(f"Error: peer '{peer_id}' not found in peer_registry.yaml.", file=sys.stderr)
        sys.exit(1)


VALID_SESSION_MODES = {"ephemeral", "warm", "persistent"}
VALID_SESSION_STATUSES = {"offline", "idle", "busy"}


def require_session(session_id: str) -> None:
    """Exit if session does not exist."""
    validate_slug(session_id, "session_id")
    path = storage.session_path(session_id)
    if not os.path.isfile(path):
        print(f"Error: session '{session_id}' does not exist.", file=sys.stderr)
        sys.exit(1)
