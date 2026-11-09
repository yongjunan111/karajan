"""Review evidence stays tied to the exact contract and its independent author."""

import copy
from pathlib import Path
from types import SimpleNamespace

import pytest

from lib import handoffs, rooms, storage, wiki_suggest


def args(**overrides):
    values = dict(
        handoff_id="h1",
        by="worker",
        summary="finished",
        files=[],
        verifications=[],
        risks=[],
        validation_covers=["1:test output"],
        task_criterion_covers=["1:diff proves task"],
        room_criterion_covers=["1:diff proves room"],
        must_address_covers=[],
        note="evidence correction",
        to=None,
        refresh_contract=False,
    )
    values.update(overrides)
    return SimpleNamespace(**values)


@pytest.fixture
def state_root(tmp_path, monkeypatch):
    root = tmp_path / "state"
    for key, suffix in (
        ("ORCHESTRATOR_DIR", ""),
        ("ROOMS_DIR", "rooms"),
        ("HANDOFFS_DIR", "handoffs"),
        ("RUNTIME_DIR", "runtime"),
    ):
        directory = root / suffix
        directory.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(storage, key, str(directory))
    monkeypatch.setattr(storage, "PEER_REGISTRY_PATH", str(root / "peers.yaml"))
    (root / "rooms/r1").mkdir()
    (root / "rooms/r1/log.md").write_text("# Room log\n")
    storage.write_state(
        storage.PEER_REGISTRY_PATH,
        {
            "peers": [
                {"id": "worker", "type": "worker", "capabilities": ["team-lead"]},
                {"id": "other", "type": "worker", "capabilities": []},
                {"id": "reviewer", "type": "reviewer", "capabilities": []},
                {"id": "reviewer-owner", "type": "reviewer", "capabilities": ["team-lead"]},
                {"id": "cto", "type": "worker", "capabilities": ["team-lead"]},
            ]
        },
    )
    storage.write_state(
        storage.room_state_path("r1"),
        {"room": {"id": "r1"}, "context": {"acceptance_criteria": ["room criterion"]}},
    )
    storage.write_state(
        storage.handoff_path("h1"),
        {
            "handoff": {"id": "h1", "room_id": "r1", "to": "worker", "status": "claimed"},
            "task": {
                "description": "task",
                "validation": ["run tests"],
                "acceptance_criteria": ["task criterion"],
            },
            "execution": {"mode": "direct", "child_handoffs": []},
            "timestamps": {},
        },
    )
    monkeypatch.setattr(wiki_suggest, "_try_wiki_suggest_auto", lambda *a: None)
    return root


def read(hid="h1"):
    return storage.read_state(storage.handoff_path(hid))


def save(state, hid="h1"):
    storage.write_state(storage.handoff_path(hid), state)


def approve():
    handoffs.cmd_handoff_approve(args(by="reviewer"))


def contract(**overrides):
    values = dict(
        room_id="r1",
        constraints=None,
        clear_constraints=False,
        acceptance_criteria=None,
        clear_acceptance_criteria=False,
    )
    values.update(overrides)
    rooms.cmd_room_contract(SimpleNamespace(**values))


def rework_source(mode="delegate_required"):
    state = read()
    state["handoff"]["status"] = "completed"
    state["execution"] = {
        "mode": mode,
        "policy": {"timeout_seconds": 90},
        "child_handoffs": [
            {
                "id": "old-child",
                "status": "completed",
                "owned_files": ["deleted.txt"],
                "evidence": "old",
            }
        ],
        "wiki_suggest": {"generated_hints": ["old"]},
        "review": {"verdict": "old"},
        "evidence": ["old"],
    }
    state["resolution"] = {"completed_by": "worker", "summary": "old evidence"}
    state["review"] = {
        "outcome": "changes_requested",
        "reviewed_by": "reviewer",
        "note": "fix both",
        "must_address": ["fix race", "fix timeout"],
    }
    save(state)
    return state


