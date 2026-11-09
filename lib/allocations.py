"""Versioned, independently reviewed team allocation before member delegation.

Public observations are authored by leads. Core checks identity, declared file
ownership, complete review scope and freshness; it cannot certify semantic quality.
"""

import copy
import hashlib
import os
import re

from . import hierarchy as org, storage
from .cto_runtime import artifact_path
from .model_paths import require_model_target
from .validators import validate_slug


BASIS_SECTIONS = (
    "목표 해석",
    "팀 구성 이유(왜 이 팀들인가)",
    "팀별 책임·경계·소유",
    "인터페이스",
    "의존",
    "수용 기준·통합 검사",
    "미결·가정",
)


def validate_basis(markdown):
    """Check the authored document's structure, never invent its judgments."""
    if not isinstance(markdown, str) or not markdown.strip():
        raise ValueError("CTO allocation basis_markdown is required")
    sections, bodies, fence = [], [], None
    for line in markdown.splitlines():
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
        if fence:
            if re.fullmatch(
                r" {0,3}" + re.escape(fence[0]) + "{" + str(len(fence)) + r",}\s*", line
            ):
                fence = None
            elif bodies:
                bodies[-1].append(line)
            continue
        if marker:
            fence = marker[1]
            continue
        heading = re.match(r"^ {0,3}##(?:\s+|$)(.*)$", line)
        if heading:
            sections.append(heading[1].strip())
            bodies.append([])
        elif bodies:
            bodies[-1].append(line)
    if (
        fence
        or tuple(sections) != BASIS_SECTIONS
        or any(not "\n".join(body).strip() for body in bodies)
    ):
        raise ValueError("Allocation basis requires the seven ordered ## sections with content")
    return markdown


def store_basis(rid, version, markdown):
    """Publish one immutable version inside the caller's Room transaction."""
    validate_basis(markdown)
    path = os.path.join(storage.room_dir(rid), f"allocation-basis-v{version}.md")
    if os.path.lexists(path):
        raise ValueError("Allocation basis version already exists; preserve historical bytes")
    storage.safe_write_text(storage.room_dir(rid), path, markdown)
    return {
        "version": version,
        "path": path,
        "sha256": hashlib.sha256(markdown.encode("utf-8")).hexdigest(),
    }


def basis_document(organization):
    ref = organization.get("basis_ref")
    if not isinstance(ref, dict) or set(ref) != {"version", "path", "sha256"}:
        raise ValueError("Current allocation basis reference is missing")
    if type(ref["version"]) is not int or ref["version"] != organization["allocation"]["version"]:
        raise ValueError("Stale allocation basis version")
    if not isinstance(ref["path"], str):
        raise ValueError("Invalid allocation basis path")
    relative = os.path.relpath(ref["path"], storage.ROOMS_DIR)
    parts = relative.split(os.sep)
    if (
        len(parts) != 2
        or parts[1] != f"allocation-basis-v{ref['version']}.md"
        or ref["path"] != os.path.join(storage.ROOMS_DIR, relative)
    ):
        raise ValueError("Allocation basis must name its versioned Room document")
    validate_slug(parts[0], "basis Room")
    try:
        with storage.transaction() as transaction:
            raw = transaction.read_bytes(ref["path"])
        if hashlib.sha256(raw).hexdigest() != ref["sha256"]:
            raise ValueError("Allocation basis content changed outside versioned reallocation")
        markdown = raw.decode("utf-8")
    except (OSError, UnicodeError) as exc:
        raise ValueError("Allocation basis document is unreadable") from exc
    validate_basis(markdown)
    return {**copy.deepcopy(ref), "markdown": markdown}


def validate_basis_review(organization, review):
    if not isinstance(review, dict) or set(review) != {"version", "path", "sha256", "observation"}:
        raise ValueError(
            "Allocation review must cite the basis version, path, hash and authored observation"
        )
    if type(review["version"]) is not int or any(
        review[key] != value for key, value in organization["basis_ref"].items()
    ):
        raise ValueError("Stale allocation basis review")
    org._note(review["observation"])


