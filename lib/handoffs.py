"""Handoff command logic."""

import os
import copy
import hashlib
import json
import stat
import sys

import yaml

from . import storage
from .validators import validate_slug, require_room, require_handoff, require_peer, is_slug_safe


VALID_EXECUTION_MODES = ("direct", "delegate_optional", "delegate_required")


def _reject(message):
    print(f"Error: {message}", file=sys.stderr)
    sys.exit(1)


def _execution_policy(state):
    """Validate policy separately from the previous run's ledger/evidence."""
    execution = state.get("execution")
    if execution is None:
        return {}
    if not isinstance(execution, dict):
        _reject("execution policy must be a mapping")
    mode = execution.get("mode")
    if mode is not None and mode not in VALID_EXECUTION_MODES:
        _reject(f"unknown execution.mode: {mode!r}")
    required = execution.get("required_policies", [])
    if not isinstance(required, list) or required:
        _reject("unknown required execution policies; completion/review is blocked")
    recorded = {
        "child_handoffs",
        "wiki_suggest",
        "review",
        "evidence",
        "resolution",
        "adversarial_review",
        "completed_at",
        "attempts",
        "runtime",
    }
    return copy.deepcopy({key: value for key, value in execution.items() if key not in recorded})


def _contract_snapshot(state, room_state):
    task = state.get("task") or {}
    context = room_state.get("context") or {}
    rework = state.get("rework") or {}
    if not all(isinstance(section, dict) for section in (task, context, rework)):
        _reject("task, room context and rework contracts must be mappings")
    snapshot = {
        "schema": 1,
        "validation": task.get("validation") or [],
        "task_acceptance": task.get("acceptance_criteria") or [],
        "room_acceptance": context.get("acceptance_criteria") or [],
        "must_address": rework.get("must_address") or [],
        "room_contract_revision": context.get("contract_revision", 0),
    }
    from .fixed_check_conditions import FIELD, declarations

    if FIELD in task:
        snapshot[FIELD] = declarations(task)
    for key in ("validation", "task_acceptance", "room_acceptance", "must_address"):
        items = snapshot[key]
        if not isinstance(items, list) or any(
            not isinstance(item, str) or not item.strip() for item in items
        ):
            _reject(f"{key} must contain non-empty text items")
    if (
        type(snapshot["room_contract_revision"]) is not int
        or snapshot["room_contract_revision"] < 0
    ):
        _reject("room contract_revision must be a non-negative integer")
    return copy.deepcopy(snapshot)


