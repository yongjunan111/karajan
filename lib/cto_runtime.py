"""Small worker adapter seam, durable result collection and independent file checks.

Providers implement execute(work_order, attempt_id). CLI workers require explicit
opt-in; default execution remains disabled and no provider discovery occurs.
"""

import copy
from .hierarchy_sequence import HierarchyStopped
import hashlib
import os
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Protocol

import yaml

from . import storage
from .cto import check_budget, reserve_dispatch
from .validators import validate_slug


class WorkerAdapter(Protocol):
    def execute(self, work_order: dict, attempt_id: str) -> dict: ...


class DisabledAdapter:
    def execute(self, work_order, attempt_id):
        raise ValueError("Worker adapter is disabled; configure an explicitly authorized adapter")


def artifact_path(cwd, relative):
    if (
        not isinstance(relative, str)
        or not relative
        or Path(relative).is_absolute()
        or ".." in Path(relative).parts
    ):
        raise ValueError("Artifact path must be relative to execution cwd without traversal")
    root = Path(cwd)
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Execution cwd must be a regular directory")
    # Reject symlinks in the root ancestry and artifact chain, including final file.
    for path in [root, *root.parents]:
        if path.is_symlink():
            raise ValueError("Execution path contains a symlink")
    target = root / relative
    for path in [target, *target.parents]:
        if path == root:
            break
        if path.is_symlink():
            raise ValueError("Artifact path contains a symlink")
    return target


class OfflineFixtureAdapter:
    """Explicit test fixture producer. Never reports itself as AI work."""

    def __init__(self, files):
        if not isinstance(files, dict) or not files:
            raise ValueError("offline-fixture requires a files mapping")
        self.files = files

    def execute(self, work_order, attempt_id):
        paths = []
        for relative, content in self.files.items():
            if not isinstance(content, str):
                raise ValueError("fixture contents must be text")
            target = artifact_path(work_order["cwd"], relative)
            # The fixture may create new files; never overwrite existing user files.
            if not target.parent.is_dir():
                raise ValueError("Artifact parent must already exist")
            with target.open("x", encoding="utf-8") as stream:
                stream.write(content)
            paths.append(relative)
        return {
            "status": "success",
            "exit_code": 0,
            "artifacts": paths,
            "summary": "Offline fixture producer (not a model)",
            "attempt_id": attempt_id,
            "descendants": {
                "observed": True,
                "seen": 0,
                "stopped": [],
                "remaining": [],
                "final_sample": "not_applicable",
                "coverage": "no subprocess spawned",
            },
        }


def adapter_from_config(config=None, *, allow_live=False):
    config = config or {}
    if not isinstance(config, dict):
        raise ValueError("Adapter config must be a mapping")
    kind = config.get("kind", "disabled")
    if kind == "disabled":
        return DisabledAdapter()
    if kind == "offline-fixture" and config.get("enabled") is True:
        return OfflineFixtureAdapter(config.get("files"))
    if kind == "cli":
        from .cli_worker import CLIWorkerAdapter

        return CLIWorkerAdapter(config, allow_live=allow_live)
    raise ValueError("Unsupported/disabled adapter kind")


class ContractValidationError(ValueError):
    def __init__(self, message, diagnostics):
        super().__init__(message)
        self.diagnostics = diagnostics


def validate_checks(checks, criteria, validations):
    if not isinstance(checks, list) or not checks:
        raise ValueError("evidence_checks must cover every criterion and validation")
    covered = {"criterion": set(), "validation": set()}
    for item in checks:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            raise ValueError("Each evidence check requires a relative artifact path")
        path = Path(item["path"])
        if not item["path"] or path.is_absolute() or ".." in path.parts:
            raise ValueError("Evidence check path must be relative without traversal")
        if set(item) - {"path", "contains", "sha256", "criterion", "validation", "must_address"}:
            raise ValueError("Unknown evidence check field")
        if not any(key in item for key in ("contains", "sha256")):
            raise ValueError("Evidence check requires contains or sha256 assertion")
        if "contains" in item and (not isinstance(item["contains"], str) or not item["contains"]):
            raise ValueError("contains assertion must be non-empty text")
        if "sha256" in item and (
            not isinstance(item["sha256"], str)
            or len(item["sha256"]) != 64
            or any(c not in "0123456789abcdef" for c in item["sha256"])
        ):
            raise ValueError("sha256 assertion must be 64 lowercase hex characters")
        for key, items in [("criterion", criteria), ("validation", validations)]:
            index = item.get(key)
            if index is not None:
                if type(index) is not int or not 1 <= index <= len(items):
                    raise ValueError(f"{key} evidence index is out of range")
                covered[key].add(index)
    missing = []
    missing_requirements = {}
    for key, items in [("criterion", criteria), ("validation", validations)]:
        indices = sorted(set(range(1, len(items) + 1)) - covered[key])
        if indices:
            missing_requirements[key] = [{"index": i, "requirement": items[i - 1]} for i in indices]
            missing.append(f"{key}: " + ", ".join(f"{i} ({items[i - 1]})" for i in indices))
    if missing:
        raise ContractValidationError(
            "Missing evidence checks; " + "; ".join(missing),
            {
                "kind": "coverage",
                "field_path": "evidence_checks",
                "missing_requirements": missing_requirements,
            },
        )
    return copy.deepcopy(checks)


