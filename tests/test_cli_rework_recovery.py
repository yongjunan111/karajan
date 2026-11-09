"""Real CLI round trip through changes, rework, unblock and evidence repair."""

import yaml

from tests.test_external_worker_flow import external_flow  # noqa: F401


def test_cli_rework_and_evidence_recovery(external_flow):
    _, task, state, _, _, _, cli = external_flow
    covers = [
        "--validation-cover",
        "1:arithmetic checked",
        "--task-criterion-cover",
        "1:result is five",
        "--room-criterion-cover",
        "1:result in assigned directory",
    ]
    cli("handoff", "claim", "flow-task", "--by", "worker-a")
    cli(
        "handoff",
        "complete",
        "flow-task",
        "--by",
        "worker-a",
        "--summary",
        "Initial result",
        *covers,
    )
    cli(
        "handoff",
        "request-changes",
        "flow-task",
        "--by",
        "reviewer-a",
        "--note",
        "Add explicit proof",
        "--must-address",
        "Check result independently",
    )
    cli("handoff", "rework", "flow-task", "--by", "reviewer-a")
    original = (state / "handoffs/flow-task.yaml").read_bytes()
    rid = "flow-task-rework-1"
    child_path = state / f"handoffs/{rid}.yaml"
    child = yaml.safe_load(child_path.read_text())
    assert child["execution"]["mode"] == "direct"
    assert child["execution"]["child_handoffs"] == []
    cli("handoff", "claim", rid, "--by", "worker-a")
    cli("handoff", "block", rid, "--by", "worker-a", "--reason", "Need fixture input")
    cli("handoff", "unblock", rid, "--by", "worker-a", "--note", "Input now available")
    cli("handoff", "complete", rid, "--by", "worker-a", "--summary", "Checked result", *covers)
    denied = cli("handoff", "approve", rid, "--by", "reviewer-a", check=False)
    assert denied.returncode != 0
    cli(
        "handoff",
        "supplement-evidence",
        rid,
        "--by",
        "worker-a",
        "--note",
        "Attach missing check",
        "--must-address-cover",
        "1:independent arithmetic check agrees",
    )
    cli("handoff", "approve", rid, "--by", "reviewer-a")
    final = yaml.safe_load(child_path.read_text())
    assert final["review"]["outcome"] == "approved"
    assert final["resolution"]["evidence_revision"] == 2
    assert (state / "handoffs/flow-task.yaml").read_bytes() == original
