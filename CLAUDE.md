# Karajan Agent Guide

## Required product reading

Read [AGENTS.md](AGENTS.md), [기획서](docs/기획서.md) and [요구사항 정의서](docs/요구사항정의서.md) before planning or changing Karajan. Explicit user instructions have precedence. The plan owns product purpose; [KJ-GATE-001](docs/요구사항정의서.md#project-first-acceptance) is the single authoritative project-wide workflow and first acceptance gate, with KJ-AC-001~008 evidence requirements. This guide and runtime documentation describe supporting boundaries. Do not claim cost/speed/quality superiority as project acceptance before the functioning full workflow and linked Rooms pass that gate. Rooms have always been mandatory; documenting requirements does not implement them. Reallocation must be accurate and clear about ownership, scope, interfaces and dependencies, resolve actual conflicts, and be independently confirmed by affected leads. Requesting again is a conditional mechanism only when problems remain, subject to separate operational limits; repetition counts are not goals or achievements, and unresolved scope cannot silently become accepted. Apply the [mandatory independent review standard](docs/요구사항정의서.md#mandatory-independent-review) on every applicable normal path, even without defects; accepting without rework still requires performed review and recorded evidence. Skipped review or rubber-stamp approval fails acceptance. Code/state remain the truth of what is actually implemented, not proof that the intended product is complete.

Karajan's intended organization is CTO → team leads with strong judgment → smaller execution workers. Team leads delegate, evaluate and require rework; CTO integrates multiple team results and may send work back to teams. Team rooms and the overall room form linked public work trajectories. A single-worker/provider adapter is a reusable execution component, not the complete product. Scoped hierarchical control now connects real member handoffs, internal lead evaluation, CTO integration/rework and linked room events through `orchctl org`. `orchctl host` sends scoped planning/judgment contracts through the existing WorkerAdapter; validated CTO outputs can invoke bounded lead cycles, which delegate to member adapters. Models author judgments; core validates/applies actions. Only authored mock outputs and provider subprocess mocks were exercised; live semantic quality remains unverified. Report requirement-specific evidence and gaps.

Do not collect private internal reasoning transcripts as room content. Record instructions, observed outcomes, artifacts, validation evidence, decisions and brief public reasons. Preserve the existing core/adapter boundary and historical documents.

Karajan is a task-control and review layer for delegating work to AI workers.

It turns ambiguous human requests into structured work orders, assigns them to
AI workers, requires evidence, and gates acceptance through independent review.

Karajan is not primarily a chat bot, a Telegram bot, a Claude Code wrapper, or a
tmux manager. Those can all be attached to it, but none of them define it.

## North Star

Karajan should make delegated AI work auditable, reviewable, and recoverable.

A human should be able to ask for work, hand it to an AI worker, inspect what was
assigned, verify what was done, require evidence, approve or reject the result,
and resume the work later without relying on chat history or worker claims.

## Primary User

Karajan is for an operator who delegates software or operations work to one or
more AI workers and needs durable control over assignment, evidence, review, and
rework.

The primary user is not someone looking for a general chatbot. The primary user
is someone supervising AI workers across long-running tasks.

## Product Thesis

Karajan is a task-control layer for AI worker platforms.

It should run standalone through CLI/YAML and integrate with larger agent
platforms as worker runtimes. In those integrations, Karajan owns the work
contract, evidence requirements, assignment state, and review loop; the worker
platform owns execution.

The durable product value is:

```text
ambiguous human request
  -> structured room
  -> structured handoff
  -> acceptance criteria
  -> validation steps
  -> dispatch plan
  -> worker execution
  -> completion evidence
  -> independent review
  -> approve or rework
  -> checkpoint/archive/audit trail
```

If a proposed change does not improve this loop, treat it with suspicion.

## Strategic Position

Do not compete with broad personal-agent platforms on their home turf.

Agent platforms can own:

- chat surfaces
- mobile/web apps
- message routing
- tool catalogs
- memory UX
- model routing
- autonomous execution loops

Karajan should own:

- work-order quality
- handoff structure
- assignment state
- review gates
- evidence requirements
- rework lineage
- checkpoint/bootstrap/archive discipline
- auditability across long-running AI work

The best outcome is not "Karajan replaces OpenClaw or Hermes." The best outcome
is "OpenClaw, Hermes, Claude Code, Codex, OpenHands, or another agent can do work
under Karajan's task contract and review loop."

## Layer Model

Karajan sits above worker runtimes only in the sense that it defines the work
contract and acceptance loop. It does not need to own the worker's tools, memory,
model routing, or autonomous execution strategy.

A platform such as OpenHands, Codex, Claude Code, OpenClaw, or Hermes can be used
as a worker runtime if it can accept a structured handoff, produce evidence, and
return status that Karajan can review.

Karajan owns:

- what work was requested
- who or what was assigned
- what counts as done
- what evidence is required
- whether the result is approved or sent back for rework

The worker platform owns:

- how it reasons
- which tools it uses
- how it executes
- how it manages its internal session

## Ownership Model

Karajan owns:

- task contracts
- handoff schema
- assignment state
- evidence requirements
- review and rework gates
- durable audit trail

Karajan delegates:

- model reasoning
- tool execution
- terminal/session mechanics
- chat transport UX
- platform-specific worker behavior

Karajan refuses to become:

- a general chatbot
- a personal assistant
- a tmux manager
- a Claude Code wrapper
- a broad agent platform clone

## Current Reference Deployment

The first real deployment is:

```text
Telegram channel
  -> external bridge
  -> orchctl/YAML orchestrator core
  -> tmux runtime
  -> Claude Code worker sessions
```

Keep this working. It is the current production reference deployment and must
remain supported while the core is generalized.

Also keep the boundary clear:

- Telegram is the current operator channel, not the product identity.
- The Telegram connection is currently handled outside the core by an external
  bridge.
- tmux is the first runtime substrate, not the only possible runtime.
- Claude Code is the first worker provider, not the only possible worker.
- `orchctl` and YAML state are the current stable control surface.

Never describe the existing Telegram/tmux/Claude Code setup as obsolete or fake.
Never describe it as the whole product either.

## Non-Goals

Do not turn Karajan into:

- a general personal AI assistant
- a chat app
- a Telegram-only bot
- a Claude-only launcher
- a tmux-only process manager
- a full plugin marketplace
- a clone of OpenClaw, Hermes, GSD, LangGraph, CrewAI, AutoGen, or OpenHands

Karajan may integrate with these systems. It should not copy their entire
product surface.

## Source of Truth

Product truth:

- code
- schemas and templates
- tests
- git history

Operational truth:

- room YAML under the configured state root
- handoff YAML under the configured state root
- peer registry YAML under the configured state root
- runtime session YAML under the configured state root

Derived views:

- room logs
- dispatch artifacts
- checkpoints
- bootstrap packets
- archive reports
- wiki notes

Rules:

- YAML wins over Markdown.
- Code and explicit YAML state win over generated text.
- Git history is authoritative for product evolution, not a reason to store live
  operational state inside the product repository.
- Runtime observation is evidence, not authority.
- A worker claim is not proof.
- Completion is not approval.
- Review must be independent.
- Derived artifacts must never silently rewrite authoritative state.

## State Boundary

The current repo still has legacy `.orchestrator` state in its tree and history.
This is tolerated only as legacy private-repo state. New work must not deepen
this coupling, and Revision 2 must make explicit state root usage the normal path
before public release.

Revision 2 must separate product code from live operating state.

Target direction:

```text
karajan repo              # product code, templates, examples
host-local state root     # real rooms, handoffs, sessions, peer registry
examples/                 # safe demo fixtures only
```

Future work should move toward an explicit state root, for example via an
environment variable, config value, or CLI option. Do not add new product
features that deepen the assumption that live operating state belongs inside the
git repo.

Never commit new live operational `.orchestrator` rooms, handoffs, peer
registries, runtime artifacts, chat ids, local machine paths, or project logs as
product changes.

## Glossary

Room:
A durable workspace around a task or conversation.

Handoff:
The unit of delegated work, including assignment, acceptance criteria, validation
steps, and expected evidence.

Peer:
A registered worker identity or capability entry. The peer registry is not live
presence.

Runtime session:
Dynamic execution state for a worker process or session.

Dispatch plan:
A read-only recommendation about how work should be assigned.

Dispatch:
An action that may launch or reuse a runtime session according to the same
decision vocabulary as `dispatch-plan`.

Evidence:
Artifacts, validation output, diffs, logs, or other proof that work was
performed.

Approval:
A review decision, not the same as worker completion.

## Core Invariants

- A handoff is the unit of delegated work.
- A room is the durable workspace around a task or conversation.
- The peer registry is a static capability directory, not live presence truth.
- Runtime sessions are dynamic execution state, not peer identity.
- `dispatch-plan` is read-only and must not launch workers.
- `dispatch` may execute runtime actions, but must use the same decision
  vocabulary as `dispatch-plan`.
- Room blockers are hard stops for allocation.
- Parse errors in runtime session state fail closed.
- Fresh dispatch is the default.
- Reuse requires an eligible idle clean session, matching room/peer, valid lease,
  live runtime binding, and exact target.
- Stale/dead runtime bindings are not reused.
- Review authority is separate from execution authority.
- A reviewer cannot approve their own work.
- Approval is blocked until required validation and acceptance coverage exists.
- Rework creates a new handoff rather than reopening old history.
- Checkpoint/bootstrap/archive artifacts help continuity but do not replace YAML
  state.
- Never write derived content into authoritative YAML.
- Never use tmux scans as truth. Runtime/session YAML is the source of record;
  tmux/process state is an observation.
- Reuse dispatch must acquire a per-session `O_EXCL` lock before any state
  mutation.
- Bootstrap failure never aborts dispatch, but it must never display stale
  bootstrap content either.
- Checkpoint and bootstrap filename components must be slug-safe.
- Internal YAML references must be re-validated on read paths before
  filename/subprocess use.
- Runtime artifact writers must refuse symlinked base dirs, symlinked parent
  chains, and symlinked target files.
- Review authority must be checked before any review state write.
- `wiki-suggest` is suggestion-only and must never write directly to wiki files.
- Manual `wiki-suggest` is read-only. Only the auto hook after approve/rework may
  write `wiki_suggest.generated_hints` to handoff state.
- Wiki-suggest dedupe reads stored fingerprints from prior handoffs; it must not
  re-generate fingerprints from current room state.
- Wiki-suggest failure must never affect the parent approve/rework operation.

## Runtime And Worker Boundary

The core owns decisions and durable records:

- rooms
- handoffs
- peer registry
- session state contract
- dispatch recommendation vocabulary
- review/approve/rework gates
- checkpoint/archive/audit records

Runtime adapters own execution mechanics:

- terminal/session creation
- process launch
- liveness checks
- pane/window targeting
- shell hooks
- worker startup prompts

Today the reference runtime path is tmux + Claude Code. That path can stay
practical and first-class, but new design should make it easier to add other
runtimes and workers later.

Good future boundaries:

```text
Karajan core
  -> tmux-claude reference runtime
  -> codex worker runtime
  -> opencode worker runtime
  -> remote ssh runtime
  -> docker/container runtime
  -> OpenClaw/Hermes/OpenHands-backed worker runtime
```

Do not build a giant plugin framework before a second real runtime exists.
Extract the smallest boundary that lets the next worker fit.

## Transport Boundary

Transports receive and send messages. They do not own orchestration decisions.

Possible transports:

- CLI
- Telegram
- Discord
- Slack
- KakaoTalk
- web UI
- agent-platform chat surface

A transport should translate user intent into Karajan operations and relay
results back. It should not directly mutate state in ad hoc ways or bypass
review gates.

## Example Flow

User request:

```text
Update the README and verify the quickstart still works.
```

Karajan creates:

- a room
- a handoff
- acceptance criteria
- validation steps
- a dispatch plan

The worker does:

- edits files
- runs validation
- reports evidence

The reviewer checks:

- acceptance criteria coverage
- validation evidence
- changed files
- whether rework is required

Karajan records:

- approval or rework
- checkpoint/archive trail

## Decision Rule For New Work

Before making a change, ask:

1. Does this improve the request -> handoff -> evidence -> review loop?
2. Does this preserve the current Telegram/tmux/Claude Code reference deployment?
3. Does this reduce coupling to one transport, one runtime, or one worker?
4. Does this keep live operational state out of product code?
5. Can this be tested without requiring Telegram, tmux, or Claude Code?
6. Is this the smallest step that works?

If the answer is mostly no, do not build it yet.

## Success Criteria

The following leaf/core checks support implementation. Project-wide completion is governed by [KJ-GATE-001](docs/요구사항정의서.md#project-first-acceptance); this list does not replace its full workflow evidence.

The supporting core flow succeeds when:

- a new task can be converted into a structured handoff with acceptance criteria
- a worker can be assigned without relying on a specific chat transport
- execution can produce evidence instead of only a completion claim
- approval is blocked until validation and acceptance coverage exist
- rework creates traceable new handoff history
- the same core flow can run through CLI/YAML without Telegram, tmux, or Claude
  Code
- live operating state can live outside the product repository

## Revision Roadmap

The revision milestones below describe component evolution and do not certify the project-wide first acceptance gate.

Revision 1 is complete enough when:

- the product identity is core-first rather than Telegram-first
- doctor distinguishes core readiness from optional runtime readiness
- CLI/YAML core flow works without Telegram, tmux, or Claude Code
- dispatch decision behavior is pinned before runtime extraction
- the current reference deployment still works

Revision 2 should focus on:

1. Public readiness scrub
   - remove live operating state from the product surface
   - prepare a clean public-safe history or snapshot
   - keep only templates and safe examples

2. State root boundary
   - introduce an explicit state root
   - keep repo-local behavior compatible where needed
   - make host-local operating state the normal deployment shape

3. Runtime adapter boundary
   - keep dispatch decisions in core
   - move tmux + Claude Code execution behind a reference runtime boundary
   - add only enough abstraction for a second real worker/runtime

Revision 2 is complete when:

- the public tree contains no live rooms, handoffs, sessions, peer registries,
  chat ids, local paths, or private logs
- all core tests pass with an empty external state root
- repo-local state access is compatibility-only and explicitly marked
- tmux + Claude Code execution is behind a named runtime boundary
- `dispatch-plan` and `dispatch` share the same decision vocabulary
- at least one adapter seam test runs without tmux or Claude Code

Later revisions may add real transport adapters, worker integrations, and
public packaging once the core/state/runtime boundaries are stable.

## Public Readiness Checklist

Before public release, the repository must not contain:

- live `.orchestrator` rooms
- private handoffs
- peer registries with real identities
- runtime session files
- Telegram chat IDs
- local machine paths
- private project logs
- secrets or tokens
- generated artifacts that imply private operational history

## Working Style

Prefer boring, understandable changes.

- Keep the CLI useful.
- Keep YAML human-readable.
- Add tests around behavior before refactoring it.
- Do not rename or move everything at once.
- Do not hide the current working deployment.
- Do not let the current deployment define the whole product.
- Do not add abstractions for hypothetical integrations.
- Use real second integrations to justify new abstractions.

Karajan should feel like a reliable operations desk for AI workers, not a
magical agent demo.

## Useful References

For a new contributor:

1. Read [AGENTS.md](AGENTS.md), the plan and [KJ-GATE-001](docs/요구사항정의서.md#project-first-acceptance) for project purpose, workflow and evidence; then read this file for supporting boundaries.
2. Run the CLI/YAML quickstart without Telegram, tmux, or Claude Code.
3. Inspect the state root layout.
4. Only then inspect the tmux + Claude Code reference runtime.

- `README.md` — product overview and current reference deployment
- `docs/architecture.md` — architecture and boundary model
- `docs/quickstart.md` — core CLI/YAML demo and optional runtime path
- `docs/worker-lifecycle.md` — worker execution lifecycle policy
- `lib/storage.py` — current state-root design, important Rev 2 target
- `lib/dispatch.py` — current dispatch decision and tmux execution path
- `lib/worker_launch.py` — current Claude Code launch helper
- `lib/doctor.py` — core/runtime readiness checks
- `tests/test_revision1_core_smoke.py` — no-runtime core loop
- `tests/test_doctor_modes.py` — doctor mode semantics
- `tests/test_dispatch_decision_seam.py` — dispatch decision seam
