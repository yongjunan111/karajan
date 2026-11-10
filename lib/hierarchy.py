"""Scoped CTO -> team lead -> member control over existing rooms/handoffs.

Agents own judgment and proposals; this module owns contracts, authority, budgets,
current evidence and public work events. No private reasoning is collected.
"""

import copy
from .hierarchy_sequence import HierarchyStopped
from contextvars import ContextVar
from functools import wraps
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from types import SimpleNamespace as Args

import yaml

from . import storage
from .budget_policy import overall, strict, limit_keys, validate_teams, member_reworks
from .resource_budget import BudgetExhausted
from .resource_reporting import reported
from .validators import validate_slug, compose_child_slug
from .cto import _texts
from .cto_runtime import (
    validate_checks,
    artifact_path,
    adapter_from_config,
    ContractValidationError,
)
from . import handoffs as core


_CONTROL = ContextVar("karajan_hierarchy_control", default=False)


def controlled(fn):
    @reported
    @wraps(fn)
    def wrapped(*a, **kw):
        token = _CONTROL.set(True)
        try:
            return fn(*a, **kw)
        finally:
            _CONTROL.reset(token)

    return wrapped


def require_control(state):
    execution = state.get("execution")
    if isinstance(execution, dict) and execution.get("hierarchy") and not _CONTROL.get():
        raise ValueError(
            "Hierarchical assignment requires scoped org commands; direct lifecycle bypass blocked"
        )


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def _read(hid):
    validate_slug(hid, "handoff_id")
    return storage.read_state(storage.handoff_path(hid))


def _root(rid):
    validate_slug(rid, "root_room")
    if not os.path.isfile(storage.room_state_path(rid)):
        raise ValueError("Unknown goal room: " + rid)
    state = storage.read_state(storage.room_state_path(rid))
    org = state.get("context", {}).get("organization")
    if not isinstance(org, dict):
        raise ValueError("Not a hierarchical goal room")
    return state, org


def _save(rid, state):
    storage.write_state(storage.room_state_path(rid), state)


def _note(note):
    if not isinstance(note, str) or not note.strip() or len(note) > 1000:
        raise ValueError("A short public decision reason (1..1000 characters) is required")
    return note


def _actor(org, peer, role=None):
    item = next((a for a in org["policy"]["actors"] if a["peer"] == peer), None)
    if not item or role and role not in item["roles"]:
        raise ValueError("Actor lacks the required scoped role")
    reg = storage.read_state(storage.PEER_REGISTRY_PATH).get("peers") or []
    current = next((p for p in reg if p.get("id") == peer), None)
    if not current:
        raise ValueError("Actor is not registered")
    return item, current


def _user_authority(policy):
    if "user_authority" in policy and type(policy["user_authority"]) is not bool:
        raise ValueError("user_authority must be a boolean")
    return "options" in policy or policy.get("user_authority") is True


def execution_profile(policy, tier, value):
    """Validate the declaration against operator choices without ranking models."""
    options = policy["options"][tier]
    if not isinstance(value, dict):
        raise ValueError("Explicit execution profile required")
    if value.get("model") not in options["models"] or value.get("effort") not in options["efforts"]:
        raise ValueError("Model/effort is outside operator options")
    tools = _texts(value.get("tools"), "selected tools", True)
    if len(tools) != len(set(tools)) or not set(tools) <= set(options["tools"]):
        raise ValueError("Tools are outside operator options")
    return {key: copy.deepcopy(value[key]) for key in ("model", "effort", "tools")}


MEMBER_TIERS = ("small", "judgment")


def member_tier(spec):
    """The lead's tier choice for one member task: small unless a public reason is given.

    Core does not judge whether the task is small; it requires the lead's reason for a
    judgment-tier member and records it.
    """
    tier = spec.get("tier", "small")
    if tier not in MEMBER_TIERS:
        raise ValueError("Member tier must be small or judgment")
    if tier == "judgment":
        try:
            return tier, _note(spec.get("tier_reason"))
        except ValueError as error:
            raise ValueError(
                "A judgment-tier member requires tier_reason: why the task cannot be split "
                "into small-model tasks (1..1000 characters)"
            ) from error
    if "tier_reason" in spec:
        raise ValueError("tier_reason applies only to a judgment-tier member")
    return tier, None


def judgment_members_allowed(policy):
    """Whether the operator's policy lets a lead give a member task to the judgment tier."""
    return "options" in policy or any(
        isinstance(actor, dict)
        and "member" in (actor.get("roles") or [])
        and actor.get("tier") == "judgment"
        for actor in policy.get("actors") or []
    )


def _register_actor(policy, peer, role, capabilities, profile, cwd, tier=None):
    validate_slug(peer, "generated actor")
    item = {
        "peer": peer,
        "roles": [role],
        "tier": tier or ("small" if role == "member" else "judgment"),
        "capabilities": list(capabilities),
        "available": True,
        "remaining_minutes": policy["limits"]["max_minutes"],
    }
    if profile is not None:
        item["execution_profile"] = copy.deepcopy(profile)
    existing = next((a for a in policy.setdefault("actors", []) if a["peer"] == peer), None)
    if existing is not None and existing != item:
        raise ValueError("Generated actor identity changed")
    registry = storage.read_state(storage.PEER_REGISTRY_PATH)
    peers = registry.setdefault("peers", [])
    registered = next((a for a in peers if a["id"] == peer), None)
    kind = "reviewer" if role == "cto" else "specialist" if role == "user" else "worker"
    if registered is not None:
        if registered["type"] != kind:
            raise ValueError("Actor registry role mismatch")
    else:
        peers.append(
            {
                "id": peer,
                "name": peer,
                "type": kind,
                "cwd": cwd,
                "capabilities": list(
                    dict.fromkeys(list(capabilities) + (["team-lead"] if role == "lead" else []))
                ),
                "status": "available",
                "last_seen": None,
            }
        )
        storage.write_state(storage.PEER_REGISTRY_PATH, registry)
    if existing is None:
        policy["actors"].append(item)
    return peer


def options_policy(policy, by, cwd):
    result = copy.deepcopy(policy)
    if not overall(result):
        raise ValueError("Options workflow requires explicit overall budget_mode")
    # Reject mixed caller caps before normalization or actor registration can erase them.
    limit_keys(result)
    strict(result)
    options = result.get("options")
    if not isinstance(options, dict) or set(options) != {"judgment", "small"}:
        raise ValueError("Judgment and small operator options required")
    for choice in options.values():
        if not isinstance(choice, dict) or set(choice) != {"models", "efforts", "tools"}:
            raise ValueError("Options require models, efforts and tools")
        for key in choice:
            _texts(choice[key], "options " + key, True)
    profile = execution_profile(result, "judgment", result.get("cto_profile"))
    result["actors"] = []
    if by == "user":
        raise ValueError("User and CTO must be distinct")
    _register_actor(result, by, "cto", ["planning"], profile, cwd)
    _register_actor(result, "user", "user", [], None, cwd)
    for key in ("max_member_reworks", "max_team_reworks", "max_lead_turns_per_cycle"):
        result["limits"].pop(key, None)
    return result


def generated_actor(organization, role, identity, selection, cwd):
    tier = member_tier(selection)[0] if role == "member" else "judgment"
    profile = execution_profile(organization["policy"], tier, selection)
    capabilities = _texts(selection.get("capabilities", []), "declared capabilities")
    _note(selection.get("model_reason") if role == "member" else selection.get("rationale"))
    if role == "lead" and set(selection) != {
        "capabilities",
        "tools",
        "model",
        "effort",
        "rationale",
    }:
        raise ValueError(
            "Role specification requires capabilities, tools, model, effort and rationale"
        )
    peer = role + "-" + digest({"identity": identity, "selection": selection})[:20]
    return _register_actor(organization["policy"], peer, role, capabilities, profile, cwd, tier)


def validate_actor_registry(policy):
    if "options" in policy:
        return
    registry = {
        p["id"]: p for p in storage.read_state(storage.PEER_REGISTRY_PATH).get("peers") or []
    }
    errors = []
    for actor in policy["actors"]:
        if not isinstance(actor, dict):
            raise ValueError("Actor must be a mapping")
        name = actor.get("peer")
        if not isinstance(name, str):
            continue
        peer = registry.get(name)
        if peer is None:
            errors.append("peer=" + name + ": not registered")
            continue
        roles = actor.get("roles") if isinstance(actor.get("roles"), list) else []
        for role in roles:
            expected = {"cto": "reviewer", "lead": "worker", "member": "worker"}.get(role)
            if expected and peer.get("type") != expected:
                errors.append(
                    "peer="
                    + name
                    + ": registry type "
                    + str(peer.get("type"))
                    + "; expected "
                    + expected
                    + " for "
                    + role
                )
        if "lead" in roles and "team-lead" not in peer.get("capabilities", []):
            errors.append("peer=" + name + ": registry lacks team-lead")
        if (
            type(actor.get("remaining_minutes")) is int
            and actor["remaining_minutes"] < policy["limits"]["max_minutes"]
        ):
            errors.append("peer=" + name + ": remaining_minutes<max_minutes")
    if errors:
        raise ValueError("Actor registry eligibility: " + "; ".join(errors))


def _pick(org, role, capabilities, exclude=(), tier=None):
    reasons = []
    tier = tier or ("small" if role == "member" else "judgment")
    prefix = f"No available {role} for capabilities {capabilities}: "
    for actor in org["policy"]["actors"]:
        try:
            item, peer = _actor(org, actor["peer"])
        except ValueError as error:
            raise ValueError(
                prefix + "; ".join(reasons + ["peer=" + actor["peer"] + ": not registered"])
            ) from error
        faults = []
        missing = set(capabilities) - set(item["capabilities"])
        if role not in item["roles"]:
            faults.append("roles lack " + role)
        if item["peer"] in exclude:
            faults.append("excluded")
        if missing:
            faults.append("missing capabilities {" + ", ".join(sorted(missing)) + "}")
        if item["tier"] != tier:
            faults.append("tier")
        if not item["available"] or peer.get("status") != "available":
            faults.append("unavailable")
        if item["remaining_minutes"] < org["policy"]["limits"]["max_minutes"]:
            faults.append("remaining_minutes<max_minutes")
        if role == "lead" and "team-lead" not in peer.get("capabilities", []):
            faults.append("registry lacks team-lead")
        if not faults:
            return item["peer"]
        reasons.append("peer=" + item["peer"] + ": " + ", ".join(faults))
    raise ValueError(prefix + "; ".join(reasons))


def _event(rid, root, kind, actor, note, *, team=None, handoff=None, refs=None, details=None):
    org = root["context"]["organization"]
    event = {
        "id": f"{rid}-e{len(org['events']) + 1}",
        "at": storage.now_iso(),
        "kind": kind,
        "actor": actor,
        "root_room": rid,
        "team_room": org["teams"][team]["room"] if team else None,
        "handoff": handoff,
        "reason": _note(note),
        "references": refs or [],
    }
    if details is not None:
        event["details"] = copy.deepcopy(details)
    org["events"].append(event)
    _save(rid, root)
    # Identical event IDs in both logs give a public cross-room trajectory.
    for room in [rid] + ([event["team_room"]] if team else []):
        storage.append_log(
            storage.room_log_path(room),
            "\n## "
            + event["at"]
            + " — "
            + actor
            + "\n```json\n"
            + json.dumps(event, ensure_ascii=False, sort_keys=True)
            + "\n```\n",
        )
        if room != rid:
            state = storage.read_state(storage.room_state_path(room))
            state.setdefault("context", {}).setdefault("event_ids", []).append(event["id"])
            storage.write_state(storage.room_state_path(room), state)
    return event


def _contract(spec):
    if (
        not isinstance(spec, dict)
        or not isinstance(spec.get("description"), str)
        or not spec["description"].strip()
    ):
        raise ValueError("Concrete task description is required")
    value = {
        "description": spec["description"],
        **{
            key: _texts(spec.get(key, []), key, key in ("acceptance_criteria", "validation"))
            for key in (
                "acceptance_criteria",
                "validation",
                "constraints",
                "non_goals",
                "invariants",
            )
        },
        "scope": spec.get("scope", ""),
        "failure_examples": [],
        "report_back": "Return artifacts, risks and criterion evidence. Report tests only if you executed them with a tool available in this session; otherwise report tests: []. Do not create or modify files outside the artifacts you own.",
    }
    from .fixed_check_conditions import FIELD, declarations

    if FIELD in spec:
        value[FIELD] = copy.deepcopy(spec[FIELD])
        declarations(value)
    return value


def _indices(items, maximum, name):
    if (
        not isinstance(items, list)
        or not items
        or any(type(i) is not int or not 1 <= i <= maximum for i in items)
    ):
        raise ValueError(f"{name} requires valid 1-based criterion indexes")
    return set(items)


