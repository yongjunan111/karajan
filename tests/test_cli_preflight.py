"""Metadata/validation only: no model, server, credential or deletion operations."""

import json
from datetime import datetime, timezone, timedelta
from pathlib import Path
from types import SimpleNamespace
import pytest
from lib import cli_preflight as pre, storage, cto
from lib.cto_runtime import execute, adapter_from_config
from tests.test_cto import orch_state, setup, contract, policy


def receipt(tmp_path, monkeypatch):
    binary = tmp_path / "codex"
    binary.write_text("fake-entrypoint")
    binary.chmod(0o700)
    calls = []

    def run(cmd, **kwargs):
        calls.append(cmd)
        assert cmd == [str(binary), "--version"]
        assert not any("KEY" in k for k in kwargs["env"])
        return SimpleNamespace(stdout="codex-cli 9.8.7\n", returncode=0)

    monkeypatch.setattr(pre.subprocess, "run", run)
    identity = pre.inspect_cli(str(binary))
    data = {
        "schema_version": 1,
        "cli": identity,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "catalog_source": {
            "method": "model/list",
            "binary": str(binary),
            "resolved_entrypoint": str(binary),
            "cli_version": "9.8.7",
        },
        "models": [{"model": "operator-choice"}],
    }
    target = tmp_path / "receipt.json"
    target.write_text(json.dumps(data))
    return binary, target, data, calls


def test_receipt_identity_and_no_api_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "not-a-real-key")
    binary, path, data, calls = receipt(tmp_path, monkeypatch)
    result = pre.verify_receipt(str(binary), "operator-choice", str(path))
    assert (
        result["cli"]["version"] == "9.8.7"
        and result["subscription_observation"] == "not performed"
    )
    assert len(calls) == 2 and result["catalog_receipt_sha256"]


@pytest.mark.parametrize(
    "change", ["old", "future", "version", "path", "model", "fingerprint", "provenance"]
)
def test_invalid_receipt_stops(tmp_path, monkeypatch, change):
    binary, path, data, calls = receipt(tmp_path, monkeypatch)
    model = "operator-choice"
    if change == "old":
        data["checked_at"] = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    if change == "future":
        data["checked_at"] = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    if change == "version":
        data["cli"]["version"] = "0.0.1"
    if change == "path":
        data["cli"]["configured_binary"] = "/other/codex"
    if change == "model":
        model = "missing-model"
    if change == "fingerprint":
        binary.write_text("changed-entrypoint")
    if change == "provenance":
        data["catalog_source"]["method"] = "guessed-list"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        pre.verify_receipt(str(binary), model, str(path))


def test_path_default_and_symlink_receipt_rejected(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="absolute"):
        pre.inspect_cli("codex")
    binary, path, data, calls = receipt(tmp_path, monkeypatch)
    link = tmp_path / "link.json"
    link.symlink_to(path)
    with pytest.raises(ValueError, match="receipt"):
        pre.verify_receipt(str(binary), "operator-choice", str(link))


def test_failed_preflight_preserves_task_budget_and_state(orch_state, tmp_path, monkeypatch):
    setup(tmp_path)
    h = cto.prepare(contract(tmp_path), policy())["handoff"]
    before = storage.read_state(storage.handoff_path(h))
    adapter = adapter_from_config(
        dict(
            kind="cli",
            enabled=True,
            binary="/configured/codex",
            model="missing",
            preflight_receipt="/absent/receipt",
        ),
        allow_live=True,
    )

    def forbidden(*a, **kw):
        raise AssertionError("No inference process permitted")

    monkeypatch.setattr(pre.subprocess, "Popen", forbidden)
    with pytest.raises(ValueError, match="receipt"):
        execute(h, adapter)
    assert storage.read_state(storage.handoff_path(h)) == before


def test_existing_output_is_not_replaced(tmp_path, monkeypatch):
    output = tmp_path / "existing.json"
    output.write_text("keep")
    monkeypatch.setattr(pre, "capture_catalog", lambda *a: pytest.fail("must not query"))
    with pytest.raises(ValueError):
        pre.cmd_cli_preflight(SimpleNamespace(output=str(output), binary="/configured/codex"))
    assert output.read_text() == "keep"


def test_cli_entry_reports_invalid_input_without_traceback(tmp_path, capsys):
    output = tmp_path / "existing.json"
    output.write_text("{}")
    code = pre.run_cli_preflight(SimpleNamespace(output=str(output), binary="/configured/codex"))
    err = capsys.readouterr().err
    assert (
        code == 1
        and err.startswith("Error: Use a new absolute output path")
        and "Traceback" not in err
    )
    assert output.read_text() == "{}"


def test_capture_only_metadata_requests(tmp_path, monkeypatch):
    import io

    binary, path, data, calls = receipt(tmp_path, monkeypatch)
    processes = []

    class FakeMetadata:
        def __init__(self, command, **kwargs):
            self.command = command
            self.stdin = io.StringIO()
            self.stdout = io.StringIO(
                json.dumps({"id": 1, "result": {}})
                + "\n"
                + json.dumps(
                    {
                        "id": 2,
                        "result": {"data": [{"model": "operator-choice"}], "nextCursor": None},
                    }
                )
                + "\n"
            )
            self.stopped = False
            processes.append(self)

        def terminate(self):
            self.stopped = True

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(pre.subprocess, "Popen", FakeMetadata)
    monkeypatch.setattr(pre.select, "select", lambda readers, *a: (readers, [], []))
    result = pre.capture_catalog(str(binary))
    requests = [json.loads(line) for line in processes[0].stdin.getvalue().splitlines()]
    assert [r["method"] for r in requests] == ["initialize", "initialized", "model/list"]
    assert processes[0].stopped and processes[0].command[0] == str(binary)
    assert (
        result["model_inference_calls"] == 0 and result["catalog_source"]["cli_version"] == "9.8.7"
    )
