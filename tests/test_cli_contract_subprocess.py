"""SYNTHETIC local state; exercise the real canonical public CLI, no models."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import yaml

from lib import hierarchy as org, storage
from tests.test_hierarchy import setup, prepare_reviewed, spec, authored_member_inspection
from tests.test_revision1_core_smoke import orch_state
from tests.test_strict_member_native_worker import native, fail, hashes

PRODUCT = Path(__file__).resolve().parents[1]


def cli(tmp_path, *args):
    env = {
        **os.environ,
        "KARAJAN_STATE_ROOT": str(storage.ORCHESTRATOR_DIR),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    assert not env.get("KJ_BRIDGE_CONFIG")
    argv = [sys.executable, "-B", str(PRODUCT / "orchctl"), *args]
    result = subprocess.run(argv, cwd=tmp_path, env=env, capture_output=True, text=True)
    with (tmp_path / "cli-calls.jsonl").open("a") as stream:
        stream.write(
            json.dumps(
                {
                    "argv": argv,
                    "exit": result.returncode,
                    "stdout": result.stdout,
                    "stderr": result.stderr,
                }
            )
            + "\n"
        )
    return result


def configured(tmp_path, mode="legacy"):
    request, policy = setup(tmp_path)
    policy["failure_policy"] = mode
    member = next(item for item in policy["actors"] if item["peer"] == "dev-member")
    member["adapter"] = {
        "kind": "offline-fixture",
        "enabled": True,
        "files": {"dev.txt": "interface=v2"},
    }
    room = prepare_reviewed(request, policy)["room"]
    child = org.delegate(room, "dev", "dev-lead", [spec("dev")])["children"][0]
    return room, child


def test_strict_member_failure_is_handled_before_another_execution(orch_state, tmp_path):
    room, first, second = native(tmp_path, "strict")
    failed = fail(first)
    before = hashes()
    result = cli(tmp_path, "org", "execute", second, "--by", "dev-lead")
    assert result.returncode == 2
    assert result.stdout == "" and result.stderr.startswith("Error: ")
    assert "Traceback" not in result.stderr
    assert hashes() == before
    assert org._read(first)["execution"]["cto"]["runtime"] == failed
    assert not org._read(second)["execution"]["cto"].get("runtime")
    assert org._root(room)[1]["dispatches"] == 1


def test_offline_execute_stdout_is_one_yaml_mapping(orch_state, tmp_path):
    _, child = configured(tmp_path)
    result = cli(tmp_path, "org", "execute", child, "--by", "dev-lead")
    assert result.returncode == 0, result.stderr
    value = yaml.safe_load(result.stdout)
    assert isinstance(value, dict) and next(iter(value)) in ("status", "state")
    assert value["state"] == "returned" and value["result"]["status"] == "success"
    assert "Handoff '" not in result.stdout


def test_independent_review_stdout_is_one_yaml_mapping(orch_state, tmp_path):
    _, child = configured(tmp_path)
    execution = cli(tmp_path, "org", "execute", child, "--by", "dev-lead")
    assert execution.returncode == 0, execution.stderr
    context = org.member_review_context(child, "dev-lead")
    inspection = authored_member_inspection(context, True, "SYNTHETIC independent file inspection")
    path = tmp_path / "inspection.json"
    path.write_text(json.dumps(inspection))
    result = cli(
        tmp_path,
        "org",
        "review",
        child,
        "--by",
        "dev-lead",
        "--accept",
        "--inspection",
        str(path),
        "--note",
        "SYNTHETIC independent acceptance",
    )
    assert result.returncode == 0, result.stderr
    value = yaml.safe_load(result.stdout)
    assert isinstance(value, dict) and value["outcome"] == "accepted"
    assert "Handoff '" not in result.stdout


def test_strict_question_resume_binds_current_event(orch_state, tmp_path):
    room, _ = configured(tmp_path, "strict")
    paused = cli(
        tmp_path,
        "org",
        "escalate",
        room,
        "--team",
        "dev",
        "--by",
        "dev-lead",
        "--note",
        "SYNTHETIC current CTO question",
    )
    assert paused.returncode == 0, paused.stderr
    organization = org._root(room)[1]
    assert organization["status"] == "needs_cto"
    question = organization["decisions"][-1]["event_id"]
    result = cli(
        tmp_path,
        "org",
        "resume",
        room,
        "--by",
        "dot",
        "--answer-to",
        question,
        "--note",
        "SYNTHETIC scoped answer",
    )
    assert result.returncode == 0, result.stderr
    assert yaml.safe_load(result.stdout)["status"] == "active"
    organization = org._root(room)[1]
    answered = next(item for item in organization["decisions"] if item["event_id"] == question)
    assert organization["status"] == "active" and answered["answered"] is True
    assert answered["answer"]["question_id"] == question
    assert organization["dispatches"] == 0


def test_unknown_goal_is_a_handled_cli_error(orch_state, tmp_path):
    result = cli(tmp_path, "org", "report", "no-such-room")
    assert result.returncode == 2 and result.stdout == ""
    assert result.stderr.startswith("Error: Unknown goal room: no-such-room")
    assert "Traceback" not in result.stderr


def test_isolated_entrypoint_core_doctor(orch_state, tmp_path):
    setup(tmp_path)
    argv = [sys.executable, "-I", "-B", str(PRODUCT / "orchctl"), "doctor", "--core"]
    env = {
        **os.environ,
        "KARAJAN_STATE_ROOT": str(storage.ORCHESTRATOR_DIR),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    result = subprocess.run(argv, cwd=tmp_path, env=env, capture_output=True, text=True)
    (tmp_path / "isolated-cli.json").write_text(
        json.dumps(
            {
                "argv": argv,
                "exit": result.returncode,
                "stdout": result.stdout,
                "stderr": result.stderr,
            }
        )
    )
    assert result.returncode == 0, result.stderr
    assert "Core result:" in result.stdout and "Traceback" not in result.stderr
