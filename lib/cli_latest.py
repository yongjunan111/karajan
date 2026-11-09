"""Mandatory online official latest-release gate; no installer or model execution."""

import json
import re
import time
import urllib.request
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

SOURCES = {
    "codex": ("https://registry.npmjs.org/@openai%2Fcodex/latest", "@openai/codex"),
    "claude": (
        "https://registry.npmjs.org/@anthropic-ai%2Fclaude-code/latest",
        "@anthropic-ai/claude-code",
    ),
}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError("Official latest endpoint redirected; execution blocked")


def require_latest(identity, provider="codex"):
    if provider not in SOURCES:
        raise ValueError("Unsupported official CLI channel")
    endpoint, package = SOURCES[provider]
    # No local cache, proxy, auth header, redirect or fallback. Nonce prevents stale
    # URL-cache reuse; no-cache asks the official CDN to revalidate its own cache.
    url = endpoint + "?karajan_check=" + str(time.time_ns())
    request = urllib.request.Request(
        url,
        headers={
            "Cache-Control": "no-cache, max-age=0",
            "Pragma": "no-cache",
            "Accept": "application/json",
        },
    )
    started = time.monotonic()
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        with opener.open(request, timeout=10) as response:
            if response.status != 200 or response.url != url:
                raise ValueError("Unexpected official latest response")
            raw = response.read(65537)
            if len(raw) > 65536:
                raise ValueError("Official latest metadata exceeds bound")
            stamp = parsedate_to_datetime(response.headers["Date"])
            age = float(response.headers.get("Age", "0"))
            if stamp.tzinfo is None or not 0 <= age <= 0:
                raise ValueError("Cached official metadata is not freshly validated")
            now = datetime.now(timezone.utc)
            elapsed = (now - stamp).total_seconds()
            if not -10 <= elapsed <= 120 or time.monotonic() - started > 15:
                raise ValueError("Official latest freshness cannot be established")
            metadata = json.loads(raw)
            version = metadata.get("version")
            if (
                metadata.get("name") != package
                or not isinstance(version, str)
                or not re.fullmatch(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", version)
            ):
                raise ValueError("Official latest is not a verified stable semantic version")
            if identity.get("version") != version:
                raise ValueError(
                    "Installed CLI is not official latest; update explicitly, then refresh catalog; no older/newer fallback"
                )
            return {
                "provider": provider,
                "channel": "npm latest; stable semver only",
                "endpoint": endpoint,
                "version": version,
                "checked_at": now.isoformat(),
                "response_date": response.headers["Date"],
                "response_age": age,
                "cache_rule": "fresh online request per gate; no offline/cache fallback; Date <=120s and Age=0",
                "update_action": "not performed by harness",
            }
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(
            "Official latest verification unavailable; offline execution blocked"
        ) from exc


def preflight_cli(
    binary, provider="codex", expected_identity=None, *, mode="official_latest", pinned_context=None
):
    """Shared gate for one-shot adapters, dispatch and standalone launchers."""
    if mode == "pinned_readiness":
        from .cli_pinned import PinnedContext

        if not isinstance(pinned_context, PinnedContext):
            raise ValueError("Explicit adapter-bound pinned context required")
        return pinned_context.preflight(binary, provider, expected_identity)
    if mode != "official_latest" or pinned_context is not None:
        raise ValueError("Conflicting or unsupported CLI gate mode; no fallback")
    from .cli_preflight import inspect_cli

    identity = inspect_cli(binary, provider)
    if expected_identity is not None and identity != expected_identity:
        raise ValueError("CLI path/version/fingerprint does not match catalog identity")
    official = require_latest(identity, provider)
    if inspect_cli(binary, provider) != identity:
        raise ValueError(
            "CLI path/version/fingerprint changed during latest check; execution blocked"
        )
    return {"cli": identity, "official_latest": official}
