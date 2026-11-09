"""Public independent member inspection, tied to current observed versions.

Core observes actual files and collected reports. The reviewer authors criterion
judgments; this module never invents a review or certifies semantic model quality.
"""

import copy
import hashlib

from . import hierarchy as org, storage
from .cto_runtime import artifact_path
from . import fixed_check_conditions as fixed_conditions


READBACK_REPORT_FIELDS = (
    "readback_observations",
    "post_apply_readback",
    "negative_readback_envelope",
    "negative_review_eligible",
)


def member_context(state):
    marker = state["execution"]["hierarchy"]
    room = storage.read_state(storage.room_state_path(state["handoff"]["room_id"]))
    runtime = state["execution"]["cto"].get("runtime") or {}
    result = runtime.get("result")
    result = result if isinstance(result, dict) else {}
    report = {
        key: copy.deepcopy(result.get(key))
        for key in ("status", "exit_code", "attempt_id", "summary", "tests", "risks", "artifacts")
    }
    # New core-versioned reports retain read-back observations and collection
    # receipts. Existing canonical v1 records keep their original projection;
    # inspection meaning never depends on the reading process or call path.
    # This version is reserved by core in runtime, never selected by the
    # untrusted adapter result. Missing/1 retains the exact canonical projection.
    projection = runtime.get("inspection_projection_version", 1)
    if type(projection) is not int or projection not in (1, 2):
        raise ValueError("Unknown inspection projection version")
    if projection == 2:
        for key in READBACK_REPORT_FIELDS:
            if key in result:
                report[key] = copy.deepcopy(result[key])
    sources = {
        "worker-report": {
            "kind": "collected_worker_report",
            "attempt_id": runtime.get("attempt_id"),
            "runtime_state": runtime.get("state"),
            "returned_at": runtime.get("returned_at"),
            "error": runtime.get("error"),
            "report": report,
        }
    }
    for path in sorted({check["path"] for check in state["execution"]["cto"]["evidence_checks"]}):
        observation = {"kind": "artifact", "path": path, "sha256": None, "missing": True}
        try:
            target = artifact_path(room["context"]["execution_cwd"], path)
            if target.is_file():
                data = target.read_bytes()
                observation.update(
                    sha256=hashlib.sha256(data).hexdigest(),
                    size=len(data),
                    missing=False,
                    preview=data[:4096].decode("utf-8", errors="replace"),
                    preview_truncated=len(data) > 4096,
                )
        except (ValueError, OSError) as exc:
            observation["error"] = str(exc)
        sources["artifact:" + path] = observation
    requirements = [
        {"id": f"{group}:{index}", "text": text}
        for group, items in [
            ("criterion", state["task"]["acceptance_criteria"]),
            ("validation", state["task"]["validation"]),
            ("must_address", state.get("rework", {}).get("must_address", [])),
        ]
        for index, text in enumerate(items, 1)
    ]
    requirements.append(
        {
            "id": "worker-report",
            "text": "Inspect collected completion/failure, tests and risks independently; worker claims are not proof.",
        }
    )
    context = {
        "version": 1,
        "scope": "member",
        "handoff_id": state["handoff"]["id"],
        "contract": copy.deepcopy(state["task"]),
        "rework": copy.deepcopy(state.get("rework")),
        "hierarchy": {
            key: copy.deepcopy(marker.get(key))
            for key in (
                "root",
                "team",
                "parent",
                "covers_team",
                "covers_validation",
                "owned_files",
                "dependencies",
                "request_sha256",
            )
        },
        "assigned_worker": state["handoff"]["to"],
        "requirements": requirements,
        "sources": sources,
        "evidence_checks": copy.deepcopy(state["execution"]["cto"]["evidence_checks"]),
    }
    if projection == 2:
        context["inspection_projection_version"] = 2
    context.update(
        fixed_conditions.context_fields(
            state["task"],
            state["execution"].get("fixed_check_conditions_sha256"),
            room["context"]["execution_cwd"],
        )
    )
    context["context_sha256"] = org.digest(context)
    return context


