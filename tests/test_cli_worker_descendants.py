"""Real fake-CLI processes; no model/auth/network calls or provider result stubs."""

import json
import os
from pathlib import Path
import subprocess

import pytest

from lib import cli_worker, storage
from tests.test_revision1_core_smoke import orch_state


@pytest.fixture(autouse=True)
def offline_latest(monkeypatch):
    monkeypatch.setattr(
        "lib.cli_latest.require_latest",
        lambda identity, provider="claude": {
            "provider": provider,
            "version": identity["version"],
            "test_only": "network latest metadata replaced for local fake CLI",
        },
    )


def configure_fixture(tmp_path, monkeypatch, mode):
    binary = tmp_path / "fake-claude"
    binary.write_text(r"""#!/usr/bin/env python3
import json, os, subprocess, sys, time
if sys.argv[1:] == ['--version']:
    print('9.9.9 (Claude Code)')
    raise SystemExit(0)
open(os.environ['DESCENDANT_WORKER_MARK'], 'w').write(str(os.getpid()))
prompt = sys.stdin.read()
envelope = json.loads(prompt[prompt.index('{'):])
mode = os.environ['DESCENDANT_FIXTURE_MODE']
if mode != 'plain':
    seconds = 60 if mode == 'hang' else 3
    child_code = "import os,time;open(os.environ['DESCENDANT_FIXTURE_MARK'],'w').write(str(os.getpid()));time.sleep("+str(seconds)+")"
    subprocess.Popen([sys.executable, '-c', child_code], start_new_session=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL)
    time.sleep(60 if mode == 'hang' else 2.5)
print(json.dumps({'is_error': False, 'total_cost_usd': 0,
                  'structured_output': {
                      'attempt_id': envelope['attempt_id'], 'status': 'success',
                      'summary': 'SYNTHETIC descendant fixture, not a model',
                      'artifacts': [], 'tests': [], 'risks': []}}))
""")
    binary.chmod(0o700)
    marker = tmp_path / "descendant.pid"
    monkeypatch.setenv("DESCENDANT_FIXTURE_MODE", mode)
    monkeypatch.setenv("DESCENDANT_FIXTURE_MARK", str(marker))
    monkeypatch.setenv("DESCENDANT_WORKER_MARK", str(tmp_path / "worker.pid"))
    Path(storage.ORCHESTRATOR_DIR).mkdir(exist_ok=True)
    cwd = tmp_path / "worker"
    cwd.mkdir()
    timeout = 5 if mode == "hang" else 30
    adapter = cli_worker.CLIWorkerAdapter(
        dict(
            kind="cli",
            enabled=True,
            provider="claude",
            binary=str(binary),
            model="fixture-only",
            max_budget_usd=1,
            timeout_seconds=timeout,
        ),
        allow_live=True,
    )
    order = dict(
        handoff_id="fixture-handoff",
        peer="fixture-worker",
        cwd=str(cwd),
        task={"description": "SYNTHETIC local subprocess supervision"},
        execution={},
        remaining_seconds=timeout,
    )
    return adapter, order, marker


def run_fixture(tmp_path, monkeypatch, mode):
    adapter, order, marker = configure_fixture(tmp_path, monkeypatch, mode)
    result = adapter.execute(order, "a" * 32)
    (tmp_path / "descendants-result.json").write_text(json.dumps(result, indent=2))
    return result, marker


def assert_stopped(pid, tmp_path):
    argv = ["/bin/ps", "-p", str(pid), "-o", "pid=,ppid=,stat=,lstart="]
    result = subprocess.run(argv, capture_output=True, text=True)
    (tmp_path / "descendant-after.json").write_text(
        json.dumps(
            dict(argv=argv, exit=result.returncode, stdout=result.stdout, stderr=result.stderr),
            indent=2,
        )
    )
    assert not result.stderr
    assert result.returncode in (0, 1)
    rows = [line.split(None, 3) for line in result.stdout.splitlines() if line.strip()]
    assert all(row[2].startswith("Z") for row in rows), result.stdout


