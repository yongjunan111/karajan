"""Real fixed-D1 public subprocess path; no model, advisory never resumes."""

from pathlib import Path
import json
import pytest
import yaml
from tests.test_executor_run import setup_run, invoke, verify_synthetic, rows, sha


@pytest.mark.parametrize(
    "answer_bytes",
    [
        b'{"option":"stop","answer":"This cannot reopen quality"}',
        b"not a JSON answer; advisory replies are evidence only",
    ],
)
def test_final_report_question_is_nonblocking_advisory_and_answers_are_recorded_only(
    tmp_path, answer_bytes
):
    policy, p, request, out = setup_run(tmp_path, "report-question")
    proc, result = invoke(policy, request, out)
    assert (
        proc.returncode == 0
        and result["status"] == "DRY_RUN_ACCEPTED"
        and result["accepted"] is True
    ), result
    assert result["terminal_turn_state"] == "applied" and result["terminal_action"] == "escalate"
    ledger = verify_synthetic(out, result, 9)
    assert len(result["advisories"]) == 1
    reference = result["advisories"][0]
    path = Path(reference["path"])
    packet_bytes = path.read_bytes()
    packet = json.loads(packet_bytes)
    assert sha(path) == reference["sha256"] and packet["status"] == "advisory"
    assert (
        packet["advisory"] is packet["post_acceptance"] is True
        and packet["answer_expected"] is False
    )
    assert (
        packet["options"] == []
        and packet["resumable"] is False
        and packet["phase"] == "cto-final-report"
    )
    assert not list((out / "phase-continuation").glob("*.json"))
    native = yaml.safe_load((out / "state/rooms/goal-synthetic-d1/state.yaml").read_text())[
        "context"
    ]["organization"]
    assert native["status"] == "accepted" and "pending_question" not in native
    assert native["decisions"][-1]["advisory"] is native["decisions"][-1]["post_acceptance"] is True
    assert len([e for e in native["events"] if e["kind"] == "goal_accepted"]) == 1
    assert not any(e["kind"] == "goal_resumed" for e in native["events"])
    assert not native.get("user_directives")
    report = json.loads((out / "native-final-report.json").read_text())
    assert (
        report["accepted"] is True and report["evidence_current"] is True and report["issues"] == []
    )
    reads = [r for r in ledger if r["event"] == "review-read"]
    assert len(reads) == 1
    session = yaml.safe_load((out / "state/runtime/host-sessions/synthetic-d1.yaml").read_text())
    assert reads[0]["attempt"] == session["turns"]["cto-evaluate"]["attempt_id"]
    assert reads[0]["artifact_sha256"] == sha(out / "task/summarize.py") and reads[0][
        "oracle_receipt_sha256"
    ] == sha(out / "task/.validation/receipt.json")
    before = (out / "provider-ledger.jsonl").read_bytes()
    counter = (out.parent / "counter.jsonl").read_bytes()
    auth = list(out.glob("auth-*"))
    native_before = (out / "state/rooms/goal-synthetic-d1/state.yaml").read_bytes()
    reply = path.with_name(path.stem + ".answer.json")
    reply.write_bytes(answer_bytes)
    proc, again = invoke(policy, request, out)
    assert proc.returncode == 0 and again["existing"] is True and again["accepted"] is True, again
    assert (
        again["terminal_turn_state"] == "applied"
        and again["terminal_action"] == "escalate"
        and again["advisories"] == [reference]
    )
    assert (out / "provider-ledger.jsonl").read_bytes() == before and (
        out.parent / "counter.jsonl"
    ).read_bytes() == counter
    assert (out / "state/rooms/goal-synthetic-d1/state.yaml").read_bytes() == native_before
    assert list(out.glob("auth-*")) == auth and path.read_bytes() == packet_bytes
    ignored = list((out / "decisions").glob(path.stem + ".ignored-*.json"))
    assert len(ignored) == 1
    observed = json.loads(ignored[0].read_text())
    assert observed["ignored"] is True and observed["native_applied"] is False
    assert Path(observed["answer_ref"]["path"]).read_bytes() == answer_bytes and observed[
        "submitted_answer_ref"
    ]["sha256"] == sha(reply)
    assert not list((out / "decisions").glob("*.consumed.json"))
    before_ignored = ignored[0].read_bytes()
    proc, third = invoke(policy, request, out)
    assert (
        proc.returncode == 0
        and third["accepted"] is True
        and ignored[0].read_bytes() == before_ignored
    )
    assert (out / "provider-ledger.jsonl").read_bytes() == before and len(
        list((out / "decisions").glob(path.stem + ".ignored-*.json"))
    ) == 1
    (out / "advisory-acceptance-observation.json").write_text(
        json.dumps(
            dict(
                packet_ref=reference,
                packet=packet,
                first=result,
                repeated=again,
                ignored=observed,
                current_read=reads[0],
                native_final_report=report,
                model_processes=0,
            ),
            ensure_ascii=False,
            indent=2,
        )
    )
