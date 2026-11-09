"""Exercise generated worker instructions without an AI or terminal runtime.

This intentionally understands only the deterministic fixture task below. It
tests the handoff transport, not an agent's coding ability or Karajan dispatch.
"""

import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys


def instruction(packet, action):
    candidates = [
        command
        for command in re.findall(r"`([^`\n]+)`", packet)
        if f" handoff {action} " in command
    ]
    if len(candidates) != 1:
        raise RuntimeError(f"Expected one {action} instruction, got {candidates!r}")
    return candidates[0]


def execute(command):
    result = subprocess.run(["/bin/sh", "-c", command], capture_output=True, text=True, timeout=20)
    if result.returncode:
        raise RuntimeError(f"Worker instruction failed: {result.stderr}")


packet = Path(sys.argv[1]).read_text()
execute(instruction(packet, "claim"))
result = {
    "answer": 2 + 3,
    "cwd": os.getcwd(),
    "inherited_state_root": os.environ.get("KARAJAN_STATE_ROOT"),
}
Path("worker-result.json").write_text(json.dumps(result))
evidence = [
    "--file",
    "worker-result.json",
    "--verification",
    "fixture computed 2 + 3 == 5",
    "--validation-cover",
    "1:fixture computed 2 + 3 == 5",
    "--task-criterion-cover",
    "1:worker-result.json contains answer=5",
    "--room-criterion-cover",
    "1:result saved in assigned task directory",
]
complete = instruction(packet, "complete")
execute(complete + " " + shlex.join(evidence))
print(json.dumps(result))