def snapshot(organization):
    return {
        "goal": copy.deepcopy(organization["task"]),
        "owner": organization["owner"],
        "teams": {
            tid: {
                key: copy.deepcopy(team[key])
                for key in (
                    "lead",
                    "task",
                    "covers_goal",
                    "depends_on",
                    "owned_files",
                    *(["role_spec"] if "role_spec" in team else []),
                )
            }
            for tid, team in organization["teams"].items()
        },
        "interfaces": copy.deepcopy(organization["interfaces"]),
        "integration_checks": copy.deepcopy(organization["integration_checks"]),
        **(
            {"basis_ref": copy.deepcopy(organization["basis_ref"])}
            if "basis_ref" in organization
            else {}
        ),
    }


def validate(organization, cwd):
    teams = organization["teams"]
    for team in teams.values():
        org._note(team["task"]["scope"])
        paths = org._texts(team.get("owned_files"), "team owned_files", True)
        if len(paths) != len(set(paths)):
            raise ValueError("Duplicate team owned_files")
        for path in paths:
            target = artifact_path(cwd, path)
            require_model_target(target, cwd)
            if os.path.relpath(target, cwd) != path:
                raise ValueError("Team ownership requires canonical relative paths")
    interfaces = organization.get("interfaces")
    if not isinstance(interfaces, list):
        raise ValueError("Explicit shared interfaces list is required (empty when none)")
    names = set()
    for index, interface in enumerate(interfaces):
        if not isinstance(interface, dict) or set(interface) != {
            "name",
            "owner",
            "consumers",
            "contract",
        }:
            raise ValueError("Interface requires name, owner, consumers and contract")
        validate_slug(interface["name"], "interface name", field_path=f"interfaces[{index}].name")
        if interface["name"] in names or interface["owner"] not in teams:
            raise ValueError("Duplicate interface or unknown interface owner")
        names.add(interface["name"])
        org._note(interface["contract"])
        consumers = interface["consumers"]
        if not isinstance(consumers, list) or len(consumers) != len(set(consumers)):
            raise ValueError("Interface consumers must be unique team IDs")
        for consumer in consumers:
            if consumer not in teams or consumer == interface["owner"]:
                raise ValueError("Unknown/self interface consumer")
            if interface["owner"] not in teams[consumer]["depends_on"]:
                raise ValueError("Interface consumer must declare its owner dependency")
    for check in organization["integration_checks"]:
        for reference in [check] + ([check["equals"]] if "equals" in check else []):
            if reference["path"] not in teams[reference["team"]]["owned_files"]:
                raise ValueError("Integration artifact is outside declared team ownership")


def initial(organization, cwd):
    validate(organization, cwd)
    view = snapshot(organization)
    organization["allocation"] = {
        "version": 1,
        "sha256": org.digest(view),
        "snapshot": view,
        "reviews": {},
        "history": [],
        "previous_sha256": None,
        "resolves": [],
    }


def current(organization):
    allocation = organization.get("allocation")
    if (
        not allocation
        or org.digest(snapshot(organization)) != allocation["sha256"]
        or org.digest(allocation["snapshot"]) != allocation["sha256"]
    ):
        raise ValueError("Allocation missing or changed outside versioned reallocation")
    if "options" in organization["policy"]:
        basis_document(organization)
    return allocation


def file_conflicts(organization):
    owners = {}
    for tid, team in organization["teams"].items():
        for path in team["owned_files"]:
            owners.setdefault(path, []).append(tid)
    return {path: teams for path, teams in owners.items() if len(teams) > 1}


def conflicts(allocation):
    return [item for review in allocation["reviews"].values() for item in review["conflicts"]]


def declines(allocation):
    return [
        {
            "id": f"v{allocation['version']}-{tid}-decline",
            "team": tid,
            **copy.deepcopy(review["decline"]),
        }
        for tid, review in allocation["reviews"].items()
        if review["outcome"] == "decline"
    ]


