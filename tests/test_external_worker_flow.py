"""Real CLI/worker subprocesses, isolated product/task/state; no AI or tmux.

The runtime transport is deliberately outside this test. A fake worker follows
the exact generated instructions; real dispatch/launch remains a separate gate.
"""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest
import yaml


REPO = Path(__file__).resolve().parents[1]
# A read-only source override lets this same test compare the baseline snapshot
# with the fix. All commands still run against a temporary copy, never source.
PRODUCT_SOURCE = Path(os.environ.get("KARAJAN_TEST_PRODUCT_SOURCE", REPO))
WORKER = Path(__file__).parent / "helpers" / "fake_contract_worker.py"


def _run(argv, cwd, env, *, check=True):
    result = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=30)
    if check:
        assert result.returncode == 0, result.stdout + result.stderr
    return result


def _snapshot(path):
    return {
        str(p.relative_to(path)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in path.rglob("*")
        if p.is_file()
    }


@pytest.fixture
def external_flow(tmp_path):
    product = tmp_path / "product code"
    product.mkdir()
    shutil.copy2(PRODUCT_SOURCE / "orchctl", product / "orchctl")
    shutil.copytree(
        PRODUCT_SOURCE / "lib", product / "lib", ignore=shutil.ignore_patterns("__pycache__")
    )
    task = tmp_path / "작업 project"
    task.mkdir()
    state = tmp_path / "operator state"
    stale = tmp_path / "old terminal state"
    stale.mkdir()
    (stale / "sentinel.txt").write_text("must not change\n")
    # A repository-local decoy must not become the real operating state.
    decoy = product / ".orchestrator"
    decoy.mkdir()
    (decoy / "sentinel.txt").write_text("product copy is not live state\n")
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    env.update(KARAJAN_STATE_ROOT=str(state), PYTHONDONTWRITEBYTECODE="1")

    def cli(*args, check=True):
        return _run([sys.executable, str(product / "orchctl"), *args], task, env, check=check)

    _run(["git", "init", "-q", str(task)], task, env)
    (task / "seed.txt").write_text("isolated fixture\n")
    _run(["git", "add", "seed.txt"], task, env)
    _run(
        [
            "git",
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "fixture",
        ],
        task,
        env,
    )
    cli("init")
    cli("peer", "add", "worker-a", "--type", "worker", "--cwd", str(task))
    cli("peer", "add", "reviewer-a", "--type", "reviewer", "--cwd", str(task))
    cli("room", "create", "flow-room", "--name", "Fixture", "--goal", "Record a verified result")
    cli("room", "memory", "flow-room", "--execution-cwd", str(task))
    cli(
        "room",
        "contract",
        "flow-room",
        "--acceptance-criterion",
        "Result in assigned task directory",
    )
    cli(
        "handoff",
        "create",
        "flow-task",
        "--room",
        "flow-room",
        "--to",
        "worker-a",
        "--task",
        "Compute 2 + 3 and save the result",
        "--execution-mode",
        "direct",
        "--acceptance-criterion",
        "Result is five",
        "--validation",
        "Check the arithmetic",
    )
    cli(
        "session",
        "upsert",
        "flow-session",
        "--peer-id",
        "worker-a",
        "--room-id",
        "flow-room",
        "--handoff-id",
        "flow-task",
        "--cwd",
        str(task),
        "--status",
        "busy",
        "--mode",
        "ephemeral",
    )
    return product, task, state, stale, decoy, env, cli


@pytest.mark.parametrize("packet_kind", ["brief", "bootstrap"])
def test_generated_instructions_reach_external_state_through_real_worker(
    external_flow, packet_kind
):
    product, task, state, stale, decoy, env, cli = external_flow
    stale_before, decoy_before = _snapshot(stale), _snapshot(decoy)
    if packet_kind == "brief":
        packet = task / "brief.md"
        packet.write_text(cli("handoff", "brief", "flow-task").stdout)
    else:
        cli("session", "bootstrap", "flow-session")
        packet = state / "runtime" / "bootstrap" / "flow-session.md"

    # Simulate a terminal server that retained an unrelated state environment.
    worker_env = dict(
        env,
        KARAJAN_STATE_ROOT=str(stale),
        ORCHCTL_PYTHON=sys.executable,
        ORCHCTL_SCRIPT=str(product / "orchctl"),
        ORCH_HANDOFF_ID="flow-task",
        ORCH_SESSION_ID="flow-session",
        ORCH_ROOM_ID="flow-room",
    )
    _run([sys.executable, str(WORKER), str(packet)], task, worker_env)
    result = json.loads((task / "worker-result.json").read_text())
    assert result["answer"] == 5
    assert Path(result["cwd"]).resolve() == task.resolve()
    assert result["inherited_state_root"] == str(stale)
    handoff_path = state / "handoffs" / "flow-task.yaml"
    handoff = yaml.safe_load(handoff_path.read_text())
    assert handoff["handoff"]["status"] == "completed"
    assert handoff["resolution"]["completed_by"] == "worker-a"

    # Completion is not approval, and the worker cannot approve itself.
    denied = cli("handoff", "approve", "flow-task", "--by", "worker-a", check=False)
    assert denied.returncode != 0
    assert not yaml.safe_load(handoff_path.read_text()).get("review", {}).get("outcome")
    review = cli("handoff", "review", "flow-task")
    assert "worker-result.json" in review.stdout
    cli("handoff", "approve", "flow-task", "--by", "reviewer-a")
    assert yaml.safe_load(handoff_path.read_text())["review"]["outcome"] == "approved"

    cli("session", "checkpoint", "flow-session", "--event", "manual-checkpoint")
    cli("session", "bootstrap", "flow-session")
    refreshed = (state / "runtime" / "bootstrap" / "flow-session.md").read_text()
    assert "flow-task" in refreshed
    assert len(list((state / "runtime" / "checkpoints").glob("*.md"))) == 1
    assert _snapshot(stale) == stale_before
    assert _snapshot(decoy) == decoy_before

    report_result = cli("session", "archive-report", "flow-session")
    report_path = Path(report_result.stdout.strip())
    assert report_path.is_relative_to(state)
    report = yaml.safe_load(report_path.read_text())
    assert Path(report["git"]["cwd"]).resolve() == task.resolve()
    actual_head = _run(["git", "rev-parse", "HEAD"], task, env).stdout.strip()
    assert report["git"]["head_sha"] == actual_head
    cli("session", "archive", "flow-session", "--from-report", str(report_path))
    assert _snapshot(stale) == stale_before
    assert _snapshot(decoy) == decoy_before

    # No assertion that a live runtime has been released: that lifecycle is
    # intentionally not implemented by this path-isolation milestone.
    session = yaml.safe_load((state / "runtime" / "sessions" / "flow-session.yaml").read_text())
    assert session["session"]["handoff_id"] == "flow-task"
    assert session["session"]["archive"]["status"] == "archived"
    assert (task / "worker-result.json").is_file()
