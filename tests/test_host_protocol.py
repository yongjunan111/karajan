"""Mock model OUTPUT protocol integration, not evidence of model reasoning."""

import copy
import json
from pathlib import Path
import pytest
from lib import host_protocol as host, hierarchy as org, storage
from tests.test_hierarchy import (
    setup,
    spec,
    EditFixture,
    allocation_receipt,
    authored_member_inspection,
)
from tests.test_revision1_core_smoke import orch_state


class AuthoredMockModel:
    """The test author supplies decisions; core does not generate plans/judgments."""

    def __init__(self, action, args=None, note="Public authored mock decision", change=None):
        self.action = action
        self.args = args or {}
        self.note = note
        self.calls = 0
        self.change = change
        self.inputs = []

    def execute(self, order, attempt):
        self.calls += 1
        self.inputs.append(copy.deepcopy(order))
        protocol = order["host_protocol"]
        assert (
            protocol["role"] in ("planning", "cto", "lead")
            and protocol["root_room"] is None
            or protocol["root_room"].startswith("goal-")
        )
        if self.change:
            self.change()
        arguments = copy.deepcopy(self.args)
        if self.action == "review" and "inspection" not in arguments:
            context = protocol.get("member_inspection_contexts", {}).get(arguments.get("handoff"))
            if context is not None:
                arguments["inspection"] = authored_member_inspection(
                    context, arguments.get("accept") is True, self.note
                )
            else:
                arguments["inspection"] = dict(
                    version=1,
                    scope="member",
                    handoff_id=arguments.get("handoff", "unknown"),
                    context_sha256="0" * 64,
                    conclusion="rework",
                    checks=[
                        dict(
                            requirement="worker-report",
                            sources=["worker-report"],
                            observation="Authored invalid-scope/type fixture",
                            passed=False,
                        )
                    ],
                    findings=[],
                )
        if self.action == "submit" and "inspection" not in arguments:
            context = protocol.get("team_inspection_context")
            if context and not context.get("unavailable"):
                arguments["inspection"] = authored_member_inspection(context, True, self.note)
        if (
            self.action == "evaluate"
            and "inspection" not in arguments
            and protocol.get("goal_inspection_context")
        ):
            from tests.test_hierarchy import authored_goal_inspection

            arguments["inspection"] = authored_goal_inspection(
                protocol["goal_inspection_context"], arguments.get("rework_team"), self.note
            )
        payload = dict(attempt_id=attempt, action=self.action, arguments=arguments, note=self.note)
        (Path(order["cwd"]) / "decision.json").write_text(json.dumps(payload))
        return dict(status="success", exit_code=0, attempt_id=attempt, artifacts=["decision.json"])


def initial(tmp):
    r, p = setup(tmp)
    p["limits"]["max_dispatches"] = 60
    seed = dict(
        request_id="demo",
        message="Build compatible API and design; delegate details",
        cwd=str(tmp),
        constraints=["Preserve unrelated files"],
    )
    host.prepare(seed, p, "dot")
    model = AuthoredMockModel("prepare", {"goal": r})
    assert host.step("demo", "plan", "dot", adapter=model)["state"] == "applied"
    assert (
        host.step("demo", "plan", "dot", adapter=model)["status"] == "existing" and model.calls == 1
    )
    for tid in ("dev", "design"):
        turn(
            "allocation-" + tid,
            tid + "-lead",
            "allocation-review",
            {"receipt": allocation_receipt("goal-demo", tid)},
            tid,
            note="Authored fixture independent allocation check",
        )
    return r, p, model


def turn(id, by, action, args=None, team=None, member=None, note="Public authored mock judgment"):
    model = AuthoredMockModel(action, args, note)
    result = host.step("demo", id, by, team, adapter=model, member_adapter=member)
    assert result["state"] == "applied", result
    return result, model


def child(team, id):
    return org._root("goal-demo")[1]["teams"][team]["handoff"] + "-" + id


def team_flow(team, prefix, content):
    lead = team + "-lead"
    turn(prefix + "-plan", lead, "delegate", {"tasks": [spec(team)]}, team)
    hid = child(team, "one")
    turn(
        prefix + "-exec",
        lead,
        "execute",
        {"handoff": hid},
        team,
        EditFixture({team + ".txt": content}),
    )
    result, model = turn(prefix + "-review", lead, "review", {"handoff": hid, "accept": True}, team)
    assert model.inputs[0]["host_protocol"]["observed_artifacts"][0]["preview"]
    turn(prefix + "-submit", lead, "submit", team=team)
    return hid