def _new_handoff(hid, room, to, task, policy):
    validate_slug(hid, "generated handoff")
    if os.path.lexists(storage.handoff_path(hid)):
        raise ValueError("Handoff ID already exists")
    from .fixed_check_conditions import FIELD, seal

    policy = copy.deepcopy(policy)
    if FIELD in task:
        policy["fixed_check_conditions_sha256"] = seal(task)
    storage.write_state(
        storage.handoff_path(hid),
        {
            "handoff": {
                "id": hid,
                "room_id": room,
                "from": "orchestrator",
                "to": to,
                "status": "open",
                "priority": "medium",
                "kind": "implementation",
            },
            "task": task,
            "execution": policy,
            "timestamps": {
                "created_at": storage.now_iso(),
                "claimed_at": None,
                "completed_at": None,
            },
        },
    )


def _room(rid, goal, cwd):
    from .pipeline import _step_create_room, _step_set_room_memory

    _step_create_room(rid, goal, cwd)
    _step_set_room_memory(rid, goal, cwd)


def _allocation_module():
    from . import allocations

    return allocations


def review_allocation(rid, tid, by, receipt, note):
    return _allocation_module().review(rid, tid, by, receipt, note)


@controlled
def reallocate(rid, by, proposal, note):
    with storage.transaction():
        result = _allocation_module().reallocate(rid, by, proposal, note)
        root, organization = _root(rid)
        if "options" in organization["policy"]:
            for team in organization["teams"].values():
                _failure_tracking(team)
            _save(rid, root)
        return result


def reserve_planning_room(sid, seed, fingerprint, by):
    rid = "goal-" + sid
    validate_slug(rid, "planning room")
    if os.path.isfile(storage.room_state_path(rid)):
        raise ValueError("Goal Room already exists; preserve it and choose a new request identity")
    _room(rid, seed["message"], seed["cwd"])
    room = storage.read_state(storage.room_state_path(rid))
    room["context"]["preplanning"] = {
        "version": 1,
        "session": sid,
        "owner": by,
        "request_sha256": fingerprint,
        "events": [],
    }
    storage.write_state(storage.room_state_path(rid), room)
    return rid


def planning_event(rid, kind, by, note, refs=None, details=None):
    room = storage.read_state(storage.room_state_path(rid))
    if isinstance(room.get("context", {}).get("organization"), dict):
        return _event(rid, room, kind, by, note, refs=refs, details=details)
    reservation = room.get("context", {}).get("preplanning")
    if not isinstance(reservation, dict) or not (
        reservation.get("owner") == by or by == "user" and kind == "user_directive"
    ):
        raise ValueError(
            "Only reserved planning CTO or explicit user directive may record this Room"
        )
    if reservation.get("owner") != by:
        # The exceptional user event must bind the exact options host reservation.
        from . import host_protocol as host

        session = reservation.get("session")
        if not isinstance(session, str) or not session:
            raise ValueError("Planning user directive requires exact host reservation binding")
        try:
            bound = host._read(session)
        except (ValueError, OSError, KeyError, TypeError, SystemExit) as error:
            raise ValueError(
                "Planning user directive requires exact host reservation binding"
            ) from error
        fingerprint = reservation.get("request_sha256")
        if (
            not isinstance(bound, dict)
            or not isinstance(fingerprint, str)
            or not fingerprint
            or bound.get("trajectory_room") != rid
            or bound.get("owner") != reservation.get("owner")
            or bound.get("request_sha256") != fingerprint
        ):
            raise ValueError("Planning user directive requires exact host reservation binding")
        policy = bound.get("policy")
        if not isinstance(policy, dict) or not isinstance(policy.get("options"), dict):
            raise ValueError("Planning user directive requires an options user actor")
        _actor({"policy": policy}, by, "user")
    event = {
        "id": f"{rid}-e{len(reservation['events']) + 1}",
        "at": storage.now_iso(),
        "kind": kind,
        "actor": by,
        "root_room": rid,
        "team_room": None,
        "handoff": None,
        "reason": _note(note),
        "references": refs or [],
    }
    if details is not None:
        event["details"] = copy.deepcopy(details)
    reservation["events"].append(event)
    storage.write_state(storage.room_state_path(rid), room)
    storage.append_log(
        storage.room_log_path(rid),
        "\n## "
        + event["at"]
        + " — "
        + by
        + "\n```json\n"
        + json.dumps(event, ensure_ascii=False, sort_keys=True)
        + "\n```\n",
    )
    return event


@controlled
def prepare_goal(request, policy, by, planning_reservation=None):
    with storage.transaction():
        if not isinstance(request, dict) or not isinstance(policy, dict):
            raise ValueError("Goal and policy must be mappings")
        _user_authority(policy)  # Validate the optional flag before any actor/state mutation.
        key = request.get("request_id")
        validate_slug(key, "request_id")
        rid = "goal-" + key
        validate_slug(rid, "root_room")
        task = _contract(request)
        cwd = request.get("cwd")
        artifact_path(cwd, ".cwd-check")
        if "options" in policy:
            if "basis_ref" in request:
                raise ValueError("CTO authors basis_markdown; the host assigns its Room reference")
            _allocation_module().validate_basis(request.get("basis_markdown"))
            limits = policy.get("limits")
            limit = limits.get("max_consecutive_failures") if isinstance(limits, dict) else None
            if type(limit) is not int or limit < 1:
                raise ValueError("Invalid bounded organization limit: max_consecutive_failures")
            policy = options_policy(policy, by, cwd)
        actors = policy.get("actors")
        limits = policy.get("limits")
        if not isinstance(actors, list) or not actors or not isinstance(limits, dict):
            raise ValueError("Actors and bounded root limits are required")
        validate_teams(policy, request.get("teams", []))
        strict(policy)
        for k in limit_keys(policy):
            if type(limits.get(k)) is not int or limits[k] < (0 if "reworks" in k else 1):
                raise ValueError("Invalid bounded organization limit: " + k)
        peers = set()
        for a in actors:
            if not isinstance(a, dict):
                raise ValueError("Actor must be a mapping")
            validate_slug(a.get("peer"), "actor peer")
            if a["peer"] in peers:
                raise ValueError("Duplicate actor")
            peers.add(a["peer"])
            if (
                not isinstance(a.get("roles"), list)
                or not a["roles"]
                or set(a["roles"])
                - (
                    {"cto", "lead", "member", "user"}
                    if _user_authority(policy)
                    else {"cto", "lead", "member"}
                )
            ):
                raise ValueError("Invalid actor roles")
            _texts(a.get("capabilities"), "actor capabilities")
            if (
                a.get("tier") not in ("judgment", "small")
                or type(a.get("available")) is not bool
                or type(a.get("remaining_minutes")) is not int
            ):
                raise ValueError("Explicit tier/availability/time required")
        validate_actor_registry(policy)
        org = {
            "status": "active",
            "owner": by,
            "task": task,
            "policy": copy.deepcopy(policy),
            "prepared_at": storage.now_iso(),
            "dispatches": 0,
            "events": [],
            "teams": {},
            "integration_checks": request.get("integration_checks", []),
            "interfaces": copy.deepcopy(request.get("interfaces")),
        }
        from .fixed_check_conditions import FIELD, seal

        if FIELD in task:
            org["fixed_check_conditions_sha256"] = seal(task)
        actor, peer = _actor(org, by, "cto")
        if actor["tier"] != "judgment" or peer.get("type") != "reviewer":
            raise ValueError("CTO must have judgment tier and official reviewer authority")
        specs = request.get("teams")
        if not isinstance(specs, list) or not specs:
            raise ValueError("CTO must propose appropriate team contracts")
        covered = set()
        for spec in specs:
            tid = spec.get("id")
            validate_slug(tid, "team id")
            if tid in org["teams"]:
                raise ValueError("Duplicate team id")
            contract = _contract(spec)
            for key in ("constraints", "non_goals", "invariants"):
                contract[key] = list(dict.fromkeys(task[key] + contract[key]))
            covered |= _indices(
                spec.get("covers_goal"), len(task["acceptance_criteria"]), "covers_goal"
            )
            lead = (
                generated_actor(org, "lead", [rid, tid], spec.get("role_spec"), cwd)
                if "options" in policy
                else _pick(
                    org, "lead", _texts(spec.get("capabilities", []), "team capabilities"), (by,)
                )
            )
            tr = compose_child_slug(rid, tid, "team room")
            hid = compose_child_slug(tr, "lead", "team handoff")
            org["teams"][tid] = {
                "room": tr,
                "handoff": hid,
                "lead": lead,
                "task": contract,
                "covers_goal": spec["covers_goal"],
                "depends_on": spec.get("depends_on", []),
                "owned_files": copy.deepcopy(spec.get("owned_files")),
                "children": [],
                "revision": 0,
                "dispatches": 0,
                "reworks": 0,
                "max_dispatches": limits["max_dispatches"]
                if overall(policy)
                else spec.get("max_dispatches", limits["max_dispatches"]),
            }
            if "options" in policy:
                org["teams"][tid]["role_spec"] = copy.deepcopy(spec["role_spec"])
                _failure_tracking(org["teams"][tid])
        if covered != set(range(1, len(task["acceptance_criteria"]) + 1)):
            raise ValueError("Goal criterion coverage is incomplete")
        _validate_dependencies(org)
        _validate_integration(org)
        if "basis_ref" in request:
            org["basis_ref"] = copy.deepcopy(request["basis_ref"])
        _allocation_module().validate(org, cwd)
        fingerprint = digest({"request": request, "policy": policy, "by": by})
        if os.path.isfile(storage.room_state_path(rid)):
            root = storage.read_state(storage.room_state_path(rid))
            previous = root.get("context", {}).get("organization")
            if isinstance(previous, dict):
                if previous.get("request_sha256") != fingerprint:
                    raise ValueError("Goal request ID changed")
                if "options" in policy:
                    _allocation_module().current(previous)
                return {"status": "existing", "room": rid, "teams": previous["teams"]}
            reservation = root.get("context", {}).get("preplanning") or {}
            expected = {k: reservation.get(k) for k in ("session", "owner", "request_sha256")}
            if (
                planning_reservation != expected
                or expected["session"] != request["request_id"]
                or expected["owner"] != by
                or not expected["request_sha256"]
                or root["context"].get("execution_cwd") != cwd
            ):
                raise ValueError("Existing Room is not this authorized host planning reservation")
            org["events"] = copy.deepcopy(reservation["events"])
        else:
            if planning_reservation is not None:
                raise ValueError("Host planning Room reservation is missing")
            _room(rid, task["description"], cwd)
            root = storage.read_state(storage.room_state_path(rid))
        if "options" in policy:
            org["basis_ref"] = _allocation_module().store_basis(rid, 1, request["basis_markdown"])
        _allocation_module().initial(org, cwd)
        org["request_sha256"] = fingerprint
        if overall(policy):
            for legacy_key in ("max_member_reworks", "max_team_reworks"):
                org["policy"]["limits"].pop(legacy_key, None)
        root["context"]["organization"] = org
        for tid, team in org["teams"].items():
            _room(team["room"], team["task"]["description"], cwd)
            ts = storage.read_state(storage.room_state_path(team["room"]))
            ts["context"]["parent_room"] = rid
            ts["context"]["team_id"] = tid
            storage.write_state(storage.room_state_path(team["room"]), ts)
            _new_handoff(
                team["handoff"],
                team["room"],
                team["lead"],
                team["task"],
                {
                    "mode": "delegate_required",
                    "child_handoffs": [],
                    "hierarchy": {"root": rid, "team": tid, "scope": "team"},
                },
            )
        _save(rid, root)
        _event(
            rid,
            root,
            "goal_planned",
            by,
            "CTO linked team responsibilities and goal criteria",
            refs=list(org["teams"]),
            details={
                "version": 1,
                "sha256": org["allocation"]["sha256"],
                "snapshot": org["allocation"]["snapshot"],
                **({"basis_ref": copy.deepcopy(org["basis_ref"])} if "options" in policy else {}),
            },
        )
        for tid, team in org["teams"].items():
            if "role_spec" in team:
                _event(
                    rid,
                    root,
                    "team_created",
                    by,
                    team["role_spec"]["rationale"],
                    team=tid,
                    handoff=team["handoff"],
                    details={
                        "actor": team["lead"],
                        "role_spec": team["role_spec"],
                        "basis_ref": copy.deepcopy(org["basis_ref"]),
                    },
                )
            _event(
                rid,
                root,
                "team_assigned",
                by,
                "Team lead owns delegation and internal evaluation",
                team=tid,
                handoff=team["handoff"],
                details={
                    "version": 1,
                    "sha256": org["allocation"]["sha256"],
                    "team": org["allocation"]["snapshot"]["teams"][tid],
                },
            )
        return {"status": "prepared", "room": rid, "teams": org["teams"]}