def test_timeout_stops_detached_grandchild(tmp_path, orch_state, monkeypatch):
    result, marker = run_fixture(tmp_path, monkeypatch, "hang")
    pid = int(marker.read_text())
    assert result["exit_code"] == 124 and result["timed_out"] is True
    assert result["descendants"]["seen"] >= 1
    assert pid in result["descendants"]["stopped"]
    assert result["descendants"]["remaining"] == []
    assert "0 remaining" in result["summary"]
    assert_stopped(pid, tmp_path)


def test_normal_return_preserves_success_and_stops_short_lived_child(
    tmp_path, orch_state, monkeypatch
):
    result, marker = run_fixture(tmp_path, monkeypatch, "normal")
    pid = int(marker.read_text())
    assert result["status"] == "success" and result["exit_code"] == 0
    assert result["descendants"]["seen"] >= 1
    assert pid in result["descendants"]["stopped"]
    assert result["descendants"]["remaining"] == []
    assert_stopped(pid, tmp_path)


def test_ps_unavailable_is_explicit_without_fabricated_stop(tmp_path, orch_state, monkeypatch):
    # 01H changes the earlier permissive policy: unavailable never means empty.
    monkeypatch.setattr(cli_worker, "_descendants", lambda root_pid, **kwargs: None)
    adapter, order, marker = configure_fixture(tmp_path, monkeypatch, "plain")
    with pytest.raises(RuntimeError, match="Owned descendant stop unproven") as caught:
        adapter.execute(order, "a" * 32)
    proof = caught.value.descendants
    assert caught.value.stop_unproven is True
    assert proof["observed"] is False and proof["unavailable"] is True
    assert proof["seen"] == 0 and proof["final_sample"] == "unavailable"
    assert proof["coverage"] == "sampled; setsid-before-sample gap"
    assert_stopped(int((tmp_path / "worker.pid").read_text()), tmp_path)
    assert not marker.exists()
    (tmp_path / "unavailable-proof.json").write_text(json.dumps(proof, indent=2))


def test_empty_final_sample_is_observed_success(tmp_path, orch_state, monkeypatch):
    result, marker = run_fixture(tmp_path, monkeypatch, "plain")
    proof = result["descendants"]
    assert result["status"] == "success" and result["exit_code"] == 0
    assert proof["observed"] is True and proof["seen"] == 0
    assert proof["remaining"] == [] and proof["final_sample"] == "ok"
    assert "not verified" not in result["summary"]
    assert not marker.exists()


def test_observer_start_failure_reaps_child_and_runtime_records_failed(
    tmp_path, orch_state, monkeypatch
):
    import time
    from lib import cto_runtime
    from tests.test_cto_runtime import task

    def fail_start(thread):
        # Wait for a real spawned child before injecting only the start failure.
        marker = Path(os.environ["DESCENDANT_WORKER_MARK"])
        deadline = time.monotonic() + 3
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert marker.exists(), "Actual fake child did not start"
        raise RuntimeError("Injected observer start failure")

    monkeypatch.setattr(cli_worker.threading.Thread, "start", fail_start)
    direct = tmp_path / "direct"
    direct.mkdir()
    adapter, order, marker = configure_fixture(direct, monkeypatch, "plain")
    with pytest.raises(RuntimeError, match="Injected observer start failure") as caught:
        adapter.execute(order, "b" * 32)
    assert not getattr(caught.value, "stop_unproven", False)
    assert_stopped(int((direct / "worker.pid").read_text()), direct)

    collected = tmp_path / "collected"
    collected.mkdir()
    adapter, _, marker = configure_fixture(collected, monkeypatch, "plain")
    handoff = task(collected)
    runtime = cto_runtime.execute(handoff, adapter)
    assert runtime["state"] == "failed" and "Injected observer start failure" in runtime["error"]
    assert not runtime.get("stop_unproven") and runtime["result"] is None
    assert_stopped(int((collected / "worker.pid").read_text()), collected)
    assert cto_runtime.execute(handoff, adapter)["status"] == "existing"
    (tmp_path / "observer-start-evidence.json").write_text(json.dumps(runtime, indent=2))


