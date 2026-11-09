"""SYNTHETIC actor declarations; public CLI subprocesses, no model calls."""

import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
import yaml

from lib import hierarchy as org, host_protocol as host, storage
from tests.test_hierarchy import setup
from tests.test_revision1_core_smoke import orch_state

PRODUCT = Path(__file__).resolve().parents[1]


def cli(tmp_path, *args):
    assert not os.environ.get("KJ_BRIDGE_CONFIG")
    argv = [sys.executable, "-I", "-B", str(PRODUCT / "orchctl"), *args]
    result = subprocess.run(
        argv,
        cwd=tmp_path,
        env={
            **os.environ,
            "PYTHONDONTWRITEBYTECODE": "1",
            "KARAJAN_STATE_ROOT": str(storage.ORCHESTRATOR_DIR),
        },
        capture_output=True,
        text=True,
    )
    with (tmp_path / "eligibility-cli.jsonl").open("a") as stream:
        stream.write(
            json.dumps(
                dict(argv=argv, exit=result.returncode, stdout=result.stdout, stderr=result.stderr)
            )
            + "\n"
        )
    return result


def inputs(tmp_path, request, policy):
    seed = dict(
        request_id=request["request_id"],
        cwd=request["cwd"],
        message="SYNTHETIC: prepare a compatible local deliverable",
        constraints=[],
    )
    for name, value in [("goal.yaml", request), ("seed.yaml", seed), ("policy.yaml", policy)]:
        (tmp_path / name).write_text(yaml.safe_dump(value))


def prepare(tmp_path, kind):
    return cli(
        tmp_path,
        kind,
        "prepare",
        "--file",
        str(tmp_path / ("goal.yaml" if kind == "org" else "seed.yaml")),
        "--policy",
        str(tmp_path / "policy.yaml"),
        "--by",
        "dot",
    )


def hashes():
    root = Path(storage.ORCHESTRATOR_DIR)
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in root.rglob("*")
        if p.is_file()
    }


def change_registry(edit):
    registry = storage.read_state(storage.PEER_REGISTRY_PATH)
    edit(registry["peers"])
    storage.write_state(storage.PEER_REGISTRY_PATH, registry)


def test_policy_capability_shortage_is_diagnosed_without_inventing_host_requirements(
    orch_state, tmp_path
):
    request, policy = setup(tmp_path)
    policy["actors"][1]["capabilities"] = ["team-lead"]
    inputs(tmp_path, request, policy)
    before = hashes()
    result = prepare(tmp_path, "org")
    assert result.returncode == 2 and result.stderr.startswith(
        "Error: No available lead for capabilities"
    )
    assert "peer=dev-lead: missing capabilities {dev}" in result.stderr
    assert hashes() == before
    # A natural-language host seed has no authored team-capability requirement yet.
    result = prepare(tmp_path, "host")
    assert result.returncode == 0, result.stderr
    contract = cli(tmp_path, "host", "contract", "demo", "--by", "dot")
    view = yaml.safe_load(contract.stdout)["context"]["policy_view"]
    declared = next(a for a in view["actors"] if a["peer"] == "dev-lead")
    assert declared["capabilities"] == ["team-lead"]
    assert host._read("demo")["dispatches"] == 0


@pytest.mark.parametrize("kind", ["org", "host"])
def test_missing_registry_lead_capability_stops_before_prepare_state(kind, orch_state, tmp_path):
    request, policy = setup(tmp_path)
    change_registry(
        lambda peers: next(p for p in peers if p["id"] == "dev-lead")["capabilities"].remove(
            "team-lead"
        )
    )
    inputs(tmp_path, request, policy)
    before = hashes()
    result = prepare(tmp_path, kind)
    assert result.returncode == 2 and result.stderr.startswith("Error: Actor registry eligibility:")
    assert "peer=dev-lead: registry lacks team-lead" in result.stderr
    assert "Traceback" not in result.stderr and hashes() == before


@pytest.mark.parametrize("kind", ["org", "host"])
def test_both_policy_and_registry_eligible_use_actual_public_prepare(kind, orch_state, tmp_path):
    request, policy = setup(tmp_path)
    inputs(tmp_path, request, policy)
    result = prepare(tmp_path, kind)
    assert result.returncode == 0, result.stderr
    if kind == "org":
        assert org._root("goal-demo")[1]["teams"]["dev"]["lead"] == "dev-lead"
    else:
        assert host._read("demo")["status"] == "ready"
        assert host._read("demo")["dispatches"] == 0


@pytest.mark.parametrize("kind", ["org", "host"])
def test_registry_validation_reports_all_independent_violations(kind, orch_state, tmp_path):
    request, policy = setup(tmp_path)

    def edit(peers):
        next(p for p in peers if p["id"] == "dot")["type"] = "worker"
        next(p for p in peers if p["id"] == "dev-lead")["capabilities"].remove("team-lead")

    change_registry(edit)
    policy["actors"][4]["remaining_minutes"] = 0
    ghost = copy.deepcopy(policy["actors"][4])
    ghost["peer"] = "unregistered-member"
    policy["actors"].append(ghost)
    inputs(tmp_path, request, policy)
    before = hashes()
    result = prepare(tmp_path, kind)
    assert result.returncode == 2
    for expected in [
        "peer=dot: registry type worker; expected reviewer for cto",
        "peer=dev-lead: registry lacks team-lead",
        "peer=design-member: remaining_minutes<max_minutes",
        "peer=unregistered-member: not registered",
    ]:
        assert expected in result.stderr
    assert hashes() == before