def _validate_dependencies(org):
    graph = {k: t["depends_on"] for k, t in org["teams"].items()}
    for tid, deps in graph.items():
        if not isinstance(deps, list) or any(d not in graph or d == tid for d in deps):
            raise ValueError("Invalid team dependency")
        if (
            type(org["teams"][tid]["max_dispatches"]) is not int
            or org["teams"][tid]["max_dispatches"] < 1
        ):
            raise ValueError("Invalid team budget")

    def visit(node, path):
        if node in path:
            raise ValueError("Cyclic team dependency")
        for d in graph[node]:
            visit(d, path | {node})

    for node in graph:
        visit(node, set())


def _validate_integration(org):
    covered = set()
    if not isinstance(org["integration_checks"], list) or not org["integration_checks"]:
        raise ValueError("Integration checks are required")
    for c in org["integration_checks"]:
        if not isinstance(c, dict) or set(c) - {
            "criterion",
            "team",
            "path",
            "contains",
            "sha256",
            "equals",
        }:
            raise ValueError("Invalid integration check")
        if c.get("team") not in org["teams"]:
            raise ValueError("Unknown integration team")
        artifact_path(os.getcwd(), c.get("path"))
        covered |= _indices(
            [c.get("criterion")], len(org["task"]["acceptance_criteria"]), "integration criterion"
        )
        if "contains" in c and (not isinstance(c["contains"], str) or not c["contains"]):
            raise ValueError("Invalid contains assertion")
        if "sha256" in c and (
            not isinstance(c["sha256"], str)
            or len(c["sha256"]) != 64
            or any(x not in "0123456789abcdef" for x in c["sha256"])
        ):
            raise ValueError("Invalid hash assertion")
        if "equals" in c:
            other = c["equals"]
            if (
                not isinstance(other, dict)
                or set(other) != {"team", "path"}
                or other["team"] not in org["teams"]
            ):
                raise ValueError("Invalid cross-team comparison")
            artifact_path(os.getcwd(), other["path"])
        elif not any(k in c for k in ("contains", "sha256")):
            raise ValueError("Integration check must assert content/hash/cross-team equality")
    required = set(range(1, len(org["task"]["acceptance_criteria"]) + 1))
    if covered != required:
        missing = sorted(required - covered)
        raise ContractValidationError(
            "Every goal criterion requires an integration check; missing criterion indices: "
            + ", ".join(map(str, missing)),
            {
                "kind": "integration_coverage",
                "field_path": "integration_checks",
                "missing_goal_criteria": missing,
                "covered_goal_criteria": sorted(covered),
                "required_goal_criteria": sorted(required),
                "requested_change": "Add an integration check for every missing 1-based goal acceptance criterion; its path must be owned by its referenced team.",
            },
        )


def _active(state):
    h = state["execution"]["hierarchy"]
    root, org = _root(h["root"])
    team = org["teams"][h["team"]]
    if state["handoff"]["id"] != team["handoff"] and state["handoff"]["id"] not in team["children"]:
        raise ValueError("Historical assignment is not active; resume its successor")
    return h, root, org, team


def _lead(org, team, by):
    _actor(org, by, "lead")
    if by != team["lead"]:
        raise ValueError("Only this team lead may perform the operation")


def _bind_rework_coverage(checks, refusal, spec_index, cid, hid, task, parent):
    """S11 (C1): every requested change of the independent refusal must be covered
    by the lead's own evidence_checks[].must_address (1-based, one index per check,
    a path may repeat). The host validates full coverage before creating the
    successor and never rewrites an assignment the lead made. Only the historical
    single-finding convenience remains: no assignment at all with exactly one
    requested change binds that change to the first check."""
    required = len(refusal["findings"])
    assigned = [check.get("must_address") for check in checks]
    if all(value is None for value in assigned) and required == 1:
        checks[0]["must_address"] = 1
        return
    covered = {value for value in assigned if value is not None}
    invalid = [value for value in covered if type(value) is not int or not 1 <= value <= required]
    if invalid or covered != set(range(1, required + 1)):
        details = {
            "kind": "rework_must_address_coverage",
            "field_path": f"arguments.tasks[{spec_index}].evidence_checks",
            "task_id": cid,
            "handoff_id": hid,
            "required_indexes": list(range(1, required + 1)),
            "assigned_must_address": assigned,
            "requested_changes": [finding["requested_change"] for finding in refusal["findings"]],
            "task_sha256": digest(task),
            "parent_contract_sha256": digest(parent["task"]),
        }
        raise ContractValidationError(
            f"{cid}: rework evidence_checks must assign must_address covering every requested change 1..{required} (missing: "
            + ",".join(str(i) for i in sorted(set(range(1, required + 1)) - covered))
            + (", invalid: " + ",".join(map(str, invalid)) if invalid else "")
            + ")",
            details,
        )


@controlled
def delegate(rid, tid, by, specs):
    with storage.transaction():
        root, org = _root(rid)
        team = org["teams"][tid]
        _lead(org, team, by)
        if org["status"] != "active":
            raise ValueError("Goal is accepted or paused for a decision")
        _allocation_module().require_accepted(org)
        parent = _read(team["handoff"])
        if parent["handoff"]["status"] != "open":
            raise ValueError("Team is submitted; CTO must request team rework first")
        _inspection_module().require_rework_lineage(rid, parent, by)
        if not isinstance(specs, list) or not specs:
            raise ValueError("Team lead must supply concrete member contracts")
        planned = []
        owns = set()
        for spec_index, spec in enumerate(specs):
            cid = spec.get("id")
            validate_slug(cid, "member task id")
            hid = compose_child_slug(
                team["handoff"],
                cid,
                "member handoff",
                field_path=f"decision.arguments.tasks[{spec_index}].id",
            )
            task = _contract(spec)
            task["constraints"] = list(
                dict.fromkeys(parent["task"]["constraints"] + task["constraints"])
            )
            task["non_goals"] = list(dict.fromkeys(parent["task"]["non_goals"] + task["non_goals"]))
            task["constraints"] += [
                "Team rework: " + item for item in parent.get("rework", {}).get("must_address", [])
            ]
            task["invariants"] = list(
                dict.fromkeys(parent["task"]["invariants"] + task["invariants"])
            )
            _indices(
                spec.get("covers_team"), len(parent["task"]["acceptance_criteria"]), "covers_team"
            )
            _indices(
                spec.get("covers_validation"),
                len(parent["task"]["validation"]),
                "covers_validation",
            )
            try:
                checks = validate_checks(
                    spec.get("evidence_checks"), task["acceptance_criteria"], task["validation"]
                )
            except ValueError as exc:
                details = {
                    **getattr(exc, "diagnostics", {"kind": "evidence_validation"}),
                    "field_path": f"arguments.tasks[{spec_index}].evidence_checks",
                    "task_id": cid,
                    "handoff_id": hid,
                    "task_sha256": digest(task),
                    "parent_contract_sha256": digest(parent["task"]),
                }
                raise ContractValidationError(f"{cid}: " + str(exc), details) from exc
            paths = {c["path"] for c in checks}
            if not paths <= set(team["owned_files"]):
                raise ValueError("Member files are outside reviewed team ownership")
            if owns & paths:
                raise ValueError("Overlapping member file ownership")
            owns |= paths
            tier, tier_reason = member_tier(spec)
            member = (
                generated_actor(org, "member", hid, spec, root["context"]["execution_cwd"])
                if "options" in org["policy"]
                else _pick(org, "member", spec.get("capabilities", []), (org["owner"], by), tier)
            )
            marker = {
                "root": rid,
                "team": tid,
                "scope": "member",
                "parent": team["handoff"],
                "covers_team": spec["covers_team"],
                "covers_validation": spec["covers_validation"],
                "owned_files": sorted(paths),
                "rework_depth": 0,
                "request_sha256": digest(spec),
            }
            if tier != "small":
                # Absent means small, so records of earlier goals read unchanged.
                marker["member_tier"] = tier
                marker["tier_reason"] = tier_reason
            source = spec.get("rework_of")
            if os.path.isfile(storage.handoff_path(hid)):
                existing = _read(hid)
                if existing["execution"]["hierarchy"].get("request_sha256") != digest(spec):
                    raise ValueError("Member request ID changed")
                if hid not in team["children"]:
                    raise ValueError("Historical member request; resume active successor")
                planned.append((hid, None, source))
                continue
            if source:
                old = _read(source)
                _active(old)
                if (
                    source not in team["children"]
                    or old.get("internal_review", {}).get("outcome") != "rework"
                ):
                    raise ValueError("Member rework requires lead refusal")
                refusal = _inspection_module().require_saved_member(old, by, False)
                _bind_rework_coverage(checks, refusal, spec_index, cid, hid, task, parent)
                if old.get("rework_children"):
                    raise ValueError("Resume existing rework child")
                marker["rework_depth"] = old["execution"]["hierarchy"]["rework_depth"] + 1
                if (
                    not overall(org["policy"])
                    and marker["rework_depth"] > org["policy"]["limits"]["max_member_reworks"]
                ):
                    raise ValueError("Member rework limit exhausted; escalate to CTO")
                approach = _member_approach_receipt(rid, org, tid, source)
                if approach is not None:
                    marker["approach_review_sha256"] = approach["receipt_sha256"]
                    marker["approach_diagnostic_event_id"] = approach["diagnostic_event_id"]
                    marker["approach_review_context_sha256"] = approach["context_sha256"]
                    task["constraints"].append("CTO changed approach: " + approach["next_approach"])
            for other_team in org["teams"].values():
                for other_id in other_team["children"]:
                    if other_id == source:
                        continue
                    other = _read(other_id)
                    if paths & set(other["execution"]["hierarchy"]["owned_files"]):
                        raise ValueError("File already owned by an active member")
            policy = {
                "mode": "direct",
                "hierarchy": marker,
                "cto": {
                    "reviewer": by,
                    "designer": None,
                    "limits": {
                        "max_dispatches": 1,
                        "max_reworks": member_reworks(org["policy"]),
                        "max_minutes": org["policy"]["limits"]["max_minutes"],
                    },
                    "prepared_at": org["prepared_at"],
                    "dispatches": 0,
                    "rework_depth": marker["rework_depth"],
                    "evidence_checks": checks,
                },
            }
            if "options" in org["policy"]:
                policy["execution_profile"] = execution_profile(org["policy"], tier, spec)
                policy["model_reason"] = spec["model_reason"]
            planned.append((hid, (member, task, policy), source))
        for hid, data, source in planned:
            if data is None:
                continue
            member, task, policy = data
            if source:
                old = _read(source)
                source_inspection = _inspection_module().require_saved_member(old, by, False)
            _new_handoff(hid, team["room"], member, task, policy)
            if source:
                child = _read(hid)
                old = _read(source)
                child["rework"] = {
                    "source_handoff": source,
                    "must_address": [
                        finding["requested_change"] for finding in source_inspection["findings"]
                    ],
                    "inspection_source_sha256": source_inspection["receipt_sha256"],
                    "inspection_findings": copy.deepcopy(source_inspection["findings"]),
                }
                for key in (
                    "approach_review_sha256",
                    "approach_diagnostic_event_id",
                    "approach_review_context_sha256",
                ):
                    if key in policy["hierarchy"]:
                        child["rework"][key] = policy["hierarchy"][key]
                child["task"]["constraints"] += [
                    "Independent finding: "
                    + finding["observation"]
                    + "; requested change: "
                    + finding["requested_change"]
                    for finding in child["rework"]["inspection_findings"]
                ]
                # S11 (C1): must_address coverage was validated and bound in the lead's
                # own evidence_checks above; the host does not overwrite it here.
                storage.write_state(storage.handoff_path(hid), child)
            if source:
                old = _read(source)
                old["rework_children"] = [hid]
                storage.write_state(storage.handoff_path(source), old)
                team["children"].remove(source)
            team["children"].append(hid)
            refs = [source] if source else [team["handoff"]]
            child = _read(hid)
            details = {
                "team": tid,
                "member": member,
                "parent_handoff": team["handoff"],
                "contract": copy.deepcopy(child["task"]),
                "contract_sha256": digest(child["task"]),
                "owned_files": copy.deepcopy(policy["hierarchy"]["owned_files"]),
                "allocation_version": org["allocation"]["version"],
                "allocation_sha256": org["allocation"]["sha256"],
                "execution_profile": copy.deepcopy(policy.get("execution_profile")),
                "model_reason": policy.get("model_reason"),
                "rework": copy.deepcopy(child.get("rework")),
            }
            if "member_tier" in policy["hierarchy"]:
                details["member_tier"] = policy["hierarchy"]["member_tier"]
                details["tier_reason"] = policy["hierarchy"]["tier_reason"]
            if policy["hierarchy"].get("approach_review_sha256"):
                refs += [
                    policy["hierarchy"]["approach_diagnostic_event_id"],
                    policy["hierarchy"]["approach_review_sha256"],
                ]
                details["approach_review_applied"] = {
                    "status": "applied_to_successor",
                    "source_handoff": source,
                    "successor_handoff": hid,
                    "diagnostic_event_id": policy["hierarchy"]["approach_diagnostic_event_id"],
                    "receipt_sha256": policy["hierarchy"]["approach_review_sha256"],
                    "review_context_sha256": policy["hierarchy"]["approach_review_context_sha256"],
                }
            details["description_sha256"] = hashlib.sha256(
                task["description"].encode("utf-8")
            ).hexdigest()
            details["description_chars"] = len(task["description"])
            _event(
                rid,
                root,
                "member_rework_assigned" if source else "member_assigned",
                by,
                "Member rework assigned under team contract"
                if source
                else "Member task assigned under team contract",
                team=tid,
                handoff=hid,
                refs=refs,
                details=details,
            )
        _save(rid, root)
        return {"children": [h for h, _, _ in planned]}