@pytest.mark.parametrize("final_sample_unavailable", [False, True])
def test_seen_descendant_is_stopped_after_scan_failure_and_uncertainty_is_retained(
    tmp_path, orch_state, monkeypatch, final_sample_unavailable
):
    from lib import cto_runtime
    from tests.test_cto_runtime import task

    real_scan = cli_worker._descendants
    real_stop = cli_worker._stop_descendants
    captured = {}

    def scan_then_fail(root_pid, **kwargs):
        if captured:
            return None  # Explicit 01F F-3 adverse metadata fault injection.
        sample = real_scan(root_pid, **kwargs)
        if sample:
            captured.update(sample)
        return sample

    def stop_then_lose_final_sample(seen):
        # Real cleanup is retained as evidence; inject only loss of its final proof.
        actual = real_stop(seen)
        (tmp_path / "real-stop-before-proof-loss.json").write_text(json.dumps(actual, indent=2))
        assert not actual.get("unavailable") and actual["remaining"] == []
        return {"seen": len(seen), "stopped": [], "remaining": None, "unavailable": True}

    monkeypatch.setattr(cli_worker, "_descendants", scan_then_fail)
    if final_sample_unavailable:
        monkeypatch.setattr(cli_worker, "_stop_descendants", stop_then_lose_final_sample)
    adapter, _, marker = configure_fixture(tmp_path, monkeypatch, "hang")
    handoff = task(tmp_path)
    with pytest.raises(RuntimeError, match="Owned descendant stop unproven") as caught:
        cto_runtime.execute(handoff, adapter)
    assert caught.value.stop_unproven is True
    assert caught.value.descendants["observed"] is False
    assert caught.value.descendants["final_sample"] == "unavailable"
    if final_sample_unavailable:
        assert caught.value.descendants["remaining"] is None
    else:
        assert caught.value.descendants["remaining"] == []
        assert int(marker.read_text()) in caught.value.descendants["stopped"]
    runtime = cto_runtime._load(handoff)[2]["runtime"]
    assert runtime["state"] == "started" and runtime["stop_unproven"]["retry_permitted"] is False
    assert runtime["result"] is None
    assert captured and int(marker.read_text()) in captured
    assert_stopped(int(marker.read_text()), tmp_path)
    assert cto_runtime.execute(handoff, adapter)["status"] == "existing"
    (tmp_path / "scan-failure-runtime.json").write_text(json.dumps(runtime, indent=2))


def test_observer_start_failure_after_detached_grandchild_spawn(tmp_path, orch_state, monkeypatch):
    """01G G-4: real separated child before the sole Thread.start fault."""
    import time

    adapter, order, marker = configure_fixture(tmp_path, monkeypatch, "hang")
    fake = Path(adapter.binary)
    fixture = fake.read_text()
    # This new case spawns before reading stdin: communicate is never reached.
    fixture = fixture.replace(
        "prompt = sys.stdin.read()\nenvelope = json.loads(prompt[prompt.index('{'):])\n", ""
    )
    fixture = fixture.replace(
        "print(json.dumps({'is_error': False",
        "prompt = sys.stdin.read()\nenvelope = json.loads(prompt[prompt.index('{'):])\nprint(json.dumps({'is_error': False",
    )
    fake.write_text(fixture)
    real_stop = cli_worker._stop_descendants
    observed = {}
    stop_calls = []
    facts = {"synthetic": True, "fault": "Thread.start only", "stop_calls": stop_calls}

    def record_real_stop(seen):
        actual = real_stop(seen)
        stop_calls.append({"seen": dict(seen), "result": actual})
        return actual

    def fail_start(thread):
        deadline = time.monotonic() + 3
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert marker.exists(), "Real detached grandchild did not start"
        worker = int((tmp_path / "worker.pid").read_text())
        grandchild = int(marker.read_text())
        sample = cli_worker._descendants(worker)
        assert sample is not None and grandchild in sample
        observed.update(sample)
        facts.update(
            worker_pid=worker,
            grandchild_pid=grandchild,
            descendants_before_start_fault=dict(sample),
        )
        raise RuntimeError("Injected observer start failure after grandchild spawn")

    def pid_state(pid):
        argv = ["/bin/ps", "-p", str(pid), "-o", "pid=,stat=,lstart="]
        actual = subprocess.run(argv, capture_output=True, text=True)
        assert actual.returncode in (0, 1) and actual.stderr == ""
        rows = [line.split(None, 2) for line in actual.stdout.splitlines() if line.strip()]
        live = any(not row[1].startswith("Z") for row in rows)
        return {
            "argv": argv,
            "exit": actual.returncode,
            "stdout": actual.stdout,
            "stderr": actual.stderr,
            "live": live,
        }

    monkeypatch.setattr(cli_worker.threading.Thread, "start", fail_start)
    # Observation only: the real helper and its real result remain in use.
    monkeypatch.setattr(cli_worker, "_stop_descendants", record_real_stop)
    try:
        with pytest.raises(RuntimeError) as caught:
            adapter.execute(order, "d" * 32)
        facts.update(
            error=str(caught.value),
            stop_unproven=getattr(caught.value, "stop_unproven", False),
            product_descendants=getattr(caught.value, "descendants", None),
        )
        assert observed and marker.exists()
        facts["direct_after_product"] = pid_state(facts["worker_pid"])
        facts["grandchild_after_product"] = pid_state(facts["grandchild_pid"])
        assert facts["direct_after_product"]["live"] is False
        assert stop_calls, "Product never attempted _stop_descendants before observer start failed"
        assert facts["grandchild_after_product"]["live"] is False
        assert facts["stop_unproven"] is False
        assert facts["error"] == "Injected observer start failure after grandchild spawn"
        assert any(
            facts["grandchild_pid"] in row["seen"]
            and row["result"].get("remaining") == []
            and facts["grandchild_pid"] in row["result"].get("stopped", [])
            for row in stop_calls
        )
    finally:
        # Preserve a failing result while still reclaiming this test's own child.
        if observed:
            facts["fixture_guard_cleanup"] = real_stop(observed)
        (tmp_path / "observer-start-grandchild-evidence.json").write_text(
            json.dumps(facts, indent=2)
        )
        if observed:
            assert facts["fixture_guard_cleanup"].get("remaining") == []