def validate_member(receipt, context, accept):
    if type(accept) is not bool:
        raise ValueError("Independent review accept must be boolean")
    target = "root_room" if context["scope"] == "goal" else "handoff_id"
    required = {"version", "scope", target, "context_sha256", "conclusion", "checks", "findings"}
    if not isinstance(receipt, dict) or set(receipt) != required:
        raise ValueError(
            "Independent "
            + context["scope"]
            + " inspection receipt is required: "
            + ", ".join(sorted(required))
        )
    if (
        type(receipt["version"]) is not int
        or receipt["version"] != 1
        or receipt["scope"] != context["scope"]
    ):
        raise ValueError("Invalid independent inspection version/scope")
    if receipt[target] != context[target] or receipt["context_sha256"] != context["context_sha256"]:
        raise ValueError("Stale/wrong independent inspection target or observed version")
    if receipt["conclusion"] != ("accept" if accept else "rework"):
        raise ValueError("Independent inspection conclusion differs from requested action")
    checks = receipt["checks"]
    findings = receipt["findings"]
    if not isinstance(checks, list) or not checks or not isinstance(findings, list):
        raise ValueError(
            "Independent inspection needs actual criterion observations and findings list"
        )
    expected = {item["id"] for item in context["requirements"]}
    seen = set()
    referenced = set()

    def references(values):
        if (
            not isinstance(values, list)
            or not values
            or any(not isinstance(key, str) or key not in context["sources"] for key in values)
            or len(values) != len(set(values))
        ):
            raise ValueError(
                "Independent inspection must reference actual current observed sources"
            )
        referenced.update(values)

    for check in checks:
        if not isinstance(check, dict) or set(check) != {
            "requirement",
            "sources",
            "observation",
            "passed",
        }:
            raise ValueError(
                "Inspection check requires requirement, sources, observation and passed"
            )
        key = check["requirement"]
        if (
            not isinstance(key, str)
            or key not in expected
            or key in seen
            or type(check["passed"]) is not bool
        ):
            raise ValueError(
                "Duplicate/unknown requirement or invalid independent inspection result"
            )
        seen.add(key)
        references(check["sources"])
        org._note(check["observation"])
        if key == "worker-report" and "worker-report" not in check["sources"]:
            raise ValueError(
                "Collected worker report inspection must reference its actual report source"
            )
        required_artifacts = set(context.get("requirement_sources", {}).get(key, []))
        if ":" in key and context["scope"] == "member":
            group, index = key.split(":", 1)
            required_artifacts = {
                "artifact:" + item["path"]
                for item in context["evidence_checks"]
                if item.get(group) == int(index)
            }
        if required_artifacts:
            if not required_artifacts <= set(check["sources"]):
                raise ValueError(
                    "Criterion/validation inspection must reference its actual artifact evidence, not worker claims alone"
                )
    if seen != expected:
        raise ValueError(
            "Independent inspection omitted requirements: " + ", ".join(sorted(expected - seen))
        )
    ids = set()
    for finding in findings:
        if not isinstance(finding, dict) or set(finding) != {
            "id",
            "requirement",
            "sources",
            "observation",
            "requested_change",
        }:
            raise ValueError(
                "Inspection finding requires id, requirement, actual sources, observation and targeted change"
            )
        from .validators import validate_slug

        validate_slug(finding["id"], "inspection finding")
        if (
            finding["id"] in ids
            or not isinstance(finding["requirement"], str)
            or finding["requirement"] not in expected
        ):
            raise ValueError("Duplicate finding or unknown failed requirement")
        ids.add(finding["id"])
        references(finding["sources"])
        org._note(finding["observation"])
        org._note(finding["requested_change"])
    if referenced != set(context["sources"]):
        raise ValueError(
            "Independent inspection did not reference every required artifact and worker report"
        )
    if accept and (findings or any(not check["passed"] for check in checks)):
        raise ValueError("Unresolved independent findings/checks cannot be accepted")
    if not accept and not findings:
        raise ValueError("Rework requires an observed targeted finding and requested change")
    return copy.deepcopy(receipt)