def unresolved(organization):
    allocation = current(organization)
    resolved = {ref for old in [allocation, *allocation["history"]] for ref in old["resolves"]}
    resolved.update(organization.get("directive_resolutions", {}))
    return [
        *conflicts(allocation),
        *declines(allocation),
        *[
            d
            for d in org.directives_for(organization)
            if d["target"]["scope"] == "cto" and d["id"] not in resolved
        ],
    ]


def require_accepted(organization):
    allocation = current(organization)
    if file_conflicts(organization):
        raise ValueError("Declared team file ownership overlaps; allocation remains unresolved")
    if conflicts(allocation):
        raise ValueError(
            "Allocation conflicts require CTO reallocation and independent confirmation"
        )
    for tid, team in organization["teams"].items():
        review = allocation["reviews"].get(tid, {})
        if (
            review.get("outcome") != "accept"
            or review.get("allocation_sha256") != allocation["sha256"]
            or review.get("version") != allocation["version"]
            or review.get("by") != team["lead"]
            or review.get("receipt_sha256")
            != org.digest({key: value for key, value in review.items() if key != "receipt_sha256"})
        ):
            raise ValueError(
                "Independent allocation review missing/current confirmation required: " + tid
            )
        if "options" in organization["policy"]:
            validate_basis_review(organization, review.get("basis_review"))
    return allocation


def context(organization):
    try:
        allocation = current(organization)
    except (ValueError, KeyError, TypeError) as exc:
        return {
            "status": "unreviewed_or_invalid",
            "error": str(exc),
            "pending_leads": list(organization["teams"]),
        }
    # These are freshness bindings, never authored observations or approvals.
    # Use exactly the same snapshot and serialization as review() below.
    bindings = {
        tid: {
            "team_sha256": org.digest(team),
            "version": allocation["version"],
            "allocation_sha256": allocation["sha256"],
            **({"role_spec_sha256": org.digest(team["role_spec"])} if "role_spec" in team else {}),
        }
        for tid, team in allocation["snapshot"]["teams"].items()
    }
    return {
        **copy.deepcopy(allocation),
        "team_digest_bindings": bindings,
        **(
            {"basis_document": basis_document(organization)}
            if "options" in organization["policy"]
            else {}
        ),
        "declared_file_conflicts": file_conflicts(organization),
        "pending_leads": [
            tid
            for tid in organization["teams"]
            if allocation["reviews"].get(tid, {}).get("outcome") != "accept"
        ],
        "unresolved_conflicts": copy.deepcopy(conflicts(allocation)),
        "unresolved_declines": declines(allocation),
    }