def test_observer_start_failure_resample_unavailable_is_tagged(tmp_path, orch_state, monkeypatch):
    """Explicitly authorized: only the pre-stop resample becomes unavailable."""
    import time

    adapter, order, marker = configure_fixture(tmp_path, monkeypatch, "hang")
    fake = Path(adapter.binary)
    fixture = fake.read_text()
    # This new case spawns before reading stdin: communicate is never reached.
    fixture = fixture.replace(
        "prompt = sys.stdin.read()\nenvelope = json.loads(prompt[prompt.index('{'):])\n", ""
    )
    fixture = fixture.replace(
        "print(json.dumps({'is_error': False",
        "prompt = sys.stdin.read()\nenvelope = json.loads(prompt[prompt.index('{'):])\nprint(json.dumps({'is_error': False",
    )
    fake.write_text(fixture)
    real_stop = cli_worker._stop_descendants
    real_scan = cli_worker._descendants
    fault_injected = False
    unavailable_samples = []
    observed = {}
    stop_calls = []
    facts = {
        "synthetic": True,
        "fault": "Thread.start failure; exception resample returns None",
        "stop_calls": stop_calls,
    }

    def record_real_stop(seen):
        actual = real_stop(seen)
        stop_calls.append({"seen": dict(seen), "result": actual})
        return actual

    def sample_with_authorized_fault(root_pid, **kwargs):
        if fault_injected:
            unavailable_samples.append({"root_pid": root_pid, "result": None})
            return None
        return real_scan(root_pid, **kwargs)

    def fail_start(thread):
        nonlocal fault_injected
        deadline = time.monotonic() + 3
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert marker.exists(), "Real detached grandchild did not start"
        worker = int((tmp_path / "worker.pid").read_text())
        grandchild = int(marker.read_text())
        sample = real_scan(worker)
        assert sample is not None and grandchild in sample
        observed.update(sample)
        facts.update(
            worker_pid=worker,
            grandchild_pid=grandchild,
            descendants_before_start_fault=dict(sample),
        )
        fault_injected = True
        raise RuntimeError("Injected observer start failure after grandchild spawn")

    def pid_state(pid):
        argv = ["/bin/ps", "-p", str(pid), "-o", "pid=,stat=,lstart="]
        actual = subprocess.run(argv, capture_output=True, text=True)
        assert actual.returncode in (0, 1) and actual.stderr == ""
        rows = [line.split(None, 2) for line in actual.stdout.splitlines() if line.strip()]
        live = any(not row[1].startswith("Z") for row in rows)
        return {
            "argv": argv,
            "exit": actual.returncode,
            "stdout": actual.stdout,
            "stderr": actual.stderr,
            "live": live,
        }

    monkeypatch.setattr(cli_worker.threading.Thread, "start", fail_start)
    monkeypatch.setattr(cli_worker, "_descendants", sample_with_authorized_fault)
    # Observation only: the real helper and its real result remain in use.
    monkeypatch.setattr(cli_worker, "_stop_descendants", record_real_stop)
    try:
        with pytest.raises(RuntimeError) as caught:
            adapter.execute(order, "d" * 32)
        facts.update(
            error=str(caught.value),
            stop_unproven=getattr(caught.value, "stop_unproven", False),
            product_descendants=getattr(caught.value, "descendants", None),
        )
        assert observed and marker.exists()
        facts["direct_after_product"] = pid_state(facts["worker_pid"])
        facts["grandchild_after_product"] = pid_state(facts["grandchild_pid"])
        assert facts["direct_after_product"]["live"] is False
        facts["authorized_unavailable_samples"] = unavailable_samples
        assert unavailable_samples
        assert facts["stop_unproven"] is True
        assert facts["error"] == "Owned descendant stop unproven"
        assert facts["product_descendants"] is not None
    finally:
        # Preserve a failing result while still reclaiming this test's own child.
        if observed:
            facts["fixture_guard_cleanup"] = real_stop(observed)
        (tmp_path / "observer-start-grandchild-evidence.json").write_text(
            json.dumps(facts, indent=2)
        )
        if observed:
            assert facts["fixture_guard_cleanup"].get("remaining") == []


