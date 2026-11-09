"""Delete-free, inference-free latest-channel checks using authored HTTP responses."""

import json
from datetime import datetime, timezone, timedelta
from email.utils import format_datetime
from types import SimpleNamespace
import pytest
from lib import cli_latest as latest
from lib.cli_worker import CLIWorkerAdapter


def response(
    monkeypatch,
    provider="codex",
    version="9.8.7",
    age="0",
    date=None,
    redirect=False,
    status=200,
    name=None,
    broken=False,
):
    calls = []

    class Response:
        def __init__(self, req):
            self.url = req.full_url + ("/redirect" if redirect else "")
            self.status = status
            self.headers = {
                "Date": date or format_datetime(datetime.now(timezone.utc), usegmt=True),
                "Age": age,
            }

        def read(self, size):
            return (
                b"not-json"
                if broken
                else json.dumps(
                    {"name": name or latest.SOURCES[provider][1], "version": version}
                ).encode()
            )

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

    class Opener:
        def open(self, req, timeout):
            calls.append(req)
            assert timeout == 10
            return Response(req)

    monkeypatch.setattr(latest.urllib.request, "build_opener", lambda *a: Opener())
    return calls


@pytest.mark.parametrize("provider", ["codex", "claude"])
def test_latest_is_online_each_time_without_model_change(monkeypatch, provider):
    calls = response(monkeypatch, provider)
    for _ in range(2):
        assert latest.require_latest({"version": "9.8.7"}, provider)["version"] == "9.8.7"
    assert len(calls) == 2 and calls[0].full_url != calls[1].full_url
    assert all("no-cache" in r.get_header("Cache-control") for r in calls)


@pytest.mark.parametrize(
    "options",
    [
        {"version": "9.8.8"},
        {"version": "9.8.6"},
        {"version": "9.8.7-beta.1"},
        {"version": "9.8.7+nightly"},
        {"age": "1"},
        {"date": format_datetime(datetime.now(timezone.utc) - timedelta(hours=1), usegmt=True)},
        {"redirect": True},
        {"status": 304},
        {"name": "wrong-package"},
        {"broken": True},
    ],
)
def test_mismatch_cache_prerelease_malformed_fail_closed(monkeypatch, options):
    response(monkeypatch, **options)
    with pytest.raises(ValueError):
        latest.require_latest({"version": "9.8.7"})


def test_offline_no_cached_fallback(monkeypatch):
    class Offline:
        def open(self, *a, **k):
            raise OSError("offline")

    monkeypatch.setattr(latest.urllib.request, "build_opener", lambda *a: Offline())
    with pytest.raises(ValueError, match="offline execution blocked"):
        latest.require_latest({"version": "9.8.7"})


def test_redirect_handler_refuses_all_redirects():
    with pytest.raises(ValueError, match="redirected"):
        latest.NoRedirect().redirect_request()


def test_adapter_never_launches_when_latest_differs(monkeypatch):
    monkeypatch.setattr("lib.cli_preflight.inspect_cli", lambda *a: {"version": "9.8.7"})
    monkeypatch.setattr(
        "lib.cli_preflight.verify_receipt",
        lambda *a: {"cli": {"version": "9.8.7"}, "requested_model": "chosen-luna"},
    )
    response(monkeypatch, version="9.8.8")
    monkeypatch.setattr(
        "lib.cli_worker.subprocess.Popen", lambda *a, **k: pytest.fail("must not launch")
    )
    adapter = CLIWorkerAdapter(
        dict(
            enabled=True,
            binary="/explicit/codex",
            model="chosen-luna",
            preflight_receipt="/explicit/catalog",
        ),
        allow_live=True,
    )
    with pytest.raises(ValueError, match="not official latest"):
        adapter.execute({}, "attempt")
    assert adapter.model == "chosen-luna"


def test_path_changes_during_latest_check_fail_closed(monkeypatch):
    monkeypatch.setattr(
        "lib.cli_preflight.verify_receipt",
        lambda *a: {
            "cli": {"version": "9.8.7", "resolved_entrypoint": "/original"},
            "requested_model": "chosen-luna",
        },
    )
    identities = iter(
        [
            {"version": "9.8.7", "resolved_entrypoint": "/original"},
            {"version": "9.8.7", "resolved_entrypoint": "/changed"},
        ]
    )
    monkeypatch.setattr("lib.cli_preflight.inspect_cli", lambda *a: next(identities))
    response(monkeypatch)
    adapter = CLIWorkerAdapter(
        dict(
            enabled=True,
            binary="/explicit/codex",
            model="chosen-luna",
            preflight_receipt="/explicit/catalog",
        ),
        allow_live=True,
    )
    with pytest.raises(ValueError, match="changed during latest check"):
        adapter.preflight()


def test_official_mismatch_preserves_task_budget(monkeypatch):
    monkeypatch.setattr("lib.cli_preflight.inspect_cli", lambda *a: {"version": "9.8.7"})
    from lib import cto_runtime as runtime

    monkeypatch.setattr(runtime, "_load", lambda *a: ({}, {}, {}))
    monkeypatch.setattr(
        "lib.cli_preflight.verify_receipt", lambda *a: {"cli": {"version": "9.8.7"}}
    )
    response(monkeypatch, version="9.8.8")
    monkeypatch.setattr(
        runtime.storage,
        "transaction",
        lambda: pytest.fail("no state transaction/budget reservation"),
    )
    adapter = CLIWorkerAdapter(
        dict(
            enabled=True,
            binary="/explicit/codex",
            model="chosen-luna",
            preflight_receipt="/explicit/catalog",
        ),
        allow_live=True,
    )
    with pytest.raises(ValueError, match="not official latest"):
        runtime.execute("offline-task", adapter)
