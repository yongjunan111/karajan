"""Real public CLI, bridge, hook and native state; external endpoint is test-author."""
from pathlib import Path
import hashlib,json,os,subprocess,sys
import pytest
from lib.cli_pinned import BINARY,CHECKSUM,VERSION,POLICY,ENDPOINT
from tests.test_executor_policy import write_policy,resave

ROOT=Path(__file__).resolve().parents[1]
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def rows(p):return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []

def setup_run(tmp,case='normal'):
    binary=Path(BINARY)
    assert binary.is_file() and not binary.is_symlink() and sha(binary)==CHECKSUM,'Pinned identity bytes required; never executed by synthetic test'
    private=tmp/'private';private.mkdir();oracle=private/'oracle.py';oracle.write_bytes((ROOT/'tests/fixtures/executor_run_oracle.py').read_bytes())
    readiness=tmp/'readiness.json'
    readiness.write_text(json.dumps({'test_author':True,'policy':POLICY,'version':VERSION,'binary':BINARY,'binary_sha256':CHECKSUM,'official_checksum_verified':True,'manifest':{'endpoint':ENDPOINT},'update_controls':{'DISABLE_AUTOUPDATER':'1','DISABLE_UPDATES':'1'},'readiness_inputs_sha256':'a'*64,'cli_identity':{'configured_binary':BINARY,'resolved_entrypoint':BINARY,'version':VERSION,'entrypoint_sha256':CHECKSUM}}))
    policy,p=write_policy(tmp,binary);p['live']['binary']['readiness_ref']={'path':str(readiness),'sha256':sha(readiness)}
    p['budget'].update(per_run_sessions=15,per_goal_sessions=40,total_sessions=50);p['retry']['member_rework_max']=0
    p['validation']['oracle']={'path':str(oracle),'sha256':sha(oracle)};resave(policy,p)
    req=tmp/'requirements.md';req.write_text('Implement summarize(numbers) returning count and sum. Keep requirements immutable.\n')
    request=tmp/'request.json';request.write_text(json.dumps({'version':1,'request_id':'synthetic-d1','goal_id':'d1-summarize','goal':'Implement summarize.py from requirements','requirements_file':str(req),'acceptance':['Count and sum are correct'],'dry_run_case':case}))
    return policy,p,request,tmp/'run'

def invoke(policy,request,out):
    env={**os.environ,'DISABLE_AUTOUPDATER':'1','DISABLE_UPDATES':'1','PYTHONDONTWRITEBYTECODE':'1'}
    env.pop('KJ_BRIDGE_CONFIG',None);env.pop('KARAJAN_STATE_ROOT',None)
    p=subprocess.run([sys.executable,'-B','-m','executor.run','--policy',str(policy),'--request',str(request),'--out',str(out)],cwd=ROOT,env=env,capture_output=True,text=True,timeout=600)
    assert not p.stderr,p.stderr
    result=json.loads(p.stdout);return p,result

def verify_synthetic(out,result,count):
    ledger=rows(out/'provider-ledger.jsonl');starts=[r for r in ledger if r['event']=='start'];finishes=[r for r in ledger if r['event']=='finish']
    assert len(starts)==len(finishes)==count
    assert all(r['synthetic'] is True for r in ledger)
    assert result['synthetic'] is True and result['remaining_owned_pids']==[]
    assert result['counter']['run']==count and result['counter']['pending']==[]
    counters=rows(out.parent/'counter.jsonl')
    assert len(counters)==1+2*count
    assert counters[0]['kind']=='baseline' and counters[0]['source_refs']==[]
    assert sum(r['kind']=='reserve' for r in counters)==sum(r['kind']=='outcome' for r in counters)==count
    assert {r['attempt_id'] for r in counters if r['kind']=='reserve'}=={r['attempt_id'] for r in counters if r['kind']=='outcome'}
    config=json.loads(next((out/'control').glob('bridge-*.json')).read_text());fake=Path(config['dry_run_binary'])
    assert fake!=Path(BINARY) and sha(fake)==config['dry_run_binary_sha256'] and sha(fake)!=CHECKSUM
    for command in (out/'private-provider-capture').glob('*/command.json'):
        c=json.loads(command.read_text());assert c['original'][0]==BINARY and c['executed'][3]==str(fake) and c['dry_run'] is True
    for command in result['commands']:
        assert command['execution']=='fresh-process-public-cli-with-startup-assertion'
        assert command['public_entrypoint']==str(ROOT/'orchctl')
    assert all(json.loads(p.read_text())['stopped'] for p in (out/'private-provider-capture').glob('*/finished.json'))
    return ledger