def test_rework_inherits_policy_but_resets_execution_evidence(state_root):
    before = rework_source()
    handoffs.cmd_handoff_rework(args(by="reviewer"))
    child = read("h1-rework-1")
    assert child["execution"] == {
        "mode": "delegate_required",
        "policy": {"timeout_seconds": 90},
        "child_handoffs": [],
    }
    assert "resolution" not in child and "review" not in child
    assert child["rework"]["must_address"] == ["fix race", "fix timeout"]
    assert read() == before


def test_rework_cannot_reuse_previous_completed_children(state_root):
    rework_source()
    handoffs.cmd_handoff_rework(args(by="reviewer"))
    handoffs.cmd_handoff_claim(args(handoff_id="h1-rework-1"))
    before = read("h1-rework-1")
    with pytest.raises(SystemExit):
        handoffs.cmd_handoff_complete(args(handoff_id="h1-rework-1"))
    assert read("h1-rework-1") == before


def test_long_source_id_generates_safe_rework_identity(state_root):
    state = rework_source("direct")
    long_id = "a" * 64
    state["handoff"]["id"] = long_id
    save(state, long_id)
    handoffs.cmd_handoff_rework(args(handoff_id=long_id, by="reviewer"))
    new_states = [
        storage.read_state(str(path)) for path in Path(storage.HANDOFFS_DIR).glob("*.yaml")
    ]
    generated = next(item for item in new_states if item["handoff"].get("rework_of") == long_id)
    assert len(generated["handoff"]["id"]) <= 64
    assert generated["handoff"]["id"].endswith("-rework-1")


def test_subtask_cannot_erase_malformed_required_policy(state_root):
    state = read()
    state["execution"] = "delegate_required"
    save(state)
    with pytest.raises(SystemExit):
        handoffs.cmd_handoff_add_subtask(
            args(
                id="child",
                model_target="worker",
                owned_files=["a"],
                status="completed",
                evidence="done",
            )
        )
    assert read()["execution"] == "delegate_required"


@pytest.mark.parametrize(
    "policy",
    [
        {"mode": "future_required"},
        {"mode": "direct", "required_policies": ["future-check"]},
        "delegate_required",
    ],
)
@pytest.mark.parametrize("action", ["complete", "approve", "rework"])
def test_unknown_execution_policy_fails_closed(state_root, policy, action):
    state = rework_source("direct") if action == "rework" else read()
    if action == "approve":
        handoffs.cmd_handoff_complete(args())
        state = read()
    state["execution"] = policy
    save(state)
    before = read()
    with pytest.raises(SystemExit):
        getattr(handoffs, f"cmd_handoff_{action}")(
            args(by="reviewer" if action != "complete" else "worker")
        )
    assert read() == before
    assert not Path(storage.handoff_path("h1-rework-1")).exists()


@pytest.mark.parametrize("target", ["validation", "task", "room", "remove"])
def test_same_index_changed_contract_cannot_use_old_evidence(state_root, target):
    handoffs.cmd_handoff_complete(args())
    state = read()
    if target == "validation":
        state["task"]["validation"] = ["run different tests"]
    elif target == "task":
        state["task"]["acceptance_criteria"] = ["different task criterion"]
    elif target == "remove":
        state["task"]["validation"] = []
        state["task"]["acceptance_criteria"] = []
    else:
        room = storage.read_state(storage.room_state_path("r1"))
        room["context"]["acceptance_criteria"] = ["different room criterion"]
        storage.write_state(storage.room_state_path("r1"), room)
    save(state)
    before = read()
    with pytest.raises(SystemExit):
        approve()
    assert read() == before


def test_room_contract_revision_rejects_change_then_revert(state_root):
    handoffs.cmd_handoff_complete(args())
    contract(acceptance_criteria=["temporary criterion"])
    contract(acceptance_criteria=["room criterion"])
    with pytest.raises(SystemExit):
        approve()


def test_room_contract_noop_does_not_stale_evidence(state_root):
    handoffs.cmd_handoff_complete(args())
    contract(acceptance_criteria=["room criterion"])
    approve()
    assert read()["review"]["outcome"] == "approved"


