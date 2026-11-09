"""Opt-in real tmux transport smoke; fake worker, no model/API calls.

Uses a copied product, temporary task/state, and one dedicated tmux socket.
Never addresses the default tmux server. Leaves evidence in a temporary folder.
"""

import argparse
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

import yaml


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tmux", required=True, help="Absolute path of real tmux binary")
    args = parser.parse_args()
    tmux = Path(args.tmux)
    if not tmux.is_absolute() or not tmux.is_file():
        parser.error("--tmux must be an existing absolute binary path")
    source = Path(__file__).resolve().parents[1]
    root = Path(tempfile.mkdtemp(prefix="karajan-isolated-runtime-", dir="/tmp"))
    product, task, state, bindir = [root / name for name in ("product", "task", "state", "bin")]
    for path in (product, task, bindir):
        path.mkdir()
    shutil.copytree(source / "lib", product / "lib", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy2(source / "orchctl", product / "orchctl")
    worker_impl = root / "fake_contract_worker.py"
    shutil.copy2(source / "tests/helpers/fake_contract_worker.py", worker_impl)
    socket = root / "tmux.sock"
    wrapper = bindir / "tmux"
    wrapper.write_text(
        "#!/bin/sh\nexec "
        + shlex.join([str(tmux), "-f", "/dev/null", "-S", str(socket)])
        + ' "$@"\n'
    )
    wrapper.chmod(0o700)
    fake = bindir / "fixture-worker"
    fake.write_text(
        f"#!{sys.executable}\n"
        "import os, pathlib, re, runpy, sys, time\n"
        "packet = re.fullmatch(r'Read (.+) for your assignment and execute the task described in it.', sys.argv[-1]).group(1)\n"
        f"sys.argv = [{str(worker_impl)!r}, packet]\n"
        f"runpy.run_path({str(worker_impl)!r}, run_name='__main__')\n"
        "deadline = time.monotonic() + 45\n"
        "while not pathlib.Path('allow-exit').exists() and time.monotonic() < deadline:\n"
        "    time.sleep(0.05)\n"
    )
    fake.chmod(0o700)
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in {"TMUX", "TMUX_PANE", "PYTHONPATH", "PYTHONHOME"}
    }
    env.update(
        KARAJAN_STATE_ROOT=str(state),
        PATH=str(bindir) + os.pathsep + env["PATH"],
        PYTHONDONTWRITEBYTECODE="1",
    )
    transcript = []

    def run(argv, check=True):
        result = subprocess.run(argv, cwd=task, env=env, capture_output=True, text=True, timeout=30)
        transcript.append(
            {
                "argv": argv,
                "returncode": result.returncode,
                "stdout": result.stdout,
                "stderr": result.stderr,
            }
        )
        if check and result.returncode:
            raise RuntimeError(result.stdout + result.stderr)
        return result

    def cli(*argv, check=True):
        return run([sys.executable, str(product / "orchctl"), *argv], check=check)

    def read_session(session_id=None):
        paths = (
            [state / f"runtime/sessions/{session_id}.yaml"]
            if session_id
            else list((state / "runtime/sessions").glob("*.yaml"))
        )
        return yaml.safe_load(paths[0].read_text())["session"] if paths else {}

    def wait_for(predicate, description):
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.05)
        raise AssertionError("Timed out: " + description)

    try:
        # A private server with no user tmux config or interactive shell rc.
        run([str(wrapper), "new-session", "-d", "-s", "fixture-keeper", "/bin/sh"])
        run([str(wrapper), "set-option", "-g", "default-shell", "/bin/sh"])
        run([str(wrapper), "set-option", "-g", "default-command", "/bin/sh"])
        run(["git", "init", "-q"])
        (task / "seed.txt").write_text("fixture\n")
        run(["git", "add", "seed.txt"])
        run(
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
            ]
        )
        cli("init")
        (state / "config.yaml").write_text(yaml.safe_dump({"worker": {"claude_bin": str(fake)}}))
        cli("peer", "add", "worker-a", "--cwd", str(task))
        cli("peer", "add", "reviewer-a", "--type", "reviewer", "--cwd", str(task))
        cli(
            "room", "create", "flow-room", "--name", "Runtime fixture", "--goal", "Verify lifecycle"
        )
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
            "Compute 2 + 3",
            "--execution-mode",
            "direct",
            "--acceptance-criterion",
            "Result is five",
            "--validation",
            "Check the arithmetic",
        )
        cli("handoff", "dispatch", "flow-task")
        wait_for(lambda: (task / "worker-result.json").exists(), "fake worker result")
        wait_for(
            lambda: (
                yaml.safe_load((state / "handoffs/flow-task.yaml").read_text())["handoff"]["status"]
                == "completed"
            ),
            "completion",
        )
        session = read_session()
        sid = session["id"]
        assert session["launch_attempt"]["state"] == "running", session
        assert cli("session", "release", sid, check=False).returncode != 0
        assert (
            cli("handoff", "approve", "flow-task", "--by", "worker-a", check=False).returncode != 0
        )
        cli("handoff", "approve", "flow-task", "--by", "reviewer-a")
        (task / "allow-exit").touch()
        wait_for(
            lambda: read_session()["launch_attempt"]["state"] == "stopped",
            "worker stopped callback",
        )

        # Launcher callback precedes launcher process exit and shell readiness.
        def release():
            return cli("session", "release", sid, check=False).returncode == 0

        report = cli("session", "archive-report", sid).stdout.strip()
        cli("session", "archive", sid, "--from-report", report)
        wait_for(release, "idle shell release")
        final = read_session()
        assert final["status"] == "idle" and final["handoff_id"] is None
        assert final["launch_attempt"]["state"] == "released"
        assert final["archive"]["status"] == "archived"

        # An exec failure, then a lost terminal, must be recoverable without
        # forgetting the first attempt or creating a second concurrent worker.
        cli("peer", "add", "worker-b", "--cwd", str(task))
        cli(
            "handoff",
            "create",
            "retry-task",
            "--room",
            "flow-room",
            "--to",
            "worker-b",
            "--task",
            "Compute 2 + 3",
            "--execution-mode",
            "direct",
            "--acceptance-criterion",
            "Result is five",
            "--validation",
            "Check the arithmetic",
        )
        (state / "config.yaml").write_text(
            yaml.safe_dump({"worker": {"claude_bin": str(root / "missing-worker")}})
        )
        cli("handoff", "dispatch", "retry-task")
        retry_sid = "worker-b-retry-task"
        wait_for(
            lambda: read_session(retry_sid)["launch_attempt"]["state"] == "failed",
            "exec failure callback",
        )
        failed = read_session(retry_sid)
        assert failed["launch_attempt"]["exit_code"] == 127
        run([str(wrapper), "kill-session", "-t", failed["tmux_session"]])
        wait_for(
            lambda: cli("session", "release", retry_sid, check=False).returncode == 0,
            "confirmed dead-pane release",
        )
        (state / "config.yaml").write_text(yaml.safe_dump({"worker": {"claude_bin": str(fake)}}))
        cli("handoff", "dispatch", "retry-task")
        wait_for(
            lambda: read_session(retry_sid)["launch_attempt"]["state"] == "stopped",
            "retry completion",
        )
        retried = read_session(retry_sid)
        assert retried["launch_attempt"]["token"] != failed["launch_attempt"]["token"]
        assert retried["launch_attempts"][0]["outcome"] == "failed"
        assert (
            yaml.safe_load((state / "handoffs/retry-task.yaml").read_text())["handoff"]["status"]
            == "completed"
        )
        cli("handoff", "approve", "retry-task", "--by", "reviewer-a")
        wait_for(
            lambda: cli("session", "release", retry_sid, check=False).returncode == 0,
            "retry release",
        )
        print(
            json.dumps(
                {
                    "ok": True,
                    "root": str(root),
                    "session_id": sid,
                    "checks": [
                        "real isolated tmux dispatch",
                        "child startup acknowledgement",
                        "real fake-worker completion",
                        "live-worker release refused",
                        "self-approval refused",
                        "independent approval",
                        "stop callback",
                        "archive",
                        "explicit release",
                        "exec failure recorded",
                        "dead-pane release",
                        "same-task retry with preserved history",
                    ],
                },
                ensure_ascii=False,
            )
        )
    finally:
        # Only this script's exact temporary socket can be stopped.
        if socket.exists():
            run([str(tmux), "-S", str(socket), "kill-server"], check=False)
        (root / "transcript.json").write_text(json.dumps(transcript, ensure_ascii=False, indent=2))
        print(f"Evidence retained: {root}", file=sys.stderr)


if __name__ == "__main__":
    main()