def _contract_digest(snapshot):
    return hashlib.sha256(
        json.dumps(snapshot, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


_COVERAGE_GROUPS = (
    (
        "validation",
        "validation_covers",
        "validation_index",
        "validation_text",
        "--validation-cover",
    ),
    (
        "task_acceptance",
        "task_criterion_covers",
        "criterion_index",
        "criterion_text",
        "--task-criterion-cover",
    ),
    (
        "room_acceptance",
        "room_criterion_covers",
        "criterion_index",
        "criterion_text",
        "--room-criterion-cover",
    ),
    ("must_address", "must_address_covers", "item_index", "item_text", "--must-address-cover"),
)


def _parse_evidence_submission(args, snapshot):
    groups = {}
    for key, attribute, index_key, text_key, flag in _COVERAGE_GROUPS:
        items = snapshot[key]
        records = []
        for raw in getattr(args, attribute, None) or []:
            if not isinstance(raw, str) or ":" not in raw:
                _reject(f"Invalid {flag} format: expected '<index>:<evidence>'")
            index_text, evidence = raw.split(":", 1)
            try:
                index = int(index_text)
            except ValueError:
                _reject(f"Invalid {flag} index: {index_text!r}")
            if index < 1 or index > len(items):
                _reject(f"{flag} index {index} out of range; contract has {len(items)} item(s)")
            if not evidence.strip():
                _reject(f"Evidence for {flag} index {index} is empty")
            records.append(
                {index_key: index, text_key: items[index - 1], "evidence": evidence.strip()}
            )
        groups[key] = records
    return groups


def _resolution_groups(resolution):
    acceptance = resolution.get("acceptance_coverage") or {}
    if not isinstance(acceptance, dict):
        _reject("acceptance coverage must be a mapping")
    return {
        "validation": resolution.get("validation_coverage") or [],
        "task_acceptance": acceptance.get("task") or [],
        "room_acceptance": acceptance.get("room") or [],
        "must_address": resolution.get("must_address_coverage") or [],
    }


def _validate_coverage(groups, snapshot, require_all=True):
    for key, _, index_key, text_key, flag in _COVERAGE_GROUPS:
        records, items = groups[key], snapshot[key]
        if not isinstance(records, list):
            _reject(f"{key} coverage must be a list")
        covered = set()
        for record in records:
            if not isinstance(record, dict):
                _reject(f"{key} coverage must contain mappings")
            index = record.get(index_key)
            if type(index) is not int or index < 1 or index > len(items):
                _reject(f"{key} coverage has an invalid index")
            if record.get(text_key) != items[index - 1]:
                _reject(f"stale {key} evidence at index {index}; contract text changed")
            evidence = record.get("evidence")
            if not isinstance(evidence, str) or not evidence.strip():
                _reject(f"{key} coverage at index {index} has no evidence")
            covered.add(index)
        missing = sorted(set(range(1, len(items) + 1)) - covered)
        if require_all and missing:
            _reject(f"Cannot approve — {key} item(s) {missing} remain uncovered; use {flag}")


def _check_contract_evidence(state, room_state):
    snapshot = _contract_snapshot(state, room_state)
    resolution = state.get("resolution") or {}
    stored = resolution.get("contract_snapshot")
    # Empty legacy contracts have no required evidence to misattribute. Every
    # non-empty legacy contract needs an explicit supplement before approval.
    required = any(snapshot[key] for key, *_ in _COVERAGE_GROUPS)
    if stored is not None or required:
        if stored != snapshot or resolution.get("contract_sha256") != _contract_digest(snapshot):
            _reject(
                "stale or missing contract snapshot; supplement evidence for the current contract"
            )
    _validate_coverage(_resolution_groups(resolution), snapshot)


def _store_evidence(resolution, groups, snapshot):
    resolution["validation_coverage"] = groups["validation"]
    resolution["acceptance_coverage"] = {
        "task": groups["task_acceptance"],
        "room": groups["room_acceptance"],
    }
    resolution["must_address_coverage"] = groups["must_address"]
    resolution["contract_snapshot"] = snapshot
    resolution["contract_sha256"] = _contract_digest(snapshot)


def _preflight_handoff_room(state):
    """Check required room and log destinations before mutating a handoff."""
    room_id = state.get("handoff", {}).get("room_id")
    if not isinstance(room_id, str):
        _reject("handoff.room_id must be a slug")
    validate_slug(room_id, "handoff.room_id")
    require_room(room_id)
    for path in (storage.room_state_path(room_id), storage.room_log_path(room_id)):
        if os.path.islink(storage.ORCHESTRATOR_DIR) or os.path.islink(path):
            _reject("room state/log path is a symlink")
        try:
            storage._check_parent_chain_no_symlinks(storage.ORCHESTRATOR_DIR, os.path.dirname(path))
        except ValueError as exc:
            _reject(str(exc))
        if os.path.exists(path) and not os.path.isfile(path):
            _reject("room state/log path must be a regular file")
    return storage.read_state(storage.room_state_path(room_id))


def _get_handoff_kind(handoff_state: dict) -> str:
    """Read handoff.kind with implementation fallback for legacy handoffs."""
    return handoff_state.get("handoff", {}).get("kind") or "implementation"


def _get_execution_mode(handoff_state: dict):
    """Return execution.mode for a handoff, or None if absent (legacy)."""
    execution = handoff_state.get("execution")
    if not isinstance(execution, dict):
        return None
    return execution.get("mode")


def _get_child_handoffs(handoff_state: dict) -> list:
    """Return execution.child_handoffs list, or empty list if absent."""
    execution = handoff_state.get("execution")
    if not isinstance(execution, dict):
        return []
    children = execution.get("child_handoffs")
    if not isinstance(children, list):
        return []
    return children


def _check_delegation_gate(state: dict, handoff_id: str) -> None:
    """Hard completion gate for delegate_required handoffs.

    When execution.mode == 'delegate_required', verify:
      (a) execution.child_handoffs has >=1 entry with status='completed'
      (b) each completed child has owned_files (>=1) and non-empty evidence

    Exits non-zero with a clear error on violation. Performs NO state writes
    on failure. For execution.mode in ('direct', 'delegate_optional', None)
    the gate is bypassed (legacy/loose behavior preserved).
    """
    mode = _execution_policy(state).get("mode")
    if mode != "delegate_required":
        return

    children = _get_child_handoffs(state)
    completed_children = [
        c for c in children if isinstance(c, dict) and c.get("status") == "completed"
    ]

    if not completed_children:
        print(
            f"Error: Cannot complete handoff '{handoff_id}' — execution.mode is "
            f"'delegate_required' but no completed child_handoffs are recorded. "
            f"Use 'handoff add-subtask' to record at least one completed sub-task "
            f"before completing the parent.",
            file=sys.stderr,
        )
        sys.exit(1)

    invalid = []
    for c in completed_children:
        cid = c.get("id") or "(unknown)"
        owned = c.get("owned_files") or []
        if not isinstance(owned, list):
            owned = []
        evidence_raw = c.get("evidence")
        evidence = (evidence_raw or "").strip() if isinstance(evidence_raw, str) else ""
        if not owned:
            invalid.append((cid, "owned_files (>=1 entry required)"))
            continue
        if not evidence:
            invalid.append((cid, "evidence (non-empty text required)"))

    if invalid:
        print(
            f"Error: Cannot complete handoff '{handoff_id}' — execution.mode is "
            f"'delegate_required' but the following completed child_handoffs are "
            f"missing required fields:",
            file=sys.stderr,
        )
        for cid, missing in invalid:
            print(f"  - child '{cid}': missing {missing}", file=sys.stderr)
        sys.exit(1)


def scan_room_handoffs(room_id: str):
    """Scan handoff files and return handoffs for a given room plus parse errors.

    Returns (matching_handoffs, parse_error_filenames).
    matching_handoffs: list of handoff state dicts where handoff.room_id matches.
    parse_error_filenames: list of filenames that could not be parsed.
    """
    if not os.path.isdir(storage.HANDOFFS_DIR):
        return [], []

    results = []
    errors = []
    for fname in sorted(os.listdir(storage.HANDOFFS_DIR)):
        if not fname.endswith(".yaml") or fname == ".gitkeep":
            continue
        path = os.path.join(storage.HANDOFFS_DIR, fname)
        try:
            state = storage.read_state(path)
            h = state.get("handoff", {})
            if h.get("room_id") == room_id:
                results.append(state)
        except Exception:
            errors.append(fname[:-5])  # strip .yaml

    return results, errors


def _derive_review_state(handoff_state: dict) -> str:
    """Derive review state from handoff status and review outcome.

    Returns: 'n/a', 'pending_review', 'approved', or 'changes_requested'.
    """
    status = handoff_state.get("handoff", {}).get("status", "")
    if status != "completed":
        return "n/a"
    outcome = handoff_state.get("review", {}).get("outcome")
    if not outcome:
        return "pending_review"
    return outcome


@storage.mutation
def cmd_handoff_create(args):
    handoff_id = args.handoff_id
    room_id = args.room
    to = args.to
    task_desc = args.task
    priority = args.priority
    scope = args.scope or ""
    report_back = args.report_back or ""
    execution_mode = getattr(args, "execution_mode", None) or "delegate_optional"
    if execution_mode not in VALID_EXECUTION_MODES:
        print(
            f"Error: --execution-mode '{execution_mode}' is invalid. "
            f"Valid values: {', '.join(VALID_EXECUTION_MODES)}.",
            file=sys.stderr,
        )
        sys.exit(1)

    validate_slug(handoff_id, "handoff_id")
    require_room(room_id)
    validate_slug(to, "to")
    _preflight_handoff_room({"handoff": {"room_id": room_id}})

    dest = storage.handoff_path(handoff_id)
    if os.path.exists(dest):
        print(f"Error: handoff '{handoff_id}' already exists.", file=sys.stderr)
        sys.exit(1)

    os.makedirs(storage.HANDOFFS_DIR, exist_ok=True)

    now = storage.now_iso()
    state = {
        "handoff": {
            "id": handoff_id,
            "room_id": room_id,
            "program_id": None,
            "from": "orchestrator",
            "to": to,
            "status": "open",
            "priority": priority,
            "kind": args.kind,
        },
        "task": {
            "description": task_desc,
            "scope": scope,
            "constraints": args.constraints or [],
            "acceptance_criteria": args.acceptance_criteria or [],
            "report_back": report_back,
            "non_goals": args.non_goals or [],
            "invariants": args.invariants or [],
            "failure_examples": args.failure_examples or [],
            "validation": args.validation or [],
        },
        "execution": {
            "mode": execution_mode,
            "child_handoffs": [],
        },
        "timestamps": {
            "created_at": now,
            "claimed_at": None,
            "completed_at": None,
        },
    }
    storage.write_state(dest, state)

    # Append handoff creation to room log
    log_entry = (
        f"\n## {now} — orchestrator\n"
        f"- Handoff `{handoff_id}` created -> {to}\n"
        f"- Task: {task_desc}\n"
    )
    storage.append_log(storage.room_log_path(room_id), log_entry)

    # Update room's updated_at
    storage.update_state(storage.room_state_path(room_id), {"room.updated_at": now})

    print(f"Handoff '{handoff_id}' created.")
    print(f"  room:     {room_id}")
    print(f"  to:       {to}")
    print(f"  priority: {priority}")
    print(f"  kind:     {args.kind}")
    print(f"  task:     {task_desc[:72]}")


def cmd_handoff_list(args):
    room_id = getattr(args, "room", None)

    if room_id is not None:
        require_room(room_id)

    if not os.path.isdir(storage.HANDOFFS_DIR):
        if room_id is not None:
            print(f"No handoffs found for room '{room_id}'.")
        else:
            print("No handoffs found.")
        return

    files = sorted(
        f for f in os.listdir(storage.HANDOFFS_DIR) if f.endswith(".yaml") and f != ".gitkeep"
    )

    if not files:
        if room_id is not None:
            print(f"No handoffs found for room '{room_id}'.")
        else:
            print("No handoffs found.")
        return

    fmt = "{:<22} {:<14} {:<14} {:<10} {:<9} {:<16} {:<14}"
    header_printed = False
    matched = 0
    parse_errors = 0
    parse_error_files = []

    for fname in files:
        path = os.path.join(storage.HANDOFFS_DIR, fname)
        try:
            state = storage.read_state(path)
            h = state.get("handoff", {})
            if room_id is not None and h.get("room_id") != room_id:
                continue
            if not header_printed:
                print(fmt.format("ID", "ROOM", "TO", "STATUS", "PRIORITY", "REVIEW", "KIND"))
                print("-" * 105)
                header_printed = True
            hid = str(h.get("id") or fname[:-5])[:21]
            room = str(h.get("room_id") or "")[:13]
            to = str(h.get("to") or "")[:13]
            status = str(h.get("status") or "")[:9]
            priority = str(h.get("priority") or "")[:8]
            review_state = _derive_review_state(state)
            kind = _get_handoff_kind(state)[:13]
            print(fmt.format(hid, room, to, status, priority, review_state, kind))
            matched += 1
        except Exception:
            parse_errors += 1
            parse_error_files.append(fname[:-5])
            if room_id is None:
                # Unfiltered: show inline as before
                if not header_printed:
                    print(fmt.format("ID", "ROOM", "TO", "STATUS", "PRIORITY", "REVIEW", "KIND"))
                    print("-" * 105)
                    header_printed = True
                print(fmt.format(fname[:-5], "(parse error)", "-", "-", "-", "-", "-"))

    # Post-loop output
    if room_id is not None:
        if matched == 0 and parse_errors == 0:
            print(f"No handoffs found for room '{room_id}'.")
        elif matched == 0 and parse_errors > 0:
            print(
                f"No parseable handoffs found for room '{room_id}'. "
                f"{parse_errors} file(s) could not be parsed: {', '.join(parse_error_files)}"
            )
        elif matched > 0 and parse_errors > 0:
            print(
                f"\nWarning: {parse_errors} handoff file(s) could not be parsed "
                f"and were excluded: {', '.join(parse_error_files)}"
            )


def cmd_handoff_show(args):
    handoff_id = args.handoff_id
    require_handoff(handoff_id)
    path = storage.handoff_path(handoff_id)
    with open(path, "r") as f:
        print(f.read(), end="")


def _load_handoff_with_room(handoff_id: str):
    """Load and validate a handoff and its associated room state.

    Returns (handoff_state, room_state) or exits with error.
    """
    require_handoff(handoff_id)
    path = storage.handoff_path(handoff_id)

    try:
        handoff_state = storage.read_state(path)
        if not isinstance(handoff_state, dict) or "handoff" not in handoff_state:
            raise ValueError("missing 'handoff' section")
    except Exception as e:
        print(
            f"Error: handoff '{handoff_id}' is malformed: {e}",
            file=sys.stderr,
        )
        sys.exit(1)

    room_id = handoff_state.get("handoff", {}).get("room_id")
    if not room_id:
        print(f"Error: handoff '{handoff_id}' has no room_id.", file=sys.stderr)
        sys.exit(1)

    # Validate room_id slug BEFORE constructing any path from it
    validate_slug(room_id, "handoff.room_id")

    room_state_path = storage.room_state_path(room_id)
    if not os.path.isfile(room_state_path):
        print(
            f"Error: room '{room_id}' referenced by handoff '{handoff_id}' does not exist.",
            file=sys.stderr,
        )
        sys.exit(1)

    try:
        room_state = storage.read_state(room_state_path)
        if not isinstance(room_state, dict) or "room" not in room_state:
            raise ValueError("missing 'room' section")
    except Exception as e:
        print(
            f"Error: room '{room_id}' state is malformed: {e}",
            file=sys.stderr,
        )
        sys.exit(1)

    return handoff_state, room_state


# ---------------------------------------------------------------------------
# brief
# ---------------------------------------------------------------------------


def _field(value) -> str:
    """Return value as string, or 'Not specified' if empty/None."""
    if value is None or value == "":
        return "Not specified"
    return str(value)


def _bullet_list(items) -> str:
    """Render a list as markdown bullets, or 'None specified' if empty/None."""
    if not items:
        return "None specified"
    return "\n".join(f"- {item}" for item in items)


def _build_official_completion_steps(handoff_id: str, peer_id: str) -> str:
    """Render the mandatory worker-side state transition steps."""
    from .invocation import shell_command

    handoff = _field(handoff_id)
    peer = _field(peer_id)
    claim_command = shell_command("handoff", "claim", handoff, "--by", peer)
    complete_command = shell_command("handoff", "complete", handoff, "--by", peer)
    return f"""\
**Official completion steps required:**
- Do not stop after writing a chat report. The report is not official state.
- If the handoff is still `open`, run:
  `{claim_command}`
- Then run:
  `{complete_command} --summary "..."`
- Include `--validation-cover`, `--task-criterion-cover`, and `--room-criterion-cover`
  flags when validation or acceptance criteria are listed above.
- For rework, include `--must-address-cover <index>:<evidence>` for every must-address item.
- After `handoff complete` succeeds, notify the CTO/reviewer. Prefer the
  `claude-peers` MCP channel when available: list machine peers, find the CTO
  session, then send a concise review-ready message with the handoff id,
  summary, files changed, verification, risks, and unresolved items.
- If claim/complete fails, do not call the task done. Report the exact command
  and error as a blocker."""


def _build_verification(
    task_criteria,
    room_criteria,
    task_validation=None,
    handoff_id: str = "<handoff-id>",
    peer_id: str = "<your-peer-id>",
) -> str:
    lines = ["When reporting completion, provide:\n"]

    has_specific = False

    if task_validation:
        has_specific = True
        lines.append("**Validation steps defined by contract:**")
        for v in task_validation:
            lines.append(f"- [ ] {v}")
        lines.append("")

    if task_criteria:
        has_specific = True
        lines.append("**Task acceptance criteria to verify:**")
        for c in task_criteria:
            lines.append(f"- [ ] {c}")
        lines.append("")

    if room_criteria:
        has_specific = True
        lines.append("**Room acceptance criteria to verify:**")
        for c in room_criteria:
            lines.append(f"- [ ] {c}")
        lines.append("")

    if not has_specific:
        lines.append("No acceptance criteria pre-defined. Provide:")
        lines.append("- Evidence of task completion with specific details")
        lines.append("- Explanation of approach taken")
        lines.append("")

    if task_criteria or room_criteria:
        lines.append("**Acceptance criteria coverage required:**")
        lines.append("- Use `--task-criterion-cover <index>:<evidence>` for each task criterion")
        lines.append("- Use `--room-criterion-cover <index>:<evidence>` for each room criterion")
        lines.append("")

    # Always include these baseline items
    lines.append("**In all cases, also report:**")
    lines.append("- List of files created or modified")
    lines.append("- Any risks, edge cases, or deferred items")
    lines.append("")
    lines.append(_build_official_completion_steps(handoff_id, peer_id))

    return "\n".join(lines)


def _render_brief(handoff_state: dict, room_state: dict) -> str:
    h = handoff_state.get("handoff", {})
    task = handoff_state.get("task", {})
    room = room_state.get("room", {})
    context = room_state.get("context", {})
    lifecycle = room_state.get("lifecycle", {})
    rework_data = handoff_state.get("rework", {})

    handoff_id = _field(h.get("id"))
    room_id = _field(h.get("room_id"))
    assigned_to = _field(h.get("to"))
    handoff_status = _field(h.get("status"))
    priority = _field(h.get("priority"))
    kind = _get_handoff_kind(handoff_state)

    execution_mode = _get_execution_mode(handoff_state)
    child_handoffs = _get_child_handoffs(handoff_state)
    if execution_mode:
        execution_mode_line = f"- **Execution mode:** {execution_mode}\n"
    else:
        execution_mode_line = ""

    if execution_mode == "delegate_required" and child_handoffs:
        ledger_rows = []
        for c in child_handoffs:
            if not isinstance(c, dict):
                continue
            cid = c.get("id") or "(unknown)"
            model = c.get("model_target") or "(unknown)"
            cstatus = c.get("status") or "(unknown)"
            owned = c.get("owned_files") or []
            owned_count = len(owned) if isinstance(owned, list) else 0
            ledger_rows.append(f"| {cid} | {model} | {cstatus} | {owned_count} |")
        subtask_ledger_section = (
            "\n## Subtask Ledger\n\n"
            "| ID | Model | Status | Owned Files |\n"
            "|---|---|---|---|\n" + "\n".join(ledger_rows) + "\n"
        )
    else:
        subtask_ledger_section = ""

    goal = _field(context.get("goal"))
    room_status = _field(room.get("status"))
    phase = _field(lifecycle.get("current_phase"))
    next_action = _field(lifecycle.get("next_action"))
    blocked_by = _field(lifecycle.get("blocked_by"))

    request_summary = _field(context.get("request_summary"))
    current_summary = _field(context.get("current_summary"))
    open_questions = _bullet_list(context.get("open_questions"))
    blocker_summary = _field(lifecycle.get("blocker_summary"))

    discovery = room_state.get("discovery", {})

    disc_problem = _field(discovery.get("problem_statement"))
    disc_direction = _field(discovery.get("chosen_direction"))
    disc_readiness = _field(discovery.get("readiness_notes"))
    disc_facts = _bullet_list(discovery.get("confirmed_facts"))
    disc_assumptions = _bullet_list(discovery.get("assumptions"))
    disc_decisions = _bullet_list(discovery.get("decisions_made"))
    disc_dependencies = _bullet_list(discovery.get("dependencies"))
    disc_unknowns = _bullet_list(discovery.get("implementation_unknowns"))
    disc_options = _bullet_list(discovery.get("options_considered"))

    room_constraints = _bullet_list(context.get("constraints"))
    room_acceptance_criteria = _bullet_list(context.get("acceptance_criteria"))

    description = _field(task.get("description"))
    scope = _field(task.get("scope"))
    task_constraints = _bullet_list(task.get("constraints"))
    task_acceptance_criteria = _bullet_list(task.get("acceptance_criteria"))
    report_back = _field(task.get("report_back"))
    non_goals = _bullet_list(task.get("non_goals"))
    invariants = _bullet_list(task.get("invariants"))
    failure_examples = _bullet_list(task.get("failure_examples"))
    validation_checklist = _bullet_list(task.get("validation"))

    verification = _build_verification(
        task.get("acceptance_criteria") or [],
        context.get("acceptance_criteria") or [],
        task.get("validation") or [],
        handoff_id,
        assigned_to,
    )

    # Rework Delta (only for rework handoffs)
    if rework_data:
        rework_of = h.get("rework_of", "unknown")
        rework_note = _field(rework_data.get("review_note"))
        rework_must = rework_data.get("must_address") or []
        if rework_must:
            must_text = "\n".join(
                f"- [{index}] {item}" for index, item in enumerate(rework_must, 1)
            )
        else:
            must_text = "No structured must-address items recorded in source review"

        rework_delta_section = f"""
## Rework Delta
- **Rework of:** {rework_of}
- **Review note:** {rework_note}

### Must Address
{must_text}
Record each item with `--must-address-cover <index>:<evidence>` during completion.
"""
    else:
        rework_delta_section = ""

    return f"""\
# Execution Brief: {handoff_id}

## Assignment
- **Handoff:** {handoff_id}
- **Room:** {room_id}
- **Assigned to:** {assigned_to}
- **Status:** {handoff_status}
- **Priority:** {priority}
- **Kind:** {kind}
{execution_mode_line}{rework_delta_section}{subtask_ledger_section}
## Room Context
- **Goal:** {goal}
- **Room status:** {room_status}
- **Phase:** {phase}
- **Next action:** {next_action}
- **Blocked by:** {blocked_by}

## Room Memory
- **Request summary:** {request_summary}
- **Current summary:** {current_summary}
- **Open questions:**
{open_questions}
- **Blocker summary:** {blocker_summary}

## Room Discovery / Planning
- **Problem statement:** {disc_problem}
- **Chosen direction:** {disc_direction}
- **Readiness notes:** {disc_readiness}

### Confirmed Facts
{disc_facts}

### Assumptions
{disc_assumptions}

### Options Considered
{disc_options}

### Decisions Made
{disc_decisions}

### Dependencies
{disc_dependencies}

### Implementation Unknowns
{disc_unknowns}

## Room-Level Contract
### Constraints
{room_constraints}

### Acceptance Criteria
{room_acceptance_criteria}

## Task
{description}

### Scope
{scope}

### Task-Level Positive Spec
#### Constraints
{task_constraints}

#### Acceptance Criteria
{task_acceptance_criteria}

### Task Contract (Negative Boundaries)
#### Non-Goals
{non_goals}

#### Invariants
{invariants}

#### Failure Examples
{failure_examples}

#### Validation Checklist
{validation_checklist}

## Reporting
{report_back}

## Verification Expectations
{verification}

---
*This brief is a derived view of handoff and room state. It is not authoritative — the source of truth is the handoff YAML and room state.yaml.*"""


def cmd_handoff_brief(args):
    handoff_id = args.handoff_id
    handoff_state, room_state = _load_handoff_with_room(handoff_id)
    print(_render_brief(handoff_state, room_state))


# ---------------------------------------------------------------------------
# room-memory suggestion
# ---------------------------------------------------------------------------


def cmd_handoff_room_memory(args):
    handoff_id = args.handoff_id
    handoff_state, room_state = _load_handoff_with_room(handoff_id)

    h = handoff_state.get("handoff", {})
    task = handoff_state.get("task", {})
    resolution = handoff_state.get("resolution", {})

    status = h.get("status", "")
    review_state = _derive_review_state(handoff_state)

    if status == "blocked":
        # Blocker suggestions — unchanged
        suggestions = _build_room_memory_suggestions(status, h, task, resolution, room_state)
        output = _render_room_memory_suggestions(
            handoff_id, h.get("room_id", ""), status, suggestions
        )
        print(output)
    elif status == "completed" and review_state == "approved":
        # Success-path suggestions — only after approval
        suggestions = _build_room_memory_suggestions(status, h, task, resolution, room_state)
        output = _render_room_memory_suggestions(
            handoff_id, h.get("room_id", ""), status, suggestions
        )
        print(output)
    elif status == "completed" and review_state == "pending_review":
        print(f"Handoff '{handoff_id}' is completed but not yet reviewed.")
        print(f"Completion-derived room memory updates are withheld until approval.")
        print(
            f"Run 'orchctl handoff review {handoff_id}' to inspect, then approve or request changes."
        )
    elif status == "completed" and review_state == "changes_requested":
        print(f"Handoff '{handoff_id}' has review outcome: changes_requested.")
        print(f"Completion result has not been accepted into room broad context.")
        print(f"A rework handoff should address the review feedback before room memory is updated.")
    else:
        print(
            f"Error: Handoff '{handoff_id}' is in '{status}' state. "
            f"Room memory suggestions are only available for 'blocked' or 'completed' handoffs.",
            file=sys.stderr,
        )
        sys.exit(1)


def _build_room_memory_suggestions(status, h, task, resolution, room_state):
    """Build conservative room memory suggestions from handoff terminal state."""
    suggestions = {}

    if status == "blocked":
        blocked_reason = resolution.get("blocked_reason", "")
        blocked_by = resolution.get("blocked_by") or h.get("to", "")

        if blocked_reason:
            suggestions["blocker_summary"] = blocked_reason
        if blocked_by:
            suggestions["blocked_by"] = blocked_by

        # Conservative current_summary only if there's a reason
        task_desc = task.get("description", "")
        if blocked_reason and task_desc:
            suggestions["current_summary"] = f"Blocked during: {task_desc[:80]}"

    elif status == "completed":
        summary = resolution.get("summary", "")

        if summary:
            suggestions["current_summary"] = summary

        # Clear blocker fields if room currently has them
        room_lifecycle = room_state.get("lifecycle", {})
        if room_lifecycle.get("blocker_summary") or room_lifecycle.get("blocked_by"):
            suggestions["clear_blocker"] = True

        # Don't fabricate next_action — only suggest clearing blocker

    return suggestions


def _render_room_memory_suggestions(handoff_id, room_id, status, suggestions):
    """Render suggestions as readable output with ready-to-run command."""
    lines = [
        f"# Room Memory Suggestions",
        f"",
        f"**Source:** handoff `{handoff_id}` ({status})",
        f"**Target room:** `{room_id}`",
        f"",
    ]

    if not suggestions:
        lines.append("No room memory updates suggested — insufficient data in handoff result.")
        lines.append("")
        lines.append("---")
        lines.append("*This is a read-only suggestion. No state has been modified.*")
        return "\n".join(lines)

    # Suggested changes section
    lines.append("## Suggested Updates")
    lines.append("")

    if "current_summary" in suggestions:
        lines.append(f"- **current_summary:** {suggestions['current_summary']}")
    if "blocker_summary" in suggestions:
        lines.append(f"- **blocker_summary:** {suggestions['blocker_summary']}")
    if "blocked_by" in suggestions:
        lines.append(f"- **blocked_by:** {suggestions['blocked_by']}")
    if suggestions.get("clear_blocker"):
        lines.append(f"- **clear blocker:** remove blocker_summary and blocked_by")
    # next_action: only if explicitly present (we don't fabricate)
    if "next_action" in suggestions:
        lines.append(f"- **next_action:** {suggestions['next_action']}")

    lines.append("")

    # Ready-to-run command
    lines.append("## Ready-to-Run Command")
    lines.append("")
    lines.append("Review the suggestion above, then apply with:")
    lines.append("")

    cmd_parts = [f".venv/bin/python orchctl room memory {room_id}"]

    if "current_summary" in suggestions:
        escaped = suggestions["current_summary"].replace('"', '\\"')
        cmd_parts.append(f'  --current-summary "{escaped}"')
    if "blocker_summary" in suggestions:
        escaped = suggestions["blocker_summary"].replace('"', '\\"')
        cmd_parts.append(f'  --blocker-summary "{escaped}"')
    if "blocked_by" in suggestions:
        escaped = suggestions["blocked_by"].replace('"', '\\"')
        cmd_parts.append(f'  --blocked-by "{escaped}"')
    if suggestions.get("clear_blocker"):
        cmd_parts.append(f"  --clear-blocker")

    lines.append("```bash")
    lines.append(" \\\n".join(cmd_parts))
    lines.append("```")
    lines.append("")
    lines.append("---")
    lines.append(
        "*Review before applying. This is a suggestion, not an automatic update. No state has been modified.*"
    )

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# review
# ---------------------------------------------------------------------------


def _build_review_signals(task, resolution, room_context, room_lifecycle):
    """Build review signals from evidence and criteria."""
    signals = []

    files = resolution.get("files_changed") or []
    verifications = resolution.get("verification") or []
    risks = resolution.get("risks") or []
    task_criteria = task.get("acceptance_criteria") or []
    room_criteria = room_context.get("acceptance_criteria") or []
    has_criteria = bool(task_criteria or room_criteria)

    # Missing verification
    if not verifications:
        if has_criteria:
            signals.append(
                ("WARNING", "No verification steps recorded, but acceptance criteria are defined")
            )
        else:
            signals.append(("WARNING", "No verification steps recorded"))

    # Missing files
    if not files:
        signals.append(("NOTE", "No files_changed recorded"))

    # Risks present
    if risks:
        signals.append(("WARNING", f"{len(risks)} risk(s) reported by worker"))

    # No acceptance criteria at all
    if not has_criteria:
        signals.append(("NOTE", "No acceptance criteria defined (room or task level)"))

    # Room blocker still set
    if room_lifecycle.get("blocker_summary") or room_lifecycle.get("blocked_by"):
        signals.append(("NOTE", "Room still has blocker context set"))

    # --- Contract-aware signals ---

    task_validation = task.get("validation") or []
    invariants = task.get("invariants") or []
    non_goals = task.get("non_goals") or []
    failure_examples = task.get("failure_examples") or []

    # Validation coverage signals
    task_validation_steps = task.get("validation") or []
    stored_coverage = resolution.get("validation_coverage") or []

    if task_validation_steps:
        covered_indices = set(c.get("validation_index") for c in stored_coverage)
        uncovered_count = sum(
            1 for i in range(1, len(task_validation_steps) + 1) if i not in covered_indices
        )

        if not stored_coverage:
            signals.append(
                (
                    "WARNING",
                    f"Validation contract defines {len(task_validation_steps)} step(s) but no validation coverage was recorded",
                )
            )
        elif uncovered_count > 0:
            signals.append(
                (
                    "WARNING",
                    f"{uncovered_count} of {len(task_validation_steps)} validation step(s) remain uncovered",
                )
            )
        else:
            signals.append(
                (
                    "NOTE",
                    f"All {len(task_validation_steps)} validation step(s) have explicit coverage recorded — reviewer should verify adequacy",
                )
            )

    # Acceptance criteria coverage signals
    acc_coverage = resolution.get("acceptance_coverage") or {}
    task_acc_cov = acc_coverage.get("task") or []
    room_acc_cov = acc_coverage.get("room") or []
    task_criteria_list = task.get("acceptance_criteria") or []
    room_criteria_list = room_context.get("acceptance_criteria") or []

    if task_criteria_list:
        covered_task_indices = set(c.get("criterion_index") for c in task_acc_cov)
        uncovered_task = sum(
            1 for i in range(1, len(task_criteria_list) + 1) if i not in covered_task_indices
        )
        if not task_acc_cov:
            signals.append(
                (
                    "WARNING",
                    f"Task acceptance criteria define {len(task_criteria_list)} item(s) but no coverage was recorded",
                )
            )
        elif uncovered_task > 0:
            signals.append(
                (
                    "WARNING",
                    f"{uncovered_task} of {len(task_criteria_list)} task acceptance criteria remain uncovered",
                )
            )
        else:
            signals.append(
                (
                    "NOTE",
                    f"All {len(task_criteria_list)} task acceptance criteria have explicit coverage — reviewer should verify adequacy",
                )
            )

    if room_criteria_list:
        covered_room_indices = set(c.get("criterion_index") for c in room_acc_cov)
        uncovered_room = sum(
            1 for i in range(1, len(room_criteria_list) + 1) if i not in covered_room_indices
        )
        if not room_acc_cov:
            signals.append(
                (
                    "WARNING",
                    f"Room acceptance criteria define {len(room_criteria_list)} item(s) but no coverage was recorded",
                )
            )
        elif uncovered_room > 0:
            signals.append(
                (
                    "WARNING",
                    f"{uncovered_room} of {len(room_criteria_list)} room acceptance criteria remain uncovered",
                )
            )
        else:
            signals.append(
                (
                    "NOTE",
                    f"All {len(room_criteria_list)} room acceptance criteria have explicit coverage — reviewer should verify adequacy",
                )
            )

    # Invariants
    if invariants:
        signals.append(
            (
                "NOTE",
                f"{len(invariants)} invariant(s) defined — reviewer should verify these were preserved",
            )
        )

    # Non-goals
    if non_goals:
        signals.append(
            (
                "NOTE",
                f"{len(non_goals)} non-goal(s) defined — reviewer should confirm no scope creep or forbidden changes",
            )
        )

    # Failure examples
    if failure_examples:
        signals.append(
            (
                "NOTE",
                f"{len(failure_examples)} failure example(s) defined — reviewer should confirm these failure modes were avoided",
            )
        )

    if not signals:
        signals.append(("OK", "Evidence appears complete — no warnings"))

    return signals


def _render_review(handoff_state, room_state):
    """Render a structured review packet."""
    h = handoff_state.get("handoff", {})
    task = handoff_state.get("task", {})
    resolution = handoff_state.get("resolution", {})
    timestamps = handoff_state.get("timestamps", {})
    room = room_state.get("room", {})
    context = room_state.get("context", {})
    lifecycle = room_state.get("lifecycle", {})

    handoff_id = _field(h.get("id"))
    room_id = _field(h.get("room_id"))
    assigned_to = _field(h.get("to"))
    status = _field(h.get("status"))
    completed_by = _field(resolution.get("completed_by"))
    completed_at = _field(timestamps.get("completed_at"))

    # Task context
    task_desc = _field(task.get("description"))
    scope = _field(task.get("scope"))
    room_goal = _field(context.get("goal"))
    room_phase = _field(lifecycle.get("current_phase"))

    # Constraints and acceptance criteria
    room_constraints = _bullet_list(context.get("constraints"))
    task_constraints = _bullet_list(task.get("constraints"))
    room_criteria = _bullet_list(context.get("acceptance_criteria"))
    task_criteria = _bullet_list(task.get("acceptance_criteria"))

    # Task contract fields
    non_goals = _bullet_list(task.get("non_goals"))
    invariants = _bullet_list(task.get("invariants"))
    failure_examples = _bullet_list(task.get("failure_examples"))
    validation_list = _bullet_list(task.get("validation"))

    # Evidence
    summary = _field(resolution.get("summary"))
    files = _bullet_list(resolution.get("files_changed"))
    verifications = _bullet_list(resolution.get("verification"))
    risks = _bullet_list(resolution.get("risks"))

    # Build signals
    signals = _build_review_signals(task, resolution, context, lifecycle)
    snapshot = _contract_snapshot(handoff_state, room_state)
    contract_fresh = resolution.get("contract_snapshot") == snapshot and resolution.get(
        "contract_sha256"
    ) == _contract_digest(snapshot)
    if not contract_fresh and (
        resolution.get("contract_snapshot") is not None
        or any(snapshot[key] for key, *_ in _COVERAGE_GROUPS)
    ):
        signals = [
            (level, message)
            for level, message in signals
            if not (level == "NOTE" and "coverage" in message)
        ]
        signals.insert(
            0,
            (
                "WARNING",
                "STALE CONTRACT — recorded evidence does not match the current contract snapshot; approval is blocked",
            ),
        )
    signals_text = "\n".join(f"- **{level}:** {msg}" for level, msg in signals)

    # Build contract review prompts
    contract_prompts = []

    task_validation = task.get("validation") or []
    task_invariants = task.get("invariants") or []
    task_non_goals = task.get("non_goals") or []
    task_failure_examples = task.get("failure_examples") or []

    if task_validation:
        contract_prompts.append("### Validation Contract")
        contract_prompts.append("Confirm each validation step was addressed:")
        for v in task_validation:
            contract_prompts.append(f"- [ ] {v}")
        contract_prompts.append("")

    if task_invariants:
        contract_prompts.append("### Invariant Checks")
        contract_prompts.append("Confirm each invariant was preserved:")
        for inv in task_invariants:
            contract_prompts.append(f"- [ ] {inv}")
        contract_prompts.append("")

    if task_non_goals:
        contract_prompts.append("### Non-Goal Boundary Checks")
        contract_prompts.append("Confirm none of these were done:")
        for ng in task_non_goals:
            contract_prompts.append(f"- [ ] Not done: {ng}")
        contract_prompts.append("")

    if task_failure_examples:
        contract_prompts.append("### Failure Mode Checks")
        contract_prompts.append("Confirm none of these failure modes occurred:")
        for fe in task_failure_examples:
            contract_prompts.append(f"- [ ] Not occurring: {fe}")
        contract_prompts.append("")

    if contract_prompts:
        contract_review_text = "\n".join(contract_prompts)
    else:
        contract_review_text = "No task contract defined — no additional review prompts."

    # Build validation coverage display
    task_validation_list = task.get("validation") or []
    stored_coverage = resolution.get("validation_coverage") or []

    if task_validation_list:
        coverage_lines = [""]
        for i, step in enumerate(task_validation_list, 1):
            covers = [
                c
                for c in stored_coverage
                if contract_fresh
                and isinstance(c, dict)
                and c.get("validation_index") == i
                and c.get("validation_text") == step
            ]
            if covers:
                coverage_lines.append(f"**[{i}]** {step}")
                for c in covers:
                    coverage_lines.append(f"  - Covered by: {c.get('evidence', '(no evidence)')}")
            else:
                coverage_lines.append(f"**[{i}]** {step}")
                coverage_lines.append(f"  - **UNCOVERED**")
        validation_coverage_text = "\n".join(coverage_lines)
    else:
        validation_coverage_text = "No validation contract defined."

    # Build acceptance coverage display
    acc_coverage = resolution.get("acceptance_coverage") or {}
    task_acc_cov = acc_coverage.get("task") or []
    room_acc_cov = acc_coverage.get("room") or []
    task_criteria_raw = task.get("acceptance_criteria") or []
    room_criteria_raw = context.get("acceptance_criteria") or []

    acc_cov_lines = []

    if task_criteria_raw:
        acc_cov_lines.append("### Task-Level")
        for i, criterion in enumerate(task_criteria_raw, 1):
            covers = [
                c
                for c in task_acc_cov
                if contract_fresh
                and isinstance(c, dict)
                and c.get("criterion_index") == i
                and c.get("criterion_text") == criterion
            ]
            acc_cov_lines.append(f"**[{i}]** {criterion}")
            if covers:
                for c in covers:
                    acc_cov_lines.append(f"  - Covered by: {c.get('evidence', '(no evidence)')}")
            else:
                acc_cov_lines.append(f"  - **UNCOVERED**")
        acc_cov_lines.append("")

    if room_criteria_raw:
        acc_cov_lines.append("### Room-Level")
        for i, criterion in enumerate(room_criteria_raw, 1):
            covers = [
                c
                for c in room_acc_cov
                if contract_fresh
                and isinstance(c, dict)
                and c.get("criterion_index") == i
                and c.get("criterion_text") == criterion
            ]
            acc_cov_lines.append(f"**[{i}]** {criterion}")
            if covers:
                for c in covers:
                    acc_cov_lines.append(f"  - Covered by: {c.get('evidence', '(no evidence)')}")
            else:
                acc_cov_lines.append(f"  - **UNCOVERED**")
        acc_cov_lines.append("")

    if acc_cov_lines:
        acceptance_coverage_text = "\n".join(acc_cov_lines)
    else:
        acceptance_coverage_text = "No acceptance criteria defined."

    must_lines = []
    must_coverage = resolution.get("must_address_coverage") or []
    for index, item in enumerate(snapshot["must_address"], 1):
        must_lines.append(f"**[{index}]** {item}")
        matching = [
            entry
            for entry in must_coverage
            if contract_fresh
            and isinstance(entry, dict)
            and entry.get("item_index") == index
            and entry.get("item_text") == item
        ]
        must_lines.extend(
            f"  - Recorded evidence: {entry.get('evidence', '(none)')}" for entry in matching
        )
        if not matching:
            must_lines.append("  - **UNCOVERED**")
    must_address_coverage_text = "\n".join(must_lines) or "No must-address contract defined."

    # Review outcome (if already reviewed)
    review = handoff_state.get("review", {})
    if review.get("outcome"):
        must_address = review.get("must_address") or []
        must_address_text = ""
        if must_address:
            must_address_text = "\n- **Must address:**\n" + "\n".join(
                f"  - {item}" for item in must_address
            )

        review_section = f"""
## Review Outcome (recorded)
- **Outcome:** {review["outcome"]}
- **Reviewed by:** {review.get("reviewed_by", "unknown")}
- **Reviewed at:** {review.get("reviewed_at", "unknown")}
- **Note:** {review.get("note") or "(none)"}{must_address_text}"""
    else:
        review_section = """
## Review Outcome
Not yet reviewed."""

    return f"""\
# Completion Review: {handoff_id}

## Review Target
- **Handoff:** {handoff_id}
- **Room:** {room_id}
- **Assigned to:** {assigned_to}
- **Status:** {status}
- **Completed by:** {completed_by}
- **Completed at:** {completed_at}

## Task Context
- **Task:** {task_desc}
- **Scope:** {scope}
- **Room goal:** {room_goal}
- **Room phase:** {room_phase}

## Constraints

### Room-Level
{room_constraints}

### Task-Level
{task_constraints}

## Acceptance Criteria

### Room-Level
{room_criteria}

### Task-Level
{task_criteria}

## Task Contract

### Non-Goals
{non_goals}

### Invariants
{invariants}

### Failure Examples
{failure_examples}

### Validation
{validation_list}

## Completion Evidence

### Summary
{summary}

### Files Changed
{files}

### Verification Steps
{verifications}

### Risks
{risks}

## Review Signals
{signals_text}

## Contract Review Prompts
{contract_review_text}

## Validation Coverage
{validation_coverage_text}

## Acceptance Coverage
{acceptance_coverage_text}

## Must-Address Coverage
{must_address_coverage_text}
Recorded evidence is a claim to verify, not proof of correctness by itself.
{review_section}

---
*{"A review decision has been recorded above. This remains a read-only review view." if review.get("outcome") else "This is a read-only review packet. No approval or rejection has been performed. The reviewer should assess the evidence above and decide on next steps manually."}*"""


def cmd_handoff_review(args):
    handoff_id = args.handoff_id
    handoff_state, room_state = _load_handoff_with_room(handoff_id)

    status = handoff_state.get("handoff", {}).get("status", "")
    if status != "completed":
        print(
            f"Error: Handoff '{handoff_id}' is in '{status}' state. "
            f"Review is only available for 'completed' handoffs.",
            file=sys.stderr,
        )
        sys.exit(1)

    print(_render_review(handoff_state, room_state))


# ---------------------------------------------------------------------------
# review authority helpers
# ---------------------------------------------------------------------------


def _load_peer(peer_id: str) -> dict:
    """Load peer entry from registry. Returns the peer dict or exits with error."""
    if not os.path.isfile(storage.PEER_REGISTRY_PATH):
        print(f"Error: peer_registry.yaml not found.", file=sys.stderr)
        sys.exit(1)

    reg = storage.read_state(storage.PEER_REGISTRY_PATH)
    peers = reg.get("peers") or []
    for p in peers:
        if isinstance(p, dict) and p.get("id") == peer_id:
            return p

    print(f"Error: peer '{peer_id}' not found in peer_registry.yaml.", file=sys.stderr)
    sys.exit(1)


def _enforce_review_authority(handoff_state: dict, reviewer_id: str, action_name: str) -> None:
    """Enforce review authority: reviewer type + no self-review.

    Exits with error if:
    - Peer not found
    - Peer type is not 'reviewer'
    - Reviewer is the handoff assignee (handoff.to)
    - Reviewer is the completer (resolution.completed_by)
    """
    from .validators import validate_slug

    validate_slug(reviewer_id, "peer_id")

    from .hierarchy import require_control

    try:
        require_control(handoff_state)
    except ValueError as exc:
        _reject(str(exc))
    cto = _execution_policy(handoff_state).get("cto")
    if cto is not None and cto.get("reviewer") != reviewer_id:
        _reject("CTO review must be performed by the designated independent reviewer")

    peer = _load_peer(reviewer_id)

    peer_type = peer.get("type", "")
    if peer_type != "reviewer":
        print(
            f"Error: Peer '{reviewer_id}' has type '{peer_type}'. "
            f"Only peers with type 'reviewer' can {action_name}.",
            file=sys.stderr,
        )
        sys.exit(1)

    h = handoff_state.get("handoff", {})
    resolution = handoff_state.get("resolution", {})

    assignee = h.get("to", "")
    if reviewer_id == assignee:
        print(
            f"Error: Peer '{reviewer_id}' is the assignee of this handoff. "
            f"Self-review is not allowed.",
            file=sys.stderr,
        )
        sys.exit(1)

    completed_by = resolution.get("completed_by", "")
    if completed_by and reviewer_id == completed_by:
        print(
            f"Error: Peer '{reviewer_id}' completed this handoff. Self-review is not allowed.",
            file=sys.stderr,
        )
        sys.exit(1)


# ---------------------------------------------------------------------------
# review outcome
# ---------------------------------------------------------------------------


@storage.mutation
def cmd_handoff_approve(args):
    handoff_id = args.handoff_id
    reviewer = args.by
    note = args.note or ""

    handoff_state, room_state = _load_handoff_with_room(handoff_id)
    _enforce_review_authority(handoff_state, reviewer, "approve")
    _execution_policy(handoff_state)
    _preflight_handoff_room(handoff_state)

    status = handoff_state.get("handoff", {}).get("status", "")
    if status != "completed":
        print(
            f"Error: Handoff '{handoff_id}' is in '{status}' state. "
            f"Only 'completed' handoffs can be reviewed.",
            file=sys.stderr,
        )
        sys.exit(1)

    # Check if already reviewed
    existing_review = handoff_state.get("review", {})
    if existing_review.get("outcome"):
        print(
            f"Error: Handoff '{handoff_id}' already has review outcome: '{existing_review['outcome']}'.",
            file=sys.stderr,
        )
        sys.exit(1)

    from .hierarchy import require_team_approval

    try:
        hierarchical_review = require_team_approval(handoff_state, reviewer)
    except ValueError as exc:
        _reject(str(exc))
    _check_contract_evidence(handoff_state, room_state)
    if (handoff_state.get("execution") or {}).get("cto"):
        from .cto_runtime import require_verified

        try:
            require_verified(handoff_state, room_state)
        except ValueError as exc:
            _reject(str(exc))

    # ---------------------------------------------------------------------------
    # delegate_required role-enforcement gate (V1)
    # Only runs for execution.mode == "delegate_required". Non-delegate handoffs
    # are completely unaffected.
    # ---------------------------------------------------------------------------
    execution = handoff_state.get("execution") or {}
    if isinstance(execution, dict) and execution.get("mode") == "delegate_required":
        # Role is registry data, not a privileged peer name.
        assignee = handoff_state.get("handoff", {}).get("to")
        if _load_peer(assignee).get("type") == "reviewer":
            print(
                "Error: Cannot approve — missing: assignee — a reviewer peer cannot own "
                "delegate_required implementation work",
                file=sys.stderr,
            )
            sys.exit(1)

        # A separately named reviewer cannot bypass the same separation.
        completer = handoff_state.get("resolution", {}).get("completed_by")
        if _load_peer(completer).get("type") == "reviewer":
            print(
                "Error: Cannot approve — missing: completer — a reviewer peer cannot complete "
                "delegate_required implementation work",
                file=sys.stderr,
            )
            sys.exit(1)

        # 3) assignee peer must have 'team-lead' capability
        if not os.path.isfile(storage.PEER_REGISTRY_PATH):
            print(
                "Error: Cannot approve — missing: peer registry — peer_registry.yaml not found",
                file=sys.stderr,
            )
            sys.exit(1)
        peer_reg = storage.read_state(storage.PEER_REGISTRY_PATH)
        peers = peer_reg.get("peers") or []
        assignee_peer = next(
            (p for p in peers if isinstance(p, dict) and p.get("id") == assignee), None
        )
        if not assignee_peer:
            print(
                f"Error: Cannot approve — missing: assignee peer — '{assignee}' not found in peer_registry.yaml",
                file=sys.stderr,
            )
            sys.exit(1)
        capabilities = assignee_peer.get("capabilities") or []
        if "team-lead" not in capabilities:
            print(
                f"Error: Cannot approve — missing: team-lead capability — assignee '{assignee}' "
                f"lacks 'team-lead' in peer_registry capabilities (has: {capabilities})",
                file=sys.stderr,
            )
            sys.exit(1)

        # 4) execution.child_handoffs must have >= 1 completed entry
        children = execution.get("child_handoffs") or []
        completed_children = [
            c for c in children if isinstance(c, dict) and c.get("status") == "completed"
        ]
        if not completed_children:
            print(
                "Error: Cannot approve — missing: completed child ledger — "
                "execution.child_handoffs has 0 completed entries "
                "(worker evidence required for delegate_required)",
                file=sys.stderr,
            )
            sys.exit(1)

        # 4b) Each completed child must have non-empty owned_files AND non-empty evidence (F1)
        for child in completed_children:
            cid = child.get("id") or "(no id)"
            owned_files = child.get("owned_files") or []
            evidence = child.get("evidence") or ""
            if not isinstance(owned_files, list) or len(owned_files) == 0:
                print(
                    f"Error: Cannot approve — missing: completed child evidence — "
                    f"child '{cid}' has empty owned_files",
                    file=sys.stderr,
                )
                sys.exit(1)
            # F3: each entry must be a non-empty string (strict — any invalid entry fails-closed)
            for idx, entry in enumerate(owned_files):
                if not isinstance(entry, str) or not entry.strip():
                    print(
                        f"Error: Cannot approve — missing: completed child evidence — "
                        f"child '{cid}' owned_files entry [{idx}] is invalid: {entry!r} "
                        f"(must be non-empty string)",
                        file=sys.stderr,
                    )
                    sys.exit(1)
            if not isinstance(evidence, str) or not evidence.strip():
                print(
                    f"Error: Cannot approve — missing: completed child evidence — "
                    f"child '{cid}' has blank evidence",
                    file=sys.stderr,
                )
                sys.exit(1)

        # 5) Adversarial review artifact
        # Hierarchical approval consumes the real independent overall receipt.
        # Standalone delegated work retains its existing adversarial artifact gate.
        artifact = hierarchical_review or _find_valid_adversarial_review(handoff_id, handoff_state)
        if not artifact:
            reviews_dir = os.path.join(storage.RUNTIME_DIR, "adversarial-reviews", handoff_id)
            print(
                "Error: Cannot approve — missing: adversarial review — "
                f"no markdown under {reviews_dir}/ meets every condition: handoff_id matches, "
                "verdict is ship-as-is, review_target_completed_at equals completed_at, "
                "review_target_evidence_revision equals resolution.evidence_revision, "
                "the reviewer is a registered peer other than the assignee and completer, "
                "and the file was modified after completion",
                file=sys.stderr,
            )
            sys.exit(1)

    now = storage.now_iso()
    handoff_state["review"] = {
        "outcome": "approved",
        "reviewed_by": reviewer,
        "reviewed_at": now,
        "note": note,
    }
    storage.write_state(storage.handoff_path(handoff_id), handoff_state)

    # Update room
    room_id = handoff_state["handoff"]["room_id"]
    extra = f"Review: approved"
    if note:
        extra += f" | Note: {note}"
    _log_transition(room_id, handoff_id, reviewer, "approved", extra, now)

    print(f"Handoff '{handoff_id}' approved by '{reviewer}'.")
    if note:
        print(f"  note: {note}")

    # Wiki suggestion (best-effort, after approve output)
    from .wiki_suggest import _try_wiki_suggest_auto

    storage.after_commit(
        lambda: _try_wiki_suggest_auto(handoff_id, handoff_state, room_state, "approve")
    )


@storage.mutation
def cmd_handoff_request_changes(args):
    handoff_id = args.handoff_id
    reviewer = args.by
    note = args.note
    must_address = args.must_address  # list, required + action=append

    handoff_state, room_state = _load_handoff_with_room(handoff_id)
    _enforce_review_authority(handoff_state, reviewer, "request changes")
    _preflight_handoff_room(handoff_state)
    if (
        not isinstance(must_address, list)
        or not must_address
        or any(not isinstance(item, str) or not item.strip() for item in must_address)
    ):
        _reject("request-changes requires non-empty must-address items")

    status = handoff_state.get("handoff", {}).get("status", "")
    if status != "completed":
        print(
            f"Error: Handoff '{handoff_id}' is in '{status}' state. "
            f"Only 'completed' handoffs can be reviewed.",
            file=sys.stderr,
        )
        sys.exit(1)

    # Check if already reviewed
    existing_review = handoff_state.get("review", {})
    if existing_review.get("outcome"):
        print(
            f"Error: Handoff '{handoff_id}' already has review outcome: '{existing_review['outcome']}'.",
            file=sys.stderr,
        )
        sys.exit(1)

    now = storage.now_iso()
    handoff_state["review"] = {
        "outcome": "changes_requested",
        "reviewed_by": reviewer,
        "reviewed_at": now,
        "note": note,
        "must_address": must_address,
    }
    storage.write_state(storage.handoff_path(handoff_id), handoff_state)

    # Update room
    room_id = handoff_state["handoff"]["room_id"]
    extra = f"Review: changes_requested | Note: {note} | {len(must_address)} must-address item(s)"
    _log_transition(room_id, handoff_id, reviewer, "changes_requested", extra, now)

    print(f"Handoff '{handoff_id}' — changes requested by '{reviewer}'.")
    print(f"  note: {note}")
    print(f"  must-address items: {len(must_address)}")


# ---------------------------------------------------------------------------
# rework
# ---------------------------------------------------------------------------


@storage.mutation
def cmd_handoff_rework(args):
    source_id = args.handoff_id
    requester = args.by
    assignee = args.to  # may be None

    require_peer(requester)

    # Load and validate source handoff
    source_state, room_state = _load_handoff_with_room(source_id)
    source_h = source_state.get("handoff", {})
    source_task = source_state.get("task", {})
    source_review = source_state.get("review", {})
    from .hierarchy import require_control

    try:
        require_control(source_state)
    except ValueError as exc:
        _reject(str(exc))
    inherited_policy = _execution_policy(source_state)
    from . import fixed_check_conditions as fixed

    try:
        if fixed.FIELD not in source_task and "fixed_check_conditions_sha256" in source_state.get(
            "execution", {}
        ):
            raise ValueError(
                "Fixed-check seal without its declaration; preserve the original contract"
            )
        fixed.require_seal(
            source_task, source_state.get("execution", {}).get("fixed_check_conditions_sha256")
        )
    except ValueError as exc:
        _reject(str(exc))
    cto = inherited_policy.get("cto")
    if cto is not None:
        from .budget_policy import overall

        hierarchical = inherited_policy.get("hierarchy")
        root_policy = {}
        if hierarchical:
            from . import hierarchy as org

            root_policy = org._root(hierarchical["root"])[1]["policy"]
        if (
            not (hierarchical and overall(root_policy))
            and cto["rework_depth"] >= cto["limits"]["max_reworks"]
        ):
            _reject("CTO rework budget exhausted; user decision required")
        if source_state.get("rework_children"):
            _reject("CTO rework already exists; resume the recorded child")
        cto["rework_depth"] += 1
        cto.pop("runtime", None)
        cto.pop("verification", None)

    _preflight_handoff_room(source_state)

    # Must be completed
    if source_h.get("status") != "completed":
        print(
            f"Error: Handoff '{source_id}' is in '{source_h.get('status', '')}' state. "
            f"Rework requires 'completed' status.",
            file=sys.stderr,
        )
        sys.exit(1)

    # Must have changes_requested
    if source_review.get("outcome") != "changes_requested":
        outcome = source_review.get("outcome", "(no review)")
        print(
            f"Error: Handoff '{source_id}' has review outcome '{outcome}'. "
            f"Rework requires 'changes_requested'.",
            file=sys.stderr,
        )
        sys.exit(1)

    # Determine assignee
    if assignee:
        require_peer(assignee)
    else:
        assignee = source_h.get("to", "")
        if assignee:
            require_peer(assignee)
        else:
            print(f"Error: Cannot determine assignee for rework.", file=sys.stderr)
            sys.exit(1)

    # Generate new handoff id
    room_id = source_h.get("room_id")

    def candidate(counter):
        suffix = f"-rework-{counter}"
        return source_id[: 64 - len(suffix)].rstrip("-") + suffix

    rework_id = candidate(1)

    # Find unique id if rework already exists
    counter = 1
    while os.path.exists(storage.handoff_path(rework_id)):
        counter += 1
        rework_id = candidate(counter)

    validate_slug(rework_id, "generated rework_id")

    os.makedirs(storage.HANDOFFS_DIR, exist_ok=True)

    now = storage.now_iso()
    review_note = source_review.get("note", "")
    must_address = source_review.get("must_address") or []

    # Build rework task description
    original_desc = source_task.get("description", "")
    rework_desc = f"[Rework of {source_id}] {original_desc}"
    if review_note:
        rework_desc += f"\n\nReview feedback: {review_note}"

    source_kind = _get_handoff_kind(source_state)

    new_state = {
        "handoff": {
            "id": rework_id,
            "room_id": room_id,
            "program_id": source_h.get("program_id"),
            "from": "orchestrator",
            "to": assignee,
            "status": "open",
            "priority": source_h.get("priority", "medium"),
            "kind": source_kind,
            "rework_of": source_id,
        },
        "task": {
            "description": rework_desc,
            "scope": source_task.get("scope", ""),
            "constraints": source_task.get("constraints") or [],
            "acceptance_criteria": source_task.get("acceptance_criteria") or [],
            "report_back": source_task.get("report_back", ""),
            "non_goals": source_task.get("non_goals") or [],
            "invariants": source_task.get("invariants") or [],
            "failure_examples": source_task.get("failure_examples") or [],
            "validation": source_task.get("validation") or [],
        },
        "rework": {
            "review_note": review_note,
            "must_address": must_address,
        },
        "execution": {**inherited_policy, "child_handoffs": []},
        "timestamps": {
            "created_at": now,
            "claimed_at": None,
            "completed_at": None,
        },
    }

    if fixed.FIELD in source_task:
        new_state["task"][fixed.FIELD] = copy.deepcopy(source_task[fixed.FIELD])
    storage.write_state(storage.handoff_path(rework_id), new_state)
    if cto is not None or source_state.get("execution", {}).get("hierarchy"):
        source_state["rework_children"] = [rework_id]
        storage.write_state(storage.handoff_path(source_id), source_state)

    # Room log
    log_entry = (
        f"\n## {now} — {requester}\n"
        f"- Rework handoff `{rework_id}` created from `{source_id}`\n"
        f"- Assigned to: {assignee}\n"
        f"- Reason: changes_requested by {source_review.get('reviewed_by', 'unknown')}\n"
        f"- Must-address items: {len(must_address)}\n"
    )
    storage.append_log(storage.room_log_path(room_id), log_entry)
    storage.update_state(storage.room_state_path(room_id), {"room.updated_at": now})

    print(f"Rework handoff '{rework_id}' created.")
    print(f"  source:   {source_id}")
    print(f"  room:     {room_id}")
    print(f"  to:       {assignee}")
    print(f"  priority: {source_h.get('priority', 'medium')}")

    # Wiki suggestion (best-effort, after rework output)
    # Use source handoff for wiki suggest, not the new rework handoff
    from .wiki_suggest import _try_wiki_suggest_auto

    storage.after_commit(
        lambda: _try_wiki_suggest_auto(source_id, source_state, room_state, "rework")
    )


# ---------------------------------------------------------------------------
# Transition helpers
# ---------------------------------------------------------------------------

_VALID_TRANSITIONS = {
    "open": {"claimed"},
    "claimed": {"blocked", "completed"},
    "blocked": set(),
    "completed": set(),
}


def _load_handoff(handoff_id: str) -> dict:
    require_handoff(handoff_id)
    return storage.read_state(storage.handoff_path(handoff_id))


def _assert_transition(current: str, target: str) -> None:
    allowed = _VALID_TRANSITIONS.get(current, set())
    if target not in allowed:
        print(
            f"Error: Cannot transition from '{current}' to '{target}'.",
            file=sys.stderr,
        )
        sys.exit(1)


def _assert_assignee(state: dict, peer_id: str, handoff_id: str) -> None:
    assignee = state.get("handoff", {}).get("to", "")
    if peer_id != assignee:
        print(
            f"Error: Peer '{peer_id}' is not the assignee of handoff '{handoff_id}'. "
            f"Current assignee: '{assignee}'.",
            file=sys.stderr,
        )
        sys.exit(1)


def _write_transition(handoff_id: str, state: dict, updates: dict) -> None:
    from .hierarchy import require_control

    try:
        require_control(state)
    except ValueError as exc:
        _reject(str(exc))

    """Merge updates into state and write atomically."""
    for dotkey, value in updates.items():
        parts = dotkey.split(".", 1)
        section, key = parts[0], parts[1] if len(parts) == 2 else None
        if key is None:
            state[section] = value
        else:
            if section not in state:
                state[section] = {}
            state[section][key] = value
    storage.write_state(storage.handoff_path(handoff_id), state)


def _log_transition(
    room_id: str, handoff_id: str, peer_id: str, action: str, extra: str, now: str
) -> None:
    entry = f"\n## {now} — {peer_id}\n- Handoff `{handoff_id}` {action} by {peer_id}\n"
    if extra:
        entry += f"- {extra}\n"
    storage.append_log(storage.room_log_path(room_id), entry)
    storage.update_state(storage.room_state_path(room_id), {"room.updated_at": now})


# ---------------------------------------------------------------------------
# claim
# ---------------------------------------------------------------------------


@storage.mutation
def cmd_handoff_claim(args):
    handoff_id = args.handoff_id
    peer_id = args.by

    require_peer(peer_id)
    state = _load_handoff(handoff_id)
    current = state.get("handoff", {}).get("status", "")
    _assert_transition(current, "claimed")
    _assert_assignee(state, peer_id, handoff_id)
    _preflight_handoff_room(state)

    now = storage.now_iso()
    _write_transition(
        handoff_id,
        state,
        {
            "handoff.status": "claimed",
            "handoff.to": peer_id,
            "timestamps.claimed_at": now,
        },
    )

    room_id = state["handoff"]["room_id"]
    _log_transition(room_id, handoff_id, peer_id, "claimed", "", now)

    if not getattr(args, "quiet", False):
        print(f"Handoff '{handoff_id}' claimed by '{peer_id}'.")


# ---------------------------------------------------------------------------
# block
# ---------------------------------------------------------------------------


@storage.mutation
def cmd_handoff_block(args):
    handoff_id = args.handoff_id
    peer_id = args.by
    reason = args.reason

    require_peer(peer_id)
    state = _load_handoff(handoff_id)
    current = state.get("handoff", {}).get("status", "")
    _assert_transition(current, "blocked")
    _assert_assignee(state, peer_id, handoff_id)
    _preflight_handoff_room(state)

    now = storage.now_iso()
    _write_transition(
        handoff_id,
        state,
        {
            "handoff.status": "blocked",
            "timestamps.blocked_at": now,
            "resolution.blocked_by": peer_id,
            "resolution.blocked_reason": reason,
        },
    )

    room_id = state["handoff"]["room_id"]
    _log_transition(room_id, handoff_id, peer_id, "blocked", f"Reason: {reason}", now)

    print(f"Handoff '{handoff_id}' blocked by '{peer_id}'.")
    print(f"  reason: {reason}")


# ---------------------------------------------------------------------------
# complete
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# adversarial review helpers + add-adversarial-review
# ---------------------------------------------------------------------------

_ADVERSARIAL_REVIEW_REQUIRED_FIELDS = (
    "handoff_id",
    "reviewer",
    "review_target_completed_at",
    "verdict",
    "findings_count",
)


def _parse_frontmatter(path):
    """Read markdown file, extract YAML frontmatter between --- markers.
    Returns dict or None on parse failure / missing frontmatter."""
    try:
        with open(path, "r") as f:
            text = f.read()
    except OSError:
        return None
    if not text.startswith("---\n"):
        return None
    end = text.find("\n---\n", 4)
    if end < 0:
        # also accept "---\n" at end of file with no body
        end = text.find("\n---", 4)
        if end < 0:
            return None
    fm_text = text[4:end]
    try:
        fm = yaml.safe_load(fm_text)
    except yaml.YAMLError:
        return None
    if not isinstance(fm, dict):
        return None
    for key in _ADVERSARIAL_REVIEW_REQUIRED_FIELDS:
        if key not in fm:
            return None
    return fm


def _load_known_peer_ids() -> set:
    """Load peer ids from peer_registry. Returns empty set on missing/malformed (fail-closed)."""
    try:
        if not os.path.isfile(storage.PEER_REGISTRY_PATH):
            return set()
        reg = storage.read_state(storage.PEER_REGISTRY_PATH)
        peers = reg.get("peers") or []
        return {p["id"] for p in peers if isinstance(p, dict) and "id" in p}
    except Exception:
        return set()


def _utc_iso_to_epoch(s):
    """Parse 'YYYY-MM-DDTHH:MM:SSZ' as UTC and return Unix epoch float.
    Returns None on parse failure (caller treats as fail-closed)."""
    if not isinstance(s, str) or not s:
        return None
    try:
        from datetime import datetime, timezone

        if s.endswith("Z"):
            dt = datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        else:
            return None  # Require explicit UTC marker
        return dt.timestamp()
    except (ValueError, TypeError):
        return None


def _find_valid_adversarial_review(handoff_id, handoff_state):
    """Return path of the first artifact satisfying all conditions, or None.

    Hardened against:
    - F2b: reviewer must exist in peer_registry
    - F2 (rework-2): artifact mtime must be strictly > completed_at epoch (UTC)
    - F3 (rework-1): symlinked per-handoff dir or symlinked .md files are rejected;
           realpath containment under the adversarial-reviews root is enforced.
    - rework-4 boundary symmetry: symlinked 'adversarial-reviews' itself rejected
           (matches writer's O_NOFOLLOW openat at this component). Above-runtime
           symlinks remain allowed (RUNTIME_DIR or its ancestors may be symlinks).
    """
    adv_reviews_root = os.path.join(storage.RUNTIME_DIR, "adversarial-reviews")

    # rework-4: refuse symlinked adversarial-reviews root, matching writer's
    # O_NOFOLLOW openat. Realpath alone silently followed this symlink letting
    # outside-repo artifacts pass approve. Above-runtime symlinks (RUNTIME_DIR
    # or its ancestors) remain allowed — we only reject symlink AT this child.
    if os.path.islink(adv_reviews_root):
        return None
    if not os.path.isdir(adv_reviews_root):
        return None

    base = os.path.join(adv_reviews_root, handoff_id)

    # F3: refuse symlinked per-handoff dir
    if os.path.islink(base):
        return None
    if not os.path.isdir(base):
        return None

    # rework-1 F3: realpath containment as defense-in-depth (catches .. traversal
    # via filename and any TOCTOU swap that escapes between islink and listdir)
    expected_base_real = os.path.realpath(base)
    expected_root_real = os.path.realpath(adv_reviews_root)
    # The per-handoff dir's realpath must be directly under the reviews root
    if not expected_base_real.startswith(expected_root_real + os.sep):
        return None

    expected_completed_at = handoff_state.get("timestamps", {}).get("completed_at")
    expected_revision = handoff_state.get("resolution", {}).get("evidence_revision", 0)
    if type(expected_revision) is not int or expected_revision < 0:
        return None
    assignee = handoff_state.get("handoff", {}).get("to")
    completer = handoff_state.get("resolution", {}).get("completed_by")
    if not expected_completed_at:
        return None

    # F2b: load known peer ids once
    known_peer_ids = _load_known_peer_ids()

    for fname in sorted(os.listdir(base)):
        if not fname.endswith(".md"):
            continue
        path = os.path.join(base, fname)

        # F3: refuse symlinked .md files
        if os.path.islink(path):
            continue
        if not os.path.isfile(path):
            continue

        # F3: realpath containment — file must resolve under expected_base_real
        real_path = os.path.realpath(path)
        if not real_path.startswith(expected_base_real + os.sep):
            continue

        fm = _parse_frontmatter(path)
        if not fm:
            continue
        # 5 strict conditions
        if fm.get("handoff_id") != handoff_id:
            continue
        if fm.get("verdict") != "ship-as-is":
            continue
        if fm.get("review_target_completed_at") != expected_completed_at:
            continue
        revision = fm.get("review_target_evidence_revision", 0)
        if type(revision) is not int or revision != expected_revision:
            continue
        reviewer = fm.get("reviewer")
        if not reviewer or reviewer == assignee or reviewer == completer:
            continue
        # F2b: reviewer must exist in peer_registry
        if reviewer not in known_peer_ids:
            continue
        # F2 (new): artifact mtime must be strictly > completed_at epoch (UTC)
        completed_at_epoch = _utc_iso_to_epoch(expected_completed_at)
        if completed_at_epoch is None:
            continue  # malformed completed_at → fail-closed, skip artifact
        try:
            mtime = os.stat(real_path).st_mtime
        except OSError:
            continue
        if not (mtime > completed_at_epoch):  # strict >
            continue
        # path is already under base by construction
        return path
    return None


def _open_or_create_dir_nofollow(parent_fd: int, name: str) -> int:
    """openat(parent_fd, name, O_DIRECTORY|O_NOFOLLOW).  If ENOENT, mkdirat then retry.

    O_NOFOLLOW makes openat fail with ELOOP (raised as OSError) if ``name`` is
    a symlink.  This is atomic at the syscall level — no TOCTOU window.
    Raises OSError (including ELOOP) on any symlink or filesystem failure.
    """
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        return os.open(name, flags, dir_fd=parent_fd)
    except FileNotFoundError:
        os.mkdir(name, dir_fd=parent_fd)
        return os.open(name, flags, dir_fd=parent_fd)
    # ELOOP / other OSError from O_NOFOLLOW propagates — caller refuses.


def _write_adversarial_review_atomic(
    handoff_id: str,
    timestamp: str,
    md_text: str,
    max_attempts: int = 10000,
) -> str:
    """Atomically create+publish an adversarial review markdown.

    Publication-state-safe (rework-3): writes to a non-.md temp file in the
    per-handoff dir, fsyncs, then atomically publishes to the final .md path
    via os.link (fails atomically if final exists). Cleans up temp in all
    paths. Reader's endswith('.md') filter ignores temp files even if the
    helper crashes mid-write.

    Preserves rework-2 invariants:
      - dirfd descent from RUNTIME_DIR with O_NOFOLLOW per child
      - above-runtime symlinks succeed (no O_NOFOLLOW on RUNTIME_DIR)
      - F4 atomic collision retry: if final <ts>.md already exists,
        retry with <ts>-1.md, <ts>-2.md, ...
      - lstat ELOOP-vs-EEXIST distinguish on Linux O_NOFOLLOW preexisting symlink

    Returns the absolute path of the written file.
    Raises OSError on any filesystem failure or refused symlink.
    """
    import errno

    # Open RUNTIME_DIR WITHOUT O_NOFOLLOW (above-runtime symlinks must succeed).
    runtime_fd = os.open(storage.RUNTIME_DIR, os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        adv_fd = _open_or_create_dir_nofollow(runtime_fd, "adversarial-reviews")
    finally:
        os.close(runtime_fd)
    try:
        new_fd = _open_or_create_dir_nofollow(adv_fd, handoff_id)
    finally:
        os.close(adv_fd)
    fd = new_fd

    pid = os.getpid()
    try:
        for attempt in range(max_attempts):
            final_name = f"{timestamp}.md" if attempt == 0 else f"{timestamp}-{attempt}.md"

            # Acquire a unique temp name. Name MUST NOT end in '.md' so
            # reader's endswith('.md') filter skips it on partial-write
            # crashes. Pattern: .<ts>.md.tmp.<pid>.<temp_counter>
            temp_counter = 0
            temp_name = None
            temp_fd = None
            while temp_counter < 1000:
                candidate = f".{timestamp}.md.tmp.{pid}.{temp_counter}"
                try:
                    temp_fd = os.open(
                        candidate,
                        os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC,
                        0o600,
                        dir_fd=fd,
                    )
                    temp_name = candidate
                    break
                except FileExistsError:
                    # Distinguish ELOOP-as-EEXIST (temp path is symlink) from
                    # real collision. Symlinks at this path are an attack — refuse.
                    try:
                        st = os.lstat(candidate, dir_fd=fd)
                        if stat.S_ISLNK(st.st_mode):
                            raise OSError(
                                f"adversarial-review temp path "
                                f"'{candidate}' is a symlink — refusing write"
                            )
                    except OSError:
                        raise
                    temp_counter += 1
            if temp_fd is None or temp_name is None:
                raise OSError(
                    f"could not reserve adversarial-review temp file under "
                    f"handoff '{handoff_id}' after 1000 temp_counter attempts"
                )

            # Write content to temp + fsync. On ANY error, unlink temp + raise.
            published = False
            try:
                try:
                    data = md_text.encode("utf-8")
                    while data:
                        written = os.write(temp_fd, data)
                        if written <= 0:
                            raise OSError(
                                "os.write returned non-positive on adversarial-review temp"
                            )
                        data = data[written:]
                    os.fsync(temp_fd)
                finally:
                    os.close(temp_fd)
                    temp_fd = None

                # Atomic publish: os.link(temp, final). Fails with EEXIST
                # atomically if final exists. follow_symlinks=False prevents
                # following any newly-planted symlink at the final name.
                try:
                    os.link(
                        temp_name,
                        final_name,
                        src_dir_fd=fd,
                        dst_dir_fd=fd,
                        follow_symlinks=False,
                    )
                    published = True
                except FileExistsError:
                    # Final collision: check if it's a symlink (refuse) or real file (retry)
                    try:
                        st = os.lstat(final_name, dir_fd=fd)
                        if stat.S_ISLNK(st.st_mode):
                            raise OSError(
                                f"adversarial-review path '{final_name}' is a symlink — refusing write"
                            )
                    except OSError:
                        raise
                    # Real collision: try next outer iteration with -N suffix
                # Other OSError on link → propagate via outer except below
            finally:
                # Always unlink temp (whether published or not).
                # Failure to unlink is best-effort.
                if temp_fd is not None:
                    try:
                        os.close(temp_fd)
                    except OSError:
                        pass
                try:
                    os.unlink(temp_name, dir_fd=fd)
                except OSError:
                    pass

            if published:
                # Best-effort directory fsync for durability.
                try:
                    os.fsync(fd)
                except OSError:
                    pass
                return os.path.join(
                    storage.RUNTIME_DIR,
                    "adversarial-reviews",
                    handoff_id,
                    final_name,
                )
            # else: collision on final, retry next attempt with -N suffix

        raise OSError(
            f"could not publish unique adversarial-review filename for "
            f"handoff '{handoff_id}' after {max_attempts} attempts"
        )
    finally:
        os.close(fd)


@storage.mutation
def cmd_handoff_add_adversarial_review(args):
    """Write an adversarial review markdown artifact under
    <state-root>/runtime/adversarial-reviews/<handoff-id>/<UTC-iso-ts>.md
    with strict frontmatter copying handoff timestamps.completed_at."""
    handoff_id = args.handoff_id
    reviewer = args.reviewer
    verdict = args.verdict
    findings_count = args.findings_count
    body_file = args.body_file

    # Validate handoff exists; load to copy completed_at
    require_handoff(handoff_id)
    handoff_state = storage.read_state(storage.handoff_path(handoff_id))
    completed_at = handoff_state.get("timestamps", {}).get("completed_at")
    evidence_revision = handoff_state.get("resolution", {}).get("evidence_revision", 0)
    if type(evidence_revision) is not int or evidence_revision < 0:
        _reject("invalid evidence revision")
    if not completed_at:
        print(
            f"Error: handoff '{handoff_id}' has no timestamps.completed_at — "
            f"cannot write adversarial review until handoff is completed.",
            file=sys.stderr,
        )
        sys.exit(1)

    # F2a: validate reviewer exists in peer_registry
    require_peer(reviewer)

    # Validate body file exists
    if not os.path.isfile(body_file):
        print(f"Error: body file not found: {body_file!r}", file=sys.stderr)
        sys.exit(1)
    try:
        with open(body_file, "r") as f:
            body = f.read()
    except OSError as exc:
        print(f"Error: cannot read body file: {exc}", file=sys.stderr)
        sys.exit(1)

    # Validate findings_count int
    try:
        findings_count_int = int(findings_count)
    except (TypeError, ValueError):
        print(
            f"Error: --findings-count must be a non-negative integer, got {findings_count!r}",
            file=sys.stderr,
        )
        sys.exit(1)
    if findings_count_int < 0:
        print(
            f"Error: --findings-count must be non-negative, got {findings_count_int}",
            file=sys.stderr,
        )
        sys.exit(1)

    # Compose markdown
    timestamp = storage.now_iso()  # UTC iso second-precision
    fm = {
        "handoff_id": handoff_id,
        "reviewer": reviewer,
        "review_target_completed_at": completed_at,
        "review_target_evidence_revision": evidence_revision,
        "verdict": verdict,
        "findings_count": findings_count_int,
    }
    fm_yaml = yaml.safe_dump(fm, default_flow_style=False, sort_keys=True, allow_unicode=True)
    md_text = f"---\n{fm_yaml}---\n\n{body}"
    if not md_text.endswith("\n"):
        md_text += "\n"

    # Write under .orchestrator/runtime/adversarial-reviews/<handoff-id>/
    # F1+F4: dirfd-based atomic writer with O_NOFOLLOW on all internal dirs
    try:
        target_path = _write_adversarial_review_atomic(handoff_id, timestamp, md_text)
    except (OSError, ValueError) as exc:
        print(f"Error: cannot write adversarial review: {exc}", file=sys.stderr)
        sys.exit(1)

    print(f"Adversarial review written: {target_path}")
    print(f"  handoff_id: {handoff_id}")
    print(f"  reviewer: {reviewer}")
    print(f"  verdict: {verdict}")
    print(f"  review_target_completed_at: {completed_at}")
    print(f"  findings_count: {findings_count_int}")


# ---------------------------------------------------------------------------
# add-subtask
# ---------------------------------------------------------------------------

VALID_SUBTASK_STATUSES = ("completed", "failed", "escalated")


@storage.mutation
def cmd_handoff_add_subtask(args):
    """Append a child sub-handoff entry to a parent's execution.child_handoffs.

    Validates parent exists, parent is not in a terminal state
    (completed/blocked/approved), and that --id is slug-safe. For status=
    'completed' children, owned_files (>=1) and non-empty evidence are required
    so that the delegation gate later sees well-formed entries.
    """
    parent_id = args.handoff_id
    sub_id = args.id
    model_target = args.model_target
    owned_files = list(args.owned_files or [])
    status = args.status
    evidence = args.evidence or ""
    parent_criterion = getattr(args, "parent_criterion", None) or ""

    require_handoff(parent_id)

    if not is_slug_safe(sub_id):
        print(
            f"Error: --id '{sub_id}' is invalid. "
            f"Use lowercase letters, digits, and hyphens (1-64 chars, no leading/trailing hyphen).",
            file=sys.stderr,
        )
        sys.exit(1)

    if status not in VALID_SUBTASK_STATUSES:
        print(
            f"Error: --status '{status}' is invalid. "
            f"Valid values: {', '.join(VALID_SUBTASK_STATUSES)}.",
            file=sys.stderr,
        )
        sys.exit(1)

    if status == "completed":
        if not owned_files:
            print(
                f"Error: child status='completed' requires at least one --owned-file entry.",
                file=sys.stderr,
            )
            sys.exit(1)
        if not evidence.strip():
            print(
                f"Error: child status='completed' requires non-empty --evidence text.",
                file=sys.stderr,
            )
            sys.exit(1)

    path = storage.handoff_path(parent_id)
    state = storage.read_state(path)
    if not isinstance(state, dict) or "handoff" not in state:
        print(f"Error: handoff '{parent_id}' is malformed.", file=sys.stderr)
        sys.exit(1)
    _execution_policy(state)
    from .hierarchy import require_control

    try:
        require_control(state)
    except ValueError as exc:
        _reject(str(exc))

    parent_status = state.get("handoff", {}).get("status", "")
    if parent_status in ("completed", "blocked"):
        print(
            f"Error: Cannot add subtask to handoff '{parent_id}' — parent status is "
            f"'{parent_status}' (terminal). Subtasks must be recorded before completion.",
            file=sys.stderr,
        )
        sys.exit(1)

    review_outcome = (state.get("review") or {}).get("outcome")
    if review_outcome == "approved":
        print(
            f"Error: Cannot add subtask to handoff '{parent_id}' — review outcome is "
            f"'approved'. Subtasks cannot be recorded after approval.",
            file=sys.stderr,
        )
        sys.exit(1)

    entry = {
        "id": sub_id,
        "model_target": model_target,
        "owned_files": list(owned_files),
        "status": status,
        "evidence": evidence,
    }
    if parent_criterion:
        entry["parent_criterion"] = parent_criterion

    execution = state.get("execution")
    if not isinstance(execution, dict):
        execution = {"mode": "delegate_optional", "child_handoffs": []}
    children = execution.get("child_handoffs")
    if not isinstance(children, list):
        children = []
    children.append(entry)
    execution["child_handoffs"] = children
    if "mode" not in execution:
        execution["mode"] = "delegate_optional"
    state["execution"] = execution

    storage.write_state(path, state)

    print(f"Subtask '{sub_id}' added to handoff '{parent_id}'.")
    print(f"  model_target: {model_target}")
    print(f"  owned_files:  {len(owned_files)}")
    print(f"  status:       {status}")
    if parent_criterion:
        print(f"  parent_criterion: {parent_criterion}")


@storage.mutation
def cmd_handoff_complete(args):
    handoff_id = args.handoff_id
    peer_id = args.by
    summary = args.summary
    files = args.files or []
    verifications = args.verifications or []
    risks = args.risks or []

    require_peer(peer_id)
    state = _load_handoff(handoff_id)
    current = state.get("handoff", {}).get("status", "")
    _assert_transition(current, "completed")
    _assert_assignee(state, peer_id, handoff_id)

    room_state = _preflight_handoff_room(state)
    snapshot = _contract_snapshot(state, room_state)
    groups = _parse_evidence_submission(args, snapshot)

    # Hard delegation gate: when execution.mode == 'delegate_required' the
    # parent must have at least one completed child_handoff with owned_files
    # and non-empty evidence. The check runs before any state mutation so a
    # gate violation never leaves a partial write on disk. For other modes
    # (direct, delegate_optional, absent/legacy) the gate is bypassed.
    _check_delegation_gate(state, handoff_id)

    now = storage.now_iso()

    # Set validation coverage before transition write
    if "resolution" not in state:
        state["resolution"] = {}
    _store_evidence(state["resolution"], groups, snapshot)
    state["resolution"]["evidence_revision"] = 1

    _write_transition(
        handoff_id,
        state,
        {
            "handoff.status": "completed",
            "timestamps.completed_at": now,
            "resolution.completed_by": peer_id,
            "resolution.summary": summary,
            "resolution.files_changed": files,
            "resolution.verification": verifications,
            "resolution.risks": risks,
        },
    )

    room_id = state["handoff"]["room_id"]
    extra_parts = [f"Summary: {summary}"]
    if files:
        extra_parts.append(f"{len(files)} file(s)")
    if verifications:
        extra_parts.append(f"{len(verifications)} verification(s)")
    if risks:
        extra_parts.append(f"{len(risks)} risk(s)")
    _log_transition(room_id, handoff_id, peer_id, "completed", " | ".join(extra_parts), now)

    if not getattr(args, "quiet", False):
        print(f"Handoff '{handoff_id}' completed by '{peer_id}'.")
        print(f"  summary: {summary}")
        if files:
            print(f"  files:   {len(files)}")
        if verifications:
            print(f"  checks:  {len(verifications)}")
        if risks:
            print(f"  risks:   {len(risks)}")


@storage.mutation
def cmd_handoff_supplement_evidence(args):
    """Correct pending completion evidence with an auditable previous version."""
    handoff_id, peer_id = args.handoff_id, args.by
    require_peer(peer_id)
    state, room_state = _load_handoff_with_room(handoff_id)
    _assert_assignee(state, peer_id, handoff_id)
    resolution = state.get("resolution") or {}
    if state["handoff"].get("status") != "completed" or resolution.get("completed_by") != peer_id:
        _reject("only the original completer can supplement a completed handoff")
    if (state.get("review") or {}).get("outcome"):
        _reject("reviewed handoffs are immutable; create a rework handoff")
    note = getattr(args, "note", None)
    if not isinstance(note, str) or not note.strip():
        _reject("evidence supplement requires a non-empty --note")
    _execution_policy(state)
    _preflight_handoff_room(state)
    snapshot = _contract_snapshot(state, room_state)
    submitted = _parse_evidence_submission(args, snapshot)
    stale = resolution.get("contract_snapshot") != snapshot or resolution.get(
        "contract_sha256"
    ) != _contract_digest(snapshot)
    refresh = getattr(args, "refresh_contract", False)
    if stale and not refresh:
        _reject(
            "contract changed or snapshot missing; use --refresh-contract and resubmit all coverage"
        )
    if refresh:
        _validate_coverage(submitted, snapshot)
        groups = submitted
    else:
        groups = _resolution_groups(resolution)
        _validate_coverage(groups, snapshot, require_all=False)
        for key, _, index_key, _, _ in _COVERAGE_GROUPS:
            replacements = {record[index_key] for record in submitted[key]}
            groups[key] = [
                record for record in groups[key] if record[index_key] not in replacements
            ]
            groups[key].extend(submitted[key])
    added_fields = {
        "files_changed": getattr(args, "files", None) or [],
        "verification": getattr(args, "verifications", None) or [],
        "risks": getattr(args, "risks", None) or [],
    }
    if not refresh and not any(submitted.values()) and not any(added_fields.values()):
        _reject("no evidence supplement supplied")
    previous = copy.deepcopy(
        {key: value for key, value in resolution.items() if key != "evidence_history"}
    )
    _store_evidence(resolution, groups, snapshot)
    for key, additions in added_fields.items():
        if any(not isinstance(value, str) or not value.strip() for value in additions):
            _reject(f"{key} entries must be non-empty text")
        resolution[key] = list(resolution.get(key) or []) + additions
    revision = resolution.get("evidence_revision", 0)
    if type(revision) is not int or revision < 0:
        _reject("invalid evidence revision")
    resolution["evidence_revision"] = revision + 1
    history = resolution.get("evidence_history") or []
    if not isinstance(history, list):
        _reject("evidence_history must be a list")
    now = storage.now_iso()
    history.append(
        {
            "at": now,
            "by": peer_id,
            "note": note.strip(),
            "action": "refresh_contract" if refresh else "supplement",
            "previous": previous,
        }
    )
    resolution["evidence_history"] = history
    state["resolution"] = resolution
    storage.write_state(storage.handoff_path(handoff_id), state)
    _log_transition(
        state["handoff"]["room_id"], handoff_id, peer_id, "evidence supplemented", note.strip(), now
    )
    print(f"Evidence supplemented for '{handoff_id}' at revision {revision + 1}.")
    print("Evidence is recorded for independent review; this does not establish correctness.")


@storage.mutation
def cmd_handoff_unblock(args):
    """Resume a blocked owner assignment without reopening reviewed history."""
    handoff_id, peer_id = args.handoff_id, args.by
    require_peer(peer_id)
    state = _load_handoff(handoff_id)
    _assert_assignee(state, peer_id, handoff_id)
    if state["handoff"].get("status") != "blocked" or (state.get("review") or {}).get("outcome"):
        _reject("only blocked, unreviewed handoffs can be unblocked")
    note = getattr(args, "note", None)
    if not isinstance(note, str) or not note.strip():
        _reject("unblock requires a non-empty --note")
    _preflight_handoff_room(state)
    now = storage.now_iso()
    resolution = state.setdefault("resolution", {})
    history = resolution.get("unblock_history") or []
    if not isinstance(history, list):
        _reject("unblock_history must be a list")
    history.append(
        {
            "at": now,
            "by": peer_id,
            "note": note.strip(),
            "blocked_at": state.get("timestamps", {}).get("blocked_at"),
            "blocked_reason": resolution.get("blocked_reason"),
        }
    )
    resolution["unblock_history"] = history
    _write_transition(
        handoff_id, state, {"handoff.status": "claimed", "timestamps.unblocked_at": now}
    )
    _log_transition(
        state["handoff"]["room_id"], handoff_id, peer_id, "unblocked", note.strip(), now
    )
    print(f"Handoff '{handoff_id}' unblocked by '{peer_id}'.")
