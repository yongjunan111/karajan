"""Diagnostic normal-CLI sequencing; no models, process permissions or retries here."""

import copy
from collections.abc import Mapping


class HierarchyStopped(RuntimeError):
    def __init__(self, message, evidence):
        super().__init__(message)
        self.evidence = copy.deepcopy(evidence)


def require_member_completed(runtime):
    """Consume the native execute return, including an existing reservation."""
    evidence = runtime
    if isinstance(runtime, dict) and runtime.get("status") == "existing":
        runtime = runtime.get("runtime")
    if not isinstance(runtime, dict):
        raise HierarchyStopped("Missing member execution observation", evidence)
    worker = runtime.get("result")
    if (
        runtime.get("state") != "returned"
        or runtime.get("error")
        or runtime.get("stop_unproven")
        or runtime.get("budget_exhaustion")
        or not isinstance(worker, dict)
        or worker.get("status") != "success"
        or type(worker.get("exit_code")) is not int
        or worker["exit_code"] != 0
        or worker.get("timed_out")
        or worker.get("error")
        or worker.get("stop_unproven")
    ):
        raise HierarchyStopped(
            runtime.get("error") or "Member failed or stop is unproven", evidence
        )
    descendants = worker.get("descendants")
    if not isinstance(descendants, Mapping) or descendants.get("observed") is not True:
        raise HierarchyStopped("Descendant stop unobserved", evidence)
    return runtime


def require_completed(turn):
    if not isinstance(turn, dict) or turn.get("state") != "applied" or turn.get("error"):
        raise HierarchyStopped("Native turn failed or remains uncertain; no next call", turn)
    cycle = turn.get("result") or {}
    action = (turn.get("proposal") or {}).get("action")
    if action == "execute":
        require_member_completed(cycle)
    if action == "lead-cycle":
        nested = cycle.get("turns")
        if not isinstance(nested, list) or not nested:
            raise HierarchyStopped("Missing bounded lead-cycle observations", turn)
        for item in nested:
            if item.get("state") != "applied" or item.get("error"):
                raise HierarchyStopped(
                    item.get("error") or "Nested turn failed or remains uncertain", item
                )
            runtime = item.get("member_execution")
            if item.get("action") == "execute" or runtime is not None:
                require_member_completed(runtime)
        if cycle.get("status") not in ("allocation-review", "submit"):
            raise HierarchyStopped(
                "Bounded cycle stopped without completed handoff: " + str(cycle.get("status")), turn
            )
    return turn


def run_sequence(turn_ids, invoke, read_state):
    """Check durable native state before AND after every single CLI invocation."""
    completed = []
    for turn_id in turn_ids:
        before = read_state()
        if before.get("status") == "needs_user":
            raise HierarchyStopped("User decision pending; no next call", before)
        for previous in before.get("turns", {}).values():
            require_completed(previous)
        if turn_id in before.get("turns", {}):
            raise HierarchyStopped(
                "Turn reservation already exists; no replay", before["turns"][turn_id]
            )
        invoke(turn_id)
        after = read_state()
        turn = after.get("turns", {}).get(turn_id)
        require_completed(turn)
        if after.get("status") == "needs_user":
            raise HierarchyStopped("Model escalated; no automatic continuation", after)
        completed.append(copy.deepcopy(turn))
    return completed
