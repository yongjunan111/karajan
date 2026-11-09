"""Native strict worker fences; authored local adapters, no real providers.

History contrast mutations are explicit test inputs, never product recovery.
"""

import copy
import json
import hashlib
from pathlib import Path

import pytest

from lib import cto_runtime as runtime, hierarchy as org, storage
from lib.hierarchy_sequence import HierarchyStopped
from tests.test_hierarchy import setup, prepare_reviewed, spec, EditFixture
from tests.test_revision1_core_smoke import orch_state


class Probe(EditFixture):
    def __init__(self, path, status="success", during_preflight=None):
        super().__init__({path: "interface=v2"}, status)
        self.preflights = self.calls = 0
        self.during_preflight = during_preflight

    def preflight(self):
        self.preflights += 1
        if self.during_preflight:
            self.during_preflight()

    def execute(self, order, attempt):
        self.calls += 1
        return super().execute(order, attempt)


class UnknownStop(RuntimeError):
    stop_unproven = True


class StopProbe(Probe):
    def execute(self, order, attempt):
        self.calls += 1
        raise UnknownStop("Authored owned-process stop remains unproven")


def native(tmp, mode="strict"):
    request, policy = setup(tmp)
    policy["limits"]["max_dispatches"] = 60
    policy["failure_policy"] = mode
    request["teams"][0]["owned_files"].append("dev-next.txt")
    rid = prepare_reviewed(request, policy)["room"]
    second = spec("dev", "two")
    second["evidence_checks"][0]["path"] = "dev-next.txt"
    children = org.delegate(rid, "dev", "dev-lead", [spec("dev"), second])["children"]
    return rid, children[0], children[1]


def invoke(entry, hid, adapter):
    if entry == "org":
        return org.execute_member(hid, "dev-lead", adapter)
    token = org._CONTROL.set(True)
    try:
        return runtime.execute(hid, adapter, actor="dev-lead")
    finally:
        org._CONTROL.reset(token)


def hashes():
    root = Path(storage.ORCHESTRATOR_DIR)
    return {
        str(f.relative_to(root)): hashlib.sha256(f.read_bytes()).hexdigest()
        for f in root.rglob("*")
        if f.is_file()
    }


def fail(first, unknown=False):
    adapter = StopProbe("dev.txt") if unknown else Probe("dev.txt", "failed")
    if unknown:
        with pytest.raises(UnknownStop):
            invoke("org", first, adapter)
    else:
        result = invoke("org", first, adapter)
        assert result["state"] == "failed" and result["result"]["exit_code"] == 1
    assert adapter.preflights == adapter.calls == 1
    return copy.deepcopy(org._read(first)["execution"]["cto"]["runtime"])


def hide(rid, first):
    root, organization = org._root(rid)
    organization["teams"]["dev"]["children"].remove(first)
    org._save(rid, root)


@pytest.mark.parametrize("entry", ["org", "core"])
@pytest.mark.parametrize("mode", ["strict", "legacy"])
def test_failed_member_blocks_new_native_worker_before_preflight(orch_state, tmp_path, entry, mode):
    rid, first, second = native(tmp_path, mode)
    failed = fail(first)
    adapter = Probe("dev-next.txt")
    before = hashes()
    if mode == "strict":
        with pytest.raises(HierarchyStopped) as raised:
            invoke(entry, second, adapter)
        assert failed["attempt_id"] in str(raised.value.evidence)
        assert adapter.preflights == adapter.calls == 0 and hashes() == before
        assert not org._read(second)["execution"]["cto"].get("runtime")
    else:
        assert invoke(entry, second, adapter)["state"] == "returned"
        assert adapter.preflights == adapter.calls == 1


@pytest.mark.parametrize("entry", ["org", "core"])
def test_existing_failed_runtime_is_readable_without_preflight(orch_state, tmp_path, entry):
    _, first, _ = native(tmp_path)
    failed = fail(first)
    adapter = Probe("dev.txt")
    before = hashes()
    assert invoke(entry, first, adapter) == {"status": "existing", "runtime": failed}
    assert adapter.preflights == adapter.calls == 0 and hashes() == before


def test_strict_reservation_fence_writes_nothing(orch_state, tmp_path):
    _, first, second = native(tmp_path)
    fail(first)
    # A caller-provided clean second state is not authority over the root.
    state = org._read(second)
    before = hashes()
    with storage.transaction():
        with pytest.raises(HierarchyStopped):
            org.reserve_member(state, "dev-lead")
    assert hashes() == before


def test_failure_during_preflight_cannot_reserve_second_worker(orch_state, tmp_path):
    rid, first, second = native(tmp_path)
    adapter = Probe("dev-next.txt", during_preflight=lambda: fail(first))
    with pytest.raises(HierarchyStopped):
        invoke("core", second, adapter)
    assert adapter.preflights == 1 and adapter.calls == 0
    assert not org._read(second)["execution"]["cto"].get("runtime")
    assert org._root(rid)[1]["dispatches"] == 1


