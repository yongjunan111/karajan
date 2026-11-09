"""SYNTHETIC actual public CLI + CLIWorkerAdapter; no provider/auth/network.

Only official latest metadata and the explicitly authorized descendant faults are
replaced in a fresh subprocess. Positive remaining is propagation fault injection,
not a claim that a real process can survive SIGKILL. Guard cleanup is separate.
"""

import copy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
import yaml

from lib import cli_worker, hierarchy as org, host_protocol as host, storage
from lib.hierarchy_sequence import HierarchyStopped, require_member_completed
from tests.test_hierarchy import setup, prepare_reviewed, spec
from tests.test_revision1_core_smoke import orch_state

PRODUCT = Path(__file__).resolve().parents[1]


def configured(tmp_path, fault):
    hooks = tmp_path / "test-hooks"
    hooks.mkdir()
    (hooks / "sitecustomize.py").write_text(
        """import json
from pathlib import Path
from lib import cli_latest, cli_worker
cli_latest.require_latest = lambda identity, provider='claude': {
    'provider': provider, 'version': identity['version'],
    'test_only': 'official network metadata replaced; actual local fake CLI'}
FAULT = """
        + repr(fault)
        + """
HERE = Path(__file__).resolve().parent
if FAULT == 'unavailable':
    cli_worker._descendants = lambda root_pid, **kwargs: None
elif FAULT == 'remaining':
    def remaining(seen):
        assert seen, 'Real grandchild must have been observed before injecting remaining'
        with (HERE/'injected-remaining.jsonl').open('a') as stream:
            stream.write(json.dumps({'seen': seen, 'fault': 'positive remaining; no real stop attempted'})+'\\n')
        return {'seen': len(seen), 'stopped': [], 'remaining': sorted(seen)}
    cli_worker._stop_descendants = remaining
"""
    )
    fake = tmp_path / "fake-claude"
    fake.write_text(r"""#!/usr/bin/env python3
import json, os, subprocess, sys, time
from pathlib import Path
HERE = Path(__file__).resolve().parent
with (HERE/'fake-invocations.jsonl').open('a') as stream:
    stream.write(json.dumps({'pid': os.getpid(), 'argv': sys.argv[1:]})+'\n')
if sys.argv[1:] == ['--version']:
    print('9.9.9 (Claude Code)')
    raise SystemExit(0)
raw = sys.stdin.read()
envelope = json.loads(raw[raw.index('{'):])
order = envelope['work_order']
if (HERE/'spawn-grandchild').exists():
    code = "import os,time;from pathlib import Path;Path("+repr(str(HERE/'grandchild.pid'))+").write_text(str(os.getpid()));time.sleep(60)"
    subprocess.Popen([sys.executable, '-c', code], start_new_session=True,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.monotonic()+3
    while not (HERE/'grandchild.pid').exists() and time.monotonic()<deadline:
        time.sleep(0.01)
    assert (HERE/'grandchild.pid').is_file()
    time.sleep(1)
artifacts = []
if 'host_protocol' in order:
    decision = {'attempt_id': envelope['attempt_id'], 'action': 'escalate',
                'arguments': {}, 'note': 'SYNTHETIC no-model protocol transport'}
    (Path(order['cwd'])/'decision.json').write_text(json.dumps(decision))
    artifacts = ['decision.json']
print(json.dumps({'is_error': False, 'total_cost_usd': 0, 'structured_output': {
    'attempt_id': envelope['attempt_id'], 'status': 'success', 'artifacts': artifacts,
    'summary': 'SYNTHETIC fake CLI, no model', 'tests': [], 'risks': []}}))
""")
    fake.chmod(0o700)
    if fault == "remaining":
        (tmp_path / "spawn-grandchild").write_text("SYNTHETIC propagation fault")
    config = dict(
        kind="cli",
        enabled=True,
        provider="claude",
        binary=str(fake),
        model="fixture-only",
        max_budget_usd=1,
        timeout_seconds=15,
    )
    return hooks, config


def cli(tmp_path, hooks, *args):
    env = {
        **os.environ,
        "KARAJAN_STATE_ROOT": str(storage.ORCHESTRATOR_DIR),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": os.pathsep.join([str(hooks), str(PRODUCT)]),
    }
    assert not env.get("KJ_BRIDGE_CONFIG")
    argv = [sys.executable, "-B", str(PRODUCT / "orchctl"), *args]
    result = subprocess.run(argv, cwd=tmp_path, env=env, capture_output=True, text=True)
    with (tmp_path / "public-cli.jsonl").open("a") as stream:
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


