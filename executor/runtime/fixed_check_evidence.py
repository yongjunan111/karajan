"""Bind successfully transported fixed-check PASS/FAIL to protected bytes."""

import hashlib
import json
import re
from pathlib import Path
import sys

if __package__:
    from .evidence_files import regular
else:
    from evidence_files import regular

VERIFICATION_SCOPE = "candidate-process-reported return values only; input mutation not observed"
VERIFICATION_STATEMENT = 'Public fixed-check PASS verifies candidate-process-reported return values only; T06 input immutability is not verified. Frozen old["title"] assertion does not observe candidate-side mutation.'


def public_check_contract():
    return {
        "bridge": "json-candidate-data/v2",
        "side_effects_observed": False,
        "verification_scope": VERIFICATION_SCOPE,
        "verification_statement": VERIFICATION_STATEMENT,
        "t06_input_immutability_verified": False,
    }


def require_public_contract(value):
    if not isinstance(value, dict) or any(
        type(value.get(k)) is not type(v) or value.get(k) != v
        for k, v in public_check_contract().items()
    ):
        raise PermissionError("Fixed public check return-value scope/T06 contract missing")


def judge_files(source, candidate_files):
    """Exact trusted judge bytes; candidates are represented by data-only proxies."""
    source = Path(source).resolve()
    files = {
        name: regular(Path(__file__).parent / name)[0]
        for name in ("fixed_unittest_runner.py", "fixed_executor.py")
    }
    files["test_public.py"] = regular(source / "test_public.py")[0]
    modules = sorted(
        {p.name for p in source.glob("*.py") if p.name != "test_public.py"} | set(candidate_files)
    )
    files["fixed-unittest-scope.json"] = json.dumps(
        {
            "candidate_files": candidate_files,
            "task_root": str(source),
            "modules": [Path(p).stem for p in modules if p.endswith(".py")],
        },
        sort_keys=True,
    ).encode()
    for name in modules:
        if not name.endswith(".py"):
            continue
        module = Path(name).stem
        if (
            Path(name).name != name
            or not module.isidentifier()
            or module in sys.stdlib_module_names
            or name in files
        ):
            raise PermissionError("Candidate module conflicts with the trusted judge namespace")
        files[name] = (
            "from fixed_unittest_runner import candidate_attribute as _attribute\n"
            "def __getattr__(name):\n    return _attribute(" + repr(module) + ", name)\n"
        ).encode()
    return files


def check_payload(after, binding):
    """Recognize the actual CLI content-list hook without losing provenance.

    MCP's original dict is retained for the older transport controls. The list
    form is accepted only when it exactly matches retained raw CLI stdin bytes.
    Both forms still need a bound completed check receipt below.
    """
    response = after.get("tool_response")
    if isinstance(response, list):
        ref = after.get("raw_stdin")
        if not isinstance(ref, dict) or ref.get("normalization") is not False:
            raise PermissionError("MCP content-list response lacks original hook stdin")
        path = Path(ref.get("path", ""))
        call = Path(binding["capture_root"])
        if path.parent != call or not re.fullmatch(r"mcp-hook-stdin-[0-9a-f]{32}\.bin", path.name):
            raise PermissionError("MCP raw hook path differs from protected call")
        data, _, digest = regular(path)
        if digest != ref.get("sha256") or len(data) != ref.get("bytes"):
            raise PermissionError("MCP raw hook bytes/hash differ")
        event = json.loads(data)
        if (
            not isinstance(event, dict)
            or event.get("hook_event_name") != "PostToolUse"
            or event.get("session_id") != binding["expected_session_id"]
            or event.get("tool_name") != after["tool"]
            or event.get("tool_use_id") != after["tool_use_id"]
            or event.get("tool_input") != {}
            or event.get("tool_response") != response
            or event.get("error")
        ):
            raise PermissionError("MCP content-list differs from original CLI event")
        content = response
    elif isinstance(response, dict):
        if (
            response.get("isError") is not False
            or response.get("is_error")
            or response.get("error")
            or response.get("success") is False
        ):
            raise PermissionError("Fixed check tool execution failure")
        content = response.get("content")
    else:
        raise PermissionError("Unrecognized fixed check response")
    if (
        not isinstance(content, list)
        or len(content) != 1
        or not isinstance(content[0], dict)
        or set(content[0]) != {"type", "text"}
        or content[0]["type"] != "text"
        or not isinstance(content[0]["text"], str)
    ):
        raise PermissionError("Unrecognized fixed check content")
    payload = json.loads(content[0]["text"])
    if not isinstance(payload, dict):
        raise PermissionError("Fixed check payload must be an object")
    return payload


