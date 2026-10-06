# Current CTO execution harness — single-work-order component

**Scope/status: this is an implemented single-work-order execution component, not the complete hierarchical Karajan harness.** Read the authoritative [기획서](기획서.md) and [요구사항 정의서](요구사항정의서.md) first. The product requires CTO team decomposition, strong-judgment team leads delegating to smaller workers, team-lead evaluation/rework, CTO multi-team integration/rework, and linked team/overall room trajectories. These are not implemented end-to-end by the commands below. This guide must not be used as evidence that KJ-001 through KJ-010 are all satisfied.

The implemented contract, adapter, at-most-once invocation, file evidence checks and leaf rework/reporting can be reused. Missing connections include team/child work-order execution, hierarchical model/capability assignment, distinct internal team acceptance, multi-team integration and linked room event records. The CLI prompt currently prohibits other billable workers, and the new verifier refuses room-level acceptance: both need scoped integration before this path can represent the intended hierarchy. These are recorded gaps, not permission to silently bypass limits or alter code.

`dot` interprets the user request, decomposes it when necessary, selects capabilities,
and decides whether design/review is warranted. A request YAML is dot's output,
not a questionnaire the human must fill in. The harness does not autonomously
invent goals, teams or acceptance criteria. It persists the contract, selects
eligible peers, delegates via a small adapter seam, collects results, checks
artifacts, enforces review/rework and produces an evidence report.

## Input and setup

Use an external `KARAJAN_STATE_ROOT`, `orchctl init` and registered worker/reviewer
peers. `examples/cto/request.yaml` and `policy.yaml` show the complete input.
Replace cwd with an existing absolute directory. Required fields are request_id,
message, cwd, acceptance_criteria, validation and evidence_checks. Checks use
relative artifact paths and `contains`/`sha256` assertions, with 1-based criterion
and validation indexes covering every required item. Optional fields are
capabilities, constraints, non_goals, open_questions, risk and judgment.

Policy lists peers in preferred order with capability sets, explicit availability,
remaining_minutes and limits. Model labels are metadata, never quality rankings.
Sol/Astra/Claude may be configured as replaceable choices. Both policy and registry
must allow a peer. These are operator/runtime-supplied snapshots, not live presence
or subscription discovery. The caller must refresh allowance before preparation.

## Command flow

```sh
export KARAJAN_STATE_ROOT=/absolute/external/state
python orchctl init
# Register peers matching policy.yaml, then dot writes the concrete request.
python orchctl task prepare --request request.yaml --policy policy.yaml
python orchctl handoff brief task-sample-impl
python orchctl task execute task-sample-impl                  # disabled: returns 2
python orchctl task execute task-sample-impl --adapter adapter.yaml
python orchctl task report task-sample-impl                   # collect/inspect result
python orchctl task verify task-sample-impl --by dot-reviewer  # independent checks
python orchctl handoff approve task-sample-impl --by dot-reviewer --note 'Inspected evidence'
python orchctl task report task-sample-impl                   # accepted + fresh evidence
```

Preparation never dispatches. Same ID/input returns existing state; changed input
is rejected. Unresolved questions/availability return `needs_user` without a room.
Simple tasks use one implementation worker and dot's independent reviewer role.
High risk/deep judgment selects a design-capable peer and blocks the room. Dot
gets/records the design decision with existing room memory/log commands, then
explicitly clears the blocker. Automatic design calls are intentionally absent.

`execute` defaults to disabled. An explicitly enabled offline-fixture config is available for local tests.
The offline fixture adapter writes new fixture files without overwriting existing files, calls no process/network/model, and labels output as fake. A separate CLI adapter is implemented with Codex as the current default and Claude selectable. This provider default is not an organizational-role policy. The live CLI adapter implements `WorkerAdapter.execute(work_order, attempt_id) -> result`.
No provider credentials were configured and no model invocation was performed. `model` metadata does not change the existing Claude reference launcher.

Result contract: status=`success`, integer exit_code=0, matching attempt_id,
relative artifacts list, summary. Work order includes peer, cwd, handoff ID and
full task contract. The adapter owns execution; the harness owns state/evidence.
A returned result is untrusted. `verify` reads actual artifacts, checks assertions,
records SHA-256/size and current contract hash, then uses existing completion API
to record indexed coverage. Approval requires designated independent verification
and reruns file checks; modified artifacts/contracts invalidate previous proof.
Arbitrary command execution is not part of this verifier. Additional validator
kinds need a deliberate implementation; unsupported room criteria stop verification.

## Rework and resume

```sh
python orchctl handoff request-changes HANDOFF --by dot-reviewer \
  --note 'Reason' --must-address 'Concrete missing requirement'
python orchctl handoff rework HANDOFF --by dot-reviewer
python orchctl task report HANDOFF     # find recorded child ID
python orchctl task checks CHILD --by dot-reviewer --checks revised-checks.yaml
python orchctl task execute CHILD --adapter revised-adapter.yaml
python orchctl task verify CHILD --by dot-reviewer
python orchctl handoff approve CHILD --by dot-reviewer --note 'Feedback checked'
python orchctl task report CHILD
```