def calls(tmp_path):
    path = tmp_path / "fake-invocations.jsonl"
    return path.read_text() if path.exists() else ""


def assert_actual_worker(tmp_path, phase="after-product"):
    snapshots = []
    rows = [json.loads(line) for line in calls(tmp_path).splitlines()]
    assert any(row["argv"] == ["--version"] for row in rows)
    workers = [row for row in rows if "--print" in row["argv"]]
    assert workers and all("--json-schema" in row["argv"] for row in workers)
    try:
        for row in workers:
            argv = ["/bin/ps", "-p", str(row["pid"]), "-o", "pid=,stat=,lstart="]
            state = subprocess.run(argv, capture_output=True, text=True)
            snapshots.append(
                {
                    "worker": row,
                    "ps_argv": argv,
                    "ps_exit": state.returncode,
                    "ps_stdout": state.stdout,
                    "ps_stderr": state.stderr,
                }
            )
            assert state.returncode in (0, 1) and state.stderr == ""
            assert all(
                line.split()[1].startswith("Z")
                for line in state.stdout.splitlines()
                if line.strip()
            )
    finally:
        name = (
            "direct-worker-stop.json"
            if phase == "after-product"
            else "direct-worker-stop-" + phase + ".json"
        )
        with (tmp_path / name).open("x") as stream:
            json.dump(
                {
                    "utc": datetime.now(timezone.utc).isoformat(),
                    "phase": phase,
                    "snapshots": snapshots,
                },
                stream,
                indent=2,
            )


def guard_cleanup(tmp_path, hooks, phase="finally"):
    path = hooks / "injected-remaining.jsonl"
    if not path.exists():
        return
    seen = {}
    for line in path.read_text().splitlines():
        seen.update({int(pid): birth for pid, birth in json.loads(line)["seen"].items()})
    # This actual cleanup is the TEST GUARD, never evidence of product cleanup.
    proof = cli_worker._stop_descendants(seen)
    with (tmp_path / "fixture-guard-cleanup.jsonl").open("a") as stream:
        stream.write(
            json.dumps(
                {
                    "utc": datetime.now(timezone.utc).isoformat(),
                    "phase": phase,
                    "seen": seen,
                    "result": proof,
                    "label": "TEST GUARD; not product cleanup proof",
                }
            )
            + "\n"
        )
    assert proof["remaining"] == [] and not proof.get("unavailable")


@pytest.mark.parametrize("fault", ["unavailable", "remaining"])
def test_public_org_preserves_uncertainty_and_blocks_next_strict_member(
    orch_state, tmp_path, fault
):
    hooks, config = configured(tmp_path, fault)
    request, policy = setup(tmp_path)
    policy["failure_policy"] = "strict"
    policy["limits"]["max_dispatches"] = 60
    next(actor for actor in policy["actors"] if actor["peer"] == "dev-member")["adapter"] = config
    request["teams"][0]["owned_files"].append("dev-next.txt")
    room = prepare_reviewed(request, policy)["room"]
    second = spec("dev", "two")
    second["evidence_checks"][0]["path"] = "dev-next.txt"
    first, second = org.delegate(room, "dev", "dev-lead", [spec("dev"), second])["children"]
    try:
        result = cli(tmp_path, hooks, "org", "execute", first, "--by", "dev-lead", "--allow-live")
        assert result.returncode != 0 and "Owned descendant stop unproven" in result.stderr
        runtime = copy.deepcopy(org._read(first)["execution"]["cto"]["runtime"])
        assert runtime["state"] == "started" and runtime["result"] is None
        assert runtime["stop_unproven"]["retry_permitted"] is False
        assert_actual_worker(tmp_path)
        before = calls(tmp_path)
        repeat = cli(tmp_path, hooks, "org", "execute", first, "--by", "dev-lead", "--allow-live")
        assert repeat.returncode == 0 and yaml.safe_load(repeat.stdout)["status"] == "existing"
        assert calls(tmp_path) == before
        blocked = cli(tmp_path, hooks, "org", "execute", second, "--by", "dev-lead", "--allow-live")
        assert (
            blocked.returncode == 2
            and blocked.stdout == ""
            and blocked.stderr.startswith("Error: ")
        )
        assert calls(tmp_path) == before
        assert not org._read(second)["execution"]["cto"].get("runtime")
        assert org._read(first)["execution"]["cto"]["runtime"] == runtime
        (tmp_path / "native-runtime.json").write_text(json.dumps(runtime, indent=2))
    finally:
        guard_cleanup(tmp_path, hooks)