@pytest.mark.parametrize("corrupt", ["text", "blank", "boolean-index", "malformed"])
def test_approval_checks_evidence_text_not_index_presence(state_root, corrupt):
    handoffs.cmd_handoff_complete(args())
    state = read()
    item = state["resolution"]["validation_coverage"][0]
    if corrupt == "text":
        item["validation_text"] = "old validation"
    elif corrupt == "blank":
        item["evidence"] = " "
    elif corrupt == "boolean-index":
        item["validation_index"] = True
    else:
        state["resolution"]["validation_coverage"] = ["invalid"]
    save(state)
    with pytest.raises(SystemExit):
        approve()


@pytest.mark.parametrize("covers", [[], ["1:fixed race"]])
def test_every_must_address_item_requires_explicit_evidence(state_root, covers):
    state = read()
    state["rework"] = {"must_address": ["fix race", "fix timeout"]}
    save(state)
    handoffs.cmd_handoff_complete(args(must_address_covers=covers))
    with pytest.raises(SystemExit):
        approve()


def test_must_address_evidence_binds_exact_items_and_allows_deleted_files(state_root):
    state = read()
    state["rework"] = {"must_address": ["remove obsolete file"]}
    save(state)
    handoffs.cmd_handoff_complete(
        args(files=["already-deleted.txt"], must_address_covers=["1:git diff confirms deletion"])
    )
    assert read()["resolution"]["must_address_coverage"] == [
        {
            "item_index": 1,
            "item_text": "remove obsolete file",
            "evidence": "git diff confirms deletion",
        }
    ]
    approve()


@pytest.mark.parametrize(
    "failure", ["missing-room", "invalid-room", "log-directory", "log-symlink"]
)
def test_complete_preflights_room_and_log_before_any_state_write(state_root, failure):
    log = Path(storage.room_log_path("r1"))
    if failure == "missing-room":
        Path(storage.room_state_path("r1")).unlink()
    elif failure == "invalid-room":
        state = read()
        state["handoff"]["room_id"] = "../escape"
        save(state)
    else:
        log.unlink()
        if failure == "log-directory":
            log.mkdir()
        else:
            target = state_root / "outside-log.md"
            target.write_text("unchanged")
            log.symlink_to(target)
    before = Path(storage.handoff_path("h1")).read_bytes()
    with pytest.raises((SystemExit, OSError, ValueError)):
        handoffs.cmd_handoff_complete(args())
    assert Path(storage.handoff_path("h1")).read_bytes() == before


def test_supplement_adds_missing_evidence_with_history(state_root):
    handoffs.cmd_handoff_complete(args(validation_covers=[]))
    old = copy.deepcopy(read()["resolution"])
    handoffs.cmd_handoff_supplement_evidence(
        args(task_criterion_covers=[], room_criterion_covers=[])
    )
    after = read()["resolution"]
    assert after["evidence_history"][-1]["previous"]["validation_coverage"] == []
    assert after["evidence_history"][-1]["by"] == "worker"
    assert after["completed_by"] == old["completed_by"]
    approve()


@pytest.mark.parametrize("failure", ["other-owner", "reviewed", "not-completed", "blank-note"])
def test_supplement_refuses_unsafe_changes(state_root, failure):
    handoffs.cmd_handoff_complete(args())
    state = read()
    request = args()
    if failure == "other-owner":
        request.by = "other"
    elif failure == "reviewed":
        state["review"] = {"outcome": "changes_requested"}
    elif failure == "not-completed":
        state["handoff"]["status"] = "claimed"
    else:
        request.note = " "
    save(state)
    before = read()
    with pytest.raises(SystemExit):
        handoffs.cmd_handoff_supplement_evidence(request)
    assert read() == before


