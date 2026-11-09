"""Cooperative, root-scoped file transactions with a durable undo journal.

All participating processes must use this module. Manual edits and other
writers are not isolated, and runtime/network side effects cannot be undone.
Writes are visible to their transaction immediately. Other cooperating reads
wait for the root lock and recover an interrupted transaction before reading.
Directories created by callers may remain empty after rollback.
"""

from contextlib import contextmanager
import base64
import fcntl
import hashlib
import json
import os
import stat
import sys
import threading
import uuid


LOCK_NAME = ".karajan-transaction.lock"
JOURNAL_NAME = ".karajan-transaction.json"
_RESERVED_PREFIX = ".karajan-"
_locks = {}
_locks_guard = threading.Lock()
_local = threading.local()
_inherited_fds = set()


class TransactionError(RuntimeError):
    """A transaction cannot safely commit or recover."""


def _after_fork():
    global _locks, _locks_guard, _local, _inherited_fds
    # Closing the child's duplicate does not release the parent's flock.
    # Explicit LOCK_UN would release that shared open-file-description lock.
    for fd in _inherited_fds:
        try:
            os.close(fd)
        except OSError:
            pass
    _locks = {}
    _locks_guard = threading.Lock()
    _local = threading.local()
    _inherited_fds = set()


os.register_at_fork(after_in_child=_after_fork)


def current():
    return getattr(_local, "transaction", None)


def _run_callbacks(callbacks):
    for callback in callbacks:
        try:
            callback()
        except BaseException as error:
            print(
                f"Warning: post-commit callback failed: {type(error).__name__}: {error}",
                file=sys.stderr,
            )


def after_commit(callback):
    """Run optional work after commit/unlock; discard it on rollback."""
    if not callable(callback):
        raise TypeError("after_commit requires a callable")
    active = current()
    if active is None:
        _run_callbacks([callback])
    else:
        active.callbacks.append(callback)


def contains(root, path):
    """Lexical containment, accepting aliases only above the root boundary."""
    absolute = os.path.abspath(os.fspath(path))
    roots = (os.path.abspath(os.fspath(root)), os.path.realpath(root))
    return any(absolute.startswith(candidate + os.sep) for candidate in roots)