def test_authored_model_outputs_drive_full_hierarchy(orch_state, tmp_path):
    r, p, planner = initial(tmp_path)
    protocol = planner.inputs[0]["host_protocol"]
    assert protocol["user_request"]["message"].startswith("Build compatible")
    assert "prepare" in protocol["allowed_actions"] and "review" not in protocol["allowed_actions"]
    turn("dev-plan", "dev-lead", "delegate", {"tasks": [spec("dev", "bad")]}, "dev")
    bad = child("dev", "bad")
    turn(
        "dev-bad",
        "dev-lead",
        "execute",
        {"handoff": bad},
        "dev",
        EditFixture({"dev.txt": "broken"}, "failed"),
    )
    result, reviewer = turn(
        "dev-refuse",
        "dev-lead",
        "review",
        {"handoff": bad, "accept": False},
        "dev",
        note="Failed member must implement interface",
    )
    assert reviewer.inputs[0]["host_protocol"]["observed_artifacts"][0]["runtime_state"] == "failed"
    turn("dev-fix-plan", "dev-lead", "delegate", {"tasks": [spec("dev", "fix", bad)]}, "dev")
    fix = child("dev", "fix")
    turn(
        "dev-fix-exec",
        "dev-lead",
        "execute",
        {"handoff": fix},
        "dev",
        EditFixture({"dev.txt": "interface=v2"}),
    )
    turn("dev-accept", "dev-lead", "review", {"handoff": fix, "accept": True}, "dev")
    turn("dev-submit", "dev-lead", "submit", team="dev")
    team_flow("design", "design-first", "interface=v1")
    result, cto = turn(
        "integrate-refuse",
        "dot",
        "evaluate",
        {"rework_team": "design"},
        note="Current design differs from API",
    )
    assert result["result"]["integration"]["evidence"]["passed"] is False
    assert len(cto.inputs[0]["host_protocol"]["observed_artifacts"]) == 2
    turn("design-rework", "dot", "rework-team", {"team": "design"})
    team_flow("design", "design-fixed", "interface=v2")
    turn("integrate-accept", "dot", "evaluate", note="Actual interfaces agree; accept goal")
    assert org.report_goal("goal-demo")["accepted"]
    session = host._read("demo")
    root, o = org._root("goal-demo")
    assert o["dispatches"] == len(session["turns"]) + 4
    assert all(t["state"] == "applied" for t in session["turns"].values())
    assert "host_action_applied" in [e["kind"] for e in o["events"]]
    import os, shutil

    if os.environ.get("KARAJAN_HOST_EVIDENCE"):
        target = Path(os.environ["KARAJAN_HOST_EVIDENCE"])
        target.mkdir(exist_ok=False)
        (target / "session.json").write_text(json.dumps(session, ensure_ascii=False, indent=2))
        (target / "goal-report.json").write_text(
            json.dumps(org.report_goal("goal-demo"), ensure_ascii=False, indent=2)
        )
        shutil.copytree(tmp_path / ".orchestrator", target / "state")
        for f in ["dev.txt", "design.txt"]:
            shutil.copy2(tmp_path / f, target / f)


def test_role_schema_and_cross_team_are_enforced(orch_state, tmp_path):
    initial(tmp_path)
    model = AuthoredMockModel("evaluate")
    assert host.step("demo", "illegal", "dev-lead", "dev", adapter=model)["state"] == "rejected"
    assert not org._root("goal-demo")[1].get("integration")
    turn("design-plan", "design-lead", "delegate", {"tasks": [spec("design")]}, "design")
    model = AuthoredMockModel("execute", {"handoff": child("design", "one")})
    assert host.step("demo", "cross", "dev-lead", "dev", adapter=model)["state"] == "rejected"
    assert not org._read(child("design", "one"))["execution"]["cto"].get("runtime")
    with pytest.raises(ValueError):
        host.contract("demo", "dev-member", "dev")
    bad = AuthoredMockModel("review", {"handoff": "unknown", "accept": "yes"})
    assert host.step("demo", "bad-schema", "dev-lead", "dev", adapter=bad)["state"] == "rejected"
    assert (
        host.step("demo", "bad-schema", "dev-lead", "dev", adapter=bad)["status"] == "existing"
        and bad.calls == 1
    )


