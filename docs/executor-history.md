> Original development record of the executor relocation. Commit hashes and work IDs refer to pre-publication history.

# Executor relocation — W-10

W-10 places the approved bridge and runtime payload in a separate `executor/` package. It does not implement `executor.run`, policy admission, automatic auth freshness, decision inboxes, resume automation or live-06. The YAML examples are illustrative, disabled, and contain no account or active policy values. The existing `lib/` product boundary is preserved.

The approved recursive AST import closure is 5 bridge + 13 runtime payload modules. The empty top-level `executor/__init__.py` is package structure, not another payload module. Runtime and bridge subdirectories are namespace packages. No additional payload module was introduced. Existing `lib` imports remain dependencies of the canonical product; their 29-node AST closure is not copied into executor. Standard-library and third-party imports are outside the moved payload count.

## Layout and invocation boundary

`from executor.bridge.provider_bridge_core import install` loads the bridge from this repository. Its `candidate` config field now names the repository root; runtime code is at `candidate/executor/runtime` and the preserved code root is `candidate`. The entrypoint/caller supplies the repository root and bridge import path. The call-local sitecustomize performs a bare import of provider_bridge_core; it does not bootstrap the repository root itself. The exact-file hook still runs as a script and uses the binding's runtime directory. Runtime local imports support both package-relative loading and that original standalone hook path. These are import/layout changes; they do not broaden the profile or alter hook judgments, ledger rows, session limits, strict controls or process-stop rules.

The five account-specific profile paths are derived from `Path.home()`. The pinned binary's path is also derived from home with the same version/checksum and no fallback. For the original account this produces the same full profile strings. The general Seatbelt `/Users` deny scope is retained. No operational profile, credential, binary or active link was changed.

## Original sources

Paths below are relative to the pre-migration preparation root. Full local evidence paths belong in the external handoff, not tracked product files. `executor/sources.json` is the machine-readable provenance manifest. Original bytes are copied before import/path rewiring; changed bytes and unified diffs are in the external W-10 evidence.

| Payload | Original relative path | Original SHA256 |
| --- | --- | --- |
| bridge.evidence_contract | provider-bridge/evidence_contract.py | 08165a4decd165ef3a4219f6903d6915f9c058c1efe28b58def78f16f6529f72 |
| bridge.provider_bridge_core | provider-bridge/provider_bridge_core.py | b38954581bfde37a5e4d0e12ded7904afd3d8cee5f6e4204dbf4417544748639 |
| bridge.provider_hook | provider-bridge/provider_hook.py | 202b41af45186de75d8f376f6bc131b06d49c0f4d14bfd49542cbdecd5e3d04c |
| bridge.sitecustomize | provider-bridge/sitecustomize.py | 170d2757690742d39cad272322942e6e1bb5b9ce42e5abe9d7dcd5262fb0bd3a |
| bridge.stage_inputs | provider-bridge/stage_inputs.py | 456205e6f0c98c05e0fe42be29fc6a1c47f15054e597d8e946d4ea5874e0062b |
| runtime.cli_hook | source/runtime/cli_hook.py | 358968090bdeb453c6948b359779262e3b430e641577b08c2778ad5ecee2ae25 |
| runtime.evidence_files | source/runtime/evidence_files.py | f5e7470be441891b783ae824c76109c92028d55235062720e0e830adb504256b |
| runtime.fixed_check_evidence | source/runtime/fixed_check_evidence.py | 7de7b62c88a61979dfc6691dc6c7316d9aff1425a016e0ebfed2fad8a33ab6b3 |
| runtime.fixed_suite_identity | source/runtime/fixed_suite_identity.py | 426a9c261add549085de17e628003bd9733745b0f1beba71d5f8b3de7b0c1adf |
| runtime.negative_readback_review | source/runtime/negative_readback_review.py | 1bcce663039c9dd387e1311e7d255d7986a8f0d66c96ab6399206bce1f771a98 |
| runtime.post_apply_readback | source/runtime/post_apply_readback.py | fa10d0c87f8c9405376733e9eb4f6de67c677d0af5c5f8c262452aa4bdfe8bdc |
| runtime.preserve_cleanup | source/runtime/preserve_cleanup.py | a5ab7fc1e4b5b7853188ad0c8feeffa2a9364adfe9b3008f4c0edc0b75b318a6 |
| runtime.process_groups_frozen | source/runtime/process_groups_frozen.py | 603e244d4250d7f11e6e78394b7fe0e4befa769177d692c33fe423b2d3bf28bc |
| runtime.read_usage_evidence | source/runtime/read_usage_evidence.py | a32fdfd5b8429a6a885359cc49a4c15128aa37994d5a1dd10318aad1f73c18eb |
| runtime.runtime_profile | source/runtime/runtime_profile.py | 8c325acb1e344b3c63bf714580546d7871688c040d1e27e178465a1609484924 |
| runtime.shared_deadline | source/runtime/shared_deadline.py | c0afd74fae18d2a33f799028d217cafaf60de48eb5fbdd76927ffef66aa70d09 |
| runtime.stdout_contract | source/runtime/stdout_contract.py | 9b00d12698c29d49f3fed9ccc293624d569fd6826fa9a153392773a2ff7803c2 |
| runtime.stdout_materialize | source/runtime/stdout_materialize.py | 199aae36779dec35d659548b8725a5d70acdcbe91a034e96a4877730a22005a2 |