def test_contract_refresh_requires_explicit_flag_and_all_new_evidence(state_root):
    handoffs.cmd_handoff_complete(args())
    contract(acceptance_criteria=["new room criterion"])
    with pytest.raises(SystemExit):
        handoffs.cmd_handoff_supplement_evidence(args())
    with pytest.raises(SystemExit):
        handoffs.cmd_handoff_supplement_evidence(
            args(refresh_contract=True, room_criterion_covers=[])
        )
    handoffs.cmd_handoff_supplement_evidence(
        args(refresh_contract=True, room_criterion_covers=["1:new room proof"])
    )
    approve()
    assert (
        read()["resolution"]["acceptance_coverage"]["room"][0]["criterion_text"]
        == "new room criterion"
    )


def test_unblock_is_owner_only_and_retains_history(state_root):
    handoffs.cmd_handoff_block(args(reason="waiting on dependency"))
    with pytest.raises(SystemExit):
        handoffs.cmd_handoff_unblock(args(by="other"))
    handoffs.cmd_handoff_unblock(args(note="dependency ready"))
    state = read()
    assert state["handoff"]["status"] == "claimed"
    assert state["resolution"]["blocked_reason"] == "waiting on dependency"
    assert state["resolution"]["unblock_history"][-1]["note"] == "dependency ready"


def test_unblock_cannot_reopen_reviewed_work(state_root):
    state = read()
    state["handoff"]["status"] = "blocked"
    state["review"] = {"outcome": "approved"}
    save(state)
    with pytest.raises(SystemExit):
        handoffs.cmd_handoff_unblock(args())


def test_supplement_invalidates_adversarial_review_of_previous_evidence(state_root):
    handoffs.cmd_handoff_complete(args())
    body = state_root / "review-body.md"
    body.write_text("Reviewed the current evidence.")
    request = args(reviewer="reviewer", verdict="ship-as-is", findings_count=0, body_file=str(body))
    handoffs.cmd_handoff_add_adversarial_review(request)
    assert handoffs._find_valid_adversarial_review("h1", read())
    handoffs.cmd_handoff_supplement_evidence(args())
    assert handoffs._find_valid_adversarial_review("h1", read()) is None
    handoffs.cmd_handoff_add_adversarial_review(request)
    assert handoffs._find_valid_adversarial_review("h1", read())


def test_review_packet_marks_stale_evidence_and_displays_must_address_proof(state_root):
    state = read()
    state["rework"] = {"must_address": ["fix timeout"]}
    save(state)
    handoffs.cmd_handoff_complete(args(must_address_covers=["1:timeout regression passed"]))
    room = storage.read_state(storage.room_state_path("r1"))
    assert "timeout regression passed" in handoffs._render_review(read(), room)
    assert "--must-address-cover" in handoffs._render_brief(read(), room)
    state = read()
    state["task"]["validation"] = ["changed tests"]
    rendered = handoffs._render_review(state, room)
    assert "STALE CONTRACT" in rendered
    assert "Covered by: test output" not in rendered


def test_optional_wiki_failure_cannot_undo_approval(state_root, monkeypatch):
    handoffs.cmd_handoff_complete(args())

    def failed_optional_hook(*unused):
        raise RuntimeError("optional wiki failed")

    monkeypatch.setattr(wiki_suggest, "_try_wiki_suggest_auto", failed_optional_hook)
    approve()
    assert read()["review"]["outcome"] == "approved"


@pytest.mark.parametrize("assignee,allowed", [("cto", True), ("reviewer-owner", False)])
def test_delegate_role_uses_peer_type_not_cto_name(state_root, monkeypatch, assignee, allowed):
    state = read()
    state["handoff"]["to"] = assignee
    state["execution"] = {
        "mode": "delegate_required",
        "child_handoffs": [
            {
                "id": "child",
                "status": "completed",
                "owned_files": ["deleted.txt"],
                "evidence": "diff",
            }
        ],
    }
    save(state)
    handoffs.cmd_handoff_complete(args(by=assignee))
    monkeypatch.setattr(handoffs, "_find_valid_adversarial_review", lambda *a: "/review.md")
    if allowed:
        approve()
    else:
        with pytest.raises(SystemExit):
            approve()