def test_uncertain_and_paused_are_not_reinvoked(orch_state, tmp_path):
    initial(tmp_path)

    class Interrupted:
        calls = 0

        def execute(self, order, attempt):
            self.calls += 1
            raise KeyboardInterrupt("Simulated host interruption")

    model = Interrupted()
    with pytest.raises(KeyboardInterrupt):
        host.step("demo", "uncertain", "dev-lead", "dev", adapter=model)
    assert (
        host.step("demo", "uncertain", "dev-lead", "dev", adapter=model)["turn"]["state"]
        == "started"
        and model.calls == 1
    )
    with pytest.raises(ValueError, match="Uncertain"):
        host.step(
            "demo", "fresh-uncertain", "dev-lead", "dev", adapter=AuthoredMockModel("escalate")
        )
    with pytest.raises(ValueError):
        host.confirm_stopped(
            "demo", "uncertain", "dev-lead", "Self attestation cannot override CTO"
        )
    assert (
        host.confirm_stopped(
            "demo", "uncertain", "dot", "Mock interruption stopped; inspect existing action state"
        )["status"]
        == "stopped"
    )
    turn("escalate", "dev-lead", "escalate", team="dev", note="Uncertain turn needs CTO decision")
    with pytest.raises(ValueError):
        host.step("demo", "blocked", "dev-lead", "dev", adapter=AuthoredMockModel("delegate"))
    turn("resume", "dot", "resume", note="Inspect uncertain turn; use no repeat")
    turn("user-stop", "dot", "escalate", note="User permission required")
    with pytest.raises(ValueError):
        host.step("demo", "cannot-resume", "dot", adapter=AuthoredMockModel("resume"))


def test_stale_model_proposal_and_budget_stop(orch_state, tmp_path):
    initial(tmp_path)
    team_flow("dev", "dev", "interface=v2")
    model = AuthoredMockModel(
        "delegate",
        {"tasks": [spec("design")]},
        change=lambda: (tmp_path / "dev.txt").write_text("interface=v3"),
    )
    result = host.step("demo", "stale", "design-lead", "design", adapter=model)
    assert result["state"] == "rejected" and "Context changed" in result["error"]
    assert org._root("goal-demo")[1]["teams"]["design"]["children"] == []
    root, o = org._root("goal-demo")
    o["policy"]["limits"]["max_dispatches"] = o["dispatches"]
    org._save("goal-demo", root)
    stop = AuthoredMockModel("report")
    with pytest.raises(ValueError, match="budget"):
        host.step("demo", "over-budget", "dot", adapter=stop)
    assert stop.calls == 0


def test_planning_model_can_request_user_judgment(orch_state, tmp_path):
    r, p = setup(tmp_path)
    seed = dict(request_id="demo", message="Ambiguous permission", cwd=str(tmp_path))
    host.prepare(seed, p, "dot")
    model = AuthoredMockModel("escalate", note="Need user authorization to proceed")
    assert host.step("demo", "ask", "dot", adapter=model)["result"]["status"] == "needs_user"
    assert host._read("demo")["root_room"] is None
    with pytest.raises(ValueError):
        host.step("demo", "retry", "dot", adapter=model)


