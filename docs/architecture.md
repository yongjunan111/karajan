# Architecture

## Bird's-eye view

Karajan is an orchestration core for handing development work to an AI team. A CTO turns the user's goal into team contracts, team leads split them into small member tasks and review the results, and the CTO evaluates the combined result before accepting it. The core records this work as rooms and handoffs in YAML, requires evidence before approval, keeps review separate from execution, and links rejected work to its rework. Agents write the plans and judgments; the core validates and applies them, and workers run through one of three execution paths: a CLI subprocess, a tmux session or the single-team reference executor.

```mermaid
flowchart TB
    OP["Operator or host agent"] -->|"orchctl CLI"| CMD
    subgraph CORE["Core: orchctl + lib/"]
        CMD["orchctl commands"] --> RH["Rooms and handoffs"]
        RH --> GATE["Evidence and review gates"] --- STATE[("YAML state root")]
        RH --- STATE
    end
    subgraph ROLES["Roles: orchctl org / host"]
        CTO["CTO"] -->|"team contracts"| LEAD["Team leads"]
        LEAD -->|"member contracts"| MEM["Workers"]
    end
    subgraph EXEC["Execution paths"]
        CLI["General CLI worker<br/>Claude Code or Codex subprocess"]
        TMUX["tmux reference runtime<br/>interactive Claude Code"]
        D1["Single-team reference executor<br/>macOS, pinned Claude Code"]
    end
    RH -->|"contracts, scoped authority"| CTO
    CTO & LEAD -.->|"judgment turns"| AD["WorkerAdapter seam<br/>lib/cto_runtime.py"]
    MEM -->|"work"| AD
    AD --> CLI
    RH -->|"handoff dispatch"| TMUX
    D1 -.->|"sandboxes provider calls"| CLI
    D1 -.->|"drives orchctl host"| CMD
```

## Core concepts

### Rooms

A room is the durable workspace and public record of one task or goal: a directory `rooms/<room-id>/` in the state root with two files.

- `state.yaml` is the authoritative current state: identity and status, goal, the room contract (constraints and acceptance criteria, with a `contract_revision` that increases when they change), the memory fields set by `room memory` (request and current summaries, open questions, blocker, next action, execution directory), lifecycle phase and discovery notes.
- `log.md` is an append-only, human-readable activity log. The core appends to it and never reads it back as state.

`room show` derives its handoff summary by scanning handoff files; the summary is not stored. For a hierarchical goal the core creates a goal room `goal-<request-id>` (`host prepare` creates it before planning), whose `state.yaml` holds the organization (teams, policy, budgets, events), and, when the CTO's plan is applied, one team room per team that records its `parent_room`. Every public work event gets one ID and is stored in the goal room; team events are also appended to the team room's log, so the work can be traced from the goal room into each team and back. Events carry the actor, time, kind, handoff, references and a short public reason. Private model reasoning and raw CLI output are not copied into rooms.

### Handoffs

A handoff (`handoffs/<handoff-id>.yaml`) is one unit of delegated work: room, assignee (`to`), task contract (description, scope, constraints, acceptance criteria, validation steps, non-goals, invariants, failure examples), status, completion evidence and review outcome. Status moves `open → claimed → completed`, or `claimed → blocked`; `unblock` returns a blocked, unreviewed handoff to `claimed` and keeps the history. Only the assignee changes status. Review is a separate step on a completed handoff: a reviewer approves it, or requests changes with must-address items, after which `rework` creates a successor handoff. With `execution.mode: delegate_required`, completion also needs completed sub-task entries with owned files and evidence. For simple work, `orchctl task` runs one handoff through an adapter, and `task verify` lets the designated reviewer check the artifacts before approval.

### Roles and the hierarchy

`orchctl org` runs the CTO → team lead → worker structure on top of rooms and handoffs (commands and state call workers "members"). Actors come from an explicit policy (role, `judgment` or `small` tier, capabilities, availability, remaining minutes) and must also be registered peers: the CTO as a `reviewer`, leads and members as `worker`s, leads with the `team-lead` capability.

1. `org prepare` (CTO) creates the goal room, the team rooms and one team-lead handoff per team. Every goal criterion must be covered by a team and by an integration check.
2. `org allocation-review` (each lead) compares the allocation with the other teams; conflicts go back to the CTO (`org reallocate`). Delegation waits until every lead accepts the current version.
3. `org delegate` (lead) creates member handoffs whose owned files lie inside the team's files and do not overlap.
4. `org execute` runs a member through its adapter. `org review --accept|--reject` (lead) records internal acceptance or rejection based on an independent inspection of the actual artifacts; after a rejection the lead delegates a successor whose contract names the rejected task in `rework_of`.
5. `org submit` (lead) hands the team result to the CTO. `org evaluate` (CTO) runs the integration checks with the CTO's own inspection, then formally approves every team handoff or sends one team back (`--rework-team`, then `org rework-team`).