def require_strict_members(rid):
    """Fence new strict calls from authoritative member state and durable events.

    Clean in-flight members may still run in parallel. This reader never changes
    a receipt, event, counter or runtime, and legacy policy keeps its behavior.
    """
    _, organization = _root(rid)
    if not strict(organization["policy"]):
        return
    from .hierarchy_sequence import HierarchyStopped, require_member_completed

    def member(hid, tid):
        try:
            state = _read(hid)
            execution = state.get("execution") or {}
            marker = execution.get("hierarchy") or {}
            handoff = state.get("handoff") or {}
            team = organization["teams"].get(tid)
            valid = (
                isinstance(team, dict)
                and marker.get("scope") == "member"
                and marker.get("root") == rid
                and marker.get("team") == tid
                and handoff.get("id") == hid
                and handoff.get("room_id") == team["room"]
                and isinstance(marker.get("parent"), str)
                and bool(marker["parent"])
            )
            if valid:
                parent = _read(marker["parent"])
                parent_marker = parent["execution"]["hierarchy"]
                valid = (
                    parent["handoff"]["id"] == marker["parent"]
                    and parent["handoff"]["room_id"] == team["room"]
                    and parent_marker.get("scope") == "team"
                    and parent_marker.get("root") == rid
                    and parent_marker.get("team") == tid
                )
            if valid:
                return state, execution.get("cto", {}).get("runtime")
        except (ValueError, OSError, KeyError, TypeError, AttributeError):
            pass
        raise HierarchyStopped(
            "Unverifiable strict member binding", {"root_room": rid, "handoff": hid, "team": tid}
        )

    for tid, team in organization["teams"].items():
        for hid in team["children"]:
            _, runtime = member(hid, tid)
            if runtime is None or runtime == {}:
                continue
            if (
                not isinstance(runtime, dict)
                or not isinstance(runtime.get("attempt_id"), str)
                or not runtime["attempt_id"]
            ):
                raise HierarchyStopped(
                    "Unverifiable strict member attempt",
                    {"root_room": rid, "handoff": hid, "runtime": runtime},
                )
            if (
                runtime.get("state") == "started"
                and runtime.get("result") is None
                and not runtime.get("error")
                and not runtime.get("stop_unproven")
                and not runtime.get("budget_exhaustion")
            ):
                continue
            require_member_completed(runtime)
            worker = runtime["result"]
            if worker.get("attempt_id") != runtime["attempt_id"]:
                raise HierarchyStopped("Member result belongs to another attempt", runtime)

    # Failed attempts remain a fence even after a successor removes the old
    # member from active children. An authoritative current-root failure whose
    # member binding is no longer verifiable is uncertainty, never permission.
    def unverifiable(event):
        raise HierarchyStopped(
            "Unverifiable strict historical member evidence", {"root_room": rid, "event": event}
        )

    events = organization.get("events")
    if not isinstance(events, list):
        unverifiable({"events": events})
    for event in events:
        if not isinstance(event, dict):
            unverifiable(event)
        if event.get("kind") not in ("member_failed", "member_stop_unproven"):
            continue
        event_root = event.get("root_room")
        if isinstance(event_root, str) and event_root and event_root != rid:
            continue
        if event_root != rid:
            unverifiable(event)
        details = event.get("details")
        if not isinstance(details, dict):
            unverifiable(event)
        hid, tid = event.get("handoff"), details.get("team")
        attempt = details.get("attempt_id")
        if (
            not isinstance(hid, str)
            or not isinstance(tid, str)
            or tid not in organization["teams"]
            or not isinstance(attempt, str)
            or not attempt
            or not isinstance(event.get("references"), list)
            or not event["references"]
            or event["references"][0] != attempt
        ):
            unverifiable(event)
        try:
            state, runtime = member(hid, tid)
        except (ValueError, OSError, KeyError, TypeError, HierarchyStopped):
            unverifiable(event)
        if (
            not isinstance(runtime, dict)
            or runtime.get("attempt_id") != attempt
            or event.get("actor") != state["handoff"]["to"]
            or event.get("team_room") != state["handoff"]["room_id"]
            or details.get("contract_sha256") != digest(state["task"])
            or details.get("runtime_state")
            != ("failed" if event["kind"] == "member_failed" else "started")
        ):
            unverifiable(event)
        raise HierarchyStopped(
            "Member failed or stop is unproven",
            {"root_room": rid, "handoff": hid, "runtime": runtime, "event": event},
        )


def reserve_member(state, actor):
    h, root, org, team = _active(state)
    if h["scope"] != "member":
        raise ValueError("A team lead assignment cannot execute as a direct worker")
    if actor not in (team["lead"], state["handoff"]["to"]):
        raise ValueError("Unauthorized member execution")
    _actor(org, actor)
    require_strict_members(h["root"])
    if org["status"] != "active" or _read(team["handoff"])["handoff"]["status"] != "open":
        raise ValueError("Team is not open for member execution")
    _allocation_module().require_accepted(org)
    h["dependencies"] = {
        dep: digest(_team_proof(org["teams"][dep], org)) for dep in team["depends_on"]
    }
    item, peer = _actor(org, state["handoff"]["to"], "member")
    if not item["available"] or peer.get("status") != "available":
        raise ValueError("Member is unavailable")
    _budget(org, team)
    org["dispatches"] += 1
    team["dispatches"] += 1
    _event(
        h["root"],
        root,
        "member_started",
        actor,
        "Execution reserved under the shared root budget; team usage observed",
        team=h["team"],
        handoff=state["handoff"]["id"],
        details={
            "counts_origin": "native_reservation",
            "native_root_dispatches": org["dispatches"],
            "native_team_dispatches": team["dispatches"],
        },
    )
    return copy.deepcopy(item)


def _budget(org, team):
    elapsed = (
        datetime.now(timezone.utc) - datetime.fromisoformat(org["prepared_at"])
    ).total_seconds() / 60
    if not overall(org["policy"]):
        if elapsed >= org["policy"]["limits"]["max_minutes"]:
            raise ValueError("Root deadline expired; user decision required")
        if org["dispatches"] >= org["policy"]["limits"]["max_dispatches"]:
            raise ValueError("Root dispatch budget exhausted")
    else:
        if elapsed >= org["policy"]["limits"]["max_minutes"]:
            raise BudgetExhausted(
                "native_root_minutes", org["policy"]["limits"]["max_minutes"], elapsed
            )
        if org["dispatches"] >= org["policy"]["limits"]["max_dispatches"]:
            raise BudgetExhausted(
                "native_root_dispatches",
                org["policy"]["limits"]["max_dispatches"],
                org["dispatches"],
            )
    if not overall(org["policy"]) and team["dispatches"] >= team["max_dispatches"]:
        raise ValueError("Team dispatch budget exhausted")


def _failure_tracking(team):
    # History survives resets and successor/reallocation changes. One member
    # attempt may have both execution evidence and an independent refusal.
    team.setdefault("failure_history", {})
    for kind in ("team", "member"):
        team.setdefault(kind + "_consecutive_failures", 0)
        team.setdefault(kind + "_failure_streak", [])


def _failure_observed(organization, tid, kind, identity, evidence, error):
    if "options" not in organization["policy"]:
        return None
    team = organization["teams"][tid]
    _failure_tracking(team)
    key = kind + ":" + digest(identity)
    history = team["failure_history"]
    new = key not in history
    if new:
        history[key] = {
            "key": key,
            "counter_type": kind + "_consecutive_failures",
            "identity": copy.deepcopy(identity),
            "evidence": [],
        }
        team[kind + "_failure_streak"].append(key)
        team[kind + "_consecutive_failures"] += 1
    item = history[key]
    if evidence not in item["evidence"]:
        item["evidence"].append(copy.deepcopy(evidence))
    item["last_error"] = error
    return {"counted": new, "count": team[kind + "_consecutive_failures"], **copy.deepcopy(item)}


def _reset_failures(team, kinds):
    _failure_tracking(team)
    before = {
        kind + "_consecutive_failures": team[kind + "_consecutive_failures"] for kind in kinds
    }
    for kind in kinds:
        team[kind + "_consecutive_failures"] = 0
        team[kind + "_failure_streak"] = []
    return before


def observe_member(state):
    h, root, org, team = _active(state)
    rt = state["execution"]["cto"]["runtime"]
    result = rt.get("result") or {}
    refs = [rt["attempt_id"]] + [
        p
        for p in result.get("artifacts", [])
        if isinstance(p, str) and not os.path.isabs(p) and ".." not in p.split("/")
    ]
    observation = None
    if rt["state"] == "started" and rt.get("stop_unproven"):
        # S11 (XR5): an unproven owned-process stop is retained uncertainty, not a
        # worker failure. No failure counter, no terminal result, no acceptance.
        _event(
            h["root"],
            root,
            "member_stop_unproven",
            state["handoff"]["to"],
            "Owned process stop unproven; attempt remains uncertain and is not a worker failure",
            team=h["team"],
            handoff=state["handoff"]["id"],
            refs=refs,
            details={
                "team": h["team"],
                "attempt_id": rt["attempt_id"],
                "runtime_state": rt["state"],
                "contract_sha256": digest(state["task"]),
                "stop_unproven": copy.deepcopy(rt["stop_unproven"]),
                "consecutive_failure": None,
                "quality_decision": "not_performed",
            },
        )
        return
    if rt["state"] == "failed":
        # Retain the exact fields hashed at observation time. Later annotations
        # (including budget_exhaustion) cannot change this receipt's input.
        # The collected result stays private; only its digest is included.
        snapshot = {
            "version": 1,
            "handoff_id": state["handoff"]["id"],
            "attempt_id": rt["attempt_id"],
            "runtime_state": rt["state"],
            "started_at": rt.get("started_at"),
            "returned_at": rt.get("returned_at"),
            "error": rt.get("error"),
            "contract_sha256": digest(state["task"]),
            "result_sha256": digest(rt.get("result")),
        }
        observation = _failure_observed(
            org,
            h["team"],
            "member",
            [state["handoff"]["id"], rt["attempt_id"]],
            {
                "kind": "execution_failure",
                "sha256": digest(snapshot),
                "observation": snapshot,
                "attempt_id": rt["attempt_id"],
                "handoff_id": state["handoff"]["id"],
            },
            rt.get("error") or result.get("summary") or "Worker execution failed",
        )
        if observation:
            refs += [e["sha256"] for e in observation["evidence"]]
    _event(
        h["root"],
        root,
        "member_result" if rt["state"] == "returned" else "member_failed",
        state["handoff"]["to"],
        "Adapter outcome recorded; internal team acceptance is still pending",
        team=h["team"],
        handoff=state["handoff"]["id"],
        refs=refs,
        details={
            "team": h["team"],
            "attempt_id": rt["attempt_id"],
            "runtime_state": rt["state"],
            "contract_sha256": digest(state["task"]),
            "status": result.get("status"),
            **({"consecutive_failure": observation} if observation else {}),
        },
    )


@controlled
def execute_member(hid, by, adapter=None, allow_live=False):
    from .cto_runtime import execute

    state = _read(hid)
    h, root, org, team = _active(state)
    if by not in (team["lead"], state["handoff"]["to"]):
        raise ValueError("Unauthorized execution")
    item, _ = _actor(org, state["handoff"]["to"], "member")
    if not state["execution"]["cto"].get("runtime"):
        require_strict_members(h["root"])
    selected = (
        adapter
        if adapter is not None
        else adapter_from_config(item.get("adapter"), allow_live=allow_live)
    )
    if item.get("execution_profile") is not None and hasattr(selected, "for_profile"):
        selected = selected.for_profile(item["execution_profile"])
    return execute(hid, selected, actor=by)


def _member_proof(state):
    from .cto_runtime import _inspect

    h, root, org, team = _active(state)
    expected = {dep: digest(_team_proof(org["teams"][dep], org)) for dep in team["depends_on"]}
    if h.get("dependencies", {}) != expected:
        raise ValueError("Dependency evidence changed; rework dependent member")
    if state.get("internal_review", {}).get("outcome") != "accepted":
        raise ValueError("Member lacks internal team acceptance")
    room = storage.read_state(storage.room_state_path(state["handoff"]["room_id"]))
    actual = _inspect(state, room)
    if actual != state["internal_review"]["proof"]:
        raise ValueError("Member artifact/contract changed after acceptance")
    inspection = _inspection_module().require_saved_member(state, team["lead"])
    return {**actual, "inspection_sha256": inspection["receipt_sha256"]}