@pytest.mark.parametrize("provider", ["codex", "claude"])
def test_existing_cli_adapter_transports_host_schema_offline(
    orch_state, tmp_path, monkeypatch, provider
):
    from lib import cli_worker

    r, p = setup(tmp_path)
    monkeypatch.setattr(
        "lib.cli_latest.require_latest", lambda *a: {"version": "mock", "test_only": True}
    )
    monkeypatch.setattr("lib.cli_preflight.inspect_cli", lambda *a: {"version": "mock"})
    monkeypatch.setattr("lib.cli_preflight.verify_receipt", lambda *a: {"cli": {"version": "mock"}})
    cfg = dict(
        kind="cli",
        enabled=True,
        provider=provider,
        timeout_seconds=60,
        binary="/configured/" + provider,
        model="mock-model",
        preflight_receipt="/configured/receipt.json",
    )
    if provider == "claude":
        cfg["max_budget_usd"] = 1
    p["actors"][0]["adapter"] = cfg
    host.prepare(
        dict(request_id="demo", message="Build compatible API and design", cwd=str(tmp_path)),
        p,
        "dot",
    )
    calls = []

    class FakeProcess:
        pid = 987654
        returncode = 0

        def __init__(self, command, **kwargs):
            self.command = command
            self.kwargs = kwargs
            calls.append(self)

        def communicate(self, input=None, timeout=None):
            envelope = json.loads(input.split("\n", 1)[1])
            order = envelope["work_order"]
            attempt = envelope["attempt_id"]
            assert order["host_protocol"]["role"] == "planning"
            assert order["host_protocol"]["output_schema"]["oneOf"]
            (Path(order["cwd"]) / "decision.json").write_text(
                json.dumps(
                    dict(
                        attempt_id=attempt,
                        action="prepare",
                        arguments={"goal": r},
                        note="Authored CLI mock plan",
                    )
                )
            )
            outer = dict(
                attempt_id=attempt,
                status="success",
                summary="Mock decision transport",
                artifacts=["decision.json"],
                tests=[],
                risks=[],
            )
            if provider == "codex":
                Path(self.command[self.command.index("--output-last-message") + 1]).write_text(
                    json.dumps(outer)
                )
            else:
                self.kwargs["stdout"].write(
                    json.dumps(dict(structured_output=outer, is_error=False, total_cost_usd=0))
                )

    monkeypatch.setattr(cli_worker.subprocess, "Popen", FakeProcess)
    with pytest.raises(ValueError, match="allow-live"):
        host.step("demo", "cli", "dot")
    assert host._read("demo")["dispatches"] == 0
    failed = host._read("demo")["turns"]["cli"]
    assert (
        failed["state"] == "preflight_failed" and not failed["invocation_started"] and calls == []
    )
    assert host.step("demo", "cli", "dot", allow_live=True)["turn"] == failed and calls == []
    result = host.step("demo", "cli-authorized", "dot", allow_live=True)
    assert result["state"] == "applied" and len(calls) == 1
    assert (
        host.step("demo", "cli-authorized", "dot", allow_live=True)["status"] == "existing"
        and len(calls) == 1
    )
    assert host._read("demo")["turns"]["cli"] == failed
    assert result["adapter_observation"]["provider"] == provider


def test_cto_output_invokes_bounded_configured_lead_cycle(orch_state, tmp_path):
    initial(tmp_path)
    actions = [
        ("delegate", {"tasks": [spec("dev")]}),
        ("execute", {"handoff": "goal-demo-dev-lead-one"}),
        ("review", {"handoff": "goal-demo-dev-lead-one", "accept": True}),
        ("submit", {}),
    ]
    children = []

    def authored_factory(protocol):
        assert protocol["actor"] == "dev-lead" and protocol["role"] == "lead"
        action, args = actions[len(children)]
        m = AuthoredMockModel(action, args)
        children.append(m)
        return m

    result = host.step(
        "demo",
        "delegate-lead",
        "dot",
        adapter=AuthoredMockModel("lead-cycle", {"team": "dev"}),
        adapter_factory=authored_factory,
        member_adapter=EditFixture({"dev.txt": "interface=v2"}),
    )
    assert result["state"] == "applied" and result["result"]["status"] == "submit"
    assert len(children) == 4 and all(m.calls == 1 for m in children)
    assert (
        org._root("goal-demo")[1]["dispatches"] == 9
    )  # plan + 2 allocation reviews + CTO route + 4 lead judgments + member
    assert (
        host.step("demo", "delegate-lead", "dot", adapter=AuthoredMockModel("lead-cycle"))["status"]
        == "existing"
    )


@pytest.mark.parametrize(
    "change",
    [
        lambda p: p.update(attempt_id="wrong"),
        lambda p: p.update(private_reasoning="Disallowed extra output"),
        lambda p: p["arguments"].update(policy={"limits": {"max_dispatches": 999}}),
        lambda p: p["arguments"]["goal"]["teams"][0].update(covers_goal=[True]),
    ],
)
def test_closed_schema_rejects_forged_model_output(orch_state, tmp_path, change):
    r, p = setup(tmp_path)
    payload = dict(
        attempt_id="exact", action="prepare", arguments={"goal": r}, note="Public decision"
    )
    change(payload)
    with pytest.raises(ValueError):
        host._validate(payload, "exact", "planning")