def record_member(receipt, context, by, accept, note):
    saved = validate_member(receipt, context, accept)
    if accept:
        proof = fixed_conditions.require(context, saved, by)
        if proof is not None:
            saved[fixed_conditions.EVIDENCE] = proof
    saved.update(by=by, at=storage.now_iso(), reason=org._note(note))
    saved["receipt_sha256"] = org.digest(saved)
    return saved


def require_recorded_member(state, by, accept=True):
    saved = state.get("internal_review", {}).get("inspection")
    if not isinstance(saved, dict) or saved.get("by") != by:
        raise ValueError("Current independent member inspection evidence is missing")
    if saved.get("receipt_sha256") != org.digest(
        {key: value for key, value in saved.items() if key != "receipt_sha256"}
    ):
        raise ValueError("Independent member inspection record changed")
    decision = state.get("internal_review") or {}
    if (
        decision.get("outcome") != ("accepted" if accept else "rework")
        or decision.get("by") != by
        or decision.get("reason") != saved.get("reason")
    ):
        raise ValueError("Independent member inspection differs from original Room decision")
    marker = state["execution"]["hierarchy"]
    _, organization = org._root(marker["root"])
    events = organization.get("events")
    if not isinstance(events, list):
        raise ValueError("Original Room member decision is missing")
    matches = [
        event
        for event in events
        if isinstance(event, dict)
        and event.get("kind") == ("member_accepted" if accept else "member_rejected")
        and event.get("handoff") == state["handoff"]["id"]
    ]
    if len(matches) != 1:
        raise ValueError("Original Room member decision is missing or ambiguous")
    event = matches[0]
    details = event.get("details") or {}
    if (
        event.get("actor") != by
        or event.get("root_room") != marker["root"]
        or event.get("team_room") != state["handoff"]["room_id"]
        or event.get("reason") != saved.get("reason")
        or not isinstance(details, dict)
        or details.get("inspection") != saved
        or details.get("attempt_id") != state["execution"]["cto"]["runtime"]["attempt_id"]
        or details.get("proof") != decision.get("proof")
    ):
        raise ValueError("Independent member inspection differs from original Room decision")
    return saved


def require_saved_member(state, by, accept=True):
    saved = require_recorded_member(state, by, accept)
    public = {
        key: value
        for key, value in saved.items()
        if key not in ("by", "at", "reason", "receipt_sha256", "fixed_check_evidence")
    }
    context = member_context(state)
    validate_member(public, context, accept)
    if accept:
        fixed_conditions.reconsume(context, public, by, saved)
    return saved


