"""orchctl init — bootstrap the orchestrator directory structure."""

import os
import sys

from . import storage
from .config import CONFIG_PATH, CONFIG_EXAMPLE_PATH


@storage.mutation
def cmd_init(args):
    """Initialize the orchestrator directory structure.

    Safe to run multiple times — only creates what is missing.
    """
    print("orchctl init")
    print("=" * 50)
    print(f"State root: {storage.ORCHESTRATOR_DIR}")
    print()

    created = 0
    skipped = 0

    # 1. State root
    created, skipped = _ensure_dir(storage.ORCHESTRATOR_DIR, "state root", created, skipped)

    # 2. rooms/ and TEMPLATE
    created, skipped = _ensure_dir(storage.ROOMS_DIR, "rooms/", created, skipped)
    template_state = os.path.join(storage.TEMPLATE_DIR, "state.yaml")
    if not os.path.isfile(template_state):
        # Template should come from the repo — if missing, we create a minimal one
        _ensure_safe_dir(storage.TEMPLATE_DIR)
        _write_template_state(template_state)
        _write_template_log(os.path.join(storage.TEMPLATE_DIR, "log.md"))
        print(f"  [CREATED] rooms/TEMPLATE/")
        created += 1
    else:
        print(f"  [  OK   ] rooms/TEMPLATE/")
        skipped += 1

    # 3. handoffs/
    created, skipped = _ensure_dir(storage.HANDOFFS_DIR, "handoffs/", created, skipped)
    gitkeep = os.path.join(storage.HANDOFFS_DIR, ".gitkeep")
    if not os.path.isfile(gitkeep):
        storage.safe_write_text(storage.ORCHESTRATOR_DIR, gitkeep, "")

    # 4. runtime/ and runtime/sessions/
    created, skipped = _ensure_dir(storage.RUNTIME_DIR, "runtime/", created, skipped)
    created, skipped = _ensure_dir(storage.SESSIONS_DIR, "runtime/sessions/", created, skipped)

    # Also create dispatches/, checkpoints/, bootstrap/ under runtime
    for subdir in ("dispatches", "checkpoints", "bootstrap"):
        path = os.path.join(storage.RUNTIME_DIR, subdir)
        created, skipped = _ensure_dir(path, f"runtime/{subdir}/", created, skipped)

    # 5. peer_registry.yaml
    if not os.path.isfile(storage.PEER_REGISTRY_PATH):
        storage.write_state(storage.PEER_REGISTRY_PATH, {"peers": []})
        print(f"  [CREATED] peer_registry.yaml")
        created += 1
    else:
        print(f"  [  OK   ] peer_registry.yaml")
        skipped += 1

    # 6. active_programs.yaml
    programs_path = os.path.join(storage.ORCHESTRATOR_DIR, "active_programs.yaml")
    if not os.path.isfile(programs_path):
        storage.write_state(programs_path, {"programs": []})
        print(f"  [CREATED] active_programs.yaml")
        created += 1
    else:
        print(f"  [  OK   ] active_programs.yaml")
        skipped += 1

    # 7. Config file
    if not os.path.isfile(CONFIG_PATH):
        if os.path.isfile(CONFIG_EXAMPLE_PATH):
            with open(CONFIG_EXAMPLE_PATH) as stream:
                content = stream.read()
            storage.safe_write_text(storage.ORCHESTRATOR_DIR, CONFIG_PATH, content)
            print(f"  [CREATED] config.yaml (from config.example.yaml)")
        else:
            # Write a minimal config
            storage.safe_write_text(
                storage.ORCHESTRATOR_DIR,
                CONFIG_PATH,
                "# orchctl configuration — see config.example.yaml for all options\n"
                "worker:\n  permissions_mode: normal\n",
            )
            print(f"  [CREATED] config.yaml")
        created += 1
    else:
        print(f"  [  OK   ] config.yaml")
        skipped += 1

    print()
    print(f"Done: {created} created, {skipped} already existed.")

    if created > 0:
        print()
        print("Next steps:")
        print("  1. Edit config.yaml in the state root if needed")
        print(
            "  2. Register a peer:  orchctl peer add my-worker --type worker --cwd /path/to/project"
        )
        print("  3. Run health check: orchctl doctor")
        print("  4. Try the demo:     See docs/quickstart.md")


def _ensure_dir(path, label, created, skipped):
    existed = os.path.isdir(path)
    _ensure_safe_dir(path)
    if not existed:
        print(f"  [CREATED] {label}")
        return created + 1, skipped
    print(f"  [  OK   ] {label}")
    return created, skipped + 1


def _ensure_safe_dir(path):
    # Directory creation is not journalled. Validate before mkdir so init never
    # follows a runtime/template symlink and creates folders outside its root.
    storage._check_parent_chain_no_symlinks(storage.ORCHESTRATOR_DIR, path)
    return storage.ensure_safe_runtime_dir(path)


def _write_template_state(path):
    content = """\
# Room State Template
# Copy this directory to create a new room.
# state.yaml is the authoritative state; log.md is append-only.

room:
  id: "TEMPLATE"
  name: ""
  status: draft              # draft | active | paused | completed | archived
  program_id: null           # link to parent program
  created_at: null
  updated_at: null

context:
  goal: ""
  request_summary: ""        # original request summary from user/CTO
  current_summary: ""        # current situation summary (updated as work progresses)
  open_questions: []          # unanswered questions that may affect direction
  constraints: []
  acceptance_criteria: []
  execution_cwd: ""           # worker execution directory (required for dispatch)

lifecycle:
  current_phase: triage      # triage | planning | execution | review | done
  next_action: ""
  blocker_summary: ""        # human-readable summary of current blockers
  blocked_by: null

discovery:
  problem_statement: ""
  confirmed_facts: []
  assumptions: []
  options_considered: []
  decisions_made: []
  dependencies: []
  implementation_unknowns: []
  chosen_direction: ""
  readiness_notes: ""
"""
    storage.safe_write_text(storage.ORCHESTRATOR_DIR, path, content)


def _write_template_log(path):
    storage.safe_write_text(storage.ORCHESTRATOR_DIR, path, "# Room Log\n")
