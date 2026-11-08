# Hardening phase 2: recovery, contracts, and command boundaries

This follows phase 1 on the same isolated worktree. It does not migrate the
operator's original checkout, YAML state, or live tmux sessions.

## What changed

### State mutations

Cooperating writers use a root-scoped thread lock and stable cross-process
`flock`. A fsynced undo journal records original bytes and permissions before
each write. A durable commit marker distinguishes a completed transaction from
one to undo. The next cooperating operation recovers a crashed transaction
before reading state. Nested commands join the same transaction; caught nested
failures cannot silently commit a partial operation.

Handoff mutations, room changes, peer changes, log updates, initialization,
archive validation/bundle/marker, and pipeline preparation participate. Session
allocation/callbacks use short transactions; no root lock is held waiting for a
child that needs to report startup. Optional wiki suggestions run after commit
and cannot undo approval if they fail.

This is cooperative file isolation, not a database server or security sandbox.
Direct file edits bypass the protocol. Terminal commands and worker edits are
not rolled back. Empty directories can remain after rollback. Journal corruption
fails closed rather than guessing recovery. Lock/journal files must not be
manually deleted while another process is operating.

### Execution lifecycle

Allocation, command delivery, child startup acknowledgement, child exit, and
release are separate events. Each attempt has a unique token and history.
Dispatch cannot claim an AI has started merely because tmux accepted a command.
The launcher refuses a stale/already-claimed token, reports process IDs and exit
status, and retains failed attempts for inspection.

`session release` clears a binding only after checking process/runtime state.
A live AI is not an idle shell, even after its task has been marked complete.
A dead pane with a confirmed stopped attempt can be released without being
reused. A released attempt permits a fresh retry without erasing history.
Unknown process state, including a launcher lost in the spawn/ack gap, blocks
automatic recovery and requires operator inspection. PID liveness is an
observation, not a proof of process identity across host reboot/PID reuse.
The existing per-session exclusive claim file is deliberately retained; a
dispatch killed before cleanup can leave that claim behind. It needs operator
inspection before manual removal. It is distinct from the stable root-wide
transaction lock, which must not be deleted to bypass a running writer.

### Review and rework

Completion stores the exact acceptance/validation/must-address contract and
the room's contract revision. Approval compares both the snapshot and each
coverage row's text/index/evidence. Changing or removing a criterion cannot make
old evidence apply to a new criterion at the same index. Missing evidence keeps
approval blocked; completion itself still permits partial coverage.

Rework inherits execution policy but starts with an empty child-work ledger and
no old completion or review evidence. Unknown required policy values fail
closed. Every requested fix needs explicit coverage before approval.

`handoff supplement-evidence` requires the original completer, an unreviewed
completed task and a note. It records before/after history. An explicit contract
refresh requires current coverage again. A new evidence revision invalidates
prior adversarial-review evidence. Reviewed records remain immutable through
this command. `handoff unblock` requires the assignee and a note and preserves
blocker history.

Peer roles govern reviewer rules, not the literal name `cto`. These are local
identity/role gates, **not authentication of independent people or models**.
An operator with direct state/CLI access can impersonate another local peer.

### Retry and configuration

`task run --request-id <key>` commits preparation once. Repeating the same key
and payload returns the existing task without launching another worker; changing
the payload is rejected. After runtime failure, inspect the existing handoff and
explicitly dispatch/recover it. Calls without a request key intentionally create
new tasks; generated IDs include a random suffix to avoid same-second clashes.

Known config switches require real YAML booleans. Quoted `"false"` no longer
enables auto-launch, registration or wiki suggestions by Python truthiness.
Malformed worker settings fail closed, including in the standalone launcher.

## Verification and repeatability

Final local verification on 2026-09-16:

| Check | Result |
| --- | --- |
| Full suite | 658 passed, 26.90 seconds |
| Reverse test-file order | 658 passed, 26.82 seconds |
| Real isolated tmux smoke | 12 checks passed, including exec failure/dead-pane retry |
| Python compile check | Passed |
| `git diff --check` | Clean |
| Original checkout | Still clean at the pre-publication baseline of 2026-09-16 |

The real tmux test first exposed a gap hidden by mocks: `display-message` can
return success with empty output for a vanished target. The fixed presence
check uses a validated all-pane inventory and exact IDs; observation errors do
not count as absence. The regression failed before this correction and the
entire suite plus real retry flow passed after it. Machine-specific JUnit logs
and runtime transcripts are retained outside the source tree.

Regression tests cover contract drift, rework policy, missing fix evidence,
simultaneous writers, interrupted transactions, interrupted recovery, duplicate
launch commands, stale attempt tokens, early child acknowledgement, stopped
worker release, dead-pane retry, and partial task creation.

Real CLI subprocesses additionally exercise request-changes → rework → block →
unblock → completion → denied approval → evidence supplement → approval while
checking the original task remains unchanged.

The opt-in runtime smoke script creates a copied product, separate Git task,
external state and a dedicated tmux socket with no user config. A fake worker
follows the generated assignment. It checks startup ACK, completion, refusal to
release a live worker, refusal of self-approval, independent approval, exit,
archive and release. It calls no model API and never uses the default tmux server.
An extended path also forces executable startup failure, removes only the test
pane, releases the confirmed stopped attempt, and retries the same task while
checking the prior failed attempt remains in history.

```sh
python scripts/smoke_isolated_runtime.py --tmux /absolute/path/to/tmux
```

Unit test durations are not AI efficiency measurements. This change does not
prove Karajan improves coding quality, speed, cost, or user effort.

## Before an efficiency comparison

1. Freeze this product revision and task snapshots. Use a fresh task checkout,
   external state root, runtime namespace and model conversation for every arm.
   Disable cross-trial checkpoints, shared memories and persistent worker reuse.
2. Start with a small real-AI pilot, not a claimed benchmark score. Confirm each
   arm can finish and that cost/time/human-intervention records are available.
3. Match model version, tools, budgets and review opportunities. If Karajan gets
   more independent review, either give the baseline the same review budget or
   name that difference as part of the treatment and report its cost.
4. Score unseen tests and review defects before inspecting arm labels. Keep
   startup failures, timeouts, recovery attempts and human help in the results.
5. Separate one-shot tasks from rework/failure-recovery tasks. Report completion
   rate and quality first, then paired time/cost differences and uncertainty.

Remaining boundaries: no model quality test yet; no automatic repair of unknown
or orphaned child processes; archive Git evidence is HEAD plus dirty state,
not a complete fingerprint of uncommitted files; no authenticated multi-user
review boundary. These limits must remain explicit in portfolio claims.