## Recursive AST import graph

All imports inside functions/classes/conditionals are included; this is not a call graph. Repeated standalone/package-relative wiring targets the same payload node.

```text
bridge.provider_bridge_core:24 -> runtime.runtime_profile
bridge.provider_bridge_core:25 -> runtime.process_groups_frozen
bridge.provider_bridge_core:26 -> runtime.preserve_cleanup
bridge.provider_bridge_core:38 -> bridge.stage_inputs
bridge.provider_bridge_core:66 -> bridge.evidence_contract
bridge.provider_bridge_core:72 -> lib.execution_context
bridge.provider_hook:5 -> runtime.cli_hook
bridge.sitecustomize:5 -> bridge.provider_bridge_core
runtime.cli_hook:10 -> runtime.stdout_contract
runtime.cli_hook:52 -> runtime.read_usage_evidence
runtime.fixed_check_evidence:7 -> runtime.evidence_files
runtime.fixed_check_evidence:243 -> runtime.fixed_suite_identity
runtime.negative_readback_review:9 -> runtime.evidence_files
runtime.negative_readback_review:10 -> runtime.stdout_contract
runtime.negative_readback_review:11 -> runtime.post_apply_readback
runtime.negative_readback_review:12 -> runtime.fixed_check_evidence
runtime.negative_readback_review:125 -> lib
runtime.negative_readback_review:125 -> lib.hierarchy
runtime.negative_readback_review:201 -> lib
runtime.negative_readback_review:201 -> lib.hierarchy
runtime.negative_readback_review:275 -> lib
runtime.negative_readback_review:275 -> lib.hierarchy
runtime.post_apply_readback:9 -> runtime.evidence_files
runtime.post_apply_readback:10 -> runtime.stdout_contract
runtime.post_apply_readback:11 -> runtime.stdout_materialize
runtime.post_apply_readback:64 -> runtime.negative_readback_review
runtime.post_apply_readback:90 -> runtime.negative_readback_review
runtime.shared_deadline:3 -> lib.resource_budget
runtime.stdout_contract:86 -> runtime.post_apply_readback
runtime.stdout_materialize:8 -> runtime.shared_deadline
runtime.stdout_materialize:9 -> runtime.stdout_contract
runtime.stdout_materialize:10 -> lib.model_paths
```

In particular, `stdout_contract -> post_apply_readback -> negative_readback_review -> fixed_check_evidence -> fixed_suite_identity` remains in the closure even though the normal bridge path does not call those APIs. None of these modules is removed or replaced by a new rejection/fallback. `fixed_check_evidence` additionally reads fixed judge files as data; those are not AST imports and are not moved. The associated experimental fixed-check API is not validated by W-10 and remains a rev1.2 review candidate, not a supported/exercised path claim.

## Dry-run load evidence

The focused W-10 run completed five synthetic bridge cases and six actual sandboxed fake processes. All five cases passed and every owned process was stopped; a fresh ps observation found no remaining owned PID/group. The actual payload load set is 11 of 18. Evidence is `DRYRUN-LOADED-MODULES.json` in the external W-10 handoff, linked by SHA there. This is module loading/entry execution evidence, not proof that every function or branch ran. The verification contract unit tests are separate and are not merged into this dry-run load set.