class _Transaction:
    def __init__(self, root, root_fd):
        self.root = os.path.abspath(root)
        self.root_real = os.path.realpath(root)
        self.root_fd = root_fd
        self.entries = {}
        self.rollback_only = False
        self.callbacks = []

    def _relative(self, path):
        absolute = os.path.abspath(os.fspath(path))
        for root in (self.root, self.root_real):
            if absolute.startswith(root + os.sep):
                return self._validate_relative(os.path.relpath(absolute, root))
        raise ValueError(f"transaction target is outside state root: {path!r}")

    @staticmethod
    def _validate_relative(path):
        if not isinstance(path, str) or not path or "\x00" in path or os.path.isabs(path):
            raise ValueError("invalid transaction journal path")
        parts = path.split(os.sep)
        if any(part in ("", ".", "..") for part in parts) or parts[0].startswith(_RESERVED_PREFIX):
            raise ValueError("unsafe transaction journal path")
        return path

    @contextmanager
    def _parent(self, relative):
        fd = os.dup(self.root_fd)
        parts = relative.split(os.sep)
        try:
            for part in parts[:-1]:
                next_fd = os.open(
                    part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd
                )
                os.close(fd)
                fd = next_fd
            yield fd, parts[-1]
        finally:
            os.close(fd)

    def _read(self, relative):
        with self._parent(relative) as (parent, name):
            fd = os.open(
                name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=parent
            )
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode):
                    raise ValueError("transaction target is not a regular file")
                return stream.read(), stat.S_IMODE(info.st_mode)

    def read_bytes(self, path):
        return self._read(self._relative(path))[0]

    @staticmethod
    def _regular_or_missing(parent, name):
        try:
            info = os.stat(name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            return
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"transaction target is a symlink or non-regular file: {name!r}")

    def _atomic_write(self, relative, data, mode=0o600):
        with self._parent(relative) as (parent, name):
            self._regular_or_missing(parent, name)
            temp = f".karajan-write-{uuid.uuid4().hex}.tmp"
            fd = os.open(
                temp,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                0o600,
                dir_fd=parent,
            )
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(data)
                    stream.flush()
                    os.fchmod(stream.fileno(), mode)
                    os.fsync(stream.fileno())
                self._regular_or_missing(parent, name)
                os.replace(temp, name, src_dir_fd=parent, dst_dir_fd=parent)
                os.fsync(parent)
            finally:
                try:
                    os.unlink(temp, dir_fd=parent)
                except FileNotFoundError:
                    pass

    def _publish(self, status):
        data = json.dumps(
            {"version": 1, "status": status, "entries": list(self.entries.values())},
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        self._atomic_write(JOURNAL_NAME, data)

    def _before(self, relative):
        if relative in self.entries:
            return
        # Missing parent directories are a caller error, not a new file.
        with self._parent(relative):
            pass
        try:
            data, mode = self._read(relative)
            entry = {
                "path": relative,
                "exists": True,
                "mode": mode,
                "data": base64.b64encode(data).decode("ascii"),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
        except FileNotFoundError:
            entry = {"path": relative, "exists": False, "mode": 0o600, "data": None, "sha256": None}
        self.entries[relative] = entry
        # This durable publication MUST finish before the target changes.
        self._publish("active")

    def write_bytes(self, path, data):
        try:
            relative = self._relative(path)
            self._before(relative)
            self._atomic_write(relative, data, self.entries[relative]["mode"])
        except BaseException:
            self.rollback_only = True
            raise

    def append_bytes(self, path, data):
        relative = self._relative(path)
        try:
            previous, _ = self._read(relative)
        except FileNotFoundError:
            previous = b""
        self.write_bytes(path, previous + data)

    def _clear_journal(self):
        self._regular_or_missing(self.root_fd, JOURNAL_NAME)
        try:
            os.unlink(JOURNAL_NAME, dir_fd=self.root_fd)
        except FileNotFoundError:
            return
        os.fsync(self.root_fd)

    def _restore(self, entries):
        for entry in reversed(entries):
            if entry["exists"]:
                self._atomic_write(entry["path"], base64.b64decode(entry["data"]), entry["mode"])
            else:
                with self._parent(entry["path"]) as (parent, name):
                    self._regular_or_missing(parent, name)
                    try:
                        os.unlink(name, dir_fd=parent)
                    except FileNotFoundError:
                        pass
                    os.fsync(parent)

    def recover(self):
        try:
            data, _ = self._read(JOURNAL_NAME)
        except FileNotFoundError:
            return
        except (OSError, ValueError) as error:
            raise TransactionError(f"transaction journal cannot be read: {error}") from error
        try:
            journal = json.loads(data)
            if (
                not isinstance(journal, dict)
                or type(journal.get("version")) is not int
                or journal["version"] != 1
            ):
                raise ValueError("unknown journal version")
            if journal.get("status") not in ("active", "committed"):
                raise ValueError("unknown journal status")
            entries = journal.get("entries")
            if not isinstance(entries, list):
                raise ValueError("journal entries must be a list")
            seen = set()
            # Validate the entire journal BEFORE touching any source file.
            for entry in entries:
                if not isinstance(entry, dict):
                    raise ValueError("invalid journal entry")
                path = self._validate_relative(entry.get("path"))
                if path in seen or type(entry.get("exists")) is not bool:
                    raise ValueError("duplicate path or invalid existence flag")
                seen.add(path)
                mode = entry.get("mode")
                if type(mode) is not int or not 0 <= mode <= 0o7777:
                    raise ValueError("invalid journal mode")
                if entry["exists"]:
                    original = base64.b64decode(entry["data"], validate=True)
                    if hashlib.sha256(original).hexdigest() != entry.get("sha256"):
                        raise ValueError("journal before-image checksum mismatch")
                elif entry.get("data") is not None or entry.get("sha256") is not None:
                    raise ValueError("invalid missing-file before-image")
                with self._parent(path) as (parent, name):
                    self._regular_or_missing(parent, name)
        except (ValueError, TypeError, KeyError, OSError) as error:
            raise TransactionError(f"invalid transaction journal: {error}") from error
        if journal["status"] == "active":
            self._restore(entries)
        self._clear_journal()

    def rollback(self):
        if self.entries:
            self._restore(list(self.entries.values()))
            self._clear_journal()

    def commit(self):
        if self.entries:
            self._publish("committed")
            self._clear_journal()


@contextmanager
def transaction(root):
    """Serialize a root across threads/processes; nested scopes join atomically."""
    root = os.path.abspath(os.fspath(root))
    if os.path.islink(root):
        raise ValueError("transaction state root is a symlink")
    identity = os.path.realpath(root)
    active = current()
    if active is not None:
        if active.root_real != identity:
            active.rollback_only = True
            raise ValueError("nested transactions cannot span multiple state roots")
        try:
            yield active
        except BaseException:
            active.rollback_only = True
            raise
        return
    with _locks_guard:
        thread_lock = _locks.setdefault(identity, threading.RLock())
    callbacks = []
    with thread_lock:
        os.makedirs(root, exist_ok=True)
        root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        _inherited_fds.add(root_fd)
        lock_fd = None
        try:
            lock_fd = os.open(
                LOCK_NAME,
                os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
                0o600,
                dir_fd=root_fd,
            )
            _inherited_fds.add(lock_fd)
            info = os.fstat(lock_fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("transaction lock is not a private regular file")
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            tx = _Transaction(root, root_fd)
            tx.recover()
            _local.transaction = tx
            try:
                try:
                    yield tx
                except BaseException:
                    tx.rollback()
                    raise
                else:
                    if tx.rollback_only:
                        tx.rollback()
                        raise TransactionError(
                            "transaction marked for rollback by a nested failure"
                        )
                    try:
                        tx.commit()
                        callbacks = list(tx.callbacks)
                    except BaseException:
                        # A failed commit may already have durably published
                        # its marker. Recover using that on-disk decision.
                        tx.recover()
                        raise
            finally:
                _local.transaction = None
        finally:
            if lock_fd is not None:
                _inherited_fds.discard(lock_fd)
                os.close(lock_fd)
            _inherited_fds.discard(root_fd)
            os.close(root_fd)
    _run_callbacks(callbacks)
