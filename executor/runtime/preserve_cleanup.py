"""Experiment-only Python cleanup observer. Never calls remove/unlink/rmdir.

Install in the trusted orchctl process, not as a security boundary for solvers.
Only new, exclusively registered experiment roots are eligible for archival.
Normal replace/write operations and all Karajan decision algorithms stay intact.
"""

import datetime
import fcntl
import hashlib
import inspect
import json
import os
from pathlib import Path
import stat
import sys
import threading
import time
import uuid


_ORIGINAL_MANIFEST_WRITE = os.write


REASONS = {
    ("state_transactions.py", "_atomic_write"): "failed_atomic_write_cleanup",
    ("state_transactions.py", "_clear_journal"): "transaction_journal_clear",
    ("state_transactions.py", "_restore"): "rollback_new_state_file",
    ("storage.py", "write_state"): "failed_yaml_write_cleanup",
    ("storage.py", "_write_state_standalone"): "failed_yaml_write_cleanup",
    ("storage.py", "safe_write_text"): "failed_text_write_cleanup",
    ("checkpoint_index.py", "publish_checkpoint"): "checkpoint_temp_link_cleanup",
    ("dispatch.py", "_acquire_session_lock"): "failed_lock_write_cleanup",
    ("dispatch.py", "_release_session_lock"): "session_lock_release",
}


def fd_path(fd):
    if sys.platform == "darwin":
        value = fcntl.fcntl(fd, getattr(fcntl, "F_GETPATH", 50), b"\0" * 1024)
        return Path(os.fsdecode(value.split(b"\0", 1)[0]))
    return Path(os.readlink(f"/proc/self/fd/{fd}"))


