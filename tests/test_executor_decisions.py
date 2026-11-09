"""File decisions through the actual D1 subprocess/bridge/native path; no live."""

from pathlib import Path
from datetime import datetime, timezone
import json
import os
import sys
import pytest
import yaml
from executor import run
from tests.test_executor_run import ROOT, setup_run, invoke, rows, sha, verify_synthetic


def answer(out, result, option="resume", *, digest=None):
    packet_path = Path(result["decision_ref"]["path"])
    packet = json.loads(packet_path.read_text())
    path = packet_path.with_name(packet_path.stem + ".answer.json")
    value = dict(
        version=1,
        decision_id=packet["id"],
        decision_sha256=digest or result["decision_ref"]["sha256"],
        option=option,
        answer="Use the existing supported interpretation; retain all original acceptance checks",
    )
    path.write_text(json.dumps(value))
    return path


@pytest.fixture
def paused(tmp_path):
    policy, p, request, out = setup_run(tmp_path)
    obj = run.Execution(policy, request, out)
    try:
        obj.prepare()
        obj.observe_auth()
        obj.configure()
        obj.cli(["init"])
        for peer, kind, caps in [
            ("wire-cto", "reviewer", "review"),
            ("wire-lead", "worker", "team-lead,python,review"),
            ("wire-member", "worker", "python"),
            ("executor-inbox", "specialist", ""),
        ]:
            obj.cli(
                [
                    "peer",
                    "add",
                    peer,
                    "--type",
                    kind,
                    "--name",
                    peer,
                    "--cwd",
                    str(obj.task),
                    "--capabilities",
                    caps,
                ]
            )
        seed = obj.control / "request.json"
        run.save(
            seed,
            dict(
                request_id=obj.sid,
                cwd=str(obj.task),
                message=obj.request["goal"] + "\n" + (obj.task / "REQUIREMENTS.md").read_text(),
                constraints=obj.request["acceptance"],
            ),
        )
        obj.cli(
            [
                "host",
                "prepare",
                "--file",
                str(seed),
                "--policy",
                str(obj.native_policy),
                "--by",
                "wire-cto",
            ]
        )
        obj.cli(["host", "step", obj.sid, "--turn", "cto-plan", "--by", "wire-cto", "--allow-live"])
        # Test-author public question at a native boundary. This is not a model
        # judgment claim. The actual authority/transaction code records it.
        script = "from lib import hierarchy as org;org.escalate('goal-synthetic-d1','wire-cto','Which supported interpretation should the team use?')"
        env = {**os.environ, "KARAJAN_STATE_ROOT": str(obj.state), "PYTHONPATH": str(ROOT)}
        env.pop("KJ_BRIDGE_CONFIG", None)
        obj.process(
            [obj.python, "-B", "-c", script],
            out / "authored-question",
            cwd=ROOT,
            env=env,
            timeout=30,
        )
    finally:
        if getattr(obj, "run_lock", None):
            obj.run_lock.close()
    proc, result = invoke(policy, request, out)
    assert (
        proc.returncode == 3
        and result["status"] == "decision_required"
        and result["options"] == ["stop", "resume"]
    ), result
    assert result["counter"]["run"] == 1 and result["remaining_owned_pids"] == []
    return policy, p, request, out, result


def test_inbox_missing_wrong_correct_answer_resumes_native_once_and_accepts(paused):
    policy, p, request, out, result = paused
    packet_path = Path(result["decision_ref"]["path"])
    original = packet_path.read_bytes()
    packet = json.loads(original)
    assert (
        packet["question"] and packet["options"] and packet["evidence_refs"] and packet["deadline"]
    )
    assert packet["binding"] == json.loads((out / "manifest.json").read_text())["binding"]
    assert packet["resumable"] is True and packet["native"]["question_id"]
    assert not list((out / "phase-continuation").glob("*.json"))
    before = (out / "provider-ledger.jsonl").read_bytes()
    counter = (out.parent / "counter.jsonl").read_bytes()
    auth = len(list(out.glob("auth-*")))
    again, waiting = invoke(policy, request, out)
    assert again.returncode == 3 and waiting["decision_ref"] == result["decision_ref"]
    assert (out / "provider-ledger.jsonl").read_bytes() == before and (
        out.parent / "counter.jsonl"
    ).read_bytes() == counter
    assert len(list(out.glob("auth-*"))) == auth
    answer(out, result, digest="0" * 64)
    bad, rejected = invoke(policy, request, out)
    assert bad.returncode == 3 and "Answer does not match" in rejected["answer_error"]
    assert rejected["decision_ref"] == result["decision_ref"]
    assert (out / "provider-ledger.jsonl").read_bytes() == before and (
        out.parent / "counter.jsonl"
    ).read_bytes() == counter
    answer_path = answer(out, result)
    success, accepted = invoke(policy, request, out)
    assert success.returncode == 0 and accepted["accepted"] is True, accepted
    verify_synthetic(out, accepted, 9)
    assert not list((out / "phase-continuation").glob("*.json"))
    consumed = json.loads(packet_path.with_name(packet_path.stem + ".consumed.json").read_text())
    native = consumed["native"]
    event = native["resumed_event"]
    assert event["kind"] == "goal_resumed" and event["references"] == [
        native["directive_id"],
        native["question_id"],
    ]
    assert event["details"] == dict(budget_reset=False, quality_decision="not_performed")
    root = yaml.safe_load((out / "state/rooms/goal-synthetic-d1/state.yaml").read_text())[
        "context"
    ]["organization"]
    assert len([e for e in root["events"] if e["kind"] == "goal_resumed"]) == 1
    assert root["status"] == "accepted" and root["decisions"][-1]["answered"] is True
    assert packet_path.read_bytes() == original
    assert sha(answer_path) == consumed["submitted_answer_ref"]["sha256"]
    assert len(list((out / "answer-observations").glob("*.json"))) == 2
    ledger = (out / "provider-ledger.jsonl").read_bytes()
    counter = (out.parent / "counter.jsonl").read_bytes()
    repeated, done = invoke(policy, request, out)
    assert repeated.returncode == 0 and done["existing"] is True
    assert (out / "provider-ledger.jsonl").read_bytes() == ledger and (
        out.parent / "counter.jsonl"
    ).read_bytes() == counter
    (out / "inbox-acceptance-observation.json").write_text(
        json.dumps(
            dict(
                packet=result["decision_ref"],
                consumed=consumed,
                accepted=accepted,
                final_readonly_check=done,
            ),
            indent=2,
        )
    )


