# Worker Lifecycle

## Implemented control loop (September 2026 hardening)

The execution-mode promotion and TTL policy later in this document describes
operator policy, not an automatic scheduler. The implemented reference runtime
is tmux plus a supervised worker process:

`reserved → starting → running → stopped/failed → explicit release`

- Sending a terminal command records `starting`, not successful startup.
- The launcher claims a per-attempt token, starts the process, and records its
  PID and startup acknowledgement. Duplicate/stale launch commands are refused.
- Worker exit records `stopped` or `failed` and retains the task binding.
  Finishing a handoff does not mean the interactive worker has exited.
- `session release` verifies process/runtime safety before clearing the task.
  A live AI process is never reused by sending shell commands into its input.
- Generic upsert cannot reset a managed attempt to idle or replace its binding;
  heartbeat updates remain possible. No background heartbeat daemon is implied.
- Startup failures retain a reason and attempt history. Recovery is explicit;
  unknown runtime state is not proof that a worker has stopped.
- Metadata changes are serialized under one state-root lock with a recoverable
  undo journal. No such journal can undo terminal commands already sent or an
  external worker's filesystem edits.

Run `python scripts/smoke_isolated_runtime.py --tmux /absolute/path/to/tmux`
for an opt-in real tmux test using a copied product, a separate socket and a
fake worker. It does not call a model API. Unit tests block unmocked direct
tmux/Claude/Codex subprocesses.

## Intended operator policy

The orchestrator should not treat every delegated task the same way. Some tasks are short-lived and should be handled by an ephemeral subagent. Others benefit from a persistent tmux-backed worker with deeper project context. This document defines the lifecycle rules for worker execution so the orchestrator can make that decision consistently.

The author's reference deployment (README, "Example setup") runs on an always-on host with Telegram as the operator channel, tmux as the runtime, and Claude Code as the worker. That setup is supported as the first real deployment. The lifecycle rules below describe worker execution policy without making that one transport/runtime/worker stack the core product identity.

---

## Execution Modes

### 1. Ephemeral subagent

Use an ephemeral subagent when the task is short, self-contained, and does not need to preserve deep context after completion.

Typical examples:
- one-shot scaffolding
- narrow research or fact gathering
- a single documentation task
- quick inspection of a repo or file tree

Default policy:
- create the subagent
- delegate one bounded task
- collect the result
- archive only a short summary, not the full working context

### 2. Warm worker

A warm worker is a task context that is likely to be reused soon but does not yet deserve a dedicated tmux session. This is a logical state, not necessarily a visible terminal session.

Promote work into a warm state when:
- the same room is reused 2 to 3 times, or
- follow-up work is likely within 30 to 60 minutes, or
- the task needs a little continuity but not a full long-running execution environment

Warm workers should still be cheap to discard.

### 3. Persistent tmux worker

Use a persistent tmux-backed worker when the task needs deep project context, repeated back-and-forth, or a long-running execution environment. This is the current reference runtime path.

Typical signals:
- project-specific CLAUDE.md and memory are important
- implementation, testing, and review will span multiple turns
- the task needs a stable cwd, branch, or worktree
- the worker will likely be revisited after the current turn

A persistent worker should be represented in the peer registry and tied to one or more rooms.

---

## Promotion Rules

Do not promote workers based on reuse count alone. Promotion should consider three signals together:
- reuse count
- idle TTL
- room status

Recommended decision rule:
- start with an ephemeral subagent by default
- if the task is reused 2 to 3 times or likely to resume soon, treat it as warm
- if the task needs deep project context or stable runtime state, promote it to a persistent tmux worker

This avoids over-allocating terminal sessions while still preserving context where it matters.

---

## Archive Rules

Archive a worker context when all of the following are true:
- idle TTL has expired
- there is no open handoff requiring active ownership
- the room is completed, blocked, or explicitly archived

Recommended TTLs:
- ephemeral subagent: archive immediately after result collection
- warm worker: archive after about 45 minutes of inactivity
- persistent tmux worker: archive after 2 to 12 hours of inactivity, depending on the task

Archive should preserve:
- room ID
- program ID
- cwd
- branch or worktree
- last active time
- summary of what was done
- unresolved questions
- restart instructions

Markdown can hold the human-readable summary, but authoritative worker metadata should live in structured state.

---

## Coordination Rules

### Orchestrator session responsibilities
- keep broad situational awareness
- decide whether a task should stay ephemeral or become persistent
- hand off work to the right worker
- collect results and report to the user

### Worker responsibilities
- own deep context for the assigned room or project
- produce evidence, not only claims
- update structured state and append concise logs
- report blockers early

### Communication style
- user-facing reports may use the operator's language
- peer-to-peer communication should optimize for compactness and precision
- English or a compact protocol format is preferred between sessions

---

## Future State Model

The following fields should eventually exist in authoritative worker state such as `peer_registry.yaml` or per-worker records:
- `id`
- `room_id`
- `program_id`
- `mode`
- `status`
- `cwd`
- `branch`
- `worktree`
- `reuse_count`
- `heartbeat_at`
- `lease_until`
- `last_active_at`
- `archive_summary`

Runtime session YAML already has fields for all of these except `program_id`,
`worktree` and `archive_summary`.

This document defines the lifecycle policy. The exact schema can evolve in later versions of the toolkit.

Runtime/session state lives under `<state-root>/runtime/sessions/`.
`session upsert` supports initial/manual records and managed-session heartbeat
updates; managed bindings and attempt states are owned by dispatch, launcher
callbacks and explicit release. Generic runtime adapter extraction remains future
work.