| Payload | Dry-run observation | Observed import/entry names |
| --- | --- | --- |
| bridge.evidence_contract | loaded | executor.bridge.evidence_contract |
| bridge.provider_bridge_core | loaded | provider_bridge_core |
| bridge.provider_hook | loaded | __executed_script__ |
| bridge.sitecustomize | loaded | w10_bridge_startup |
| bridge.stage_inputs | loaded | executor.bridge.stage_inputs |
| runtime.cli_hook | loaded | cli_hook |
| runtime.evidence_files | reachable, unexercised | none |
| runtime.fixed_check_evidence | reachable, unexercised | none |
| runtime.fixed_suite_identity | reachable, unexercised | none |
| runtime.negative_readback_review | reachable, unexercised | none |
| runtime.post_apply_readback | reachable, unexercised | none |
| runtime.preserve_cleanup | loaded | preserve_cleanup |
| runtime.process_groups_frozen | loaded | process_groups_frozen |
| runtime.read_usage_evidence | loaded | read_usage_evidence |
| runtime.runtime_profile | loaded | runtime_profile |
| runtime.shared_deadline | reachable, unexercised | none |
| runtime.stdout_contract | loaded | stdout_contract |
| runtime.stdout_materialize | reachable, unexercised | none |

The seven rows marked **reachable, unexercised** remain in the package. They are rev1.2 review candidates only; none was removed. The structural executor initializer was also loaded. The provider hook row records actual runpy script entry execution in the diagnostic child; it does not pretend the script remains cached under its package name. Imports alone do not establish semantic review, live success or unobserved error branches.

## Validation scope

`tests/test_executor_bridge_offline.py` compares full profile bytes, full argv and settings bytes to golden output independently produced from the original `b3895458…` prepare_files AST, original stage_inputs and original profile builder. Hook/runtime paths and call/task/cwd/session/binding/stage inputs are held equal at the new physical layout. Golden templates substitute only fixture root/repository/home input paths and the independently rendered binding digest; they do not normalize away policy rules or accept substring matches. A separate package contract test reaches the existing verification import without the legacy directory and checks original task/receipt/current-version rejection behavior.

The five finish-classification tests preserve actual sandboxed fake process construction, the real startup/bridge/hook/group/validator paths, ledger assertions and intended refusal reasons. Hook subprocesses have a diagnostic runpy wrapper that records their imported module file paths/SHA in a finally block; stdout/stderr and the actual hook source/arguments are preserved. This wrapper is test-only; production generated settings continue to contain the exact direct hook command and are byte-compared. The fake CLI produces synthetic envelopes, not model or independent review quality. Model-zero evidence rests on executed argv and fake binary SHA as well as ledger observations; a constant alone is not provider evidence.

These checks support KJ-AC-004/008 evidence retention and KJ-AC-002 dependency clarity. They do not establish KJ-GATE-001, live quality, multi-team behavior or the later single-entry policy contract. W-11 requires its separate design review; W-12 and live-06 are not implemented or authorized here.

## Not moved

The following remaining runtime/solver files are inventoried only. No run artifacts, solver inputs or other experimental modules are copied.

