"""Authored offline transports, real gate algorithms in a fresh Python process."""

from pathlib import Path
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from email.utils import format_datetime

root, mode = Path(sys.argv[1]), sys.argv[2]
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from lib import cli_latest, cli_pinned, cli_preflight, cli_worker

events = []


class Response:
    def __init__(self, request):
        self.url = request.full_url
        self.status = 200
        self.headers = {
            "Date": format_datetime(datetime.now(timezone.utc), usegmt=True),
            "Age": "0",
        }

    def read(self, size):
        provider = "codex" if "openai" in self.url else "claude"
        events.append({"transport": "authored HTTP metadata", "provider": provider})
        return json.dumps({"name": cli_latest.SOURCES[provider][1], "version": "9.8.7"}).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass


class Opener:
    def open(self, request, timeout):
        return Response(request)


cli_latest.urllib.request.build_opener = lambda *args: Opener()

binary = root / ("codex-fixture" if mode == "codex" else "claude-fixture")
version = "codex-cli 9.8.7" if mode == "codex" else "9.8.7 (Claude Code)"
binary.write_text(
    "#!"
    + sys.executable
    + '\nimport sys\nif sys.argv[1:]==["--version"]:\n print('
    + repr(version)
    + ');sys.exit(0)\nraise RuntimeError("No inference invocation permitted")\n'
)
binary.chmod(0o700)
config = dict(
    enabled=True,
    provider="codex" if mode == "codex" else "claude",
    binary=str(binary),
    model="fixture-model",
)
if mode == "codex":
    identity = cli_preflight.inspect_cli(str(binary))
    receipt = dict(
        schema_version=1,
        checked_at=datetime.now(timezone.utc).isoformat(),
        cli=identity,
        catalog_source=dict(
            method="model/list",
            binary=str(binary),
            resolved_entrypoint=str(binary),
            cli_version="9.8.7",
        ),
        models=[{"model": "fixture-model"}],
    )
    path = root / "catalog.json"
    path.write_text(json.dumps(receipt))
    config["preflight_receipt"] = str(path)
else:
    config["max_budget_usd"] = 1

if mode in ("pinned", "pin-then-api"):
    # Fixture identity constants only; validation, hash checks and mode routing are real.
    cli_pinned.BINARY = str(binary)
    cli_pinned.CHECKSUM = hashlib.sha256(binary.read_bytes()).hexdigest()
    identity = dict(
        configured_binary=str(binary),
        resolved_entrypoint=str(binary),
        version=cli_pinned.VERSION,
        entrypoint_sha256=cli_pinned.CHECKSUM,
    )
    pin = dict(
        policy=cli_pinned.POLICY,
        official_checksum_verified=True,
        manifest={"endpoint": cli_pinned.ENDPOINT},
        binary=str(binary),
        binary_sha256=cli_pinned.CHECKSUM,
        version=cli_pinned.VERSION,
        update_controls={"DISABLE_AUTOUPDATER": "1", "DISABLE_UPDATES": "1"},
        readiness_inputs_sha256="1" * 64,
        cli_identity=identity,
    )
    path = root / "pin.json"
    path.write_text(json.dumps(pin))
    pinned = {
        **config,
        "pinned_readiness": {
            "path": str(path),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        },
    }
    first = cli_worker.CLIWorkerAdapter(pinned, allow_live=True)
    pin_result = first.preflight()
    assert events == [] and pin_result["runtime_metadata_subprocesses"] == 0
    other = cli_worker.CLIWorkerAdapter(pinned, allow_live=True)
    other.preflight()
    assert first.pin_context is not other.pin_context
    assert first.pin_context.receipt_ref == other.pin_context.receipt_ref
    assert not any(hasattr(cli_pinned, key) for key in ("_PIN", "_PIN_REF", "_READINESS"))
    if mode == "pinned":
        result = pin_result
    else:
        result = cli_worker.CLIWorkerAdapter(config, allow_live=True).preflight()
        assert "official_latest" in result and "pinned_readiness" not in result
else:
    result = cli_worker.CLIWorkerAdapter(config, allow_live=True).preflight()
print(
    json.dumps(
        {
            "mode": mode,
            "pid": os.getpid(),
            "result": result,
            "transport_events": events,
            "model_calls": 0,
        }
    )
)