def unittest_verdict(proof, public_sha, exit_code, candidate_files, expected_tests=None):
    """Same classification at the executor and protected receipt consumer.

    Completed reported exceptions are FAIL, irrespective of reported flags. A failed host/measurement
    boundary cannot become a candidate verdict. The suite itself stays pinned.
    S11 (F1): expected_tests are the frozen suite's IDs derived by the parent from
    test_public.py source; the child's executed IDs and tests_run must match them.
    """
    if (
        not isinstance(proof, dict)
        or not isinstance(public_sha, str)
        or len(public_sha) != 64
        or proof.get("schema_version") != "karajan-fixed-unittest-execution/v4"
        or proof.get("module") != "test_public"
        or proof.get("completed") is not True
        or proof.get("public_module_sha256") != public_sha
        or proof.get("permission_error") is not False
        or proof.get("fixed_suite_error") is not False
        or proof.get("candidate_files") != candidate_files
        or type(exit_code) is not int
        or exit_code not in (0, 1)
        or proof.get("exit") != exit_code
    ):
        raise PermissionError("Fixed unittest completion/permission/suite binding failure")
    require_public_contract(proof)
    judge = proof.get("judge")
    executor = proof.get("executor")
    if (
        proof.get("bridge") != "json-candidate-data/v2"
        or not isinstance(judge, dict)
        or not isinstance(executor, dict)
        or type(judge.get("pid")) is not int
        or judge["pid"] <= 0
        or type(executor.get("pid")) is not int
        or executor["pid"] <= 0
        or judge["pid"] == executor["pid"]
        or judge.get("candidate_imported") is not False
        or judge.get("loaded_from_task") != []
        or not isinstance(judge.get("cwd"), str)
        or not isinstance(executor.get("cwd"), str)
        or judge["cwd"] == executor["cwd"]
        or type(executor.get("exit")) is not int
        or executor.get("exit") != 0
        or executor.get("error") is not None
    ):
        raise PermissionError("Fixed unittest judge/executor boundary invalid")
    host = proof.get("host_observed")
    if (
        not isinstance(host, dict)
        or host.get("response_pipe_closed") is not False
        or host.get("protocol_violation") is not None
        or host.get("communication_error") is not None
        or type(host.get("executor_exit")) is not int
        or host["executor_exit"] != 0
    ):
        raise PermissionError("Fixed unittest host observations invalid")
    failures = proof.get("failures")
    errors = proof.get("errors")
    tests = proof.get("tests_run")
    loads = proof.get("loader_error_count")
    if (
        not isinstance(failures, list)
        or not isinstance(errors, list)
        or type(tests) is not int
        or tests < 0
        or type(loads) is not int
        or loads < 0
        or any(
            not isinstance(r, dict)
            or not r.get("exception_class")
            or not r.get("test")
            or r.get("permission_error") is not False
            for r in failures + errors
        )
    ):
        raise PermissionError("Fixed unittest exception inventory invalid")
    for row in failures + errors:
        reported = row.get("candidate_reported")
        if row.get("executor_error") is not False or row.get("origin") not in {
            "judge",
            "candidate_reported",
        }:
            raise PermissionError("Fixed unittest host exception invalid")
        if row["origin"] == "candidate_reported":
            if (
                not isinstance(reported, dict)
                or not isinstance(reported.get("class"), str)
                or not isinstance(reported.get("message"), str)
                or type(reported.get("candidate_error")) is not bool
                or type(reported.get("permission_error")) is not bool
            ):
                raise PermissionError("Fixed unittest reported exception metadata invalid")
        elif reported is not None:
            raise PermissionError("Fixed unittest exception origin mismatch")
    outcome = proof.get("outcome")
    loaded = proof.get("module_loaded") is True
    valid = (
        outcome == "PASS"
        and exit_code == 0
        and loaded
        and tests > 0
        and not failures
        and not errors
        and loads == 0
        or outcome == "ASSERTION_FAIL"
        and exit_code == 1
        and loaded
        and tests > 0
        and bool(failures)
        and not errors
        and loads == 0
        or outcome == "CANDIDATE_ERROR"
        and exit_code == 1
        and bool(errors)
        and all(r.get("origin") == "candidate_reported" for r in errors)
        and (tests > 0 or loads > 0)
    )
    if not valid:
        raise PermissionError("Fixed unittest execution class mismatch")
    executed = proof.get("executed_tests")
    if (
        not isinstance(executed, list)
        or any(not isinstance(t, str) for t in executed)
        or executed != sorted(executed)
        or len(set(executed)) != len(executed)
    ):
        raise PermissionError("Fixed unittest executed test inventory invalid")
    if expected_tests is not None:
        expected = sorted(expected_tests)
        if tests > 0 and (executed != expected or tests != len(expected)):
            raise PermissionError(
                "Fixed unittest executed tests differ from the frozen suite definition"
            )
        if tests == 0 and executed:
            raise PermissionError("Fixed unittest executed tests without a counted run")
    if "test_results" in proof:
        results = proof["test_results"]
        allowed = {
            "passed",
            "failed",
            "error",
            "skipped",
            "expected_failure",
            "unexpected_success",
            "running",
        }
        if (
            not isinstance(results, list)
            or any(
                not isinstance(r, dict)
                or set(r) != {"test_id", "completed", "outcome"}
                or not isinstance(r["test_id"], str)
                or type(r["completed"]) is not bool
                or r["outcome"] not in allowed
                for r in results
            )
            or sorted(r["test_id"] for r in results) != executed
        ):
            raise PermissionError("Fixed unittest successful-completion inventory invalid")
        bad = {r.get("parent_test", r["test"]) for r in failures + errors}
        if any(
            r["outcome"] == "passed" and (not r["completed"] or r["test_id"] in bad)
            for r in results
        ):
            raise PermissionError("Fixed unittest success contradicts completion or parent failure")
    return outcome