def test_stop_answer_is_terminal_and_never_replays(paused):
    policy, p, request, out, result = paused
    ledger = (out / "provider-ledger.jsonl").read_bytes()
    counter = (out.parent / "counter.jsonl").read_bytes()
    answer(out, result, "stop")
    proc, stopped = invoke(policy, request, out)
    assert proc.returncode == 3 and stopped["status"] == "STOPPED" and stopped["accepted"] is False
    again, still = invoke(policy, request, out)
    assert again.returncode == 3 and still["status"] == "STOPPED"
    assert (out / "provider-ledger.jsonl").read_bytes() == ledger and (
        out.parent / "counter.jsonl"
    ).read_bytes() == counter
    root = yaml.safe_load((out / "state/rooms/goal-synthetic-d1/state.yaml").read_text())[
        "context"
    ]["organization"]
    assert root["status"] == "needs_user" and not any(
        e["kind"] == "goal_resumed" for e in root["events"]
    )


def test_preplanning_question_records_new_goal_route_without_state_rewrite(tmp_path):
    policy, p, request, out = setup_run(tmp_path, "planning-question")
    proc, result = invoke(policy, request, out)
    assert (
        proc.returncode == 3
        and result["requires_new_goal"] is True
        and result["options"] == ["stop", "new-goal"]
    )
    packet = json.loads(Path(result["decision_ref"]["path"]).read_text())
    assert (
        packet["native"] is None
        and packet["resumable"] is False
        and "new bound goal" in packet["reason"]
    )
    state = yaml.safe_load((out / "state/runtime/host-sessions/synthetic-d1.yaml").read_text())
    assert state["root_room"] is None
    answer(out, result, "new-goal")
    proc, stopped = invoke(policy, request, out)
    assert (
        proc.returncode == 3
        and stopped["status"] == "STOPPED"
        and stopped["requires_new_goal"] is True
    )
    assert len([r for r in rows(out / "provider-ledger.jsonl") if r["event"] == "start"]) == 1


def test_strict_failed_episode_cannot_be_resumed_by_an_answer(tmp_path):
    policy, p, request, out = setup_run(tmp_path, "provider-error")
    proc, result = invoke(policy, request, out)
    assert proc.returncode == 3 and result["options"] == ["stop", "manual"]
    packet = json.loads(Path(result["decision_ref"]["path"]).read_text())
    assert packet["resumable"] is False
    ledger = (out / "provider-ledger.jsonl").read_bytes()
    counter = (out.parent / "counter.jsonl").read_bytes()
    answer(out, result, "resume")
    proc, rejected = invoke(policy, request, out)
    assert proc.returncode == 3 and "Answer does not match" in rejected["answer_error"]
    assert (out / "provider-ledger.jsonl").read_bytes() == ledger and (
        out.parent / "counter.jsonl"
    ).read_bytes() == counter
    assert not list((out / "decisions").glob("*.consumed.json"))


def test_changed_published_question_cannot_authorize_calls(paused):
    policy, p, request, out, result = paused
    path = Path(result["decision_ref"]["path"])
    packet = json.loads(path.read_text())
    packet["question"] = "Changed after publication"
    path.write_text(json.dumps(packet))
    ledger = (out / "provider-ledger.jsonl").read_bytes()
    counter = (out.parent / "counter.jsonl").read_bytes()
    proc, rejected = invoke(policy, request, out)
    assert proc.returncode == 3 and rejected["accepted"] is False and rejected.get("inbox_error")
    assert (out / "provider-ledger.jsonl").read_bytes() == ledger and (
        out.parent / "counter.jsonl"
    ).read_bytes() == counter


def test_expired_answer_does_not_start_a_process(paused, monkeypatch):
    policy, p, request, out, result = paused
    answer(out, result)
    obj = run.Execution(policy, request, out)

    class Clock:
        @staticmethod
        def now(zone):
            return datetime(2099, 1, 1, tzinfo=timezone.utc)

        fromisoformat = staticmethod(datetime.fromisoformat)

    obj.prepare()
    before = (out / "provider-ledger.jsonl").read_bytes()
    calls = []

    def forbidden(*args, **kwargs):
        calls.append(args)
        raise AssertionError("No process after expired decision")

    monkeypatch.setattr(run, "datetime", Clock)
    monkeypatch.setattr(run.subprocess, "Popen", forbidden)
    try:
        with pytest.raises(run.Decision, match="Decision deadline expired"):
            obj.consume_inbox()
    finally:
        obj.run_lock.close()
    assert calls == [] and (out / "provider-ledger.jsonl").read_bytes() == before
