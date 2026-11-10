# Karajan documentation

Start with the [project README](../README.md), then follow the
[Quickstart](quickstart.md). Contributors read [AGENTS.md](../AGENTS.md) (Korean)
first.

- Language: EN = English, KO = Korean, mixed = both languages in the text (main
  language in parentheses).
- Status: current = describes present behavior; if it disagrees with the code and
  tests, the code and tests win. historical = a dated record, kept as written; it
  may describe older behavior.

## Guides (how to use)

| Document | What it is | Language | Status |
| --- | --- | --- | --- |
| [quickstart.md](quickstart.md) | Step-by-step core walkthrough: state root, room, handoff, evidence, review, rework, approval; then the optional tmux reference runtime | EN | current |
| [cto-harness.md](cto-harness.md) | Running `task`, `org` and `host` work: inputs, commands, inspection receipts, rework and resume; the CLI worker adapter (Codex, Claude Code) and its gates (absolute binary, latest or pinned version, `--allow-live`); policy modes and evidence limits | EN | current |
| [executor.md](executor.md) | Single-team reference executor (macOS only): what it is, requirements, how to run, what acceptance requires, stops and resume, verification record | EN | current |

## Design and rules (current)

| Document | What it is | Language | Status |
| --- | --- | --- | --- |
| [architecture.md](architecture.md) | Bird's-eye view, structure diagram, codemap, invariants and the boundaries between the core, the three execution paths and transports | EN | current |
| [architecture-decisions.md](architecture-decisions.md) | Decision records: abandoned approaches (wiki auto-write, aggressive session reuse, stored derived state) and locked roadmap boundaries (GC audit V1/V2/V3) | mixed (mainly KO) | current |
| [worker-lifecycle.md](worker-lifecycle.md) | Worker launch lifecycle in the tmux runtime (`reserved → starting → running → stopped/failed → release`) and the intended policy for ephemeral, warm and persistent workers | EN | current |
| [session-cleanup-policy.md](session-cleanup-policy.md) | Reference for the read-only session cleanup report in `lib/session_cleanup.py` (Python API only): recommendation tokens and what the operator does for each | EN | current |
| [sub-handoff-format.md](sub-handoff-format.md) | How a team lead splits a handoff into sub-tasks and reports results (sub-agent → team lead → CTO); the team-lead bootstrap points to this file | EN | current |
| [policy-delegate-required-approve-gate.md](policy-delegate-required-approve-gate.md) | Approval gate for `delegate_required` handoffs: required evidence, adversarial review artifact, role boundaries, known limits | EN | current |

## Product (Korean)

| Document | What it is | Language | Status |
| --- | --- | --- | --- |
| [기획서.md](기획서.md) | Product plan: purpose ("small models do small jobs well"), the CTO → team lead → member structure, handoffs and rooms | KO | current |
| [요구사항정의서.md](요구사항정의서.md) | Requirements: the first acceptance gate KJ-GATE-001 (KJ-AC-001 to 008) and requirements KJ-001 to KJ-010 with their current status and evidence | KO | current |

## Experiments

Dated records of real-model runs. A record holds conditions, counts, outcomes, limits and the
problems found; raw run records stay outside the repository. Each revision is added as a new
section. A published revision is changed only to correct an error, and the change is listed in
that revision.

| Document | What it is | Language | Status |
| --- | --- | --- | --- |
| [experiments/two-team-live.md](experiments/two-team-live.md) | One small two-team goal run through the general `orchctl host` path with real models; rev 1 (2026-11-10) | EN | dated record |
| [experiments/two-team-live.ko.md](experiments/two-team-live.ko.md) | The same record in Korean | KO | dated record |

## History

Past issues, debates and hardening notes, kept as records. They may describe
older behavior.

| Document | What it is | Language | Status |
| --- | --- | --- | --- |
| [hardening-phase-1.md](hardening-phase-1.md) | Hardening phase 1 (verified 2026-09-16): product, task and state identity fixes, with test evidence and the remaining gates | EN | historical |
| [hardening-phase-2.md](hardening-phase-2.md) | Hardening phase 2 (verified 2026-09-16): state transactions, worker launch lifecycle, review and rework contracts, retry and config checks | EN | historical |
| [issue-handoff-completion-protocol-gap.md](issue-handoff-completion-protocol-gap.md) | Issue (2026-04-21, updated 2026-04-25): workers stopped after a chat report without running `claim`/`complete` | mixed (mainly KO) | historical |
| [issue-team-lead-delegation-not-enforced.md](issue-team-lead-delegation-not-enforced.md) | Issue (2026-04-25): team-lead delegation was only advisory and drifted into direct implementation; led to `delegate_required` | mixed (mainly KO) | historical |
| [issue-v2-session-archive-rework-churn.md](issue-v2-session-archive-rework-churn.md) | Issue (2026-04-26): why the V2 session archive work needed repeated rework rounds (rework-1 to rework-5), and the lessons | EN | historical |
| [gc-audit-design-debate.md](gc-audit-design-debate.md) | Debate notes (2026-04-23) between Codex and the CTO Claude session on idle-session cleanup; set the read-only V1 `room gc-audit` rules that `lib/gc_audit.py` cites | EN | historical |
| [agent-debate-records.md](agent-debate-records.md) | Rules for recording agent design debates, and Debate 001 (room-level GC audit) | EN | historical |
| [executor-history.md](executor-history.md) | Original development record of how the executor was moved into this repository and extended | mixed (mainly EN) | historical |

Code refers to some of these files by path: `lib/init.py` (quickstart.md),
`lib/bootstrap.py` (sub-handoff-format.md), `lib/session_cleanup.py`
(session-cleanup-policy.md) and `lib/gc_audit.py` (gc-audit-design-debate.md).
Rename them only together with the code.
