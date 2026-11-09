"""Reach historical-parent binding after the active member remains valid.

The observer returns the exact real read values. Only isolated fixture state is
written during setup; the attempted next native execution must write nothing.
"""

import copy
import hashlib
import json
from pathlib import Path

import pytest

from lib import hierarchy as org, storage
from lib.hierarchy_sequence import HierarchyStopped
from tests.test_revision1_core_smoke import orch_state
from tests.test_strict_member_native_worker import native, Probe, fail, hide, invoke, hashes


def test_hidden_member_bad_parent_reaches_historical_fence_before_preflight(
    orch_state, tmp_path, monkeypatch
):
    rid, first, second = native(tmp_path, "strict")
    failed = fail(first)
    original_first = org._read(first)
    original_second = org._read(second)
    shared_parent = original_first["execution"]["hierarchy"]["parent"]
    assert original_second["execution"]["hierarchy"]["parent"] == shared_parent
    original_parent = org._read(shared_parent)
    assert original_parent["execution"]["hierarchy"]["scope"] == "team"
    parent_path = Path(storage.handoff_path(shared_parent))
    parent_bytes = parent_path.read_bytes()

    hide(rid, first)
    root, organization = org._root(rid)
    assert first not in organization["teams"]["dev"]["children"]
    assert second in organization["teams"]["dev"]["children"]
    assert organization["teams"]["dev"]["handoff"] == shared_parent
    event = copy.deepcopy(
        next(
            e
            for e in organization["events"]
            if e["kind"] == "member_failed" and e["handoff"] == first
        )
    )
    assert event["root_room"] == rid
    assert event["details"]["attempt_id"] == failed["attempt_id"]
    assert event["references"][0] == failed["attempt_id"]
    assert event["actor"] == original_first["handoff"]["to"]
    assert event["details"]["contract_sha256"] == org.digest(original_first["task"])

    # Keep the active second's actual parent completely unchanged. The hidden
    # first alone names this separate retained parent with an invalid scope.
    historical_parent = "history-parent-fixture"
    history_path = Path(storage.handoff_path(historical_parent))
    assert not history_path.exists()
    bad_parent = copy.deepcopy(original_parent)
    bad_parent["handoff"]["id"] = historical_parent
    bad_parent["execution"]["hierarchy"]["scope"] = "member"
    storage.write_state(str(history_path), bad_parent)
    original_first["execution"]["hierarchy"]["parent"] = historical_parent
    storage.write_state(storage.handoff_path(first), original_first)
    assert parent_path.read_bytes() == parent_bytes
    assert org._read(second) == original_second
    assert org._read(second)["execution"]["hierarchy"]["parent"] == shared_parent
    assert next(e for e in org._root(rid)[1]["events"] if e["id"] == event["id"]) == event

    before = hashes()
    real_read = org._read
    reads = []

    def observe_read(hid):
        value = real_read(hid)
        reads.append(hid)
        return value

    monkeypatch.setattr(org, "_read", observe_read)
    adapter = Probe("dev-next.txt")
    with pytest.raises(HierarchyStopped) as stopped:
        invoke("core", second, adapter)
    assert str(stopped.value) == "Unverifiable strict historical member evidence"
    assert stopped.value.evidence == {"root_room": rid, "event": event}
    assert reads == [second, shared_parent, first, historical_parent]
    assert adapter.preflights == adapter.calls == 0
    assert hashes() == before
    assert parent_path.read_bytes() == parent_bytes
    print(
        "HISTORICAL_PARENT_FENCE_EVIDENCE "
        + json.dumps(
            {
                "root_room": rid,
                "active_second": second,
                "hidden_first": first,
                "unchanged_active_parent": shared_parent,
                "historical_parent": historical_parent,
                "actual_reads": reads,
                "exception_type": type(stopped.value).__name__,
                "exception_message": str(stopped.value),
                "evidence": stopped.value.evidence,
                "next_preflight_calls": adapter.preflights,
                "next_execute_calls": adapter.calls,
                "state_files_unchanged": hashes() == before,
                "state_file_count": len(before),
                "state_before_inventory_sha256": hashlib.sha256(
                    json.dumps(before, sort_keys=True).encode()
                ).hexdigest(),
                "state_after_inventory_sha256": hashlib.sha256(
                    json.dumps(hashes(), sort_keys=True).encode()
                ).hexdigest(),
                "original_parent_bytes_unchanged": parent_path.read_bytes() == parent_bytes,
            },
            sort_keys=True,
        )
    )
