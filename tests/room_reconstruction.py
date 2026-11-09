"""S5 evidence reader: imports no core and reads only public Room log.md files.

It checks authored synthetic scenario relationships, not model judgment quality,
real Read receipts or actual process termination. No YAML/report/ledger reads.
"""

import hashlib
import json
from pathlib import Path
import re


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def reconstruct(log_files, scenario):
    logs = {}
    inputs = []
    for path in sorted(map(Path, log_files)):
        assert path.name == "log.md"
        raw = path.read_bytes()
        events = [
            json.loads(block) for block in re.findall(r"```json\n(.*?)\n```", raw.decode(), re.S)
        ]
        logs[path.parent.name] = events
        inputs.append({"path": str(path), "sha256": hashlib.sha256(raw).hexdigest()})
    roots = [events for events in logs.values() if any(e["kind"] == "goal_planned" for e in events)]
    assert len(roots) == 1, "Exactly one goal Room must own the complete sequence"
    events = roots[0]
    index = {e["id"]: i for i, e in enumerate(events)}
    assert len(index) == len(events), "Duplicate events within root Room"
    by_kind = {}
    for e in events:
        by_kind.setdefault(e["kind"], []).append(e)
        assert e["actor"] and e["reason"]
        if e.get("team_room"):
            copies = [t for t in logs[e["team_room"]] if t["id"] == e["id"]]
            assert copies == [e], ("Cross-Room event mismatch", e["id"])

    def seq(kinds):
        position = 0
        matched = []
        for e in events:
            if position < len(kinds) and e["kind"] == kinds[position]:
                matched.append(e["id"])
                position += 1
        assert position == len(kinds), (scenario, "Missing sequence", kinds, position)
        return matched

    def saved_receipt(value):
        assert value["receipt_sha256"] == digest(
            {k: v for k, v in value.items() if k != "receipt_sha256"}
        )
        assert value["checks"] and value["reason"] and value["context_sha256"]

    allocation = None
    version = None
    owner = None
    teams = {}
    rooms = {}
    reviews = {}
    hands = {}
    assigned = {}
    results = {}
    accepted = {}
    rejected = {}
    submissions = {}
    turns = {}
    goal_receipt = None
    bindings = []
    allocation_history = []
    relationships = []
    native_count = 0
    team_counts = {}
    for e in events:
        k = e["kind"]
        d = e.get("details") or {}
        hid = e.get("handoff")
        tid = rooms.get(e.get("team_room"))
        if k in ("host_turn_started", "member_started"):
            native_count += 1
            assert (
                d["counts_origin"] == "native_reservation"
                and d["native_root_dispatches"] == native_count
            )
            if tid is not None:
                team_counts[tid] = team_counts.get(tid, 0) + 1
                assert d["native_team_dispatches"] == team_counts[tid]
        if k == "runner_binding_checked":
            assert d["budget_reset"] is False
            bindings.append(d)
        elif k in ("goal_planned", "allocation_reassigned"):
            if k == "goal_planned":
                owner = e["actor"]
                assert d["version"] == 1
            else:
                assert (
                    e["actor"] == owner
                    and d["previous_sha256"] == allocation
                    and d["version"] == version + 1
                )
                assert d["resolves"]
            assert digest(d["snapshot"]) == d["sha256"]
            allocation = d["sha256"]
            version = d["version"]
            teams = d["snapshot"]["teams"]
            reviews = {}
            for name in teams:
                rooms[e["root_room"] + "-" + name] = name
            allocation_history.append(
                {
                    "event": e["id"],
                    "version": version,
                    "sha256": allocation,
                    "teams": list(teams),
                    "basis_ref": d["basis_ref"],
                }
            )
        elif k == "team_created":
            assert (
                e["actor"] == owner
                and d["actor"] == teams[tid]["lead"]
                and d["role_spec"]["rationale"]
            )
            assert d["basis_ref"] == allocation_history[-1]["basis_ref"]
        elif k in ("team_assigned", "team_reassigned", "allocation_confirmation_required"):
            assert e["actor"] == owner and d["version"] == version and d["sha256"] == allocation
            assert d["team"] == teams[tid]
            hands[tid] = hid
        elif k in ("allocation_reviewed", "allocation_declined", "allocation_conflict_reported"):
            assert e["actor"] == teams[tid]["lead"] == d["by"] and d["version"] == version
            assert d["allocation_sha256"] == allocation
            assert {
                key: d["basis_review"][key] for key in ("version", "path", "sha256")
            } == allocation_history[-1]["basis_ref"]
            assert d["basis_review"]["observation"] and d["capacity_review"]["reason"]
            assert d["checks"] and d["receipt_sha256"]
            reviews[tid] = d
        elif k == "host_turn_started":
            assert d["attempt_id"] not in turns
            turns[d["attempt_id"]] = e
            if owner is not None:
                assert e["actor"] == (teams[d["team"]]["lead"] if d["scope"] == "lead" else owner)
        elif k == "host_action_applied":
            attempt = e["references"][2]
            assert attempt in turns and turns[attempt]["actor"] == e["actor"]
            relationships.append(
                {
                    "kind": "judgment",
                    "attempt": attempt,
                    "start": turns[attempt]["id"],
                    "applied": e["id"],
                }
            )
        elif k in ("member_assigned", "member_rework_assigned"):
            assert set(reviews) == set(teams) and all(
                r["outcome"] == "accept" for r in reviews.values()
            )
            assert e["actor"] == teams[tid]["lead"] and d["member"] not in (owner, e["actor"])
            assert d["team"] == tid and d["parent_handoff"] == hands[tid]
            assert d["allocation_version"] == version and d["allocation_sha256"] == allocation
            assert d["contract_sha256"] == digest(d["contract"]) and d["model_reason"]
            assert set(d["owned_files"]) <= set(teams[tid]["owned_files"])
            assert d["execution_profile"]["model"] and d["execution_profile"]["effort"]
            assert hid not in assigned
            if k == "member_rework_assigned":
                source = d["rework"]["source_handoff"]
                old = rejected[source]
                assert (
                    source in e["references"]
                    and d["rework"]["inspection_source_sha256"]
                    == old["details"]["inspection"]["receipt_sha256"]
                )
                assert d["rework"]["must_address"] == [
                    f["requested_change"] for f in old["details"]["inspection"]["findings"]
                ]
                relationships.append(
                    {
                        "kind": "member_rework",
                        "rejection": old["id"],
                        "source": source,
                        "successor": hid,
                        "event": e["id"],
                    }
                )
            assigned[hid] = e
        elif k == "member_started":
            assert hid in assigned and e["actor"] == assigned[hid]["actor"]
        elif k in ("member_result", "member_failed"):
            contract = assigned[hid]
            assert e["actor"] == contract["details"]["member"]
            assert (
                d["contract_sha256"] == contract["details"]["contract_sha256"]
                and d["attempt_id"] == e["references"][0]
            )
            assert d["attempt_id"] not in turns and all(
                r["details"]["attempt_id"] != d["attempt_id"] for r in results.values()
            )
            assert any(
                x["kind"] == "member_started" and x["handoff"] == hid
                for x in events[: index[e["id"]]]
            )
            results[hid] = e
        elif k in ("member_accepted", "member_rejected"):
            assert (
                e["actor"] == assigned[hid]["actor"]
                and d["attempt_id"] == results[hid]["details"]["attempt_id"]
            )
            receipt = d["inspection"]
            saved_receipt(receipt)
            assert receipt["by"] == e["actor"] and receipt["handoff_id"] == hid
            if k == "member_accepted":
                assert not receipt["findings"]
                accepted[hid] = e
            else:
                assert receipt["findings"] and all(
                    f["requested_change"] for f in receipt["findings"]
                )
                rejected[hid] = e
            relationships.append(
                {
                    "kind": "member_review",
                    "contract": assigned[hid]["id"],
                    "result": results[hid]["id"],
                    "review": e["id"],
                    "attempt": d["attempt_id"],
                    "inspection_sha256": receipt["receipt_sha256"],
                }
            )
        elif k == "team_submitted":
            assert e["actor"] == teams[tid]["lead"] and hid == hands[tid]
            m = d["manifest"]
            receipt = d["inspection"]
            saved_receipt(receipt)
            assert receipt["by"] == e["actor"] and receipt["handoff_id"] == hid
            assert m["allocation_sha256"] == allocation and m["handoff_id"] == hid
            for child, proof in m["children"].items():
                review = accepted[child]
                assert proof["attempt_id"] == results[child]["details"]["attempt_id"]
                assert (
                    proof["inspection_sha256"] == review["details"]["inspection"]["receipt_sha256"]
                )
            submissions[tid] = e
        elif k == "allocation_contracts_superseded":
            assert e["actor"] == owner and d["source_handoff"] == hands[tid]
            assert d["previous_allocation_sha256"] == allocation
            for child in d["member_versions"]:
                assert child["handoff"] in d["children"]
                assert (
                    child["contract_sha256"]
                    == assigned[child["handoff"]]["details"]["contract_sha256"]
                )
                if child["attempt_id"]:
                    assert child["attempt_id"] == results[child["handoff"]]["details"]["attempt_id"]
            relationships.append({"kind": "allocation_history", "event": e["id"], **d})
        elif k == "team_rework_assigned":
            assert e["actor"] == owner and hands[tid] in e["references"]
            assert any(
                x["kind"] == "integration_rejected" and x["handoff"] == hands[tid]
                for x in events[: index[e["id"]]]
            )
            hands[tid] = hid
        elif k in ("goal_inspection_accepted", "integration_rejected"):
            assert e["actor"] == owner
            receipt = d["inspection"]
            saved_receipt(receipt)
            assert receipt["by"] == owner and receipt["root_room"] == e["root_room"]
            assert d["manifest"]["allocation_sha256"] == allocation
            if k == "goal_inspection_accepted":
                assert not receipt["findings"] and set(d["manifest"]["teams"]) == set(teams)
                for name, proof in d["manifest"]["teams"].items():
                    submitted = submissions[name]["details"]
                    assert proof["handoff_id"] == submissions[name]["handoff"] == hands[name]
                    assert proof["inspection_sha256"] == submitted["inspection"]["receipt_sha256"]
                    assert proof["manifest_sha256"] == submitted["manifest"]["sha256"]
                goal_receipt = e
            else:
                assert receipt["findings"]
        elif k == "team_approved":
            assert (
                goal_receipt and e["actor"] == owner and d["goal_decision_id"] == goal_receipt["id"]
            )
        elif k == "goal_accepted":
            assert goal_receipt and e["actor"] == owner and goal_receipt["id"] in e["references"]
    assert bindings and len({b["binding_sha256"] for b in bindings}) == 1
    assert len({b["admission_sha256"] for b in bindings}) == 1
    reports = by_kind["goal_report_written"]
    last = reports[-1]["details"]
    assert (
        last["quality_decision"] == "not_performed"
        and last["files"]["markdown"]["sha256"]
        and last["files"]["snapshot"]["sha256"]
    )
    if scenario != 9:
        seq(["goal_inspection_accepted", "team_approved", "goal_accepted", "goal_report_written"])
        assert last["runner_status"] == "accepted"
    if scenario == 1:
        assert len(by_kind["team_created"]) == 2 and len(assigned) == 2
        assert not by_kind.get("allocation_declined") and not by_kind.get("member_rejected")
        seq(
            [
                "goal_planned",
                "allocation_reviewed",
                "allocation_reviewed",
                "member_assigned",
                "member_result",
                "member_accepted",
                "team_submitted",
                "goal_accepted",
            ]
        )
    elif scenario in (2, 3, 4):
        decline = by_kind["allocation_declined"][0]
        reassigned = by_kind["allocation_reassigned"][0]
        assert "v1-" + rooms[decline["team_room"]] + "-decline" in reassigned["details"]["resolves"]
        seq(
            [
                "allocation_declined",
                "allocation_reassigned",
                "allocation_reviewed",
                "member_assigned",
                "goal_accepted",
            ]
        )
        if scenario == 3:
            assert len(by_kind["team_created"]) == 3 and len(teams) == 3 and len(reviews) == 3
            seq(
                [
                    "allocation_declined",
                    "allocation_reassigned",
                    "team_created",
                    "allocation_confirmation_required",
                    "allocation_reviewed",
                    "goal_accepted",
                ]
            )
        if scenario == 4:
            seq(
                [
                    "allocation_declined",
                    "decision_required",
                    "goal_report_written",
                    "user_directive",
                    "goal_resumed",
                    "allocation_reassigned",
                    "goal_accepted",
                ]
            )
            question = by_kind["decision_required"][0]
            answer = by_kind["user_directive"][0]
            resume = by_kind["goal_resumed"][0]
            assert decline["id"] in question["references"]
            assert answer["actor"] == "user" and answer["details"]["reply_to"] == question["id"]
            assert (
                resume["actor"] == "user"
                and answer["id"] in resume["references"]
                and resume["details"]["budget_reset"] is False
            )
            assert answer["id"] in reassigned["details"]["resolves"]
    elif scenario in (5, 6):
        directive = by_kind["user_directive"][0]
        reassignment = by_kind["allocation_reassigned"][0]
        assert (
            directive["actor"] == "user" and directive["id"] in reassignment["details"]["resolves"]
        )
        seq(
            [
                "user_directive",
                "allocation_reassigned",
                "allocation_reviewed",
                "member_assigned",
                "goal_accepted",
            ]
        )
        if scenario == 5:
            assert index[directive["id"]] < index[by_kind["member_assigned"][0]["id"]]
        else:
            history = by_kind["allocation_contracts_superseded"]
            changed = next(x["details"] for x in history if x["details"]["mode"] == "reallocate")
            kept = next(x["details"] for x in history if x["details"]["mode"] == "reconfirm")
            assert changed["children"] and kept["children"]
            for child in changed["children"]:
                assert index[assigned[child]["id"]] < index[directive["id"]]
            new = [
                e
                for e in assigned.values()
                if e["details"]["parent_handoff"] == changed["successor_handoff"]
            ]
            assert new and all(e["handoff"] not in changed["children"] for e in new)
            assert all(
                index[e["id"]] < index[directive["id"]]
                for e in assigned.values()
                if e["details"]["team"] == kept["team"]
            )
            assert set(submissions[kept["team"]]["details"]["manifest"]["children"]) == set(
                kept["children"]
            )
    elif scenario == 7:
        seq(
            [
                "member_rejected",
                "member_rework_assigned",
                "member_rejected",
                "member_rework_assigned",
                "member_accepted",
                "goal_accepted",
            ]
        )
        assert len(rejected) == 2 and len(by_kind["member_rework_assigned"]) == 2
        chain = by_kind["member_rework_assigned"]
        assert chain[1]["details"]["rework"]["source_handoff"] == chain[0]["handoff"]
        assert chain[-1]["handoff"] in accepted
        assert all(
            e["details"]["execution_profile"]["effort"] == "high" and e["details"]["model_reason"]
            for e in chain
        )
    elif scenario == 8:
        seq(
            [
                "integration_rejected",
                "team_rework_assigned",
                "dependency_reinspection_required",
                "integration_rejected",
                "team_rework_assigned",
                "goal_accepted",
            ]
        )
        stale = by_kind["dependency_reinspection_required"][0]["details"]
        assert stale["quality_decision"] == "not_performed" and stale["proof_errors"]
        assert len(by_kind["integration_rejected"]) == 2
    elif scenario == 9:
        # S0 anticipated budget_exhausted before host_budget_stopped. Actual
        # native code records host detection first, then its outbox event.
        seq(["host_budget_stopped", "budget_exhausted", "goal_report_written"])
        budget = by_kind["budget_exhausted"][0]
        d = budget["details"]["event"]
        assert d["used"] == d["configured_limit"] == bindings[0]["max_cli_starts"]
        assert d["goal_terminal"] and not d["accepted"] and not d["same_goal_resume_permitted"]
        assert (
            not by_kind.get("goal_accepted")
            and last["runner_status"] == "paused_budget"
            and last["goal_terminal"]
        )
        assert not any(
            e["kind"] in ("host_turn_started", "member_started")
            for e in events[index[budget["id"]] + 1 :]
        )
    elif scenario == 10:
        seq(
            [
                "member_rejected",
                "member_rejected",
                "approach_review_required",
                "goal_resumed",
                "member_rework_assigned",
                "goal_accepted",
            ]
        )
        diagnostic = by_kind["approach_review_required"][0]
        resume = by_kind["goal_resumed"][0]
        assert diagnostic["details"]["facts_sha256"] == digest(diagnostic["details"]["facts"])
        review = resume["details"]["approach_review"]
        assert resume["actor"] == owner and resume["details"]["budget_reset"] is False
        assert review["receipt_sha256"] == digest(
            {k: v for k, v in review.items() if k != "receipt_sha256"}
        )
        assert (
            review["diagnostic_event_id"] == diagnostic["id"]
            and review["context_sha256"]
            and review["next_approach"]
        )
        successor = next(
            e
            for e in by_kind["member_rework_assigned"]
            if e["details"].get("approach_review_applied")
        )
        assert (
            successor["details"]["approach_review_applied"]["receipt_sha256"]
            == review["receipt_sha256"]
        )
    else:
        raise AssertionError("Unknown original S5 scenario")
    return {
        "scenario": scenario,
        "room_only_relationships_verified": True,
        "inputs": inputs,
        "scope": "Authored synthetic control-flow evidence; no actual model judgment, Read or process-stop proof",
        "real_model_calls": 0,
        "sonnet_variant": "unresolved_pending_user_model_id" if scenario == 7 else "not_applicable",
        "s0_order_adjustment": {
            3: "Existing native path records new snapshot before team_created, then allocation_confirmation_required for the new team",
            9: "host_budget_stopped precedes budget_exhausted in existing native path",
        }.get(scenario),
        "events": events,
        "allocations": allocation_history,
        "relationships": relationships,
        "binding_sha256": bindings[0]["binding_sha256"],
        "member_attempts": {k: v["details"]["attempt_id"] for k, v in results.items()},
        "judgment_attempts": list(turns),
        "final_status": last["runner_status"],
        "native_reservations": {
            "root": native_count,
            "teams": team_counts,
            "scope": "Native reservations, not provider starts; provider admission may refuse a reserved native turn",
        },
    }
