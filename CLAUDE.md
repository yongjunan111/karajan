# Karajan Agent Guide

## Required product reading

Read [AGENTS.md](AGENTS.md), [기획서](docs/기획서.md) and [요구사항 정의서](docs/요구사항정의서.md) before planning or changing Karajan. Explicit user instructions have precedence. The plan owns product purpose; [KJ-GATE-001](docs/요구사항정의서.md#project-first-acceptance) is the single authoritative project-wide workflow and first acceptance gate, with KJ-AC-001~008 evidence requirements. This guide and runtime documentation describe supporting boundaries. Do not claim cost/speed/quality superiority as project acceptance before the functioning full workflow and linked Rooms pass that gate. Rooms have always been mandatory; documenting requirements does not implement them. Reallocation must be accurate and clear about ownership, scope, interfaces and dependencies, resolve actual conflicts, and be independently confirmed by affected leads. Requesting again is a conditional mechanism only when problems remain, subject to separate operational limits; repetition counts are not goals or achievements, and unresolved scope cannot silently become accepted. Apply the [mandatory independent review standard](docs/요구사항정의서.md#mandatory-independent-review) on every applicable normal path, even without defects; accepting without rework still requires performed review and recorded evidence. Skipped review or rubber-stamp approval fails acceptance. Code/state remain the truth of what is actually implemented, not proof that the intended product is complete.

Karajan's intended organization is CTO → team leads with strong judgment → smaller execution workers. A lead decides whether a member task is small: small is the default, and a task that cannot be split may go to a judgment-tier member with a recorded reason, counted apart from small-model work. Team leads delegate, evaluate and require rework; CTO integrates multiple team results and may send work back to teams. Team rooms and the overall room form linked public work trajectories. A single-worker/provider adapter is a reusable execution component, not the complete product. Scoped hierarchical control connects real member handoffs, internal lead evaluation, CTO integration/rework and linked room events through `orchctl org`. `orchctl host` sends scoped planning/judgment contracts through the existing WorkerAdapter; validated CTO outputs can invoke bounded lead cycles, which delegate to member adapters. Models author judgments; core validates/applies actions. Report requirement-specific evidence and gaps.

Current evidence (keep every claim within it):

- Real-model evidence for the CTO → lead → worker flow has two sources. The first is the
  single-team reference executor (`executor/run.py`, pinned Claude Code 2.1.302), which runs the
  public `orchctl host prepare`, `host step` and `org report` commands, so `lib/host_protocol.py`
  applies validated proposals through `lib/hierarchy.py`. All roles use the general CLI worker adapter (`lib/cli_worker.py`) in
  pinned mode behind the executor's provider bridge; turns are requested one by one, not via
  `lead-cycle`. With Opus as CTO and team lead and Haiku as the worker, runs on 2026-10-24 and
  2026-10-28 reached acceptance, each with 9 CLI sessions and 17/17 hidden external checks.
  The second is one small two-team goal run through the general `orchctl host` path on 2026-11-10
  ([record](docs/experiments/two-team-live.md)): `official_latest` gate with Claude Code 2.1.322,
  Opus as CTO and leads, Haiku as members, turns requested one by one. With judgment roles unable
  to execute code, both leads recorded unexecuted validation as passed, the CTO declined to
  accept, and its escalation was neither applied nor linked in the rooms; with `python3` allowed,
  the goal reached acceptance (16 CLI sessions; execution by judgment roles is their own report).
  No conflict or rework occurred.
- Authored mock outputs, provider subprocess mocks or offline fixtures only: reallocation after a
  conflict; `lead-cycle`; member and team rework; a lead's judgment-tier member choice;
  question-resume; Codex as a provider. Comparison against a standalone run is unverified.
  The offline suite (1,405 passed on 2026-11-02
  in the author's environment; without the pinned binary 57 tests skip with a reason, and two
  compatibility tests skip without `KARAJAN_COMPAT_ORIGINAL_SNAPSHOT`) shows control mechanics,
  not model judgment. A few accepted runs of small tasks prove neither general semantic
  quality nor KJ-GATE-001.

Do not collect private internal reasoning transcripts as room content. Record instructions, observed outcomes, artifacts, validation evidence, decisions and brief public reasons. Preserve the existing core/adapter boundary and historical documents.

## Product Position

Karajan is an orchestration core for handing development to an AI team: a task-control and review
layer that turns ambiguous human requests into structured work orders, assigns them to AI workers,
requires evidence and gates acceptance through independent review. It serves an operator
supervising AI workers on long-running software or operations work, not a general chatbot user.
North star: delegated work stays auditable, reviewable and recoverable without relying on chat
history or worker claims. Treat a change that does not improve this loop with suspicion:

```text
ambiguous request -> room -> handoff -> acceptance criteria -> validation steps -> dispatch plan
  -> worker execution -> completion evidence -> independent review -> approve or rework
  -> checkpoint/archive/audit trail
```

- Karajan owns the work contract: what was requested, who or what was assigned, what counts as
  done, what evidence is required, and approval or rework, plus work-order quality, handoff schema,
  assignment state, review gates, rework lineage, checkpoint/bootstrap/archive discipline and the
  audit trail.
- It delegates execution (model reasoning, tools, memory, model routing, terminal/session mechanics,
  internal sessions, platform-specific behavior) and chat transport UX, and runs standalone through
  CLI/YAML. Claude Code, Codex, OpenHands, OpenClaw, Hermes or another agent can work under its
  contract if it accepts a structured handoff, produces evidence and returns reviewable status. Do
  not compete with agent platforms on chat surfaces, mobile/web apps, message routing, tool
  catalogs, memory UX, model routing or autonomous execution loops.
- Non-goals: a general chatbot or personal assistant, a chat app, a Telegram-only bot, a Claude Code
  wrapper or Claude-only launcher, a tmux manager or tmux-only process manager, a full plugin
  marketplace, or a clone of OpenClaw, Hermes, GSD, LangGraph, CrewAI, AutoGen, OpenHands or any
  broad agent platform. Integrate with them; do not copy their product surface. Telegram, tmux and
  Claude Code can be attached, but none of them define Karajan. Hierarchical responsibility,
  evaluation and Room trajectories are product core; avoiding a broad platform never justifies
  removing them ([AGENTS.md](AGENTS.md)).

## Current Reference Deployment

Keep the author's own setup (README "Example setup") working and supported while the core is generalized:

```text
Telegram channel -> external bridge -> orchctl/YAML core -> tmux runtime -> Claude Code worker sessions
```

Telegram is the author's operator channel, bridged outside the core; it is neither the product
identity nor a core requirement. tmux is the first runtime substrate and Claude Code the first worker
provider, not the only ones. `orchctl` and YAML state are the stable control surface. Never describe
this setup as obsolete or fake, nor as the whole product.

## Source of Truth

Product truth: code, schemas and templates, tests, git history. Operational truth: room, handoff,
peer registry and runtime session YAML under the configured state root. Derived views: room logs,
dispatch artifacts, checkpoints, bootstrap packets, archive reports, wiki notes.

- YAML wins over Markdown. Code and explicit YAML state win over generated text.
- Git history is authoritative for product evolution, not a reason to store live operational state
  inside the product repository.
- Runtime observation is evidence, not authority. A worker claim is not proof.
- Completion is not approval. Review must be independent.
- Derived artifacts must never silently rewrite authoritative state.

## State Boundary

The public repository's history was rewritten before publication: operational records
(`.orchestrator` rooms and logs) and personal paths were removed from all history. Tracked
`.orchestrator/` holds only templates (`config.example.yaml`, `handoffs/.gitkeep`, `rooms/TEMPLATE/`),
and `.gitignore` excludes live state written there. Real rooms, handoffs, sessions, peer registry
and config belong in a host-local state root; `examples/` holds safe demo fixtures only.
`KARAJAN_STATE_ROOT` selects the state root (`lib/storage.py`); when it is unset, the checkout's
`.orchestrator/` is a compatibility default. Use an external state root for real work, as the README
quick start does, and do not add features that deepen the assumption that live operating state
belongs inside the git repo.

## Glossary

A handoff carries assignment, acceptance criteria, validation steps and expected evidence. A peer is
a registered worker identity or capability entry. A dispatch plan is a read-only recommendation about
how work should be assigned; a dispatch may launch or reuse a worker's runtime session. Evidence is
artifacts, validation output, diffs, logs or other proof of work. Approval is a review decision.

## Core Invariants

- A handoff is the unit of delegated work.
- A room is the durable workspace around a task or conversation.
- The peer registry is a static capability directory, not live presence truth.
- Runtime sessions are dynamic execution state, not peer identity.
- `dispatch-plan` is read-only and must not launch workers.
- `dispatch` may execute runtime actions, but must use the same decision vocabulary as `dispatch-plan`.
- Room blockers are hard stops for allocation.
- Parse errors in runtime session state fail closed.
- Fresh dispatch is the default.
- Reuse requires an eligible idle clean session, matching room/peer, valid lease, live runtime binding, and exact target.
- Stale/dead runtime bindings are not reused.
- Review authority is separate from execution authority.
- A reviewer cannot approve their own work.
- Approval is blocked until required validation and acceptance coverage exists.
- Rework creates a new handoff rather than reopening old history.
- Checkpoint/bootstrap/archive artifacts help continuity but do not replace YAML state.
- Never write derived content into authoritative YAML.
- Never use tmux scans as truth. Runtime/session YAML is the source of record; tmux/process state is an observation.
- Reuse dispatch must acquire a per-session `O_EXCL` lock before any state mutation.
- Bootstrap failure never aborts dispatch, but it must never display stale bootstrap content either.
- Checkpoint and bootstrap filename components must be slug-safe.
- Internal YAML references must be re-validated on read paths before filename/subprocess use.
- Runtime artifact writers must refuse symlinked base dirs, symlinked parent chains, and symlinked target files.
- Review authority must be checked before any review state write.
- `wiki-suggest` is suggestion-only and must never write directly to wiki files.
- Manual `wiki-suggest` is read-only. Only the auto hook after approve/rework may write `wiki_suggest.generated_hints` to handoff state.
- Wiki-suggest dedupe reads stored fingerprints from prior handoffs; it must not re-generate fingerprints from current room state.
- Wiki-suggest failure must never affect the parent approve/rework operation.

## Runtime And Worker Boundary

The core owns decisions and durable records: rooms, handoffs, peer registry, session state contract,
dispatch recommendation vocabulary, review/approve/rework gates, checkpoint/archive/audit records.
Runtime adapters own execution mechanics: terminal/session creation, process launch, liveness
checks, pane/window targeting, shell hooks, worker startup prompts. Current execution paths:

- **General CLI worker adapter** (`lib/cli_worker.py`, a `WorkerAdapter` from `lib/cto_runtime.py`):
  Claude Code CLI or Codex CLI as a subprocess, no tmux. Live calls need `enabled: true` in the
  adapter config and `--allow-live` on the command.
- **tmux reference runtime** (`lib/dispatch.py`, `lib/sessions.py`, `lib/worker_launch.py`):
  interactive Claude Code workers in tmux sessions, used by the reference deployment.
- **Single-team reference executor** (`executor/`, `python -m executor.run`): a policy-bound harness
  that drives the public `orchctl` CLI for one supported single-team profile; macOS-only, pinned to
  Claude Code 2.1.302 ([docs/executor.md](docs/executor.md)). It is not a general runtime.

Keep these paths practical and first-class while making later runtimes easy to add (opencode, remote
ssh, docker/container, OpenClaw-, Hermes- or OpenHands-backed workers). Do not build a giant plugin
framework for hypothetical runtimes; extract the smallest boundary that lets the next real worker fit.

## Transport Boundary

Transports receive and send messages; they do not own orchestration decisions. Possible transports
include CLI, Telegram, Discord, Slack, KakaoTalk, a web UI or an agent-platform chat surface. A
transport should translate user intent into Karajan operations and relay results back. It should not
directly mutate state in ad hoc ways or bypass review gates.

## Decision Rule For New Work

Before making a change, ask:

1. Does this improve the request -> handoff -> evidence -> review loop?
2. Does this preserve the Telegram/tmux/Claude Code reference deployment?
3. Does this reduce coupling to one transport, one runtime, or one worker?
4. Does this keep live operational state out of product code?
5. Can this be tested without requiring Telegram, tmux, or Claude Code?
6. Is this the smallest step that works?

If the answer is mostly no, do not build it yet.

## Success Criteria

These leaf/core checks support implementation. Project-wide completion is governed by [KJ-GATE-001](docs/요구사항정의서.md#project-first-acceptance); this list does not replace its full workflow evidence. The supporting core flow succeeds when:

- a new task can be converted into a structured handoff with acceptance criteria
- a worker can be assigned without relying on a specific chat transport
- execution can produce evidence instead of only a completion claim
- approval is blocked until validation and acceptance coverage exist
- rework creates traceable new handoff history
- the same core flow can run through CLI/YAML without Telegram, tmux, or Claude Code
- live operating state can live outside the product repository

## Revision Roadmap

Milestones describe component evolution and do not certify KJ-GATE-001. Revision 1 (core-first
identity, `doctor --core` vs. `--runtime tmux-claude`, a CLI/YAML core loop without Telegram, tmux
or Claude Code, pinned dispatch decisions) is in code and tests: `tests/test_doctor_modes.py`,
`tests/test_revision1_core_smoke.py`, `tests/test_dispatch_decision_seam.py`. Its last condition, a
working reference deployment, stays a standing rule; the repository does not record a check of it.
Later revisions may add real transport adapters, worker integrations and public packaging once the
core/state/runtime boundaries are stable. Revision 2 status:

- [x] Public-safe tree and history: templates-only `.orchestrator/`, placeholder examples.
- [x] Explicit state root `KARAJAN_STATE_ROOT`, repo-local default kept for compatibility
  (`lib/storage.py`, `tests/test_state_root_env.py`).
- [x] `dispatch-plan` and `dispatch` share one decision function and vocabulary (`lib/dispatch.py`).
- [x] Adapter seam tests run without tmux or Claude Code (`tests/test_cli_worker.py`).
- [ ] Host-local state as the normal shape, repo-local access compatibility-only: the README quick
  start sets `KARAJAN_STATE_ROOT`, but the code default is still the checkout's `.orchestrator/`.
- [ ] tmux + Claude Code execution behind a named runtime boundary: it still sits in
  `lib/dispatch.py` beside the decision code, outside the `WorkerAdapter` seam.
- [ ] All core tests pass with an empty external state root: CI (`.github/workflows/tests.yml`)
  runs the suite that way on Linux, where macOS-only executor tests, pinned-binary tests and the
  two compatibility tests skip with a reason; mark this done after the first green CI run.

## Public Repository Rules

This repository is public. Never commit:

- live `.orchestrator` rooms, handoffs or logs (only the tracked templates belong there)
- private handoffs or project logs; live peer registries or any registry with real identities
- runtime session files or runtime artifacts
- chat IDs (Telegram or any other channel), local machine paths, secrets, tokens or credentials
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
- Format Python with `ruff format`, using the version pinned in `.github/workflows/tests.yml`;
  CI checks formatting and runs the offline suite.

Karajan should feel like a reliable operations desk for AI workers, not a magical agent demo.

## Useful References

For a new contributor:

1. Read [AGENTS.md](AGENTS.md), the plan and [KJ-GATE-001](docs/요구사항정의서.md#project-first-acceptance) for project purpose, workflow and evidence; then read this file for supporting boundaries.
2. Run the CLI/YAML quickstart without Telegram, tmux, or Claude Code.
3. Inspect the state root layout.
4. Only then inspect the execution paths: CLI worker adapter, tmux reference runtime, executor.

- `README.md` — product overview, quick start and example setup
- `docs/architecture.md` — architecture and boundary model
- `docs/quickstart.md` — core CLI/YAML demo and optional tmux reference runtime path
- `docs/cto-harness.md` — `task`, `org`, `host` and CLI worker configuration
- `docs/executor.md` — single-team reference executor and its run conditions
- `docs/worker-lifecycle.md` — worker execution lifecycle policy
- `lib/storage.py` — state-root resolution (`KARAJAN_STATE_ROOT`, repo-local default)
- `lib/hierarchy.py`, `lib/host_protocol.py` — `orchctl org` control, bounded `orchctl host` turns
- `lib/cli_worker.py` — general CLI worker adapter
- `lib/dispatch.py`, `lib/worker_launch.py` — dispatch decision, tmux execution, Claude Code launch
- `lib/doctor.py` — core/runtime readiness checks
- `tests/test_revision1_core_smoke.py` — no-runtime core loop
- `tests/test_doctor_modes.py`, `tests/test_dispatch_decision_seam.py` — doctor modes, dispatch seam
- `tests/test_hierarchy.py`, `tests/test_host_protocol.py` — offline hierarchy and host protocol
- Offline suite, with dev dependencies installed (`docs/hardening-phase-1.md`):
  `KARAJAN_STATE_ROOT="$(mktemp -d)" python -m pytest -q -p no:cacheprovider`
