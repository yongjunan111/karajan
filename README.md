# Karajan

## 먼저 읽을 제품 기준

Karajan의 목적은 **작은 일은 작은 모델도 잘한다**는 출발점에 따라 CTO·팀장·작은 모델 팀원이 위임·검수·필요한 재작업으로 결과를 완성하는 것이다. 프로젝트 전체의 설계·인수 기준은 [KJ-GATE-001: 전체 업무 흐름과 연결 Room](docs/요구사항정의서.md#project-first-acceptance)에 고정한다. 이 흐름의 실제 작동과 증거가 비용·속도·품질 우월성 비교보다 먼저다. 재배정은 실제 충돌을 해결할 만큼 정확하고 명확해야 하며 영향받는 팀장들이 독립 확인한다. Room은 원래부터 필수였고, 문서화만으로 구현 완료를 뜻하지 않는다.

1. [기획서](docs/기획서.md): 목적·설계 원칙·역할·room 의미와 제품 범위
2. [요구사항 정의서](docs/요구사항정의서.md): 고정 요구사항 ID·수용 기준·현 구현 상태와 근거
3. [현재 CTO 실행 하네스 안내](docs/cto-harness.md): 단일 작업·계층 제어 경로의 사용법

**프로젝트 첫 인수 관문은 미검증이다. 기존 계층 제어는 offline 통합 검증됐다.** 실제 child 위임·두 단계 평가·팀 재작업·상하위 room 이벤트를 연결했다. host agent의 목표 해석·판단과 실제 모델 품질 검증은 별도로 남는다. 구현을 바꾸기 전에 [AGENTS.md](AGENTS.md)와 위 기준을 읽는다. 사용자 정의가 최우선이며 모델 브랜드나 provider 기본값으로 이 기획을 축소하지 않는다.

Karajan is a task-control and review layer for delegating work to AI workers.

It turns ambiguous human requests into structured work orders, assigns them to
AI workers, requires evidence, and gates acceptance through independent review.

---

## What This Is

This repo provides the structural scaffolding for an orchestrator that **triages, delegates, reviews, and reports** rather than implementing everything directly. Rooms hold durable work context, handoffs carry task contracts, review gates decide whether completed work is accepted, and session state makes long-running worker work resumable.

The core is transport-agnostic and runtime-agnostic. It can be driven from CLI
today, and it is meant to support message transports such as Telegram, Discord,
Slack, KakaoTalk, or a web UI without making any one of them the product
identity.

## Current Reference Deployment

The first working deployment is the user's always-on host setup:

```text
Telegram channel
  -> orchctl/YAML orchestrator core
  -> tmux runtime
  -> Claude Code worker sessions
```

That setup is not being removed or hidden. It is the current reference deployment: a real 24/7 operating pattern that the core must keep supporting. The difference is that Telegram, tmux, and Claude Code are now described as attached parts of the reference deployment, not as the core itself.

In the current deployment, the Telegram connection is handled by an external bridge: the operator's Claude Code session with a Telegram channel plugin. The core itself contains no transport code.

The package metadata now uses the `karajan` name. Historical private repo names
should only appear in migration notes, not in the product identity.

## State Root

By default, Karajan stores live operating state in `.orchestrator/` inside the
checkout. For real use, especially before sharing the repo, point Karajan at an
external state root:

```bash
export KARAJAN_STATE_ROOT="$HOME/.karajan/state"
orchctl init
```

That keeps rooms, handoffs, peer registry, runtime sessions, config, and
generated runtime files out of the product repository.

---

## Key Concepts

### Rooms
Isolated workspaces for tasks or conversations. Each room lives in `.orchestrator/rooms/<room-id>/` and contains:
- `state.yaml` — authoritative state (status, goal, memory context, phase); handoff delegation summary is derived at render time by `room show`, not stored here
- `log.md` — append-only activity log (human-readable, never edited retroactively)

Room state includes operational memory fields (request summary, current summary, open questions, blocker summary) that give the orchestrator broad context for triage and delegation.

### Session Wiki
An operator can keep a non-authoritative compiled wiki under
`<state-root>/wiki/`. Use it to preserve current state, design decisions,
deferred work, recurring patterns, and lessons across session compression and
runtime/model changes.

The wiki is an operating knowledge layer only. Code, YAML state, tests, and git
history remain the product source of truth. Live wiki pages are ignored by
default and should not be committed as product files.

### Programs
Programs are a reserved schema concept for work spanning rooms. `init` creates
an empty `active_programs.yaml`, but there is no program-management CLI yet.
Do not treat programs as an implemented scheduling or ownership feature.

### Peer Registry
Known worker sessions listed in `.orchestrator/peer_registry.yaml`. The orchestrator consults this as a static capability directory when selecting peers for dispatch. Availability status is informational only, not enforced at runtime.

### Handoffs
Structured delegation units stored as individual YAML files at `.orchestrator/handoffs/<handoff-id>.yaml`. A handoff is a YAML state object the orchestrator creates when assigning work to a peer. Each handoff tracks what to do, what constraints apply, who the work is delegated to, and what constitutes completion. The handoff's `to` field is the authoritative record of room assignment ownership.

---

## Design Principles

| Principle | Rationale |
|---|---|
| Policy and state are separated | Policy lives in prompts/config; state lives in YAML. Mixing them makes both harder to change. |
| YAML is authoritative state | Human-readable, diff-friendly, easy to parse. Markdown is derived from it, not the other way around. |
| Markdown is for logs and views only | Append-only logs and human summaries. Never the source of truth for program or room status. |
| Transport-agnostic core | Telegram, Discord, Slack, KakaoTalk, web, or CLI can sit outside the core. The decision logic never imports a transport adapter. |
| Reference deployment stays real | The current Telegram + tmux + Claude Code setup is supported as the first working deployment, not treated as throwaway demo code. |
| Skeleton quality over feature breadth | A clean, well-documented skeleton is more useful than a half-implemented feature set. |

---

## Design Philosophy & Trade-offs

자세한 아키텍처 변천사와 실패/타협(Trade-offs)의 기록은 [Architecture Decision Records (ADR)](docs/architecture-decisions.md)에서 확인할 수 있습니다.

---

## Directory Structure

```
orchctl                    # CLI entry point (Python)
pyproject.toml             # Project metadata and dependencies
<state-root>/              # .orchestrator/ by default, or KARAJAN_STATE_ROOT
  active_programs.yaml     # Created by init; ignored in product commits
  peer_registry.yaml       # Created by init; ignored in product commits
  handoffs/                # YAML state objects for task delegation
  wiki/                    # Optional operator notes; ignored in product commits
  rooms/
    TEMPLATE/              # Copy this to create a new room
      state.yaml           # Room state (authoritative)
      log.md               # Append-only activity log
docs/
  architecture.md          # Architecture and design decisions
  worker-lifecycle.md      # Execution-mode and archive policy
README.md
LICENSE
```

---

## Getting Started

Requires Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/yongjunan111/karajan.git && cd karajan

# Install dependencies (if uv is not on PATH, prefix with its full path)
uv sync                    # or: ~/.local/bin/uv sync
```

## Quick Start

See [docs/quickstart.md](docs/quickstart.md) for a 5-minute local demo walkthrough (no Telegram required).

## Usage

Run `orchctl` through the project venv:

```bash
# Create a room
.venv/bin/python orchctl room create api-refactor \
  --name "API Refactor" --goal "Migrate REST endpoints to v2"

# List rooms
.venv/bin/python orchctl room list

# Show room details
.venv/bin/python orchctl room show api-refactor

# Append to room log
.venv/bin/python orchctl log append api-refactor \
  --actor orchestrator --message "Dispatched to backend-worker"

# Create a handoff
.venv/bin/python orchctl handoff create fix-auth-bug \
  --room api-refactor --to backend-worker \
  --task "Fix the auth middleware token validation" \
  --priority high --scope "auth module only"

# Create a handoff with task contract
.venv/bin/python orchctl handoff create fix-auth \
  --room api-refactor --to backend-worker \
  --task "Fix token validation" --priority high \
  --scope "auth module only" \
  --non-goal "Do not add refresh token support" \
  --invariant "handoff.status must not change during review" \
  --failure-example "Token validation passes for expired tokens" \
  --validation "Run pytest tests/test_auth.py"

# List handoffs
.venv/bin/python orchctl handoff list

# List handoffs filtered by room
.venv/bin/python orchctl handoff list --room api-refactor

# Show handoff details
.venv/bin/python orchctl handoff show fix-auth-bug

# Generate a worker execution brief (on-demand, not stored)
.venv/bin/python orchctl handoff brief fix-auth-bug

# Update room memory
.venv/bin/python orchctl room memory api-refactor \
  --current-summary "Auth module analysis complete, ready for implementation" \
  --next-action "Create handoff for token validation fix" \
  --open-question "Should we support refresh tokens?" \
  --open-question "What is the session TTL policy?"

# Set room-level contract (constraints and acceptance criteria)
.venv/bin/python orchctl room contract api-refactor \
  --constraint "No breaking API changes" \
  --constraint "Python 3.10+ only" \
  --acceptance-criterion "All auth endpoints return 401/403 on invalid tokens" \
  --acceptance-criterion "Token refresh works end-to-end"

# Clear room constraints
.venv/bin/python orchctl room contract api-refactor --clear-constraints
```

> **Tip:** If your shell activates the venv (`source .venv/bin/activate`), you can use `./orchctl` directly.

```bash
# Complete with evidence
.venv/bin/python orchctl handoff complete fix-auth-bug \
  --by backend-worker --summary "Token validation fixed" \
  --file "auth/middleware.py" --file "tests/test_auth.py" \
  --verification "pytest tests/test_auth.py passed" \
  --verification "manual login flow verified" \
  --risk "Token refresh not tested with expired sessions"

# Complete with explicit validation coverage (required when task.validation is defined)
.venv/bin/python orchctl handoff complete fix-auth \
  --by backend-worker \
  --summary "Auth fixed" \
  --validation-cover "1:pytest tests/test_auth.py passed" \
  --validation-cover "2:manual login flow verified"

# Complete with explicit acceptance criteria coverage (required when task or room acceptance_criteria are defined)
.venv/bin/python orchctl handoff complete fix-auth-bug \
  --by backend-worker \
  --summary "Auth fixed" \
  --task-criterion-cover "1:Verified 401 returned for expired tokens in test suite" \
  --task-criterion-cover "2:Refresh flow tested end-to-end" \
  --room-criterion-cover "1:All auth endpoints checked for 401/403 responses" \
  --room-criterion-cover "2:Token refresh confirmed working"
```

### Supported Commands

| Command | Description |
|---|---|
| `room create <id> --name ... --goal ...` | Create a new room from TEMPLATE |
| `room list` | List all rooms with status and phase |
| `room show <id>` | Display full room state |
| `log append <id> --actor ... --message ...` | Append entry to room log |
| `handoff create <id> --room ... --to ... --task ... [--kind implementation\|discovery]` | Create a task handoff to a peer; supports `--constraint` and `--acceptance-criterion` for task-level positive spec (repeatable); `--kind` sets handoff type (default: implementation) |
| `handoff list [--room <room-id>]` | List handoffs, optionally filtered by room |
| `handoff show <id>` | Display full handoff details |
| `handoff claim <id> --by <peer-id>` | Claim an open handoff (open → claimed) |
| `handoff block <id> --by <peer-id> --reason "..."` | Block a claimed handoff (claimed → blocked) |
| `handoff complete <id> --by ... --summary ... [evidence opts]` | Complete a claimed handoff (claimed → completed); use `--task-criterion-cover <index>:<evidence>` and `--room-criterion-cover <index>:<evidence>` to map each acceptance criterion to evidence (required for approval when criteria are defined) |
| `handoff brief <id>` | Generate a derived execution brief for workers |
| `handoff room-memory <id>` | Suggest room memory updates from a terminal handoff (`handoff list` shows both execution status and review state; `handoff room-memory` suggestions are approval-gated — completion results are not propagated to room context until explicitly approved) |
| `handoff review <id>` | Review completion evidence for a completed handoff (contract-aware: surfaces validation, invariant, non-goal, and failure-mode prompts when a task contract is defined) |
| `handoff approve <id> --by <peer-id> [--note "..."]` | Record approval of a completed handoff. Reviewer must have `type: reviewer` in the peer registry and must not be the handoff assignee or completer (self-review is disallowed). |
| `handoff request-changes <id> --by <peer-id> --note "..." --must-address "..." [--must-address "..."]` | Record change request on a completed handoff. `--must-address` is required and repeatable; each item is a specific requirement the rework must address. Same reviewer authority rules apply as for `approve`. |
| `handoff rework <id> --by <peer-id> [--to <peer-id>]` | Create follow-up handoff from a changes_requested review |
| `handoff wiki-suggest <id>` | Suggest wiki updates from a completed handoff cycle (read-only; does not modify wiki files) |
| `handoff dispatch-plan <id>` | Derived dispatch allocation recommendation (fresh_session / reuse_existing_session / wait_for_existing_assignment / cannot_allocate) |
| `handoff dispatch <id>` | Execute dispatch — create fresh tmux session or reuse eligible session |
| `handoff unblock <id> --by <assignee> --note "..."` | Resume a blocked assignment without erasing its blocker history |
| `handoff supplement-evidence <id> --by <completer> --note "..." [coverage options]` | Add evidence before review; `--refresh-contract` requires renewed coverage after contract changes |
| `task run --request-id <key> --message "..." --cwd <path>` | Atomically prepare a task, then dispatch once; repeating the key does not launch another worker |
| `room memory <id> [options]` | Update room operational memory fields; use `--phase <phase>` to set lifecycle phase manually |
| `room contract <id> [options]` | Set room-level constraints and acceptance criteria (positive spec); use `--constraint`, `--acceptance-criterion`, `--clear-constraints`, `--clear-acceptance-criteria` |
| `room discovery <id> [options]` | Update room discovery/planning artifacts |
| `room readiness <id>` | Derived readiness assessment for next action |
| `init` | Initialize orchestrator directory structure |
| `doctor [--core] [--runtime tmux-claude]` | Check core readiness and optional runtime readiness |
| `peer add <id> --type ... --cwd ...` | Register a peer |
| `peer list` | List registered peers |
| `peer show <id>` | Show peer details |
| `peer remove <id>` | Remove a peer |
| `peer update <id> [options]` | Update peer fields |
| `session list` | List runtime sessions |
| `session show <id>` | Show session state |
| `session upsert <id> [options]` | Create/update manual records; managed attempts permit heartbeat updates, not binding/status reset |
| `session release <id>` | Clear an assignment only after worker-stop and runtime checks; managed sessions cannot be reset through generic upsert |
| `session checkpoint <id> --event <event> [--note "..."]` | Create derived session checkpoint artifact |
| `session bootstrap <id>` | Create derived session bootstrap artifact |

---

## Status

**Revision 1 — identity and boundary cleanup.** The room / handoff / review / dispatch loop works, tmux-backed Claude Code dispatch is the current reference deployment, and the repo is already usable for real operator-driven workflows.

This is still early software. The public surface is being cleaned up so the core can stand on its own while the existing 24/7 Telegram + tmux + Claude Code deployment keeps working.

### What Is Not Included Yet

- New in-repo Telegram bot adapter (polling and message routing for users who do not already run their own Telegram bridge)
- Plugin packaging or marketplace integration
- Full MCP server implementation
- Multi-peer coordination protocol
- Any CI/CD or deployment configuration

These are out of scope for Revision 1.

---

## License

MIT. See [LICENSE](LICENSE).

Scoped hierarchy control is available through `orchctl org`: real child delegation, lead evaluation/rework, CTO integration/team rework, shared budgets and linked room events. See [execution guide](docs/cto-harness.md#hierarchical-control) and [requirement status](docs/요구사항정의서.md). Host agents provide judgments; offline control tests do not establish live model quality.

`orchctl host` adds a bounded model-output protocol for natural-language CTO planning, scoped lead judgments and lead-cycle dispatch through the existing adapters. [Host protocol](docs/cto-harness.md#host-model-protocol) documents schema, authority and stop/resume contracts. Authored mock decisions validate the connection, not model reasoning quality.
