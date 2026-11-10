# Karajan

English | [한국어](README.ko.md)

**An orchestration core for handing development to an AI team: delegation and review.**

Karajan manages an AI development team's task delegation, result review, rework and progress. A CTO turns the user's goal into concrete work, team leads split it and hand it to workers, and results go through team-level review and an integrated review.

The starting point: **small models do small jobs well.** Karajan separates complex judgment from concrete implementation and provides a common workflow so each role can use a model that fits it.

> Early development. Limited real-model runs have been confirmed (single-team runs and one small two-team run); the full multi-team flow, including conflicts and rework, has not been verified yet.

## What the core provides

- **Workspace:** A Room records the goal, constraints, current situation and next tasks.
- **Delegation:** A Handoff sets the assignee, scope and completion criteria, and tracks progress.
- **Review and rework:** A completion report is not approval. After review, work is approved or gets change requests, and rework is linked to earlier records.
- **Evidence:** Artifacts and verification evidence are tied to the task's conditions. When files or conditions change, earlier verification is checked again.

Current state is stored in YAML files. Logs and reports show how the work progressed and why decisions were made.

## Requirements

- Python 3.11+
- PyYAML 6.0+
- A Unix-like environment

Verified on macOS. The core uses Unix-only features, so native Windows is not supported.

`uv` is the recommended installer, not a runtime dependency. Model CLIs, tmux and messaging services are set up depending on how you run workers.

## Quick start

Run these from the project root after getting the source. This example installs with `uv`.

```bash
uv sync --frozen --no-dev
```

First, create a workspace and completion criteria without calling any model.

```bash
# Where task state is stored
export KARAJAN_STATE_ROOT="$HOME/.karajan/state"

.venv/bin/python orchctl init
.venv/bin/python orchctl doctor --core

# Create a workspace
.venv/bin/python orchctl room create auth-fix \
  --name "Fix auth error" \
  --goal "Return 401 when a protected API is called with an expired token"

# Set constraints and completion criteria
.venv/bin/python orchctl room contract auth-fix \
  --constraint "Keep normal login behavior unchanged" \
  --acceptance-criterion "A regression test returning 401 for expired tokens passes"

# Check the state
.venv/bin/python orchctl room show auth-fix
```

This example only explores the core's state management. It does not run workers or modify project code.

## Connecting models

To hand off real development work, set up a working directory, per-role workers and an execution policy. On the `host` path, which takes a natural-language goal, the host agent interprets the goal and breaks down the work.

Available execution paths:

- **General CLI worker:** Runs Claude Code CLI or Codex CLI as a subprocess. Works without tmux.
- **tmux reference runtime:** Runs interactive Claude Code workers in tmux sessions.

The general CLI adapter requires both `enabled: true` and `--allow-live` on the command. For authentication, version checks, run limits and other conditions, see the guide for each path.

- [CTO execution harness](docs/cto-harness.md): `task`, `org`, `host` and CLI worker settings
- [Quickstart guide](docs/quickstart.md): Rooms, Handoffs and the tmux reference runtime

## Example setup

<details>
<summary>How I use it</summary>

### Remote operation

I use Telegram as the chat channel and connect it to Claude Code workers in tmux through an external bridge.

Telegram and tmux are tools chosen for this setup; the core does not require them.

### Single-team verification

On a separate single-team reference executor (D1), I verified a limited development task with Opus as CTO and team lead and Haiku as the worker.

The model combination per role is an example. This executor has its own run conditions, such as a pinned binary, an authentication method and an independent checker.

[Single-team reference executor and verification conditions](docs/executor.md)

### Two-team run

A small two-team task has also been run through the general `orchctl host` path, with Opus as CTO and team leads and Haiku as members. The run in which the CTO and the leads could execute code reached acceptance; in the run in which they could not, the CTO declined to accept. No conflict or rework occurred, so those paths remain unverified.

[Two-team run record](docs/experiments/two-team-live.md)

</details>

## Documentation

- [Product plan](docs/기획서.md) (Korean): purpose and per-role responsibilities
- [Requirements](docs/요구사항정의서.md) (Korean): development goals and verification status
- [Architecture](docs/architecture.md): structure of the core and execution layers
- [Contributor guide](AGENTS.md) (Korean): standards for development and changes

## License

[MIT](LICENSE)
