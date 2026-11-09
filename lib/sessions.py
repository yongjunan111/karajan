"""Session command logic — runtime/session authoritative state."""

import os
import sys
import uuid
from copy import deepcopy

from . import storage
from .validators import (
    validate_slug,
    validate_tmux_target,
    validate_tmux_session,
    require_session,
    require_peer,
    require_room,
    require_handoff,
    VALID_SESSION_MODES,
    VALID_SESSION_STATUSES,
)


def _parse_bool(val: str) -> bool:
    if val.lower() in ("true", "yes", "1"):
        return True
    if val.lower() in ("false", "no", "0"):
        return False
    raise ValueError(f"Invalid boolean: {val}")


def cmd_session_list(args):
    if not os.path.isdir(storage.SESSIONS_DIR):
        print("No sessions found.")
        return

    files = sorted(
        f for f in os.listdir(storage.SESSIONS_DIR) if f.endswith(".yaml") and f != ".gitkeep"
    )
    if not files:
        print("No sessions found.")
        return

    fmt = "{:<20} {:<16} {:<10} {:<8} {:<16} {:<20} {:<6} {:<10} {:<22}"
    print(
        fmt.format(
            "ID", "PEER", "MODE", "STATUS", "ROOM", "HANDOFF", "DIRTY", "TARGET", "LEASE_UNTIL"
        )
    )
    print("-" * 132)

    for fname in files:
        path = os.path.join(storage.SESSIONS_DIR, fname)
        try:
            state = storage.read_state(path)
            s = state.get("session", {})
            sid = str(s.get("id") or fname[:-5])[:19]
            peer = str(s.get("peer_id") or "")[:15]
            mode = str(s.get("mode") or "")[:9]
            status = str(s.get("status") or "")[:7]
            room = str(s.get("room_id") or "")[:15]
            handoff = str(s.get("handoff_id") or "")[:19]
            dirty = "yes" if s.get("dirty") else "no"
            target = str(s.get("tmux_target") or "")[:9]
            lease = str(s.get("lease_until") or "")[:21]
            print(fmt.format(sid, peer, mode, status, room, handoff, dirty, target, lease))
        except Exception:
            print(fmt.format(fname[:-5], "(parse error)", "-", "-", "-", "-", "-", "-", "-"))


def cmd_session_show(args):
    session_id = args.session_id
    require_session(session_id)
    try:
        state = storage.read_state(storage.session_path(session_id))
        if not isinstance(state, dict):
            raise ValueError("not a mapping")
    except Exception as e:
        print(
            f"Error: session '{session_id}' state is malformed: {e}",
            file=sys.stderr,
        )
        sys.exit(1)
    s = state.get("session", {})

    def _fmt(v):
        if v is None or v == "":
            return "(none)"
        return str(v)

    print(f"Session: {s.get('id', '')}")
    print(f"  Peer ID:        {_fmt(s.get('peer_id'))}")
    print(f"  Tmux session:   {_fmt(s.get('tmux_session'))}")
    print(f"  Tmux target:    {_fmt(s.get('tmux_target'))}")
    print(f"  Mode:           {_fmt(s.get('mode'))}")
    print(f"  Status:         {_fmt(s.get('status'))}")
    attempt = s.get("launch_attempt") or {}
    print(f"  Worker state:   {_fmt(attempt.get('state'))}")
    print(f"  Attempt token:  {_fmt(attempt.get('token'))}")
    print(f"  Worker PID:     {_fmt(attempt.get('worker_pid'))}")
    print(f"  Room ID:        {_fmt(s.get('room_id'))}")
    print(f"  Handoff ID:     {_fmt(s.get('handoff_id'))}")
    print(f"  CWD:            {_fmt(s.get('cwd'))}")
    print(f"  Branch:         {_fmt(s.get('branch'))}")
    print(f"  Dirty:          {'yes' if s.get('dirty') else 'no'}")
    print(f"  Reuse count:    {_fmt(s.get('reuse_count'))}")
    print(f"  Heartbeat at:   {_fmt(s.get('heartbeat_at'))}")
    print(f"  Lease until:    {_fmt(s.get('lease_until'))}")
    print(f"  Last active at: {_fmt(s.get('last_active_at'))}")


