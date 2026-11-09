"""Actual local wiring with synthetic receipts/provider outputs; zero inference."""

import copy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import runpy
import sys

import pytest

from lib import cli_pinned as cli_latest, cli_worker, host_protocol
from lib.execution_context import AUTH_OVERRIDES
from tests.test_revision1_core_smoke import orch_state
from tests.test_cto import setup


def write(path, value):
    path.write_text(json.dumps(value))
    return {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


@pytest.fixture
def inputs(tmp_path, monkeypatch):
    for key in AUTH_OVERRIDES:
        monkeypatch.delenv(key, raising=False)
    binary = tmp_path / "synthetic-cli"
    binary.write_bytes(b"Explicit synthetic executable identity; never executed")
    checksum = hashlib.sha256(binary.read_bytes()).hexdigest()
    monkeypatch.setattr(cli_latest, "BINARY", str(binary))
    monkeypatch.setattr(cli_latest, "CHECKSUM", checksum)
    identity = dict(
        configured_binary=str(binary),
        resolved_entrypoint=str(binary),
        version=cli_latest.VERSION,
        entrypoint_sha256=checksum,
    )
    pin = dict(
        policy=cli_latest.POLICY,
        official_checksum_verified=True,
        manifest={"endpoint": cli_latest.ENDPOINT},
        binary=str(binary),
        binary_sha256=checksum,
        version=cli_latest.VERSION,
        update_controls={"DISABLE_AUTOUPDATER": "1", "DISABLE_UPDATES": "1"},
        readiness_inputs_sha256="1" * 64,
        cli_identity=identity,
    )
    status = dict(
        utc=datetime.now(timezone.utc).isoformat(),
        status="PASS",
        exit=0,
        owned_group_stopped=True,
        auth_status=dict(
            loggedIn=True, authMethod="claude.ai", subscriptionType="max", apiProvider="firstParty"
        ),
        extra_usage={"hasExtraUsageEnabled": False},
    )
    status_path, route_path, pin_path = [
        tmp_path / n for n in ("status.json", "route.json", "pin.json")
    ]
    route = dict(
        status="PASS",
        auth_preserved=True,
        binary_sha256=checksum,
        oauth_status_receipt=write(status_path, status),
    )
    config = dict(
        kind="cli",
        enabled=True,
        provider="claude",
        binary=str(binary),
        model="synthetic-role-model",
        timeout_seconds=60,
        allowed_tools=["Read", "Write"],
        pinned_readiness=write(pin_path, pin),
        billing_mode="oauth_max",
        oauth_route=write(route_path, route),
    )
    return dict(
        config=config,
        pin=pin,
        status=status,
        route=route,
        pin_path=pin_path,
        status_path=status_path,
        route_path=route_path,
        binary=binary,
    )


def refresh(inputs):
    inputs["route"]["oauth_status_receipt"] = write(inputs["status_path"], inputs["status"])
    inputs["config"]["oauth_route"] = write(inputs["route_path"], inputs["route"])


def test_actual_pin_and_max_status_are_bound_without_process_or_network(
    inputs, monkeypatch, tmp_path
):
    monkeypatch.setattr(
        cli_worker.subprocess, "Popen", lambda *a, **k: pytest.fail("No process during preflight")
    )
    adapter = cli_worker.CLIWorkerAdapter(inputs["config"], allow_live=True)
    identity = adapter.preflight()
    assert identity["pinned_readiness"] == inputs["config"]["pinned_readiness"]
    assert identity["billing_mode"] == "oauth_max"
    assert (
        identity["subscription_observation"]["receipt"] == inputs["route"]["oauth_status_receipt"]
    )
    assert identity["subscription_observation"]["extra_usage_enabled"] is False
    assert (
        identity["runtime_network_metadata_queries"]
        == identity["runtime_metadata_subprocesses"]
        == 0
    )
    argv = adapter._command({"cwd": str(tmp_path)}, tmp_path)
    assert "--max-budget-usd" not in argv and "--fallback-model" not in argv
    assert "--permission-prompts" in argv and "--no-session-persistence" in argv


@pytest.mark.parametrize(
    "damage", ["missing", "shape", "hash", "policy", "binary", "update-controls", "absent"]
)
def test_bad_pin_cannot_reach_auth_or_spawn(inputs, monkeypatch, damage):
    cfg = inputs["config"]
    if damage == "missing":
        cfg.pop("pinned_readiness")
    elif damage == "shape":
        cfg["pinned_readiness"] = {"path": "relative", "sha256": "z" * 64}
    elif damage == "hash":
        cfg["pinned_readiness"]["sha256"] = "0" * 64
    elif damage == "absent":
        cfg["pinned_readiness"]["path"] += ".absent"
    elif damage == "binary":
        inputs["binary"].write_bytes(b"changed after receipt")
    else:
        if damage == "policy":
            inputs["pin"]["policy"] = "legacy-policy"
        else:
            inputs["pin"]["update_controls"]["DISABLE_UPDATES"] = "0"
        cfg["pinned_readiness"] = write(inputs["pin_path"], inputs["pin"])
    monkeypatch.setattr(
        "lib.execution_context.max_route", lambda *a: pytest.fail("Auth reached before valid pin")
    )
    monkeypatch.setattr(
        cli_worker.subprocess, "Popen", lambda *a, **k: pytest.fail("Provider spawn forbidden")
    )
    with pytest.raises((ValueError, OSError)):
        cli_worker.CLIWorkerAdapter(cfg, allow_live=True).preflight()


@pytest.mark.parametrize(
    "damage",
    [
        "logged-out",
        "api-auth",
        "not-max",
        "other-provider",
        "extra-on",
        "stop-unproven",
        "nonzero-status",
        "expired",
        "future",
        "hash",
        "route-binary",
    ],
)
def test_max_status_failure_is_not_api_fallback(inputs, monkeypatch, damage):
    status = inputs["status"]
    if damage == "logged-out":
        status["auth_status"]["loggedIn"] = False
    elif damage == "api-auth":
        status["auth_status"]["authMethod"] = "api-key"
    elif damage == "not-max":
        status["auth_status"]["subscriptionType"] = "pro"
    elif damage == "other-provider":
        status["auth_status"]["apiProvider"] = "bedrock"
    elif damage == "extra-on":
        status["extra_usage"]["hasExtraUsageEnabled"] = True
    elif damage == "stop-unproven":
        status["owned_group_stopped"] = False
    elif damage == "nonzero-status":
        status["exit"] = 1
    elif damage == "expired":
        status["utc"] = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    elif damage == "future":
        status["utc"] = (datetime.now(timezone.utc) + timedelta(minutes=2)).isoformat()
    elif damage == "route-binary":
        inputs["route"]["binary_sha256"] = "0" * 64
    refresh(inputs)
    if damage == "hash":
        inputs["status_path"].write_text("{}")
    monkeypatch.setattr(
        cli_worker.subprocess, "Popen", lambda *a, **k: pytest.fail("No provider/API fallback")
    )
    with pytest.raises(ValueError):
        cli_worker.CLIWorkerAdapter(inputs["config"], allow_live=True).preflight()


@pytest.mark.parametrize("variable", AUTH_OVERRIDES)
def test_max_rejects_provider_overrides_even_after_construction(inputs, monkeypatch, variable):
    adapter = cli_worker.CLIWorkerAdapter(inputs["config"], allow_live=True)
    monkeypatch.setenv(variable, "synthetic-override")
    with pytest.raises(ValueError, match="overrides"):
        adapter.preflight()


@pytest.mark.parametrize(
    "change",
    [
        dict(billing_mode="unknown"),
        dict(provider="codex"),
        dict(max_budget_usd=1),
        dict(oauth_route=None),
        dict(oauth_status_max_age_minutes=0),
        dict(oauth_status_max_age_minutes=True),
    ],
)
def test_max_configuration_is_explicit_and_closed(inputs, change):
    with pytest.raises(ValueError):
        cli_worker.CLIWorkerAdapter({**inputs["config"], **change}, allow_live=True)


def test_api_default_and_explicit_api_keep_budget_and_pin(inputs, tmp_path):
    cfg = dict(inputs["config"])
    cfg.pop("oauth_route")
    cfg.pop("billing_mode")
    cfg["max_budget_usd"] = 0.25
    for value in (cfg, {**cfg, "billing_mode": "api"}):
        adapter = cli_worker.CLIWorkerAdapter(value, allow_live=True)
        assert adapter.preflight()["billing_mode"] == "api"
        argv = adapter._command({"cwd": str(tmp_path)}, tmp_path)
        assert argv[argv.index("--max-budget-usd") + 1] == "0.25"
        assert adapter.subscription_route is None
    with pytest.raises(ValueError, match="OAuth route fields"):
        cli_worker.CLIWorkerAdapter(
            {**cfg, "oauth_route": inputs["config"]["oauth_route"]}, allow_live=True
        )


def native_cli(monkeypatch, *args):
    path = Path(__file__).parents[1] / "orchctl"
    monkeypatch.setattr(sys, "argv", [str(path), *args])
    with pytest.raises(SystemExit) as code:
        runpy.run_path(str(path), run_name="__main__")
    return code.value.code


def host_inputs(tmp_path, inputs):
    setup(tmp_path)
    seed = dict(
        request_id="normal-max",
        message="Synthetic normal CLI transport admission",
        cwd=str(tmp_path),
    )
    policy = dict(
        budget_mode="overall",
        limits=dict(max_dispatches=2, max_minutes=30),
        actors=[
            dict(
                peer="reviewer-a",
                roles=["cto"],
                tier="judgment",
                capabilities=["review"],
                available=True,
                remaining_minutes=30,
                adapter=copy.deepcopy(inputs["config"]),
            )
        ],
    )
    seed_path, policy_path = tmp_path / "seed.json", tmp_path / "policy.json"
    write(seed_path, seed)
    write(policy_path, policy)
    return seed_path, policy_path


def test_normal_host_cli_loads_and_verifies_pin_and_max_without_injection(
    orch_state, tmp_path, inputs, monkeypatch
):
    seed, policy = host_inputs(tmp_path, inputs)
    seen, calls = [], []
    original = cli_latest.configure_execution

    def observe(ref):
        seen.append(copy.deepcopy(ref))
        return original(ref)

    monkeypatch.setattr(cli_latest, "configure_execution", observe)

    class MockProcess:
        pid = 987654
        returncode = 0

        def __init__(self, argv, **kwargs):
            assert "--max-budget-usd" not in argv
            self.kwargs = kwargs
            calls.append(argv)

        def communicate(self, input=None, timeout=None):
            body = json.loads(input.split("\n", 1)[1])
            attempt = body["attempt_id"]
            decision = dict(
                attempt_id=attempt,
                action="escalate",
                arguments={},
                note="Explicit synthetic model output; transport test only",
            )
            (Path(self.kwargs["cwd"]) / "decision.json").write_text(json.dumps(decision))
            payload = dict(
                attempt_id=attempt,
                status="success",
                summary="Authored mock decision",
                artifacts=["decision.json"],
                tests=[],
                risks=[],
            )
            self.kwargs["stdout"].write(json.dumps(dict(structured_output=payload, is_error=False)))

    monkeypatch.setattr(cli_worker.subprocess, "Popen", MockProcess)
    assert (
        native_cli(
            monkeypatch,
            "host",
            "prepare",
            "--file",
            str(seed),
            "--policy",
            str(policy),
            "--by",
            "reviewer-a",
        )
        == 0
    )
    assert (
        native_cli(
            monkeypatch,
            "host",
            "step",
            "normal-max",
            "--turn",
            "plan",
            "--by",
            "reviewer-a",
            "--allow-live",
        )
        == 0
    )
    state = host_protocol._read("normal-max")
    assert state["turns"]["plan"]["state"] == "applied" and len(calls) == 1
    assert len(seen) == 2 and all(ref == inputs["config"]["pinned_readiness"] for ref in seen)
    actual = state["turns"]["plan"]["preflight"]
    assert actual["pinned_readiness"] == inputs["config"]["pinned_readiness"]
    assert actual["subscription_observation"]["subscription"] == "max"
    assert (
        native_cli(
            monkeypatch,
            "host",
            "step",
            "normal-max",
            "--turn",
            "plan",
            "--by",
            "reviewer-a",
            "--allow-live",
        )
        == 0
    )
    assert len(calls) == 1


@pytest.mark.parametrize("bad", ["missing-pin", "hash", "extra-on"])
def test_normal_host_cli_failure_precedes_dispatch_and_provider(
    orch_state, tmp_path, inputs, monkeypatch, bad
):
    if bad == "missing-pin":
        inputs["config"].pop("pinned_readiness")
    elif bad == "hash":
        inputs["config"]["pinned_readiness"]["sha256"] = "0" * 64
    else:
        inputs["status"]["extra_usage"]["hasExtraUsageEnabled"] = True
        refresh(inputs)
    seed, policy = host_inputs(tmp_path, inputs)
    monkeypatch.setattr(
        cli_worker.subprocess, "Popen", lambda *a, **k: pytest.fail("Rejected before spawn")
    )
    assert (
        native_cli(
            monkeypatch,
            "host",
            "prepare",
            "--file",
            str(seed),
            "--policy",
            str(policy),
            "--by",
            "reviewer-a",
        )
        == 0
    )
    assert (
        native_cli(
            monkeypatch,
            "host",
            "step",
            "normal-max",
            "--turn",
            "plan",
            "--by",
            "reviewer-a",
            "--allow-live",
        )
        == 2
    )
    state = host_protocol._read("normal-max")
    assert state["dispatches"] == 0 and state["root_room"] is None
    assert state["turns"]["plan"]["state"] == "preflight_failed"
    assert state["turns"]["plan"]["invocation_started"] is False