| Original relative path | SHA256 |
| --- | --- |
| source/runtime/actual_adapter.py | 0356bf8b35be8788d021258d25b6fb23fec2ff1d8b65fe63ee3bd006968e8672 |
| source/runtime/actual_collector.py | 1d836bfdeb5b63473ba797b64612a495fc8470ffbebbc0a001ab5773eb1fd1f8 |
| source/runtime/articles_options_setup.py | d1dd38494f1e4d97fe75e33dd565e3a1ca59c1e1f87c3f5bdbf557ab1f9315a3 |
| source/runtime/articles_setup_contract.py | 09cb45416c225da0f014370abf6bab62ec3ab833457ccbcff98c86a3eb133471 |
| source/runtime/attempt_binding.py | 53fe44c52f7fa6d93a8a1263398e8ec6fef414e32f5c031649066cac621cd341 |
| source/runtime/attempt_outcome_evidence.py | 4e3c31db55f5b667d4d5a823962d382ddf1adb3b815819f6a277357dcc3bda19 |
| source/runtime/broker_supervision.py | b07b949cf8316069774b3edf754c63bb36f0f2dafc4b549bad95f42306e68a3d |
| source/runtime/call_boundary.py | 8664bee77c8e591ec760ff595a5e67ad83d22a808f65f5d10be63449dc614efb |
| source/runtime/check_broker.py | 5c6a5616b13f3d82eb2f8e4f6f90d2333c8211640f2ba187c13cf9413d3eedf8 |
| source/runtime/check_executor.py | 73e597a52379550e4ea90356a33d2986adc681a1e2d93bbeeaa60f2d9549e977 |
| source/runtime/check_mcp.py | 1384c913d45ef45889a5b4ef2b880695da4ac77729e6265173069856f6b1746e |
| source/runtime/check_runner.py | 34841f201de6fba8b5a51f14ffcf70f92b10f5316976c61f9660cdb598900d87 |
| source/runtime/communicate_evidence.py | fb92ff01d51a751a27a856f61b1a96df065a2fb629f996e0a49841140f75d0d0 |
| source/runtime/dependency_input_contract.py | a531e0914c634705073391b97dd60e701677a318011420077e0d2b4e2046d7b2 |
| source/runtime/directive_inbox.py | 5fbfbd57b33dc9697cb4af563e38901fa3d2d04445c5973130014aad96a03d49 |
| source/runtime/evaluator_driver.py | 52f7952fbecca8e069e9a5c74b42afffaab6b257b9b3fdbd1cca6cc5430c696c |
| source/runtime/fixed_executor.py | dab9973599df4d8873f33abe534065cdf5f72e8ac74333fa867aed51861f8bc9 |
| source/runtime/fixed_unittest_runner.py | ec93950c079a4d71ade85ee6e1c951862d7144b7a4ac459b349f26489dbd0244 |
| source/runtime/gated_adapter.py | fd5a1fac4dc1a16a9fdd77ede2b0682f9cf6dd3cb76ad3f3023f68dccb3a12db |
| source/runtime/native_cli_latest.py | 4f8302c96def98d5c4e24b6abf3ba2603b0a958dad87c53035d7ebcc7f196378 |
| source/runtime/native_manifest_transport.py | 6428d16299e319015b30e325e80851b1a516d7b72b5aacf898be4bc89290b1b5 |
| source/runtime/native_projection.py | 615c41d22530797bad016ba029ed91b83083cd4c54a80ade2d732efcfe5d0941 |
| source/runtime/oauth_subscription.py | c3a9f5525dc91d78cb14cb6e69488cf648803fe9a1fc364153aedd9f0d7c4c66 |
| source/runtime/offline_answers.py | 78b1408360bd0d33690fe3695df719a46cb02174432978ee6c038e04af88287a |
| source/runtime/offline_provider.py | e6471c83f098e823f8cff66af2b6fe21184d890be0d395156cd7f8f9b87d5006 |
| source/runtime/phase_wiring.py | 89d150c9f3854580f8a78ac5951227be6d4bb2e6a4a2045181a368d8f1b60694 |
| source/runtime/pinned_cli.py | e8378ffb93648ee5d4a0b50af575e62263fe569af9137b27a534e34d61ba488f |
| source/runtime/prepare_f0.py | a114724d12bfb2a3317568bb4bf34e17a02dddd1e5d979d59a6b0835daff472d |
| source/runtime/public_boundary_frozen.py | 93ec3f594de6f0075528426d34bedd98bc8ff9400906dbc866970f32ec4bb11c |
| source/runtime/quality_loop.py | 569156f6d17b2666f1213a53f9a98e814ecbbd2f1eef666cdffee2d3e96ace53 |
| source/runtime/real_transport.py | b9f777c71b956f20bb969df95cec44b389120f2ec5a29934f644355f789b5c22 |
| source/runtime/runner_preparation.py | f7c1afc45860a1bf03db1af6a59cab31b980d5d981ef204b3ef652ab372816d8 |
| source/runtime/seal_v5.py | fa983efadac5aa1a784e6517d833b15ddc37d168768419dcd48bdb819b53a02a |
| source/runtime/solver-inputs/cli.py | 8f46ffcf5e14ab2434f3549b346dde49811bc7c9bee0d9db3ff1f7549741a252 |
| source/runtime/solver-inputs/instructions-ko.txt | 443a3d169df3cfa050427723c1d7d9305b9fb42886c57b8348d022eb42e74088 |
| source/runtime/solver-inputs/report.py | ea90f0a32029f0a099342f743c4ad98a34b22ab8d395037b8c586fb98c9cba48 |
| source/runtime/solver-inputs/role-cto-ko.txt | d36afa109610eab057b4a6223e9ad4842a39e09a6fa2380d7ee7470cfdbc277c |
| source/runtime/solver-inputs/role-lead-ko.txt | c7e609979b1f2a24339ded4f3288feb4ec804e413d903cdb9fda97f5220aee78 |
| source/runtime/solver-inputs/role-member-ko.txt | da622558beab0c66c7e04d342484cf9687a694423f1f7bf40a2a94b58acff032 |
| source/runtime/solver-inputs/sample_records.json | 9d315bf1d5a1f7db182d9addd51c34316d6cd45d64f5f127b8a7dec94005f3be |
| source/runtime/solver-inputs/selection.py | 97ff50810f1d855466df266cee4929edf8456320b59cafd73525f399261bcfd5 |
| source/runtime/solver-inputs/task.json | 9a46f74f32451d78f73c439b67f67fd3242b725d8d62277647494da382e1491b |
| source/runtime/solver-inputs/test_public.py | 344aaa0cf61d45c5ebdc3f8795fa9ec347547484724fbfd4d7af2c7c9290c5e3 |
| source/runtime/submission_feedback.py | d78932266e522489d9a4ddce781795031ae09327de01c45b1411965e61fcc016 |
| source/runtime/subscription_cli_worker.py | 6eff02c6a5be993033071e9cd997032f7aca39fa240a321b23f371e271889a84 |
| source/runtime/temporal_output_evidence.py | 2ff14780c2940c5e98b5a47f56fb05e7f2b96f91b55b2c5758e3ebecdba61d70 |
| source/runtime/terminal_evidence.py | c1a2f56105f0eacd8e188e7387894ec5610d6804cb9a9e4ab8103c02f197d51b |
| source/runtime/test_cross_team_versions.py | 79a88da4d60d7fb867be7955848e239047f5e276c31cd34f38faa0093be150ce |
| source/runtime/test_end_to_end.py | dc1e8128053b081f48f6c343daaabbd10c67b4393e43175fea92fe0d7d2aab7f |
| source/runtime/thin_runner.py | 00ea0796ea3b9de65e23bd76368a48d4354c325b26ca0eeec17fc75e1067ee7c |