@pytest.mark.parametrize("delay", [0, 4])
def test_initial_sample_consumes_execution_deadline(tmp_path, orch_state, monkeypatch, delay):
    import time

    real_scan = cli_worker._descendants
    first = True
    samples = []

    def delayed_first(root_pid, **kwargs):
        nonlocal first
        if first:
            first = False
            time.sleep(delay)
        actual = real_scan(root_pid, **kwargs)
        samples.append(
            {"final": kwargs.get("include_session", False), "available": actual is not None}
        )
        return actual

    adapter, order, _ = configure_fixture(tmp_path, monkeypatch, "hang")
    order["remaining_seconds"] = 2
    monkeypatch.setattr(cli_worker, "_descendants", delayed_first)
    started = time.monotonic()
    result = adapter.execute(order, "e" * 32)
    elapsed = time.monotonic() - started
    (tmp_path / "deadline.json").write_text(
        json.dumps(
            {"delay": delay, "elapsed": elapsed, "bound": 7, "result": result, "samples": samples},
            indent=2,
        )
    )
    assert result["timed_out"] is True and result["exit_code"] == 124
    assert result["timeout_seconds"] == 2 and result["descendants"]["observed"] is True
    assert elapsed <= 7, "Initial metadata time must not receive a fresh full worker timeout"
    assert_stopped(int((tmp_path / "worker.pid").read_text()), tmp_path)


def test_unfinished_observer_is_not_success(tmp_path, orch_state, monkeypatch):
    import threading
    import time

    real_scan = cli_worker._descendants
    entered = threading.Event()
    ended = threading.Event()

    def slow_observer(root_pid, **kwargs):
        if threading.current_thread() is not threading.main_thread():
            entered.set()
            time.sleep(6.5)
            ended.set()
        return real_scan(root_pid, **kwargs)

    adapter, order, _ = configure_fixture(tmp_path, monkeypatch, "plain")
    monkeypatch.setattr(cli_worker, "_descendants", slow_observer)
    started = time.monotonic()
    try:
        with pytest.raises(RuntimeError) as caught:
            adapter.execute(order, "f" * 32)
        elapsed = time.monotonic() - started
        assert entered.is_set()
        assert caught.value.stop_unproven is True
        assert caught.value.descendants["observer"] == "unfinished"
        assert caught.value.descendants["observed"] is False
        assert elapsed < 7
        (tmp_path / "observer-bound.json").write_text(
            json.dumps({"elapsed": elapsed, "descendants": caught.value.descendants}, indent=2)
        )
        assert_stopped(int((tmp_path / "worker.pid").read_text()), tmp_path)
    finally:
        assert ended.wait(3), "Test-owned delayed observer did not finish"


