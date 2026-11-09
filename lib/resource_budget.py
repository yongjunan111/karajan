"""Explicit resource contracts. No live defaults or model/provider invocation."""

import copy
import math


class BudgetExhausted(ValueError):
    def __init__(self, limit_name, configured_limit, used, *, counts=None, scope="global"):
        self.details = {
            "limit_name": limit_name,
            "configured_limit": configured_limit,
            "used": used,
            "counts": copy.deepcopy(counts or {}),
            "limit_scope": scope,
        }
        super().__init__(
            "Resource budget exhausted: " + limit_name + "; incomplete work must be reported"
        )


def validate_budget(value):
    required = {
        "version",
        "max_cli_starts",
        "max_seconds",
        "max_parallel",
        "stop_reserve_seconds",
        "per_phase_max_seconds",
    }
    if (
        not isinstance(value, dict)
        or set(value) != required
        or type(value["version"]) is not int
        or value["version"] != 1
    ):
        raise ValueError("An explicit version1 overall budget contract is required")
    for key in required - {"version", "per_phase_max_seconds"}:
        if type(value[key]) is not int or value[key] < 1:
            raise ValueError("Positive explicit budget value required: " + key)
    if value["max_parallel"] != 1:
        raise ValueError("Current capture implementation supports concurrency1 only")
    if value["stop_reserve_seconds"] >= value["max_seconds"]:
        raise ValueError("Stop reserve must leave positive work time")
    phases = value["per_phase_max_seconds"]
    if not isinstance(phases, dict) or set(phases) != {"implementation", "other"}:
        raise ValueError("Explicit implementation/other call timeouts required")
    if any(type(x) is not int or x < 1 for x in phases.values()):
        raise ValueError("Positive phase timeouts required")
    return copy.deepcopy(value)


def hierarchy_limits(budget):
    b = validate_budget(budget)
    return {"max_dispatches": b["max_cli_starts"], "max_minutes": math.ceil(b["max_seconds"] / 60)}
