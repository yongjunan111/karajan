# Two-team live run (real models)

한국어: [two-team-live.ko.md](two-team-live.ko.md)

A dated record of running one small two-team goal through the general `orchctl host` path with
real models. Each revision is added as a new section and is not edited afterwards. This record
does not certify [KJ-GATE-001](../요구사항정의서.md#project-first-acceptance); the requirements
document holds the judgment.

| Rev | Date | Product commit | What ran | Result |
| --- | --- | --- | --- | --- |
| 1 | 2026-11-10 | `937c1c1` | Run A: judgment roles could not execute code. Run B: they could. | A: both teams submitted, the CTO declined to accept, and its escalation was not recorded. B: accepted. |

## What is recorded here and what is not

- **In this document:** conditions, the request, counts, outcomes, short paraphrases of public
  reasons, limits and the problems found.
- **Kept outside the repository**, under the
  [public repository rules](../../CLAUDE.md#public-repository-rules): room state and logs,
  handoffs, the peer registry, the work order and raw CLI output of each model call, per-turn host
  output, the produced project directories and machine paths.

## Rev 1 (2026-11-10)

### Conditions

| Item | Value |
| --- | --- |
| Product | Commit `937c1c1`, unmodified, in a fresh clone. State root outside the checkout (`KARAJAN_STATE_ROOT`), one empty project directory per run. |
| Path | `orchctl host prepare`, then `orchctl host step … --allow-live` one turn at a time. `lead-cycle` was not used. Final state read with `orchctl org report` and `orchctl host report`. |
| Operator | An AI assistant (Claude) working for the author requested every turn in the normal order, and one more turn after a rejection. It wrote no plan, review or decision. |
| Adapter | General CLI worker adapter (`kind: cli`, provider `claude`). `cli_policy: official_latest` passed with Claude Code 2.1.322. `billing_mode: api` with `max_budget_usd` 5 for judgment roles and 2 for members, `timeout_seconds` 900. The CLI was signed in through the hosting session, not with an API key; neither billing mode verifies billing. |
| Machine | A Linux cloud container, not the macOS reference deployment. |
| Models | From CLI output: `claude-opus-5-5` for the CTO and both leads (`model: opus`), `claude-haiku-5-5` for both members (`model: haiku`). |
| Policy | Five actors: a `judgment` CTO; two `judgment` leads (`team-lead` plus `python` or `docs`); two `small` members (`python`, `docs`). Limits: 40 dispatches, 150 minutes, one member rework, one team rework. No `judgment`-tier member, no `options`, no user authority, no fixed checks. |
| Tools, Run A | Every role: `Read`, `Write`. |
| Tools, Run B | CTO and leads: `Read`, `Write`, `Bash(python3:*)`. Members: `Read`, `Write`. |

### Request

The same message in both runs:

> Build a small Python text-slug utility and its user documentation in this directory.
> (1) slugify.py must define slugify(text: str) -> str: lowercase the text, turn every run of
> characters other than ASCII letters and digits into one hyphen, and strip leading and trailing
> hyphens; an input with no letters or digits gives an empty string. Standard library only.
> (2) README.md must explain what the function does and show at least four usage examples, each
> with the exact input and the exact output the implementation returns, including one edge case.
> Use two teams: one owns the implementation, the other owns the documentation and depends on the
> implementation's interface. Delegate concrete work to members and verify that the documented
> examples agree with the actual code.

Constraints in both runs: create only `slugify.py` and `README.md` in the project directory; do
not delete files, commit, push, deploy, install packages or change credentials. Run B added one
constraint that described the execution environment: the CTO and the leads can execute code only
as a single `python3 -B -c "…"` command with absolute paths, and members cannot execute anything.

### Results

| | Run A | Run B |
| --- | --- | --- |
| Final state | `active`: not accepted, no CTO decision recorded | `accepted`, `evidence_current: true`, no issues |
| Host turns | 13 requested: 11 applied, 2 rejected | 14 requested: 13 applied, 1 rejected |
| Model sessions | 15 (13 Opus, 2 Haiku) | 16 (14 Opus, 2 Haiku) |
| Dispatches counted by core | 15 | 16 |
| Room events | 42 in the goal room; 19 and 20 of them also in the team rooms | 48 in the goal room; 22 and 23 of them also in the team rooms |
| Member assignments by tier (`member_tiers`) | small: 2 assigned, 2 accepted; judgment: 0 | small: 2 assigned, 2 accepted; judgment: 0 |
| Rework or reallocation | none occurred | none occurred |
| Time from `host prepare` to the last event | 12 min 52 s | 11 min 58 s |
| Model time (sum of CLI durations) | 370 s | 348 s |
| Cost reported by the CLI | $7.64 | $7.25 |

### What happened

1. **Planning.** The CTO planned two teams: `impl` owns `slugify.py`; `docs` owns `README.md` and
   depends on `impl`; one interface is owned by `impl` and consumed by `docs`; three goal criteria
   and four file-content integration checks. In Run A the first plan was applied. In Run B the
   first plan was rejected by the closed schema (a team without `scope`), and the plan from the
   next turn was applied.
2. **Allocation review.** Each lead reviewed the allocation in its own turn, wrote observations
   about both teams' scope, ownership, interface and dependency, and accepted. Neither raised a
   conflict, so no reallocation took place.
3. **Delegation.** Each lead created one member contract. In both runs the implementation lead's
   contract contained the implementation expression itself, and the documentation lead's contract
   listed the exact example inputs and outputs.
4. **Member execution.** The Haiku members wrote the files (11 and 13 lines of code, 28 and 46
   lines of README). Having no execution tool, they reported no tests.
5. **Lead inspection.** In Run A both leads read the files, traced the cases by hand, stated in
   their receipts that execution had been denied, and accepted. In Run B both leads reported
   running `python3` (assertions, import and signature checks, every README example against the
   code) and accepted.
6. **Team submission.** Both leads submitted with a team-level inspection. In Run A the
   implementation lead recorded a residual risk (`str.lower()` maps a few non-ASCII characters to
   ASCII letters) and the documentation lead recorded an unverified Unicode normalization risk.
7. **CTO evaluation.**
   - Run A: the CTO did not accept. It wrote an `escalate` decision saying that the goal's
     validation required executed results, that no role could execute code, that a hand trace is
     not execution, and that rework could not supply a missing tool. It returned the transport
     status `blocked`, and the host rejected the turn with "Host adapter returned no successful
     matching decision artifact". A second CTO turn ended the same way. The goal stayed `active`,
     and the rooms show two rejected proposals without the CTO's reason.
   - Run B: the CTO reported re-running the checks itself, compared both team submissions and the
     integration records with the current file hashes, and accepted. A last turn reported the
     accepted state.
8. **Checks by the operator after the runs, outside the protocol.** Executing the delivered code
   gave the expected output for every validation case and every documented example in both runs,
   and both README files were NFC-normalized. In Run B, changing `README.md` after acceptance made
   `org report` show `accepted: false` and `evidence_current: false`; restoring the file returned
   both to `true`.

### What this adds to the evidence, by acceptance item

| Item | Observed with real models in rev 1 | Still not observed |
| --- | --- | --- |
| KJ-AC-001 | Two non-overlapping teams with an interface and a dependency (A, B) | More than two teams, larger goals |
| KJ-AC-002 | Independent allocation review by both leads (A, B) | A conflict, reallocation and re-confirmation |
| KJ-AC-003 | Delegation to small-model members (A, B) | A lead choosing a `judgment`-tier member; contracts that leave the design to the member |
| KJ-AC-004 | Member result and evidence returned (A, B) | A member failure report |
| KJ-AC-005 | Lead inspection and acceptance; with reported execution in B | Rejection and member rework |
| KJ-AC-006 | Team submission by two teams (A, B) | |
| KJ-AC-007 | Integrated CTO check and acceptance (B); a CTO that declined to accept (A) | A recorded CTO decision in A; team rework |
| KJ-AC-008 | One linked record per run in the goal and team rooms (42 and 48 events) | The escalation in A is missing from the rooms; rework and reallocation records |

### Limits

- One small goal, run once per condition. The request fixed the number of teams.
- The operator chose the order of turns. `lead-cycle`, question-resume and user authority were not
  used.
- No conflict, rejection or rework occurred, so those paths remain unverified with real models.
- The leads wrote the implementation into the member contracts, so these runs say little about
  what small models can do on their own.
- "Ran `python3`" is what the leads and the CTO reported. CLI output records permission denials
  and the final result, not each tool call, and on this path core requires no tool record (the
  reference executor requires one for the CTO's reading).
- The machine was a cloud container that used the session's sign-in; the reference deployment
  (macOS, tmux) was not involved. Costs are the CLI's reported figures.
- The `official_latest` gate passes only while the installed CLI is the npm `latest`.

### Problems found

1. **A decision is lost when the model reports a non-success transport status.** The host reads
   `decision.json` only when the adapter result is `success`. A model that escalates reports
   `blocked`, and here it also listed the test it could not run, which the adapter treats as a
   failure. The decision was dropped, the rooms got only the generic rejection text, the next turn
   received feedback too generic to act on, and two turns were consumed.
2. **The planner cannot see which roles can execute code.** In Run A it required executed
   validation although no role had an execution tool and no fixed check was bound. The leads
   accepted on a hand trace, with disclosure. In Run B the operator stated the execution
   environment as a request constraint.
3. **Host turn output is written inside the project directory** (`.karajan-host-output/`). This
   collides with criteria such as "create only these files". A judgment role's working directory is
   its turn directory, so `cd` and `ls` on the project were denied and only `python3` with absolute
   paths worked.

### Next

Fix the problems above, run the same request again under both conditions on the fixed commit, and
add the outcome here as Rev 2.