@pytest.mark.parametrize("fault", ["unavailable", "remaining"])
def test_public_host_preserves_uncertainty_until_confirm_stopped(orch_state, tmp_path, fault):
    hooks, config = configured(tmp_path, fault)
    request, policy = setup(tmp_path)
    policy["limits"]["max_dispatches"] = 60
    policy["actors"][0]["adapter"] = config
    host.prepare(
        dict(request_id="demo", message="SYNTHETIC host lifecycle", cwd=str(tmp_path)),
        policy,
        "dot",
    )
    try:
        first = cli(
            tmp_path, hooks, "host", "step", "demo", "--turn", "one", "--by", "dot", "--allow-live"
        )
        assert first.returncode == 2 and "Owned descendant stop unproven" in first.stderr
        state = host._read("demo")
        turn = state["turns"]["one"]
        assert turn["state"] == "stop_unproven" and turn["adapter_kind"] == "configured"
        proof = turn["adapter_observation"]["descendants"]
        assert proof["observed"] is False
        if fault == "unavailable":
            assert proof["unavailable"] is True and proof["final_sample"] == "unavailable"
        else:
            assert int((tmp_path / "grandchild.pid").read_text()) in proof["remaining"]
        trajectory = storage.read_state(storage.room_state_path(state["trajectory_room"]))
        events = trajectory["context"]["preplanning"]["events"]
        assert any(event["kind"] == "host_stop_unproven" for event in events)
        assert_actual_worker(tmp_path)
        before = calls(tmp_path)
        blocked = cli(
            tmp_path, hooks, "host", "step", "demo", "--turn", "two", "--by", "dot", "--allow-live"
        )
        assert blocked.returncode == 2 and "Uncertain prior turn" in blocked.stderr
        assert calls(tmp_path) == before and "two" not in host._read("demo")["turns"]
        # Attest only after the direct child and this fixture's own descendant are stopped.
        guard_cleanup(tmp_path, hooks, phase="before-confirm-stopped")
        confirmed = cli(
            tmp_path,
            hooks,
            "host",
            "confirm-stopped",
            "demo",
            "--turn",
            "one",
            "--by",
            "dot",
            "--confirmed-stopped",
            "--note",
            "SYNTHETIC actual PID inspection completed",
        )
        assert confirmed.returncode == 0 and yaml.safe_load(confirmed.stdout)["status"] == "stopped"
        allowed = cli(
            tmp_path, hooks, "host", "step", "demo", "--turn", "two", "--by", "dot", "--allow-live"
        )
        assert allowed.returncode == 2 and "Owned descendant stop unproven" in allowed.stderr
        assert host._read("demo")["turns"]["two"]["state"] == "stop_unproven"
        assert calls(tmp_path) != before
        assert_actual_worker(tmp_path, phase="after-new-reservation")
        (tmp_path / "host-uncertainty.json").write_text(json.dumps(host._read("demo"), indent=2))
    finally:
        guard_cleanup(tmp_path, hooks)


def test_public_host_success_retains_observed_descendants(orch_state, tmp_path):
    hooks, config = configured(tmp_path, "none")
    request, policy = setup(tmp_path)
    policy["actors"][0]["adapter"] = config
    host.prepare(
        dict(request_id="demo", message="SYNTHETIC transport only", cwd=str(tmp_path)),
        policy,
        "dot",
    )
    result = cli(
        tmp_path, hooks, "host", "step", "demo", "--turn", "one", "--by", "dot", "--allow-live"
    )
    assert result.returncode == 0, result.stderr
    turn = host._read("demo")["turns"]["one"]
    assert turn["state"] == "applied" and turn["proposal"]["action"] == "escalate"
    proof = turn["adapter_observation"]["descendants"]
    assert proof["observed"] is True and proof["seen"] == 0
    assert proof["final_sample"] == "ok" and proof["remaining"] == []
    assert_actual_worker(tmp_path)
    (tmp_path / "host-success-observation.json").write_text(json.dumps(turn, indent=2))


@pytest.mark.parametrize("observation", [None, False, True])
def test_strict_consumer_requires_explicit_descendant_observation(observation):
    # Contract-only data. This synthetic mapping is never process-stop evidence.
    worker = dict(status="success", exit_code=0)
    if observation is not None:
        worker["descendants"] = {"observed": observation}
    runtime = dict(state="returned", result=worker)
    if observation is True:
        assert require_member_completed(runtime) == runtime
    else:
        with pytest.raises(HierarchyStopped, match="Descendant stop unobserved") as caught:
            require_member_completed(runtime)
        assert caught.value.evidence == runtime
