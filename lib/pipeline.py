"""Task pipeline — single-command room+handoff+dispatch automation."""

import os
import sys
import uuid
from datetime import datetime, timezone

from . import storage
from .validators import validate_slug, is_slug_safe


def _generate_task_id() -> str:
    """Generate a timestamped task id with a collision-resistant suffix."""
    now = datetime.now(timezone.utc)
    return now.strftime("task-%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:10]


def cmd_task_run(args):
    message = args.message
    execution_cwd = args.cwd
    peer_id = args.peer or "worker-1"
    priority = args.priority or "medium"

    # Validate inputs
    if not message or not message.strip():
        print("Error: --message is required and must not be empty.", file=sys.stderr)
        sys.exit(1)

    if not execution_cwd or not execution_cwd.strip():
        print("Error: --cwd is required (worker execution directory).", file=sys.stderr)
        sys.exit(1)

    if not os.path.isabs(execution_cwd) or not os.path.isdir(execution_cwd):
        print(
            f"Error: --cwd '{execution_cwd}' must be an existing absolute directory.",
            file=sys.stderr,
        )
        sys.exit(1)

    if not is_slug_safe(peer_id):
        print(f"Error: peer id '{peer_id}' is not slug-safe.", file=sys.stderr)
        sys.exit(1)

    request_id = getattr(args, "request_id", None)
    if request_id:
        validate_slug(request_id, "request_id")
    task_id = f"task-{request_id}" if request_id else _generate_task_id()
    room_id = task_id
    handoff_id = f"{task_id}-impl"

    # Validate generated IDs
    validate_slug(room_id, "room_id")
    validate_slug(handoff_id, "handoff_id")

    print(f"Pipeline: {task_id}")
    print(f"  message:  {message[:80]}")
    print(f"  cwd:      {execution_cwd}")
    print(f"  peer:     {peer_id}")
    print(f"  priority: {priority}")
    print()

    # Commit preparation as one unit, before crossing the runtime boundary.
    request = {
        "message": message,
        "cwd": os.path.realpath(execution_cwd),
        "peer": peer_id,
        "priority": priority,
    }
    try:
        with storage.transaction():
            state_path = storage.room_state_path(room_id)
            if os.path.isfile(state_path):
                previous = storage.read_state(state_path)
                if (
                    not request_id
                    or previous.get("context", {}).get("pipeline_request") != request
                    or not os.path.isfile(storage.handoff_path(handoff_id))
                ):
                    raise ValueError(
                        "Request ID already exists with different or incomplete task data"
                    )
                print(f"Existing request: {task_id}; no second worker was launched.")
                print(
                    f"Inspect handoff '{handoff_id}' and use handoff dispatch for explicit recovery."
                )
                return
            print("[1/4] Creating room...")
            _step_create_room(room_id, message, execution_cwd)
            print("[2/4] Setting room memory...")
            _step_set_room_memory(room_id, message, execution_cwd)
            print("[3/4] Creating handoff...")
            _step_create_handoff(handoff_id, room_id, peer_id, message, priority)
            storage.update_state(state_path, {"context.pipeline_request": request})
    except Exception as e:
        print(
            f"Error preparing task '{task_id}': {e}; inspect this request before retrying.",
            file=sys.stderr,
        )
        sys.exit(1)

    # Step 4: Dispatch
    print("[4/4] Dispatching...")
    try:
        from .dispatch import cmd_handoff_dispatch

        # Build a minimal args namespace for dispatch
        dispatch_args = _SimpleNamespace(handoff_id=handoff_id)
        result = cmd_handoff_dispatch(dispatch_args)
        if type(result) is int and result != 0:
            raise RuntimeError(f"dispatch returned {result}")
    except SystemExit as e:
        if e.code and e.code != 0:
            print(
                f"Error at step 4 (dispatch): dispatch exited with code {e.code}", file=sys.stderr
            )
            sys.exit(1)
    except Exception as e:
        print(f"Error at step 4 (dispatch): {e}", file=sys.stderr)
        sys.exit(1)

    print()
    print(f"Task prepared; dispatch command returned: {task_id}")
    print("Worker startup and task completion must be checked separately.")
    print(f"  room:     {room_id}")
    print(f"  handoff:  {handoff_id}")


class _SimpleNamespace:
    """Minimal namespace for passing args to subcommands."""

    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)


def _step_create_room(room_id, message, execution_cwd):
    from .room_template import create_from_template

    dest = storage.room_dir(room_id)
    create_from_template(dest)

    now = storage.now_iso()
    state_file = storage.room_state_path(room_id)
    storage.update_state(
        state_file,
        {
            "room.id": room_id,
            "room.name": message[:60],
            "room.status": "active",
            "room.created_at": now,
            "room.updated_at": now,
            "context.goal": message,
            "lifecycle.current_phase": "execution",
        },
    )

    log_file = storage.room_log_path(room_id)
    entry = f"\n## {now} — pipeline\n- Created room `{room_id}` via task run\n- Goal: {message}\n"
    storage.append_log(log_file, entry)


def _step_set_room_memory(room_id, message, execution_cwd):
    now = storage.now_iso()
    state_file = storage.room_state_path(room_id)
    storage.update_state(
        state_file,
        {
            "context.request_summary": message,
            "context.execution_cwd": execution_cwd,
            "room.updated_at": now,
        },
    )

    log_entry = (
        f"\n## {now} — pipeline\n"
        f"- Room memory set: request_summary, execution_cwd={execution_cwd}\n"
    )
    storage.append_log(storage.room_log_path(room_id), log_entry)


def _step_create_handoff(handoff_id, room_id, peer_id, message, priority):
    dest = storage.handoff_path(handoff_id)
    if os.path.exists(dest):
        raise RuntimeError(f"handoff '{handoff_id}' already exists")

    os.makedirs(storage.HANDOFFS_DIR, exist_ok=True)

    now = storage.now_iso()
    state = {
        "handoff": {
            "id": handoff_id,
            "room_id": room_id,
            "program_id": None,
            "from": "orchestrator",
            "to": peer_id,
            "status": "open",
            "priority": priority,
            "kind": "implementation",
        },
        "task": {
            "description": message,
            "scope": "",
            "constraints": [],
            "acceptance_criteria": [],
            "report_back": "",
            "non_goals": [],
            "invariants": [],
            "failure_examples": [],
            "validation": [],
        },
        "timestamps": {
            "created_at": now,
            "claimed_at": None,
            "completed_at": None,
        },
    }
    storage.write_state(dest, state)

    log_entry = (
        f"\n## {now} — pipeline\n- Handoff `{handoff_id}` created -> {peer_id}\n- Task: {message}\n"
    )
    storage.append_log(storage.room_log_path(room_id), log_entry)
    storage.update_state(storage.room_state_path(room_id), {"room.updated_at": now})
