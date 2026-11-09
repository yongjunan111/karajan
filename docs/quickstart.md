# Quickstart

This guide is the full version of the [README Quick start](../README.md#quick-start).
It takes one task from start to finish with the core only: you create a Room,
delegate the work with a Handoff, record completion evidence, review it, ask for
rework and approve the result. No model, tmux or messaging service is involved.
You run the worker and reviewer commands yourself.

The last section covers the optional tmux reference runtime, which runs
interactive Claude Code workers in tmux sessions.

## Requirements

- Python 3.11 or later
- PyYAML 6.0 or later, the only runtime dependency
- A Unix-like OS. Verified on macOS; native Windows is not supported.
- [uv](https://docs.astral.sh/uv/) is the recommended installer. It is not required.

The tmux reference runtime needs more; see
[Optional: tmux reference runtime](#optional-tmux-reference-runtime).

## 1. Install

```bash
git clone https://github.com/yongjunan111/karajan.git
cd karajan
uv sync --frozen --no-dev
```

This creates `.venv/` in the checkout and installs the locked PyYAML version from
`uv.lock`. `--no-dev` leaves out the development tools (pytest). uv uses the Python
version in `.python-version` (3.12).

Without uv, use any Python 3.11+ interpreter that has PyYAML 6.0+, and run the
commands below with it instead of `.venv/bin/python`.

Run every command in this guide from the checkout root. `orchctl` is a script in
the checkout, not a command on your `PATH`.

## 2. Choose a state root

Karajan keeps all task state as YAML files under one directory, the state root.
Keep it outside the checkout:

```bash
export KARAJAN_STATE_ROOT="$HOME/.karajan/state"
```

Set this variable in every shell where you run `orchctl`. If it is unset, Karajan
uses `.orchestrator/` inside the checkout; that location is kept for compatibility.
For a throwaway trial, use a temporary directory instead, for example
`export KARAJAN_STATE_ROOT="$(mktemp -d)"`.

In this guide, `<state-root>` means the directory in `KARAJAN_STATE_ROOT`.

## 3. Initialize the state root

```bash
.venv/bin/python orchctl init
```

`init` creates the state root and anything missing in it. Running it again leaves
existing files unchanged.

```text
<state-root>/
  config.yaml            # settings
  peer_registry.yaml     # registered workers and reviewers
  active_programs.yaml   # programs (groups of rooms)
  rooms/TEMPLATE/        # template for new rooms
  handoffs/              # one YAML file per handoff
  runtime/               # sessions/, dispatches/, bootstrap/, checkpoints/
```

With an external state root, `init` writes a minimal `config.yaml`. All options
are described in `.orchestrator/config.example.yaml` in the checkout.

## 4. Check core readiness

```bash
.venv/bin/python orchctl doctor --core
```

`--core` runs only the checks the core needs: Python and PyYAML, the state root
layout, the peer registry and `config.yaml`. A warning that the peer registry has
no peers is expected at this point. The command exits with status 1 if a core
check fails.

`orchctl doctor` without options also reports tmux and Claude Code readiness, as
warnings. `--runtime tmux-claude` turns those into failures.

## 5. Create a room

A Room is the workspace for one task. It holds the goal, constraints, completion
criteria and current situation, plus an append-only log.

```bash
.venv/bin/python orchctl room create auth-fix \
  --name "Fix auth error" \
  --goal "Return 401 when a protected API is called with an expired token"
```

Room, handoff and peer IDs use lowercase letters, digits and hyphens, up to 64
characters.

## 6. Set constraints and completion criteria

```bash
.venv/bin/python orchctl room contract auth-fix \
  --constraint "Keep normal login behavior unchanged" \
  --acceptance-criterion "A regression test returning 401 for expired tokens passes"
```

Both options can be repeated. Each call replaces the whole list it sets.

## 7. Check the room

```bash
.venv/bin/python orchctl room show auth-fix
```

`room show` prints the room state and a handoff summary derived from the handoff
files. The room state is stored in `<state-root>/rooms/auth-fix/state.yaml` and
the log in `<state-root>/rooms/auth-fix/log.md`.

The README Quick start ends here. The next steps delegate the work and review it.

## 8. Register a worker and a reviewer

A peer is a named identity in `<state-root>/peer_registry.yaml`.

```bash
.venv/bin/python orchctl peer add auth-worker --type worker
.venv/bin/python orchctl peer add auth-reviewer --type reviewer
.venv/bin/python orchctl peer list
```

In this walkthrough you act as both. Only the assigned peer can claim and complete
a handoff. Only a peer of type `reviewer` can approve or request changes, and
never on a handoff assigned to it or completed by it. These are local identity
checks, not authentication: anyone with access to the CLI or the state files can
act as any peer.

## 9. Create a handoff

A Handoff assigns one piece of work: who does it, what to do and what evidence to
report when it is done.

```bash
.venv/bin/python orchctl handoff create auth-fix-impl \
  --room auth-fix \
  --to auth-worker \
  --task "Make protected API routes return 401 for expired access tokens" \
  --validation "Run the auth regression tests" \
  --non-goal "Do not change the login flow" \
  --priority high
```

`--validation` adds a step the worker must report evidence for. `--non-goal`
records what must not be done, for the reviewer to check. Other contract options
include `--scope`, `--constraint`, `--acceptance-criterion`, `--invariant` and
`--failure-example`; see `handoff create --help`.

Inspect the handoff:

```bash
.venv/bin/python orchctl handoff show auth-fix-impl
.venv/bin/python orchctl handoff brief auth-fix-impl
```

`handoff show` prints the handoff YAML, which is the authoritative record.
`handoff brief` renders the instructions a worker receives: room context, the
contract, the evidence to report and the exact `claim` and `complete` commands.
The brief is derived and changes nothing.

## 10. Claim and complete the work (as the worker)

A worker would do the work at this point. This walkthrough changes no code; the
file names and evidence below are example text.

```bash
.venv/bin/python orchctl handoff claim auth-fix-impl --by auth-worker

.venv/bin/python orchctl handoff complete auth-fix-impl \
  --by auth-worker \
  --summary "Expired access tokens now get 401" \
  --file src/auth/middleware.py \
  --verification "Auth regression tests passed" \
  --validation-cover "1:Auth regression tests passed" \
  --room-criterion-cover "1:test_expired_token_returns_401 passed"
```

A cover option links evidence to one contract item as `<index>:<evidence>`,
counting from 1:

- `--validation-cover` for validation steps
- `--task-criterion-cover` for the handoff's acceptance criteria
- `--room-criterion-cover` for the room's acceptance criteria
- `--must-address-cover` for rework items (step 13)

Completion is the worker's report, not approval. The recorded evidence is a
claim for the reviewer to check, not proof.

## 11. Review the result (as the reviewer)

```bash
.venv/bin/python orchctl handoff review auth-fix-impl
```

The review packet lists the contract, the evidence recorded for each item and
review signals such as missing coverage. It records nothing.

## 12. Request changes

The reviewer finds a missing case:

```bash
.venv/bin/python orchctl handoff request-changes auth-fix-impl \
  --by auth-reviewer \
  --note "Expired refresh tokens are not covered" \
  --must-address "Return 401 for expired refresh tokens and add a regression test"
```

If the result had been acceptable, the reviewer would approve it instead, as in
step 14. A handoff gets only one review outcome.

## 13. Rework

Rework does not reopen the reviewed handoff. It creates a new handoff with the
same task contract plus the must-address items:

```bash
.venv/bin/python orchctl handoff rework auth-fix-impl --by auth-reviewer
```

The new handoff is `auth-fix-impl-rework-1`. Its YAML records
`rework_of: auth-fix-impl`, and its brief has a Rework Delta section listing the
must-address items. It goes to the original assignee unless you pass `--to`.

The worker claims and completes it, with evidence for every item:

```bash
.venv/bin/python orchctl handoff claim auth-fix-impl-rework-1 --by auth-worker

.venv/bin/python orchctl handoff complete auth-fix-impl-rework-1 \
  --by auth-worker \
  --summary "Expired access and refresh tokens now get 401" \
  --file src/auth/middleware.py \
  --file tests/test_auth_expiry.py \
  --verification "Auth regression tests passed" \
  --validation-cover "1:Auth regression tests passed" \
  --room-criterion-cover "1:test_expired_token_returns_401 passed" \
  --must-address-cover "1:test_expired_refresh_token_returns_401 passed"
```

## 14. Approve

```bash
.venv/bin/python orchctl handoff approve auth-fix-impl-rework-1 \
  --by auth-reviewer \
  --note "Checked the refresh-token regression test"
```

`approve` refuses unless every validation step, acceptance criterion (handoff and
room) and must-address item has evidence recorded against the current contract.
Without the `--must-address-cover` option in step 13, for example, it fails with:

```text
Error: Cannot approve — must_address item(s) [1] remain uncovered; use --must-address-cover
```

Until a review outcome is recorded, the worker can add missing evidence with
`handoff supplement-evidence`. `approve` also refuses a peer that is not of type
`reviewer`, and a reviewer that is the handoff's assignee or completer.

Because this handoff continues an earlier one, `approve` also prints wiki
suggestions. They are read-only hints; no wiki files are written.
`handoff wiki-suggest <handoff-id>` shows them again.

## 15. Check the record

```bash
.venv/bin/python orchctl handoff list --room auth-fix
.venv/bin/python orchctl room show auth-fix
```

Both handoffs are `completed`: the original with review `changes_requested`, the
rework with `approved`. The room log, `<state-root>/rooms/auth-fix/log.md`, has
an entry for each change: room creation, contract, each handoff's creation,
claim and completion, the change request, the rework and the approval.

## 16. Clean up

Karajan has no command that deletes rooms or handoffs; they remain as the record
of the work. `peer remove <peer-id>` removes a peer. If you used a throwaway state
root, delete that directory.

## Optional: tmux reference runtime

The tmux reference runtime runs interactive Claude Code workers in tmux sessions.
The core steps above do not need it. In the author's setup, Telegram reaches these
workers through an external bridge; that bridge is not in this repository.

Other execution paths: for Claude Code or Codex CLI workers run as subprocesses
without tmux, see the [CTO execution harness](cto-harness.md). For the separate
single-team reference executor (macOS only), see [executor.md](executor.md).

### What it needs

- tmux.
- Claude Code, set by absolute path as `worker.claude_bin` in
  `<state-root>/config.yaml`. The worker launch does not look up `PATH`, so the
  default value `claude` blocks the launch, even though `doctor` accepts a
  `claude` it finds on `PATH`.
- Network access to `registry.npmjs.org` when a worker starts. Before starting
  Claude Code, Karajan checks that the installed version equals the current
  `latest` release of `@anthropic-ai/claude-code` on npm. This check ignores proxy
  environment variables and has no offline fallback. If it fails, the worker is
  not started.

Check readiness:

```bash
.venv/bin/python orchctl doctor --runtime tmux-claude
```

This fails if tmux or the configured Claude Code binary is missing. It does not
run the npm version check.

### Configure

Edit `<state-root>/config.yaml`:

```yaml
worker:
  permissions_mode: normal          # normal | auto | skip-permissions
  claude_bin: /absolute/path/to/claude
dispatch:
  auto_launch_worker: true
  auto_register_peer: true
```

- `permissions_mode`: `normal` keeps Claude Code's permission prompts. `auto`
  starts it with `--permission-mode auto`. `skip-permissions` starts it with
  `--dangerously-skip-permissions`; use it only for trusted local setups.
- `worker.model` (optional) is passed to Claude Code as `--model`.
- `auto_launch_worker: false` creates the tmux session without starting Claude
  Code.
- `auto_register_peer: true` lets dispatch register an unknown peer, using the
  room's execution directory as its working directory.
- Write `true` and `false` without quotes. A quoted `"false"` is rejected.

### Dispatch a handoff

Point the room at an existing project directory and register a worker with the
same directory. Both paths must be absolute and point to the same directory;
dispatch refuses a mismatch.

```bash
.venv/bin/python orchctl room memory auth-fix --execution-cwd /path/to/your/project
.venv/bin/python orchctl peer add auth-tmux-worker --type worker --cwd /path/to/your/project
```

Create a handoff for that worker:

```bash
.venv/bin/python orchctl handoff create auth-fix-tmux \
  --room auth-fix \
  --to auth-tmux-worker \
  --task "Return 401 for expired tokens on the admin API" \
  --validation "Run the auth regression tests"
```

Preview the allocation. This is read-only: it starts nothing and changes no state.

```bash
.venv/bin/python orchctl handoff dispatch-plan auth-fix-tmux
```

The recommendation is one of:

- `fresh_session`: no reusable session exists; dispatch will create a new tmux
  session.
- `reuse_existing_session`: an idle, clean session of the same peer exists that
  is not bound to another room or handoff, with a valid lease and a live tmux
  pane.
- `wait_for_existing_assignment`: this handoff is already bound to a session.
- `cannot_allocate`: something blocks allocation, such as a peer that is not
  registered and cannot be auto-registered, a room blocker, a blocked or
  completed handoff, unreadable session files or a working-directory mismatch.
  The plan states the reason.

Here you should see `fresh_session`. Then dispatch:

```bash
.venv/bin/python orchctl handoff dispatch auth-fix-tmux
```

For `fresh_session`, dispatch:

- creates a detached tmux session, here `orch-auth-tmux-worker-auth-fix-tmux`, in
  the peer's working directory, and records it in
  `<state-root>/runtime/sessions/auth-tmux-worker-auth-fix-tmux.yaml`;
- writes the brief and session details to
  `<state-root>/runtime/dispatches/auth-fix-tmux.md`;
- sets session variables and loads shell hooks in the pane, and writes a startup
  packet to `<state-root>/runtime/bootstrap/`;
- if `auto_launch_worker` is true and the launch checks pass, including the
  version check, sends the command that starts Claude Code with that packet.

The output shows `session`, `tmux_session`, `tmux_target` and `launch_status`.
`starting` means the start command was sent; whether Claude Code actually started
is recorded separately as the session's worker state. `skipped` means auto-launch
is off. `degraded` means a step failed, for example the version check; the tmux
session and its record remain, and `launch_reasons` says why.

### Follow the worker

```bash
.venv/bin/python orchctl session show auth-tmux-worker-auth-fix-tmux
tmux attach -t orch-auth-tmux-worker-auth-fix-tmux
```

Detach from tmux with `Ctrl-b d`. The worker claims and completes the handoff with
the commands in its brief. Review, rework and approval work as in steps 11 to 14.

Completing the handoff does not stop an interactive Claude Code session. After
the worker process has exited, release the session:

```bash
.venv/bin/python orchctl session release auth-tmux-worker-auth-fix-tmux
```

`session release` refuses while the worker or its launcher is still running.
After release, a later dispatch may reuse the idle shell; `dispatch-plan` shows
whether it will. If you no longer need the tmux session, exit its shell or run
`tmux kill-session -t orch-auth-tmux-worker-auth-fix-tmux`.

## What's next

- [CTO execution harness](cto-harness.md): the `task`, `org` and `host` commands,
  and CLI workers without tmux. Live model runs need both `enabled: true` in the
  adapter config and `--allow-live` on the command.
- [Architecture](architecture.md): core concepts and the state model.
- `room readiness <room-id>` suggests a next action for a room. `room memory` and
  `room discovery` record the current situation and planning notes.
- `handoff block` and `handoff unblock` record and clear a blocker on claimed work.
- `handoff create --kind discovery` marks investigation work. Lifecycle and review
  rules are the same.
- `handoff create --execution-mode delegate_required` requires recorded sub-tasks
  before completion; see the [approve gate policy](policy-delegate-required-approve-gate.md)
  and the [sub-handoff format](sub-handoff-format.md).
- [Documentation index](README.md)

## Running the tests

```bash
uv sync --frozen
KARAJAN_STATE_ROOT="$(mktemp -d)" .venv/bin/python -m pytest -q -p no:cacheprovider
```

`uv sync --frozen` without `--no-dev` also installs pytest. Two compatibility
tests need `KARAJAN_COMPAT_ORIGINAL_SNAPSHOT` set to the path of the
pre-integration product tree; without it they are skipped with that reason:

- `tests/test_review_legacy_projection.py::test_original_accepted_extra_metadata_receipts_survive_candidate_without_rewrite`
- `tests/test_subprocess_hierarchy.py::test_existing_accepted_goal_and_receipts_survive_new_code_without_rewrite`

Tests that need the pinned Claude Code binary, or macOS for the executor's sandbox,
also skip with a reason. GitHub Actions runs this suite and `ruff format --check` on
every push to `main` (`.github/workflows/tests.yml`).
