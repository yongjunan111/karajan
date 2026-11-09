"""Full original-output comparisons and independent package contracts."""

from pathlib import Path
from types import SimpleNamespace
import ast
import copy
import hashlib
import json
import os
import re
import shlex
import sys
import uuid

import pytest

REPO = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("role,index", [("planning", 1), ("lead", 2), ("member", 3)])
def test_original_b389_profile_argv_settings_bytes(tmp_path, role, index):
    from executor.bridge import provider_bridge_core as core
    from executor.runtime.runtime_profile import build

    golden = json.loads((REPO / "tests/fixtures/executor_prepare_golden.json").read_text())
    assert (
        golden["reference_core_sha256"]
        == "b38954581bfde37a5e4d0e12ded7904afd3d8cee5f6e4204dbf4417544748639"
    )
    assert (
        golden["reference_profile_sha256"]
        == "8c325acb1e344b3c63bf714580546d7871688c040d1e27e178465a1609484924"
    )
    run = tmp_path / "run"
    task = run / "task"
    task.mkdir(parents=True)
    (task / "REQUIREMENTS.md").write_text("Synthetic fixed input; no model execution.\n")
    capture = run / "private-provider-capture"
    capture.mkdir()
    private = run / "oracle-private"
    private.mkdir()
    attempt = str(index) * 32
    call = capture / attempt
    call.mkdir()
    (call / "runtime-scratch").mkdir()
    cwd = task if role == "member" else task / ".karajan-host-output/fixture" / role
    cwd.mkdir(parents=True, exist_ok=True)
    cfg = {
        "models": {"fixture": "synthetic-fixed-model"},
        "binary": str(tmp_path / "synthetic-bin/claude"),
        "session_env_root": str(tmp_path / "synthetic-session-env"),
    }
    order = {
        "peer": "fixture",
        "cwd": str(cwd),
        "task": {"description": "Synthetic fixed contract"},
        "execution": {},
    }
    if role != "member":
        order["host_protocol"] = {"role": role}
    work = call / "native-work-order.json"
    work.write_text(json.dumps(order, indent=2))
    tree = ast.parse(Path(core.__file__).read_text())
    install = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "install")
    prepare = next(
        n for n in install.body if isinstance(n, ast.FunctionDef) and n.name == "prepare_files"
    )
    # Execute the actual moved builder only, never install/Protected/provider.
    ns = {
        **core.__dict__,
        "cfg": cfg,
        "candidate": REPO,
        "task": task,
        "private": private,
        "run": run,
        "capture": capture,
        "build": build,
        "uuid": SimpleNamespace(uuid4=lambda: uuid.UUID("00000000-0000-0000-0000-000000000001")),
    }
    exec(compile(ast.Module(body=[prepare], type_ignores=[]), core.__file__, "exec"), ns)
    argv, kw, _ = ns["prepare_files"](
        call,
        order,
        attempt,
        [
            cfg["binary"],
            "--print",
            "--model",
            "synthetic-fixed-model",
            "--allowedTools",
            "Read,Write",
        ],
        {"env": {"DISABLE_AUTOUPDATER": "1", "DISABLE_UPDATES": "1"}},
        work,
    )
    expected = golden["cases"][role]

    def render(value):
        return (
            value.replace("${CASE_REGEX_JSON}", json.dumps(re.escape(str(tmp_path)))[1:-1])
            .replace("${CASE}", str(tmp_path))
            .replace("${REPO}", str(REPO))
            .replace("${HOME}", str(Path.home()))
            .replace("${PYTHON}", sys.executable)
            # The golden was recorded as uid 501; the profile names the current user's dirs.
            .replace("/claude-501", f"/claude-{os.getuid()}")
        )

    binding = render(expected["binding"]).encode()
    assert (call / "hook-binding.json").read_bytes() == binding
    settings = (
        render(expected["settings"])
        .replace("${BINDING_SHA}", hashlib.sha256(binding).hexdigest())
        .encode()
    )
    assert (call / "settings.json").read_bytes() == settings
    assert (call / "role.sb").read_bytes() == render(expected["profile"]).encode()
    assert argv == [render(x) for x in expected["argv"]]
    assert kw["env"] == {k: render(v) for k, v in expected["env"].items()}
    # Exact full output equality above includes every rule, not substring approval.
    assert not (run / "provider-ledger.jsonl").exists()


def _schema():
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "attempt_id": {"type": "string"},
            "status": {"enum": ["success", "blocked", "failed"]},
            "tests": {"type": "array", "items": {}},
            "artifacts": {"type": "array", "items": {}},
        },
        "required": ["attempt_id", "status", "tests", "artifacts"],
    }