## W-11 policy-bound D1 entry

`python -m executor.run --policy <absolute-policy> --request <absolute-request> --out <absolute-run-directory>` executes the single-team `d1-development-v1` profile from this repository. The historical W-10 sections above describe relocation evidence; W-11 adds admission and the entrypoint, not live-06 acceptance. Only this profile is supported. The policy binds an existing pinned readiness reference and a private independent oracle reference. Examples contain disabled placeholders and must be completed and content-signed once before use. `approval.policy_sha256` is SHA256 of UTF-8 JSON with sorted keys, compact separators, ensure_ascii=False, after removing that field only. This is a local content/approval binding, not an asymmetric identity signature.

The executor creates the task/state/control tree itself, binds HEAD and complete source bytes without exporting another product tree, then observes readonly auth status automatically. It never logs in, refreshes credentials, changes update settings or saves raw auth identity fields. Actual auth stdout is held in memory; only four auth fields, byte counts and hashes are persisted. A fresh status/route is verified by the existing gates, at most 60 minutes old. Policy limits may tighten the reviewed 180-second call/1800-second overall/3-tool-failure bounds. The global append-only sidecar reserves before launch, keeps failed admissions consumed, and checks run/goal/total caps. Genesis uses the actual admission file path/SHA/row references. Unknown mapping remains conservatively consumed as unmapped; it is not a reset.

Each orchctl operation runs in a fresh process. Its recorded argv includes a small startup assertion and runpy invocation of the real public entrypoint. The assertion refuses entry if the expected exact bridge has not been installed, so synthetic mode cannot silently fall through to a live provider. The caller supplies bridge and installed dependency paths; orchctl supplies the product root. This is not a direct `python orchctl` argv and not a shared in-process sequence. The bridge keeps the normal pin, route, argv, model, hook, staging, profile and ledger checks. Synthetic mode binds a different fake binary and SHA, uses test-author auth/provider replies, and invokes the actual configured hook subprocesses. It demonstrates transport/state/acceptance plumbing, not real model judgment or authentication.

