"""Persisted canonical receipts and core-owned projection versions; no providers.

The differential fixture runs the preserved original product in a fresh local
Python process, then consumes the same accepted state with the candidate. It
adds valid custom-Adapter metadata before the original receipts are authored.
"""

import copy
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest
from lib import hierarchy as org, inspections, storage
from tests.test_hierarchy import (
    setup,
    prepare_reviewed,
    spec,
    allocation_receipt,
    EditFixture,
    review_member_fixture,
)
from tests.test_revision1_core_smoke import orch_state

EXTRA = {
    "readback_observations": [],
    "post_apply_readback": {"synthetic_metadata": True},
    "negative_readback_envelope": None,
    "negative_review_eligible": False,
}


class MetadataAdapter(EditFixture):
    def execute(self, order, attempt_id):
        result = super().execute(order, attempt_id)
        # The untrusted result tries to select v1; core must still reserve v2.
        result.update(copy.deepcopy(EXTRA), inspection_projection_version=1)
        return result


@pytest.fixture
def metadata_member(orch_state, tmp_path):
    request, policy = setup(tmp_path)
    rid = prepare_reviewed(request, policy)["room"]
    child = org.delegate(rid, "dev", "dev-lead", [spec("dev")])["children"][0]
    org.execute_member(child, "dev-lead", MetadataAdapter({"dev.txt": "interface=v2"}))
    return rid, child


def test_new_collection_reserves_projection_outside_untrusted_result(metadata_member):
    _, child = metadata_member
    state = org._read(child)
    runtime = state["execution"]["cto"]["runtime"]
    assert runtime["inspection_projection_version"] == 2
    assert runtime["result"]["inspection_projection_version"] == 1
    context = inspections.member_context(state)
    assert context["inspection_projection_version"] == 2
    report = context["sources"]["worker-report"]["report"]
    assert {key: report[key] for key in EXTRA} == EXTRA
    review_member_fixture(child, "dev-lead", True, "Authored version2 metadata inspection")
    inspections.require_saved_member(org._read(child), "dev-lead")


def test_absent_and_explicit_v1_ignore_adapter_projection_and_preserve_context(metadata_member):
    _, child = metadata_member
    legacy = org._read(child)
    legacy["execution"]["cto"]["runtime"].pop("inspection_projection_version")
    # This is an authored legacy-state input, not a runtime downgrade operation.
    # An adapter's identically named result key has no projection authority.
    legacy["execution"]["cto"]["runtime"]["result"]["inspection_projection_version"] = 2
    explicit = copy.deepcopy(legacy)
    explicit["execution"]["cto"]["runtime"]["inspection_projection_version"] = 1
    absent_context = inspections.member_context(legacy)
    assert absent_context == inspections.member_context(explicit)
    assert "inspection_projection_version" not in absent_context
    report = absent_context["sources"]["worker-report"]["report"]
    assert not set(EXTRA) & set(report)
    assert set(report) == {
        "status",
        "exit_code",
        "attempt_id",
        "summary",
        "tests",
        "risks",
        "artifacts",
    }


@pytest.mark.parametrize(
    "version",
    [
        pytest.param("missing", id="removed"),
        pytest.param(1, id="downgrade-v1"),
        pytest.param(0, id="unknown-zero"),
        pytest.param(3, id="unknown-three"),
        pytest.param(True, id="bool"),
        pytest.param("2", id="string"),
        pytest.param(None, id="null"),
    ],
)
def test_saved_v2_receipt_rejects_projection_removal_or_tampering(metadata_member, version):
    _, child = metadata_member
    review_member_fixture(child, "dev-lead", True, "Authored immutable version2 receipt")
    original = org._read(child)
    altered = copy.deepcopy(original)
    path = Path(storage.handoff_path(child))
    before = path.read_bytes()
    runtime = altered["execution"]["cto"]["runtime"]
    if version == "missing":
        runtime.pop("inspection_projection_version")
    else:
        runtime["inspection_projection_version"] = version
    with pytest.raises(ValueError, match="Stale/wrong|Unknown inspection projection"):
        inspections.require_saved_member(altered, "dev-lead")
    assert path.read_bytes() == before
    inspections.require_saved_member(org._read(child), "dev-lead")