def team_context(rid, tid, proofs=None, allow_stale=False):
    root, organization = org._root(rid)
    team = organization["teams"][tid]
    parent = org._read(team["handoff"])
    if not team["children"]:
        raise ValueError("Team has no reviewed member results to compose")
    stale = {}
    if proofs is None:
        proofs = {}
        for hid in team["children"]:
            child = org._read(hid)
            try:
                proofs[hid] = org._member_proof(child)
            except (ValueError, OSError) as exc:
                if not allow_stale:
                    raise
                prior = require_recorded_member(child, team["lead"])
                proofs[hid] = {
                    **copy.deepcopy(child["internal_review"]["proof"]),
                    "inspection_sha256": prior["receipt_sha256"],
                }
                stale[hid] = str(exc)
    if set(proofs) != set(team["children"]):
        raise ValueError("Composition must include exactly the active accepted members")
    children = {}
    files = {}
    sources = {}
    mapped = {}
    for hid, proof in proofs.items():
        child = org._read(hid)
        marker = child["execution"]["hierarchy"]
        member = member_context(child)
        receipt = child["internal_review"]["inspection"]
        worker = member["sources"]["worker-report"]
        children[hid] = {
            "proof_sha256": org.digest(proof),
            "inspection_sha256": receipt["receipt_sha256"],
            "attempt_id": worker["attempt_id"],
            "covers_team": marker["covers_team"],
            "covers_validation": marker["covers_validation"],
        }
        sources["member:" + hid] = {
            "kind": "reviewed_member",
            "handoff_id": hid,
            **copy.deepcopy(children[hid]),
            "worker_report": copy.deepcopy(worker["report"]),
            "public_review": copy.deepcopy(receipt),
        }
        evidence = ["member:" + hid]
        for record in proof["records"]:
            path = record["path"]
            source = member["sources"]["artifact:" + path]
            if source["sha256"] != record["actual_sha256"] and not allow_stale:
                raise ValueError("Artifact changed while composing reviewed results")
            source = copy.deepcopy(source)
            source["reviewed_sha256"] = record["actual_sha256"]
            if path in files and hid not in files[path]["members"]:
                raise ValueError("Composition has overlapping member output ownership")
            files.setdefault(path, {"sha256": source["sha256"], "members": []})
            if hid not in files[path]["members"]:
                files[path]["members"].append(hid)
            sources["artifact:" + path] = copy.deepcopy(source)
            evidence.append("artifact:" + path)
        for group, indices in [
            ("criterion", marker["covers_team"]),
            ("validation", marker["covers_validation"]),
        ]:
            for index in indices:
                mapped.setdefault(f"{group}:{index}", set()).update(evidence)
    requirements = [
        {"id": f"{group}:{index}", "text": text}
        for group, items in [
            ("criterion", parent["task"]["acceptance_criteria"]),
            ("validation", parent["task"]["validation"]),
            ("must_address", parent.get("rework", {}).get("must_address", [])),
        ]
        for index, text in enumerate(items, 1)
    ]
    if parent.get("reconfirm"):
        previous = parent["reconfirm"]
        saved = org._read(previous["handoff"])["team_submission"]
        if (
            org.digest(saved) != previous["submission_sha256"]
            or saved["inspection"]["receipt_sha256"] != previous["inspection_sha256"]
        ):
            raise ValueError("Historical team submission changed")
        sources["prior-team-submission"] = {
            "kind": "prior_team_submission",
            **copy.deepcopy(previous),
        }
    all_sources = set(sources)
    for item in requirements:
        if item["id"].startswith("must_address:"):
            mapped[item["id"]] = all_sources
        if not mapped.get(item["id"]):
            raise ValueError("Reviewed composition does not cover team requirement: " + item["id"])
    requirements.append(
        {
            "id": "composition",
            "text": "Verify the combined outputs, interfaces, member reports, unresolved risks and exact reviewed versions against the team contract.",
        }
    )
    mapped["composition"] = all_sources
    manifest = {
        "version": 1,
        "team": tid,
        "handoff_id": team["handoff"],
        "revision": team["revision"],
        "allocation_sha256": organization["allocation"]["sha256"],
        "contract_sha256": org.digest(parent["task"]),
        "children": children,
        "artifacts": files,
        "stale_member_errors": stale,
        **({"reconfirm": copy.deepcopy(parent["reconfirm"])} if parent.get("reconfirm") else {}),
    }
    manifest["sha256"] = org.digest(manifest)
    context = {
        "version": 1,
        "scope": "team",
        "handoff_id": team["handoff"],
        "root_room": rid,
        "team": tid,
        "contract": copy.deepcopy(parent["task"]),
        "rework": copy.deepcopy(parent.get("rework")),
        "interfaces": copy.deepcopy(
            [
                item
                for item in organization["interfaces"]
                if item["owner"] == tid or tid in item["consumers"]
            ]
        ),
        "dependency_reviews": {
            dep: {
                "handoff_id": organization["teams"][dep]["handoff"],
                "manifest_sha256": org._read(organization["teams"][dep]["handoff"])
                .get("team_submission", {})
                .get("manifest", {})
                .get("sha256"),
                "inspection_sha256": org._read(organization["teams"][dep]["handoff"])
                .get("team_submission", {})
                .get("inspection", {})
                .get("receipt_sha256"),
            }
            for dep in team["depends_on"]
        },
        "requirements": requirements,
        "requirement_sources": {key: sorted(values) for key, values in mapped.items()},
        "sources": sources,
        "manifest": manifest,
        "evidence_checks": [],
    }
    context.update(
        fixed_conditions.context_fields(
            parent["task"],
            parent["execution"].get("fixed_check_conditions_sha256"),
            root["context"]["execution_cwd"],
        )
    )
    context["context_sha256"] = org.digest(context)
    return context


