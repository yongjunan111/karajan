"""Create with the preserved old code; consume with the integration code."""

import json
import os
from pathlib import Path
import sys

product, task, state, mode = map(str, sys.argv[1:])
sys.path.insert(0, product)
os.environ["KARAJAN_STATE_ROOT"] = state
from lib import hierarchy as org

if mode == "create":
    from tests.test_hierarchy import setup, prepare_reviewed, run_team, evaluate_goal_fixture

    request, policy = setup(Path(task))
    rid = prepare_reviewed(request, policy)["room"]
    run_team(rid, "dev", "interface=v2")
    run_team(rid, "design", "interface=v2")
    evaluate_goal_fixture(rid, "dot", "Authored original independent acceptance")
else:
    rid = "goal-demo"
result = org.report_goal(rid)
assert result["accepted"] and result["evidence_current"]
print(
    json.dumps(
        {
            "accepted": result["accepted"],
            "evidence_current": result["evidence_current"],
            "policy": org._root(rid)[1]["policy"],
            "mode": mode,
        }
    )
)