def cmd_session_upsert(args):
    session_id = args.session_id
    validate_slug(session_id, "session_id")

    # Validate enums
    if args.mode is not None and args.mode not in VALID_SESSION_MODES:
        print(
            f"Error: Invalid mode '{args.mode}'. Valid: {', '.join(sorted(VALID_SESSION_MODES))}.",
            file=sys.stderr,
        )
        sys.exit(1)
    if args.status is not None and args.status not in VALID_SESSION_STATUSES:
        print(
            f"Error: Invalid status '{args.status}'. Valid: {', '.join(sorted(VALID_SESSION_STATUSES))}.",
            file=sys.stderr,
        )
        sys.exit(1)

    # CLI boundary check: tmux_target must match the safe pane id format BEFORE
    # we collect updates and write authoritative state. Without this, an
    # operator could `session upsert ... --tmux-target foo` and persist a
    # structurally invalid value into runtime/sessions/<id>.yaml.
    if args.tmux_target is not None:
        validate_tmux_target(args.tmux_target, "tmux_target")

    # CLI boundary check: tmux_session must match the safe name format BEFORE
    # we collect updates. Without this an operator could persist a structurally
    # unsafe tmux_session name (containing shell metacharacters, whitespace,
    # etc) into authoritative state — downstream tmux subprocess usage would
    # then be forced to tolerate it.
    if args.tmux_session is not None:
        validate_tmux_session(args.tmux_session, "tmux_session")

    # Validate reuse_count non-negative
    reuse_count = None
    if args.reuse_count is not None:
        try:
            reuse_count = int(args.reuse_count)
        except ValueError:
            print(
                f"Error: --reuse-count must be an integer, got '{args.reuse_count}'.",
                file=sys.stderr,
            )
            sys.exit(1)
        if reuse_count < 0:
            print(f"Error: --reuse-count cannot be negative.", file=sys.stderr)
            sys.exit(1)

    # Parse dirty
    dirty = None
    if args.dirty is not None:
        try:
            dirty = _parse_bool(args.dirty)
        except ValueError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)

    # Referential integrity checks (only when value provided)
    if args.peer_id is not None:
        require_peer(args.peer_id)
    if args.room_id is not None:
        require_room(args.room_id)
    if args.handoff_id is not None:
        require_handoff(args.handoff_id)

    # Collect updates
    updates = {}
    if args.peer_id is not None:
        updates["peer_id"] = args.peer_id
    if args.tmux_session is not None:
        updates["tmux_session"] = args.tmux_session
    if args.tmux_target is not None:
        updates["tmux_target"] = args.tmux_target
    if args.mode is not None:
        updates["mode"] = args.mode
    if args.status is not None:
        updates["status"] = args.status
    if args.room_id is not None:
        updates["room_id"] = args.room_id
    if args.handoff_id is not None:
        updates["handoff_id"] = args.handoff_id
    if args.cwd is not None:
        updates["cwd"] = args.cwd
    if args.branch is not None:
        updates["branch"] = args.branch
    if dirty is not None:
        updates["dirty"] = dirty
    if reuse_count is not None:
        updates["reuse_count"] = reuse_count
    if args.heartbeat_at is not None:
        updates["heartbeat_at"] = args.heartbeat_at
    if args.lease_until is not None:
        updates["lease_until"] = args.lease_until
    if args.last_active_at is not None:
        updates["last_active_at"] = args.last_active_at

    if not updates:
        print("Error: No fields specified. Use --help to see available options.", file=sys.stderr)
        sys.exit(1)

    _upsert_fields(session_id, updates)
    print(f"Session '{session_id}' upserted.")
    for k, v in updates.items():
        print(f"  {k}: {v}")


def _upsert_fields(session_id, updates):
    with storage.transaction():
        _upsert_fields_locked(session_id, updates)


def _upsert_fields_locked(session_id, updates):
    os.makedirs(storage.SESSIONS_DIR, exist_ok=True)
    path = storage.session_path(session_id)
    if os.path.isfile(path):
        try:
            state = storage.read_state(path)
            if not isinstance(state, dict):
                raise ValueError("not a mapping")
        except Exception as e:
            print(f"Error: session '{session_id}' state is malformed: {e}", file=sys.stderr)
            sys.exit(1)
    else:
        state = {"session": {"id": session_id}}

    if "session" not in state:
        state["session"] = {"id": session_id}
    else:
        state["session"]["id"] = session_id

    # Managed allocation state changes only through dispatch/callback/release.
    # A stale heartbeat process must not reset busy or replace a newer binding.
    if (
        state["session"].get("launch_attempt")
        and state["session"]["launch_attempt"].get("state") != "released"
    ):
        allowed = {"heartbeat_at", "last_active_at", "lease_until"}
        changed = {k for k, v in updates.items() if state["session"].get(k) != v}
        if changed - allowed:
            print(
                "Error: managed session binding/status requires session release; upsert accepts heartbeats only.",
                file=sys.stderr,
            )
            sys.exit(1)

    for k, v in updates.items():
        state["session"][k] = v

    storage.write_state(path, state)


def reserve_attempt(session, handoff_id):
    """Mutate a freshly read session inside the caller's metadata transaction."""
    previous = session.get("launch_attempt")
    if previous and previous.get("state") != "released":
        raise ValueError("previous attempt must be safely released before dispatch")
    if previous:
        session.setdefault("launch_attempts", []).append(deepcopy(previous))
    attempt = {
        "token": str(uuid.uuid4()),
        "state": "reserved",
        "handoff_id": handoff_id,
        "reserved_at": storage.now_iso(),
    }
    session["launch_attempt"] = attempt
    session.setdefault("launch_attempts", [])
    session["status"] = "busy"
    return attempt["token"]


