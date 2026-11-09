"""CTO preparation policy above existing handoffs; no model or runtime calls."""

import copy
import hashlib
import json
import os
import sys
from datetime import datetime, timezone

import yaml

from . import storage
from .validators import validate_slug


def _texts(value, name, required=False):
    if not isinstance(value, list) or any(not isinstance(x, str) or not x.strip() for x in value):
        raise ValueError(f"{name} must be a list of non-empty strings")
    if required and not value:
        raise ValueError(f"{name} is required; CTO must supply a concrete contract")
    return value


def plan(request, policy, registry):
    """Fail closed before preparation. Availability is supplied by the operator/runtime."""
    if not isinstance(request, dict) or not isinstance(policy, dict):
        raise ValueError("request and policy must be mappings")
    for field in ("message", "cwd"):
        if not isinstance(request.get(field), str) or not request[field].strip():
            raise ValueError(f"{field} is required")
    if not os.path.isabs(request["cwd"]) or not os.path.isdir(request["cwd"]):
        raise ValueError("cwd must be an existing absolute directory")
    validate_slug(request.get("request_id", ""), "request_id")
    task = {
        key: _texts(request.get(key, []), key, key in ("acceptance_criteria", "validation"))
        for key in ("acceptance_criteria", "validation", "constraints", "non_goals", "capabilities")
    }
    from .cto_runtime import validate_checks

    checks = validate_checks(
        request.get("evidence_checks"), task["acceptance_criteria"], task["validation"]
    )
    questions = _texts(request.get("open_questions", []), "open_questions")
    risk = request.get("risk", "low")
    if risk not in ("low", "high") or type(request.get("judgment", False)) is not bool:
        raise ValueError("risk must be low/high and judgment must be boolean")
    limits = copy.deepcopy(policy.get("limits", {}))
    for key in ("max_reworks", "max_dispatches", "max_minutes"):
        n = limits.get(key)
        if type(n) is not int or n < (0 if key == "max_reworks" else 1):
            raise ValueError(f"limits.{key} must be a bounded integer")
    peers = {p["id"]: p for p in registry.get("peers", [])}
    workers = policy.get("workers")
    if not isinstance(workers, list):
        raise ValueError("policy.workers must be a list")
    eligible = []
    for worker in workers:
        if not isinstance(worker, dict):
            raise ValueError("worker must be a mapping")
        peer = peers.get(worker.get("peer"))
        caps = _texts(worker.get("capabilities", []), "worker.capabilities")
        remaining = worker.get("remaining_minutes")
        if type(remaining) is not int or remaining < 0 or type(worker.get("available")) is not bool:
            raise ValueError("worker availability and remaining_minutes must be explicit")
        # No inference from model names. List order is operator preference.
        if (
            peer
            and worker["available"]
            and remaining >= limits["max_minutes"]
            and peer.get("status") == "available"
        ):
            eligible.append((worker, peer, set(caps)))

    def choose(capabilities, types, exclude=None):
        return next(
            (
                w["peer"]
                for w, p, caps in eligible
                if p.get("type") in types and w["peer"] != exclude and set(capabilities) <= caps
            ),
            None,
        )

    worker = choose(task["capabilities"], ("worker", "specialist"))
    reviewer = choose(["review"], ("reviewer",), worker)
    design = request.get("judgment", False) or risk == "high"
    designer = choose(["design"], ("worker", "specialist", "reviewer")) if design else None
    stops = list(questions)
    if not worker:
        stops.append("No available worker satisfies capabilities and time allowance")
    if not reviewer:
        stops.append("No independent reviewer is available for CTO acceptance")
    if design and not designer:
        stops.append("Deep judgment required; no design-capable peer is available")
    return {
        "status": "needs_user" if stops else "ready",
        "stops": stops,
        "worker": worker,
        "reviewer": reviewer,
        "designer": designer,
        "design_required": design,
        "limits": limits,
        "task": task,
        "evidence_checks": checks,
    }