@org.controlled
def review(rid, tid, by, receipt, note):
    with storage.transaction():
        root, organization = org._root(rid)
        team = organization["teams"][tid]
        org._lead(organization, team, by)
        org._note(note)
        if organization["status"] != "active":
            raise ValueError("Goal paused; allocation review cannot accept unresolved decisions")
        allocation = current(organization)
        if (
            "options" not in organization["policy"]
            and isinstance(receipt, dict)
            and receipt.get("outcome") == "decline"
        ):
            raise ValueError("Allocation decline requires an explicit options policy")
        fields = {"version", "allocation_sha256", "outcome", "checks", "conflicts"}
        if "options" in organization["policy"]:
            fields.update(("capacity_review", "basis_review"))
        if isinstance(receipt, dict) and receipt.get("outcome") == "decline":
            fields.add("decline")
        if not isinstance(receipt, dict) or set(receipt) != fields:
            raise ValueError(
                "Allocation review requires version, allocation_sha256, outcome, checks and conflicts"
            )
        if (
            type(receipt["version"]) is not int
            or receipt["version"] != allocation["version"]
            or receipt["allocation_sha256"] != allocation["sha256"]
        ):
            raise ValueError("Stale allocation review")
        if receipt["outcome"] not in ("accept", "conflict", "decline") or not isinstance(
            receipt["checks"], list
        ):
            raise ValueError("Invalid allocation review outcome/checks")
        checked = set()
        for check in receipt["checks"]:
            if not isinstance(check, dict) or set(check) != {
                "team",
                "team_sha256",
                "scope",
                "ownership",
                "interfaces",
                "dependencies",
            }:
                raise ValueError(
                    "Each team needs versioned scope, ownership, interface and dependency observations"
                )
            other = check["team"]
            if (
                other in checked
                or other not in allocation["snapshot"]["teams"]
                or check["team_sha256"] != org.digest(allocation["snapshot"]["teams"][other])
            ):
                raise ValueError("Duplicate/unknown/stale team allocation evidence")
            checked.add(other)
            for key in ("scope", "ownership", "interfaces", "dependencies"):
                org._note(check[key])
        if checked != set(organization["teams"]):
            raise ValueError("Lead must independently compare all actual team scopes")
        reported = receipt["conflicts"]
        if not isinstance(reported, list) or bool(reported) != (receipt["outcome"] == "conflict"):
            raise ValueError(
                "Conflict decision requires evidence; accept cannot contain unresolved conflicts"
            )
        if "options" in organization["policy"]:
            validate_basis_review(organization, receipt["basis_review"])
            capacity = receipt["capacity_review"]
            if not isinstance(capacity, dict) or set(capacity) != {
                "role_spec_sha256",
                "within_declared_capabilities",
                "reason",
                "evidence",
            }:
                raise ValueError("Declared capacity review required")
            if (
                capacity["role_spec_sha256"] != org.digest(team["role_spec"])
                or type(capacity["within_declared_capabilities"]) is not bool
            ):
                raise ValueError("Stale/invalid declared capacity review")
            org._note(capacity["reason"])
            org._note(capacity["evidence"])
            if receipt["outcome"] == "accept" and not capacity["within_declared_capabilities"]:
                raise ValueError("Outside declared capacity requires decline")
        if receipt["outcome"] == "decline":
            decline = receipt["decline"]
            if (
                not isinstance(decline, dict)
                or set(decline) != {"kind", "reason", "evidence"}
                or decline["kind"] not in ("out_of_scope", "beyond_capacity")
            ):
                raise ValueError("Decline requires kind, reason and evidence")
            org._note(decline["reason"])
            org._note(decline["evidence"])
        saved = copy.deepcopy(receipt)
        ids = set()
        for conflict in saved["conflicts"]:
            if not isinstance(conflict, dict) or set(conflict) != {
                "id",
                "teams",
                "evidence",
                "requested_change",
            }:
                raise ValueError(
                    "Conflict requires id, affected teams, evidence and requested change"
                )
            validate_slug(conflict["id"], "conflict id")
            affected = conflict["teams"]
            if (
                not isinstance(affected, list)
                or tid not in affected
                or len(affected) != len(set(affected))
                or set(affected) - set(organization["teams"])
            ):
                raise ValueError("Invalid affected conflict teams")
            if conflict["id"] in ids:
                raise ValueError("Duplicate conflict id")
            ids.add(conflict["id"])
            org._note(conflict["evidence"])
            org._note(conflict["requested_change"])
            conflict["id"] = f"v{allocation['version']}-{tid}-{conflict['id']}"
        if receipt["outcome"] == "accept" and file_conflicts(organization):
            raise ValueError("Declared file overlap cannot be accepted")
        previous = allocation["reviews"].get(tid)
        if previous:
            comparable = {key: previous[key] for key in saved}
            if comparable == saved and previous["reason"] == note:
                return {"status": "existing", "review": copy.deepcopy(previous)}
            raise ValueError(
                "Review already recorded for this version; preserve it and request reallocation"
            )
        saved.update(by=by, at=storage.now_iso(), reason=note)
        saved["receipt_sha256"] = org.digest(saved)
        allocation["reviews"][tid] = saved
        org._event(
            rid,
            root,
            {
                "accept": "allocation_reviewed",
                "conflict": "allocation_conflict_reported",
                "decline": "allocation_declined",
            }[saved["outcome"]],
            by,
            note,
            team=tid,
            handoff=team["handoff"],
            refs=[allocation["sha256"], *[c["id"] for c in saved["conflicts"]]],
            details=saved,
        )
        return {"status": saved["outcome"], "review": copy.deepcopy(saved)}


