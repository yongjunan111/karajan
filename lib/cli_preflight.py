"""Read-only CLI identity/catalog receipts. No inference, login, or installation."""

import hashlib
import json
import os
import re
import select
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path


def safe_environment():
    # Existing CLI can use its own OAuth path; API key variables are never copied.
    return {
        **{
            k: os.environ[k]
            for k in ("HOME", "PATH", "USER", "LOGNAME", "LANG", "TMPDIR", "CODEX_HOME")
            if k in os.environ
        },
        "DISABLE_AUTOUPDATER": "1",
        "DISABLE_UPDATES": "1",
    }


def inspect_cli(binary, provider="codex"):
    if not isinstance(binary, str) or not Path(binary).is_absolute():
        raise ValueError("Explicit absolute CLI binary is required; PATH selection is disabled")
    configured = Path(binary)
    try:
        resolved = configured.resolve(strict=True)
    except OSError as exc:
        raise ValueError("Configured CLI does not exist") from exc
    if not resolved.is_file() or not os.access(configured, os.X_OK):
        raise ValueError("Configured CLI is not executable")
    proc = subprocess.run(
        [str(configured), "--version"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        timeout=10,
        env=safe_environment(),
    )
    pattern = (
        r"codex-cli ([0-9]+\.[0-9]+\.[0-9]+(?:[-+][A-Za-z0-9.-]+)?)\s*"
        if provider == "codex"
        else r"([0-9]+\.[0-9]+\.[0-9]+) \(Claude Code\)\s*"
    )
    match = re.fullmatch(pattern, proc.stdout or "")
    if proc.returncode != 0 or not match:
        raise ValueError("Cannot verify selected CLI version")
    fingerprint = hashlib.sha256()
    with resolved.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            fingerprint.update(chunk)
    return {
        "configured_binary": str(configured),
        "resolved_entrypoint": str(resolved),
        "version": match.group(1),
        "entrypoint_sha256": fingerprint.hexdigest(),
        "fingerprint_scope": "resolved entrypoint; packaged wrappers may launch another executable",
    }


def capture_catalog(binary):
    """Invoke only initialize/model-list; never turn/start or account/auth methods."""
    identity = inspect_cli(binary)
    command = [
        binary,
        "app-server",
        "-c",
        'model_provider="openai"',
        "-c",
        'forced_login_method="chatgpt"',
        "-c",
        "hide_agent_reasoning=true",
        "-c",
        "feedback.enabled=false",
    ]
    proc = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        env=safe_environment(),
    )

    def request(number, method, params):
        proc.stdin.write(json.dumps({"id": number, "method": method, "params": params}) + "\n")
        proc.stdin.flush()
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            ready, _, _ = select.select([proc.stdout], [], [], 1)
            if not ready:
                continue
            line = proc.stdout.readline()
            if not line:
                raise ValueError("CLI metadata process ended before response")
            msg = json.loads(line)
            if msg.get("id") == number:
                if "error" in msg:
                    raise ValueError("CLI metadata request failed; no model call attempted")
                return msg["result"]
        raise ValueError("CLI metadata request timeout; no model call attempted")

    try:
        request(1, "initialize", {"clientInfo": {"name": "karajan-cli-preflight", "version": "1"}})
        proc.stdin.write('{"method":"initialized"}\n')
        proc.stdin.flush()
        models = []
        cursor = None
        pages = 0
        while True:
            params = {"limit": 100, "includeHidden": False}
            if cursor:
                params["cursor"] = cursor
            response = request(pages + 2, "model/list", params)
            pages += 1
            for item in response["data"]:
                models.append(
                    {
                        k: item.get(k)
                        for k in (
                            "id",
                            "model",
                            "displayName",
                            "description",
                            "isDefault",
                            "hidden",
                        )
                    }
                )
            cursor = response.get("nextCursor")
            if not cursor:
                break
            if pages >= 10:
                raise ValueError("Catalog pagination exceeded bound")
        return {
            "schema_version": 1,
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "cli": identity,
            "catalog_source": {
                "method": "model/list",
                "params": {"limit": 100, "includeHidden": False},
                "pages": pages,
                "binary": identity["configured_binary"],
                "resolved_entrypoint": identity["resolved_entrypoint"],
                "cli_version": identity["version"],
                "scope": "effective CLI catalog; config/cache provenance not exposed by protocol; not guaranteed latest server inventory",
            },
            "models": models,
            "subscription_observation": "not performed",
            "model_inference_calls": 0,
        }
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def verify_receipt(binary, model, receipt_path, max_age_minutes=60):
    if not isinstance(model, str) or not model:
        raise ValueError("Explicit model and catalog receipt required")
    if not isinstance(receipt_path, str) or not Path(receipt_path).is_absolute():
        raise ValueError("Absolute preflight_receipt path required")
    if type(max_age_minutes) is not int or not 1 <= max_age_minutes <= 1440:
        raise ValueError("Invalid preflight freshness limit")
    path = Path(receipt_path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 1024 * 1024:
        raise ValueError("Invalid preflight receipt file")
    receipt = json.loads(path.read_text())
    identity = inspect_cli(binary)
    if receipt.get("schema_version") != 1 or receipt.get("cli") != identity:
        raise ValueError("CLI path/version/fingerprint changed; capture a new receipt")
    source = receipt.get("catalog_source") or {}
    if (
        source.get("method") != "model/list"
        or source.get("binary") != identity["configured_binary"]
        or source.get("resolved_entrypoint") != identity["resolved_entrypoint"]
        or source.get("cli_version") != identity["version"]
    ):
        raise ValueError("Model catalog provenance does not match selected CLI")
    checked = datetime.fromisoformat(receipt["checked_at"])
    if checked.tzinfo is None:
        raise ValueError("Receipt timestamp requires timezone")
    age = (datetime.now(timezone.utc) - checked).total_seconds() / 60
    if age < 0 or age > max_age_minutes:
        raise ValueError("Model catalog receipt expired; capture a new receipt")
    models = receipt.get("models")
    if not isinstance(models, list) or model not in {
        m.get("model") for m in models if isinstance(m, dict)
    }:
        raise ValueError("Selected model is not in this CLI catalog receipt; no automatic fallback")
    return {
        "cli": identity,
        "requested_model": model,
        "catalog_source": source,
        "catalog_checked_at": receipt["checked_at"],
        "catalog_receipt_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "subscription_observation": "not performed",
    }


def cmd_cli_preflight(args):
    output = Path(args.output)
    if not output.is_absolute() or output.is_symlink() or output.exists():
        raise ValueError("Use a new absolute output path; existing receipts are preserved")
    receipt = capture_catalog(args.binary)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x") as stream:
        json.dump(receipt, stream, ensure_ascii=False, indent=2)
    print(json.dumps(receipt, ensure_ascii=False, indent=2))


def run_cli_preflight(args):
    """CLI entry point: report invalid input as one error line, not a traceback."""
    try:
        cmd_cli_preflight(args)
    except (ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0