@pytest.mark.parametrize("entry", ["org", "core"])
@pytest.mark.parametrize("mode", ["strict", "legacy"])
def test_clean_parallel_started_member_does_not_block(orch_state, tmp_path, entry, mode):
    _, first, second = native(tmp_path, mode)
    state = org._read(first)
    state["execution"]["cto"]["runtime"] = dict(
        state="started", attempt_id="authored-clean-start", started_at=storage.now_iso()
    )
    storage.write_state(storage.handoff_path(first), state)
    retained = Path(storage.handoff_path(first)).read_bytes()
    adapter = Probe("dev-next.txt")
    assert invoke(entry, second, adapter)["state"] == "returned"
    assert adapter.preflights == adapter.calls == 1
    assert Path(storage.handoff_path(first)).read_bytes() == retained


@pytest.mark.parametrize("entry", ["org", "core"])
def test_successful_member_does_not_block(orch_state, tmp_path, entry):
    _, first, second = native(tmp_path)
    assert invoke("org", first, Probe("dev.txt"))["state"] == "returned"
    adapter = Probe("dev-next.txt")
    assert invoke(entry, second, adapter)["state"] == "returned"
    assert adapter.preflights == adapter.calls == 1


@pytest.mark.parametrize("entry", ["org", "core"])
def test_unproven_stop_fences_without_terminal_rewrite(orch_state, tmp_path, entry):
    rid, first, second = native(tmp_path)
    stopped = fail(first, unknown=True)
    assert stopped["state"] == "started" and stopped["stop_unproven"]["terminal_result"] is False
    assert org._root(rid)[1]["events"][-1]["kind"] == "member_stop_unproven"
    adapter = Probe("dev-next.txt")
    before = hashes()
    with pytest.raises(HierarchyStopped):
        invoke(entry, second, adapter)
    assert adapter.preflights == adapter.calls == 0 and hashes() == before
    assert org._read(first)["execution"]["cto"]["runtime"] == stopped


def authored_descendants():
    """Contract input for synchronous test doubles; never an actual ps claim."""
    return dict(
        observed=True,
        seen=0,
        stopped=[],
        remaining=[],
        final_sample="not_applicable",
        coverage="synthetic test double; no subprocess spawned",
    )


INVALID_RUNTIME_PATCHES = [
    {"state": "failed"},
    {"error": "Authored error"},
    {"stop_unproven": {"retry_permitted": False}},
    {"budget_exhaustion": {"used": 1}},
    {"result": None},
    {"result": {"status": "success", "exit_code": True, "attempt_id": "authored-current-attempt"}},
    {"result": {"status": "success", "exit_code": 1, "attempt_id": "authored-current-attempt"}},
    {
        "result": {
            "status": "success",
            "exit_code": 0,
            "timed_out": True,
            "attempt_id": "authored-current-attempt",
        }
    },
    {"result": {"status": "unknown", "exit_code": 0, "attempt_id": "authored-current-attempt"}},
    {"result": {"status": "success", "exit_code": 0}},
    {"result": {"status": "success", "exit_code": 0, "attempt_id": "another-attempt"}},
]


@pytest.mark.parametrize(
    "entry,patch",
    [
        pytest.param(entry, patch, id=("patch" if entry == "core" else "org-patch") + str(index))
        for entry in ("core", "org")
        for index, patch in enumerate(INVALID_RUNTIME_PATCHES)
    ],
)
def test_invalid_returned_runtime_is_rejected(orch_state, tmp_path, entry, patch):
    _, first, second = native(tmp_path)
    state = org._read(first)
    observed = dict(
        state="returned",
        attempt_id="authored-current-attempt",
        result=dict(status="success", exit_code=0, attempt_id="authored-current-attempt"),
    )
    observed.update(copy.deepcopy(patch))
    if isinstance(observed.get("result"), dict):
        observed["result"]["descendants"] = authored_descendants()
    state["execution"]["cto"]["runtime"] = observed
    storage.write_state(storage.handoff_path(first), state)
    adapter = Probe("dev-next.txt")
    before = hashes()
    with pytest.raises(HierarchyStopped) as caught:
        invoke(entry, second, adapter)
    if patch.get("error"):
        expected = patch["error"]
    elif (
        isinstance(patch.get("result"), dict)
        and patch["result"].get("status") == "success"
        and type(patch["result"].get("exit_code")) is int
        and patch["result"]["exit_code"] == 0
        and not patch["result"].get("timed_out")
    ):
        expected = "Member result belongs to another attempt"
        assert caught.value.evidence["result"]["descendants"] == authored_descendants()
        assert (
            caught.value.evidence["result"].get("attempt_id") != caught.value.evidence["attempt_id"]
        )
    else:
        expected = "Member failed or stop is unproven"
    assert str(caught.value) == expected
    assert adapter.preflights == adapter.calls == 0 and hashes() == before