@org.controlled
def reallocate(rid, by, proposal, note):
    with storage.transaction():
        root, organization = org._root(rid)
        org._actor(organization, by, "cto")
        org._note(note)
        if by != organization["owner"]:
            raise ValueError("Only assigned CTO may reallocate")
        if organization["status"] != "active":
            raise ValueError("Goal paused; record the scoped resume decision first")
        allocation = current(organization)
        dynamic = "options" in organization["policy"]
        if not dynamic and any(team["children"] for team in organization["teams"].values()):
            raise ValueError(
                "Reallocation requires undelegated teams; in-flight scope change must escalate"
            )
        org._budget(
            organization,
            {"dispatches": 0, "max_dispatches": organization["policy"]["limits"]["max_dispatches"]},
        )
        required = {"allocation_sha256", "resolves", "changes", "interfaces", "integration_checks"}
        if dynamic:
            required.add("basis_markdown")
        if (
            not isinstance(proposal, dict)
            or not required <= set(proposal)
            or set(proposal) - required - ({"new_teams"} if dynamic else set())
        ):
            raise ValueError(
                "Reallocation requires prior hash, conflict links, changed contracts, interfaces and integration checks"
            )
        if dynamic:
            validate_basis(proposal["basis_markdown"])
        grounds = unresolved(organization) if dynamic else conflicts(allocation)
        if proposal["allocation_sha256"] != allocation["sha256"]:
            raise ValueError("Stale reallocation proposal")
        linked = proposal["resolves"]
        if (
            not grounds
            or not isinstance(linked, list)
            or len(linked) != len(set(linked))
            or set(linked) != {c["id"] for c in grounds}
        ):
            raise ValueError("Reallocation must link all actual unresolved conflict reports")
        changes = proposal["changes"]
        if not isinstance(changes, list) or not (
            changes or (dynamic and proposal.get("new_teams"))
        ):
            raise ValueError("Explicit changed team contracts are required")
        revised = copy.deepcopy(organization)
        changed = set()
        created = set()
        cwd = root["context"]["execution_cwd"]
        for change in changes:
            from .fixed_check_conditions import FIELD, require_seal

            allowed = {
                "team",
                "description",
                "acceptance_criteria",
                "validation",
                "constraints",
                "non_goals",
                "invariants",
                "scope",
                "owned_files",
                "covers_goal",
                "depends_on",
            }
            allowed.add(FIELD)
            if dynamic:
                allowed.add("role_spec")
            required = {
                "team",
                "description",
                "acceptance_criteria",
                "validation",
                "scope",
                "owned_files",
                "covers_goal",
                "depends_on",
            }
            if not isinstance(change, dict) or not required <= set(change) or set(change) - allowed:
                raise ValueError(
                    "Changed team requires explicit contract, scope, ownership, goal coverage and dependencies"
                )
            tid = change["team"]
            if tid not in revised["teams"] or tid in changed:
                raise ValueError("Unknown/duplicate changed team")
            changed.add(tid)
            team = revised["teams"][tid]
            # Omission inherits a declared condition; only an explicit, authorized
            # successor proposal may replace it. A missing declaration on either
            # current contract is corruption, not a legacy-contract exception.
            prior = org._read(team["handoff"])
            anchor = prior["execution"].get("fixed_check_conditions_sha256")
            require_seal(prior["task"], anchor)
            require_seal(team["task"], anchor)
            contract = copy.deepcopy(change)
            if FIELD not in contract and FIELD in team["task"]:
                contract[FIELD] = copy.deepcopy(team["task"][FIELD])
            team["task"] = org._contract(contract)
            if dynamic and "role_spec" in change:
                team["lead"] = org.generated_actor(
                    revised, "lead", [rid, tid], change["role_spec"], cwd
                )
                team["role_spec"] = copy.deepcopy(change["role_spec"])
            for key in ("constraints", "non_goals", "invariants"):
                team["task"][key] = list(
                    dict.fromkeys(organization["task"][key] + team["task"][key])
                )
            for key in ("owned_files", "covers_goal", "depends_on"):
                team[key] = copy.deepcopy(change[key])
        for spec in proposal.get("new_teams", []):
            tid = spec.get("id")
            validate_slug(tid, "team id")
            if tid in revised["teams"]:
                raise ValueError("Duplicate new team")
            lead = org.generated_actor(revised, "lead", [rid, tid], spec.get("role_spec"), cwd)
            task = org._contract(spec)
            for key in ("constraints", "non_goals", "invariants"):
                task[key] = list(dict.fromkeys(organization["task"][key] + task[key]))
            from .validators import compose_child_slug

            tr = compose_child_slug(rid, tid, "team room")
            revised["teams"][tid] = {
                "room": tr,
                "handoff": compose_child_slug(tr, "lead", "team handoff"),
                "lead": lead,
                "role_spec": copy.deepcopy(spec["role_spec"]),
                "task": task,
                "owned_files": copy.deepcopy(spec["owned_files"]),
                "covers_goal": copy.deepcopy(spec["covers_goal"]),
                "depends_on": copy.deepcopy(spec.get("depends_on", [])),
                "children": [],
                "revision": 0,
                "dispatches": 0,
                "reworks": 0,
                "max_dispatches": revised["policy"]["limits"]["max_dispatches"],
            }
            created.add(tid)
        covered = set()
        for team in revised["teams"].values():
            covered |= org._indices(
                team["covers_goal"], len(revised["task"]["acceptance_criteria"]), "covers_goal"
            )
        if covered != set(range(1, len(revised["task"]["acceptance_criteria"]) + 1)):
            raise ValueError("Reallocation lost goal coverage")
        revised["interfaces"] = copy.deepcopy(proposal["interfaces"])
        revised["integration_checks"] = copy.deepcopy(proposal["integration_checks"])
        org._validate_dependencies(revised)
        org._validate_integration(revised)
        cwd = root["context"]["execution_cwd"]
        validate(revised, cwd)
        view = snapshot(revised)
        sha = org.digest(view)
        if sha == allocation["sha256"]:
            raise ValueError("Reallocation must actually change the allocation")
        version = allocation["version"] + 1
        for tid in created:
            team = revised["teams"][tid]
            org._room(team["room"], team["task"]["description"], cwd)
            ts = storage.read_state(storage.room_state_path(team["room"]))
            ts["context"].update(parent_room=rid, team_id=tid)
            storage.write_state(storage.room_state_path(team["room"]), ts)
            org._new_handoff(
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
        reconfirm = {
            tid
            for tid, team in organization["teams"].items()
            if dynamic
            and tid not in changed
            and org._read(team["handoff"])["handoff"]["status"] == "completed"
        }
        superseded = []
        for tid in sorted(changed | reconfirm):
            team = revised["teams"][tid]
            source = team["handoff"]
            old = org._read(source)
            if dynamic:
                for hid in team["children"]:
                    runtime = org._read(hid)["execution"]["cto"].get("runtime", {})
                    if runtime.get("state") == "started":
                        raise ValueError(
                            "No terminal worker observation; inspect uncertain execution"
                        )
            successor = team["room"] + "-allocation-" + str(version) + "-lead"
            org._new_handoff(
                successor,
                team["room"],
                team["lead"],
                team["task"],
                {
                    "mode": "delegate_required",
                    "child_handoffs": [],
                    "hierarchy": {"root": rid, "team": tid, "scope": "team"},
                },
            )
            if dynamic:
                team.setdefault("contract_history", []).append(
                    {
                        "handoff": source,
                        "children": copy.deepcopy(team["children"]),
                        "allocation_sha256": allocation["sha256"],
                        "mode": "reconfirm" if tid in reconfirm else "reallocate",
                    }
                )
                team["revision"] += 1
                fresh = org._read(successor)
                fresh["allocation_predecessor"] = {
                    "handoff": source,
                    "allocation_sha256": allocation["sha256"],
                    "mode": "reconfirm" if tid in reconfirm else "reallocate",
                }
                if tid in reconfirm:
                    fresh["reconfirm"] = {
                        "handoff": source,
                        "submission_sha256": org.digest(old["team_submission"]),
                        "inspection_sha256": old["team_submission"]["inspection"]["receipt_sha256"],
                    }
                else:
                    team["children"] = []
                storage.write_state(storage.handoff_path(successor), fresh)
            superseded.append(
                {
                    "team": tid,
                    "source_handoff": source,
                    "successor_handoff": successor,
                    "children": copy.deepcopy(organization["teams"][tid]["children"]),
                    "mode": "reconfirm" if tid in reconfirm else "reallocate",
                    "previous_allocation_sha256": allocation["sha256"],
                    "submission_sha256": org.digest(old["team_submission"])
                    if old.get("team_submission")
                    else None,
                    "member_versions": [
                        {
                            "handoff": hid,
                            "contract_sha256": org.digest(org._read(hid)["task"]),
                            "attempt_id": org._read(hid)["execution"]["cto"]
                            .get("runtime", {})
                            .get("attempt_id"),
                            "inspection_sha256": org._read(hid)
                            .get("internal_review", {})
                            .get("inspection", {})
                            .get("receipt_sha256"),
                        }
                        for hid in organization["teams"][tid]["children"]
                    ],
                }
            )
            old["allocation_successor"] = successor
            storage.write_state(storage.handoff_path(source), old)
            team["handoff"] = successor
        if dynamic:
            revised.pop("integration", None)
        if dynamic:
            revised["basis_ref"] = store_basis(rid, version, proposal["basis_markdown"])
            view = snapshot(revised)
            sha = org.digest(view)
        historical = {
            key: copy.deepcopy(value) for key, value in allocation.items() if key != "history"
        }
        revised["allocation"] = {
            "version": version,
            "sha256": sha,
            "snapshot": view,
            "reviews": {},
            "history": allocation["history"] + [historical],
            "previous_sha256": allocation["sha256"],
            "resolves": copy.deepcopy(linked),
            "by": by,
            "at": storage.now_iso(),
            "reason": note,
        }
        root["context"]["organization"] = revised
        for record in superseded:
            org._event(
                rid,
                root,
                "allocation_contracts_superseded",
                by,
                "Prior contracts and observations retained under the versioned allocation",
                team=record["team"],
                handoff=record["source_handoff"],
                refs=[record["source_handoff"], record["successor_handoff"], *record["children"]],
                details=record,
            )
        org._event(
            rid,
            root,
            "allocation_reassigned",
            by,
            note,
            refs=[allocation["sha256"], sha, *linked],
            details={
                "version": version,
                "previous_sha256": allocation["sha256"],
                "sha256": sha,
                **({"basis_ref": copy.deepcopy(revised["basis_ref"])} if dynamic else {}),
                "snapshot": view,
                "resolves": linked,
                "changed_teams": sorted(changed),
            },
        )
        for tid, team in revised["teams"].items():
            if tid in created:
                org._event(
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
                        "basis_ref": copy.deepcopy(revised["basis_ref"]),
                    },
                )
            org._event(
                rid,
                root,
                "team_reassigned" if tid in changed else "allocation_confirmation_required",
                by,
                "Review the changed allocation comparison before delegating",
                team=tid,
                handoff=team["handoff"],
                refs=[allocation["sha256"], sha, *linked],
                details={
                    "version": version,
                    "previous_sha256": allocation["sha256"],
                    "sha256": sha,
                    "team": view["teams"][tid],
                    "resolves": linked,
                    "mode": "reconfirm"
                    if tid in reconfirm
                    else "reallocate"
                    if tid in changed
                    else "confirm",
                },
            )
        return {
            "status": "pending_independent_confirmation",
            "version": version,
            "sha256": sha,
            "changed_teams": sorted(changed),
        }