def test_cto_dispatch_uses_configured_judgment_lead_adapter(orch_state, tmp_path, monkeypatch):
    from lib import cli_worker

    initial(tmp_path)
    root, o = org._root("goal-demo")
    actor = next(a for a in o["policy"]["actors"] if a["peer"] == "dev-lead")
    monkeypatch.setattr(
        "lib.cli_latest.require_latest", lambda *a: {"version": "mock", "test_only": True}
    )
    monkeypatch.setattr("lib.cli_preflight.inspect_cli", lambda *a: {"version": "mock"})
    monkeypatch.setattr("lib.cli_preflight.verify_receipt", lambda *a: {"cli": {"version": "mock"}})
    actor["adapter"] = dict(
        kind="cli",
        enabled=True,
        provider="codex",
        model="replaceable-judgment",
        timeout_seconds=60,
        binary="/configured/codex",
        preflight_receipt="/configured/receipt.json",
    )
    org._save("goal-demo", root)
    calls = []

    class FakeProcess:
        pid = 987654
        returncode = 0

        def __init__(self, command, **kwargs):
            self.command = command
            self.kwargs = kwargs
            calls.append(self)

        def communicate(self, input=None, timeout=None):
            body = json.loads(input.split("\n", 1)[1])
            order = body["work_order"]
            attempt = body["attempt_id"]
            assert (
                order["host_protocol"]["actor"] == "dev-lead"
                and order["host_protocol"]["role"] == "lead"
            )
            payload = dict(
                attempt_id=attempt,
                action="escalate",
                arguments={},
                note="Mock lead requests CTO judgment",
            )
            (Path(order["cwd"]) / "decision.json").write_text(json.dumps(payload))
            outer = dict(
                attempt_id=attempt,
                status="success",
                summary="Mock configured lead",
                artifacts=["decision.json"],
                tests=[],
                risks=[],
            )
            Path(self.command[self.command.index("--output-last-message") + 1]).write_text(
                json.dumps(outer)
            )

    monkeypatch.setattr(cli_worker.subprocess, "Popen", FakeProcess)
    result = host.step(
        "demo",
        "configured-cycle",
        "dot",
        adapter=AuthoredMockModel("lead-cycle", {"team": "dev"}),
        allow_live=True,
    )
    assert (
        result["state"] == "applied"
        and result["result"]["status"] == "escalate"
        and len(calls) == 1
    )
    assert calls[0].command[calls[0].command.index("--model") + 1] == "replaceable-judgment"
    assert org._root("goal-demo")[1]["status"] == "needs_cto"


def test_interrupted_nested_cycle_preserves_both_uncertain_scopes(orch_state, tmp_path):
    initial(tmp_path)

    class Interrupt:
        def execute(self, order, attempt):
            raise KeyboardInterrupt("Mock nested lead interrupted")

    parent = AuthoredMockModel("lead-cycle", {"team": "dev"})
    with pytest.raises(KeyboardInterrupt):
        host.step(
            "demo", "nested", "dot", adapter=parent, adapter_factory=lambda protocol: Interrupt()
        )
    state = host._read("demo")
    pending = [k for k, t in state["turns"].items() if t["state"] == "started"]
    assert state["turns"]["nested"]["state"] == "applying" and len(pending) == 1
    assert (
        host.step("demo", "nested", "dot", adapter=parent)["turn"]["state"] == "applying"
        and parent.calls == 1
    )
    host.confirm_stopped("demo", "nested", "dot", "Parent inspected; no automatic action replay")
    with pytest.raises(ValueError, match="Uncertain"):
        host.step("demo", "still-blocked", "dev-lead", "dev", adapter=AuthoredMockModel("escalate"))
    host.confirm_stopped(
        "demo", pending[0], "dot", "Mock child process stopped; existing child actions inspected"
    )
    assert (
        host.step("demo", "after-stop", "dev-lead", "dev", adapter=AuthoredMockModel("escalate"))[
            "state"
        ]
        == "applied"
    )


def test_shipped_host_seed_and_disabled_policy(orch_state, tmp_path):
    import yaml

    setup(tmp_path)
    base = Path(__file__).resolve().parents[1] / "examples/host"
    seed = yaml.safe_load((base / "request.yaml").read_text())
    seed["cwd"] = str(tmp_path)
    policy = yaml.safe_load((base / "policy.yaml").read_text())
    assert host.prepare(seed, policy, "dot")["status"] == "ready"
    with pytest.raises(ValueError, match="disabled"):
        host.step("host-demo", "first", "dot")
    assert host._read("host-demo")["dispatches"] == 0


