"""One fresh orchctl process with openly authored adapters, no model transport."""

import json
import os
from pathlib import Path
import runpy
import sys

root = Path(sys.argv[1])
args = sys.argv[2:]
product = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(product))
from lib import cto_runtime, host_protocol as host, hierarchy as org
from tests.test_host_protocol import AuthoredMockModel
from tests.test_hierarchy import allocation_receipt, spec, EditFixture

case = json.loads((root / "case.json").read_text())
turn_id = args[args.index("--turn") + 1] if "--turn" in args else None
original = cto_runtime.adapter_from_config


class Authored:
    identity = {"fixture_only": True, "model_calls": 0}

    def execute(self, order, attempt):
        protocol = order.get("host_protocol")
        if protocol is None:
            return EditFixture({"dev.txt": "interface=v2"}).execute(order, attempt)
        role = protocol["role"]
        if role == "planning":
            action, arguments = "prepare", {"goal": case["goal"]}
        elif role == "cto":
            action = {
                "route-allocation": "lead-cycle",
                "route-execution": "lead-cycle",
                "evaluate": "evaluate",
                "final-report": "report",
            }[turn_id]
            arguments = {"team": "dev"} if action == "lead-cycle" else {}
        elif turn_id == "route-allocation":
            action, arguments = (
                "allocation-review",
                {"receipt": allocation_receipt("goal-cli-fixture", "dev")},
            )
        else:
            counter = root / ("counter-" + turn_id + ".txt")
            index = int(counter.read_text()) if counter.exists() else 0
            counter.write_text(str(index + 1))
            child = org._root("goal-cli-fixture")[1]["teams"]["dev"]["handoff"] + "-one"
            action, arguments = [
                ("delegate", {"tasks": [spec("dev")]}),
                ("execute", {"handoff": child}),
                ("review", {"handoff": child, "accept": True}),
                ("submit", {}),
            ][index]
        return AuthoredMockModel(action, arguments).execute(order, attempt)


def adapter(config, *, allow_live=False):
    if config and config.get("kind") == "authored-process-fixture":
        return Authored()
    return original(config, allow_live=allow_live)


cto_runtime.adapter_from_config = adapter
host.adapter_from_config = adapter
org.adapter_from_config = adapter
with (root / "processes.jsonl").open("a") as stream:
    stream.write(
        json.dumps(
            {
                "pid": os.getpid(),
                "argv": args,
                "adapter": "authored offline fixture",
                "execution": "fresh process, normal parser/main",
                "model_calls": 0,
            }
        )
        + "\n"
    )
sys.argv = [str(product / "orchctl"), *args]
runpy.run_path(str(product / "orchctl"), run_name="__main__")