def _inspection_module():
    from . import inspections

    return inspections


def member_review_context(hid, by):
    state = _read(hid)
    h, root, organization, team = _active(state)
    _lead(organization, team, by)
    if h["scope"] != "member" or by == state["handoff"]["to"]:
        raise ValueError("Only assigned independent lead may inspect this member")
    return _inspection_module().member_context(state)


@controlled
def review_member(hid, by, accept, note, inspection=None):
    from .cto_runtime import _inspect

    with storage.transaction():
        state = _read(hid)
        h, root, org, team = _active(state)
        _lead(org, team, by)
        _note(note)
        if accept and org["status"] != "active":
            raise ValueError("Goal paused or accepted; member acceptance blocked")
        if h["scope"] != "member" or by == state["handoff"]["to"]:
            raise ValueError("Member cannot evaluate own work")
        rt = state["execution"]["cto"].get("runtime")
        if not rt or rt["state"] == "started":
            raise ValueError("No terminal worker observation; inspect uncertain execution")
        inspection_context = _inspection_module().member_context(state)
        reviewed = _inspection_module().record_member(
            inspection, inspection_context, by, accept, note
        )
        previous = state.get("internal_review")
        if previous:
            if (
                previous["outcome"] != ("accepted" if accept else "rework")
                or previous["reason"] != note
            ):
                raise ValueError("Decision already recorded; use a successor contract")
            if previous.get("inspection", {}).get("context_sha256") != reviewed[
                "context_sha256"
            ] or any(
                previous["inspection"].get(key) != reviewed[key]
                for key in ("version", "scope", "handoff_id", "conclusion", "checks", "findings")
            ):
                raise ValueError("Independent decision changed; preserve it and use a successor")
            if accept:
                _member_proof(state)
            else:
                _inspection_module().require_saved_member(state, by, False)
            return previous
        proof = None
        if accept:
            room = storage.read_state(storage.room_state_path(state["handoff"]["room_id"]))
            proof = _inspect(state, room)
            covers = {
                "task_criterion_covers": [],
                "validation_covers": [],
                "must_address_covers": [],
            }
            for r in proof["records"]:
                text = f"{r['path']} sha256={r['actual_sha256']}; public assertion passed"
                for k, a in [
                    ("criterion", "task_criterion_covers"),
                    ("validation", "validation_covers"),
                    ("must_address", "must_address_covers"),
                ]:
                    if r.get(k):
                        covers[a].append(f"{r[k]}:{text}")
            # S11 (XR7): the legacy ledger completion is recorded by the runtime in the
            # member's name; its text states the recorder, the attempt, the lead's
            # receipt and the worker's own summary instead of a machine claim.
            worker_summary = rt["result"].get("summary")
            summary = (
                "Recorded by runtime on behalf of "
                + state["handoff"]["to"]
                + " from attempt "
                + str(rt["attempt_id"])
                + " after independent lead inspection "
                + reviewed["receipt_sha256"][:12]
                + " by "
                + by
                + "; worker summary: "
                + (
                    worker_summary
                    if isinstance(worker_summary, str) and worker_summary.strip()
                    else "(none)"
                )
            )[:1000]
            core.cmd_handoff_complete(
                Args(
                    handoff_id=hid,
                    by=state["handoff"]["to"],
                    summary=summary,
                    quiet=True,
                    files=rt["result"]["artifacts"],
                    verifications=[
                        r["path"]
                        + " sha256="
                        + r["actual_sha256"]
                        + ": host-observed public assertion passed"
                        for r in proof["records"]
                    ],
                    risks=rt["result"].get("risks") or [],
                    **covers,
                )
            )
            state = _read(hid)
        observation = None
        if "options" in org["policy"]:
            if accept:
                _reset_failures(team, ("member",))
            else:
                observation = _failure_observed(
                    org,
                    h["team"],
                    "member",
                    [hid, rt["attempt_id"]],
                    {
                        "kind": "member_inspection",
                        "sha256": reviewed["receipt_sha256"],
                        "attempt_id": rt["attempt_id"],
                        "handoff_id": hid,
                    },
                    note,
                )
        decision = {
            "outcome": "accepted" if accept else "rework",
            "by": by,
            "reason": note,
            "at": storage.now_iso(),
            "proof": proof,
            "inspection": reviewed,
        }
        state["internal_review"] = decision
        storage.write_state(storage.handoff_path(hid), state)
        _event(
            h["root"],
            root,
            "member_accepted" if accept else "member_rejected",
            by,
            note,
            team=h["team"],
            handoff=hid,
            refs=[reviewed["context_sha256"], reviewed["receipt_sha256"]]
            + ([r["path"] for r in proof["records"]] if proof else []),
            details={
                "inspection": reviewed,
                "attempt_id": rt["attempt_id"],
                "proof": proof,
                **({"consecutive_failure": observation} if observation else {}),
            },
        )
        return decision


def _team_proof(team, org):
    parent = _read(team["handoff"])
    if parent["handoff"]["status"] != "completed" or not parent.get("team_submission"):
        raise ValueError("Dependency/team has not submitted accepted member results")
    room = storage.read_state(storage.room_state_path(parent["handoff"]["room_id"]))
    snapshot = core._contract_snapshot(parent, room)
    if parent.get("resolution", {}).get("contract_snapshot") != snapshot or parent[
        "resolution"
    ].get("contract_sha256") != core._contract_digest(snapshot):
        raise ValueError("Team contract changed after submission")
    proofs = {hid: _member_proof(_read(hid)) for hid in team["children"]}
    if digest(proofs) != parent["team_submission"]["children_sha256"]:
        raise ValueError("Team evidence changed since submission")
    # Child ledger must reference exactly the real, currently accepted assignments.
    ledger = parent["execution"].get("child_handoffs") or []
    if {c["id"] for c in ledger} != set(team["children"]):
        raise ValueError("Child ledger does not match actual assignments")
    marker = parent["execution"]["hierarchy"]
    inspection = _inspection_module().require_saved_team(
        marker["root"], marker["team"], parent, proofs, team["lead"]
    )
    return {
        hid: {
            **proof,
            "team_inspection_sha256": inspection["receipt_sha256"],
            "team_manifest_sha256": parent["team_submission"]["manifest"]["sha256"],
        }
        for hid, proof in proofs.items()
    }


def team_review_context(rid, tid, by):
    root, organization = _root(rid)
    _lead(organization, organization["teams"][tid], by)
    return _inspection_module().team_context(rid, tid, allow_stale=True)


@controlled
def submit_team(rid, tid, by, note, inspection=None):
    with storage.transaction():
        root, org = _root(rid)
        team = org["teams"][tid]
        _lead(org, team, by)
        _note(note)
        if org["status"] != "active":
            raise ValueError("Goal paused or accepted; submission blocked")
        parent = _read(team["handoff"])
        if parent["handoff"]["status"] == "completed":
            proof = _team_proof(team, org)
            context = _inspection_module().team_context(rid, tid)
            public = _inspection_module().validate_member(inspection, context, True)
            previous = parent["team_submission"]["inspection"]
            if note != parent["team_submission"]["reason"] or public != {
                key: value
                for key, value in previous.items()
                if key not in ("by", "at", "reason", "receipt_sha256", "fixed_check_evidence")
            }:
                raise ValueError("Team decision already recorded; use a successor contract")
            return {"status": "existing", "proof": proof}
        if not team["children"]:
            raise ValueError("Team cannot submit without member delegation")
        proofs = {}
        criteria = set()
        validations = set()
        for hid in team["children"]:
            child = _read(hid)
            proofs[hid] = _member_proof(child)
            criteria.update(child["execution"]["hierarchy"]["covers_team"])
            validations.update(child["execution"]["hierarchy"]["covers_validation"])
        if criteria != set(
            range(1, len(parent["task"]["acceptance_criteria"]) + 1)
        ) or validations != set(range(1, len(parent["task"]["validation"]) + 1)):
            raise ValueError("Member evidence does not cover the full team contract")
        context = _inspection_module().team_context(rid, tid, proofs)
        reviewed = _inspection_module().record_team(inspection, context, by, note)
        parent["execution"]["child_handoffs"] = []
        storage.write_state(storage.handoff_path(team["handoff"]), parent)
        for hid, proof in proofs.items():
            child = _read(hid)
            core.cmd_handoff_add_subtask(
                Args(
                    handoff_id=team["handoff"],
                    id=hid,
                    model_target="configured-"
                    + child["execution"]["hierarchy"].get("member_tier", "small")
                    + "-tier",
                    owned_files=child["execution"]["hierarchy"]["owned_files"],
                    status="completed",
                    evidence=digest(proof),
                    parent_criterion="linked indexed criteria",
                )
            )
        core.cmd_handoff_claim(Args(handoff_id=team["handoff"], by=by))
        text = "Actual accepted child contracts: " + ",".join(proofs)
        core.cmd_handoff_complete(
            Args(
                handoff_id=team["handoff"],
                by=by,
                summary=note,
                files=sorted({r["path"] for p in proofs.values() for r in p["records"]}),
                verifications=[
                    hid
                    + ": contract "
                    + p["contract_sha256"][:12]
                    + " inspection "
                    + p["inspection_sha256"][:12]
                    + " "
                    + str(len(p["records"]))
                    + " host-observed artifact assertions"
                    for hid, p in proofs.items()
                ],
                risks=[],
                task_criterion_covers=[f"{i}:{text}" for i in sorted(criteria)],
                validation_covers=[f"{i}:{text}" for i in sorted(validations)],
                must_address_covers=[
                    f"{i + 1}:{text}; team revision={team['revision']}"
                    for i in range(len(parent.get("rework", {}).get("must_address", [])))
                ],
            )
        )
        parent = _read(team["handoff"])
        parent["team_submission"] = {
            "by": by,
            "children_sha256": digest(proofs),
            "reason": note,
            "manifest": context["manifest"],
            "inspection": reviewed,
            "at": storage.now_iso(),
        }
        storage.write_state(storage.handoff_path(team["handoff"]), parent)
        _event(
            rid,
            root,
            "team_submitted",
            by,
            note,
            team=tid,
            handoff=team["handoff"],
            refs=list(proofs) + [context["manifest"]["sha256"], reviewed["receipt_sha256"]],
            details={"manifest": context["manifest"], "inspection": reviewed},
        )
        return {"status": "submitted", "handoff": team["handoff"]}


@controlled
def revise_composition(rid, tid, by, note, inspection):
    """Conditional pre-submit correction; prior accepted members remain history."""
    with storage.transaction():
        root, organization = _root(rid)
        team = organization["teams"][tid]
        _lead(organization, team, by)
        _note(note)
        if organization["status"] != "active":
            raise ValueError("Goal paused or accepted; composition revision blocked")
        _allocation_module().require_accepted(organization)
        parent = _read(team["handoff"])
        if parent.get("rework", {}).get("kind") == "composition" and not team["children"]:
            source = _read(parent["rework"]["source_handoff"])
            saved = source.get("composition_refusal") or {}
            public = {
                k: v
                for k, v in saved.get("inspection", {}).items()
                if k not in ("by", "at", "reason", "receipt_sha256", "fixed_check_evidence")
            }
            if public == inspection and saved.get("inspection", {}).get("reason") == note:
                _inspection_module().require_composition_refusal(rid, source, team["lead"])
                return {"status": "existing", "handoff": team["handoff"]}
        if parent["handoff"]["status"] != "open":
            raise ValueError("Composition correction is only for an unsubmitted open team")
        if (
            not overall(organization["policy"])
            and team["reworks"] >= organization["policy"]["limits"]["max_team_reworks"]
        ):
            raise ValueError("Team rework budget exhausted; escalate to CTO")
        context = _inspection_module().team_context(rid, tid, allow_stale=True)
        reviewed = _inspection_module().record_team(inspection, context, by, note, False)
        checked = {check["requirement"]: check for check in reviewed["checks"]}
        if any(checked[finding["requirement"]]["passed"] for finding in reviewed["findings"]):
            raise ValueError(
                "Composition correction requires a failed inspected requirement for each finding"
            )
        source_id = team["handoff"]
        new = "composition-" + digest({"source": source_id, "revision": team["revision"] + 1})[:32]
        validate_slug(new, "composition successor")
        _failure_observed(
            organization,
            tid,
            "team",
            ["composition", source_id],
            {
                "kind": "team_inspection",
                "sha256": reviewed["receipt_sha256"],
                "handoff_id": source_id,
            },
            note,
        )
        parent["composition_refusal"] = {"inspection": reviewed, "manifest": context["manifest"]}
        storage.write_state(storage.handoff_path(source_id), parent)
        _event(
            rid,
            root,
            "team_composition_rejected",
            by,
            note,
            team=tid,
            handoff=source_id,
            refs=[reviewed["receipt_sha256"], context["manifest"]["sha256"]],
            details=parent["composition_refusal"],
        )
        # Bind the original decision before copying any change into a successor.
        saved = _inspection_module().require_composition_refusal(rid, parent, by)
        task = copy.deepcopy(parent["task"])
        task["constraints"] += [
            "Composition finding: "
            + finding["observation"]
            + "; requested change: "
            + finding["requested_change"]
            for finding in saved["findings"]
        ]
        _new_handoff(
            new,
            team["room"],
            by,
            task,
            {
                "mode": "delegate_required",
                "child_handoffs": [],
                "hierarchy": {
                    "root": rid,
                    "team": tid,
                    "scope": "team",
                    "inspection_rework_required": True,
                },
            },
        )
        successor = _read(new)
        successor["rework"] = {
            "kind": "composition",
            "source_handoff": source_id,
            "must_address": [finding["requested_change"] for finding in saved["findings"]],
            "inspection_source_sha256": saved["receipt_sha256"],
            "inspection_findings": copy.deepcopy(saved["findings"]),
        }
        storage.write_state(storage.handoff_path(new), successor)
        parent["rework_children"] = [new]
        storage.write_state(storage.handoff_path(source_id), parent)
        previous = list(team["children"])
        team["handoff"] = new
        team["children"] = []
        team["revision"] += 1
        team["reworks"] += 1
        organization.pop("integration", None)
        _event(
            rid,
            root,
            "team_composition_revision_assigned",
            by,
            note,
            team=tid,
            handoff=new,
            refs=[source_id, saved["receipt_sha256"]] + previous,
            details={
                "source_handoff": source_id,
                "prior_accepted_children": previous,
                "inspection_source_sha256": saved["receipt_sha256"],
            },
        )
        return {"status": "revision_created", "handoff": new, "prior_accepted_children": previous}