@pytest.mark.parametrize("role", ["lead", "member"])
@pytest.mark.parametrize("kind", ["org", "host"])
def test_worker_registry_type_is_checked_for_each_worker_role(role, kind, orch_state, tmp_path):
    request, policy = setup(tmp_path)
    actor = next(a for a in policy["actors"] if role in a["roles"])
    change_registry(
        lambda peers: next(p for p in peers if p["id"] == actor["peer"]).update(type="reviewer")
    )
    inputs(tmp_path, request, policy)
    before = hashes()
    result = prepare(tmp_path, kind)
    assert result.returncode == 2
    assert "expected worker for " + role in result.stderr
    assert hashes() == before


@pytest.mark.parametrize(
    "cause,expected",
    [
        ("caps", "missing capabilities {dev}"),
        ("tier", "tier"),
        ("unavailable", "unavailable"),
        ("minutes", "remaining_minutes<max_minutes"),
        ("team-lead", "registry lacks team-lead"),
        ("unregistered", "not registered"),
    ],
)
def test_pick_preserves_selection_rules_and_explains_rejection(
    cause, expected, orch_state, tmp_path
):
    _, policy = setup(tmp_path)
    actor = copy.deepcopy(policy["actors"][1])
    policy["actors"] = [actor]
    if cause == "caps":
        actor["capabilities"] = ["team-lead"]
    elif cause == "tier":
        actor["tier"] = "small"
    elif cause == "unavailable":
        actor["available"] = False
    elif cause == "minutes":
        actor["remaining_minutes"] = 0
    elif cause == "team-lead":
        change_registry(
            lambda peers: next(p for p in peers if p["id"] == actor["peer"])["capabilities"].remove(
                "team-lead"
            )
        )
    elif cause == "unregistered":
        change_registry(
            lambda peers: peers.remove(next(p for p in peers if p["id"] == actor["peer"]))
        )
    with pytest.raises(ValueError) as caught:
        org._pick({"policy": policy}, "lead", ["dev"])
    message = str(caught.value)
    assert message.startswith("No available lead for capabilities ['dev']: ")
    assert "peer=dev-lead:" in message and expected in message


def test_planning_contract_exposes_capacity_without_transport_settings(orch_state, tmp_path):
    request, policy = setup(tmp_path)
    # These are synthetic markers, not a usable operational configuration.
    for actor in policy["actors"]:
        actor["adapter"] = dict(
            binary="fixture-only", pinned_readiness={"fixture": True}, oauth_route={"fixture": True}
        )
    inputs(tmp_path, request, policy)
    prepared = prepare(tmp_path, "host")
    assert prepared.returncode == 0, prepared.stderr
    result = cli(tmp_path, "host", "contract", "demo", "--by", "dot")
    assert result.returncode == 0, result.stderr
    contract = yaml.safe_load(result.stdout)
    for forbidden in ["pinned_readiness", "oauth_route", "binary"]:
        assert forbidden not in result.stdout
        assert forbidden not in json.dumps(contract)
    view = contract["context"]["policy_view"]
    assert set(view) == {"actors", "limits", "budget_mode", "failure_policy"}
    fields = {"peer", "roles", "tier", "capabilities", "available", "remaining_minutes"}
    assert all(set(actor) == fields for actor in view["actors"])
    assert set(contract["actor_profile"]) == fields
    assert any("actors are listed in context.policy_view" in rule for rule in contract["rules"])
    # Projection is only an outbound view; the execution declaration is retained.
    assert all("adapter" in a for a in host._read("demo")["policy"]["actors"])
    assert host._read("demo")["dispatches"] == 0


def test_capacity_guidance_is_static_only_in_planning_contract(orch_state, tmp_path):
    request, static_policy = setup(tmp_path)
    dynamic_policy = dict(
        budget_mode="overall",
        failure_policy="strict",
        limits=dict(max_dispatches=8, max_minutes=30, max_consecutive_failures=2),
        options=dict(
            judgment=dict(models=["fixture-judge"], efforts=["high"], tools=["Read"]),
            small=dict(models=["fixture-small"], efforts=["low"], tools=["Read"]),
        ),
        cto_profile=dict(model="fixture-judge", effort="high", tools=["Read"]),
    )
    for identity, policy, expected in [
        ("static-guidance", static_policy, True),
        ("dynamic-guidance", dynamic_policy, False),
    ]:
        scoped = {**request, "request_id": identity}
        inputs(tmp_path, scoped, policy)
        prepared = prepare(tmp_path, "host")
        assert prepared.returncode == 0, prepared.stderr
        result = cli(tmp_path, "host", "contract", identity, "--by", "dot")
        assert result.returncode == 0, result.stderr
        contract = yaml.safe_load(result.stdout)
        assert contract["role"] == "planning"
        present = any(
            "Each team's capabilities must be a subset" in rule for rule in contract["rules"]
        )
        assert present is expected
