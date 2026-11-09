"""Append-only registry of groups created by this experiment's Popen calls."""

import json
import os
from pathlib import Path
import signal
import subprocess
import time
import uuid


def birth(pid):
    result = subprocess.run(
        ["/bin/ps", "-p", str(pid), "-o", "lstart="], capture_output=True, text=True
    )
    if result.stderr:
        raise RuntimeError("Own process identity unavailable: " + result.stderr.strip())
    return result.stdout.strip() or None


def snapshot():
    result = subprocess.run(
        ["/bin/ps", "-axo", "pid=,ppid=,pgid=,stat=,lstart="], capture_output=True, text=True
    )
    if result.returncode or result.stderr:
        raise RuntimeError("Own-group stop verification unavailable")
    records = {}
    for line in result.stdout.splitlines():
        parts = line.split(None, 4)
        if len(parts) == 5:
            records[int(parts[0])] = {
                "pid": int(parts[0]),
                "ppid": int(parts[1]),
                "pgid": int(parts[2]),
                "stat": parts[3],
                "birth": parts[4].strip(),
            }
    return records


class GroupRegistry:
    def __init__(self, raw):
        self.raw = Path(raw)
        self.path = self.raw / "own-process-groups.jsonl"

    def append(self, row):
        import fcntl

        with self.path.open("a") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            stream.write(
                json.dumps(
                    {**row, "recording_pid": os.getpid(), "monotonic": time.monotonic()},
                    sort_keys=True,
                )
                + "\n"
            )
            stream.flush()
            os.fsync(stream.fileno())

    def register(self, process, label, owner):
        # The PID comes exclusively from a just-created Popen object.
        try:
            if os.getpgid(process.pid) != process.pid:
                raise RuntimeError("Expected newly created own process group")
        except ProcessLookupError:
            if process.poll() is None:
                raise
        token = uuid.uuid4().hex
        row = {
            "event": "created",
            "group": process.pid,
            "birth": birth(process.pid),
            "label": label,
            "owner": owner,
            "token": token,
        }
        self.append(row)
        return row

    def stop(self, row, reason, process=None):
        # Reap an already-exited direct child before signalling its group.
        # macOS can return EPERM for an unreaped zombie group. Live children
        # and descendants still go through the same identity/stop proof below.
        if process is not None:
            process.poll()
        records = snapshot()
        leader = records.get(row["group"])
        # A reused leader PID is never signalled. If leader exited, only surviving
        # descendants still in the group that we created may be stopped.
        if leader and leader["birth"] != row["birth"]:
            self.append({"event": "identity_mismatch", "token": row["token"], "reason": reason})
            return False
        owned = {pid: rec for pid, rec in records.items() if rec["pgid"] == row["group"]}
        # Include descendants that create another group before graceful shutdown.
        changed = True
        while changed:
            changed = False
            for pid, rec in records.items():
                if pid not in owned and rec["ppid"] in owned:
                    owned[pid] = rec
                    changed = True
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(row["group"], sig)
            except ProcessLookupError:
                pass
            for pid, rec in owned.items():
                if rec["pgid"] != row["group"] and birth(pid) == rec["birth"]:
                    try:
                        os.kill(pid, sig)
                    except ProcessLookupError:
                        pass
            if process is not None:
                try:
                    process.wait(timeout=0.1)
                except subprocess.TimeoutExpired:
                    pass
            time.sleep(0.1)
        live = snapshot()
        remaining = [
            pid
            for pid, rec in owned.items()
            if pid in live
            and live[pid]["birth"] == rec["birth"]
            and not live[pid]["stat"].startswith("Z")
        ]
        self.append(
            {
                "event": "stopped",
                "token": row["token"],
                "group": row["group"],
                "owner": row["owner"],
                "reason": reason,
                "owned_pids": sorted(owned),
                "remaining_pids": remaining,
            }
        )
        return not remaining

    def stop_owner(self, owner, reason):
        import fcntl

        if self.path.exists():
            with self.path.open("r") as stream:
                fcntl.flock(stream, fcntl.LOCK_SH)
                rows = [json.loads(x) for x in stream.read().splitlines()]
        else:
            rows = []
        complete = {x["token"] for x in rows if x["event"] == "stopped" and not x["remaining_pids"]}
        targets = [
            x
            for x in rows
            if x["event"] == "created" and x["owner"] == owner and x["token"] not in complete
        ]
        return all([self.stop(row, reason) for row in reversed(targets)])