class PreservationObserver:
    def __init__(self, archive, roots, code_roots, *, allow_test_caller=False):
        self.archive = Path(archive).resolve(strict=True)
        self.roots = [Path(p).resolve(strict=True) for p in roots]
        self.code_roots = [Path(p).resolve(strict=True) for p in code_roots]
        if not self.archive.is_dir() or any(
            self.archive == r or self.archive.is_relative_to(r) for r in self.roots
        ):
            raise ValueError("archive must be outside every active root")
        if any(self.archive.stat().st_dev != r.stat().st_dev for r in self.roots):
            raise ValueError("same-filesystem atomic rename required; no copy/delete fallback")
        # A registration receipt is written by create_root BEFORE any state writes.
        for r in self.roots:
            receipt = self.archive / (
                "root-" + hashlib.sha256(str(r).encode()).hexdigest() + ".json"
            )
            data = json.loads(receipt.read_text())
            if data.get("path") != str(r) or data.get("inode") != r.stat().st_ino:
                raise ValueError("root was not created and registered by this experiment")
        self.allow_test_caller = allow_test_caller
        self.manifest = self.archive / "manifest.jsonl"
        self._lock = threading.RLock()
        self.overhead_ns = 0
        self.archive_events = 0
        self.cleanup_attempts = 0
        self.missing_attempts = 0

    def _append(self, entry):
        fd = os.open(self.manifest, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            raw = (json.dumps(entry, sort_keys=True) + "\n").encode()
            view = memoryview(raw)
            while view:
                count = _ORIGINAL_MANIFEST_WRITE(fd, view)
                if count <= 0:
                    raise OSError("manifest append made no progress")
                view = view[count:]
            os.fsync(fd)
            archive_fd = os.open(self.archive, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(archive_fd)
            finally:
                os.close(archive_fd)
        finally:
            os.close(fd)

    def _reason(self):
        frame = inspect.currentframe().f_back
        while frame:
            path = Path(frame.f_code.co_filename).resolve()
            if any(path.is_relative_to(r / "lib") for r in self.code_roots):
                key = (path.name, frame.f_code.co_name)
                if key in REASONS:
                    return REASONS[key], str(path), frame.f_lineno
                if path.name == "handoffs.py" and "review" in frame.f_code.co_name:
                    return "adversarial_review_temp_link_cleanup", str(path), frame.f_lineno
            frame = frame.f_back
        if self.allow_test_caller:
            return "observer_validation_fixture", None, None
        raise PermissionError("cleanup caller is outside audited Karajan cleanup sites")

    def unlink(self, path, *, dir_fd=None):
        started = time.monotonic_ns()
        self.cleanup_attempts += 1
        with self._lock:
            parent_fd = None
            entry_fd = None
            try:
                raw_path = Path(os.fsdecode(path))
                if dir_fd is None or raw_path.is_absolute():
                    parent = raw_path.absolute().parent.resolve(strict=True)
                    name = raw_path.name
                    parent_fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                else:
                    # This audited product only supplies a basename with dir_fd.
                    if len(raw_path.parts) != 1 or raw_path.name in (".", ".."):
                        raise PermissionError("dir_fd cleanup must use a basename")
                    parent_fd = os.dup(dir_fd)
                    parent = fd_path(parent_fd)
                    name = raw_path.name
                original = parent / name
                if not any(original.is_relative_to(r) and original != r for r in self.roots):
                    raise PermissionError(
                        "cleanup target is outside newly registered experiment roots"
                    )
                if os.fstat(parent_fd).st_ino != parent.stat().st_ino:
                    raise PermissionError("parent directory changed")
                reason, caller, line = self._reason()
                try:
                    info = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
                except FileNotFoundError:
                    self.missing_attempts += 1
                    raise
                if not stat.S_ISREG(info.st_mode):
                    raise PermissionError("only regular experiment-created files may be archived")
                item = self.archive / ("item-" + uuid.uuid4().hex)
                item.mkdir(exist_ok=False)
                entry_fd = os.open(item, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                record = {
                    "event_id": item.name,
                    "original_path": str(original),
                    "preserved_path": str(item / "payload"),
                    "reason": reason,
                    "caller": caller,
                    "caller_line": line,
                    "requested_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                    "inode": info.st_ino,
                    "size_bytes": info.st_size,
                    "mode": stat.S_IMODE(info.st_mode),
                    "link_count_before": info.st_nlink,
                    "pid": os.getpid(),
                }
                # An intent survives a crash between the namespace move and completion.
                self._append({**record, "phase": "intent"})
                os.rename(name, "payload", src_dir_fd=parent_fd, dst_dir_fd=entry_fd)
                os.fsync(parent_fd)
                os.fsync(entry_fd)
                with (item / "payload").open("rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                snapshot = None
                if info.st_nlink > 1:
                    # A published checkpoint and its temporary name share an inode.
                    # Keep the moved name AND a fixed byte copy in case the other
                    # link is subsequently edited. Never remove either copy.
                    snapshot = item / "fixed-bytes"
                    with (item / "payload").open("rb") as source, snapshot.open("xb") as target:
                        while chunk := source.read(1024 * 1024):
                            target.write(chunk)
                        target.flush()
                        os.fsync(target.fileno())
                    os.fsync(entry_fd)
                self._append(
                    {
                        **record,
                        "phase": "complete",
                        "sha256": digest,
                        "fixed_byte_copy": str(snapshot) if snapshot else None,
                        "completed_at_utc": datetime.datetime.now(
                            datetime.timezone.utc
                        ).isoformat(),
                        "elapsed_ns_before_final_manifest_fsync": time.monotonic_ns() - started,
                    }
                )
                self.archive_events += 1
            finally:
                if entry_fd is not None:
                    os.close(entry_fd)
                if parent_fd is not None:
                    os.close(parent_fd)
                self.overhead_ns += time.monotonic_ns() - started

    def deny_directory_removal(self, path, *, dir_fd=None):
        # PROPOSAL ONLY: only empty, registered fixture directories may move.
        # No directory deletion, recursive shortcut, copy/delete or outside scope.
        if not self.allow_test_caller:
            raise PermissionError("directory deletion is not authorized")
        import errno

        frame = inspect.currentframe().f_back
        fixture_caller = False
        while frame:
            filename = Path(frame.f_code.co_filename).resolve()
            if any(filename.is_relative_to(r / "tests") for r in self.code_roots):
                fixture_caller = True
            frame = frame.f_back
        if not fixture_caller:
            raise PermissionError("directory move requires frozen fixture caller")
        raw = Path(os.fsdecode(path))
        if dir_fd is not None and not raw.is_absolute():
            if len(raw.parts) != 1 or raw.name in (".", ".."):
                raise PermissionError("dir_fd directory move requires a basename")
            original = fd_path(dir_fd) / raw.name
        else:
            original = raw.absolute()
        if original != original.resolve(strict=True):
            raise PermissionError("directory move cannot traverse symlinks")
        if not any(original.is_relative_to(r) and original != r for r in self.roots):
            raise PermissionError("directory move outside new registered fixtures")
        info = original.lstat()
        if not stat.S_ISDIR(info.st_mode):
            raise NotADirectoryError(errno.ENOTDIR, "not a fixture directory", str(original))
        if any(original.iterdir()):
            raise OSError(errno.ENOTEMPTY, "fixture directory is not empty", str(original))
        with self._lock:
            item = self.archive / ("directory-" + uuid.uuid4().hex)
            item.mkdir(exist_ok=False)
            entry = {
                "event_id": item.name,
                "original_path": str(original),
                "preserved_path": str(item / "payload"),
                "reason": "fixture_empty_directory_move",
                "inode": info.st_ino,
                "pid": os.getpid(),
                "mode": stat.S_IMODE(info.st_mode),
            }
            self._append({**entry, "phase": "intent"})
            again = original.lstat()
            if again.st_ino != info.st_ino or any(original.iterdir()):
                self._append({**entry, "phase": "aborted", "reason": "fixture directory changed"})
                raise OSError(errno.ENOTEMPTY, "fixture directory changed", str(original))
            os.rename(original, item / "payload")
            moved = (item / "payload").lstat()
            if moved.st_ino != info.st_ino or any((item / "payload").iterdir()):
                # Preserve the moved payload and stop. Automatic restore could
                # overwrite a concurrently recreated original; never attempt it.
                self._append({**entry, "phase": "aborted", "reason": "concurrent directory change"})
                raise OSError(errno.ENOTEMPTY, "concurrent fixture directory change", str(original))
            for parent in (original.parent, item):
                fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
            self._append({**entry, "phase": "complete", "empty_directory": True})
            self.archive_events += 1

    def install(self):
        os.unlink = self.unlink
        os.remove = self.unlink
        os.rmdir = self.deny_directory_removal
        return self

    def metrics(self):
        return {
            "archive_events": self.archive_events,
            "cleanup_attempts": self.cleanup_attempts,
            "missing_cleanup_attempts": self.missing_attempts,
            "observer_overhead_seconds": self.overhead_ns / 1e9,
            "deletion_syscalls_performed_by_observer": 0,
        }


def create_root(root, archive):
    root, archive = Path(root).absolute(), Path(archive).absolute()
    archive.mkdir(parents=True, exist_ok=True)
    root.mkdir(parents=True, exist_ok=False)
    receipt = archive / (
        "root-" + hashlib.sha256(str(root.resolve()).encode()).hexdigest() + ".json"
    )
    with receipt.open("x") as stream:
        json.dump(
            {
                "path": str(root.resolve()),
                "inode": root.stat().st_ino,
                "created_empty_by_observer": True,
                "created_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            },
            stream,
        )
    return root