def record_team(receipt, context, by, note, accept=True):
    saved = validate_member(receipt, context, accept)
    if accept and context["manifest"].get("stale_member_errors"):
        raise ValueError("Stale member evidence cannot authorize team submission")
    if accept:
        proof = fixed_conditions.require(context, saved, by)
        if proof is not None:
            saved[fixed_conditions.EVIDENCE] = proof
    saved.update(by=by, at=storage.now_iso(), reason=org._note(note))
    saved["receipt_sha256"] = org.digest(saved)
    return saved


def require_saved_team(rid, tid, parent, proofs, by):
    saved = parent.get("team_submission", {}).get("inspection")
    if not isinstance(saved, dict) or saved.get("by") != by:
        raise ValueError("Independent team composition inspection is missing")
    if saved.get("receipt_sha256") != org.digest(
        {key: value for key, value in saved.items() if key != "receipt_sha256"}
    ):
        raise ValueError("Team composition inspection record changed")
    context = team_context(rid, tid, proofs)
    public = {
        key: value
        for key, value in saved.items()
        if key not in ("by", "at", "reason", "receipt_sha256", "fixed_check_evidence")
    }
    validate_member(public, context, True)
    fixed_conditions.reconsume(context, public, by, saved)
    if parent["team_submission"].get("manifest") != context["manifest"]:
        raise ValueError("Reviewed team composition version changed")
    _, organization = org._root(rid)
    events = organization.get("events")
    if not isinstance(events, list):
        raise ValueError("Original Room team decision is missing")
    matches = [
        event
        for event in events
        if isinstance(event, dict)
        and event.get("kind") == "team_submitted"
        and event.get("handoff") == parent["handoff"]["id"]
    ]
    if len(matches) != 1:
        raise ValueError("Original Room team decision is missing or ambiguous")
    event = matches[0]
    details = event.get("details") or {}
    submission = parent["team_submission"]
    if (
        submission.get("by") != by
        or submission.get("reason") != saved.get("reason")
        or event.get("actor") != by
        or event.get("root_room") != rid
        or event.get("team_room") != parent["handoff"]["room_id"]
        or event.get("reason") != saved.get("reason")
        or not isinstance(details, dict)
        or details.get("inspection") != saved
        or details.get("manifest") != context["manifest"]
    ):
        raise ValueError("Team composition inspection differs from original Room decision")
    return saved