def _load(handoff_id):
    from .handoffs import _load_handoff_with_room

    validate_slug(handoff_id, "handoff_id")
    state, room = _load_handoff_with_room(handoff_id)
    if not isinstance((state.get("execution") or {}).get("cto"), dict):
        raise ValueError("Task is not managed by the CTO harness")
    return state, room, state["execution"]["cto"]


def execute(handoff_id, adapter=None, *, actor=None):
    adapter = adapter or DisabledAdapter()
    # Disabled means no state change and no budget consumption.
    if isinstance(adapter, DisabledAdapter):
        raise ValueError("Worker adapter is disabled; no execution was attempted")
    initial, _, initial_cto = _load(handoff_id)
    existing = initial_cto.get("runtime")
    if existing:
        return {"status": "existing", "runtime": existing}
    if initial.get("execution", {}).get("hierarchy"):
        from .hierarchy import require_strict_members

        require_strict_members(initial["execution"]["hierarchy"]["root"])
    if hasattr(adapter, "preflight"):
        adapter.preflight()
    with storage.transaction():
        state, room, cto = _load(handoff_id)
        previous = cto.get("runtime")
        if previous:
            # Do not automatically retry even a failed/uncertain invocation.
            return {"status": "existing", "runtime": previous}
        if state["handoff"]["status"] != "open":
            raise ValueError("Only an open handoff can start a new adapter invocation")
        lifecycle = room.get("lifecycle") or {}
        if lifecycle.get("blocker_summary") or lifecycle.get("blocked_by"):
            raise ValueError("Room is blocked; CTO/user decision required")
        profile = None
        if state["execution"].get("hierarchy"):
            from .hierarchy import require_control, reserve_member

            require_control(state)
            profile = reserve_member(state, actor)
        check_budget(state)
        attempt_id = uuid.uuid4().hex
        cto["runtime"] = {
            "state": "started",
            "attempt_id": attempt_id,
            "started_at": storage.now_iso(),
            "preflight": copy.deepcopy(getattr(adapter, "identity", None)),
            "inspection_projection_version": 2,
        }
        reserve_dispatch(state, adapter_reservation=True)
        from .handoffs import cmd_handoff_claim

        cmd_handoff_claim(
            SimpleNamespace(handoff_id=handoff_id, by=state["handoff"]["to"], quiet=True)
        )
        order = {
            "handoff_id": handoff_id,
            "cwd": room["context"]["execution_cwd"],
            "peer": state["handoff"]["to"],
            "task": copy.deepcopy(state["task"]),
            "worker_profile": profile,
            "execution": copy.deepcopy(state["execution"]),
            "remaining_seconds": max(
                0,
                int(
                    cto["limits"]["max_minutes"] * 60
                    - (
                        datetime.now(timezone.utc) - datetime.fromisoformat(cto["prepared_at"])
                    ).total_seconds()
                ),
            ),
        }
    # A process death here leaves started; resume observes it and never re-executes.
    budget_error = None
    unproven_stop = None
    try:
        result = adapter.execute(order, attempt_id)
        if not isinstance(result, dict):
            raise ValueError("Adapter returned a non-mapping result")
        # Result is untrusted. Verify separately before completion/approval.
        yaml.safe_dump(result)
        failure = (
            None
            if result.get("status") == "success"
            and type(result.get("exit_code")) is int
            and result["exit_code"] == 0
            else "Worker returned failure or invalid exit status"
        )
    except Exception as exc:
        from .resource_budget import BudgetExhausted

        budget_error = exc if isinstance(exc, BudgetExhausted) else None
        # S11 (XR5): an adapter exception tagged stop_unproven means the owned
        # process stop could not be proven. That is retained uncertainty: the
        # attempt stays started, is never a failed/returned result, and the
        # exception propagates so the runner ends without acceptance or retry.
        unproven_stop = exc if getattr(exc, "stop_unproven", False) is True else None
        result = None
        failure = f"{type(exc).__name__}: {exc}"
    with storage.transaction():
        state, room, cto = _load(handoff_id)
        if cto["runtime"]["attempt_id"] != attempt_id or cto["runtime"]["state"] != "started":
            raise ValueError("Attempt changed during execution; result not applied")
        if unproven_stop is not None:
            cto["runtime"].update(
                {
                    "state": "started",
                    "result": None,
                    "error": failure,
                    "stop_unproven": {
                        "error": failure,
                        "observed_at": storage.now_iso(),
                        "terminal_result": False,
                        "retry_permitted": False,
                    },
                }
            )
        else:
            cto["runtime"].update(
                {
                    "state": "failed" if failure else "returned",
                    "result": result,
                    "error": failure,
                    "returned_at": storage.now_iso(),
                }
            )
        storage.write_state(storage.handoff_path(handoff_id), state)
        if state["execution"].get("hierarchy"):
            from .hierarchy import observe_member

            observe_member(state)
        if budget_error is not None:
            cto["runtime"]["budget_exhaustion"] = copy.deepcopy(budget_error.details)
            storage.write_state(storage.handoff_path(handoff_id), state)
        collected = copy.deepcopy(cto["runtime"])
    if budget_error is not None:
        raise budget_error
    if unproven_stop is not None:
        raise unproven_stop
    return collected