def test_bad_catalog_stops_before_host_budget(orch_state, tmp_path, monkeypatch):
    r, p = setup(tmp_path)
    p["actors"][0]["adapter"] = dict(
        kind="cli",
        enabled=True,
        binary="/configured/codex",
        model="unverified",
        preflight_receipt="/absent/receipt",
    )
    host.prepare(dict(request_id="demo", message="Plan only", cwd=str(tmp_path)), p, "dot")
    before = host._read("demo")
    with pytest.raises(ValueError, match="receipt"):
        host.step("demo", "unverified", "dot", allow_live=True)
    after = host._read("demo")
    assert {k: v for k, v in after.items() if k != "turns"} == {
        k: v for k, v in before.items() if k != "turns"
    }
    assert after["dispatches"] == 0 and before["turns"] == {}
    failed = after["turns"]["unverified"]
    assert failed["state"] == "preflight_failed" and not failed["invocation_started"]
    room = storage.read_state(storage.room_state_path(after["trajectory_room"]))
    event = room["context"]["preplanning"]["events"][-1]
    assert event["kind"] == "host_preflight_failed" and not event["details"]["budget_consumed"]
    assert host.step("demo", "unverified", "dot", allow_live=True)["turn"] == failed
    assert host._read("demo") == after
    assert (
        host.contract("demo", "dot")["resource_basis"]["subscription_observation"]
        == "not performed"
    )


def test_stop_unproven_host_turn_is_preserved_with_event_and_cli_exit2(
    orch_state, tmp_path, monkeypatch, capsys
):
    from types import SimpleNamespace

    _, policy = setup(tmp_path)
    host.prepare(
        dict(request_id="stop-proof", message="Offline fault injection", cwd=str(tmp_path)),
        policy,
        "dot",
    )

    class StopUnproven:
        calls = 0

        def execute(self, order, attempt):
            self.calls += 1
            error = RuntimeError("Owned descendant stop unproven")
            error.stop_unproven = True
            error.descendants = {"seen": 1, "stopped": [], "remaining": [424242]}
            raise error

    adapter = StopUnproven()
    monkeypatch.setattr(host, "adapter_from_config", lambda *a, **k: adapter)
    capsys.readouterr()
    args = SimpleNamespace(
        host_command="step",
        session="stop-proof",
        turn="plan",
        by="dot",
        team=None,
        allow_live=False,
    )
    assert host.cmd_host(args) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and "Owned descendant stop unproven" in captured.err
    state = host._read("stop-proof")
    turn = state["turns"]["plan"]
    assert adapter.calls == 1 and turn["state"] == "stop_unproven"
    assert turn["error"] == "Owned descendant stop unproven"
    assert turn["adapter_observation"]["descendants"]["remaining"] == [424242]
    room = storage.read_state(storage.room_state_path(state["trajectory_room"]))
    events = room["context"]["preplanning"]["events"]
    event = next(e for e in events if e["kind"] == "host_stop_unproven")
    assert event["details"] == {"automatic_retry": False, "quality_decision": "not_performed"}
    assert not any(e["kind"] == "host_proposal_rejected" for e in events)
    assert host.cmd_host(args) == 2 and adapter.calls == 1
    (tmp_path / "host-stop-unproven.json").write_text(
        json.dumps(dict(turn=turn, event=event), indent=2)
    )


def test_legacy_host_stop_unproven_blocks_fresh_turn_until_confirmed(orch_state, tmp_path):
    initial(tmp_path)
    assert not host.strict(host._read("demo")["policy"])

    class StopUnproven:
        calls = 0

        def execute(self, order, attempt):
            self.calls += 1
            error = RuntimeError("Owned descendant stop unproven")
            error.stop_unproven = True
            error.descendants = {"seen": 1, "stopped": [], "remaining": [424242]}
            raise error

    adapter = StopUnproven()
    with pytest.raises(RuntimeError, match="Owned descendant stop unproven"):
        host.step("demo", "stop-proof", "dev-lead", "dev", adapter=adapter)
    before = host._read("demo")["dispatches"]
    next_model = AuthoredMockModel("delegate", {"tasks": [spec("dev")]})
    with pytest.raises(ValueError, match="Uncertain prior turn"):
        host.step("demo", "after-stop-proof", "dev-lead", "dev", adapter=next_model)
    assert next_model.calls == 0 and host._read("demo")["dispatches"] == before
    assert (
        host.confirm_stopped(
            "demo", "stop-proof", "dot", "Fault fixture has no live process; operator confirms"
        )["status"]
        == "stopped"
    )
    assert (
        host.step("demo", "after-stop-proof", "dev-lead", "dev", adapter=next_model)["state"]
        == "applied"
    )
    assert next_model.calls == 1 and adapter.calls == 1
