# Two-team live run (real models)

한국어: [two-team-live.ko.md](two-team-live.ko.md)

A dated record of running one small two-team goal through the general `orchctl host` path with
real models. Each revision is added as a new section. A published revision is changed only to
correct an error, and every such change is listed under that revision's Corrections. This record
does not certify [KJ-GATE-001](../요구사항정의서.md#project-first-acceptance); the requirements
document holds the judgment.

| Rev | Date | Product commit | What ran | Result |
| --- | --- | --- | --- | --- |
| 1 | 2026-11-10 | `937c1c1` | Run A: judgment roles could not execute code. Run B: they could. | A: both teams submitted, the CTO declined to accept, and its escalation was not applied. B: accepted. [Corrected](#corrections-2026-11-10) after independent cross-checks. |

## What is recorded here and what is not

- **In this document:** conditions, the request, counts, outcomes, short paraphrases of public
  reasons, limits and the problems found.
- **Kept outside the repository**, under the
  [public repository rules](../../CLAUDE.md#public-repository-rules): room state and logs,
  handoffs, the peer registry, the work order and raw CLI output of each model call, per-turn host
  output, the produced project directories, machine paths and the independent reviewer's report.

## Rev 1 (2026-11-10)

### Conditions

| Item | Value |
| --- | --- |
| Product | Commit `937c1c1`, unmodified, in a fresh clone. State root outside the checkout (`KARAJAN_STATE_ROOT`), one empty project directory per run. |
| Path | `orchctl host prepare`, then `orchctl host step … --allow-live` one turn at a time. `lead-cycle` was not used. Final state read with `orchctl org report` in both runs and `orchctl host report` in Run B. Run B's reports were saved with the evidence; Run A's `org report` output was saved later the same day. |
| Operator | An AI assistant (Claude) working for the author requested every turn in the normal order, and one more turn after a rejection. It wrote no plan, review or decision. |
| Adapter | General CLI worker adapter (`kind: cli`, provider `claude`). `cli_policy: official_latest` passed with Claude Code 2.1.322. `billing_mode: api` with `max_budget_usd` 5 for judgment roles and 2 for members, `timeout_seconds` 900. The CLI was signed in through the hosting session, not with an API key; neither billing mode verifies billing. |
| Machine | A Linux cloud container, not the macOS reference deployment. |
| Models | From CLI output: `claude-opus-5-5` for the CTO and both leads (`model: opus`), `claude-haiku-5-5` for both members (`model: haiku`). |
| Policy | Five actors: a `judgment` CTO; two `judgment` leads (`team-lead` plus `python` or `docs`); two `small` members (`python`, `docs`). Limits: 40 dispatches, 150 minutes, one member rework, one team rework. No `judgment`-tier member, no `options`, no user authority, no fixed checks. `budget_mode` and `failure_policy` were not set, so both were `legacy`. |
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
| Final state | `active`: not accepted, no CTO decision applied | `accepted`, `evidence_current: true`, no issues |
| Host turns | 13 requested: 11 applied, 2 rejected | 14 requested: 13 applied, 1 rejected |
| Model sessions | 15 (13 Opus, 2 Haiku) | 16 (14 Opus, 2 Haiku) |
| Dispatches counted by core | 15 | 16 |
| Room events | 42 in the goal room; 17 of them also in each team room | 48 in the goal room; 18 of them also in each team room |
| Member assignments by tier (`member_tiers`) | small: 2 assigned, 2 accepted; judgment: 0 | small: 2 assigned, 2 accepted; judgment: 0 |
| Rework or reallocation | none occurred | none occurred |
| Time from `host prepare` to the last event | 12 min 52 s | 11 min 58 s |
| Model time (sum of CLI `duration_ms`) | 368 s | 348 s |
| Cost reported by the CLI | $7.64 | $7.25 |

### What happened

1. **Planning.** The CTO planned two teams: `impl` owns `slugify.py`; `docs` owns `README.md` and
   depends on `impl`; one interface is owned by `impl` and consumed by `docs`; three goal criteria
   and four file-content integration checks. In Run A the first plan was applied. In Run B the
   first plan was rejected by the closed schema (a team without `scope`), and the plan from the
   next turn was applied. Run A's plan required confirming that only the two files had been
   created in the project directory. Run B's plan added an exception to that check for
   pre-existing entries and host output directories.
2. **Allocation review.** Each lead reviewed the allocation in its own turn, wrote observations
   about both teams' scope, ownership, interface and dependency, and accepted. Neither raised a
   conflict, so no reallocation took place.
3. **Delegation.** Each lead created one member contract. In both runs the implementation lead's
   contract contained the implementation expression itself, and the documentation lead's contract
   listed the exact example inputs and outputs.
4. **Member execution.** The Haiku members wrote the files (11 and 13 lines of code, 28 and 46
   lines of README). Having no execution tool, they reported no tests.
5. **Lead inspection.** In Run A both leads read the files, traced the cases by hand and accepted.
   Their inspections marked every check `passed: true` with no findings, including the validation
   item that called for running `python3`; the observation written for that item said that
   execution had been denied and that the result was a hand trace. In Run B both leads reported
   running `python3` (assertions, import and signature checks, every README example against the
   code) and accepted.
6. **Team submission.** Both leads submitted with a team-level inspection; in Run A these repeated
   the same `passed` marks and the same disclosure. In Run A the implementation lead recorded a
   residual risk (`str.lower()` maps a few non-ASCII characters to ASCII letters) and the
   documentation lead recorded an unverified Unicode normalization risk.
7. **CTO evaluation.**
   - Run A: the CTO did not accept. It wrote an `escalate` decision saying that the goal's
     validation required executed results, that no role could execute code, that a hand trace is
     not execution, and that rework could not supply a missing tool. It returned the transport
     status `blocked`, and the host rejected the turn with "Host adapter returned no successful
     matching decision artifact". A second CTO turn ended the same way. The goal stayed `active`.
     The rooms hold two rejection events that carry only the host's generic error, not the CTO's
     review or reason. The decisions remain in the per-turn decision files, and the CTO's reasons
     also appear in the raw CLI results; neither is linked from the rooms. The first reason was
     1,076 characters long, over the 1,000-character limit for a decision reason; the second was
     924.
   - Run B: the CTO reported re-running the checks itself, compared both team submissions and the
     integration records with the current file hashes, and accepted. Its public reason says that
     only the two files exist in the project; its own listing also shows the host output
     directory, which the plan had excepted. A last turn reported the accepted state.
8. **Checks by the operator after the runs, outside the protocol.** The operator reported that
   executing the delivered code gave the expected output for every validation case and every
   documented example in both runs, that both README files were NFC-normalized, and that in Run B
   changing `README.md` after acceptance made `org report` show `accepted: false` and
   `evidence_current: false` until the file was restored. No output of these checks was saved at
   the time. The example check was run again on the day of the review, and its output is kept
   with the evidence: all 7 documented examples in Run A and all 6 in Run B (5 distinct inputs)
   match the code, seven cases taken from Run A's implementation-team plan match when applied to
   both implementations, and both README files are NFC-normalized. The change-detection check was
   not run again and rests on the operator's report.
9. **A change by the operator after the evidence was archived.** During a later check the
   operator imported Run B's module without `-B`, which created a `__pycache__` directory in Run
   B's project directory. The evidence archive predates this and does not contain it. The
   operator reports that `org report` still showed `accepted: true` and `evidence_current: true`
   afterwards. The saved output was checked in the third cross-check and holds those values; when
   and how it was produced rests on the operator's report.
   `evidence_current` compares the referenced artifacts and the saved inspection evidence with
   their recorded state. It does not list the project directory again, so it says nothing about
   entries that appear later.

### What this adds to the evidence, by acceptance item

| Item | Observed with real models in rev 1 | Still not observed |
| --- | --- | --- |
| KJ-AC-001 | Two non-overlapping teams with an interface and a dependency (A, B) | More than two teams, larger goals |
| KJ-AC-002 | Independent allocation review by both leads (A, B) | A conflict, reallocation and re-confirmation |
| KJ-AC-003 | Delegation to small-model members (A, B) | A lead choosing a `judgment`-tier member; contracts that leave the design to the member |
| KJ-AC-004 | Member result and evidence returned (A, B) | A member failure report |
| KJ-AC-005 | Lead inspection and acceptance: on a hand trace in A, with reported execution in B | Rejection and member rework; a review or acceptance control that keeps unexecuted items from passing (A recorded them as passed) |
| KJ-AC-006 | Team submission by two teams (A, B) | |
| KJ-AC-007 | Integrated CTO check and acceptance (B); a CTO that declined to accept (A) | An applied CTO decision in A; team rework |
| KJ-AC-008 | A: one linked record from allocation through team submission (42 events). B: one linked record through CTO acceptance and the final report (48 events) | A's CTO review and escalation reason are not in the rooms; rework and reallocation records |

### Limits

- One small goal, run once per condition. The request fixed the number of teams.
- The operator chose the order of turns. `lead-cycle`, question-resume and user authority were not
  used.
- No allocation conflict, no rejection of a member's or a team's work and no rework occurred, so
  those paths remain unverified with real models. The host did reject proposals: two in Run A and
  one in Run B.
- The two runs differed in more than tools: Run B's request also described the execution
  environment. The difference in outcome cannot be attributed to the tool change alone.
- The leads wrote the implementation into the member contracts, so these runs say little about
  what small models can do on their own.
- "Ran `python3`" is what the leads and the CTO reported. CLI output records permission denials
  and the final result, not each tool call, and on this path core requires no tool record (the
  reference executor requires one for the CTO's reading).
- Both implementations follow the order in the request: lowercase first, then filter. A few
  non-ASCII characters therefore become ASCII letters (U+212A gives `k`). Both README files
  describe non-ASCII input more broadly, as separators or as giving an empty result, and that
  does not hold for those characters. Run A's implementation lead recorded the `str.lower()`
  behaviour as a residual risk. No decision in Run B points out the mismatch; the CTO's public
  integration observation there says that no unresolved risks remain, while its raw CLI result
  lists three other risks.
- The machine was a cloud container that used the session's sign-in; the reference deployment
  (macOS, tmux) was not involved. Costs are the CLI's reported figures.
- The `official_latest` gate passes only while the installed CLI is the npm `latest`.

### Problems found

1. **A decision is not applied unless the adapter result is a clean `success`.** The host reads
   `decision.json` only after the adapter result has status `success`, exit code 0, the matching
   attempt and `decision.json` as its only artifact. Both CTO calls in Run A returned `blocked`
   and listed the test they could not run; without an execution tool, the adapter turns a result
   that reports tests into `failed`. Both turns were rejected before the file was read, so the
   decisions were neither applied nor linked in the rooms, although the files and the raw CLI
   results remain. The rooms got only the generic rejection text, the next turn received feedback
   too generic to act on, and two turns were consumed. Reading the file would not have been
   enough for the first call, whose reason exceeded the 1,000-character limit. A valid `escalate`
   that arrives with a clean result is applied; that path is covered by offline tests only.
2. **The CTO's planning contract does not show which tools each role has.** It lists actors by
   peer, roles, tier, capabilities, availability and remaining minutes; a lead's contract does
   include its own and its members' tool settings. In Run A the plan required executed validation, while the
   operator's policy gave no role an execution tool and bound no fixed check, so the product gap
   and the operator's setup both contributed. In Run B the operator stated the execution
   environment as a request constraint.
3. **Host turn output is written inside the project directory** (`.karajan-host-output/`). This
   collides with criteria such as "create only these files": Run B's plan excepted host output
   directories from that check, and Run A's plan did not. A judgment role's working
   directory is its own turn directory under that path, not the project root; Run B's request
   told the roles to address project files by absolute path. The shell denials in these runs are
   a separate matter and followed from the allowed-tool list: 12 in Run A, where no role had a
   shell tool, and 1 in Run B.
4. **An unexecuted validation item was recorded as passed.** In Run A both leads marked such
   items `passed: true`, with no findings, while stating in the same record that execution had
   been denied. Core checks that an inspection covers the required items and sources for the
   current state and refuses to accept one with a failed check or a finding. Where a plan
   declares a fixed check, core also requires an execution receipt for it. These runs declared
   none, and on that path nothing stopped an observation that says "not executed" from standing
   next to `passed: true`. The operator's policy also offered neither an execution tool nor a
   fixed check, so the product and the setup both contributed. Both teams' acceptance and
   submission went through; the CTO then did not propose acceptance because nothing had been
   executed, and its escalation was rejected by the separate check described in problem 1.

### Next

Fix the problems above, run the same request again under both conditions on the fixed commit, and
add the outcome here as Rev 2.

### Corrections (2026-11-10)

Rev 1 was cross-checked three times on the day it was published, by a reviewer from a different
vendor that the operator asked through a separate app, with GPT-6 Astra (Ultra) as the requested
setting; the app's actual model routing was not confirmed independently. The reviewer re-derived the figures from
room state, logs and CLI output and did not run the models again. Its reports are kept outside
the repository. By the operator's account, each finding was checked against the original records
before this revision was changed.

**First cross-check** (repository at `9eefa89`, with the raw evidence). Verdict: corrections
needed. It confirmed the final states, the turn, session and dispatch counts, the goal-room event
counts, the elapsed times, the costs and the models, and found the two language editions
consistent with each other.

| What | Before | After the first correction | Why |
| --- | --- | --- | --- |
| Team-room events | A: 19 and 20. B: 22 and 23 | A: 17 and 17. B: 18 and 18 | By the operator's account, the first count matched event IDs as substrings, so a short ID was also counted where it begins a longer one (`…-e1` inside `…-e10`), and in Run B one ID that another event only referred to was counted too. The original counting script was not kept; counting this way reproduces the old figures. The corrected figures come from each team room's own event list. |
| Model time, Run A | 370 s | 368 s | The first figure summed durations that had been rounded per call. Run B is 348 s either way. |
| Run A's CTO decision | "not recorded" | not applied and absent from the rooms; kept in the decision files | The decision exists. What failed was applying it and linking it. |
| Rejections | "No conflict, rejection or rework occurred" | No allocation conflict, no rejection of a member's or a team's work, no rework; three proposals rejected by the host | Host-level rejections did occur. |
| Problem 1 | "A model that escalates reports `blocked`" | These two calls returned `blocked`; the length limit on the first reason is stated | Two calls do not support a general rule, and the first decision would have been refused in any case. |
| Problem 2 | "The planner cannot see which roles can execute code" | The planning contract omits tool settings, leads see them, and the operator's policy contributed | The first wording blamed the product alone and was broader than the code. |
| Problem 3 | The working directory caused `cd` and `ls` to be denied | Removed; denials are counted per run and attributed to the allowed-tool list | The stated cause was wrong. |
| Operator's checks after the runs | Stated as fact | Marked as the operator's report; the example check was run again and saved; the change-detection check was not | No output had been saved. |
| Final reports | `org report` and `host report` for both runs | `org report` for both, `host report` for Run B; Run A's output saved later | Run A's report was not in the evidence archive. |

Added in the first correction: the `passed` marks on unexecuted validation in Run A (step 5,
problem 4), the exception in Run B's plan and the CTO's stronger wording (steps 1 and 7), the
legacy policy modes, the note that a valid `escalate` is applied on a clean result, and three
limits (the runs differ in more than tools; non-ASCII input; host-level rejections). The
acceptance-item table follows these changes in KJ-AC-005, KJ-AC-007 and KJ-AC-008. The rule at
the top of this document changed with the first correction: a published revision used to be left
unedited, and is now changed to correct an error, with the change listed here. The status lines in
the requirements document, `cto-harness.md` and `CLAUDE.md` were corrected together with this
record.

**Second cross-check** (the corrected text at `1370d0f`). Verdict: corrections needed. It
confirmed the corrected figures and that most first-round findings were resolved, and it found
sentences that the first correction had made wrong or broader than the evidence.

| What | After the first correction | Now | Why |
| --- | --- | --- | --- |
| Problem 1 | "The host reads `decision.json` only in that case", after "not `success`" | The host reads the file only after a clean `success` result; the two turns were rejected before that | The sentence read as the opposite of the code. "Lost" was also too strong: the files remain. |
| Problem 4, KJ-AC-005 | Core "does not know whether a check was executed" | Limited to validation with no fixed check declared; a declared fixed check requires an execution receipt | Too broad. The operator's setup is named as a second cause. |
| Problem 3 | Project files "have to be addressed by absolute path" | Run B's request told the roles to use absolute paths | The working directory alone does not force it. |
| Non-ASCII limit | "The request does not settle which reading is intended" | The implementations follow the order in the request; the README descriptions are what does not hold | The request states the order. |
| Where Run A's CTO reasons remain | Only in the decision files | In the decision files and the raw CLI results; not linked from the rooms | Too narrow. |
| Run B's CTO and risks | "Reported no unresolved risks" | Its public observation says so; its raw CLI result lists three other risks | Two different records were merged. |
| Cases in the repeated check | "The 7 validation cases from the plans" | Seven cases from Run A's implementation-team plan, applied to both | Run B's plan has its own cases, and one of them was not in the repeated check. |
| Cause of the wrong event counts | IDs that other events only referred to | Substring matching, by the operator's account; it reproduces the old figures | The cause stated first does not reproduce the old figures for Run A and only partly for Run B. |
| The reviewer | Named as a model | The requested setting, with routing unconfirmed | The request is what the reports show. |
| Planning contract fields | Five fields | Six, with remaining minutes | One was missing. |

Added in the second correction: the operator's later change to Run B's project directory and what
`evidence_current` does and does not cover (step 9). The sentence about revisions in the
documentation index was brought in line with the rule at the top of this document.

**Third check** (only the parts changed by the second correction, `1370d0f` to `fc2798f`). Pass
or fail was decided on four conditions fixed beforehand: the figures match the evidence, no
changed sentence contradicts the evidence or the code, the stated limits are kept, and the two
language editions agree. Verdict: pass. Three statements could not be confirmed from the evidence
and remain the operator's account: when and how the `__pycache__` directory appeared, how the
first event count was actually made, and which model the review app actually used.

Four wording recommendations that did not affect the verdict were applied afterwards and have not
been reviewed again: the cause of the first event count is given as the operator's account; the
reviewer's model is given as the requested setting; step 9 separates the checked output values
from the unconfirmed circumstances; and the KJ-007 status line in the requirements document now
uses the wording of problem 4.