def prepare(request, policy):
    """Atomically materialize a complete contract, never dispatch implicitly."""
    from .pipeline import _step_create_room, _step_set_room_memory, _step_create_handoff

    with storage.transaction():
        registry = storage.read_state(storage.PEER_REGISTRY_PATH)
        result = plan(request, policy, registry)
        if result["status"] != "ready":
            return result
        room = "task-" + request["request_id"]
        handoff = room + "-impl"
        validate_slug(handoff, "handoff_id")
        fingerprint = hashlib.sha256(
            json.dumps({"request": request, "policy": policy}, sort_keys=True).encode()
        ).hexdigest()
        path = storage.room_state_path(room)
        if os.path.exists(path):
            state = storage.read_state(path)
            if state.get("context", {}).get("cto_request_sha256") != fingerprint:
                raise ValueError("request_id already exists with a different contract/policy")
            if not os.path.isfile(storage.handoff_path(handoff)):
                raise ValueError("incomplete preparation; inspect state before recovery")
            return {**result, "status": "existing", "room": room, "handoff": handoff}
        _step_create_room(room, request["message"], request["cwd"])
        _step_set_room_memory(room, request["message"], request["cwd"])
        _step_create_handoff(handoff, room, result["worker"], request["message"], "medium")
        state = storage.read_state(storage.handoff_path(handoff))
        state["task"].update({k: v for k, v in result["task"].items() if k != "capabilities"})
        state["task"]["report_back"] = (
            "Return changed artifacts, commands/results, acceptance coverage, risks and blockers."
        )
        state["execution"] = {
            "mode": "direct",
            "cto": {
                "reviewer": result["reviewer"],
                "designer": result["designer"],
                "limits": result["limits"],
                "rework_depth": 0,
                "dispatches": 0,
                "prepared_at": storage.now_iso(),
                "design_required": result["design_required"],
                "evidence_checks": result["evidence_checks"],
            },
        }
        storage.write_state(storage.handoff_path(handoff), state)
        storage.update_state(path, {"context.cto_request_sha256": fingerprint})
        if result["design_required"]:
            storage.update_state(
                path,
                {
                    "lifecycle.blocker_summary": "CTO design decision required before execution; record decision and clear room blocker."
                },
            )
        return {**result, "status": "prepared", "room": room, "handoff": handoff}


def check_budget(state, adapter_reservation=False):
    execution = state.get("execution") or {}
    if not isinstance(execution, dict):
        raise ValueError("Invalid execution policy; dispatch blocked")
    if execution.get("hierarchy"):
        from .hierarchy import require_control

        require_control(state)
    cto = execution.get("cto")
    if cto is None:
        return
    try:
        if not isinstance(cto, dict) or type(cto["dispatches"]) is not int or cto["dispatches"] < 0:
            raise ValueError("Invalid CTO dispatch ledger")
        if cto.get("runtime") and not adapter_reservation:
            raise ValueError(
                "CTO adapter invocation already exists; inspect/resume it without another dispatch"
            )
        elapsed = (
            datetime.now(timezone.utc) - datetime.fromisoformat(cto["prepared_at"])
        ).total_seconds() / 60
        if elapsed >= cto["limits"]["max_minutes"]:
            raise ValueError("CTO time budget expired; user decision required")
        if cto["dispatches"] >= cto["limits"]["max_dispatches"]:
            raise ValueError("CTO dispatch budget exhausted; user decision required")
    except (KeyError, TypeError) as exc:
        raise ValueError("Invalid CTO budget; dispatch blocked") from exc


def reserve_dispatch(state, adapter_reservation=False):
    check_budget(state, adapter_reservation=adapter_reservation)
    cto = (state.get("execution") or {}).get("cto")
    if cto is not None:
        cto["dispatches"] += 1
        storage.write_state(storage.handoff_path(state["handoff"]["id"]), state)


def cmd_task_prepare(args):
    try:
        with open(args.request, encoding="utf-8") as stream:
            request = yaml.safe_load(stream)
        with open(args.policy, encoding="utf-8") as stream:
            policy = yaml.safe_load(stream)
        result = prepare(request, policy)
    except (ValueError, OSError, yaml.YAMLError) as exc:
        print(f"Error preparing CTO contract: {exc}", file=sys.stderr)
        return 2
    print(yaml.safe_dump(result, sort_keys=False))
    return 2 if result["status"] == "needs_user" else 0
