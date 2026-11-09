"""Read-only, hash-bound execution inputs; never login, refresh or provider fallback."""

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
import re
import stat


AUTH_OVERRIDES = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "CLAUDE_CONFIG_DIR",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY",
)


def reference(value, name):
    if (
        not isinstance(value, dict)
        or set(value) != {"path", "sha256"}
        or not isinstance(value["path"], str)
        or not Path(value["path"]).is_absolute()
        or ".." in Path(value["path"]).parts
        or not isinstance(value["sha256"], str)
        or re.fullmatch("[0-9a-f]{64}", value["sha256"]) is None
    ):
        raise ValueError(name + " requires an absolute path and exact SHA256")
    return dict(value)


def _read(value, name):
    ref = reference(value, name)
    path = Path(ref["path"])
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise ValueError(name + " cannot traverse symlinks")
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 1024 * 1024:
        raise ValueError(name + " must be a bounded singly linked regular file")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != ref["sha256"]:
        raise ValueError(name + " hash changed; no provider start")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError(name + " must contain an object")
    return value


def max_environment(env):
    if any(key in env for key in AUTH_OVERRIDES):
        raise ValueError(
            "Max OAuth requires the existing auth/provider environment; no overrides or fallback"
        )


def max_route(value, binary_sha256, max_age_minutes=60):
    """Validate host-captured actual auth status, exposing no credentials or identities."""
    max_environment(os.environ)
    route = _read(value, "oauth_route")
    if (
        route.get("status") != "PASS"
        or route.get("auth_preserved") is not True
        or route.get("binary_sha256") != binary_sha256
    ):
        raise ValueError("Existing Max OAuth route/binary binding required")
    status_ref = reference(route.get("oauth_status_receipt"), "oauth_status_receipt")
    status = _read(status_ref, "oauth_status_receipt")
    auth, extra = status.get("auth_status"), status.get("extra_usage")
    if (
        not isinstance(auth, dict)
        or not isinstance(extra, dict)
        or status.get("status") != "PASS"
        or type(status.get("exit")) is not int
        or status["exit"] != 0
        or status.get("owned_group_stopped") is not True
        or auth.get("loggedIn") is not True
        or auth.get("authMethod") != "claude.ai"
        or auth.get("subscriptionType") != "max"
        or auth.get("apiProvider") != "firstParty"
        or extra.get("hasExtraUsageEnabled") is not False
    ):
        raise ValueError(
            "Actual first-party Max auth status with extra usage OFF and proven stop required"
        )
    if type(max_age_minutes) is not int or not 1 <= max_age_minutes <= 1440:
        raise ValueError("oauth_status_max_age_minutes must be 1..1440")
    try:
        stamp = datetime.fromisoformat(status["utc"].replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            raise ValueError("timezone missing")
        age = (datetime.now(timezone.utc) - stamp).total_seconds()
    except (KeyError, TypeError, AttributeError, ValueError) as exc:
        raise ValueError("Auth status timestamp must be timezone-aware") from exc
    if age < -10 or age > max_age_minutes * 60:
        raise ValueError(
            "Auth status observation expired or is in the future; capture read-only status again"
        )
    return {
        "route_receipt": dict(value),
        "receipt": status_ref,
        "observed_utc": status["utc"],
        "auth_method": "claude.ai",
        "subscription": "max",
        "provider": "firstParty",
        "extra_usage_enabled": False,
        "effective_dollar_cap_usd": None,
        "list_price_is_actual_billing": False,
        "observation_scope": "Hash-bound actual CLI auth-status observation, not a server billing query",
    }