def _integration(root, org):
    proofs = {tid: _team_proof(t, org) for tid, t in org["teams"].items()}
    records = []

    def read(tid, path):
        known = {r["path"] for p in proofs[tid].values() for r in p["records"]}
        if path not in known:
            raise ValueError("Integration artifact is not in accepted team evidence")
        return artifact_path(root["context"]["execution_cwd"], path).read_bytes()

    for c in org["integration_checks"]:
        data = read(c["team"], c["path"])
        ok = True
        if "contains" in c:
            ok &= c["contains"].encode() in data
        if "sha256" in c:
            ok &= hashlib.sha256(data).hexdigest() == c["sha256"]
        other = None
        if "equals" in c:
            other = read(c["equals"]["team"], c["equals"]["path"])
            ok &= data == other
        records.append(
            {
                **c,
                "passed": bool(ok),
                "actual_sha256": hashlib.sha256(data).hexdigest(),
                "other_sha256": hashlib.sha256(other).hexdigest() if other is not None else None,
            }
        )
    return {
        "teams_sha256": digest(proofs),
        "records": records,
        "passed": all(r["passed"] for r in records),
    }


def goal_review_context(rid, by):
    root, organization = _root(rid)
    _actor(organization, by, "cto")
    if by != organization["owner"]:
        raise ValueError("Only assigned independent CTO may inspect the whole goal")
    return _inspection_module().goal_context(rid)


@controlled
def evaluate_goal(rid, by, note, rework_team=None, inspection=None):
    with storage.transaction():
        root, org = _root(rid)
        _actor(org, by, "cto")
        _note(note)
        if by != org["owner"]:
            raise ValueError("Only the assigned CTO can evaluate this goal")
        if org["status"] not in ("active", "accepted"):
            raise ValueError("Goal paused for decision; acceptance blocked")
        context = _inspection_module().goal_context(rid)
        reviewed = _inspection_module().record_goal(inspection, context, by, note, rework_team)
        evidence = context["sources"]["integration"]["evidence"]
        if rework_team is not None:
            team = org["teams"][rework_team]
            parent = _read(team["handoff"])
            if parent.get("review", {}).get("outcome") == "approved":
                raise ValueError("Approved team is immutable; plan a new goal revision")
            if parent.get("review", {}).get("outcome") == "changes_requested":
                saved = _inspection_module().require_saved_goal(root, org, False, rework_team)
                if note != saved["reason"] or any(
                    reviewed[key] != saved[key] for key in inspection
                ):
                    raise ValueError("Overall decision already recorded; use a successor")
                return {"status": "existing", "integration": org["integration"]}
            changes = [finding["requested_change"] for finding in reviewed["findings"]]
            core.cmd_handoff_request_changes(
                Args(handoff_id=team["handoff"], by=by, note=note, must_address=changes)
            )
            refusal = copy.deepcopy(_read(team["handoff"])["review"])
            observation = _failure_observed(
                org,
                rework_team,
                "team",
                ["evaluate", team["handoff"]],
                {
                    "kind": "goal_inspection",
                    "sha256": reviewed["receipt_sha256"],
                    "handoff_id": team["handoff"],
                },
                note,
            )
            org["integration"] = {
                "outcome": "rework",
                "by": by,
                "reason": note,
                "evidence": evidence,
                "team": rework_team,
                "handoff_id": team["handoff"],
                "inspection": reviewed,
                "manifest": context["manifest"],
            }
            _event(
                rid,
                root,
                "integration_rejected",
                by,
                note,
                team=rework_team,
                handoff=team["handoff"],
                refs=[reviewed["receipt_sha256"], context["manifest"]["sha256"]],
                details={
                    "inspection": reviewed,
                    "manifest": context["manifest"],
                    "evidence": evidence,
                    "refusal": refusal,
                    **({"consecutive_failure": observation} if observation else {}),
                },
            )
            return {"status": "rework", "integration": org["integration"]}
        if org["status"] == "accepted":
            saved = _inspection_module().require_saved_goal(root, org)
            if note != saved["reason"] or any(reviewed[key] != saved[key] for key in inspection):
                raise ValueError("Overall decision already recorded; use a successor")
            return {"status": "existing", "integration": org["integration"]}
        if "options" in org["policy"]:
            # S11 (XR3): a current CTO-target user directive must be applied/rejected
            # with a public reason or resolved by reallocation before acceptance.
            pending = [
                item["id"] for item in _allocation_module().unresolved(org) if "target" in item
            ]
            if pending:
                raise ValueError(
                    "Unresolved CTO-target user directive(s) must be acknowledged or resolved by reallocation before whole-goal acceptance: "
                    + ", ".join(pending)
                )
            for team in org["teams"].values():
                _reset_failures(team, ("team",))
        org["integration"] = {
            "outcome": "accepted",
            "by": by,
            "reason": note,
            "evidence": evidence,
            "inspection": reviewed,
            "manifest": context["manifest"],
        }
        decision = _event(
            rid,
            root,
            "goal_inspection_accepted",
            by,
            note,
            refs=[reviewed["receipt_sha256"], context["manifest"]["sha256"]]
            + [t["handoff"] for t in org["teams"].values()],
            details={"inspection": reviewed, "manifest": context["manifest"], "evidence": evidence},
        )
        for tid, team in org["teams"].items():
            # Actual independently authored overall receipt satisfies the native
            # hierarchy review gate. No synthetic approval markdown is generated.
            core.cmd_handoff_approve(Args(handoff_id=team["handoff"], by=by, note=note))
            _event(
                rid,
                root,
                "team_approved",
                by,
                note,
                team=tid,
                handoff=team["handoff"],
                refs=[decision["id"], reviewed["receipt_sha256"]],
                details={
                    "goal_decision_id": decision["id"],
                    "inspection_sha256": reviewed["receipt_sha256"],
                },
            )
        org["status"] = "accepted"
        _event(
            rid,
            root,
            "goal_accepted",
            by,
            note,
            refs=[decision["id"]] + [t["handoff"] for t in org["teams"].values()],
        )
        return {"status": "accepted", "integration": org["integration"]}


def require_team_approval(state, by):
    marker = state.get("execution", {}).get("hierarchy")
    if not marker:
        return
    if marker["scope"] != "team":
        raise ValueError("Members receive internal acceptance, not official approval")
    h, root, org, team = _active(state)
    if by != org["owner"] or org.get("integration", {}).get("outcome") != "accepted":
        raise ValueError("CTO integration evaluation required before formal team approval")
    actual = _integration(root, org)
    if not actual["passed"] or actual != org["integration"]["evidence"]:
        raise ValueError("Stale integration evidence")
    return _inspection_module().require_saved_goal(root, org)


@controlled
def rework_team(rid, tid, by):
    with storage.transaction():
        root, org = _root(rid)
        team = org["teams"][tid]
        _actor(org, by, "cto")
        if by != org["owner"]:
            raise ValueError("Only assigned CTO may rework a team")
        source = _read(team["handoff"])
        if source.get("review", {}).get("outcome") != "changes_requested":
            if source.get("rework") and source["handoff"]["status"] == "open":
                return {"status": "existing", "handoff": team["handoff"]}
            raise ValueError("CTO refusal required before team rework")
        if source.get("rework_children"):
            return {"status": "existing", "handoff": source["rework_children"][0]}
        if (
            not overall(org["policy"])
            and team["reworks"] >= org["policy"]["limits"]["max_team_reworks"]
        ):
            raise ValueError("Team rework budget exhausted; user decision required")
        inspection = _inspection_module().require_saved_goal(root, org, False, tid)
        core.cmd_handoff_rework(Args(handoff_id=team["handoff"], by=by, to=team["lead"]))
        new = _read(team["handoff"])["rework_children"][0]
        successor = _read(new)
        successor["execution"]["hierarchy"]["inspection_rework_required"] = True
        successor["rework"]["inspection_source_sha256"] = inspection["receipt_sha256"]
        successor["rework"]["inspection_findings"] = copy.deepcopy(inspection["findings"])
        successor["task"]["constraints"] += [
            "Overall finding: "
            + finding["observation"]
            + "; requested change: "
            + finding["requested_change"]
            for finding in inspection["findings"]
        ]
        approach = org.get("approach_review", {})
        if approach.get("state") == "resumed":
            receipt = approach["receipt"]
            successor["rework"]["approach_review_sha256"] = receipt["receipt_sha256"]
            successor["rework"]["approach_diagnostic_event_id"] = receipt["diagnostic_event_id"]
            successor["task"]["constraints"].append(
                "CTO changed approach: " + receipt["next_approach"]
            )
        storage.write_state(storage.handoff_path(new), successor)
        team["handoff"] = new
        team["children"] = []
        team["revision"] += 1
        team["reworks"] += 1
        org.pop("integration", None)
        _event(
            rid,
            root,
            "team_rework_assigned",
            by,
            source["review"]["note"],
            team=tid,
            handoff=new,
            refs=[source["handoff"]["id"]],
        )
        return {"status": "rework_created", "handoff": new}


def brief_team(rid, tid, by):
    root, org = _root(rid)
    team = org["teams"][tid]
    _lead(org, team, by)
    return {
        "root_room": rid,
        "team_room": team["room"],
        "handoff": team["handoff"],
        "lead_profile": copy.deepcopy(_actor(org, by, "lead")[0]),
        "goal": org["task"],
        "contract": _read(team["handoff"])["task"],
        "allocation": _allocation_module().context(org),
        "team_rework": _read(team["handoff"]).get("rework"),
        "question_history": [
            copy.deepcopy(q)
            for q in org.get("decisions", [])
            if q.get("target") == "cto" and q.get("team") == tid
        ],
        "cto_answers": [
            copy.deepcopy(q["answer"])
            for q in org.get("decisions", [])
            if q.get("target") == "cto" and q.get("team") == tid and q.get("answered")
        ],
        "approach_review": copy.deepcopy(org.get("approach_review")),
        **(
            {
                "options": copy.deepcopy(org["policy"]["options"]),
                "basis_ref": copy.deepcopy(org.get("basis_ref")),
                "user_directives": directives_for(org, tid),
            }
            if "options" in org["policy"]
            else {
                "members": [
                    copy.deepcopy(a) for a in org["policy"]["actors"] if "member" in a["roles"]
                ]
            }
        ),
        "depends_on": team["depends_on"],
        "children": team["children"],
        "remaining_root_dispatches": org["policy"]["limits"]["max_dispatches"] - org["dispatches"],
        **(
            {"remaining_team_dispatches": team["max_dispatches"] - team["dispatches"]}
            if not overall(org["policy"])
            else {}
        ),
        "team_dispatches": team["dispatches"],
        "budget_scope": "shared_root_only",
        "instructions": [
            "Independently compare every team scope, ownership, interface and dependency in the current allocation; report evidence and conflicts before delegation.",
            "Propose concrete child contracts and indexed criterion coverage.",
            "Delegate using org delegate; execution uses org execute under shared limits.",
            "Evaluate actual artifacts using org review; reject with a concrete public reason.",
            "Submit only accepted current member proofs; escalate uncertainty to CTO.",
        ],
    }