DIFFERENTIAL_HELPER = """import copy,json,os,sys
from pathlib import Path
product,task,state,mode=sys.argv[1:]
sys.path.insert(0,product)
os.environ['KARAJAN_STATE_ROOT']=state
from lib import hierarchy as org,inspections
from tests import test_hierarchy as fixture
assert Path(org.__file__).resolve().is_relative_to(Path(product).resolve())
if mode=='create':
    Base=fixture.EditFixture
    class LegacyExtraAdapter(Base):
        def execute(self,order,attempt):
            result=super().execute(order,attempt)
            result.update(readback_observations=[],post_apply_readback={'synthetic_metadata':True},negative_readback_envelope=None,negative_review_eligible=False,inspection_projection_version=2)
            return result
    fixture.EditFixture=LegacyExtraAdapter
    request,policy=fixture.setup(Path(task))
    rid=fixture.prepare_reviewed(request,policy)['room']
    fixture.run_team(rid,'dev','interface=v2')
    fixture.run_team(rid,'design','interface=v2')
    fixture.evaluate_goal_fixture(rid,'dot','Authored original receipt with extra Adapter metadata')
else:
    rid='goal-demo'
result=org.report_goal(rid)
assert result['accepted'] is True and result['evidence_current'] is True
versions=[]
for team in org._root(rid)[1]['teams'].values():
    for hid in team['children']:
        member=org._read(hid);runtime=member['execution']['cto']['runtime']
        assert runtime['result']['inspection_projection_version']==2
        assert runtime['result']['readback_observations']==[]
        versions.append(runtime.get('inspection_projection_version'))
        assert 'readback_observations' not in inspections.member_context(member)['sources']['worker-report']['report']
assert versions==[None,None]
print(json.dumps({'accepted':True,'evidence_current':True,'core_projection_versions':versions,'untrusted_result_version':2,'mode':mode}))
"""


def file_hashes(root):
    return {
        f.relative_to(root).as_posix(): hashlib.sha256(f.read_bytes()).hexdigest()
        for f in root.rglob("*")
        if f.is_file()
    }


@pytest.mark.skipif(
    "KARAJAN_COMPAT_ORIGINAL_SNAPSHOT" not in os.environ,
    reason="set KARAJAN_COMPAT_ORIGINAL_SNAPSHOT to a copy of the pre-integration product tree",
)
def test_original_accepted_extra_metadata_receipts_survive_candidate_without_rewrite(tmp_path):
    original = Path(os.environ["KARAJAN_COMPAT_ORIGINAL_SNAPSHOT"])
    snapshot = tmp_path / "original-product"
    shutil.copytree(original, snapshot)
    task = tmp_path / "task"
    task.mkdir()
    state = tmp_path / "state"
    helper = tmp_path / "legacy-extra-probe.py"
    helper.write_text(DIFFERENTIAL_HELPER)
    env = {**os.environ, "KARAJAN_STATE_ROOT": str(state)}
    product = Path(__file__).resolve().parents[1]
    for mode, code in [("create", snapshot), ("consume", product)]:
        before = file_hashes(state) if state.exists() else None
        child = subprocess.run(
            [sys.executable, "-I", "-B", str(helper), str(code), str(task), str(state), mode],
            env=env,
            capture_output=True,
            text=True,
        )
        (tmp_path / (mode + "-stdout.txt")).write_text(child.stdout)
        (tmp_path / (mode + "-stderr.txt")).write_text(child.stderr)
        assert child.returncode == 0, child.stderr
        value = json.loads(child.stdout.splitlines()[-1])
        assert value["accepted"] is value["evidence_current"] is True
        assert value["core_projection_versions"] == [None, None]
        if before is not None:
            assert file_hashes(state) == before


def test_legacy_decline_is_rejected_before_irreversible_review(orch_state, tmp_path):
    request, policy = setup(tmp_path)
    rid = org.prepare_goal(request, policy, "dot")["room"]
    receipt = allocation_receipt(rid, "dev")
    receipt.update(
        outcome="decline",
        decline={
            "kind": "beyond_capacity",
            "reason": "Authored new outcome on legacy goal",
            "evidence": "Legacy has no decline resolution contract",
        },
    )
    statefile = Path(storage.room_state_path(rid))
    before = statefile.read_bytes()
    with pytest.raises(ValueError, match="decline requires an explicit options"):
        org.review_allocation(
            rid, "dev", "dev-lead", receipt, "Authored legacy decline must not persist"
        )
    assert statefile.read_bytes() == before
    assert "dev" not in org._root(rid)[1]["allocation"]["reviews"]
    accepted = org.review_allocation(
        rid,
        "dev",
        "dev-lead",
        allocation_receipt(rid, "dev"),
        "Authored normal legacy review remains available",
    )
    assert accepted["status"] == "accept"
