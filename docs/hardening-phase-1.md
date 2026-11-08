# Hardening phase 1: product, task, and state identity

Baseline: the pre-publication revision of 2026-09-16.

This change fixes path/record identity before evaluating Karajan's efficiency.
It does not complete the session lifecycle or prove any benefit from AI use.
The original checkout and live operating state are not migrated by this work.

## Changes

### Generated commands and execution directories

Worker brief and bootstrap commands now carry the absolute Python executable,
product CLI, resolved state root, and task identity. The product virtualenv is
preferred if available; otherwise the CLI's current Python is used. There is
no dependency on a `.venv` in the worker's project or on pre-existing shell
variables. Hook exports, bootstrap subprocesses, and worker launch commands
carry the same resolved state root explicitly.

Dispatch rejects relative execution directories and conflicting room, peer,
or selected session directories. Reuse also observes the exact pane's cwd,
including a second check under its allocation lock. It does not send a blind
`cd` into an existing worker conversation. A live process can still move after
an observation: this is not a process-isolation guarantee or a launch handshake.

Generated session IDs are validated before runtime creation, including when a
long task ID is truncated next to a hyphen.

### Checkpoint identity and publication

New checkpoints have a versioned, structured metadata header. Bootstrap,
idle-snapshot, and cleanup share a reader that compares session, handoff, and
room IDs separately and exactly. The intended lookup priority stays session,
then handoff, then room; it is not an experiment isolation policy by itself.

Legacy generated checkpoints remain readable when their section identities
are unambiguous. Filename-only, contradictory, malformed, or unsafe records
are ignored, not guessed from a prefix or arbitrary prose. Existing checkpoint
files are not rewritten or deleted.

Publication writes and fsyncs a temporary file, then creates a hard link to a
new destination. Existing records are never replaced. Repeated or concurrent
same-second events receive unique suffixes. Symlink/non-regular destinations
are rejected. Filesystems without hard-link support fail explicitly rather
than falling back to an overwrite.

### Archive source and Git identity

The CLI pins one configured state root for the report, validation, source
rehash, archive bundle, and session marker. A same-ID decoy inside the product
repository is not consulted when external state is configured.

Git inspection uses the session's absolute execution cwd, and reports/bundles
record that cwd. Repository-selecting `GIT_*` environment variables must not
redirect the inspection. External-state sessions with missing or invalid cwd
are rejected. Legacy product-local sessions/reports keep narrowly scoped
compatibility; there is no silent product-repository fallback for external
state. Archive still preserves source task files and operating records.

Git evidence currently means HEAD plus clean/dirty status, not a hash of every
uncommitted file. Two different dirty worktrees can still have the same evidence.

## Verification

The existing baseline suite passed 422 tests before modification. New regression
tests were first run to expose the failures, then repeated after the fixes.
Red/green JUnit logs are kept outside the public source tree because they contain
machine-local paths.

Final local verification on 2026-09-16:

| Run | Result |
| --- | --- |
| Unmodified baseline | 422 passed |
| Updated full suite | 527 passed, 20.17 seconds |
| Updated suite, reverse test-file order | 527 passed, 20.28 seconds |
| Whitespace/error check | `git diff --check` clean |

The two generated-instruction worker flows fail against the unchanged baseline
copy (relative Python path in the brief; stale state root through bootstrap)
and pass against this change, including the downstream archive checks.
These durations measure tests, not agent efficiency.

The end-to-end fixture copies product code into a temporary directory, creates
a separate task Git repository and external state directory, and starts a real
fake-worker subprocess with a deliberately wrong inherited state root. The
worker follows the generated brief or bootstrap instructions verbatim. It
claims a task, writes a known arithmetic result, records completion evidence,
and exits. A separate reviewer identity reviews/approves; checkpoint, bootstrap,
archive-report, and archive then run as real CLI subprocesses. Decoy state and
the task result are checked for unintended changes.

This exercises the CLI/process boundary, not real tmux dispatch or an AI model.
The fake worker does not measure coding quality. Self-approval rejection is an
identity gate, not authentication of independent people or model instances.

Unit runtime calls are mocked. A test fixture rejects accidental direct tmux,
Claude, or Codex subprocesses. It is a test tripwire, not a security sandbox for
arbitrary shell scripts. The approval-gate fixture now restores its changed
storage globals so later tests do not inherit them.

Run from a dedicated checkout with the development dependencies installed:

```sh
karajan_test_state=$(mktemp -d)
KARAJAN_STATE_ROOT="$karajan_test_state" python -m pytest -q -p no:cacheprovider
```

To repeat the end-to-end regression against an older source checkout, set
`KARAJAN_TEST_PRODUCT_SOURCE` to that checkout and run
`tests/test_external_worker_flow.py`. The source is only read and copied;
commands execute against temporary fixtures, not that checkout's live state.

## Remaining gates before an efficiency experiment

This list records the phase-1 checkpoint. Phase 2 addresses the implementation
items and isolated runtime smoke; see `hardening-phase-2.md` for current behavior
and the remaining real-AI evaluation boundary.

1. Common synchronization across all session/state updates, not only reuse;
   recovery from partial multi-file writes.
2. Distinct allocation, confirmed start, completion, safe session release, and
   failed-attempt retry. A completed task is not evidence that a live terminal
   can safely accept a new task.
3. Rework policy inheritance and required-fix evidence; approval tied to the
   exact version of the acceptance criteria used for completion.
4. A deliberately isolated real-runtime smoke test, then a small real-AI trial.
   Model, tools, review opportunities, budgets, and prior context must be
   controlled; failures and human interventions must stay in the measurements.

Do not describe phase 1 as production-ready, fully recovered, fully race-free,
or proof that Karajan is faster than an agent working without it.
