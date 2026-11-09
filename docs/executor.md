# Single-team reference executor (D1)

## What it is

The executor in `executor/` runs one fixed single-team development profile, `d1-development-v1`, through Karajan's public CLI (`orchctl`). A CTO plans the goal, a team lead delegates the work to a worker, reviews the result and submits it, and the CTO evaluates the team's result and reports. Every model call runs a pinned Claude Code binary. Karajan's CLI worker adapter starts the call, and a bridge (`executor/bridge/`) intercepts it. The bridge sandboxes the process, limits its tools and files, records the call in a ledger and enforces the budgets and time limits of a signed policy. A private oracle, kept out of the models' reach, checks the worker's output. The profile is fixed: the goal ID is `d1-summarize` and the only worker artifact is `task/summarize.py`. The executor is a reference for the single-team path, not the multi-team product.

## Requirements

- **macOS.** Each Claude Code call, and the read-only `auth status` check, runs under `/usr/bin/sandbox-exec` with a profile generated for that call. Process ownership and stops are checked with `/bin/ps`. No other platform is supported.
- **Claude Code 2.1.302, pinned.** The binary must be the regular file `~/.local/share/claude/versions/2.1.302`, not a symlink. Its SHA-256 must equal `CHECKSUM` in `lib/cli_pinned.py`. Other paths and versions are rejected, with no fallback. The file must also be present for dry runs, where it is checked but not executed.
- **Pinned readiness receipt.** This is a JSON file named by `live.binary.readiness_ref`. It records the pin policy name (`user-pinned-readiness-2.1.302-v1`), version, path and checksum, `official_checksum_verified: true`, the official 2.1.302 manifest URL, the update controls, a hash of the readiness inputs and the observed CLI identity. `PinnedContext` in `lib/cli_pinned.py` checks these fields. This repository has no tool that writes the receipt. Live mode rejects a receipt marked `test_author` or `synthetic`.
- **Subscription login (live mode).** Claude Code must already be logged in through claude.ai (OAuth) with a Max subscription. `auth status` must report `loggedIn: true`, `authMethod: claude.ai`, `subscriptionType: max` and `apiProvider: firstParty`, and `~/.claude.json` must have `oauthAccount.hasExtraUsageEnabled: false`. The executor only reads this status. It saves just those four fields, the extra-usage flag and the size and hash of the output. It never logs in, refreshes credentials or changes persistent Claude Code settings; automatic updates are disabled per call through the environment and a call-local settings file.
- **No auth overrides.** In both modes, the environment must not set `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_BASE_URL`, `CLAUDE_CODE_OAUTH_TOKEN`, `CLAUDE_CONFIG_DIR`, `CLAUDE_CODE_USE_BEDROCK`, `CLAUDE_CODE_USE_VERTEX` or `CLAUDE_CODE_USE_FOUNDRY`.
- **Python 3.11+ and PyYAML 6.0+**, as for the core, in a git checkout of this repository. The executor records `HEAD` and hashes all tracked files and all untracked files that are not ignored. A change to those files during a run stops it, and live mode requires a clean working tree.

## How to run

Prepare these files outside the repository: a signed policy, a request, the requirements file that the request names, a private oracle script and the readiness receipt. The policy also names the counter file. Live mode refuses a working tree with untracked files, so keep the inputs out of the checkout.

Run from the repository root:

```bash
.venv/bin/python -m executor.run \
  --policy /path/to/policy.yaml \
  --request /path/to/request.yaml \
  --out /path/to/runs/d1-0001
```

All three options are required. The final result is printed to stdout as one JSON object. Start from `executor/examples/policy.yaml` and `executor/examples/request.yaml`. Both are inactive templates: their required values are `null` or empty and the policy is unsigned, so the executor rejects them until they are completed.

**Request.** It has exactly these keys: `version: 1`; `request_id`, a lowercase slug; `goal_id: d1-summarize`, the only supported value; `goal`, non-empty text; `requirements_file`, which is copied to `<out>/task/REQUIREMENTS.md`; and `acceptance`, a non-empty list of strings.

**Policy.** It has exactly the keys in the template, with `version: 1` and `execution_profile: d1-development-v1`. Unknown or duplicate keys are rejected.

| Field | Checks as implemented |
| --- | --- |
| `mode`, `live.enabled` | `dry_run` with `enabled: false`, or `live` with `enabled: true` |
| `approval` | `by` (non-empty), `at` (UTC timestamp string with `Z` or `+00:00`, not in the future), `policy_sha256` |
| `live.binary` | `path` and `sha256` equal to the pinned values; `readiness_ref: {path, sha256}` |
| `live.models` | Claude Code model names for `cto`, `lead` and `member` |
| `auth.max_age_minutes` | 1 to 60; maximum age of the auth-status observation |
| `budget` | `per_run_sessions`, `per_goal_sessions` and `total_sessions` (positive integers); `counters_path` (absolute, outside the run, the repository and the oracle directory); `baseline_refs` (see Budgets) |
| `limits` | `per_call_seconds` ≤ 180, `overall_seconds` ≤ 1800, `max_tool_failures` ≤ 3 (positive integers; a policy can tighten these limits but not loosen them) |
| `retry` | `member_rework_max` (0 or more; 0 stops at the first rework request), `same_cause_consecutive_max` (1 or more) |
| `validation.oracle` | `{path, sha256}` of the private oracle script |

