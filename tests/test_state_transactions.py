"""Cooperative state transactions, real process/thread exclusion and recovery."""

import json
import base64
import hashlib
import os
from pathlib import Path
import select
import subprocess
import sys
import threading

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lib import storage


@pytest.fixture
def state_root(tmp_path, monkeypatch):
    root = tmp_path / "state"
    root.mkdir()
    monkeypatch.setattr(storage, "ORCHESTRATOR_DIR", str(root))
    monkeypatch.setenv("KARAJAN_STATE_ROOT", str(root))
    return root


def child(code, root):
    return subprocess.Popen(
        [sys.executable, "-c", code],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "KARAJAN_STATE_ROOT": str(root)},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def test_multi_file_commit_is_write_through_and_nested(state_root):
    one, two, log = [state_root / name for name in ("one.yaml", "two.yaml", "log.md")]
    with storage.transaction():
        storage.write_state(str(one), {"value": 1})
        assert one.is_file()
        with storage.transaction():
            storage.write_state(str(two), {"value": 2})
            storage.append_log(str(log), "one event\n")
        assert storage.read_state(str(two)) == {"value": 2}
    assert storage.read_state(str(one)) == {"value": 1}
    assert log.read_text() == "one event\n"


@pytest.mark.parametrize("error", [RuntimeError("failed"), SystemExit(1), KeyboardInterrupt()])
def test_failure_restores_exact_yaml_and_log_and_removes_new_files(state_root, error):
    original, created, log = [state_root / name for name in ("old.yaml", "new.yaml", "log.md")]
    original.write_text("# preserve formatting\nvalue: old\n")
    log.write_text("before\n")
    before = original.read_bytes()
    with pytest.raises(type(error)):
        with storage.transaction():
            storage.write_state(str(original), {"value": "new"})
            storage.write_state(str(created), {"value": "new"})
            storage.append_log(str(log), "event\n")
            storage.append_log(str(log), "second event\n")
            raise error
    assert original.read_bytes() == before
    assert not created.exists()
    assert log.read_text() == "before\n"


def test_caught_nested_error_marks_whole_transaction_for_rollback(state_root):
    path = state_root / "state.yaml"
    path.write_text("value: old\n")
    with pytest.raises(Exception, match="rollback"):
        with storage.transaction():
            storage.write_state(str(path), {"value": "outer"})
            try:
                with storage.transaction():
                    storage.write_state(str(path), {"value": "inner"})
                    raise RuntimeError("nested failure")
            except RuntimeError:
                pass
    assert storage.read_state(str(path)) == {"value": "old"}


def test_mutation_decorator_preserves_signature_and_rolls_back(state_root):
    path = state_root / "state.yaml"

    @storage.mutation
    def update_example(value):
        """Example command."""
        storage.write_state(str(path), {"value": value})
        raise SystemExit(1)

    assert update_example.__name__ == "update_example"
    assert update_example.__doc__ == "Example command."
    with pytest.raises(SystemExit):
        update_example("attempt")
    assert not path.exists()


def test_reader_thread_waits_for_complete_transaction(state_root):
    path = state_root / "state.yaml"
    started, finished = threading.Event(), threading.Event()
    observed = []

    def reader():
        started.set()
        observed.append(storage.read_state(str(path)))
        finished.set()

    with storage.transaction():
        storage.write_state(str(path), {"value": "partial"})
        worker = threading.Thread(target=reader)
        worker.start()
        assert started.wait(2)
        assert not finished.wait(0.1)
        storage.write_state(str(path), {"value": "complete"})
    worker.join(3)
    assert not worker.is_alive()
    assert observed == [{"value": "complete"}]