def goal_context(rid, evidence=None):
    root, organization = org._root(rid)
    sources = {}
    teams = {}
    mapped = {}
    for tid, team in organization["teams"].items():
        parent = org._read(team["handoff"])
        submission = parent.get("team_submission") or {}
        members = {}
        team_sources = ["team:" + tid]
        for hid in team["children"]:
            child = org._read(hid)
            observed = member_context(child)
            members[hid] = {
                "worker_report": observed["sources"]["worker-report"],
                "inspection": copy.deepcopy(child.get("internal_review", {}).get("inspection")),
            }
            for key, value in observed["sources"].items():
                if key.startswith("artifact:"):
                    sources[key] = copy.deepcopy(value)
                    team_sources.append(key)
        teams[tid] = {
            "handoff_id": team["handoff"],
            "revision": team["revision"],
            "lead": team["lead"],
            "contract_sha256": org.digest(parent["task"]),
            "completed_at": parent["timestamps"].get("completed_at"),
            "evidence_revision": parent.get("resolution", {}).get("evidence_revision", 0),
            "manifest_sha256": submission.get("manifest", {}).get("sha256"),
            "inspection_sha256": submission.get("inspection", {}).get("receipt_sha256"),
        }
        sources["team:" + tid] = {
            "kind": "reviewed_team",
            **copy.deepcopy(teams[tid]),
            "contract": copy.deepcopy(parent["task"]),
            "submission": copy.deepcopy(submission),
            "members": members,
        }
        mapped["team:" + tid] = sorted(set(team_sources))
    if evidence is None:
        try:
            evidence = org._integration(root, organization)
        except (ValueError, OSError) as exc:
            evidence = {"passed": False, "error": str(exc), "records": [], "teams_sha256": None}
    sources["integration"] = {"kind": "current_integration", "evidence": copy.deepcopy(evidence)}
    requirements = [
        {"id": f"{group}:{index}", "text": text}
        for group, items in [
            ("criterion", organization["task"]["acceptance_criteria"]),
            ("validation", organization["task"]["validation"]),
        ]
        for index, text in enumerate(items, 1)
    ]
    for item in requirements:
        if item["id"].startswith("validation:"):
            mapped[item["id"]] = sorted(sources)
        else:
            index = int(item["id"].split(":")[1])
            refs = {"integration"}
            for tid, team in organization["teams"].items():
                if index in team["covers_goal"]:
                    refs.update(mapped["team:" + tid])
            for check in organization["integration_checks"]:
                if check["criterion"] == index:
                    refs.add("team:" + check["team"])
                    refs.add("artifact:" + check["path"])
                    if "equals" in check:
                        refs.update(
                            [
                                "team:" + check["equals"]["team"],
                                "artifact:" + check["equals"]["path"],
                            ]
                        )
            # Missing artifacts remain explicit missing observations, not invented evidence.
            for key in refs - set(sources):
                if key.startswith("artifact:"):
                    sources[key] = {
                        "kind": "artifact",
                        "path": key.split(":", 1)[1],
                        "missing": True,
                        "sha256": None,
                    }
            mapped[item["id"]] = sorted(refs)
    requirements += [
        {
            "id": "team:" + tid,
            "text": "Independently inspect "
            + tid
            + " combined output, exact lead-reviewed versions, reports, risks and contribution to the whole goal.",
        }
        for tid in teams
    ]
    requirements.append(
        {
            "id": "integration",
            "text": "Independently verify whole-goal integration, interface compatibility, all validations and remaining risks; local team acceptance is insufficient.",
        }
    )
    mapped["integration"] = sorted(sources)
    # Validation scopes include missing sources added by root assertions too.
    for item in requirements:
        if item["id"].startswith("validation:"):
            mapped[item["id"]] = sorted(sources)
    manifest = {
        "version": 1,
        "root_room": rid,
        "goal_sha256": org.digest(organization["task"]),
        "allocation_sha256": organization["allocation"]["sha256"],
        "teams": teams,
        "artifacts": {
            key: copy.deepcopy(value)
            for key, value in sources.items()
            if key.startswith("artifact:")
        },
        "integration_sha256": org.digest(evidence),
    }
    manifest["sha256"] = org.digest(manifest)
    context = {
        "version": 1,
        "scope": "goal",
        "root_room": rid,
        "contract": copy.deepcopy(organization["task"]),
        "interfaces": copy.deepcopy(organization["interfaces"]),
        "requirements": requirements,
        "requirement_sources": mapped,
        "sources": sources,
        "manifest": manifest,
        "evidence_checks": [],
    }
    if (
        organization["policy"].get("budget_mode") == "overall"
        or organization["policy"].get("failure_policy") == "strict"
    ):
        context["integration_checks"] = copy.deepcopy(organization["integration_checks"])
    context.update(
        fixed_conditions.context_fields(
            organization["task"],
            organization.get("fixed_check_conditions_sha256"),
            root["context"]["execution_cwd"],
        )
    )
    context["context_sha256"] = org.digest(context)
    return context


def validate_goal(receipt, context, rework_team=None):
    saved = validate_member(receipt, context, rework_team is None)
    evidence = context["sources"]["integration"]["evidence"]
    if rework_team is None and not evidence["passed"]:
        raise ValueError(
            "Whole goal evidence incomplete or stale: "
            + evidence.get("error", "integration assertions failed")
        )
    if rework_team is not None:
        if "team:" + rework_team not in context["sources"]:
            raise ValueError("Unknown targeted rework team")
        allowed = set(context["requirement_sources"]["team:" + rework_team])
        checks = {check["requirement"]: check for check in saved["checks"]}
        for finding in saved["findings"]:
            if not set(finding["sources"]) & allowed or checks[finding["requirement"]]["passed"]:
                raise ValueError(
                    "Goal rework finding must identify actual target-team evidence and a failed inspected requirement"
                )
    return saved