@pytest.mark.parametrize("entry", ["scan", "stop"])
def test_metadata_kill_reap_is_bounded(tmp_path, monkeypatch, entry):
    import time

    calls = []

    class DelayedReap:
        stdout = stderr = None
        returncode = None

        def __init__(self, argv, **kwargs):
            self.argv = argv

        def communicate(self, timeout=None):
            assert timeout is not None
            calls.append(timeout)
            time.sleep(0.01)
            raise subprocess.TimeoutExpired(self.argv, timeout)

        def kill(self):
            calls.append("kill")

    monkeypatch.setattr(cli_worker, "_PS_POPEN", DelayedReap)
    started = time.monotonic()
    actual = (
        cli_worker._descendants(123)
        if entry == "scan"
        else cli_worker._stop_descendants({123: "synthetic identity"})
    )
    elapsed = time.monotonic() - started
    assert calls[0] <= 5 and calls[1] == "kill" and 0 < calls[2] <= 2
    assert elapsed < 1
    if entry == "scan":
        assert actual is None
    else:
        assert actual["unavailable"] is True and actual["remaining"] is None
    (tmp_path / "reap-bound.json").write_text(
        json.dumps(
            {
                "fault": "metadata communicate timeout then reap timeout",
                "entry": entry,
                "timeouts": calls,
                "elapsed": elapsed,
                "result": actual,
            },
            indent=2,
        )
    )


def test_descendant_stop_has_overall_deadline(tmp_path, monkeypatch):
    from types import SimpleNamespace

    clock = [0.0]
    signals = []

    def sleep(seconds):
        clock[0] += seconds

    def metadata(argv, *, deadline=None, **kwargs):
        clock[0] += min(5, max(0, deadline - clock[0]))
        return "123 S synthetic identity"

    monkeypatch.setattr(
        cli_worker, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep)
    )
    monkeypatch.setattr(cli_worker, "_ps_output", metadata)
    monkeypatch.setattr(cli_worker.os, "kill", lambda pid, sig: signals.append([pid, sig]))
    result = cli_worker._stop_descendants({123: "synthetic identity"})
    assert clock[0] <= 15 and result["deadline_exceeded"] is True
    assert result["remaining"] == [123] and result["unavailable"] is True
    (tmp_path / "stop-bound.json").write_text(
        json.dumps(
            {"clock_elapsed": clock[0], "result": result, "synthetic_signals_only": signals},
            indent=2,
        )
    )


def test_final_session_sample_finds_reparented_non_setsid_child(tmp_path, orch_state, monkeypatch):
    adapter, order, marker = configure_fixture(tmp_path, monkeypatch, "normal")
    fake = Path(adapter.binary)
    text = fake.read_text().replace("seconds = 60 if mode == 'hang' else 3", "seconds = 60")
    text = text.replace("start_new_session=True,", "start_new_session=False,")
    text = text.replace("time.sleep(60 if mode == 'hang' else 2.5)", "time.sleep(0.2)")
    fake.write_text(text)
    real_scan, real_stop = cli_worker._descendants, cli_worker._stop_descendants
    final_seen = {}

    def final_only(root_pid, **kwargs):
        if not kwargs.get("include_session"):
            return {}  # Authorized discovery fault: only the actual final SID sample sees it.
        actual = real_scan(root_pid, **kwargs)
        if actual is not None:
            final_seen.update(actual)
        return actual

    monkeypatch.setattr(cli_worker, "_descendants", final_only)
    try:
        result = adapter.execute(order, "9" * 32)
        child = int(marker.read_text())
        assert child in final_seen
        assert result["descendants"]["observed"] is True
        assert child in result["descendants"]["stopped"]
        assert_stopped(child, tmp_path)
        (tmp_path / "session-proof.json").write_text(
            json.dumps({"final_seen": final_seen, "result": result}, indent=2)
        )
    finally:
        if final_seen:
            proof = real_stop(final_seen)
            (tmp_path / "session-fixture-guard.json").write_text(json.dumps(proof))
            assert proof["remaining"] == []