def _attempt_state(session_id, token):
    validate_slug(session_id, "session_id")
    state = storage.read_state(storage.session_path(session_id))
    session = state.get("session") or {}
    attempt = session.get("launch_attempt") or {}
    if attempt.get("token") != token or attempt.get("handoff_id") != session.get("handoff_id"):
        return None, None, None
    return state, session, attempt


def prepare_worker_attempt(session_id, token):
    with storage.transaction():
        state, session, attempt = _attempt_state(session_id, token)
        if not attempt or attempt.get("state") != "reserved":
            raise ValueError("worker attempt is not reserved")
        attempt.update(state="starting", queued_at=storage.now_iso())
        storage.write_state(storage.session_path(session_id), state)
        return attempt["token"]


def claim_worker_attempt(session_id, token, launcher_pid):
    with storage.transaction():
        state, session, attempt = _attempt_state(session_id, token)
        if not attempt or attempt.get("state") != "starting" or attempt.get("launcher_pid"):
            return False
        attempt.update(launcher_pid=launcher_pid, launcher_started_at=storage.now_iso())
        storage.write_state(storage.session_path(session_id), state)
        return True


def acknowledge_worker(session_id, token, launcher_pid, worker_pid):
    with storage.transaction():
        state, session, attempt = _attempt_state(session_id, token)
        if (
            not attempt
            or attempt.get("state") != "starting"
            or attempt.get("launcher_pid") != launcher_pid
        ):
            return False
        attempt.update(state="running", worker_pid=worker_pid, running_at=storage.now_iso())
        storage.write_state(storage.session_path(session_id), state)
        return True


def finish_worker_attempt(session_id, token, launcher_pid, exit_code, reason=""):
    with storage.transaction():
        state, session, attempt = _attempt_state(session_id, token)
        if (
            not attempt
            or attempt.get("state") not in ("starting", "running")
            or attempt.get("launcher_pid") != launcher_pid
        ):
            return False
        attempt.update(
            state="stopped" if exit_code == 0 else "failed",
            exit_code=exit_code,
            stopped_at=storage.now_iso(),
            reason=reason,
        )
        session["status"] = "offline"
        storage.write_state(storage.session_path(session_id), state)
        return True


def fail_unstarted_attempt(session_id, token, reason):
    """Fence a command not yet claimed; never declare a claimed worker stopped."""
    with storage.transaction():
        state, session, attempt = _attempt_state(session_id, token)
        if not attempt:
            return False
        if attempt.get("state") in ("reserved", "starting") and not attempt.get("launcher_pid"):
            attempt.update(state="failed", reason=reason, stopped_at=storage.now_iso())
            session["status"] = "offline"
        elif attempt.get("state") in ("starting", "running"):
            attempt["dispatch_warning"] = reason
        storage.write_state(storage.session_path(session_id), state)
        return True


def _pid_alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def cmd_session_release(args):
    """Fence old launch commands and return a verified idle shell to the pool."""
    from . import dispatch

    session_id = args.session_id
    require_session(session_id)
    ok, lock = dispatch._acquire_session_lock(session_id)
    if not ok:
        print(f"Error: {lock}", file=sys.stderr)
        sys.exit(1)
    try:
        state = storage.read_state(storage.session_path(session_id))
        snapshot = state.get("session") or {}
        attempt = snapshot.get("launch_attempt") or {}
        if any(_pid_alive(attempt.get(k)) for k in ("launcher_pid", "worker_pid")):
            raise ValueError("worker or launcher is still running")
        terminal = attempt.get("state") in ("failed", "stopped", "released")
        if attempt.get("launcher_pid") and not attempt.get("worker_pid") and not terminal:
            raise ValueError("launcher disappeared before worker ACK; worker state is unknown")
        if attempt.get("state") == "running" and not attempt.get("worker_pid"):
            raise ValueError("worker PID is unknown")
        ready, reason = dispatch._idle_shell_ready(snapshot.get("tmux_target"), snapshot.get("cwd"))
        if not ready:
            presence = dispatch._pane_presence(snapshot.get("tmux_target"))
            if presence != "missing" or not (terminal or attempt.get("worker_pid")):
                raise ValueError(reason)
        with storage.transaction():
            current = storage.read_state(storage.session_path(session_id))
            session = current.get("session") or {}
            for key in ("launch_attempt", "tmux_target", "cwd", "handoff_id", "status"):
                if session.get(key) != snapshot.get(key):
                    raise ValueError("session changed while readiness was checked; retry release")
            if session.get("launch_attempt"):
                session["launch_attempt"].update(
                    outcome=session["launch_attempt"].get("state"),
                    state="released",
                    released_at=storage.now_iso(),
                )
            session.update(
                status="idle" if ready else "offline",
                handoff_id=None,
                released_at=storage.now_iso(),
            )
            storage.write_state(storage.session_path(session_id), current)
        print(f"Session '{session_id}' released ({'idle shell' if ready else 'stopped pane'}).")
    except (ValueError, OSError) as e:
        print(f"Error: cannot release session: {e}", file=sys.stderr)
        sys.exit(1)
    finally:
        dispatch._release_session_lock(lock)