def record_goal(receipt, context, by, note, rework_team=None):
    saved = validate_goal(receipt, context, rework_team)
    if rework_team is None:
        proof = fixed_conditions.require(context, saved, by)
        if proof is not None:
            saved[fixed_conditions.EVIDENCE] = proof
    saved.update(by=by, at=storage.now_iso(), reason=org._note(note))
    saved["receipt_sha256"] = org.digest(saved)
    return saved


def require_saved_goal(root, organization, accept=True, team=None):
    integration = organization.get("integration") or {}
    saved = integration.get("inspection")
    rid = root["room"]["id"]
    if (
        not isinstance(saved, dict)
        or saved.get("by") != organization["owner"]
        or integration.get("by") != organization["owner"]
    ):
        raise ValueError("Independent overall inspection is missing")
    if saved.get("receipt_sha256") != org.digest(
        {k: v for k, v in saved.items() if k != "receipt_sha256"}
    ):
        raise ValueError("Overall inspection record changed")
    if (
        integration.get("outcome") != ("accepted" if accept else "rework")
        or integration.get("reason") != saved.get("reason")
        or not accept
        and integration.get("team") != team
    ):
        raise ValueError("Overall inspection differs from original Room decision")
    context = goal_context(rid)
    public = {
        k: v
        for k, v in saved.items()
        if k not in ("by", "at", "reason", "receipt_sha256", "fixed_check_evidence")
    }
    validate_goal(public, context, None if accept else team)
    if accept:
        fixed_conditions.reconsume(context, public, organization["owner"], saved)
    if (
        integration.get("manifest") != context["manifest"]
        or integration.get("evidence") != context["sources"]["integration"]["evidence"]
    ):
        raise ValueError("Reviewed whole-goal version changed")
    events = organization.get("events")
    kind = "goal_inspection_accepted" if accept else "integration_rejected"
    if not isinstance(events, list):
        raise ValueError("Original Room overall decision is missing")
    matches = [
        event
        for event in events
        if isinstance(event, dict)
        and event.get("kind") == kind
        and event.get("root_room") == rid
        and event.get("handoff") == (None if accept else integration.get("handoff_id"))
    ]
    if len(matches) != 1:
        raise ValueError("Original Room overall decision is missing or ambiguous")
    event = matches[0]
    details = event.get("details") or {}
    if (
        event.get("actor") != saved["by"]
        or event.get("reason") != saved["reason"]
        or not isinstance(details, dict)
        or details.get("inspection") != saved
        or details.get("manifest") != context["manifest"]
        or details.get("evidence") != integration["evidence"]
    ):
        raise ValueError("Overall inspection differs from original Room decision")
    if not accept:
        parent = org._read(integration["handoff_id"])
        refusal = parent.get("review") or {}
        if (
            organization["teams"][team]["handoff"] != integration["handoff_id"]
            or event.get("team_room") != parent["handoff"]["room_id"]
            or details.get("refusal") != refusal
            or refusal.get("outcome") != "changes_requested"
            or refusal.get("reviewed_by") != saved["by"]
            or refusal.get("note") != saved["reason"]
            or refusal.get("must_address") != [f["requested_change"] for f in saved["findings"]]
        ):
            raise ValueError("Targeted team refusal differs from original Room decision")
    return saved