def test_valid_authored_returned_runtime_helper_is_readonly(orch_state, tmp_path):
    rid, first, _ = native(tmp_path)
    state = org._read(first)
    state["execution"]["cto"]["runtime"] = dict(
        state="returned",
        attempt_id="authored-current-attempt",
        result=dict(
            status="success",
            exit_code=0,
            attempt_id="authored-current-attempt",
            descendants=authored_descendants(),
        ),
    )
    storage.write_state(storage.handoff_path(first), state)
    before = hashes()
    org.require_strict_members(rid)
    assert hashes() == before


@pytest.mark.parametrize("unknown", [False, True])
def test_hidden_failed_history_remains_fence(orch_state, tmp_path, unknown):
    rid, first, second = native(tmp_path)
    observed = fail(first, unknown)
    hide(rid, first)
    adapter = Probe("dev-next.txt")
    before = hashes()
    with pytest.raises(HierarchyStopped) as raised:
        invoke("core", second, adapter)
    assert observed["attempt_id"] in str(raised.value.evidence)
    assert first in str(raised.value.evidence)
    assert adapter.preflights == adapter.calls == 0 and hashes() == before


@pytest.mark.parametrize(
    "damage",
    [
        "root",
        "attempt",
        "references",
        "actor",
        "team_room",
        "contract",
        "handoff",
        "team",
        "marker_scope",
        "marker_root",
        "parent_scope",
        "details_missing",
        "details_type",
        "references_type",
        "reference_prefix",
        "root_missing",
        "events_type",
    ],
)
def test_current_root_history_requires_binding_other_root_is_ignored(orch_state, tmp_path, damage):
    rid, first, second = native(tmp_path)
    fail(first)
    hide(rid, first)
    root, organization = org._root(rid)
    event = next(e for e in organization["events"] if e["kind"] == "member_failed")
    if damage == "root":
        event["root_room"] = "another-root"
    elif damage == "attempt":
        event["details"]["attempt_id"] = "another-attempt"
    elif damage == "references":
        event["references"] = []
    elif damage == "actor":
        event["actor"] = "design-member"
    elif damage == "team_room":
        event["team_room"] = "another-room"
    elif damage == "contract":
        event["details"]["contract_sha256"] = "0" * 64
    elif damage == "handoff":
        event["handoff"] = organization["teams"]["dev"]["handoff"]
    elif damage == "team":
        event["details"]["team"] = "design"
    elif damage == "details_missing":
        event.pop("details")
    elif damage == "details_type":
        event["details"] = []
    elif damage == "references_type":
        event["references"] = "not-a-list"
    elif damage == "reference_prefix":
        event["references"].insert(0, "another-attempt")
    elif damage == "root_missing":
        event.pop("root_room")
    elif damage == "events_type":
        organization["events"] = {}
    else:
        member = org._read(first)
        if damage == "marker_scope":
            member["execution"]["hierarchy"]["scope"] = "team"
        elif damage == "marker_root":
            member["execution"]["hierarchy"]["root"] = "another-root"
        else:
            parent = org._read(member["execution"]["hierarchy"]["parent"])
            parent["execution"]["hierarchy"]["scope"] = "member"
            storage.write_state(storage.handoff_path(parent["handoff"]["id"]), parent)
        storage.write_state(storage.handoff_path(first), member)
    org._save(rid, root)
    before = hashes()
    if damage == "root":
        org.require_strict_members(rid)
    elif damage == "parent_scope":
        # Both children share this parent. The active second child is invalid
        # first; prove the exact native entry fence before historical scanning.
        adapter = Probe("dev-next.txt")
        with pytest.raises(
            HierarchyStopped, match="^Unverifiable strict member binding$"
        ) as stopped:
            invoke("core", second, adapter)
        assert stopped.value.evidence == {"root_room": rid, "handoff": second, "team": "dev"}
        assert adapter.preflights == adapter.calls == 0
    else:
        with pytest.raises(
            HierarchyStopped, match="Unverifiable strict historical member evidence"
        ):
            org.require_strict_members(rid)
    assert hashes() == before


