"""Shared checkpoint identity reader and no-overwrite artifact publication."""

from dataclasses import dataclass
from datetime import datetime
import json
import os
import re
import stat
import tempfile

from . import storage
from .validators import is_slug_safe


_META_TAG = "<!-- karajan-checkpoint"
_META_PREFIX = _META_TAG + " "
_EVENT_RE = re.compile(r"[A-Za-z0-9_-]+")


def _safe_id(value):
    return isinstance(value, str) and value == value.strip() and is_slug_safe(value)


def _validate_metadata(metadata):
    if not isinstance(metadata, dict) or type(metadata.get("schema")) is not int:
        raise ValueError("invalid checkpoint schema")
    if metadata["schema"] != 1 or not _safe_id(metadata.get("session_id")):
        raise ValueError("invalid checkpoint session identity")
    for key in ("handoff_id", "room_id"):
        if key not in metadata or (metadata[key] is not None and not _safe_id(metadata[key])):
            raise ValueError(f"invalid checkpoint {key}")
    event = metadata.get("event")
    if not isinstance(event, str) or not _EVENT_RE.fullmatch(event):
        raise ValueError("invalid checkpoint event")
    timestamp = metadata.get("created_at")
    if (
        not isinstance(timestamp, str)
        or datetime.fromisoformat(timestamp.replace("Z", "+00:00")).tzinfo is None
    ):
        raise ValueError("invalid checkpoint timestamp")
    return metadata


def metadata_line(session_id, event, handoff_id, room_id, created_at):
    metadata = _validate_metadata(
        dict(
            schema=1,
            session_id=session_id,
            handoff_id=handoff_id,
            room_id=room_id,
            event=event,
            created_at=created_at,
        )
    )
    return _META_PREFIX + json.dumps(metadata, sort_keys=True) + " -->"


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate checkpoint metadata key")
        result[key] = value
    return result


def _field(lines, label, optional=False):
    prefix = f"- **{label}:** "
    values = [line[len(prefix) :] for line in lines if line.startswith(prefix)]
    if optional and not values:
        return None
    if len(values) != 1:
        raise ValueError(f"missing or ambiguous legacy {label}")
    return values[0]


def _legacy_metadata(content):
    """Accept the old generated header/sections only when identity is unique.

    Filenames and arbitrary prose cannot establish identity. Duplicate sections,
    duplicate identity fields, and contradictory room references fail closed.
    """
    lines = content.splitlines()
    title = "# Session Checkpoint: "
    if not lines or not lines[0].startswith(title):
        raise ValueError("not a legacy checkpoint")
    if sum(line.startswith(title) for line in lines) != 1:
        raise ValueError("ambiguous legacy session")
    sections = {}
    positions = []
    for name in ("Session", "Handoff", "Room"):
        indices = [i for i, line in enumerate(lines) if line == f"## {name}"]
        if len(indices) != 1:
            raise ValueError("missing or ambiguous legacy section")
        start = indices[0]
        positions.append(start)
        end = next(
            (i for i in range(start + 1, len(lines)) if lines[i].startswith("#")), len(lines)
        )
        sections[name] = lines[start + 1 : end]
    if positions != sorted(positions):
        raise ValueError("out-of-order legacy sections")

    def ref(value):
        return None if value == "(none)" else value

    room_id = ref(_field(sections["Room"], "ID"))
    handoff_room = _field(sections["Handoff"], "Room", optional=True)
    if handoff_room is not None and ref(handoff_room) != room_id:
        raise ValueError("contradictory legacy room identity")
    return _validate_metadata(
        dict(
            schema=1,
            session_id=lines[0][len(title) :],
            handoff_id=ref(_field(sections["Handoff"], "ID")),
            room_id=room_id,
            event=_field(lines[: positions[0]], "Event"),
            created_at=_field(lines[: positions[0]], "Generated at"),
        )
    )


def _metadata(content):
    first_line = content.split("\n", 1)[0]
    if first_line.startswith(_META_TAG):
        if not first_line.startswith(_META_PREFIX) or not first_line.endswith(" -->"):
            raise ValueError("malformed checkpoint metadata")
        return _validate_metadata(
            json.loads(
                first_line[len(_META_PREFIX) : -4],
                object_pairs_hook=_unique_pairs,
            )
        )
    # Damaged/misplaced new metadata must not downgrade to legacy parsing.
    if _META_TAG in content:
        raise ValueError("misplaced checkpoint metadata")
    return _legacy_metadata(content)


def _safe_directory(directory):
    if os.path.islink(storage.ORCHESTRATOR_DIR):
        raise ValueError("state root is a symlink")
    storage._check_parent_chain_no_symlinks(storage.ORCHESTRATOR_DIR, directory)
    return os.path.realpath(directory)


@dataclass(frozen=True)
class Checkpoint:
    path: str
    metadata: dict
    content: str
    mtime_ns: int

    @property
    def snippet(self):
        return "\n".join(self.content.splitlines()[:30]).rstrip()


def read_checkpoints(directory):
    """Read regular checkpoint files once; ignore unreadable/ambiguous records."""
    records = []
    try:
        _safe_directory(directory)
        with os.scandir(directory) as entries:
            for entry in entries:
                if not entry.name.endswith(".md") or not entry.is_file(follow_symlinks=False):
                    continue
                try:
                    fd = os.open(entry.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                    with os.fdopen(fd, encoding="utf-8") as stream:
                        info = os.fstat(stream.fileno())
                        if not stat.S_ISREG(info.st_mode):
                            continue
                        content = stream.read()
                    metadata = _metadata(content)
                    records.append(Checkpoint(entry.path, metadata, content, info.st_mtime_ns))
                except (OSError, ValueError, TypeError, RecursionError):
                    continue
    except (OSError, ValueError):
        return []
    return sorted(records, key=lambda record: (record.mtime_ns, record.path), reverse=True)


def latest_checkpoint(directory, session_id=None, handoff_id=None, room_id=None):
    lookups = [
        (key, value)
        for key, value in (
            ("session_id", session_id),
            ("handoff_id", handoff_id),
            ("room_id", room_id),
        )
        if _safe_id(value)
    ]
    if not lookups:
        return None
    records = read_checkpoints(directory)
    for key, value in lookups:
        for record in records:
            if record.metadata[key] == value:
                return record
    return None


def publish_checkpoint(directory, filename, content):
    """Atomically publish complete content, adding a suffix on regular-file collision.

    Hard-link creation is atomic and fails if a destination already exists;
    unlike replace(), it cannot erase a concurrent or earlier checkpoint.
    """
    if os.path.basename(filename) != filename or not filename.endswith(".md"):
        raise ValueError("invalid checkpoint filename")
    real_directory = _safe_directory(directory)
    storage.ensure_safe_runtime_dir(directory)
    _safe_directory(directory)
    fd, temporary = tempfile.mkstemp(prefix=".checkpoint.tmp.", dir=real_directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        stem = filename[:-3]
        for sequence in range(10000):
            name = filename if sequence == 0 else f"{stem}-{sequence:04d}.md"
            target = os.path.join(real_directory, name)
            _safe_directory(directory)
            try:
                os.link(temporary, target, follow_symlinks=False)
                return os.path.join(directory, name)
            except FileExistsError:
                if not stat.S_ISREG(os.lstat(target).st_mode):
                    raise ValueError("checkpoint target is a symlink or non-regular file")
        raise FileExistsError("too many checkpoint filename collisions")
    finally:
        os.unlink(temporary)