def test_single_entry_reaches_native_acceptance_and_safe_existing_resume(tmp_path):
    policy,p,request,out=setup_run(tmp_path);proc,result=invoke(policy,request,out)
    assert proc.returncode==0,result
    assert result['status']=='DRY_RUN_ACCEPTED' and result['accepted'] is True
    ledger=verify_synthetic(out,result,9)
    assert sum(r['event']=='worker-artifact' for r in ledger)==1
    review=[r for r in ledger if r['event']=='review-read'];assert len(review)==1
    receipt=json.loads((out/'task/.validation/receipt.json').read_text())
    assert receipt['status']=='PASS' and receipt['count']==6 and receipt['candidate_sha256']==sha(out/'task/summarize.py')
    assert review[0]['artifact_sha256']==receipt['candidate_sha256'] and review[0]['oracle_receipt_sha256']==sha(out/'task/.validation/receipt.json')
    native=json.loads((out/'native-final-report.json').read_text());assert native['accepted'] is True and native['evidence_current'] is True
    auth=list(out.glob('auth-*'));assert len(auth)==1
    filtered=json.loads((auth[0]/'process/stdout-filtered.json').read_text());assert set(filtered['fields'])=={'loggedIn','authMethod','subscriptionType','apiProvider'}
    assert not (auth[0]/'process/stdout.txt').exists() and 'accountUuid' not in json.dumps(filtered) and '@' not in json.dumps(filtered)
    before=(out/'provider-ledger.jsonl').read_bytes();counter=(tmp_path/'counter.jsonl').read_bytes()
    again,resume=invoke(policy,request,out);assert again.returncode==0 and resume['existing'] is True,resume
    assert (out/'provider-ledger.jsonl').read_bytes()==before and (tmp_path/'counter.jsonl').read_bytes()==counter
    assert list(out.glob('auth-*'))==auth and resume['remaining_owned_pids']==[]

def test_independent_rework_stops_without_overwrite_or_more_calls(tmp_path):
    policy,p,request,out=setup_run(tmp_path,'rework');proc,result=invoke(policy,request,out)
    assert proc.returncode==3,result
    assert result['status']=='decision_required' and result['accepted'] is False
    assert result['question']=='rework requires overwrite of owned artifact; not supported in this profile version'
    assert result['options']==['stop','manual'] and result['evidence_refs']
    verify_synthetic(out,result,6)
    expected=json.loads((ROOT/'tests/fixtures/executor_run_scenario.json').read_text())['code']
    assert (out/'task/summarize.py').read_text()==expected
    import yaml
    state=yaml.safe_load((out/'state/runtime/host-sessions/synthetic-d1.yaml').read_text())
    assert set(state['turns'])=={'cto-plan','lead-allocation','lead-delegate','lead-execute','lead-review'}
    assert state['turns']['lead-review']['proposal']['arguments']['accept'] is False

@pytest.mark.parametrize('case,count,reason',[('provider-error',1,'failed'),('oracle-error',5,'Process failed'),('missing-receipt',8,'Read proof missing'),('stderr-error',1,'stderr')])
def test_normal_error_branches_are_decisions_and_never_false_accept(tmp_path,case,count,reason):
    policy,p,request,out=setup_run(tmp_path,case);proc,result=invoke(policy,request,out)
    assert proc.returncode==3 and result['status']=='decision_required' and result['accepted'] is False,result
    assert reason.lower() in result['question'].lower(),result
    verify_synthetic(out,result,count)
    assert not (out/'native-final-report.json').exists()
    if case in ('provider-error','stderr-error'):
        stderr=list((out/'state/runtime/cto-invocations').glob('*/stderr.log'));assert len(stderr)==1
        assert stderr[0].read_text()=='synthetic provider '+('failure\n' if case=='provider-error' else 'stderr failure\n')
    if case=='oracle-error':assert not (out/'task/.validation/receipt.json').exists()

def test_positive_rework_policy_is_rejected_before_any_run(tmp_path):
    policy,p,request,out=setup_run(tmp_path);p['retry']['member_rework_max']=1;resave(policy,p)
    proc,result=invoke(policy,request,out)
    assert proc.returncode==2 and result['status']=='REJECTED' and 'W-11c 이전' in result['error']
    assert not out.exists() and not (tmp_path/'counter.jsonl').exists()