def require_composition_refusal(rid, parent, by):
    record = parent.get("composition_refusal") or {}
    saved = record.get("inspection")
    if not isinstance(saved, dict) or saved.get("by") != by:
        raise ValueError("Original composition refusal inspection is missing")
    if saved.get("receipt_sha256") != org.digest(
        {k: v for k, v in saved.items() if k != "receipt_sha256"}
    ):
        raise ValueError("Composition refusal record changed")
    if (
        saved.get("scope") != "team"
        or saved.get("conclusion") != "rework"
        or saved.get("handoff_id") != parent["handoff"]["id"]
    ):
        raise ValueError("Composition refusal target changed")
    _, organization = org._root(rid)
    events = organization.get("events")
    if not isinstance(events, list):
        raise ValueError("Original Room composition refusal is missing")
    matches = [
        e
        for e in events
        if isinstance(e, dict)
        and e.get("kind") == "team_composition_rejected"
        and e.get("handoff") == parent["handoff"]["id"]
    ]
    if len(matches) != 1:
        raise ValueError("Original Room composition refusal is missing or ambiguous")
    event = matches[0]
    if (
        event.get("actor") != by
        or event.get("root_room") != rid
        or event.get("team_room") != parent["handoff"]["room_id"]
        or event.get("reason") != saved.get("reason")
        or event.get("details") != record
    ):
        raise ValueError("Composition refusal differs from original Room decision")
    return saved


def require_rework_lineage(rid, parent, lead):
    lineage = parent.get("rework") or {}
    if not lineage.get("inspection_source_sha256"):
        _, organization = org._root(rid)
        creators = [
            event
            for event in organization.get("events", [])
            if event.get("handoff") == parent["handoff"]["id"]
            and event.get("kind") in ("team_composition_revision_assigned", "team_rework_assigned")
        ]
        recorded_requirement = any(
            event.get("kind") == "team_composition_revision_assigned"
            and event.get("details", {}).get("inspection_source_sha256")
            for event in creators
        )
        source_id = parent["handoff"].get("rework_of")
        if source_id:
            recorded_requirement = recorded_requirement or any(
                event.get("kind") == "integration_rejected"
                and event.get("handoff") == source_id
                and event.get("details", {}).get("inspection")
                for event in organization.get("events", [])
            )
        if (
            parent["execution"]["hierarchy"].get("inspection_rework_required")
            or lineage.get("kind") == "composition"
            or "inspection_findings" in lineage
            or recorded_requirement
        ):
            raise ValueError(
                "Inspection-based rework provenance is missing; original decision must be preserved"
            )
        return  # Legacy native successor without an inspection-based original decision.

    source_id = (
        lineage.get("source_handoff")
        if lineage.get("kind") == "composition"
        else parent["handoff"].get("rework_of")
    )
    if not source_id:
        raise ValueError("Recorded team rework source is missing")
    source = org._read(source_id)
    if lineage.get("kind") == "composition":
        saved = require_composition_refusal(rid, source, lead)
        prefix = "Composition finding: "
    else:
        _, organization = org._root(rid)
        events = [
            event
            for event in organization.get("events", [])
            if event.get("kind") == "integration_rejected"
            and event.get("handoff") == source["handoff"]["id"]
        ]
        if len(events) != 1:
            raise ValueError("Original overall rework decision is missing or ambiguous")
        event = events[0]
        details = event.get("details") or {}
        saved = details.get("inspection")
        if (
            not isinstance(saved, dict)
            or event.get("actor") != organization["owner"]
            or event.get("root_room") != rid
            or event.get("team_room") != source["handoff"]["room_id"]
            or saved.get("by") != organization["owner"]
            or saved.get("root_room") != rid
            or saved.get("scope") != "goal"
            or saved.get("version") != 1
            or saved.get("conclusion") != "rework"
            or saved.get("receipt_sha256")
            != org.digest({k: v for k, v in saved.items() if k != "receipt_sha256"})
            or event.get("reason") != saved.get("reason")
            or details.get("refusal") != source.get("review")
        ):
            raise ValueError("Overall rework lineage differs from original Room decision")
        prefix = "Overall finding: "
    constraints = [
        prefix + finding["observation"] + "; requested change: " + finding["requested_change"]
        for finding in saved["findings"]
    ]
    if (
        lineage.get("inspection_source_sha256") != saved["receipt_sha256"]
        or lineage.get("inspection_findings") != saved["findings"]
        or lineage.get("must_address")
        != [finding["requested_change"] for finding in saved["findings"]]
        or not set(constraints) <= set(parent["task"]["constraints"])
    ):
        raise ValueError("Copied rework findings differ from original Room decision")