The private oracle is hash-bound and run outside the model-visible tree. Only after PASS does the executor publish the three-field receipt and oracle-ready binding. Final acceptance requires current artifact SHA, oracle receipt, actual CTO Read pairs and native accepted/evidence_current. Missing or unreadable stderr is an error; nonempty provider or public CLI stderr blocks acceptance independently of native applied. Strict nested failure, unresolved reservation, stale evidence, unexpected action or unproven termination stops additional calls and returns decision_required with exit 3. No automatic failed-episode replay is implemented. A terminal accepted run can be checked again read-only without auth/provider calls when the same bound inputs and current native evidence still match.

W-11b requires `retry.member_rework_max: 0`. An independent review requesting rework stops with question `rework requires overwrite of owned artifact; not supported in this profile version`, options stop/manual, and exit 3, with no further call or overwrite. Positive rework limits are rejected with W-11c 이전. Existing-target refusal and first-attempt profile generation remain unchanged. Preserved-overwrite lineage and stop-unproven confirmation automation remain outside the exercised W-11b path; unresolved native failures require a decision. W-11c is a later separately reviewed change. W-12 decision inbox/answers and human-touchpoint inventory are not implemented here. Same-cause retry is not exercised because W-11b performs no automatic rework or correction calls.

`tests/test_executor_run.py` exercises synthetic completion, terminal read-only resume, explicit rework stop, provider exit failure, independent oracle failure, missing CTO receipt Read, nonempty stderr, and unsupported positive rework policy. The fixture oracle is a small private test-author count/sum checker, not a claim that arbitrary development code or multi-team orchestration is supported. No live or real-account status call is authorized by the tests.


### W-11b follow-up review status before 03-D

Independent review did not accept the first W-11b commit. The follow-up requires verifiable historical admissions before any live auth/provider operation, including when a counter file already exists; an empty file, empty genesis or synthetic-only history is insufficient. Counter reads reject a final record without LF before any append. Cleanup errors are accumulated by registry while remaining ownership-safe cleanup continues; observation/counter/final evidence errors produce decision_required/exit 3. The external oracle is checked again immediately before and after execution. General failures retain controller evidence; the oracle-negative regression checks its exact semantic error and exit.

The unchanged evidence validator still enforces an additional 11-session ceiling. This conflicts with removing all session constants while keeping evidence_contract immutable. The follow-up does not alter that validator or claim that policy budgets above 11 are fully available. Contract correction and independent acceptance remain pending; W-11c is not started.

Terminal acceptance rechecking creates new CLI capture/result/audit files while keeping native acceptance and provider/counter consumption unchanged; it is not a filesystem-wide no-write operation. The provider-error fixture exits before SessionStart, so that fixture has no hook events. Other synthetic role fixtures execute their configured hook commands. The previous OWNED-PS-RAW retained matching PGID rows only, not the complete ps stdout.


검증기 상한은 정책값이며 코드 상수가 아니다.


### W-11c preserved single-target rework

Positive member_rework_max permits only independently rejected, native-linked member successors for summarize.py. Before the child starts, the host saves exact predecessor bytes under evidence/predecessors/<attempt>/summarize.py and appends a rework-predecessor receipt. Native member_rework_assigned, rework.source_handoff, one owned target and its recorded version are required. Only that existing target literal leaves the deny list; other denies, atomic temporary paths and unlink restrictions remain unchanged. Predecessors remain host-private. First-attempt golden bytes remain unchanged.

Zero retains the W-11b decision_required behavior. Positive mode waits for accepted member inspection before publishing its first oracle receipt, so superseded versions never get a public oracle receipt. Strict execution failure never becomes an automatic semantic rework. Rework count and consecutive (requirement ID, exact target, finding ID) limits come from the same fixed policy snapshot; no text-summary cause matching or extra budget is created. Team-level rework, decision inboxes and live completion remain outside this stage.


### W-12 file decision inbox