Revised checks must cover every must_address index in addition to original criteria.
Rework resets invocation/verification records and preserves limits/count lineage.
A source gets only one child; repeated requests stop and point to that child.
`report` includes runtime result/failure, verification, evidence freshness, approval,
limits, consumed executions, rework lineage, blockers and needs_decision.
Dot can use this structured report to explain this leaf work order to the human. It does not aggregate team results or establish whole-goal acceptance (KJ-005/KJ-010).

The harness reserves `started` under the existing state transaction before calling
an adapter. Repeating execute returns the recorded invocation and never calls the
worker again, including failed/uncertain starts. Report/review are read/decision
paths, not implicit re-execution. Unknown starts and worker failures require a
CTO/user decision; there is no automatic retry of side effects. Reference dispatch
also refuses a task with a recorded adapter invocation, preventing mixed-runtime
replay. An operator must confirm a stopped invocation before adding recovery logic;
this increment deliberately does not implement a blanket reset switch.

`max_dispatches` counts reserved allocations (failure consumes a slot), inherited
along rework lineage. `max_minutes` is a preparation-to-allocation deadline; it does
not cancel an already running worker. `max_reworks` bounds reviewed rework depth.
Budget exhaustion stops before execution. Billing, quota discovery, forced process
cancellation, multi-team scheduling/merge and live model benchmarking are absent.
Existing tasks without a CTO policy retain prior behavior.

## Offline evidence

`tests/test_cto.py` and `tests/test_cto_runtime.py` cover contract preparation,
selection, questions/design stop, independent proof, forged completion, omitted
artifacts, failed assertions, post-verification mutation, worker crash/nonzero exit,
uncertain/duplicate resume, cross-runtime replay, budget and review refusal/rework.
The workspace `evidence/run_harness.py` runs the real CLI through disabled stop,
fake execution, duplicate resume, pre-verification refusal, verification, review
changes, revised work, approval and final report. It creates a fresh external state
directory for each run, retains CLI exit/output and verified file hashes, and makes
zero model calls. This demonstrates control/verification, not model intelligence.

## Live CLI adapter (implemented; not live-tested)

Installed CLI help was checked with `codex-cli 0.150.1` and Claude Code `2.1.288`.
`examples/cto/adapter-cli.yaml` defaults to disabled and provider=codex. A deliberate
one-invocation opt-in uses an enabled copy of that config plus:

```sh
python orchctl task execute HANDOFF --adapter enabled-cli.yaml --allow-live
```

No auth files are read by Karajan. The CLIs handle their existing login/authentication.
Codex uses `exec`, ephemeral execution, workspace-write sandbox, ignore-user-config
(auth still uses the CLI's normal auth store), JSONL logs and schema-constrained final
output. Claude uses print/JSON/schema, no session persistence, transient acceptEdits,
permission-prompts=none, no browser and an explicit max_budget_usd. Default Claude
permission prompts are denied; optional allowed_tools can permit specific tool
patterns for that invocation. No bypass or persistent permission changes are made.
Models are optional explicit names. There is no automatic provider/model fallback.

The adapter sends the structured contract via stdin (no shell interpolation),
collects local stdout/stderr/work-order paths and parsed result/test evidence, and
uses the existing at-most-once invocation ledger. Exit failure, malformed output,
wrong attempt, reported failing tests and timeout are recorded as failures without
retry. Timeout is the smaller of configured 1..3600 seconds and remaining CTO
wall-clock allowance. On timeout it terminates then kills the CLI process group.
Unknown starts retain the existing conservative resume/decision behavior.

Codex help exposes no confirmed dollar-cap option: the harness enforces time and
allocation counts, not a monetary ceiling. Supplying max_budget_usd for Codex is
rejected rather than implying enforcement. Claude requires a positive configured
max_budget_usd and passes the CLI flag; actual subscription billing semantics are
not verified. Existing login availability and provider behavior require a separately
authorized live check. Worker-reported test results remain claims until independent
artifact assertions/review verify their relevant outcomes. Mock subprocess tests
exercise both CLI protocols end-to-end without models or auth access.


## Evidence limits and public room records

Current fixture/CLI mock tests verify leaf execution, evidence checks, refusal and
rework behavior. They do not prove the hierarchical acceptance scenario in the
requirements. Team-internal accept/rework and CTO formal approve are distinct;
`reviewer` peer type alone does not implement the team-lead evaluation loop.

Room/log primitives are reusable, but the current path does not maintain linked
team/overall room trajectories. Raw CLI stdout/stderr are runtime diagnostics,
not public minutes and not a request for private chain-of-thought. Future room
events must select public instructions, observations, artifacts, checks and
brief decision reasons, with references to related contracts/attempts/rooms.