@pytest.mark.parametrize("missing", ["runtime", "handoff"])
def test_hidden_history_with_missing_state_blocks_as_unknown(
    orch_state, tmp_path, monkeypatch, missing
):
    rid, first, second = native(tmp_path)
    fail(first)
    hide(rid, first)
    if missing == "runtime":
        state = org._read(first)
        state["execution"]["cto"].pop("runtime")
        storage.write_state(storage.handoff_path(first), state)
    else:
        original_read = org._read

        def missing_handoff(hid):
            if hid == first:
                raise ValueError("Authored missing retained member observation")
            return original_read(hid)

        monkeypatch.setattr(org, "_read", missing_handoff)
    adapter = Probe("dev-next.txt")
    before = hashes()
    with pytest.raises(HierarchyStopped, match="Unverifiable strict historical member evidence"):
        invoke("core", second, adapter)
    assert adapter.preflights == adapter.calls == 0 and hashes() == before


def test_helper_requires_root_id_not_a_caller_policy_mapping(orch_state, tmp_path):
    native(tmp_path)
    before = hashes()
    with pytest.raises((ValueError, TypeError)):
        org.require_strict_members({"policy": {"failure_policy": "legacy"}})
    assert hashes() == before


@pytest.mark.parametrize("entry", ["org", "core"])
@pytest.mark.parametrize("kind", ["missing", "observed-false", "none", "list", "string", "false"])
def test_unobserved_or_malformed_descendants_are_handled_before_next_worker(
    orch_state, tmp_path, entry, kind
):
    import os
    import subprocess
    import sys

    _, first, second = native(tmp_path)
    state = org._read(first)
    worker = dict(status="success", exit_code=0, attempt_id="authored-current-attempt")
    values = {
        "observed-false": {"observed": False},
        "none": None,
        "list": [],
        "string": "not a mapping",
        "false": False,
    }
    if kind != "missing":
        worker["descendants"] = values[kind]
    state["execution"]["cto"]["runtime"] = dict(
        state="returned", attempt_id="authored-current-attempt", result=worker
    )
    storage.write_state(storage.handoff_path(first), state)
    adapter = Probe("dev-next.txt")
    before = hashes()
    with pytest.raises(HierarchyStopped) as caught:
        invoke(entry, second, adapter)
    assert str(caught.value) == "Descendant stop unobserved"
    assert caught.value.evidence["result"] == worker
    assert adapter.preflights == adapter.calls == 0 and hashes() == before
    # Actual public org CLI consumes the same saved malformed runtime. The core
    # API above uses the existing scoped-control entry, not a CLI scope bypass.
    argv = [
        sys.executable,
        "-B",
        str(Path(__file__).resolve().parents[1] / "orchctl"),
        "org",
        "execute",
        second,
        "--by",
        "dev-lead",
    ]
    env = {
        **os.environ,
        "KARAJAN_STATE_ROOT": str(storage.ORCHESTRATOR_DIR),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    child = subprocess.run(argv, cwd=tmp_path, env=env, capture_output=True, text=True)
    (tmp_path / "malformed-public-cli.json").write_text(
        json.dumps(
            dict(
                argv=argv,
                exit=child.returncode,
                stdout=child.stdout,
                stderr=child.stderr,
                kind=kind,
                core_entry=entry,
            ),
            indent=2,
        )
    )
    assert child.returncode == 2 and child.stdout == ""
    assert child.stderr == "Error: Descendant stop unobserved\n"
    assert "Traceback" not in child.stderr and hashes() == before
    assert not org._read(second)["execution"]["cto"].get("runtime")


@pytest.mark.parametrize("entry", ["org", "core"])
@pytest.mark.parametrize("mode", ["strict", "legacy"])
def test_no_subprocess_adapter_declares_contract_for_consecutive_members(
    orch_state, tmp_path, monkeypatch, entry, mode
):
    import subprocess

    _, first, second = native(tmp_path, mode)
    attempted = []

    def no_process(*args, **kwargs):
        attempted.append(args)
        raise AssertionError("OfflineFixtureAdapter must not spawn a subprocess")

    monkeypatch.setattr(subprocess, "Popen", no_process)
    first_result = invoke("org", first, runtime.OfflineFixtureAdapter({"dev.txt": "interface=v2"}))
    second_result = invoke(
        entry, second, runtime.OfflineFixtureAdapter({"dev-next.txt": "interface=v2"})
    )
    expected = dict(
        observed=True,
        seen=0,
        stopped=[],
        remaining=[],
        final_sample="not_applicable",
        coverage="no subprocess spawned",
    )
    assert first_result["state"] == second_result["state"] == "returned"
    assert (
        first_result["result"]["descendants"] == second_result["result"]["descendants"] == expected
    )
    assert (
        (tmp_path / "dev.txt").read_text()
        == (tmp_path / "dev-next.txt").read_text()
        == "interface=v2"
    )
    assert attempted == []
    (tmp_path / "no-subprocess-contract.json").write_text(
        json.dumps(
            dict(
                mode=mode,
                entry=entry,
                first=first_result,
                second=second_result,
                subprocess_attempts=attempted,
            ),
            indent=2,
        )
    )
