# CTO execution harness — leaf and hierarchical control

Read [기획서](기획서.md) and [요구사항 정의서](요구사항정의서.md) first. `org` now connects scoped CTO → judgment team lead → small member control over existing rooms/handoffs. The leaf commands below remain appropriate for simple work. Host agents own goal interpretation, proposals and judgment; the control layer enforces contracts, authority, current artifacts and budgets. Offline mechanics do not prove real model quality.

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
Dot can use this structured report to explain this leaf work order to the human. For multiple teams use `org report`, which aggregates current integration evidence (KJ-005/KJ-010).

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

## Hierarchical control

Dot writes a root goal YAML (`description`, `acceptance_criteria`, `validation`, `cwd`, `request_id`, `teams`, `integration_checks`). Each team includes `id`, its concrete contract, `covers_goal`, capability requirements and optional `depends_on` / `max_dispatches`. Every root criterion needs a current artifact assertion (`contains`, `sha256`, or cross-team `equals: {team, path}`). Dependencies must be acyclic.

Policy has `actors` and `limits`. Each actor explicitly supplies `peer`, roles (`cto`, `lead`, `member`), `tier` (`judgment` or `small`), capabilities, availability, remaining_minutes and optional member adapter configuration. Existing registered peers must also be available. A lead must have `team-lead`; CTO must have official reviewer authority. Limits are positive `max_dispatches`, `max_minutes` and nonnegative `max_member_reworks`, `max_team_reworks`. Role selection is capability-based, not a model brand ranking. These allowance snapshots require operator refresh; they are not live subscription discovery.

```sh
python orchctl org prepare --file goal.yaml --policy organization.yaml --by dot
python orchctl org brief goal-demo dev --by dev-lead
python orchctl org delegate goal-demo dev --by dev-lead --file children.yaml
python orchctl org execute CHILD --by dev-lead
python orchctl org review CHILD --by dev-lead --reject --note 'Concrete defect'
# A corrected child spec names rework_of: CHILD; same input resumes it.
python orchctl org delegate goal-demo dev --by dev-lead --file corrected-children.yaml
python orchctl org execute SUCCESSOR --by dev-lead
python orchctl org review SUCCESSOR --by dev-lead --accept --note 'Actual assertions inspected'
python orchctl org submit goal-demo dev --by dev-lead --note 'Current child proofs accepted'
# After other teams submit, CTO can refuse a specific team even if local checks passed.
python orchctl org evaluate goal-demo --by dot --rework-team design --note 'Interface mismatch'
python orchctl org rework-team goal-demo design --by dot
# Team lead delegates fresh children, evaluates and submits the new team handoff.
python orchctl org evaluate goal-demo --by dot --note 'Current integration assertions and judgment accepted'
python orchctl org report goal-demo
python orchctl org escalate goal-demo --team dev --by dev-lead --note 'Need CTO judgment'
python orchctl org resume goal-demo --by dot --note 'Recorded CTO decision'
# CTO escalation without --team records needs_user; no automatic resume is provided.
```

Child specs are a YAML list with `id`, concrete contract, capabilities, `covers_team`, `covers_validation`, evidence_checks and optional rework_of. Root constraints/non-goals/invariants propagate to teams and children; team rework feedback is supplied to child work orders. Active file ownership must not overlap. Every actual child is separately persisted and dispatched through its configured member adapter. Preparation/delegation do not call a model. Disabled adapters consume no budget. CLI invocation requires existing explicit opt-in plus `--allow-live`; never create credentials or fallback automatically.

Member review accepts actual artifacts only after a terminal successful attempt and current assertions. Internal acceptance is separate from formal CTO approval. Submitted teams must cover all team criteria/validation using real, currently accepted child IDs. Integration reads only those artifacts, checks cross-team assertions, and requires a CTO public judgment. Existing independent-review artifact gates still apply. Scoped commands block direct lifecycle/verification/dispatch bypass; local peer IDs are trusted operator identities, not a new security/authentication system.

Root and team dispatch counters are reserved before invocation and persist through all rework. Failed or uncertain started attempts are never implicitly repeated. Dependency proof hashes are bound at execution; changed upstream evidence invalidates dependent acceptance. Team and root rooms share structured event IDs with actors, short public reasons, handoff/attempt/artifact references. Raw model reasoning and stdout are excluded from these events. Logs alone cannot authorize a transition.

Run `tests/test_hierarchy.py` for the development/design offline scenario and guards. Four mock member executions demonstrate failure → lead rejection/rework → internal acceptance/submission → CTO integration rejection → design-only rework → final approval. Mock results and manual judgments are not agent performance evidence. Tests also cover forged/missing evidence, authority, dependency mutation, shared/root/team limits, deadline, uncertainty and idempotent resume.

The host model protocol below connects CTO/team-lead judgment adapters to these scoped commands. No perpetual agent scheduler or implicit retry is provided. No live model, authentication, billing, deployment or schedules were changed. Semantic validators, visual QA and real allowance observations need separate authorized implementation/validation. Budgets bound calls/time, not a monetary hard cap.

## Host model protocol