`org escalate` pauses the goal for a CTO or user decision; it continues only after an explicit recorded decision (for example `org resume` by the CTO), never automatically. `orchctl host` drives the same actions with models: `host prepare` takes a natural-language request, each `host step` asks one actor's adapter for one decision, and a CTO `lead-cycle` runs up to `max_lead_turns_per_cycle` lead turns (default 6, at most 8).

These mechanics are covered by offline tests with authored model outputs. Real-model runs have reached acceptance for a single-team development task on the single-team reference executor. Multi-team coordination and reassignment, real-model rework and question-resume are not verified yet.

## Codemap

| Path | Responsibility |
|---|---|
| `orchctl` | CLI entry point; maps subcommands (`init`, `doctor`, `room`, `handoff`, `peer`, `session`, `task`, `org`, `host`, ...) to handlers in `lib/`. |
| `lib/storage.py` | Resolves the state root; YAML read/write; contained writer for derived files. |
| `lib/state_transactions.py` | Root-scoped transactions: exclusive `fcntl` lock, undo journal, recovery after a crash. |
| `lib/rooms.py` | Room create, list and show; memory, contract and discovery updates. |
| `lib/handoffs.py` | Handoff lifecycle, evidence coverage, briefs, review authority, approve and request-changes, rework, sub-task ledger. |
| `lib/hierarchy.py` | `orchctl org`: goal and team rooms, delegation, member review, team submission, CTO evaluation, budgets, public events. |
| `lib/allocations.py`, `lib/inspections.py` | Versioned team allocation reviews and reallocation; inspection receipts bound to current versions. |
| `lib/host_protocol.py`, `lib/hierarchy_sequence.py` | `orchctl host`: one bounded model turn per call, validated and applied as an `org` action; checks that earlier turns and member runs ended cleanly before the next call. |
| `lib/cto.py`, `lib/cto_runtime.py` | `orchctl task` path; `WorkerAdapter` seam (`disabled`, `offline-fixture`, `cli`), at-most-once invocation, artifact verification. |
| `lib/cli_worker.py` | General CLI worker: one-shot Claude Code or Codex subprocess, result schema, check that child processes stopped. |
| `lib/cli_latest.py`, `lib/cli_pinned.py` | CLI version gates: equal to the official latest npm release, or the pinned Claude Code 2.1.302 binary with its checksum. |
| `lib/dispatch.py` | `handoff dispatch-plan` (read-only) and `handoff dispatch` (tmux), sharing one decision function. |
| `lib/sessions.py`, `lib/worker_launch.py` | Runtime session records, worker launch-attempt fencing and release; starts interactive Claude Code in a tmux pane. |
| `lib/checkpoints.py`, `lib/bootstrap.py` | Derived checkpoint and bootstrap packets for runtime sessions. |
| `lib/init.py`, `lib/doctor.py`, `lib/peers.py`, `lib/config.py`, `lib/validators.py` | `init` creates the state root layout; `doctor` checks core and, optionally, `tmux-claude` readiness; peer registry commands; `config.yaml` defaults; ID checks. |
| `executor/run.py` | Single-team reference executor entry point (`python -m executor.run`). |
| `executor/bridge/`, `executor/runtime/` | Hash-bound policy, session counters, sandboxed provider launch, hooks, input staging; per-call sandbox profile, owned process groups, output contracts, evidence capture. |
| `tests/` | pytest suite; a fixture fails any test that starts tmux, Claude Code or Codex without a mock. |

## Invariants

- **YAML is the record.** Room, handoff, peer registry and session YAML under the state root is authoritative. Logs, briefs, dispatch artifacts, checkpoints, bootstrap packets and reports are derived from it and never change it; the one recorded exception is the wiki-suggest hook, which may store its generated hints in the handoff after approve or rework. Derived files are written without following symlinks and only inside their base directory.
- **Atomic state changes.** State reads and writes go through `lib/storage.py`, which runs them in root-scoped transactions. A mutation command commits or rolls back as a whole, and an interrupted transaction is rolled back before the next read. Processes, tmux panes and a worker's file edits are not rolled back.
- **Completion is not approval.** A worker's `complete`, or an adapter's `success`, is a claim. Approval is a separate review outcome that only a `reviewer` peer can record, never on a handoff it is assigned to or completed. A handoff takes one review outcome, after which its evidence can no longer be changed.
- **Evidence gates.** Approval needs explicit evidence for every validation step, task and room acceptance criterion and rework must-address item, bound to a digest of the current contract. A changed contract makes earlier evidence stale. For adapter-run work, changed artifacts invalidate the earlier verification.
- **Rework is a new handoff.** It is linked to the rejected handoff and carries the must-address items; the reviewed original is not reopened.
- **Scoped hierarchy.** Handoffs created by `org` change only through `org` and `host` commands; direct lifecycle commands and tmux dispatch refuse them. Nobody evaluates their own work: the assigned lead reviews members, only the goal's CTO evaluates the goal, and team handoffs are formally approved only after the CTO accepts current integration evidence.
- **Agents propose, the core applies.** The model writes a host turn's `decision.json` outside the state root. The core checks its schema, the actor's scope, a context token and the real evidence before applying it, and never writes plans or judgments itself.
- **No automatic retry or fallback.** An adapter invocation is recorded before it starts and is never re-run; failed or uncertain attempts need an explicit decision (`host confirm-stopped` for an uncertain turn). There is no provider or model fallback. Dispatch counts are reserved and deadlines checked before each call; an exhausted budget stops further calls.
- **One dispatch decision.** `dispatch-plan` is read-only; `dispatch` uses the same decision function and outcomes (`fresh_session`, `reuse_existing_session`, `wait_for_existing_assignment`, `cannot_allocate`). A room blocker or an unparseable session file gives `cannot_allocate`. A fresh session is the default; reuse needs an idle, clean, lease-valid session of the same peer, not bound to another room or handoff, with a live, exact tmux pane, and takes a per-session `O_EXCL` lock before any state change.
- **Observations are not truth.** tmux and process state are observations; session YAML is the record, and dead bindings are skipped, never reused. The peer registry is a static capability directory, not live presence.

