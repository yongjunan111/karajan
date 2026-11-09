"""Actual process boundaries; authored fixture judgments are never model evidence."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest
import yaml


def test_eleven_fresh_cli_processes_return_native_acceptance(tmp_path):
    task = tmp_path / "task"
    task.mkdir()
    state = tmp_path / "state"
    helpers = Path(__file__).parent / "helpers"
    goal = dict(
        request_id="cli-fixture",
        cwd=str(task),
        description="Authored offline single-team task",
        acceptance_criteria=["Actual interface is v2"],
        validation=["Read actual output"],
        teams=[
            dict(
                id="dev",
                description="Own interface",
                acceptance_criteria=["Interface available"],
                validation=["Read output"],
                covers_goal=[1],
                capabilities=["dev"],
                scope="Own dev.txt",
                owned_files=["dev.txt"],
                depends_on=[],
            )
        ],
        interfaces=[],
        integration_checks=[dict(criterion=1, team="dev", path="dev.txt", contains="interface=v2")],
    )
    actors = [
        dict(
            peer=name,
            roles=[role],
            tier=tier,
            capabilities=caps,
            available=True,
            remaining_minutes=30,
            adapter={"kind": "authored-process-fixture"},
        )
        for name, role, tier, caps in [
            ("dot", "cto", "judgment", ["review"]),
            ("dev-lead", "lead", "judgment", ["dev", "team-lead"]),
            ("dev-member", "member", "small", ["dev"]),
        ]
    ]
    policy = dict(
        actors=actors,
        budget_mode="overall",
        failure_policy="strict",
        limits=dict(max_dispatches=20, max_minutes=30),
    )
    seed = dict(
        request_id="cli-fixture", message="Authored process integration fixture", cwd=str(task)
    )
    for name, value in [("case", {"goal": goal}), ("seed", seed), ("policy", policy)]:
        (tmp_path / (name + ".json")).write_text(json.dumps(value))
    commands = [["init"]]
    for name, kind, caps in [
        ("dot", "reviewer", "review"),
        ("dev-lead", "worker", "dev,team-lead"),
        ("dev-member", "worker", "dev"),
    ]:
        commands.append(
            ["peer", "add", name, "--type", kind, "--cwd", str(task), "--capabilities", caps]
        )
    commands.append(
        [
            "host",
            "prepare",
            "--file",
            str(tmp_path / "seed.json"),
            "--policy",
            str(tmp_path / "policy.json"),
            "--by",
            "dot",
        ]
    )
    for turn in ["plan", "route-allocation", "route-execution", "evaluate", "final-report"]:
        commands.append(
            ["host", "step", "cli-fixture", "--turn", turn, "--by", "dot", "--allow-live"]
        )
    commands.append(["host", "report", "cli-fixture"])
    env = {**os.environ, "KARAJAN_STATE_ROOT": str(state)}
    for number, args in enumerate(commands):
        child = subprocess.run(
            [sys.executable, str(helpers / "offline_cli_entry.py"), str(tmp_path), *args],
            cwd=task,
            env=env,
            text=True,
            capture_output=True,
        )
        (tmp_path / f"cli-{number:02d}-stdout.txt").write_text(child.stdout)
        (tmp_path / f"cli-{number:02d}-stderr.txt").write_text(child.stderr)
        assert child.returncode == 0, child.stderr
    calls = [json.loads(x) for x in (tmp_path / "processes.jsonl").read_text().splitlines()]
    assert len(calls) == len({x["pid"] for x in calls}) == 11
    assert (task / "dev.txt").read_text() == "interface=v2"
    native = yaml.safe_load(child.stdout)["turns"]["final-report"]["result"]
    assert native["accepted"] is True
    assert native["evidence_current"] is True


@pytest.mark.skipif(
    "KARAJAN_COMPAT_ORIGINAL_SNAPSHOT" not in os.environ,
    reason="set KARAJAN_COMPAT_ORIGINAL_SNAPSHOT to a copy of the pre-integration product tree",
)
def test_existing_accepted_goal_and_receipts_survive_new_code_without_rewrite(tmp_path):
    original = Path(os.environ["KARAJAN_COMPAT_ORIGINAL_SNAPSHOT"])
    snapshot = tmp_path / "old-product"
    shutil.copytree(original, snapshot)
    task = tmp_path / "task"
    task.mkdir()
    state = tmp_path / "state"
    helper = Path(__file__).parent / "helpers/legacy_receipt_probe.py"
    env = {**os.environ, "KARAJAN_STATE_ROOT": str(state)}
    create = subprocess.run(
        [sys.executable, str(helper), str(snapshot), str(task), str(state), "create"],
        env=env,
        capture_output=True,
        text=True,
    )
    assert create.returncode == 0, create.stderr
    before = {
        str(f.relative_to(state)): hashlib.sha256(f.read_bytes()).hexdigest()
        for f in state.rglob("*")
        if f.is_file()
    }
    product = Path(__file__).resolve().parents[1]
    consume = subprocess.run(
        [sys.executable, str(helper), str(product), str(task), str(state), "consume"],
        env=env,
        capture_output=True,
        text=True,
    )
    assert consume.returncode == 0, consume.stderr
    after = {
        str(f.relative_to(state)): hashlib.sha256(f.read_bytes()).hexdigest()
        for f in state.rglob("*")
        if f.is_file()
    }
    assert before == after
    result = json.loads(consume.stdout)
    assert result["accepted"] is result["evidence_current"] is True
    assert result["policy"].get("budget_mode", "legacy") == "legacy"
    assert result["policy"]["limits"]["max_member_reworks"] == 1
    assert result["policy"]["limits"]["max_team_reworks"] == 1