`lib/host_protocol.py` adds a bounded host turn over the existing `WorkerAdapter.execute(work_order, attempt_id)` interface. Dot supplies only a natural-language seed (`request_id`, `message`, `cwd`, optional constraints/open_questions) and explicit actor policy. CTO planning and team-lead judgments come from the model's returned decision artifact; core never invents plans or evaluates semantic quality as a fake agent. An embedding host can inject its WorkerAdapter, or CLI users can configure each CTO/lead actor with the existing opt-in CLI adapter. Member execution remains the existing org/member adapter path.

```sh
python orchctl host prepare --file natural-request.yaml --policy organization.yaml --by dot
python orchctl host contract demo --by dot
python orchctl host step demo --turn root-plan --by dot             # disabled by default
# With existing explicitly enabled actor adapters and separate live authorization:
# python orchctl host step demo --turn root-plan --by dot --allow-live
python orchctl host contract demo --team dev --by dev-lead
python orchctl host report demo
# After actual uncertain-process inspection, CTO attests the stop, without invoking a model:
python orchctl host confirm-stopped demo --turn TURN --by dot --confirmed-stopped --note 'Observed stop and inspected existing actions'
```

`host contract` returns version/session/actor/role/team, root/team handoff references, original user request, actor profile, current contract/result/evidence context, bounded artifact previews (first 4096 bytes), actual hashes, allowed action arguments, a closed JSON output schema and a context token. Artifact previews are untrusted data. Raw provider stdout/private reasoning stays outside public room events.

Two schema layers remain distinct: existing CLI `RESULT_SCHEMA` returns `attempt_id/status/summary/artifacts/tests/risks` for adapter transport. The sole artifact is `decision.json`, containing exactly `attempt_id`, `action`, `arguments`, `note`. The inner schema is closed and role-specific; nested goal/team/member contracts carry required acceptance/validation/coverage/assertion fields. The host validates its supported schema subset and core revalidates business rules, real evidence and authority. Notes are public reasons of 1..1000 characters, not private reasoning. Plan identity/cwd and operator policy cannot be replaced by model output.

| Role | Permitted model actions | Authority |
|---|---|---|
| Initial CTO | prepare(goal), escalate | Original session owner; goal fields validated and seed constraints preserved |
| Root CTO | lead-cycle(team), evaluate(optional rework_team), rework-team(team), escalate, resume, report | Root owner only; formal approval still needs current integration proof |
| Team lead | delegate(tasks), execute(handoff), review(handoff, accept), submit, escalate | Assigned team only; execute/review must name its active real child |
| Small member | Existing work contract and structured adapter result | Executes its child; no host judgment or formal approval authority |

A CTO `lead-cycle` invokes the assigned judgment-tier lead adapter for up to `max_lead_turns_per_cycle` (default 6, configurable 1..8) distinct turns. Each model output selects the next permitted action. The cycle stops at submission, escalation, invalid/failed output, uncertainty or its limit; it does not auto-correct rejected output or create retries. Member failures return observations to the lead, which must explicitly propose rejection and a successor contract. A host requests each root turn explicitly; there is no unbounded root polling/agent scheduler.

Both judgment and member invocations consume shared root/team counters and the original root deadline. Initial CTO planning usage transfers to the created root, preserving the session start time. Runtime records persist exact attempts, schemas/context, decision hashes, adapter outcome/log references and action application state. Same turn/input observes prior state and never re-invokes. `started`/`applying` without terminal confirmation blocks fresh turns in that scope. `confirm-stopped` is a trusted CTO/operator attestation after actual stop/state inspection; the command neither kills a process nor proves it stopped. It never replays the uncertain action. Model-requested user escalation is not auto-resumed. No new permissions, monetary hard caps or credential handling were added.

`tests/test_host_protocol.py` distinguishes authored mock model outputs from the earlier direct fixture transition test. It verifies natural-request planning, full two-team reject/rework trajectory, CTO→bounded lead cycle→member dispatch, role/cross-team/schema restrictions, stale context, budget stops, uncertain resume and model-requested user decisions. Codex and Claude process mocks verify that the existing CLI transports the nested protocol without a real subprocess/model call. Mock-authored plans and judgments demonstrate protocol/control mechanics; real decomposition, review quality, visual/semantic acceptance and provider/login behavior require separately authorized live validation. Native app-specific host UI integration is not supplied by this CLI/API layer.

`examples/host/request.yaml` and `policy.yaml` are complete seed/actor examples; replace the placeholder cwd and register matching peers. All adapters default to disabled. For a separately authorized CLI connection, set that actor's adapter to `{kind: cli, enabled: true, provider: codex, timeout_seconds: 300}` with explicit absolute `binary`, `model` from that CLI catalog, and absolute `preflight_receipt`. Claude additionally requires an explicit `max_budget_usd`; Codex does not have a verified monetary hard cap. `--allow-live` gates each requested host/member CLI path. This documentation does not authorize a live invocation or configure credentials.


### Explicit CLI identity and catalog provenance

CLI adapters no longer select a binary through PATH. Choose an absolute executable path, then capture a new receipt before authorizing inference:

