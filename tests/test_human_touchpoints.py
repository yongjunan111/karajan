"""C-2: every blocking primitive/file gate is inventoried; manual gates fail."""

from pathlib import Path
import ast
import hashlib
import json
import pytest

ROOT = Path(__file__).resolve().parents[1]


def inventory(source):
    tree = ast.parse(source)
    items = []
    forbidden = []

    class Scan(ast.NodeVisitor):
        owner = "<module>"

        def visit_FunctionDef(self, node):
            old = self.owner
            self.owner = node.name
            self.generic_visit(node)
            self.owner = old

        def visit_Call(self, node):
            name = ast.unparse(node.func)
            kind = None
            if name in ("input", "getpass.getpass") or name.endswith(".sleep"):
                forbidden.append((self.owner, "interactive/idle wait", node.lineno))
            if (
                name.endswith((".wait", ".communicate", ".join")) and name != "os.pathsep.join"
            ) and "timeout" not in {k.arg for k in node.keywords}:
                forbidden.append((self.owner, "unbounded wait", node.lineno))
            if name == "fcntl.flock" and "LOCK_NB" not in ast.unparse(node):
                forbidden.append((self.owner, "blocking lock", node.lineno))
            if name == "print" and any(
                isinstance(a, ast.Constant)
                and isinstance(a.value, str)
                and any(
                    w in a.value.lower() for w in ("manually", "approve", "relay", "준비", "승인")
                )
                for a in node.args
            ):
                forbidden.append((self.owner, "manual preparation/approval/relay", node.lineno))
            if name.endswith((".exists", ".is_file", ".read_text", ".read_bytes")):
                kind = "file-input/evidence"
            elif (
                name.endswith((".wait", ".communicate", ".join")) and name != "os.pathsep.join"
            ) or name == "fcntl.flock":
                kind = "bounded-process/lock"
            elif name == "Decision":
                kind = "decision-required"
            if kind:
                fingerprint = hashlib.sha256(
                    (self.owner + ast.dump(node, include_attributes=False)).encode()
                ).hexdigest()
                items.append(
                    dict(
                        owner=self.owner,
                        kind=kind,
                        fingerprint=fingerprint,
                        expression=ast.unparse(node),
                    )
                )
            self.generic_visit(node)

    Scan().visit(tree)
    return sorted(items, key=lambda x: (x["owner"], x["fingerprint"])), forbidden


def test_all_run_touchpoints_match_explicit_reviewed_inventory():
    source = (ROOT / "executor/run.py").read_text()
    actual, forbidden = inventory(source)
    assert forbidden == []
    expected = json.loads((ROOT / "tests/fixtures/human_touchpoints.json").read_text())
    assert actual == expected["sites"]
    assert expected["manual_runtime_waits"] == 0
    assert (
        expected["answer_absence_contract"] == "decision_required exit3; no auth/provider polling"
    )


@pytest.mark.parametrize(
    "source",
    [
        "input('Run status manually and return')",
        "if input('approve hold') == 'approve': pass",
        "if input('approve constant budget') == 'yes': pass",
        "while not Path('prepared-run').exists():\n    time.sleep(1)",
        "print('manually relay the result before continuing')",
    ],
    ids=[
        "manual-status",
        "hold-utterance",
        "budget-utterance",
        "folder-preparation",
        "manual-relay",
    ],
)
def test_five_historic_manual_touchpoints_are_rejected(source):
    assert inventory(source)[1]


def test_started_decisions_share_the_file_publication_funnel():
    tree = ast.parse((ROOT / "executor/run.py").read_text())
    main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
    calls = [ast.unparse(n.func) for n in ast.walk(main) if isinstance(n, ast.Call)]
    assert calls.count("execution.publish_decision") == 2
    assert "execution.finish" in calls and "execution.failure" in calls
    assert any(
        isinstance(n, ast.Return) and isinstance(n.value, ast.Constant) and n.value.value == 3
        for n in ast.walk(main)
    )


def test_missing_answer_exits_instead_of_polling_or_auth_query():
    tree = ast.parse((ROOT / "executor/run.py").read_text())
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Execution")
    consume = next(
        n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == "consume_inbox"
    )
    gate = next(
        n
        for n in ast.walk(consume)
        if isinstance(n, ast.If) and ast.unparse(n.test) == "not answer_path.exists()"
    )
    assert (
        len(gate.body) == 1
        and isinstance(gate.body[0], ast.Return)
        and ast.unparse(gate.body[0].value) == "waiting"
    )
    assert not any(isinstance(n, (ast.While, ast.For)) for n in ast.walk(gate))