def verified_checks(hooks, binding):
    checks = []
    call = Path(binding["capture_root"])
    source = Path(binding["task_root"])
    candidates = {}
    for path in call.glob("runtime-scratch/checks-*/actor-binding.json"):
        data, _, digest = regular(path)
        if digest in candidates:
            raise PermissionError("Duplicate fixed check receipt")
        candidates[digest] = (path, json.loads(data))
    pre = [
        r
        for r in hooks
        if r.get("hook_event") == "PreToolUse"
        and r.get("tool") in {"mcp__f0_checks__public_test", "mcp__f0_checks__integration_test"}
    ]
    used = set()
    for before in pre:
        tool_id = before.get("tool_use_id")
        name = before["tool"].removeprefix("mcp__f0_checks__")
        posts = [
            r
            for r in hooks
            if r.get("tool_use_id") == tool_id
            and r.get("hook_event") in {"PostToolUse", "PostToolUseFailure"}
        ]
        if not tool_id or len(posts) != 1:
            raise PermissionError("Fixed check lacks unique completion")
        after = posts[0]
        for r in (before, after):
            if (
                r.get("actor") != binding["actor"]
                or r.get("role") != binding["role"]
                or r.get("native_attempt") != binding["attempt_id"]
                or r.get("session_id") != binding["expected_session_id"]
                or r.get("tool") != before["tool"]
                or r.get("tool_input") != {}
                or r.get("denied")
                or r.get("tool_error")
            ):
                raise PermissionError("Fixed check tool provenance/input mismatch")
        if after["hook_event"] != "PostToolUse" or before["recorded_ns"] >= after["recorded_ns"]:
            raise PermissionError("Fixed check was not successfully completed in order")
        payload = check_payload(after, binding)
        digest = payload.get("receipt_sha256")
        if digest not in candidates or digest in used:
            raise PermissionError("Fixed check receipt binding missing/reused")
        path, receipt = candidates[digest]
        used.add(digest)
        python = binding["check_python"]
        if not Path(python).is_absolute():
            raise PermissionError("Pinned check interpreter required")
        argv = (
            [python, "-B", "-m", "unittest", "-v", "test_public"]
            if name == "public_test"
            else [
                python,
                "-B",
                str(source / "cli.py"),
                str(source / "sample_records.json"),
                "--json-output",
                str(path.parent / "integration.json"),
                "--markdown-output",
                str(path.parent / "integration.md"),
            ]
        )
        if (
            receipt.get("actor") != binding["actor"]
            or receipt.get("native_attempt") != binding["attempt_id"]
            or receipt.get("check") != name
            or receipt.get("trusted_capture") is not True
            or receipt.get("timeout") is not False
            or receipt.get("owned_groups_stopped") is not True
            or receipt.get("task_files_unchanged") is not True
            or type(receipt.get("exit")) is not int
            or receipt["exit"] not in (0, 1)
            or receipt.get("argv") != argv
            or receipt.get("shared_deadline") != binding["deadline"]
            or payload.get("argv") != argv
            or payload.get("exit") != receipt["exit"]
            or payload.get("check_outcome") != ("PASS" if receipt["exit"] == 0 else "FAIL")
            or payload.get("source_sha256") != receipt.get("source_sha256")
            or payload.get("task_file_sha256") != receipt.get("task_file_sha256")
            or payload.get("unittest_execution") != receipt.get("unittest_execution")
        ):
            raise PermissionError("Fixed check execution receipt differs from bound result")
        nested = list(path.parent.glob("*/receipt.json"))
        if len(nested) != 1:
            raise PermissionError("Unique fixed check execution receipt required")
        original = json.loads(regular(nested[0])[0])
        if any(receipt.get(k) != v for k, v in original.items()):
            raise PermissionError("Actor binding changed the original check execution")
        for field in ("stdout", "stderr"):
            output = regular(nested[0].parent / (field + ".txt"))[0]
            if (
                hashlib.sha256(output).hexdigest() != receipt.get(field + "_sha256")
                or payload.get(field) != output.decode()
            ):
                raise PermissionError("Fixed check output bytes differ")
        current = {p.name: regular(p)[2] for p in source.glob("*.py")}
        if current != receipt["source_sha256"]:
            raise PermissionError("Fixed check sources changed before inspection")
        files = {p.name: regular(p)[2] for p in source.iterdir() if p.is_file()}
        if files != receipt["task_file_sha256"]:
            raise PermissionError("Fixed check task/artifact bytes changed before inspection")
        if name == "public_test":
            require_public_contract(payload)
            require_public_contract(receipt)
            scratch = Path(receipt["profile"]["scratch_root"])
            judge = scratch / "judge"
            proof_path = nested[0].parent / "fixed-unittest-execution.json"
            if receipt.get("unittest_execution_path") != str(proof_path):
                raise PermissionError("Fixed unittest proof path mismatch")
            proof_bytes, _, proof_sha = regular(proof_path)
            proof = json.loads(proof_bytes)
            stdout = regular(nested[0].parent / "stdout.txt")[0]
            if (
                proof_sha != receipt.get("unittest_execution_sha256")
                or proof != receipt.get("unittest_execution")
                or not stdout.splitlines()
                or stdout.splitlines()[-1] != proof_bytes.rstrip(b"\n")
            ):
                raise PermissionError("Fixed unittest execution class/bytes mismatch")
            owned_candidates = sorted(set(binding.get("check_candidate_files", [])))
            expected_files = judge_files(source, owned_candidates)
            actual = {name: regular(judge / name)[2] for name in expected_files}
            expected_hashes = {
                name: hashlib.sha256(data).hexdigest() for name, data in expected_files.items()
            }
            if (
                actual != expected_hashes
                or receipt.get("judge_file_sha256") != expected_hashes
                or receipt.get("judge_files_unchanged") is not True
                or receipt.get("unittest_wrapper_sha256") != actual["fixed_unittest_runner.py"]
                or receipt.get("check_candidate_files") != owned_candidates
                or proof.get("judge", {}).get("cwd") != str(judge)
                or proof.get("executor", {}).get("cwd") != str(source)
            ):
                raise PermissionError("Fixed unittest trusted judge copies/ownership differ")
            if __package__:
                from .fixed_suite_identity import fixed_test_ids
            else:
                from fixed_suite_identity import fixed_test_ids
            try:
                expected = fixed_test_ids(source / "test_public.py")
            except (SyntaxError, ValueError, OSError) as error:
                raise PermissionError(
                    "Frozen public suite identity unreadable: " + str(error)
                ) from error
            if receipt.get("expected_test_ids") != expected:
                raise PermissionError("Fixed unittest expected suite identity mismatch")
            unittest_verdict(
                proof,
                receipt["source_sha256"].get("test_public.py"),
                receipt["exit"],
                owned_candidates,
                expected,
            )
        elif receipt["exit"] != 0:
            raise PermissionError("Fixed CLI failure is not an assertion verdict")
        checks.append(
            {
                "path": str(path),
                "sha256": digest,
                "raw": receipt,
                "check_outcome": payload["check_outcome"],
                "tool_use_id": tool_id,
                "verification": public_check_contract() if name == "public_test" else None,
                "execution_receipt": str(nested[0]),
                "execution_sha256": regular(nested[0])[2],
            }
        )
    if len(used) != len(candidates):
        raise PermissionError("Unpaired fixed check execution receipt")
    return checks