```sh
python orchctl cli-preflight --binary /absolute/operator-selected/codex --output /absolute/new-catalog-receipt.json
```

This command checks existence/executable status, resolved entrypoint, actual `--version` and entrypoint SHA256, then invokes only app-server initialize/model-list. It records timestamp, pagination/query parameters, returned models, CLI path/version and zero inference calls. It does not log in, install, query account balance, or authorize execution. Existing output files are preserved. A wrapper fingerprint covers that entrypoint, not every packaged native executable.

Configure `binary`, explicit `model`, `preflight_receipt`, and optionally `preflight_max_age_minutes` (default 60, allowed 1..1440). Execution checks receipt identity/version/hash, catalog provenance, freshness and requested model **before reserving a host/task dispatch**; the adapter rechecks before launching. Missing, stale or mismatched receipts and absent models stop without fallback. Refresh into a new receipt after CLI updates. No version/model is permanently treated as latest. Claude uses an explicit absolute path too; Codex-specific catalog verification is not supplied for Claude.

Actor `available` and `remaining_minutes` are operator-configured selection/allowance values. They are not an observed subscription balance or proof that a model will accept a call. Host contracts explicitly expose this distinction; receipts/results mark subscription observation as not performed.


### Mandatory latest regular CLI release

Every configured Codex/Claude CLI preflight now performs a live HTTPS request to the provider's official npm package `latest` endpoint before reserving a dispatch. The adapter performs it again immediately before process launch. Binary identity/version is observed from the explicit executable, never inferred from PATH. Identity is checked again after the online request to reject a changed path/version/fingerprint. Installed version must **equal** the freshly returned version; older, newer, prerelease/build/nightly versions all stop. No version is hardcoded and there is no opt-out, provider fallback, automatic updater or offline authorization from a saved receipt. Model selection and organizational roles are unchanged.

Sources: `https://registry.npmjs.org/@openai%2Fcodex/latest` and `https://registry.npmjs.org/@anthropic-ai%2Fclaude-code/latest`. Queries use a unique URL plus `Cache-Control: no-cache, max-age=0`; only HTTP 200 from that exact HTTPS URL is accepted. TLS verification uses system trust; redirects and environment proxy settings are not accepted. Metadata must name the expected official package, contain a regular three-part semantic version, have a response Date within 120 seconds (at most 10 seconds ahead), and absent/zero Age. No local cached response authorizes a later call. Lookup/time/freshness/identity/version failures stop before inference; the caller must update through the official supported installer and refresh a model catalog receipt. A returned official CDN response is the latest-channel authority at its observation instant; a release can change immediately afterward. A completed/uncertain previous invocation remains observable without launching another call.

OpenAI's official repository documents npm, Homebrew and standalone installers: https://github.com/openai/codex . For an npm install the supported update route is `npm install -g @openai/codex@latest`. Claude's official setup docs document `claude update` for native installs and `npm install -g @anthropic-ai/claude-code@latest` for npm installs: https://code.claude.com/docs/en/setup . Claude calls its newest regular release channel `latest`; its named `stable` channel deliberately lags roughly a week and is not the newest release. This gate uses latest with prerelease rejection, not the lagging channel. The installed native Claude can be checked against the regular npm release metadata; model catalog verification remains Codex-specific.

Updates are explicit maintenance, never a model worker's responsibility: failures block execution. Package-manager/installers may replace/remove files, request privileges or terms; this harness cannot assume approval for those actions. This change does not grant deletion/auth/payment permissions.


### Legacy tmux and direct worker-launch coverage

All model-spawning entrypoints share `cli_latest.preflight_cli`: CTO CLI adapters (host planning/lead/member and flat task execution), tmux dispatch `_launch_worker` used by both new/reused sessions, and standalone `worker_launch.py`. Dispatch checks before worker attempt reservation/send-keys. The standalone launcher checks before claiming, then checks again immediately before `Popen`, comparing the selected identity too; it prints safe CLI provenance. Direct invocation cannot bypass the gate. An already running worker is rejected rather than receiving a fresh prompt. Metadata-only doctor `--version` and cli-preflight app-server model-list are not model-execution entrypoints.

Legacy `worker.claude_bin` must be an explicit absolute executable path. The old relative default `claude` now blocks at the shared gate; no operational config/auth/schedule is modified automatically. Existing launcher command construction remains pure and does not itself authorize execution. A successful dispatch allocation can still report degraded worker launch after the latest gate blocks, following the existing lifecycle semantics; no model process starts in that case.

Automatic official updating is **not implemented**. A mismatch stops and requires explicit maintenance using the official supported installer/update command; an installer needing file deletion, new privileges, legal terms or payment must stop for the required authorization. Neither adapters nor launcher silently update, downgrade, install, change release-channel settings or fall back. Claude child processes and read-only metadata checks receive `DISABLE_AUTOUPDATER=1` for this invocation to prevent ambient background updates; global settings are preserved. Already running processes are not stopped or upgraded by this patch. This is mandatory latest verification for new Karajan-started model processes, not management of independently started shells/processes.
