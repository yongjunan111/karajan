"""Durable budget facts and host outbox. Never invokes or impersonates a model."""

import copy
import hashlib
import inspect
import json
from functools import wraps
from pathlib import Path

from . import storage
from .resource_budget import BudgetExhausted


def _identity(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def _snapshot(root, organization):
    from . import hierarchy as org

    completed, incomplete, artifacts, inspections = [], [], [], []
    for tid, team in organization.get("teams", {}).items():
        for hid in team["children"]:
            child = org._read(hid)
            try:
                org._member_proof(child)
                current = True
            except (ValueError, OSError):
                current = False
            item = {
                "team": tid,
                "handoff": hid,
                "assignee": child["handoff"]["to"],
                "status": child["handoff"]["status"],
                "current_accepted_proof": current,
            }
            (completed if current else incomplete).append(item)
            review = child.get("internal_review") or {}
            inspections.append(
                {
                    "handoff": hid,
                    "actor": review.get("by"),
                    "outcome": review.get("outcome", "not_performed"),
                    "receipt_sha256": review.get("inspection", {}).get("receipt_sha256"),
                }
            )
            for name in child["execution"]["hierarchy"]["owned_files"]:
                from .cto_runtime import artifact_path

                try:
                    f = Path(artifact_path(root["context"]["execution_cwd"], name))
                    version = hashlib.sha256(f.read_bytes()).hexdigest() if f.is_file() else None
                except (ValueError, OSError):
                    f = Path(root["context"]["execution_cwd"]) / name
                    version = None
                artifacts.append({"path": str(f), "sha256": version})
        parent = org._read(team["handoff"])
        if parent["handoff"]["status"] != "completed":
            incomplete.append(
                {
                    "team": tid,
                    "handoff": team["handoff"],
                    "assignee": team["lead"],
                    "status": parent["handoff"]["status"],
                }
            )
    return {
        "completed_work": completed,
        "incomplete_work": incomplete,
        "last_inspections": inspections,
        "artifacts": artifacts,
        "goal_inspection": copy.deepcopy(organization.get("integration")),
        "resume_conditions": [
            "preserve original admission, attempts and artifacts",
            "confirm all uncertain processes stopped and side effects",
            "verify current versions and affected dependency inspections",
            "exhausted goal is terminal; any further funded work needs a separate goal",
        ],
    }


def record_stop(rid, exhaustion, *, execution_id, actor, role, team=None, handoff=None, phase=None):
    from . import hierarchy as org

    if not isinstance(exhaustion, BudgetExhausted) or role not in {
        "member",
        "lead",
        "cto",
        "planning",
    }:
        raise ValueError("An actual budget exhaustion with an explicit attributed role is required")
    # Save outside a failing command transaction. Nested callers propagate to their outer owner.
    if storage.state_transactions.current() is not None:
        raise RuntimeError("Budget stop must be committed after the failed transaction rolls back")
    with storage.transaction():
        root = storage.read_state(storage.room_state_path(rid))
        organization = root.get("context", {}).get("organization")
        if not organization:
            organization = root["context"].setdefault(
                "budget_control", {"owner": actor, "teams": {}, "events": [], "status": "active"}
            )
        key = _identity(
            [execution_id, actor, role, team, handoff, phase, exhaustion.details["limit_name"]]
        )
        event_id = "budget-" + key[:24]
        outbox = organization.setdefault("notification_outbox", {})
        if event_id in outbox:
            return copy.deepcopy(outbox[event_id])
        if team is not None and team not in organization.get("teams", {}):
            raise ValueError("Unknown attributed budget team")
        assigned = organization.get("teams", {}).get(team, {})
        lead = assigned.get("lead")
        owner = organization["owner"]
        if role == "member" and (not handoff or not lead):
            raise ValueError("Member stop needs its actual handoff and lead")
        facts = {
            "event_id": event_id,
            "execution_id": execution_id,
            "at_utc": storage.now_iso(),
            "root_room": rid,
            "origin": "runtime",
            "attributed_actor": actor,
            "attributed_role": role,
            "team": team,
            "handoff": handoff,
            "phase": phase,
            "model_calls": 0,
            "quality_decision": "not_performed",
            "accepted": False,
            "goal_terminal": True,
            "same_goal_resume_permitted": False,
            **copy.deepcopy(exhaustion.details),
            **_snapshot(root, organization),
        }
        hops = []
        if role == "member":
            hops.append(("member", actor))
        if role in {"member", "lead"}:
            hops.append(("lead", lead or actor))
        hops.extend([("cto", owner), ("user", "current_user_conversation")])
        entry = {
            "event": facts,
            "hops": [],
            "delivery_state": "pending",
            "delivery_attempts": 0,
            "user_posted": False,
            "user_read": "unverified",
        }
        # These are actual durable runtime inbox receipts, never model read/review receipts.
        for index, (hop_role, recipient) in enumerate(hops):
            boundary = execution_id + ":" + event_id + ":" + hop_role + ":" + recipient
            hop = {
                "role": hop_role,
                "recipient": recipient,
                "idempotency_key": boundary,
                "model_review": "not_performed",
                "model_read": "unverified",
                "stored_in_inbox": hop_role != "user",
                "read": "unverified",
                "receipt": "durable_inbox:" + boundary if hop_role != "user" else None,
                "state": "stored_in_inbox" if hop_role != "user" else "pending",
            }
            entry["hops"].append(hop)
            if hop_role != "user":
                organization.setdefault("notification_inboxes", {}).setdefault(recipient, {})[
                    event_id
                ] = copy.deepcopy(facts)
        outbox[event_id] = entry
        organization["status"] = "paused_budget"
        organization["budget_stop_event"] = event_id
        organization["goal_terminal"] = True
        if root["context"].get("organization"):
            org._event(
                rid,
                root,
                "budget_exhausted",
                "runtime",
                "Overall resource limit exhausted; this goal is terminal; incomplete work preserved; no model judgment",
                team=team,
                handoff=handoff,
                refs=[event_id],
                details=copy.deepcopy(entry),
            )
        else:
            storage.write_state(storage.room_state_path(rid), root)
            storage.append_log(
                storage.room_log_path(rid),
                "\n## budget_exhausted runtime\n" + json.dumps(entry, ensure_ascii=False) + "\n",
            )
        return copy.deepcopy(entry)


def pending(rid):
    root = storage.read_state(storage.room_state_path(rid))
    organization = (
        root["context"].get("organization") or root["context"].get("budget_control") or {}
    )
    return copy.deepcopy(list(organization.get("notification_outbox", {}).values()))


def deliver_pending(rid, host_channel, *, max_delivery_attempts):
    """Trusted host callback; no CLI path may manufacture a posted receipt.

    Callback publish(event, idempotency_key) must durably deduplicate the same key
    and return its actual receipt. A lost response remains pending. This API does
    not prove user reading. Passing None never reports user delivery success.
    """
    from . import hierarchy as org

    if type(max_delivery_attempts) is not int or max_delivery_attempts < 1:
        raise ValueError("Explicit finite non-model delivery attempt limit required")
    if host_channel is None:
        return pending(rid)
    if getattr(host_channel, "channel", None) != "current_user_conversation":
        raise ValueError("Only the connected current user conversation host is supported")
    for entry in pending(rid):
        if entry["user_posted"] or entry["delivery_attempts"] >= max_delivery_attempts:
            continue
        event_id = entry["event"]["event_id"]
        key = entry["hops"][-1]["idempotency_key"]
        # Persist the attempt BEFORE calling the host. Crash/response loss consumes it.
        with storage.transaction():
            root = storage.read_state(storage.room_state_path(rid))
            container = root["context"].get("organization") or root["context"]["budget_control"]
            current = container["notification_outbox"][event_id]
            if current["user_posted"] or current["delivery_attempts"] >= max_delivery_attempts:
                continue
            current["delivery_attempts"] += 1
            current["delivery_state"] = "pending"
            storage.write_state(storage.room_state_path(rid), root)
        try:
            receipt = host_channel.publish(copy.deepcopy(entry["event"]), key)
            if (
                not isinstance(receipt, dict)
                or receipt.get("posted") is not True
                or not isinstance(receipt.get("receipt"), str)
                or not receipt["receipt"].strip()
                or receipt.get("channel") != host_channel.channel
            ):
                raise ValueError("Host did not provide a valid channel posted receipt")
        except Exception as error:
            receipt = None
            failure = type(error).__name__ + ": " + str(error)
        with storage.transaction():
            root = storage.read_state(storage.room_state_path(rid))
            container = root["context"].get("organization") or root["context"]["budget_control"]
            current = container["notification_outbox"][event_id]
            if receipt:
                current.update(
                    delivery_state="posted",
                    user_posted=True,
                    host_receipt=copy.deepcopy(receipt),
                    user_read="unverified",
                )
                current["hops"][-1].update(
                    state="posted", received=True, receipt=receipt["receipt"]
                )
            else:
                current["last_delivery_error"] = failure
            if root["context"].get("organization"):
                org._event(
                    rid,
                    root,
                    "budget_report_delivery",
                    "runtime",
                    "Host posted receipt"
                    if receipt
                    else "Host delivery unconfirmed; durable pending retained",
                    refs=[event_id],
                    details=copy.deepcopy(current),
                )
            else:
                storage.write_state(storage.room_state_path(rid), root)
    return pending(rid)


def reported(function):
    """Propagate nested origin, then commit exhaustion facts only after rollback."""

    @wraps(function)
    def call(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except BudgetExhausted as error:
            if getattr(error, "reported_event_id", None):
                raise
            from . import hierarchy as org

            values = inspect.signature(function).bind_partial(*args, **kwargs).arguments
            instance = values.get("self")
            sid = values.get("sid", getattr(instance, "sid", None))
            rid = values.get("rid")
            team = values.get("tid", values.get("team"))
            actor = values.get("by", values.get("actor"))
            handoff = values.get("hid")
            role = values.get("role") or ("lead" if team else "cto")
            if handoff:
                state = org._read(handoff)
                marker = state["execution"]["hierarchy"]
                rid, team = marker["root"], marker["team"]
                role, actor = "member", state["handoff"]["to"]
            if sid:
                from . import host_protocol as host

                state = host._read(sid)
                rid = state.get("root_room") or state["trajectory_room"]
                if not state.get("root_room"):
                    role = "planning"
            context = {
                "rid": rid,
                "execution_id": sid or rid,
                "actor": actor,
                "role": role,
                "team": team,
                "handoff": handoff,
                "phase": values.get("phase", function.__name__),
            }
            if not getattr(error, "origin_context", None):
                error.origin_context = context
            context = error.origin_context
            if storage.state_transactions.current() is not None:
                raise
            if context["rid"] and context["actor"]:
                entry = record_stop(
                    context["rid"], error, **{k: v for k, v in context.items() if k != "rid"}
                )
                error.reported_event_id = entry["event"]["event_id"]
            raise

    return call