## Boundaries

- **Core** (`orchctl`, `lib/`) owns the durable records and decisions: rooms, handoffs, peer registry, session records, evidence and review gates, hierarchy authority and budgets, dispatch decisions, checkpoints and archives. It runs without tmux, Claude Code, Codex or a chat service; `orchctl doctor --core` checks only this part.
- **Runtime adapters** own execution. `task`, `org` and `host` work goes through `WorkerAdapter.execute(work_order, attempt_id)` (`disabled` by default, `offline-fixture`, `cli`); the tmux runtime owns sessions, pane targeting, shell hooks and worker launch. An adapter's result is untrusted until the core has checked the artifacts. The three execution paths:
  - **General CLI worker** (`lib/cli_worker.py`) runs Claude Code CLI or Codex CLI once per attempt as a subprocess, without tmux; `provider` defaults to `codex`. The adapter config needs `enabled: true` and an absolute `binary`, and the command (`task execute`, `org execute` or `host step`) needs `--allow-live`. By default (`cli_policy: official_latest`) the installed CLI must equal the official latest release; `cli_policy: pinned_readiness` selects the pinned Claude Code mode instead.
  - **tmux reference runtime** (`lib/dispatch.py`, `lib/sessions.py`, `lib/worker_launch.py`): `handoff dispatch` creates or reuses a tmux session, injects shell hooks, writes a bootstrap packet and, when `dispatch.auto_launch_worker` is on (the default), starts interactive Claude Code in the pane after the same latest-release check. It serves handoffs outside the `org` hierarchy.
  - **Single-team reference executor** (`executor/`): `python -m executor.run --policy … --request … --out …` runs the `d1-development-v1` profile (one team, one request type) with its own state root under `--out`. It drives a fixed sequence of `orchctl host` turns (plan, allocation review, delegate, execute, review, submit, evaluate, final report), each in a fresh process, and runs every provider call of the pinned Claude Code 2.1.302 binary (checked by SHA-256) under `/usr/bin/sandbox-exec`, so it works only on macOS. Acceptance also needs a hash-bound independent checker; see [executor.md](executor.md).
- **Transports** only carry messages. The repository contains no transport code; `orchctl` is the control surface. A chat bridge, such as the author's Telegram setup through an external bridge, lives outside the core and is optional. A transport should turn messages into `orchctl` operations and must not edit state or bypass review gates.
- **Not owned by the core:** model reasoning, tool use inside a worker, provider login and credentials, CLI installation and updates, and billing. Karajan does not log in, refresh credentials, or install or update a CLI. Budgets bound calls and time; the only money cap is Claude's `--max-budget-usd` in API billing mode.

### State root

```text
<state-root>/                       KARAJAN_STATE_ROOT, or <checkout>/.orchestrator/ when unset
  config.yaml                       tmux worker launch, dispatch and wiki-suggestion options
  peer_registry.yaml                peer identities, types and capabilities
  rooms/<room-id>/                  state.yaml (authoritative) and log.md (append-only)
  handoffs/<handoff-id>.yaml        delegated work, evidence, review outcome, rework lineage
  runtime/{sessions,host-sessions}/ runtime session records and host turn records
  runtime/...                       dispatch artifacts, checkpoints, bootstrap packets, CLI attempt logs, locks
  .karajan-transaction.lock/.json   transaction lock and undo journal
```

`orchctl init` creates the base layout; keep live state outside the product checkout. The resolved root is passed explicitly to child processes (tmux hooks, bootstrap, worker launch), and files that models own or write may not resolve into it. Core state writes use `fcntl` locks, so the core needs a Unix-like system; native Windows is not supported.

## Related documents

- [cto-harness.md](cto-harness.md): `task`, `org`, `host` and CLI worker settings.
- [quickstart.md](quickstart.md): rooms, handoffs and the tmux reference runtime.
- [executor.md](executor.md): the single-team reference executor and its run conditions.
- [worker-lifecycle.md](worker-lifecycle.md): tmux worker launch attempts and execution-mode policy.
- [기획서](기획서.md) and [요구사항 정의서](요구사항정의서.md) (Korean): product purpose, role responsibilities, requirements and verification status.