def _verification_order(tmp_path):
    from executor.runtime.stdout_contract import digest

    root = tmp_path / "task"
    root.mkdir()
    target = root / "result.txt"
    content = "model bytes\n"
    target.write_text(content)
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    model = evidence / "model.txt"
    model.write_text(content)
    actor = "fixture-member"
    attempt = "a" * 32
    payload = {
        "status": "awaiting_verification",
        "attempt_id": attempt,
        "source_contents": [{"path": "result.txt", "content": content}],
    }

    def save(name, value):
        path = evidence / name
        path.write_text(json.dumps(value))
        return {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}

    provider = save("provider.json", {"is_error": False, "structured_output": payload})
    stop = save(
        "stop.json",
        {
            "attempt_id": attempt,
            "actor": actor,
            "captured_groups_stopped": True,
            "process_exit_codes": [0],
        },
    )
    row = {
        "path": "result.txt",
        "target": str(target),
        "after_sha256": hashlib.sha256(content.encode()).hexdigest(),
        "before_sha256": None,
        "model_bytes": str(model),
    }
    app = save(
        "application.json",
        {
            "status": "complete",
            "attempt_id": attempt,
            "actor": actor,
            "task_completion_claimed": False,
            "model_payload_sha256": digest(payload),
            "provider_stdout": provider,
            "stop_proof": stop,
            "completed_ns": 1,
            "files": [row],
        },
    )
    task = {"description": "independent package verification fixture"}
    return {
        "peer": actor,
        "cwd": str(root),
        "task": task,
        "execution": {"hierarchy": {"owned_files": ["result.txt"]}},
        "_trusted_readback_phase": "verification",
        "_trusted_post_apply_versions": {
            "native_attempt": "b" * 32,
            "implementation_attempt": attempt,
            "implementation_provider": provider,
            "implementation_application": app,
            "implementation_stop": stop,
            "task_sha256": digest(task),
            "files": {"result.txt": row},
        },
    }


def test_package_verification_branch_without_legacy_import_path(tmp_path):
    from executor.runtime import stdout_contract

    assert not any("candidate20-preparation" in str(p) for p in sys.path)
    order = _verification_order(tmp_path)
    result = stdout_contract.contract(order, "c" * 32, _schema())
    assert result["kind"] == "readback"
    assert result["readback_versions"] == order["_trusted_post_apply_versions"]
    assert (
        result["owned_files"]["result.txt"]["before_sha256"]
        == order["_trusted_post_apply_versions"]["files"]["result.txt"]["after_sha256"]
    )
    assert (
        result["validator_sha256"]
        == hashlib.sha256(Path(stdout_contract.__file__).read_bytes()).hexdigest()
    )
    assert "source_contents" not in result["schema"]["properties"]
    assert result["schema"]["properties"]["readback_observations"]["items"]["properties"]["path"][
        "enum"
    ] == ["result.txt"]


@pytest.mark.parametrize(
    "change,reason",
    [
        ("task", "Original task changed"),
        ("stop", "Post-apply evidence reference changed"),
        ("current", "Applied current version differs"),
    ],
)
def test_package_verification_keeps_existing_rejections(tmp_path, change, reason):
    from executor.runtime.stdout_contract import contract

    order = _verification_order(tmp_path)
    if change == "task":
        order["task"]["description"] = "changed task"
    elif change == "stop":
        Path(order["_trusted_post_apply_versions"]["implementation_stop"]["path"]).write_text("{}")
    else:
        (Path(order["cwd"]) / "result.txt").write_text("not the model bytes\n")
    with pytest.raises(PermissionError, match=reason):
        contract(order, "c" * 32, _schema())


@pytest.mark.parametrize("phase,kind", [(None, "sources"), ("implementation", "sources")])
def test_other_member_contract_phases_unchanged(tmp_path, phase, kind):
    from executor.runtime.stdout_contract import contract

    order = _verification_order(tmp_path)
    if phase is None:
        order.pop("_trusted_readback_phase")
    else:
        order["_trusted_readback_phase"] = phase
    result = contract(order, "c" * 32, _schema())
    assert result["kind"] == kind and "source_contents" in result["schema"]["properties"]
    if phase == "implementation":
        assert result["schema"]["properties"]["status"]["enum"] == [
            "awaiting_verification",
            "blocked",
            "failed",
        ]


def test_invalid_readback_phase_keeps_rejection(tmp_path):
    from executor.runtime.stdout_contract import contract

    order = _verification_order(tmp_path)
    order["_trusted_readback_phase"] = "unknown"
    with pytest.raises(PermissionError, match="Readback phases require exact member ownership"):
        contract(order, "c" * 32, _schema())