**Approval.** `approval.policy_sha256` is the SHA-256 of the policy's canonical JSON form, with that one field removed. The canonical form uses sorted keys and `,` and `:` as separators, and keeps non-ASCII characters. The digest binds the policy content locally; it is not a cryptographic identity signature. Compute it with the executor's own function, then write the value into the file:

```bash
.venv/bin/python -c 'import sys,yaml; from executor.bridge.provider_bridge_core import policy_digest; print(policy_digest(yaml.safe_load(open(sys.argv[1]))))' /path/to/policy.yaml
```

Quote `approval.at`, for example `"2026-10-24T09:00:00Z"`. YAML parses an unquoted timestamp as a date, and the policy is then rejected. At start, the executor also records the SHA-256 of the policy file itself. It checks the file again before each stage and each `orchctl` call, and any edit stops the run.

**Oracle.** The executor runs `python -I -B <oracle> <out>/task` with its own Python interpreter. The working directory is the oracle's directory, which must not overlap the run directory. The oracle runs once per run: after `lead-execute`, or after the accepting `lead-review` when rework is enabled. It must finish within `per_call_seconds`, exit 0, write nothing to stderr and print exactly `{"status": "PASS", "candidate_sha256": "<SHA-256 of summarize.py>", "count": <checks run, at least 1>}`. Any other result stops the run. The executor checks the oracle's hash at start and again before and after each execution. Three layers keep the oracle out of the models' reach: the hooks refuse reads outside the inputs staged for each call and any read of the oracle directory; the sandbox denies reads under `/Users`, `/Volumes`, `/private/tmp` and `/private/var/folders` that are not on the call's allowlist; and the bridge refuses a work order that mentions the oracle's path or hash. `tests/fixtures/executor_run_oracle.py` is a minimal example.

**Run directory.** `--out` must be outside the repository. Its name is the run ID in the counter file, so use a new name for each run. Running the same command again on an existing run directory continues or re-checks that run, and the bound inputs must be unchanged. A lock file next to it, `<out>.executor-lock`, refuses a second controller on the same run. The run directory contains:

- `task/`, the workspace the models work in;
- `state/`, the run's Karajan state root;
- `provider-ledger.jsonl`, a record of every provider call;
- `private-provider-capture/`, the per-call sandbox profile, settings and hook records;
- `decisions/`, the question and answer inbox.

**Turns.** A run goes through `cto-plan`, `lead-allocation`, `lead-delegate`, `lead-execute` (the worker writes `summarize.py`), `lead-review`, `lead-submit`, `cto-evaluate` and `cto-final-report`. Each turn runs in a fresh `orchctl` process. Each Claude Code call has only the Read and Write tools. It can read only the inputs staged for it, and it can write only its own output: `task/summarize.py` for the worker, or a per-turn `decision.json` for the CTO and the lead.

**Dry run.** With `mode: dry_run`, the executor runs the same path, with the real `orchctl`, bridge, hooks, sandbox and ledger. A scripted stand-in for Claude Code, built from `tests/fixtures/executor_run_fake.py`, replaces the model. A dry run makes no model calls and needs no login. It still needs macOS, the pinned binary file, a readiness receipt and an oracle. The request may add `dry_run_case` to pick a scripted scenario; live mode rejects that key.

## What acceptance requires

The executor exits 0 with `"status": "ACCEPTED"` (`DRY_RUN_ACCEPTED` in dry-run mode) only when all four conditions hold:

1. **Hidden external checks pass.** The private oracle reports `PASS` for the current `summarize.py` (`run_oracle` in `executor/run.py`). The oracle runs only if that file matches a worker Write that the bridge's hooks recorded.
2. **Hashes match.** The public receipt `task/.validation/receipt.json`, the saved oracle output, the oracle-ready binding and the current `summarize.py` all agree (`ready_receipt` in `executor/bridge/stage_inputs.py`). A change to `summarize.py` after the oracle ran stops the run.
3. **The CTO read the code and the receipt.** In the current `cto-evaluate` session, the hooks must have recorded paired PreToolUse and PostToolUse Read events for `summarize.py` and for the receipt, at their current hashes. The bridge then writes a `review-read` ledger row (`finish_lifecycle` in `executor/bridge/provider_bridge_core.py`), and `executor/run.py` requires that row for the current evaluation attempt.
4. **Karajan's own acceptance is current.** `orchctl org report` for the goal room returns `accepted: true`, `evidence_current: true` and no issues (`final_native_result` in `executor/run.py`).

Each ledger read (`Execution.ledger` in `executor/run.py`, using `executor/bridge/evidence_contract.py`) also re-validates every provider call. The call must have started and finished exactly once, succeeded within `per_call_seconds` and had its process stopped. Its raw evidence must be unchanged and its provider stderr empty, and in live mode it must be real, not synthetic. The final audit must prove that every owned process group stopped. The final report call must succeed, but Karajan may apply or reject the report itself without affecting acceptance. If that report asks a question after acceptance, the question is saved in `decisions/` as an advisory packet and the run stays accepted. Any answer to an advisory is archived and ignored.