def test_concurrent_thread_read_modify_write_does_not_lose_updates(state_root):
    path = state_root / "count.yaml"
    storage.write_state(str(path), {"count": 0})
    errors = []

    def increment():
        try:
            for _ in range(5):
                with storage.transaction():
                    state = storage.read_state(str(path))
                    storage.write_state(str(path), {"count": state["count"] + 1})
        except BaseException as error:
            errors.append(error)

    workers = [threading.Thread(target=increment) for _ in range(3)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(5)
        assert not worker.is_alive()
    assert not errors
    assert storage.read_state(str(path)) == {"count": 15}


def test_other_process_reader_waits_for_commit(state_root):
    path = state_root / "state.yaml"
    process = None
    try:
        with storage.transaction():
            storage.write_state(str(path), {"value": "partial"})
            process = child(
                """
from lib import storage
import os
print('started', flush=True)
print(storage.read_state(os.path.join(storage.ORCHESTRATOR_DIR, 'state.yaml'))['value'], flush=True)
""",
                state_root,
            )
            assert process.stdout.readline().strip() == "started"
            assert not select.select([process.stdout], [], [], 0.15)[0]
            storage.write_state(str(path), {"value": "complete"})
        out, err = process.communicate(timeout=5)
        assert process.returncode == 0, err
        assert out.strip() == "complete"
    finally:
        if process is not None and process.poll() is None:
            process.kill()
            process.wait()


def test_process_crash_rolls_back_before_next_read_without_duplicate_logs(state_root):
    original = state_root / "old.yaml"
    original.write_text("value: old\n")
    (state_root / "log.md").write_text("before\n")
    process = child(
        """
from lib import storage
import os
root = storage.ORCHESTRATOR_DIR
with storage.transaction():
    storage.write_state(os.path.join(root, 'old.yaml'), {'value': 'partial'})
    storage.write_state(os.path.join(root, 'new.yaml'), {'value': 'partial'})
    storage.append_log(os.path.join(root, 'log.md'), 'uncommitted event\\n')
    os._exit(17)
""",
        state_root,
    )
    _, err = process.communicate(timeout=5)
    assert process.returncode == 17, err
    assert yaml.safe_load(original.read_text())["value"] == "partial"
    assert storage.read_state(str(original)) == {"value": "old"}
    assert not (state_root / "new.yaml").exists()
    assert (state_root / "log.md").read_text() == "before\n"
    storage.read_state(str(original))
    storage.append_log(str(state_root / "log.md"), "committed event\n")
    assert (state_root / "log.md").read_text() == "before\ncommitted event\n"


def test_corrupt_recovery_journal_fails_closed(state_root):
    from lib import state_transactions

    journal = state_root / state_transactions.JOURNAL_NAME
    journal.write_text("{not valid json")
    path = state_root / "state.yaml"
    path.write_text("value: unchanged\n")
    with pytest.raises(Exception, match="journal"):
        storage.read_state(str(path))
    with pytest.raises(Exception, match="journal"):
        storage.write_state(str(path), {"value": "changed"})
    assert path.read_text() == "value: unchanged\n"
    assert journal.read_text() == "{not valid json"


def test_transaction_rejects_outside_target_and_symlinks(state_root, tmp_path):
    outside = tmp_path / "outside.yaml"
    outside.write_text("value: outside\n")
    link = state_root / "link.yaml"
    link.symlink_to(outside)
    for path in (outside, link):
        with pytest.raises((ValueError, OSError)):
            with storage.transaction():
                storage.write_state(str(path), {"value": "escaped"})
    assert outside.read_text() == "value: outside\n"


def test_symlinked_root_and_lockfile_are_refused(state_root, tmp_path, monkeypatch):
    from lib import state_transactions

    alias = tmp_path / "root-alias"
    alias.symlink_to(state_root, target_is_directory=True)
    with pytest.raises((ValueError, OSError)):
        with storage.transaction(str(alias)):
            pass
    outside = tmp_path / "outside-lock"
    outside.write_text("untouched")
    (state_root / state_transactions.LOCK_NAME).symlink_to(outside)
    with pytest.raises((ValueError, OSError)):
        with storage.transaction():
            pass
    assert outside.read_text() == "untouched"


def test_recovery_refuses_journal_path_escape_before_any_restore(state_root, tmp_path):
    from lib import state_transactions

    outside = tmp_path / "outside.yaml"
    outside.write_text("untouched")
    journal = {
        "version": 1,
        "status": "active",
        "entries": [
            {"path": "../outside.yaml", "exists": False, "data": None, "mode": 384},
        ],
    }
    (state_root / state_transactions.JOURNAL_NAME).write_text(json.dumps(journal))
    with pytest.raises(Exception, match="journal|outside|escape|path"):
        with storage.transaction():
            pass
    assert outside.read_text() == "untouched"


@pytest.mark.parametrize("result", [1, 2, 0, True, False, None])
def test_command_integer_failure_rolls_back_but_boolean_is_not_exit_code(state_root, result):
    path = state_root / "state.yaml"

    @storage.mutation
    def command():
        storage.write_state(str(path), {"value": "written"})
        return result

    assert command() is result
    assert path.exists() is not (type(result) is int and result != 0)


def test_safe_text_writer_enlists_with_yaml_and_log(state_root):
    text = state_root / "nested" / "artifact.md"
    with pytest.raises(RuntimeError):
        with storage.transaction():
            storage.safe_write_text(str(state_root), str(text), "partial artifact")
            storage.write_state(str(state_root / "state.yaml"), {"partial": True})
            raise RuntimeError("abort")
    assert not text.exists()
    assert not (state_root / "state.yaml").exists()


def test_after_commit_runs_unlocked_and_callback_failure_does_not_undo_commit(state_root, capsys):
    from lib import state_transactions

    path = state_root / "state.yaml"
    observed = []

    def optional_work():
        assert state_transactions.current() is None
        observed.append(storage.read_state(str(path)))
        raise SystemExit(3)

    with storage.transaction():
        storage.write_state(str(path), {"committed": True})
        storage.after_commit(optional_work)
        assert observed == []
    assert observed == [{"committed": True}]
    assert "post-commit callback failed" in capsys.readouterr().err
    assert storage.read_state(str(path)) == {"committed": True}
    with pytest.raises(RuntimeError):
        with storage.transaction():
            storage.after_commit(lambda: observed.append("must not run"))
            raise RuntimeError("abort")
    assert observed == [{"committed": True}]


def test_journal_publish_failure_prevents_partial_multi_file_mutation(state_root, monkeypatch):
    from lib import state_transactions

    one, two = state_root / "one.yaml", state_root / "two.yaml"
    one.write_text("value: first-old\n")
    two.write_text("value: second-old\n")
    original = state_transactions._Transaction._publish

    def fail_second_image(self, status):
        if status == "active" and len(self.entries) == 2:
            raise OSError("injected journal failure")
        original(self, status)

    monkeypatch.setattr(state_transactions._Transaction, "_publish", fail_second_image)
    with pytest.raises(OSError, match="injected"):
        with storage.transaction():
            storage.write_state(str(one), {"value": "new"})
            storage.write_state(str(two), {"value": "new"})
    assert one.read_text() == "value: first-old\n"
    assert two.read_text() == "value: second-old\n"


def test_crash_after_commit_marker_keeps_committed_changes(state_root):
    path = state_root / "state.yaml"
    path.write_text("value: old\n")
    process = child(
        """
from lib import storage, state_transactions
import os
state_transactions._Transaction._clear_journal = lambda self: os._exit(19)
with storage.transaction():
    storage.write_state(os.path.join(storage.ORCHESTRATOR_DIR, 'state.yaml'), {'value': 'committed'})
    storage.append_log(os.path.join(storage.ORCHESTRATOR_DIR, 'log.md'), 'one committed event\\n')
""",
        state_root,
    )
    _, err = process.communicate(timeout=5)
    assert process.returncode == 19, err
    assert storage.read_state(str(path)) == {"value": "committed"}
    assert (state_root / "log.md").read_text() == "one committed event\n"
    storage.read_state(str(path))
    assert (state_root / "log.md").read_text() == "one committed event\n"


def test_crash_during_rollback_can_be_recovered_again(state_root):
    for name in ("one.yaml", "two.yaml"):
        (state_root / name).write_text("value: old\n")
    (state_root / "log.md").write_text("before\n")
    process = child(
        """
from lib import storage
import os
with storage.transaction():
    for name in ('one.yaml', 'two.yaml'):
        storage.write_state(os.path.join(storage.ORCHESTRATOR_DIR, name), {'value': 'partial'})
    storage.append_log(os.path.join(storage.ORCHESTRATOR_DIR, 'log.md'), 'uncommitted\\n')
    os._exit(17)
""",
        state_root,
    )
    _, err = process.communicate(timeout=5)
    assert process.returncode == 17, err
    recovery = child(
        """
from lib import storage, state_transactions
import os
original = state_transactions._Transaction._atomic_write
def interrupt(self, relative, data, mode=0o600):
    original(self, relative, data, mode)
    if relative == 'log.md':
        os._exit(18)
state_transactions._Transaction._atomic_write = interrupt
storage.read_state(os.path.join(storage.ORCHESTRATOR_DIR, 'one.yaml'))
""",
        state_root,
    )
    _, err = recovery.communicate(timeout=5)
    assert recovery.returncode == 18, err
    assert (state_root / "log.md").read_text() == "before\n"
    assert storage.read_state(str(state_root / "one.yaml")) == {"value": "old"}
    assert storage.read_state(str(state_root / "two.yaml")) == {"value": "old"}
    assert (state_root / "log.md").read_text() == "before\n"


@pytest.mark.skipif(not hasattr(os, "fork"), reason="POSIX fork only")
def test_forked_child_does_not_inherit_reentrant_ownership(state_root):
    path = state_root / "state.yaml"
    read_fd, write_fd = os.pipe()
    pid = None
    try:
        with storage.transaction():
            storage.write_state(str(path), {"value": "partial"})
            pid = os.fork()
            if pid == 0:
                try:
                    os.close(read_fd)
                    os.write(write_fd, b"ready\n")
                    value = storage.read_state(str(path))["value"]
                    os.write(write_fd, value.encode() + b"\n")
                    os._exit(0)
                except BaseException:
                    os._exit(3)
            os.close(write_fd)
            write_fd = None
            assert os.read(read_fd, 6) == b"ready\n"
            assert not select.select([read_fd], [], [], 0.15)[0]
            storage.write_state(str(path), {"value": "complete"})
        assert select.select([read_fd], [], [], 5)[0]
        assert os.read(read_fd, 100) == b"complete\n"
        _, status = os.waitpid(pid, 0)
        pid = None
        assert os.waitstatus_to_exitcode(status) == 0
    finally:
        os.close(read_fd)
        if write_fd is not None:
            os.close(write_fd)
        if pid:
            os.kill(pid, 9)
            os.waitpid(pid, 0)


def test_lock_inode_is_stable_across_transactions(state_root):
    from lib import state_transactions

    with storage.transaction():
        pass
    lock = state_root / state_transactions.LOCK_NAME
    inode = lock.stat().st_ino
    with storage.transaction():
        pass
    assert lock.stat().st_ino == inode


def test_missing_parent_failure_leaves_no_unrecoverable_journal(state_root):
    with pytest.raises(FileNotFoundError):
        storage.write_state(str(state_root / "missing" / "state.yaml"), {"value": "new"})
    path = state_root / "valid.yaml"
    storage.write_state(str(path), {"value": "works"})
    assert storage.read_state(str(path)) == {"value": "works"}


def test_safe_text_outside_transaction_root_is_refused_before_directory_creation(
    state_root, tmp_path
):
    outside = tmp_path / "outside"
    with pytest.raises(ValueError, match="outside"):
        with storage.transaction():
            storage.safe_write_text(str(outside), str(outside / "nested" / "file.md"), "escaped")
    assert not outside.exists()


def test_entire_journal_is_validated_before_any_restore(state_root, tmp_path):
    from lib import state_transactions

    path = state_root / "state.yaml"
    path.write_text("value: partial\n")
    original = b"value: old\n"
    journal = {
        "version": 1,
        "status": "active",
        "entries": [
            {"path": "../outside.yaml", "exists": False, "data": None, "mode": 384},
            {
                "path": "state.yaml",
                "exists": True,
                "data": base64.b64encode(original).decode(),
                "sha256": hashlib.sha256(original).hexdigest(),
                "mode": 384,
            },
        ],
    }
    (state_root / state_transactions.JOURNAL_NAME).write_text(json.dumps(journal))
    with pytest.raises(Exception, match="journal"):
        storage.read_state(str(path))
    assert path.read_text() == "value: partial\n"


def test_concurrent_process_updates_are_serialized(state_root):
    path = state_root / "count.yaml"
    storage.write_state(str(path), {"count": 0})
    script = """
from lib import storage
import os
path = os.path.join(storage.ORCHESTRATOR_DIR, 'count.yaml')
for _ in range(5):
    with storage.transaction():
        state = storage.read_state(path)
        storage.write_state(path, {'count': state['count'] + 1})
"""
    workers = [child(script, state_root) for _ in range(3)]
    try:
        for process in workers:
            _, err = process.communicate(timeout=5)
            assert process.returncode == 0, err
    finally:
        for process in workers:
            if process.poll() is None:
                process.kill()
                process.wait()
    assert storage.read_state(str(path)) == {"count": 15}
