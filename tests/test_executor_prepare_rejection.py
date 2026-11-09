"""A process that never prepared a run must not write into that run's inbox."""

import json

import pytest

from executor import run


@pytest.mark.parametrize(
    "message",
    [
        "Run already active; no duplicate controller",
        "Existing output is not the same bound run",
    ],
)
def test_prepare_failure_is_rejected_without_a_decision_packet(
    tmp_path, monkeypatch, capsys, message
):
    out = tmp_path / "run"
    out.mkdir()
    # State of a run that belongs to another controller or another binding.
    (out / "manifest.json").write_text(
        json.dumps({"binding": {"other_run": True}, "started_utc": "2026-11-09T00:00:00+00:00"})
    )
    before = sorted(path.relative_to(out).as_posix() for path in out.rglob("*"))

    execution = run.Execution.__new__(run.Execution)
    execution.out = out
    execution.prepared = False
    execution.run_lock = None
    execution.commands = []
    execution.synthetic = False

    def execute():
        raise run.Decision(message)

    def publish_decision(result):
        raise AssertionError("publish_decision must not run before prepare() completes")

    execution.execute = execute
    execution.publish_decision = publish_decision
    monkeypatch.setattr(run, "Execution", lambda *args: execution)

    code = run.main(["--policy", "unused", "--request", "unused", "--out", str(out)])
    result = json.loads(capsys.readouterr().out)

    assert code == 2
    assert result["status"] == "REJECTED" and result["accepted"] is False
    assert message in result["error"]
    assert sorted(path.relative_to(out).as_posix() for path in out.rglob("*")) == before