@controlled
def escalate(rid, by, note, tid=None):
    """Persist a public stop; no implicit budget increase or worker retry."""
    with storage.transaction():
        root, org = _root(rid)
        _note(note)
        if tid is not None:
            team = org["teams"][tid]
            _lead(org, team, by)
            target = "cto"
        else:
            _actor(org, by, "cto")
            if by != org["owner"]:
                raise ValueError("Only assigned CTO may ask for user decision")
            target = "user"
        item = {"by": by, "target": target, "team": tid, "reason": note}
        details = None
        if target == "cto":
            prior = [
                q for q in org.get("decisions", []) if all(q.get(k) == v for k, v in item.items())
            ]
            unanswered = next((q for q in reversed(prior) if not q.get("answered")), None)
            if unanswered is not None:
                return {"status": "existing", "decision": copy.deepcopy(unanswered)}
            item.update(answered=False, repeat_count=len(prior) + 1)
            if prior:
                item["repeat_of"] = prior[-1]["event_id"]
            details = {"target": "cto", "team": tid, "repeat_count": item["repeat_count"]}
            if prior:
                details["repeat_of"] = item["repeat_of"]
        else:
            # Only a still-unanswered identical user question is the same
            # request. After the user answered, the same wording from a new turn is
            # a new question with repeat_of/repeat_count, never silently dropped.
            prior = [
                q for q in org.get("decisions", []) if all(q.get(k) == v for k, v in item.items())
            ]
            unanswered = next((q for q in reversed(prior) if not q.get("answered")), None)
            if unanswered is not None:
                return {"status": "existing", "decision": copy.deepcopy(unanswered)}
            item.update(answered=False, repeat_count=len(prior) + 1)
            if prior and prior[-1].get("event_id"):
                item["repeat_of"] = prior[-1]["event_id"]
            details = {"target": "user", "repeat_count": item["repeat_count"]}
            if "repeat_of" in item:
                details["repeat_of"] = item["repeat_of"]
        org.setdefault("decisions", []).append(item)
        advisory = target == "user" and org["status"] == "accepted"
        if advisory:
            item.update(advisory=True, post_acceptance=True)
            details.update(advisory=True, post_acceptance=True)
        else:
            org["status"] = "needs_" + target
        event = _event(
            rid, root, "decision_required", by, note, team=tid, refs=[target], details=details
        )
        item.update(event_id=event["id"], at=event["at"])
        _save(rid, root)
        if target == "user" and not advisory and _user_authority(org["policy"]):
            org["pending_question"] = event["id"]
            _save(rid, root)
        return {"status": org["status"], "decision": item}


def question_resume_context(rid, by):
    """The current lead question, bound by host state rather than model input."""
    _, organization = _root(rid)
    _actor(organization, by, "cto")
    if by != organization["owner"]:
        raise ValueError("Only assigned CTO can answer lead questions")
    questions = [q for q in organization.get("decisions", []) if q.get("target") == "cto"]
    if organization["status"] != "needs_cto" or not questions or questions[-1].get("answered"):
        return None
    return copy.deepcopy(questions[-1])


def validate_cto_answer(rid, by, answer_to):
    """Read-only validation shared by collection and native application."""
    _, organization = _root(rid)
    if not isinstance(answer_to, str) or not answer_to.strip():
        raise ValueError("CTO resume requires answer_to")
    event = next((e for e in organization["events"] if e["id"] == answer_to), None)
    if not event:
        raise ValueError("answer_to event does not exist")
    if event["kind"] != "decision_required":
        raise ValueError("answer_to must name a decision_required event")
    if event.get("details", {}).get("target") != "cto" or event.get("references") != ["cto"]:
        raise ValueError("answer_to question must target cto")
    question = next(
        (q for q in organization.get("decisions", []) if q.get("event_id") == answer_to), None
    )
    if not question or question.get("target") != "cto":
        raise ValueError("answer_to lacks its host question record")
    if question.get("answered"):
        raise ValueError("answer_to question is already answered")
    current = question_resume_context(rid, by)
    tid = question.get("team")
    team = organization["teams"].get(tid)
    if (
        not team
        or event.get("team_room") != team["room"]
        or event.get("actor") != team["lead"]
        or event.get("details", {}).get("team") != tid
        or question.get("by") != team["lead"]
        or not current
        or current.get("team") != tid
    ):
        raise ValueError("answer_to question is outside the current team")
    if current.get("event_id") != answer_to:
        raise ValueError("answer_to must name the current unanswered question")
    return copy.deepcopy(question)


def directives_for(organization, team=None):
    latest = {}
    for item in organization.get("user_directives", []):
        latest[digest({k: v for k, v in item["target"].items() if v is not None})] = item
    result = [
        copy.deepcopy(item)
        for item in latest.values()
        if team is None or item["target"].get("team") == team or item["target"]["scope"] == "cto"
    ]
    for item in result:
        resolution = organization.get("directive_resolutions", {}).get(item["id"])
        if resolution:
            item["resolution"] = copy.deepcopy(resolution)
    return result


class DirectiveInputError(ValueError):
    """Malformed operator directive; persistence/state failures stay distinct."""


def validate_user_directive(organization, content, target, references=None, reply_to=None):
    try:
        _note(content)
        if (
            not isinstance(target, dict)
            or target.get("scope") not in ("cto", "lead")
            or set(target) - {"scope", "team", "handoff"}
        ):
            raise ValueError("Directive target must be CTO or a scoped team lead")
        target = {k: v for k, v in target.items() if v is not None}
        tid = target.get("team")
        if tid is not None and not isinstance(tid, str):
            raise ValueError("Directive team must be a string")
        if target.get("handoff") is not None and not isinstance(target["handoff"], str):
            raise ValueError("Directive handoff must be a string")
        if target["scope"] == "lead":
            if tid not in organization["teams"]:
                raise ValueError("Unknown directive team")
            if (
                target.get("handoff")
                and target["handoff"] not in organization["teams"][tid]["children"]
            ):
                raise ValueError("Directive handoff is outside target team")
        elif tid is not None or target.get("handoff"):
            raise ValueError("CTO directive has no team handoff")
        if reply_to is not None and reply_to != organization.get("pending_question"):
            raise ValueError("Answer must reference the pending question")
        references = [] if references is None else references
        if not isinstance(references, list):
            raise ValueError("Directive references must be a list")
        for ref in references:
            if isinstance(ref, str) and ref.strip():
                continue
            if (
                isinstance(ref, dict)
                and set(ref) == {"path", "sha256"}
                and isinstance(ref["path"], str)
                and ref["path"].strip()
                and isinstance(ref["sha256"], str)
                and len(ref["sha256"]) == 64
                and all(c in "0123456789abcdef" for c in ref["sha256"])
            ):
                continue
            raise ValueError("Directive reference must be an event ID or a file path and SHA-256")
        return target, references
    except ValueError as error:
        raise DirectiveInputError(str(error)) from error


@controlled
def user_directive(
    rid, content, target, references=None, reply_to=None, by="user", input_source=None
):
    """Trusted operator input; referenced hashes are citations, not inspections."""
    with storage.transaction():
        root, organization = _root(rid)
        _actor(organization, by, "user")
        target, references = validate_user_directive(
            organization, content, target, references, reply_to
        )
        tid = target.get("team")
        prior = next(
            (
                d["id"]
                for d in reversed(organization.get("user_directives", []))
                if {k: v for k, v in d["target"].items() if v is not None} == target
            ),
            None,
        )
        details = {
            "by": by,
            "target": copy.deepcopy(target),
            "content": content,
            "references": copy.deepcopy(references or []),
            "reply_to": reply_to,
            "supersedes": prior,
        }
        if input_source is not None:
            details["input_source"] = copy.deepcopy(input_source)
        event = _event(
            rid,
            root,
            "user_directive",
            by,
            content,
            team=tid,
            refs=references or [],
            details=details,
        )
        directive = {**details, "id": event["id"]}
        organization.setdefault("user_directives", []).append(directive)
        _save(rid, root)
        return copy.deepcopy(directive)


@controlled
def acknowledge_directive(rid, by, directive_id, decision, reason):
    """Resolve a current CTO instruction without changing contracts or quality."""
    with storage.transaction():
        root, organization = _root(rid)
        _actor(organization, by, "cto")
        _note(reason)
        if by != organization["owner"]:
            raise ValueError("Only assigned CTO may acknowledge a directive")
        if decision not in ("apply", "reject"):
            raise ValueError("Directive decision must be apply or reject")
        current = next(
            (
                d
                for d in directives_for(organization)
                if d["id"] == directive_id and d["target"]["scope"] == "cto"
            ),
            None,
        )
        if current is None:
            raise ValueError("Only the latest CTO-target directive can be acknowledged")
        prior = organization.get("directive_resolutions", {}).get(directive_id)
        if prior:
            if prior["decision"] != decision or prior["reason"] != reason:
                raise ValueError("Resolution is immutable; a new user directive can supersede it")
            return {"status": "existing", **copy.deepcopy(prior)}
        if organization["status"] != "active":
            raise ValueError("Goal must be active to resolve a directive")
        if directive_id not in {d["id"] for d in _allocation_module().unresolved(organization)}:
            raise ValueError("Directive was already resolved by an allocation change")
        _budget(
            organization,
            {"dispatches": 0, "max_dispatches": organization["policy"]["limits"]["max_dispatches"]},
        )
        resolution = {
            "directive_id": directive_id,
            "decision": decision,
            "reason": reason,
            "by": by,
            "allocation_changed": False,
            "quality_decision": "not_performed",
        }
        event = _event(
            rid,
            root,
            "user_directive_resolved",
            by,
            reason,
            refs=[directive_id],
            details=resolution,
        )
        resolution["event_id"] = event["id"]
        organization.setdefault("directive_resolutions", {})[directive_id] = resolution
        _save(rid, root)
        return {"status": "resolved", **copy.deepcopy(resolution)}


@controlled
def ask_user(rid, by, question, related_event_ids=None):
    with storage.transaction():
        root, organization = _root(rid)
        _actor(organization, by, "cto")
        _note(question)
        if by != organization["owner"]:
            raise ValueError("Only assigned CTO may ask user")
        organization["status"] = "needs_user"
        event = _event(
            rid,
            root,
            "decision_required",
            by,
            question,
            refs=related_event_ids or [],
            details={"target": "user", "question": question},
        )
        organization["pending_question"] = event["id"]
        _save(rid, root)
        return {"status": "needs_user", "question_id": event["id"]}


def approach_review_context(rid, by, *, include_resumed=False):
    root, organization = _root(rid)
    _actor(organization, by, "cto")
    if by != organization["owner"]:
        raise ValueError("Only assigned CTO may inspect an approach decision")
    pending = organization.get("approach_review", {})
    if pending.get("state") != "pending" and not (
        include_resumed and pending.get("state") == "resumed"
    ):
        return None
    event = next(
        (e for e in organization["events"] if e["id"] == pending["diagnostic_event_id"]), None
    )
    if not event or event["kind"] != "approach_review_required":
        raise ValueError("Original approach diagnostic event missing")
    facts = event["details"]["facts"]
    if event["details"]["facts_sha256"] != digest(facts):
        raise ValueError("Original approach diagnostic facts changed")
    previous = [
        finding["requested_change"]
        for finding in facts.get("findings", [])
        if finding.get("requested_change")
    ]
    if pending.get("previous_approach"):
        previous.append(pending["previous_approach"])
    context = {
        "version": 1,
        "root_room": rid,
        "diagnostic_event": copy.deepcopy(event),
        "previous_approaches": list(dict.fromkeys(previous)),
        "goal_inspection_context": _inspection_module().goal_context(rid),
    }
    context["context_sha256"] = digest(context)
    return context


