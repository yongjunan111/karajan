"""Explicit local pinned Claude mode. The shared official-latest gate stays unchanged."""

import hashlib
import json
import platform
from pathlib import Path
import sys
import uuid
from datetime import datetime, timezone

POLICY = "user-pinned-readiness-2.1.302-v1"
VERSION = "2.1.302"
BINARY = str(Path.home() / ".local/share/claude/versions" / VERSION)
CHECKSUM = "5262ce9de86243fed0d21edc39b271555d56780d0112e2b194439fe1c6662d37"
ENDPOINT = "https://downloads.claude.ai/claude-code-releases/2.1.302/manifest.json"


def check_environment(env):
    if not isinstance(env, dict) or any(
        env.get(k) != "1" for k in ("DISABLE_AUTOUPDATER", "DISABLE_UPDATES")
    ):
        raise PermissionError("Both update controls must be1 in final Claude child environment")
    managed = Path("/Library/Application Support/ClaudeCode/managed-settings.json")
    if managed.exists():
        values = json.loads(managed.read_text()).get("env", {})
        if any(
            k in values and str(values[k]) != "1"
            for k in ("DISABLE_AUTOUPDATER", "DISABLE_UPDATES")
        ):
            raise PermissionError("Managed update-control conflict; no configuration change")


def local_match(identity, receipt=None):
    if (
        identity.get("configured_binary") != BINARY
        or identity.get("resolved_entrypoint") != BINARY
        or identity.get("version") != VERSION
    ):
        raise ValueError("Exact pinned path/version required; no fallback")
    p = Path(BINARY)
    if (
        p.is_symlink()
        or not p.is_file()
        or hashlib.sha256(p.read_bytes()).hexdigest() != CHECKSUM
        or identity.get("entrypoint_sha256") != CHECKSUM
    ):
        raise ValueError("Pinned binary drift; no provider start")
    if receipt is not None:
        if (
            receipt.get("policy") != POLICY
            or receipt.get("version") != VERSION
            or receipt.get("binary") != BINARY
            or receipt.get("binary_sha256") != CHECKSUM
            or receipt.get("official_checksum_verified") is not True
        ):
            raise ValueError("Legacy/different readiness policy rejected; no fallback")
    return {"binary": BINARY, "version": VERSION, "binary_sha256": CHECKSUM}


class PinnedContext:
    def __init__(self, receipt_ref):
        import copy
        from .execution_context import reference, _read

        self.receipt_ref = copy.deepcopy(reference(receipt_ref, "pinned_readiness"))
        pin = _read(self.receipt_ref, "pinned_readiness")
        if (
            pin.get("policy") != POLICY
            or pin.get("official_checksum_verified") is not True
            or pin.get("manifest", {}).get("endpoint") != ENDPOINT
        ):
            raise ValueError("Legacy readiness/latest policy rejected; no fallback")
        if (
            pin.get("binary") != BINARY
            or pin.get("binary_sha256") != CHECKSUM
            or pin.get("version") != VERSION
        ):
            raise ValueError("Different pinned binary rejected")
        if pin.get("update_controls") != {"DISABLE_AUTOUPDATER": "1", "DISABLE_UPDATES": "1"}:
            raise ValueError("Readiness update-control binding missing")
        if (
            not isinstance(pin.get("readiness_inputs_sha256"), str)
            or len(pin["readiness_inputs_sha256"]) != 64
        ):
            raise ValueError("Readiness input binding missing")
        if not isinstance(pin.get("cli_identity"), dict):
            raise ValueError("Readiness observed CLI identity missing")
        local_match(pin["cli_identity"], pin)
        self.receipt = copy.deepcopy(pin)

    def preflight(self, binary, provider="claude", expected_identity=None):
        import copy
        from .execution_context import _read

        if provider != "claude" or binary != BINARY:
            raise ValueError("Only exact pinned Claude binary allowed")
        if _read(self.receipt_ref, "pinned_readiness") != self.receipt:
            raise ValueError("Pinned receipt drift")
        identity = copy.deepcopy(self.receipt["cli_identity"])
        local_match(identity, self.receipt)
        if expected_identity is not None and identity != expected_identity:
            raise ValueError("Runtime identity differs from bound readiness")
        return {
            "cli": identity,
            "pinned_readiness": copy.deepcopy(self.receipt_ref),
            "policy": POLICY,
            "runtime_network_metadata_queries": 0,
            "runtime_metadata_subprocesses": 0,
        }


def configure_execution(receipt_ref):
    """Construct one adapter-owned context; never mutates module admission state."""
    return PinnedContext(receipt_ref)


def preflight_cli(binary, provider="claude", expected_identity=None, *, context):
    return context.preflight(binary, provider, expected_identity)