def _inspect(state, room):
    from .handoffs import _contract_snapshot, _contract_digest

    cto = state["execution"]["cto"]
    runtime = cto.get("runtime") or {}
    result = runtime.get("result") or {}
    if (
        runtime.get("state") != "returned"
        or result.get("status") != "success"
        or type(result.get("exit_code")) is not int
        or result.get("exit_code") != 0
    ):
        raise ValueError("No successful collected worker result; verification blocked")
    if result.get("attempt_id") != runtime.get("attempt_id"):
        raise ValueError("Worker result belongs to another attempt")
    artifacts = result.get("artifacts")
    if not isinstance(artifacts, list) or any(not isinstance(x, str) for x in artifacts):
        raise ValueError("Worker must return artifact paths")
    if state["execution"].get("hierarchy"):
        from .hierarchy import _active, _allocation_module

        marker, root, organization, team = _active(state)
        _allocation_module().require_accepted(organization)
        approved = set(marker["owned_files"]) & set(team["owned_files"])
        outside = sorted(set(artifacts) - approved)
        if outside:
            raise ValueError(
                "Returned artifacts outside approved member ownership: " + ", ".join(outside)
            )
        for path in artifacts:
            artifact_path(room["context"]["execution_cwd"], path)
    checks = validate_checks(
        cto.get("evidence_checks"),
        state["task"]["acceptance_criteria"],
        state["task"]["validation"],
    )
    snapshot = _contract_snapshot(state, room)
    if snapshot["room_acceptance"]:
        raise ValueError(
            "Room acceptance needs explicit CTO contract integration; cannot auto-verify"
        )
    must_covered = set()
    records = []
    for check in checks:
        if check["path"] not in artifacts:
            raise ValueError(f"Worker omitted required artifact: {check['path']}")
        target = artifact_path(room["context"]["execution_cwd"], check["path"])
        if not target.is_file():
            raise ValueError(f"Artifact is missing: {check['path']}")
        content = target.read_bytes()
        digest = hashlib.sha256(content).hexdigest()
        if "contains" in check and check["contains"].encode() not in content:
            raise ValueError(f"Artifact assertion failed: {check['path']}")
        if "sha256" in check and check["sha256"] != digest:
            raise ValueError(f"Artifact hash assertion failed: {check['path']}")
        must = check.get("must_address")
        if must is not None:
            if type(must) is not int or not 1 <= must <= len(snapshot["must_address"]):
                raise ValueError("must_address check is out of range")
            must_covered.add(must)
        records.append({**check, "actual_sha256": digest, "size": len(content), "passed": True})
    if must_covered != set(range(1, len(snapshot["must_address"]) + 1)):
        raise ValueError(
            "Rework feedback is not covered by evidence checks; CTO must supply revised checks"
        )
    return {"contract_sha256": _contract_digest(snapshot), "records": records}


