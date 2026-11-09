"""Compatibility contrasts: existing defaults, explicit new modes and hard stops."""

import copy
from datetime import datetime, timezone
import pytest
from lib import hierarchy as org, host_protocol as host, cli_worker, cli_latest, cli_pinned
from lib.budget_policy import overall
from tests.test_revision1_core_smoke import orch_state
from tests.test_hierarchy import setup, prepare_reviewed, spec, EditFixture, review_member_fixture
from tests.test_cli_execution_context import inputs


def policies(tmp_path):
    request, legacy = setup(tmp_path)
    new = copy.deepcopy(legacy)
    new["budget_mode"] = "overall"
    for key in ("max_member_reworks", "max_team_reworks"):
        new["limits"].pop(key)
    return request, legacy, new


def test_legacy_default_keeps_team_cap_and_new_mode_keeps_root_cap():
    state = dict(
        prepared_at=datetime.now(timezone.utc).isoformat(),
        dispatches=2,
        policy=dict(limits=dict(max_minutes=30, max_dispatches=4)),
    )
    team = dict(dispatches=1, max_dispatches=1)
    with pytest.raises(ValueError, match="Team dispatch budget"):
        org._budget(state, team)
    state["policy"]["budget_mode"] = "overall"
    org._budget(state, team)
    state["dispatches"] = 4
    with pytest.raises(ValueError, match="native_root_dispatches"):
        org._budget(state, team)


@pytest.mark.parametrize("value", [None, True, "", "unlimited"])
def test_unknown_budget_mode_is_rejected(value):
    with pytest.raises(ValueError, match="budget_mode"):
        overall({"budget_mode": value})


def test_explicit_overall_policy_prepares_and_snapshot_is_not_legacy(orch_state, tmp_path):
    request, legacy, new = policies(tmp_path)
    seed = dict(request_id="host-global", message="Authored offline policy", cwd=str(tmp_path))
    assert host.prepare(seed, new, "dot")["status"] == "ready"
    assert host._read("host-global")["policy"] == new
    result = prepare_reviewed(request, new)
    assert org._root(result["room"])[1]["policy"] == new
    assert not any(k in new["limits"] for k in ("max_member_reworks", "max_team_reworks"))
    altered = copy.deepcopy(new)
    altered["limits"]["max_dispatches"] += 1
    with pytest.raises(ValueError, match="ID changed"):
        host.prepare(seed, altered, "dot")


@pytest.mark.parametrize("mixed", ["max_member_reworks", "max_team_reworks", "team_dispatches"])
def test_overall_mode_refuses_silent_legacy_cap_removal(orch_state, tmp_path, mixed):
    request, legacy, new = policies(tmp_path)
    if mixed == "team_dispatches":
        request["teams"][0]["max_dispatches"] = 1
    else:
        new["limits"][mixed] = 1
    with pytest.raises(ValueError, match="Overall budget cannot include"):
        org.prepare_goal(request, new, "dot")


def test_legacy_missing_rework_limits_still_fails(orch_state, tmp_path):
    request, legacy, new = policies(tmp_path)
    new.pop("budget_mode")
    with pytest.raises(ValueError, match="bounded organization limit"):
        org.prepare_goal(request, new, "dot")


def test_overall_rework_uses_root_budget_without_inventing_per_member_cap(orch_state, tmp_path):
    request, legacy, new = policies(tmp_path)
    rid = prepare_reviewed(request, new)["room"]
    failed = org.delegate(rid, "dev", "dev-lead", [spec("dev")])["children"][0]
    org.execute_member(failed, "dev-lead", EditFixture({"dev.txt": "broken"}, "failed"))
    review_member_fixture(failed, "dev-lead", False, "Return actual interface")
    fixed = org.delegate(rid, "dev", "dev-lead", [spec("dev", "fixed", failed)])["children"][0]
    org.execute_member(fixed, "dev-lead", EditFixture({"dev.txt": "interface=v2"}))
    assert org._root(rid)[1]["dispatches"] == 2
    assert (
        org._read(fixed)["execution"]["cto"]["limits"]["max_reworks"]
        == new["limits"]["max_dispatches"]
    )
    assert org._read(failed)["rework_children"] == [fixed]


def test_unproven_stop_is_not_a_terminal_failure_or_replay(orch_state, tmp_path):
    request, legacy, _ = policies(tmp_path)
    rid = prepare_reviewed(request, legacy)["room"]
    hid = org.delegate(rid, "dev", "dev-lead", [spec("dev")])["children"][0]
    calls = []

    class Unproven:
        def execute(self, order, attempt):
            calls.append(attempt)
            error = RuntimeError("Authored unproven stop, no real process")
            error.stop_unproven = True
            raise error

    with pytest.raises(RuntimeError, match="unproven"):
        org.execute_member(hid, "dev-lead", Unproven())
    runtime = org._read(hid)["execution"]["cto"]["runtime"]
    assert runtime["state"] == "started" and runtime["stop_unproven"]["retry_permitted"] is False
    assert org.execute_member(hid, "dev-lead", Unproven())["status"] == "existing"
    assert len(calls) == 1
    kinds = [e["kind"] for e in org._root(rid)[1]["events"]]
    assert "member_stop_unproven" in kinds and "member_failed" not in kinds


def test_existing_codex_and_claude_use_original_latest_gate_even_after_pin(inputs, monkeypatch):
    cli_worker.CLIWorkerAdapter(inputs["config"], allow_live=True).preflight()
    calls = []
    monkeypatch.setattr(
        cli_latest,
        "preflight_cli",
        lambda binary, provider, identity: (
            calls.append(provider) or {"official_latest": {"provider": provider}}
        ),
    )
    monkeypatch.setattr("lib.cli_preflight.verify_receipt", lambda *a: {"cli": {"version": "mock"}})
    monkeypatch.setattr("lib.cli_preflight.inspect_cli", lambda *a: {"version": "mock"})
    monkeypatch.setattr(
        cli_pinned.PinnedContext, "preflight", lambda *a: pytest.fail("Legacy used pinned gate")
    )
    for provider in ("codex", "claude"):
        config = dict(enabled=True, provider=provider, binary="/explicit/" + provider)
        if provider == "claude":
            config["max_budget_usd"] = 1
        adapter = cli_worker.CLIWorkerAdapter(config, allow_live=True)
        assert adapter.cli_policy == "official_latest"
        assert adapter.preflight()["official_latest"]["provider"] == provider
    assert calls == ["codex", "claude"]


def test_explicit_pin_has_no_online_latest_fallback(inputs, monkeypatch):
    monkeypatch.setattr(
        cli_latest, "require_latest", lambda *a: pytest.fail("Pin must never query latest")
    )
    assert (
        cli_worker.CLIWorkerAdapter(inputs["config"], allow_live=True).preflight()["policy"]
        == cli_pinned.POLICY
    )
    inputs["config"]["pinned_readiness"]["sha256"] = "0" * 64
    with pytest.raises(ValueError, match="hash changed"):
        cli_worker.CLIWorkerAdapter(inputs["config"], allow_live=True).preflight()


@pytest.mark.parametrize(
    "change",
    [dict(cli_policy="unknown"), dict(cli_policy="official_latest"), dict(provider="codex")],
)
def test_conflicting_pin_policy_is_rejected(inputs, change):
    with pytest.raises(ValueError):
        cli_worker.CLIWorkerAdapter({**inputs["config"], **change}, allow_live=True)