Post-start decisions are written exclusively to decisions/<id>.json with question, options, frozen evidence, the original signed overall deadline and run binding, then exit3. The published SHA reference is preserved separately. Write <id>.answer.json containing version=1, decision_id, decision_sha256, option and a public answer (1..1000 characters), then run the same command. No-answer checks return the same packet without auth/provider polling. Every observed answer is archived by its bytes before validation; corrections preserve earlier bytes. Consumed receipts and native input_source references prevent duplicate native user_directive/goal_resumed application. A reply never resets budgets, changes policy or accepts quality. Native user authority is explicit executor-inbox, judgment tier, no tools or adapter.

Resume requires a current native user question, completed prior turns, proven cleanup and remaining signed budget. Boundary questions keep the ordinary unreserved phase. In-inspection questions create a new native attempt bound to the original logical phase, never replay its Read evidence. Failed/uncertain episodes remain stop/manual. A planning question without root_room requires a new bound goal and says so in the packet. A new-goal answer records the route and stops; it does not silently create another run, grant budget or replay the old one. The first overall deadline persists across invocations. Terminal stop answers remain stopped on later invocations. No channel adapter or live execution is included.

The five historical C-2 negative examples are manual status-receipt execution, a hold-release utterance, budget-constant approval, manual run-directory preparation and manual result relay. tests/test_human_touchpoints.py inventories every run.py wait/file gate/Decision AST site and rejects those five forms. Dynamic file tests exercise no answer, invalid answer, immutable packet drift, expired answer, explicit stop, planning new-goal and native answer-to-final-acceptance. Native API test-author questions and synthetic providers demonstrate control flow, not real model judgment.


### W-12 / 03-E phase continuation

The controller records native question, answer directive, goal_resumed references, room/session, signed policy/source and original actor/role/phase. A callback installed by run.py in the fresh public CLI process writes phase-continuation/<new_attempt>.json after native UUID reservation and before provider reservation/spawn, then binds its exact bytes through one chained counters sidecar continuation record. Provider ledger fields and success rules are unchanged; a continuation record consumes no session. Counters reserve/outcome records still consume and finalize each real provider attempt.

stage_inputs verifies all native (a)-(f) evidence against original command/binding, original reserve and work-order, explicit registered user authority and current active state. Invalid/missing evidence is an ordinary turn, with no prefix-based receipt grant. Valid continuation reuses the exact original staged readable list and manifest, requiring all current bytes and oracle-ready receipt/code/stdout hashes; it adds no private-oracle/predecessor access. Original scrub/ready and profile generator/hook are unchanged. A newly evaluated accepted state cannot authorize a further continuation grant under the active-state requirement.

CTO review-read requires two fresh pre/post Read pairs from the current attempt's expected session and tool IDs. The controller requires that exact attempt's review-read before final acceptance. Under W14, a fixed-D1 final-report escalate after acceptance is advisory: the goal remains accepted. run.py writes an immutable decisions/<id>.json with advisory=true, post_acceptance=true and answer_expected=false, then obtains the current native org report and returns normally. The terminal turn state/action are observations, not a requirement to author report. Advisory answer bytes are archived and marked ignored; they never apply a directive, resume, reset budget or launch another provider. Literal dynamic ask-user is a separate unchanged API. Continuation is restricted to lead-review, lead-submit and cto-evaluate. The exact current evaluation attempt Read proof remains required. Test-author synthetic endpoints exercise this path and distinguish actual subprocess/hook execution from model-quality evidence. No new human-input channel is added: decisions/<id>.answer.json remains the only runtime answer channel.


### 03-F final presentation outcome

A conclusively rejected cto-final-report presentation is recorded as rejected rather than made an acceptance condition. The exception is only the exact final host step, exit 2, empty control stderr, stopped/not-timed-out control process, matching durable native rejection, successful provider/native adapter observation, observed descendant stop, complete unchanged provider ledger/counter and successful prior turns. Generic process(), provider/denial/tool-failure rules and nonterminal completion checks remain unchanged. Uncertain, failed or budget-stopped execution is blocked. Both first-run and replay then require current oracle/code/receipt, the exact evaluation attempt Read and native accepted/evidence_current. No final model retry is issued. Terminal state, action, error and safety evidence are preserved separately. A distinct current-system ps sweep is not part of this contract; per-execution ownership/stop evidence is retained.