def verify(handoff_id, reviewer):
    from .handoffs import cmd_handoff_complete, _enforce_review_authority

    with storage.transaction():
        state, room, cto = _load(handoff_id)
        _enforce_review_authority(state, reviewer, "verify")
        if state["handoff"]["status"] not in ("claimed", "completed") or (
            state.get("review") or {}
        ).get("outcome"):
            raise ValueError("Only pending, unreviewed adapter results can be verified")
        evidence = _inspect(state, room)
        evidence.update({"verified_by": reviewer, "verified_at": storage.now_iso()})
        cto["verification"] = evidence
        storage.write_state(storage.handoff_path(handoff_id), state)
        if state["handoff"]["status"] == "claimed":
            covers = {
                "task_criterion_covers": [],
                "validation_covers": [],
                "must_address_covers": [],
            }
            for record in evidence["records"]:
                text = f"{record['path']} sha256={record['actual_sha256']}; assertion passed"
                for key, attr in [
                    ("criterion", "task_criterion_covers"),
                    ("validation", "validation_covers"),
                    ("must_address", "must_address_covers"),
                ]:
                    if record.get(key):
                        covers[attr].append(f"{record[key]}:{text}")
            result = cto["runtime"]["result"]
            cmd_handoff_complete(
                SimpleNamespace(
                    handoff_id=handoff_id,
                    by=state["handoff"]["to"],
                    summary=result.get("summary") or "Worker returned verified artifacts",
                    files=result["artifacts"],
                    verifications=[f"{r['path']}: assertion passed" for r in evidence["records"]],
                    risks=result.get("risks") or [],
                    **covers,
                )
            )
        return evidence


def require_verified(state, room):
    if not (state.get("execution") or {}).get("cto"):
        return
    cto = state["execution"]["cto"]
    stored = cto.get("verification")
    if not stored or stored.get("verified_by") != cto["reviewer"]:
        raise ValueError("Independent CTO artifact verification is required before approval")
    current = _inspect(state, room)
    if current["contract_sha256"] != stored.get("contract_sha256") or current[
        "records"
    ] != stored.get("records"):
        raise ValueError(
            "Artifact or contract changed after verification; re-verify before approval"
        )


def report(handoff_id):
    state, room, cto = _load(handoff_id)
    review = state.get("review") or {}
    runtime = cto.get("runtime") or {}
    verified = bool(cto.get("verification"))
    current = False
    if verified:
        try:
            require_verified(state, room)
            current = True
        except ValueError:
            pass
    return {
        "handoff": handoff_id,
        "status": state["handoff"]["status"],
        "review": review,
        "worker": state["handoff"]["to"],
        "runtime": runtime,
        "verification": cto.get("verification"),
        "evidence_current": current,
        "accepted": review.get("outcome") == "approved" and current,
        "limits": cto["limits"],
        "dispatches": cto["dispatches"],
        "rework_depth": cto["rework_depth"],
        "rework_children": state.get("rework_children") or [],
        "blocker": (room.get("lifecycle") or {}).get("blocker_summary"),
        "needs_decision": runtime.get("state") in ("started", "failed"),
    }


def cmd_task_execute(args):
    def call():
        config = None
        if args.adapter:
            with open(args.adapter, encoding="utf-8") as stream:
                config = yaml.safe_load(stream)
        return execute(
            args.handoff_id,
            adapter_from_config(config, allow_live=getattr(args, "allow_live", False)),
        )

    return _command(call)


def cmd_task_verify(args):
    return _command(lambda: verify(args.handoff_id, args.by))


def cmd_task_report(args):
    return _command(lambda: report(args.handoff_id))


def _command(call):
    try:
        result = call()
    except (HierarchyStopped, ValueError, OSError, yaml.YAMLError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    print(yaml.safe_dump(result, sort_keys=False))
    return 2 if result.get("state") == "failed" else 0


def set_checks(handoff_id, reviewer, checks):
    from .handoffs import _enforce_review_authority, _log_transition

    with storage.transaction():
        state, room, cto = _load(handoff_id)
        _enforce_review_authority(state, reviewer, "set evidence checks")
        if state["handoff"]["status"] != "open" or cto.get("runtime"):
            raise ValueError("Checks can only change before execution on an open handoff")
        validated = validate_checks(
            checks, state["task"]["acceptance_criteria"], state["task"]["validation"]
        )
        must_address = (state.get("rework") or {}).get("must_address") or []
        covered = {c.get("must_address") for c in validated if c.get("must_address") is not None}
        if covered != set(range(1, len(must_address) + 1)):
            raise ValueError("Checks must cover all rework feedback with must_address indexes")
        cto["evidence_checks"] = validated
        storage.write_state(storage.handoff_path(handoff_id), state)
        _log_transition(
            state["handoff"]["room_id"],
            handoff_id,
            reviewer,
            "evidence-checks-updated",
            "CTO supplied indexed artifact assertions",
            storage.now_iso(),
        )
        return {"status": "checks_updated", "handoff": handoff_id, "checks": validated}


def cmd_task_checks(args):
    def call():
        with open(args.checks, encoding="utf-8") as stream:
            return set_checks(args.handoff_id, args.by, yaml.safe_load(stream))

    return _command(call)