## Stops, questions and resume

| Exit | Status | Meaning |
| --- | --- | --- |
| `0` | `ACCEPTED`, `DRY_RUN_ACCEPTED` | The run was accepted. Running the command again re-checks the run without auth or provider calls and adds `"existing": true`. |
| `2` | `REJECTED` | The policy, request, pinned binary or receipt, oracle hash, directory scopes or live admission history failed validation before the run started. Also returned, without writing into the run, when another process already controls the run or `--out` holds a different bound run. |
| `3` | `decision_required`, `STOPPED` | The run stopped and waits for a decision, or an answer ended it. |

Each `decision_required` result writes a packet to `<out>/decisions/<id>.json` with the question, the options, frozen copies of the evidence, the run binding and a deadline. The stdout JSON repeats these and adds `decision_ref`. Nothing is retried or replayed automatically. A run stops when:

- a provider call fails, times out, writes to stderr, is denied by a hook or reaches `max_tool_failures` failed tool uses;
- the oracle fails, or the CTO Read proof or the current acceptance evidence is missing;
- the policy file or the repository source changes;
- a session budget is exhausted, a reservation is unresolved or the overall deadline passes;
- a role takes an unexpected action, or the plan assigns more than one team;
- a rework is requested while `retry.member_rework_max` is 0, the CTO asks for team rework, or a rework limit is reached;
- a role asks the user a question;
- the stop of an owned process cannot be proven.

The options depend on the stop:

- `stop` or `resume` when a role asked a question and the run can continue;
- `stop` or `new-goal` when the question came before planning created a goal room;
- `stop` or `manual` in every other case.

To answer, write `<out>/decisions/<id>.answer.json` and run the same command again:

```json
{"version": 1, "decision_id": "<id>", "decision_sha256": "<SHA-256 of <id>.json>",
 "option": "resume", "answer": "1 to 1000 characters"}
```

Without an answer file, the command returns the same packet and makes no auth or provider calls. If the answer does not match the packet, the result reports `answer_error` and nothing runs. `stop`, `manual` and `new-goal` end the run as `STOPPED`, and later invocations return `STOPPED` too. `new-goal` records that a new goal is needed but does not start one. The executor accepts `resume` only before the packet's deadline. It records the answer in Karajan's state as a user directive, with no budget reset and no quality decision, and continues with the remaining turns. Each submitted answer is archived by hash in `<out>/answer-observations/`.

**Budgets.** The counter file at `budget.counters_path` is an append-only, hash-chained JSONL file, shared by every run whose policy names it. Before each Claude Code session, the bridge reserves one session in this file, and it records the outcome afterwards. Reservations are never refunded, and a reservation without an outcome blocks further calls. A call needs room under all three caps:

- `per_run_sessions` counts this run;
- `per_goal_sessions` counts all `d1-summarize` runs plus unmapped baseline rows;
- `total_sessions` counts the whole file.

Live mode is refused unless at least one baseline admission file with one or more rows is bound. The file can be bound through `budget.baseline_refs`, with entries `{path, sha256, rows}` and optional `goal_id` and `run_id`, or it can already be recorded in the counter file. Admission files use the format of a run's `provider-admissions.jsonl`. Budgets count sessions, not tokens or cost.

**Time.** A watchdog stops each call after `per_call_seconds`, or sooner if the overall deadline comes first. `overall_seconds` counts from the run's first start, across invocations. Time spent waiting for an answer therefore counts, and a packet's deadline is that same overall deadline.

## Verification record

On 2026-10-24 and again on 2026-10-28, a single-team development task ran on this executor with real models: Opus as CTO and team lead, and Haiku as the worker. Both runs reached acceptance under the four conditions above. Each run used 9 Claude Code sessions and passed all 17 hidden external checks.

Rework, questions, resume and the failure paths are exercised only by the synthetic tests in `tests/test_executor_*.py`. Tests that need the pinned binary are skipped when it is absent.

## Limits

- One team and one fixed task shape: goal `d1-summarize` and one worker artifact, `task/summarize.py`. A plan with more than one team stops the run.
- macOS only, because of `sandbox-exec`.
- Claude Code 2.1.302 only, at one path with one checksum.
- Claude Max subscription login only; this executor has no API-key mode.
- Rework is off in the template (`member_rework_max: 0`). When it is enabled, it covers only the worker's `summarize.py`, and team rework requested by the CTO always stops the run.
- Not verified: multi-team runs, which this executor does not support; rework with a real model; and resuming after a question with a real model. The recorded runs do not meet the project's first acceptance gate, [KJ-GATE-001](요구사항정의서.md#project-first-acceptance).

## History

[executor-history.md](executor-history.md) keeps the original development record of how the executor was moved into this repository and extended. Its commit hashes and work IDs refer to history from before publication and do not exist in this repository.