def _member_approach_receipt(rid, organization, tid, source):
    approach = organization.get("approach_review", {})
    if approach.get("state") != "resumed":
        return None
    event = next(
        (e for e in organization["events"] if e["id"] == approach["diagnostic_event_id"]), None
    )
    if not event or event.get("kind") != "approach_review_required":
        raise ValueError(
            "Stale/missing current member approach review; original diagnostic event unavailable"
        )
    if event.get("details", {}).get("scope") != "member:" + tid:
        return None
    saved = approach.get("receipt", {})
    context = approach_review_context(rid, organization["owner"], include_resumed=True)
    prior = _read(source)
    rework = prior.get("rework", {})
    applied_record = {
        "status": "applied_to_successor",
        "source_handoff": rework.get("source_handoff"),
        "successor_handoff": source,
        "diagnostic_event_id": saved.get("diagnostic_event_id"),
        "receipt_sha256": saved.get("receipt_sha256"),
        "review_context_sha256": saved.get("context_sha256"),
    }
    applied = (
        rework.get("approach_review_sha256") == saved.get("receipt_sha256")
        and rework.get("approach_diagnostic_event_id") == saved.get("diagnostic_event_id")
        and rework.get("approach_review_context_sha256") == saved.get("context_sha256")
        and "CTO changed approach: " + saved.get("next_approach", "")
        in prior["task"]["constraints"]
        and any(
            e["kind"] == "member_rework_assigned"
            and e["handoff"] == source
            and e["actor"] == organization["teams"][tid]["lead"]
            and e["root_room"] == rid
            and e["team_room"] == organization["teams"][tid]["room"]
            and set(
                [
                    rework.get("source_handoff"),
                    saved.get("diagnostic_event_id"),
                    saved.get("receipt_sha256"),
                ]
            )
            <= set(e["references"])
            and (e.get("details") or {}).get("approach_review_applied") == applied_record
            for e in organization["events"]
        )
    )
    if (
        saved.get("by") != organization["owner"]
        or saved.get("receipt_sha256")
        != digest({k: v for k, v in saved.items() if k != "receipt_sha256"})
        or saved.get("diagnostic_event_id") != context["diagnostic_event"]["id"]
        or not applied
        and saved.get("context_sha256") != context["context_sha256"]
    ):
        raise ValueError(
            "Stale/missing current member approach review; inspect and resume explicitly before successor creation"
        )
    return saved


def _review_approach(rid, by, receipt):
    context = approach_review_context(rid, by)
    required = {"version", "diagnostic_event_id", "context_sha256", "next_approach", "inspection"}
    if not isinstance(receipt, dict) or set(receipt) != required:
        raise ValueError("Explicit current approach review and new approach required before resume")
    if (
        type(receipt["version"]) is not int
        or receipt["version"] != 1
        or receipt["diagnostic_event_id"] != context["diagnostic_event"]["id"]
        or receipt["context_sha256"] != context["context_sha256"]
    ):
        raise ValueError("Stale/wrong approach diagnostic or current evidence context")
    _note(receipt["next_approach"])
    normalize = lambda value: " ".join(value.split()).casefold()
    if normalize(receipt["next_approach"]) in {
        normalize(v) for v in context["previous_approaches"]
    }:
        raise ValueError("New approach must differ from the recorded unchanged approach")
    inspection = _inspection_module().validate_member(
        receipt["inspection"], context["goal_inspection_context"], False
    )
    checks = {check["requirement"]: check for check in inspection["checks"]}
    if any(checks[finding["requirement"]]["passed"] for finding in inspection["findings"]):
        raise ValueError("Approach review must identify unresolved current inspected requirements")
    saved = copy.deepcopy(receipt)
    saved.update(by=by, at=storage.now_iso())
    saved["receipt_sha256"] = digest(saved)
    return saved


@controlled
def resume_goal(rid, by, note, approach_review=None, user_answer=None, answer_to=None):
    current = _root(rid)[1]
    if (
        not strict(current["policy"])
        and "options" not in current["policy"]
        and current.get("approach_review", {}).get("state") != "pending"
    ):
        return _legacy_resume_goal(rid, by, note)
    with storage.transaction():
        root, org = _root(rid)
        _note(note)
        if org["status"] == "needs_user" and _user_authority(org["policy"]):
            _actor(org, by, "user")
            answer = next(
                (e for e in org.get("user_directives", []) if e["id"] == user_answer), None
            )
            if (
                not org.get("pending_question")
                or not answer
                or answer.get("reply_to") != org["pending_question"]
                or answer["by"] != by
            ):
                raise ValueError("User answer must reference the pending question")
            _budget(
                org, {"dispatches": 0, "max_dispatches": org["policy"]["limits"]["max_dispatches"]}
            )
            question = next(e for e in org["events"] if e["id"] == org["pending_question"])
            reset = None
            if question.get("details", {}).get("reason_code") == "consecutive_failure_limit":
                tid = question["details"]["team"]
                reset = {
                    "team": tid,
                    "before": _reset_failures(org["teams"][tid], ("team", "member")),
                    "after": {"team_consecutive_failures": 0, "member_consecutive_failures": 0},
                }
            # The answered CTO question is closed in decisions so that the
            # same question raised again later is a new request.
            for saved in org.get("decisions", []):
                if (
                    saved.get("target") == "user"
                    and saved.get("event_id") == question["id"]
                    and not saved.get("answered")
                ):
                    saved.update(
                        answered=True,
                        answer={"directive_id": user_answer, "by": by, "at": storage.now_iso()},
                    )
            # Answering a runtime question does not perform the required CTO
            # approach review, nor consume a reallocation/stop directive.
            org["status"] = (
                "needs_cto"
                if org.get("approach_review", {}).get("state") == "pending"
                else "active"
            )
            org.pop("pending_question", None)
            _event(
                rid,
                root,
                "goal_resumed",
                by,
                note,
                refs=[user_answer, question["id"]],
                details={
                    "budget_reset": False,
                    "quality_decision": "not_performed",
                    **({"failure_counter_reset": reset} if reset else {}),
                },
            )
            sid = root["context"].get("host_session")
            if sid:
                from . import host_protocol as host

                state = host._read(sid)
                state["status"] = "ready"
                host._save(sid, state)
            return {"status": org["status"], "room": rid}
        _actor(org, by, "cto")
        if by != org["owner"]:
            raise ValueError("Only assigned CTO can resume")
        if org["status"] == "active":
            if answer_to is not None:
                validate_cto_answer(rid, by, answer_to)
            return {"status": "existing"}
        if org["status"] != "needs_cto":
            raise ValueError("User decision requires a new authorized goal; no automatic resume")
        _budget(org, {"dispatches": 0, "max_dispatches": org["policy"]["limits"]["max_dispatches"]})
        details = None
        refs = []
        answer_team = None
        if org.get("approach_review", {}).get("state") == "pending":
            if answer_to is not None:
                raise ValueError("Approach resume requires approach_review, not answer_to")
            saved = _review_approach(rid, by, approach_review)
            org["approach_review"].update(state="resumed", receipt=saved)
            details = {
                "approach_review": saved,
                "quality_decision": "not_performed",
                "budget_reset": False,
            }
            refs = [saved["diagnostic_event_id"], saved["receipt_sha256"]]
        elif approach_review is not None:
            raise ValueError("No pending approach diagnostic to resume")
        else:
            question = validate_cto_answer(rid, by, answer_to)
            answer = {
                "question_id": answer_to,
                "team": question["team"],
                "answer": note,
                "by": by,
                "at": storage.now_iso(),
            }
            saved = next(q for q in org["decisions"] if q.get("event_id") == answer_to)
            saved.update(answered=True, answer=answer)
            details = {**answer, "quality_decision": "not_performed", "budget_reset": False}
            refs = [answer_to]
            answer_team = question["team"]
        org["status"] = "active"
        _event(rid, root, "goal_resumed", by, note, team=answer_team, refs=refs, details=details)
        return {"status": "active"}


def report_goal(rid):
    root, org = _root(rid)
    fresh = False
    issues = []
    try:
        evidence = _integration(root, org)
        fresh = evidence["passed"] and org.get("integration", {}).get("evidence") == evidence
        if org["status"] == "accepted":
            _inspection_module().require_saved_goal(root, org)
    except (ValueError, OSError) as exc:
        fresh = False
        issues.append(str(exc))
    members = {}
    # Work done by a judgment-tier member is not evidence about small models; count it apart.
    # "assigned" counts every member assignment in the Room record, replaced ones included;
    # "current" lists the active member handoffs and "accepted" counts those the lead accepted.
    member_tiers = {tier: {"assigned": 0, "accepted": 0, "current": []} for tier in MEMBER_TIERS}
    for event in org["events"]:
        if event["kind"] in ("member_assigned", "member_rework_assigned"):
            tier = (event.get("details") or {}).get("member_tier", "small")
            member_tiers[tier]["assigned"] += 1
    for tid, team in org["teams"].items():
        members[tid] = {}
        for hid in team["children"]:
            state = _read(hid)
            rt = state["execution"]["cto"].get("runtime") or {}
            review = state.get("internal_review") or {}
            tier = member_tiers[state["execution"]["hierarchy"].get("member_tier", "small")]
            tier["current"].append(hid)
            if review.get("outcome") == "accepted":
                tier["accepted"] += 1
            members[tid][hid] = {
                "peer": state["handoff"]["to"],
                "state": state["handoff"]["status"],
                "attempt_id": rt.get("attempt_id"),
                "runtime_state": rt.get("state"),
                "internal_outcome": review.get("outcome"),
                "public_reason": review.get("reason"),
                "evidence": review.get("proof"),
                "inspection": review.get("inspection"),
            }
    allocation_current = False
    try:
        _allocation_module().require_accepted(org)
        allocation_current = True
    except (ValueError, KeyError, TypeError) as exc:
        issues.append(str(exc))
    return {
        "room": rid,
        "goal": org["task"]["description"],
        "status": org["status"],
        "accepted": org["status"] == "accepted" and fresh and allocation_current,
        "evidence_current": fresh,
        "members": members,
        "member_tiers": member_tiers,
        "integration": org.get("integration"),
        "teams": org["teams"],
        "dispatches": org["dispatches"],
        "allocation": _allocation_module().context(org),
        "approach_review": copy.deepcopy(org.get("approach_review")),
        "limits": org["policy"]["limits"],
        "decisions": org.get("decisions", []),
        "events": org["events"],
        "issues": issues,
        "requirements": ["KJ-%03d" % i for i in range(1, 11)],
    }


def cmd_org(args):
    try:
        payload = None
        inspection = None
        if getattr(args, "inspection", None):
            with open(args.inspection, encoding="utf-8") as stream:
                inspection = yaml.safe_load(stream)
        if getattr(args, "file", None):
            with open(args.file, encoding="utf-8") as stream:
                payload = yaml.safe_load(stream)
        action = args.org_command
        if action == "prepare":
            with open(args.policy, encoding="utf-8") as stream:
                policy = yaml.safe_load(stream)
            result = prepare_goal(payload, policy, args.by)
        elif action == "allocation-review":
            result = review_allocation(args.room, args.team, args.by, payload, args.note)
        elif action == "reallocate":
            result = reallocate(args.room, args.by, payload, args.note)
        elif action == "delegate":
            result = delegate(args.room, args.team, args.by, payload)
        elif action == "execute":
            result = execute_member(args.handoff, args.by, allow_live=args.allow_live)
        elif action == "inspect-member":
            result = member_review_context(args.handoff, args.by)
        elif action == "review":
            result = review_member(args.handoff, args.by, args.accept, args.note, inspection)
        elif action == "revise-composition":
            result = revise_composition(args.room, args.team, args.by, args.note, inspection)
        elif action == "inspect-team":
            result = team_review_context(args.room, args.team, args.by)
        elif action == "submit":
            result = submit_team(args.room, args.team, args.by, args.note, inspection)
        elif action == "inspect-goal":
            result = goal_review_context(args.room, args.by)
        elif action == "inspect-approach":
            result = approach_review_context(args.room, args.by)
        elif action == "evaluate":
            result = evaluate_goal(args.room, args.by, args.note, args.rework_team, inspection)
        elif action == "rework-team":
            result = rework_team(args.room, args.team, args.by)
        elif action == "brief":
            result = brief_team(args.room, args.team, args.by)
        elif action == "escalate":
            result = escalate(args.room, args.by, args.note, args.team)
        elif action == "resume":
            result = resume_goal(
                args.room, args.by, args.note, payload, answer_to=getattr(args, "answer_to", None)
            )
        elif action == "notifications":
            from .resource_reporting import pending

            result = {
                "notifications": pending(args.room),
                "user_channel_delivery": "requires connected trusted host; pending is not delivered",
            }
        elif action == "report":
            result = report_goal(args.room)
        else:
            raise ValueError("Unknown hierarchy action")
        print(yaml.safe_dump(result, sort_keys=False, allow_unicode=True))
        return (
            2
            if result.get("status") == "integration_failed" or result.get("state") == "failed"
            else 0
        )
    except (HierarchyStopped, ValueError, OSError, KeyError, TypeError, yaml.YAMLError) as exc:
        print("Error: " + str(exc), file=sys.stderr)
        return 2


def _legacy_resume_goal(rid, by, note):
    with storage.transaction():
        root, org = _root(rid)
        _actor(org, by, "cto")
        _note(note)
        if by != org["owner"]:
            raise ValueError("Only assigned CTO can resume")
        if org["status"] == "active":
            return {"status": "existing"}
        if org["status"] != "needs_cto":
            raise ValueError("User decision requires a new authorized goal; no automatic resume")
        _budget(org, {"dispatches": 0, "max_dispatches": org["policy"]["limits"]["max_dispatches"]})
        org["status"] = "active"
        _event(rid, root, "goal_resumed", by, note)
        return {"status": "active"}
