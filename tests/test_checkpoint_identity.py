"""Checkpoint identity is structured, exact, and shared by every reader."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os

import pytest

from lib import bootstrap, checkpoints, idle_snapshot, session_cleanup, storage


NOW = "2026-09-16T00:00:00Z"
META_PREFIX = "<!-- karajan-checkpoint "


@pytest.fixture
def checkpoint_dir(tmp_path, monkeypatch):
    state = tmp_path / "state"
    runtime = state / "runtime"
    directory = runtime / "checkpoints"
    for key, path in {
        "ORCHESTRATOR_DIR": state,
        "RUNTIME_DIR": runtime,
        "SESSIONS_DIR": runtime / "sessions",
        "ROOMS_DIR": state / "rooms",
        "HANDOFFS_DIR": state / "handoffs",
    }.items():
        path.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(storage, key, str(path))
    directory.mkdir()
    monkeypatch.setattr(bootstrap, "CHECKPOINTS_DIR", str(directory))
    monkeypatch.setattr(checkpoints, "CHECKPOINTS_DIR", str(directory))
    monkeypatch.setattr(storage, "now_iso", lambda: NOW)
    return directory


def legacy(session="dev", handoff="h1", room="r1", note="old record", event="manual"):
    """Representative format emitted before structured metadata was added."""
    return (
        f"# Session Checkpoint: {session}\n\n"
        f"- **Event:** {event}\n- **Generated at:** {NOW}\n"
        f"- **Note:** {note}\n\n## Session\n- **Peer ID:** worker\n"
        f"\n## Handoff\n- **ID:** {handoff or '(none)'}\n"
        "- (handoff state not available)\n"
        f"\n## Room\n- **ID:** {room or '(none)'}\n"
        "- (room state not available)\n\n---\nDerived checkpoint.\n"
    )


def structured(**overrides):
    metadata = dict(
        schema=1, session_id="dev", handoff_id="h1", room_id="r1", event="manual", created_at=NOW
    )
    metadata.update(overrides)
    return META_PREFIX + json.dumps(metadata) + " -->\n" + legacy()


def write_cp(directory, filename, content, mtime=100):
    path = directory / filename
    path.write_text(content)
    os.utime(path, (mtime, mtime))
    return str(path)


def read_session(reader, session):
    if reader == "bootstrap":
        return bootstrap._find_latest_checkpoint(session, "", "")[0]
    if reader == "idle":
        return idle_snapshot._latest_checkpoint(session)
    return session_cleanup._has_checkpoint(session)


@pytest.mark.parametrize("reader", ["bootstrap", "idle", "cleanup"])
def test_session_prefix_is_not_identity(checkpoint_dir, reader):
    write_cp(checkpoint_dir, "dev-api-manual-old.md", legacy(session="dev-api"))
    assert not read_session(reader, "dev")


@pytest.mark.parametrize("reader", ["bootstrap", "idle", "cleanup"])
def test_exact_session_wins_over_newer_prefix(checkpoint_dir, reader):
    expected = write_cp(checkpoint_dir, "unrelated-filename.md", legacy())
    write_cp(checkpoint_dir, "dev-api-manual-new.md", legacy(session="dev-api"), 200)
    result = read_session(reader, "dev")
    assert result == (True if reader == "cleanup" else expected)


@pytest.mark.parametrize(
    "handoff,room,note",
    [
        ("h10", "r1", "ordinary"),
        ("h1-api", "r1", "ordinary"),
        ("other", "h1", "ordinary"),
        ("other", "r1", "mentions **ID:** h1"),
    ],
)
def test_handoff_match_is_exact_and_section_scoped(checkpoint_dir, handoff, room, note):
    write_cp(checkpoint_dir, "worker-manual.md", legacy("worker", handoff, room, note))
    assert bootstrap._find_latest_checkpoint("absent", "h1", "") == (None, None)


@pytest.mark.parametrize(
    "handoff,room,note",
    [
        ("h1", "r10", "ordinary"),
        ("h1", "r1-api", "ordinary"),
        ("r1", "other", "ordinary"),
        ("h1", "other", "mentions **Room:** r1"),
    ],
)
def test_room_match_is_exact_and_section_scoped(checkpoint_dir, handoff, room, note):
    write_cp(checkpoint_dir, "worker-manual.md", legacy("worker", handoff, room, note))
    assert bootstrap._find_latest_checkpoint("absent", "", "r1") == (None, None)


def test_priority_remains_session_then_handoff_then_room(checkpoint_dir):
    session = write_cp(checkpoint_dir, "session.md", legacy(), 100)
    handoff = write_cp(checkpoint_dir, "handoff.md", legacy("worker", "h1", "r1"), 200)
    room = write_cp(checkpoint_dir, "room.md", legacy("other", "h2", "r1"), 300)
    assert bootstrap._find_latest_checkpoint("dev", "h1", "r1")[0] == session
    assert bootstrap._find_latest_checkpoint("absent", "h1", "r1")[0] == handoff
    assert bootstrap._find_latest_checkpoint("absent", "absent", "r1")[0] == room


@pytest.mark.parametrize(
    "event,handoff,room",
    [
        ("manual-checkpoint", "h1-api", "r1"),
        ("shell-exit", None, None),
    ],
)
def test_unambiguous_legacy_checkpoint_remains_readable(checkpoint_dir, event, handoff, room):
    expected = write_cp(
        checkpoint_dir, f"dev-{event}-old.md", legacy(event=event, handoff=handoff, room=room)
    )
    assert bootstrap._find_latest_checkpoint("dev", "", "")[0] == expected
    assert idle_snapshot._latest_checkpoint("dev") == expected
    assert session_cleanup._has_checkpoint("dev")


def test_legacy_loaded_sections_and_long_notes_remain_readable(checkpoint_dir):
    content = (
        legacy(note="long note " * 600)
        .replace(
            "- (handoff state not available)",
            "- **Room:** r1\n- **Status:** completed\n- **Summary:** mentions **ID:** h10",
        )
        .replace(
            "- (room state not available)",
            "- **Goal:** finish\n\n### Lifecycle\n- **Phase:** review",
        )
    )
    expected = write_cp(checkpoint_dir, "worker-old.md", content)
    assert bootstrap._find_latest_checkpoint("absent", "h1", "")[0] == expected
    assert bootstrap._find_latest_checkpoint("absent", "", "r1")[0] == expected


def test_legacy_conflicting_room_references_are_ignored(checkpoint_dir):
    content = legacy().replace("- (handoff state not available)", "- **Room:** other-room")
    write_cp(checkpoint_dir, "dev-manual-old.md", content)
    assert bootstrap._find_latest_checkpoint("dev", "h1", "r1") == (None, None)


@pytest.mark.parametrize(
    "body",
    [
        "# checkpoint\n",
        legacy(note="note\n\n## Handoff\n- **ID:** injected"),
        legacy().replace("- **ID:** h1", "- **ID:** h1\n- **ID:** h2"),
        legacy().replace("- **ID:** h1", "- **ID:** ../h1"),
        legacy().replace("## Room", "## Handoff"),
    ],
)
def test_ambiguous_or_unsafe_legacy_is_ignored(checkpoint_dir, body):
    write_cp(checkpoint_dir, "dev-manual-old.md", body)
    assert bootstrap._find_latest_checkpoint("dev", "h1", "r1") == (None, None)
    assert not idle_snapshot._latest_checkpoint("dev")
    assert not session_cleanup._has_checkpoint("dev")


@pytest.mark.parametrize(
    "overrides",
    [
        {"session_id": "../dev"},
        {"session_id": ["dev"]},
        {"handoff_id": "h1\n"},
        {"room_id": "../r1"},
        {"schema": 99},
        {"schema": True},
        {"event": "../manual"},
        {"created_at": "invalid"},
    ],
)
def test_invalid_metadata_never_falls_back_to_prose(checkpoint_dir, overrides):
    write_cp(checkpoint_dir, "dev-manual-old.md", structured(**overrides))
    assert bootstrap._find_latest_checkpoint("dev", "h1", "r1") == (None, None)
    assert not idle_snapshot._latest_checkpoint("dev")
    assert not session_cleanup._has_checkpoint("dev")


@pytest.mark.parametrize(
    "prefix",
    [
        META_PREFIX + "{broken} -->\n",
        META_PREFIX + '{"session_id":"dev","session_id":"other"} -->\n',
    ],
)
def test_malformed_or_duplicate_metadata_is_ignored(checkpoint_dir, prefix):
    write_cp(checkpoint_dir, "dev-manual-old.md", prefix + legacy())
    assert bootstrap._find_latest_checkpoint("dev", "h1", "r1") == (None, None)


@pytest.mark.parametrize("reader", ["bootstrap", "idle", "cleanup"])
def test_deeply_nested_invalid_metadata_does_not_hide_valid_records(checkpoint_dir, reader):
    expected = write_cp(checkpoint_dir, "valid.md", structured())
    malformed = META_PREFIX + "[" * 1500 + "0" + "]" * 1500 + " -->\n"
    write_cp(checkpoint_dir, "nested.md", malformed, 200)
    assert read_session(reader, "dev") == (True if reader == "cleanup" else expected)


def test_structured_metadata_owns_identity_even_when_body_mentions_other_ids(checkpoint_dir):
    expected = write_cp(
        checkpoint_dir,
        "anything.md",
        structured(session_id="actual", handoff_id="actual-handoff", room_id="actual-room"),
    )
    assert bootstrap._find_latest_checkpoint("actual", "", "")[0] == expected
    assert bootstrap._find_latest_checkpoint("absent", "h1", "r1") == (None, None)


def make_session(session="dev"):
    storage.write_state(
        storage.session_path(session),
        {"session": {"id": session, "room_id": "r1", "handoff_id": "h1"}},
    )


def emit(note, event="manual"):
    checkpoints.cmd_session_checkpoint(argparse.Namespace(session_id="dev", event=event, note=note))


def test_same_second_writes_all_survive(checkpoint_dir):
    make_session()
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(emit, ["one", "two", "three", "four"]))
    files = list(checkpoint_dir.glob("*.md"))
    assert len(files) == 4
    for note in ["one", "two", "three", "four"]:
        assert sum(f"- **Note:** {note}\n" in path.read_text() for path in files) == 1
    assert not list(checkpoint_dir.glob(".*.tmp.*"))


def test_collision_preserves_existing_artifact(checkpoint_dir):
    make_session()
    existing = checkpoint_dir / "dev-manual-2026-09-16T00-00-00Z.md"
    existing.write_text("existing checkpoint content")
    emit("new checkpoint")
    assert existing.read_text() == "existing checkpoint content"
    assert len(list(checkpoint_dir.glob("*.md"))) == 2


def test_publication_failure_leaves_no_partial_checkpoint(checkpoint_dir, monkeypatch):
    from lib import checkpoint_index

    make_session()

    def failed_link(source, destination, **kwargs):
        with open(source) as stream:
            complete = stream.read()
        assert "- **Note:** final content" in complete
        assert "Do not edit manually." in complete
        raise OSError("publication unavailable")

    monkeypatch.setattr(checkpoint_index.os, "link", failed_link)
    with pytest.raises(SystemExit):
        emit("final content")
    assert list(checkpoint_dir.iterdir()) == []


def test_writer_publishes_validated_structured_identity(checkpoint_dir):
    make_session()
    emit("mentions **ID:** another-handoff")
    first_line = next(checkpoint_dir.glob("*.md")).read_text().splitlines()[0]
    assert first_line.startswith(META_PREFIX)
    metadata = json.loads(first_line[len(META_PREFIX) : -4])
    assert metadata == dict(
        schema=1, session_id="dev", handoff_id="h1", room_id="r1", event="manual", created_at=NOW
    )


@pytest.mark.parametrize("reader", ["bootstrap", "idle", "cleanup"])
def test_readers_ignore_symlinked_files(checkpoint_dir, reader, tmp_path):
    outside = tmp_path / "outside.md"
    outside.write_text(legacy())
    (checkpoint_dir / "dev-manual-old.md").symlink_to(outside)
    assert not read_session(reader, "dev")


def test_writer_refuses_symlink_target(checkpoint_dir, tmp_path):
    make_session()
    outside = tmp_path / "outside.md"
    outside.write_text("unchanged")
    (checkpoint_dir / "dev-manual-2026-09-16T00-00-00Z.md").symlink_to(outside)
    with pytest.raises(SystemExit):
        emit("must not write")
    assert outside.read_text() == "unchanged"


@pytest.mark.parametrize("component", ["checkpoints", "runtime"])
def test_writer_and_readers_refuse_symlink_directories(checkpoint_dir, component):
    make_session()
    original = checkpoint_dir if component == "checkpoints" else checkpoint_dir.parent
    moved = original.with_name(original.name + "-real")
    original.rename(moved)
    original.symlink_to(moved, target_is_directory=True)
    target = moved if component == "checkpoints" else moved / "checkpoints"
    write_cp(target, "dev-manual-old.md", legacy())
    with pytest.raises(SystemExit):
        emit("must not write")
    assert not read_session("bootstrap", "dev")
    assert not read_session("idle", "dev")
    assert not read_session("cleanup", "dev")
