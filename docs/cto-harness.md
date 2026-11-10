# CTO execution harness: task, org and host

This guide explains how to run work through Karajan's command line:

- **Single task** (`orchctl task`): one contract, one worker and one independent reviewer, with file-based evidence checks and rework. Use it for simple work.
- **Hierarchical control** (`orchctl org`): a CTO, team leads and small members working on linked rooms and handoffs, with allocation review, member and team inspection, CTO evaluation and rework.
- **Host model protocol** (`orchctl host`): the same `org` actions, proposed by models one bounded turn at a time and applied by the core.
- **CLI worker adapter**: Claude Code CLI or Codex CLI as a subprocess, behind explicit opt-in and identity and version gates.

Read the [기획서](기획서.md) (product purpose and role responsibilities) and the [요구사항 정의서](요구사항정의서.md) (requirements and their status) first. Project-wide design and acceptance follow [KJ-GATE-001](요구사항정의서.md#project-first-acceptance). The commands below are implementation evidence for their own scope; they do not establish the full cross-team allocation, reallocation and linked-Room workflow, which is the first gate before any cost, speed or quality comparison. Offline mechanics show control and verification, not model quality.

## Roles, inputs and identities

- The host agent, meaning the agent or operator that receives the user's request and calls `orchctl`, writes the inputs below; the user does not fill in a form. For `task` it writes the contract and decides the capabilities and whether design judgment is needed; for `org` the CTO writes the goal plan; for `host` the host agent gives a natural-language request and the CTO model writes the plan. Agents own interpretation, proposals and judgment. Karajan never invents goals, teams or acceptance criteria: it stores the contract, selects eligible peers, calls adapters, checks the actual artifacts, enforces review, rework, authority and budgets, and reports the evidence.
- Every actor is a registered peer (`peer add`) and is listed in a policy file, and both must allow it: a peer whose registry status is not `available`, or that has `available: false` in the policy, is not selected. `available` and `remaining_minutes` are operator-supplied snapshots, not live presence, quota or subscription balance; refresh them before preparing work.
- Selection follows capabilities and policy order. A `model` label in a policy is metadata and never ranks peers.
- `--by` names the acting peer. Karajan checks that peer's role and scope but trusts the ID; it is not an authentication system.
- IDs of requests, teams, tasks, turns and peers use lowercase letters, digits and hyphens, 1 to 64 characters, with no leading or trailing hyphen. Child handoff IDs are built from their parents' IDs and must fit the same limit, so keep IDs short.
- The examples use the peer IDs `dot` (CTO), `dot-reviewer` (independent reviewer), `implementer`, `dev-lead`, `design-lead`, `dev-member` and `design-member`. They are example IDs; use your own.

Run every command from the checkout root, with a state root outside the checkout, as in the [quickstart](quickstart.md):

```sh
export KARAJAN_STATE_ROOT="$HOME/.karajan/state"
.venv/bin/python orchctl init
.venv/bin/python orchctl peer add implementer --type worker --capabilities implement,test
.venv/bin/python orchctl peer add dot-reviewer --type reviewer --capabilities review,design
```

## Single task flow

`examples/cto/request.yaml` and `examples/cto/policy.yaml` are complete inputs; replace `cwd` with an existing absolute directory. (`orchctl task run` is a separate path for the tmux reference runtime: it creates a room and a handoff and dispatches them in one step; see `orchctl task run --help`. The flow below does not use it.)

- **Request.** Required: `request_id`, `message`, `cwd`, `acceptance_criteria`, `validation` and `evidence_checks`. Optional: `capabilities`, `constraints`, `non_goals`, `open_questions`, `risk` (`low` or `high`) and `judgment` (`true` or `false`). Each evidence check names a relative artifact `path`, asserts `contains` (non-empty text) or `sha256` (64 lowercase hex characters), and points to 1-based `criterion` and `validation` indexes. Together the checks must cover every criterion and every validation step.
- **Policy.** `limits` (`max_dispatches` and `max_minutes` at least 1, `max_reworks` at least 0) and `workers` in order of preference, each with `peer`, `capabilities` and explicit `available` and `remaining_minutes`. A worker is eligible only if its `remaining_minutes` is at least `max_minutes`.

```sh
.venv/bin/python orchctl task prepare --request request.yaml --policy policy.yaml
.venv/bin/python orchctl handoff brief task-sample-impl
.venv/bin/python orchctl task execute task-sample-impl                    # disabled adapter: exit 2, nothing recorded
.venv/bin/python orchctl task execute task-sample-impl --adapter adapter.yaml   # add --allow-live for kind: cli
.venv/bin/python orchctl task report task-sample-impl
.venv/bin/python orchctl task verify task-sample-impl --by dot-reviewer
.venv/bin/python orchctl handoff approve task-sample-impl --by dot-reviewer --note 'Inspected evidence'
.venv/bin/python orchctl task report task-sample-impl                     # accepted: true, evidence_current: true
```

- `task prepare` creates room `task-<request_id>` and handoff `task-<request_id>-impl`; it never dispatches. The same input again returns `existing`, and changed input under the same `request_id` is refused. Open questions, or no eligible worker (`worker` or `specialist` peer with the requested capabilities) or independent reviewer (a `reviewer` peer with `review`, not the worker), return `needs_user` with exit code 2 and create no room.
- With `risk: high` or `judgment: true`, a peer with the `design` capability is also required, and the room gets a blocker that stops `task execute`. Record the design decision (`log append`, `room memory`), then clear it with `room memory ROOM --clear-blocker`. Karajan never calls a designer itself.
- **Adapters.** `kind: disabled`, the default, changes nothing and consumes no budget. `kind: offline-fixture` with `enabled: true` (`examples/cto/adapter-offline.yaml`) writes the listed files, refuses to overwrite existing ones, starts no process, uses no network or model, and labels its result as not a model. `kind: cli` runs a [CLI worker](#cli-worker-adapter).
- An adapter implements `WorkerAdapter.execute(work_order, attempt_id)` (`lib/cto_runtime.py`). The work order carries the handoff ID, peer, `cwd`, full task contract and remaining time. The returned result is untrusted: `task verify` accepts only a result with `status: success`, integer `exit_code: 0`, the same `attempt_id` and an `artifacts` list of relative paths, and then checks the files themselves.
- `task verify`, by the designated reviewer only, reads the actual artifacts, checks every assertion, records each file's SHA-256 and size with the current contract hash, and records completion with indexed coverage. It runs no commands and judges nothing beyond these assertions. If the room has its own acceptance criteria (`room contract`), verification stops, because file checks cannot cover them.
- `handoff approve` runs the checks again; a changed artifact or contract since verification blocks approval until `task verify` runs again. The worker can neither verify nor approve its own work.

## Rework and resume

```sh
.venv/bin/python orchctl handoff request-changes task-sample-impl --by dot-reviewer --note 'Reason' --must-address 'Concrete missing requirement'
.venv/bin/python orchctl handoff rework task-sample-impl --by dot-reviewer
.venv/bin/python orchctl task report task-sample-impl                  # rework_children: [task-sample-impl-rework-1]
.venv/bin/python orchctl task checks task-sample-impl-rework-1 --by dot-reviewer --checks revised-checks.yaml
.venv/bin/python orchctl task execute task-sample-impl-rework-1 --adapter revised-adapter.yaml
.venv/bin/python orchctl task verify task-sample-impl-rework-1 --by dot-reviewer
.venv/bin/python orchctl handoff approve task-sample-impl-rework-1 --by dot-reviewer --note 'Feedback checked'
```

- The designated reviewer supplies revised checks with `task checks` before `task execute`: checks can change only while the handoff is open and has no recorded attempt. They must cover every criterion and validation step again, plus every `must_address` item through a 1-based `must_address` index on a check.
- A source handoff gets one rework child; a second `handoff rework` is refused, and `task report` lists the child. The child starts without an attempt or verification and inherits the limits and the dispatch count. `max_reworks` bounds the rework depth.
- Each `task execute` records an attempt as `started` and reserves a dispatch before calling the adapter. Running it again returns the recorded attempt and never calls the worker again, also after a failure or an interrupted start. A failed or uncertain attempt shows `needs_decision: true` in `task report`. There is no reset command and no automatic retry; the CTO or user decides what happens next, for example a new request with a new `request_id`.
- `max_dispatches` counts reserved attempts, failures included. `max_minutes` counts from preparation; the CLI adapter also limits each call to the remaining time, but other adapters are not stopped by it. An exhausted limit stops `task execute` before any worker starts. tmux `handoff dispatch-plan` and `handoff dispatch` refuse a prepared task that has a recorded attempt or an exhausted budget. Handoffs without a task policy, such as those made with `handoff create`, have none of these limits.
- `task report` shows the attempt with its result or failure, verification and whether the evidence is still current, review, limits, dispatches used, rework lineage, blockers and `needs_decision`. For a goal with teams, use `org report`.

## Hierarchical control

`orchctl org` runs a goal through a CTO, team leads and small members. Handoffs it creates change only through `org` and `host` commands; direct handoff lifecycle, `task` and dispatch commands refuse them.

- **Goal (the CTO's plan).** `request_id`, `description`, `acceptance_criteria`, `validation`, `cwd`, `teams`, `interfaces` and `integration_checks`, plus optional `constraints`, `non_goals` and `invariants`, which are copied into every team and member contract. Each team has an `id`, its own `description`, `acceptance_criteria` and `validation`, a non-empty `scope` and `owned_files`, `covers_goal` (goal criterion indexes), `capabilities`, and optional `depends_on` and `max_dispatches`. Each interface has a `name`, an `owner` team, `consumers` (other teams, each listing the owner in `depends_on`) and a `contract`; write `interfaces: []` when there are none. Each integration check names a `criterion`, a `team` and a `path` that team owns, and asserts `contains`, `sha256` or `equals: {team, path}`. Every goal criterion needs a covering team and an integration check, and dependencies must be acyclic.
- **Policy.** `actors` and `limits`; `examples/host/policy.yaml` is a complete example. Each actor has `peer`, `roles` (`cto`, `lead`, `member`), `tier` (`judgment` or `small`), `capabilities`, `available`, `remaining_minutes` and an `adapter` config, used by `org execute` for members and by `host step` for the CTO and leads. The CTO is a `judgment` actor registered as a `reviewer`; leads are `judgment` actors registered as `worker`s with the `team-lead` capability; members are `small` actors registered as `worker`s. A `judgment` actor with role `member` is optional and is used only for a [member tier](#member-tier) request. Limits by default are `max_dispatches` and `max_minutes` (at least 1) and `max_member_reworks` and `max_team_reworks` (at least 0); see [Policy modes](#policy-modes).

```sh
.venv/bin/python orchctl peer add dot --type reviewer --capabilities review
.venv/bin/python orchctl peer add dev-lead --type worker --capabilities team-lead,dev
.venv/bin/python orchctl peer add dev-member --type worker --capabilities dev   # design-lead and design-member likewise
.venv/bin/python orchctl org prepare --file goal.yaml --policy organization.yaml --by dot
.venv/bin/python orchctl org brief goal-demo dev --by dev-lead
.venv/bin/python orchctl org allocation-review goal-demo dev --by dev-lead --file dev-allocation-review.yaml --note 'Observed scope, ownership, interfaces and dependencies'
# Only after a reported conflict: the CTO reallocates, then every lead reviews the new version.
.venv/bin/python orchctl org reallocate goal-demo --by dot --file reallocation.yaml --note 'Correct ownership for the reported conflict'
.venv/bin/python orchctl org delegate goal-demo dev --by dev-lead --file children.yaml
.venv/bin/python orchctl org execute CHILD --by dev-lead                  # add --allow-live for a CLI adapter
.venv/bin/python orchctl org inspect-member CHILD --by dev-lead
.venv/bin/python orchctl org review CHILD --by dev-lead --inspection inspection.yaml --accept --note 'Actual assertions inspected'   # or --reject
.venv/bin/python orchctl org inspect-team goal-demo dev --by dev-lead
.venv/bin/python orchctl org submit goal-demo dev --by dev-lead --inspection team-inspection.yaml --note 'Combined output checked'
.venv/bin/python orchctl org inspect-goal goal-demo --by dot
.venv/bin/python orchctl org evaluate goal-demo --by dot --inspection goal-inspection.yaml --note 'Integration accepted'   # or --rework-team design
.venv/bin/python orchctl org rework-team goal-demo design --by dot     # after a refusal that targets design
.venv/bin/python orchctl org report goal-demo
```

- `org prepare` creates goal room `goal-<request_id>`, team room `goal-<request_id>-<team>` for each team and one team-lead handoff per team. Leads and members are the first eligible actors in policy order. Preparation and delegation call no model, and the same input returns `existing`.
- **Allocation review.** Before any delegation, every lead reviews the whole versioned allocation, using `allocation.version`, `allocation.sha256` and `allocation.team_digest_bindings` from `org brief`. The receipt has `version`, `allocation_sha256`, `outcome` (`accept` or `conflict`), `checks` with one entry per team (`team`, `team_sha256` and public observations of `scope`, `ownership`, `interfaces` and `dependencies`) and `conflicts` (each with `id`, affected `teams` including the reviewer's own, `evidence` and `requested_change`). Core adds the reviewer and time and links the receipt in the goal and team rooms. A missing, stale, partial or conflicting review, or overlapping team files, blocks delegation.
- **Reallocation.** The CTO's proposal names the current `allocation_sha256`, `resolves` (exactly the recorded conflict IDs, listed in `org report` under `allocation.unresolved_conflicts`), `changes` (full contracts of the changed teams: `team`, `description`, `acceptance_criteria`, `validation`, `scope`, `owned_files`, `covers_goal` and `depends_on`) and the resulting `interfaces` and `integration_checks`. It creates a new allocation version and successor handoffs for the changed teams, keeps the old version, receipts, budgets and work records, and requires every lead to review the new version. It works only before any member is delegated; a change to work in progress must be escalated. A lead may report a remaining conflict again; no number of requests, and no silence, counts as agreement.
- **Members.** `children.yaml` is a list of member contracts: `id`, contract fields, `capabilities`, `covers_team` and `covers_validation` (team criterion and validation indexes), `evidence_checks` as in a task (covering the member's own criteria and validation) and an optional `rework_of`. Check paths declare the member's owned outputs; they must lie inside the team's `owned_files` (the lead's host contract lists exactly these paths) and must not overlap another active member's. Reading an input grants no ownership of it. `org delegate` prints the member handoff IDs (`<team handoff>-<id>`). Each member handoff runs through its own actor's adapter, at most once.
- <a id="member-tier"></a>**Member tier.** A member contract runs on a `small` actor by default; the lead is expected to split work until a small model can do each task. For a task that cannot be split that way, the lead may add `tier: judgment` and `tier_reason` (1 to 1000 characters: why it cannot be split). The task then goes to a `judgment` actor with role `member`, so this works only when the policy lists one. A small-tier request never falls back to a judgment actor, and a `tier_reason` without `tier: judgment` is refused. Core does not judge the reason. It stores the tier and the reason on the member handoff and in the assignment event of the goal and team rooms; a member handoff or event without `member_tier` is small. `org report` lists, under `member_tiers`, the assignments, accepted members and current handoffs of each tier, so that work done by a judgment-tier member is not counted as evidence about small models. The lead's `host` contract offers the two fields only when the policy has such an actor. (With an `options` policy, which this guide does not describe, the lead selects the member's model within the judgment options instead.) This is covered by `tests/test_member_tier.py` with authored fixtures only; no real model has made this choice.
- **Member review.** The assigned lead, never the member, inspects with `org inspect-member` and writes an inspection receipt (format below). Acceptance needs a finished successful attempt, passing current assertions, passing checks and no findings; rejection needs at least one finding. For rework the lead delegates a corrected contract with `rework_of: <rejected handoff>`, whose evidence checks assign `must_address` indexes covering every requested change (with a single requested change and no assignment, the first check covers it). The same input again returns the same successor. The refusal stays bound to the artifact version it inspected: if that artifact changes before the successor is created, delegation is refused.
- **Team submission.** `org submit` needs a separate team inspection (`scope: team`) of the combined output shown by `org inspect-team`: every team criterion and validation step through the accepted members that cover it, plus a `composition` check of the combined outputs, interfaces, reports and risks. If the combined output fails before submission, the lead can run `org revise-composition ROOM TEAM --by LEAD --inspection FILE --note ...` with a rework team inspection whose findings name failed requirements. It creates a successor team contract, keeps earlier member decisions as history and counts as a team rework.
- **CTO evaluation.** `org evaluate` needs the CTO's goal inspection (`scope: goal`) from `org inspect-goal`, covering every goal criterion and validation step, every team and the integration. Acceptance also runs the integration checks again; they read only artifacts in accepted team evidence. It then formally approves every team handoff on the strength of this recorded inspection; no approval document is generated. (A `delegate_required` handoff outside `org` still needs its adversarial review artifact; see the [approve gate policy](policy-delegate-required-approve-gate.md).) With `--rework-team TEAM`, the findings must cite that team's evidence and failed requirements, and `org rework-team` creates the team's successor handoff, for which the lead delegates fresh members. Acceptance inside a team never counts as acceptance of the whole goal.
- **Escalation.** `org escalate ROOM --team TEAM --by LEAD --note ...` pauses the goal for the CTO (`needs_cto`), and `org resume ROOM --by CTO --note ...` continues it; a `strict` policy also needs `--answer-to EVENT_ID`, the question's `event_id` printed by `org escalate`. `org escalate` by the CTO without `--team` asks the user (`needs_user`). Nothing resumes automatically, and without [user authority](#policy-modes) `org resume` refuses. A user question after acceptance is recorded as advisory and changes neither the status nor the acceptance.
- Root and team dispatch counters are reserved before every invocation and kept through all rework. A member's dependency evidence is bound when it runs; changed upstream evidence invalidates the dependent acceptance. `org report` shows status, `accepted`, `evidence_current`, members, integration, allocation, decisions and events. `org notifications` lists pending budget-exhaustion notices; Karajan does not deliver them to anyone.

`org review`, `org submit`, `org revise-composition` and `org evaluate` take one inspection format. Copy the target, hash, requirement IDs and source keys from the context that the matching inspect command prints:

```yaml
version: 1
scope: member                 # team for submit and revise-composition, goal for evaluate
handoff_id: <handoff_id>      # scope goal uses root_room: <room> instead
context_sha256: <context_sha256 from the inspect command>
conclusion: accept            # rework for --reject, revise-composition and --rework-team
checks:                       # exactly one entry per requirement in the context
  - requirement: criterion:1
    sources: [artifact:dev.txt, worker-report]
    observation: What was actually observed (1 to 1000 characters)
    passed: true
findings: []                  # for rework: id, requirement, sources, observation, requested_change
```

Every source in the context must be cited at least once, and each check must cite the sources mapped to its requirement: for a member, the artifacts of the evidence checks with that index and `worker-report` for the worker report; for team and goal inspections, `requirement_sources[requirement]`. Core adds the reviewer, time and reason, hashes the receipt, checks current evidence again and links the decision to both rooms. Later steps compare the saved receipt with the original room event, so a missing, stale, changed or wrong-target receipt cannot authorize acceptance, a successor or later aggregation. This compares Karajan's own records with each other; it is not a tamper-proof audit trail. Core never writes an inspection; only tests author them.

## Host model protocol

`orchctl host` (`lib/host_protocol.py`) runs one bounded model turn per call over the same `WorkerAdapter.execute(work_order, attempt_id)` interface. CTO and lead models propose actions; core validates each proposal and applies it as an `org` action. Members still run through their member adapters. A host embedding Karajan in Python can pass its own adapters to `host.step()`; from the command line, each CTO and lead actor gets an `adapter` config.

```sh
.venv/bin/python orchctl host prepare --file natural-request.yaml --policy organization.yaml --by dot
.venv/bin/python orchctl host contract host-demo --by dot
.venv/bin/python orchctl host step host-demo --turn root-plan --by dot --allow-live
.venv/bin/python orchctl host contract host-demo --team dev --by dev-lead
.venv/bin/python orchctl host step host-demo --turn dev-review-1 --team dev --by dev-lead --allow-live
.venv/bin/python orchctl host report host-demo
.venv/bin/python orchctl host confirm-stopped host-demo --turn TURN --by dot --confirmed-stopped --note 'Observed stop; inspected applied actions'
```

- **Seed.** Only `request_id`, which is also the session ID, `message` (1 to 1000 characters), `cwd`, and optional `constraints` and `open_questions`, as in `examples/host/request.yaml`. The policy is an `org` policy; `limits.max_lead_turns_per_cycle` (default 6, from 1 to 8) bounds a lead cycle. With open questions the session is `needs_user` and no turn runs.
- `host prepare` creates the goal room `goal-<request_id>` before planning (`trajectory_room`). `root_room` stays empty until a valid plan is applied; the plan then attaches the organization to the same room and keeps earlier events. An existing room with that ID is never adopted. Planning calls count toward the goal: its counters and deadline start at `host prepare`.
- `host contract` prints what the actor's model receives: the original request, actor profile, current contract, results and evidence, inspection contexts, observed artifacts with hashes and their first 4096 bytes as untrusted previews (a missing or unreadable artifact is reported as such and never passes acceptance), allowed actions, a closed JSON output schema, rules and a context token.
- `host step` checks the deadline and the actor's availability and `remaining_minutes`, reserves a dispatch (on the session before planning, then on the shared root and team counters) and calls the actor's adapter with a work order whose `cwd` is `<cwd>/.karajan-host-output/<session>/<turn>/`. The adapter's transport result follows the CLI result schema (`attempt_id`, `status`, `summary`, `artifacts`, `tests`, `risks`) and must name exactly one artifact, `decision.json` (at most 128 KiB), holding exactly `attempt_id`, `action`, `arguments` and `note`, a public reason of 1 to 1000 characters. The host checks the schema, role scope, attempt and context token; core then checks business rules, real evidence and authority again. Model output cannot change the goal's `request_id` or `cwd` or the operator's policy, and the seed's constraints are always kept.

| Role | Actions a model may propose | Scope |
|---|---|---|
| CTO before planning | `prepare(goal)`, `escalate` | Session owner; the goal is validated as in `org prepare` |
| CTO | `reallocate(proposal)`, `lead-cycle(team)`, `evaluate(inspection, optional rework_team)`, `rework-team(team)`, `escalate`, `resume(optional answer_to)`, `report` | Goal owner; approval still needs current integration evidence |
| Team lead | `allocation-review(receipt)`, `delegate(tasks)`, `execute(handoff)`, `review(handoff, accept, inspection)`, `submit(inspection)`, `revise-composition(inspection)`, `escalate` | Own team only; `execute` and `review` must name an active child of that team |
| Member | None; it runs its contract and returns the structured adapter result | Own handoff; no judgment or approval authority |

- A CTO `lead-cycle` asks the team's lead adapter for up to `max_lead_turns_per_cycle` turns. It returns after an allocation review, so that the CTO can coordinate the other leads, and stops at a submission, an escalation, an invalid or failed output, uncertainty or the limit. It never corrects or retries output. A failed member run is reported back to the lead, which must propose the rejection and a successor itself. There is no scheduler: the host requests every root turn explicitly.
- The turn record keeps the attempt, contract and schema, decision hash and path, adapter outcome and log references, and application state. Running the same turn ID again returns the recorded turn. A rejected proposal uses up its invocation, and a new turn ID is needed. A turn left `started`, `applying` or `stop_unproven` blocks new turns for that actor and team until `host confirm-stopped`, the CTO's statement that it checked that the process stopped; the command stops nothing, proves nothing and never replays the action. A preflight failure, such as a disabled adapter or a failed CLI gate, is recorded without using budget. A model's question to the user is never resumed automatically.
- Exit code 0 means the action was applied, not that the work succeeded: an applied `execute` can contain a failed member run, and an applied `lead-cycle` can have stopped early. Check the turn's `result`; `lib/hierarchy_sequence.py` (`require_completed`, `run_sequence`) does this for a host that drives turns.

`tests/test_host_protocol.py` drives the full two-team flow with authored mock model outputs, and Codex and Claude Code process mocks show that the CLI adapter transports the protocol. They show protocol and control mechanics only. The real-model runs used this protocol through the [single-team reference executor](executor.md); see [Evidence limits](#evidence-limits-and-public-room-records).

## CLI worker adapter

`lib/cli_worker.py` runs Claude Code CLI or Codex CLI once per attempt as a subprocess, without tmux. `examples/cto/adapter-cli.yaml` is a disabled template; in an `org` or `host` policy the same mapping goes under an actor's `adapter`.

| Key | Meaning |
|---|---|
| `kind: cli`, `enabled: true` | Both required; each live call also needs `--allow-live` on `task execute`, `org execute` or `host step` |
| `provider` | `codex` (default) or `claude`; no fallback provider |
| `binary` | Absolute path of the executable; no `PATH` lookup |
| `model` | Explicit model name; required for Codex, where it must be in the catalog receipt, optional for Claude Code; no fallback model |
| `timeout_seconds` | 1 to 3600 (default 300) |
| `preflight_receipt`, `preflight_max_age_minutes` | Codex: absolute path of a catalog receipt and its maximum age (default 60, from 1 to 1440) |
| `allowed_tools` | Tool patterns passed to Claude Code as `--allowedTools` |
| `cli_policy` | `official_latest` (default) or `pinned_readiness` |
| `pinned_readiness` | `{path, sha256}` of a pinned readiness receipt; setting it selects `pinned_readiness` |
| `billing_mode` | `api` (default) or `oauth_max` |
| `max_budget_usd` | Claude Code in `api` mode: required, above 0 and at most 100; refused for Codex and in `oauth_max` |
| `oauth_route`, `oauth_status_max_age_minutes` | `oauth_max` only: `{path, sha256}` of the route receipt and the maximum age of the status (default 60, from 1 to 1440) |

Any other key is refused: there are no arbitrary arguments, fallbacks or permission bypasses. The identity and version gate runs before an attempt or turn is reserved, so a failed check uses no budget, and again just before the launch.

- **Identity.** Karajan resolves the configured path, runs `--version` and hashes the resolved entrypoint; for a wrapper script the hash covers that file, not every executable it starts. For Codex, capture a catalog receipt first with `.venv/bin/python orchctl cli-preflight --binary /absolute/path/to/codex --output /absolute/new-receipt.json`. It sends only `initialize` and `model/list` to `codex app-server`, makes no inference call, does not log in, install or query the account, and refuses to overwrite an existing file. A missing, expired or mismatched receipt, or a model not listed in it, stops the call; capture a new receipt after every CLI update. The receipt shows the catalog that CLI reports, not entitlement or the newest server models. Claude Code has no catalog check.
- **`cli_policy: official_latest`.** For each check, Karajan requests the npm `latest` metadata of `@openai/codex` or `@anthropic-ai/claude-code` from `registry.npmjs.org` over HTTPS, with a unique URL and no-cache headers, ignoring proxy settings and refusing redirects. It accepts only HTTP 200 with a `Date` at most 120 seconds old (or 10 seconds ahead), no `Age`, the expected package name and a plain `X.Y.Z` version. The installed version must equal it, so older, newer, prerelease and build versions all stop, and the identity is checked again after the request. There is no opt-out, offline mode or cached answer, and the result reflects `latest` at the moment of the request. An attempt that is already recorded is returned without a new check.
- **`cli_policy: pinned_readiness`.** Claude Code only, at exactly `~/.local/share/claude/versions/2.1.302` with the SHA-256 in `lib/cli_pinned.py`, plus a hash-bound readiness receipt; its fields are listed in [executor.md](executor.md#requirements), and the repository has no command that writes it. Only an adapter's own config selects this mode; no environment variable does, and tmux dispatch always uses `official_latest`. Each adapter loads its own pinned context. Pinned calls make no network request and start no metadata process, and `DISABLE_AUTOUPDATER` and `DISABLE_UPDATES` must be `1` in the child environment. The single-team reference executor uses this mode.
- **`billing_mode`.** `api` passes `max_budget_usd` to Claude Code as `--max-budget-usd` and records the cost that Claude Code reports. Codex has no confirmed spending-limit flag, so time and dispatch limits are its only bounds. `oauth_max` is for an existing Claude Max login: Claude Code only, `pinned_readiness` required, no `max_budget_usd`, and none of `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_BASE_URL`, `CLAUDE_CODE_OAUTH_TOKEN`, `CLAUDE_CONFIG_DIR`, `CLAUDE_CODE_USE_BEDROCK`, `CLAUDE_CODE_USE_VERTEX` or `CLAUDE_CODE_USE_FOUNDRY` may be set. Its route receipt points to a hash-bound `auth status` observation that must show a claude.ai login with a Max subscription and the first-party provider, extra usage off, exit code 0, a stopped observation process and a fresh timestamp; the reference executor captures both receipts. The adapter never logs in or reads credential files, and neither mode verifies actual billing.
- **No automatic updates.** Karajan never installs, updates or downgrades a CLI or changes its release channel. When the gate fails, update through the provider's official installer or update command, then capture a new catalog receipt for Codex; any permission or terms an installer asks for are the operator's decision. Claude Code processes started by the adapter get `DISABLE_AUTOUPDATER=1` and `DISABLE_UPDATES=1`. Version and catalog checks run with a reduced environment that sets both and copies no API key variables. Global settings are not changed.
- **tmux and the standalone launcher.** tmux `handoff dispatch` and `lib/worker_launch.py` use the same `official_latest` gate for `worker.claude_bin`, which must be absolute; the default `claude` is refused. Dispatch checks before reserving the launch, and the launcher checks again before it starts Claude Code with `DISABLE_AUTOUPDATER=1`. If the gate blocks, the session stays recorded with `launch_status: degraded` and no model starts; a pane that already runs a worker gets no new prompt. `doctor` runs Claude Code only with `--version`, and `cli-preflight` only reads metadata. The gate covers processes that Karajan starts, not CLIs started elsewhere.
- **The call.** The work order goes to the CLI on stdin, without a shell. Codex runs as `exec [--model M] --skip-git-repo-check --ephemeral --ignore-user-config --sandbox workspace-write --json --color never --output-schema <file> --output-last-message <file> --cd <cwd> -`. Claude Code runs with `--print --output-format json --json-schema <schema> --no-session-persistence --permission-mode acceptEdits --permission-prompts none --no-chrome`, plus `--max-budget-usd`, `--model` and `--allowedTools` when configured. The prompt tells the worker to follow only the contract and not to delete files, commit, push, deploy, change credentials or make purchases; these are instructions, not enforced limits. Logs and the work order stay under `<state-root>/runtime/cto-invocations/`.
- **Results.** The timeout is the smaller of `timeout_seconds` and the remaining deadline; on timeout the process group gets SIGTERM, then SIGKILL, and the attempt fails with exit code 124. A nonzero exit, a malformed or mismatched result, a result over 5 MiB, failing reported tests and a timeout are failures and are never retried. If `allowed_tools` is set without `Bash`, a `Bash(...)` pattern or `Agent`, a result that reports tests fails. Reported tests stay claims until independent assertions and review check them.
- **Child processes.** Karajan samples the CLI's descendants with `/bin/ps` during and after the call and stops any that remain. If it cannot prove that they stopped, the attempt stays `started` with `stop_unproven` and is never treated as a success or retried. Sampling can miss a process that detached and exited between samples (`coverage: sampled; setsid-before-sample gap`), so it does not prove on its own that every process was owned and stopped; the reference executor adds its own process-group audit. In a `strict` goal a member result also needs `descendants.observed: true`; an adapter that starts no process reports `{observed: true, seen: 0, stopped: [], remaining: [], final_sample: not_applicable, coverage: no subprocess spawned}`, as the offline fixture does.

Only the pinned Claude Code mode with `oauth_max`, inside the reference executor, has run with real models. `official_latest`, `billing_mode: api` and Codex are exercised only with subprocess mocks.

## Policy modes

A goal keeps the modes it was prepared with; Karajan never upgrades, resets or migrates saved goals or receipts.

- **`budget_mode`.** `legacy` (default) enforces the root `max_dispatches` and `max_minutes`, each team's `max_dispatches` (default: the root value), `max_member_reworks` and `max_team_reworks`. `overall` uses only the root `max_dispatches` and `max_minutes` for all judgment and member calls; team counts are recorded but not limited, and rework is bounded only by these root limits. A policy that combines `overall` with a rework cap or a team `max_dispatches` is refused rather than silently ignored. In both modes budgets count calls and time, not money. In `overall` mode an exhausted budget is recorded as a budget stop (see `org notifications`), never as a model rejection or a quality decision.
- **`failure_policy`.** `legacy` (default) lets the lead respond to a failed member run inside the goal. `strict` stops at the first failure: after a failed or uncertain member run, or a host turn that did not finish cleanly (not `applied`, or a `lead-cycle` that ended other than at an allocation review or a submission), no further member run, CTO turn or lead turn starts in that session or goal, and this is checked before any adapter is created. Only the child running inside the current `lead-cycle` may proceed while its parent turn is applying; a saved `applying` turn allows nothing after a restart. A strict stop is neither acceptance nor permission to resume. Choose `strict` explicitly for new goals.
- **`user_authority: true`** (a boolean), together with `failure_policy: strict` and an actor with role `user`, lets that actor answer the CTO's question to the user. There is no `orchctl` command for the answer: a host records it in Python with `lib.hierarchy.user_directive(..., reply_to=<question event>)` and resumes with `resume_goal(..., user_answer=<directive id>)`. The answer closes the question without resetting budgets and without a quality decision (`quality_decision: not_performed`). Without user authority, `org resume` refuses a goal that waits for the user; that decision needs a new goal.
- **Inspection projection version.** When core reserves a member run it records `inspection_projection_version: 2`; a record without the field reads as version 1. The version fixes which worker-report fields appear in the member inspection context; version 2 adds the read-back fields `readback_observations`, `post_apply_readback`, `negative_readback_envelope` and `negative_review_eligible` when the result has them. A saved receipt is always checked against its own version and is never rewritten or re-hashed.

## Evidence limits and public room records

Every `org` and `host` event gets one ID and is stored in the goal room's state and log; team events are also appended to the team room's log, so the goal room and the team rooms form one linked trajectory. An event records its kind, actor, time, rooms, handoff, references (attempts, artifacts, receipts) and a short public `reason` of 1 to 1000 characters. Longer model-written text, such as a task description, stays in the handoff contract and the event `details`. Private reasoning, raw model output and CLI stdout and stderr are not copied into rooms; CLI logs stay in the runtime directory as diagnostics. Logs never authorize a transition, because commands read the YAML state. Whether these records meet the project-wide requirement, including allocation meetings, reallocation and independent confirmation by the affected leads, is judged against [KJ-AC-008](요구사항정의서.md#project-first-acceptance).

- **Offline tests.** `tests/test_cto.py` and `tests/test_cto_runtime.py` cover the task path: preparation and its stops, forged completion, omitted artifacts, failed assertions, changes after verification, crashes and nonzero exits, uncertain or repeated execution, budgets, dispatch replay, refusal and rework. `tests/test_hierarchy.py` runs a development and design goal with four member executions (failure, lead rejection and rework, acceptance and submission, CTO integration refusal, design-only rework and final acceptance) and tests authority, dependency, budget, deadline and uncertainty guards. Test-authored judgments and mock results show control mechanics, not agent performance.
- **Real models.** Real-model evidence has two sources. First, the [single-team reference executor](executor.md) runs the public `host prepare`, `host step` and `org report` commands, with every role on the CLI worker adapter in pinned mode behind the executor's provider bridge, and requests turns one by one rather than through `lead-cycle`. With Opus as CTO and team lead and Haiku as the worker, runs on 2026-10-24 and 2026-10-28 reached acceptance, each with 9 CLI sessions and 17 of 17 hidden external checks passed. Second, one small two-team goal was run through the general `host` path on 2026-11-10 with the `official_latest` gate, Opus as CTO and leads and Haiku as members, turns requested one by one ([record](experiments/two-team-live.md)): with judgment roles unable to execute code the CTO declined to accept and its escalation was not recorded, and with `python3` allowed the goal reached acceptance.
- **Not verified with real models.** Reallocation after a conflict, `lead-cycle`, member and team rework, a lead's `judgment`-tier member choice, question-resume and Codex as a provider are shown only with authored mock outputs, subprocess mocks or offline fixtures. `billing_mode: api` has run live only as a per-call cap on a signed-in CLI, not with an API key, and Codex has not run live. A few accepted runs of small tasks prove neither general model quality nor KJ-GATE-001.

Earlier revisions of this guide are in the git history.
