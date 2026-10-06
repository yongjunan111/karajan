"""Offline hierarchy contract/authority/evidence tests. No model calls."""
import copy
import json
from pathlib import Path
from types import SimpleNamespace as Args
import pytest
from lib import hierarchy as org, storage
from lib.init import cmd_init
from lib.handoffs import cmd_handoff_claim, cmd_handoff_approve
from tests.test_revision1_core_smoke import orch_state, add_peer


def setup(tmp):
    cmd_init(Args())
    actors=[]
    for name,role,caps in [('dot','cto','review'),('dev-lead','lead','team-lead,dev'),('design-lead','lead','team-lead,design'),('dev-member','member','dev'),('design-member','member','design')]:
        add_peer(name,'reviewer' if role=='cto' else 'worker',tmp,caps)
        actors.append(dict(peer=name,roles=[role],tier='small' if role=='member' else 'judgment',capabilities=caps.split(','),available=True,remaining_minutes=60))
    p=dict(actors=actors,limits=dict(max_dispatches=8,max_minutes=30,max_member_reworks=1,max_team_reworks=1))
    r=dict(request_id='demo',cwd=str(tmp),description='Ship compatible implementation and design',acceptance_criteria=['API and UI agree'],validation=['Compare actual files'],
           teams=[dict(id=t,description=t+' deliverable',acceptance_criteria=['Interface available'],validation=['Read interface'],covers_goal=[1],capabilities=[t],depends_on=[] if t=='dev' else ['dev']) for t in ['dev','design']],
           integration_checks=[dict(criterion=1,team='dev',path='dev.txt',equals=dict(team='design',path='design.txt'))])
    return r,p


def spec(t,id='one',source=None):
    d=dict(id=id,description='Implement '+t,acceptance_criteria=['Local interface present'],validation=['Assert content'],covers_team=[1],covers_validation=[1],capabilities=[t],evidence_checks=[dict(path=t+'.txt',contains='interface=',criterion=1,validation=1)])
    if source:d['rework_of']=source
    return d


class EditFixture:
    """Only test-owned fixture paths; intentionally edit an artifact on rework."""
    def __init__(self,files,status='success'):self.files=files;self.status=status
    def execute(self,order,attempt_id):
        assert set(self.files)<=set(order['execution']['hierarchy']['owned_files'])
        for path,content in self.files.items():
            (Path(order['cwd'])/path).write_text(content)
        return dict(status=self.status,exit_code=0 if self.status=='success' else 1,attempt_id=attempt_id,artifacts=list(self.files),summary='Offline fixture',risks=[])


def run_team(rid,t,content):
    h=org.delegate(rid,t,t+'-lead',[spec(t)])['children'][0]
    org.execute_member(h,t+'-lead',EditFixture({t+'.txt':content}))
    org.review_member(h,t+'-lead',True,'Local artifact assertion passed')
    org.submit_team(rid,t,t+'-lead','Members accepted; submit actual proofs')
    return h


def test_full_development_design_trajectory(orch_state,tmp_path):
    r,p=setup(tmp_path);prepared=org.prepare_goal(r,p,'dot');rid=prepared['room']
    assert org.prepare_goal(r,p,'dot')['status']=='existing'
    bad=org.delegate(rid,'dev','dev-lead',[spec('dev','bad')])['children'][0]
    out=org.execute_member(bad,'dev-lead',EditFixture({'dev.txt':'broken'},'failed'))
    assert out['state']=='failed'
    with pytest.raises(ValueError):org.review_member(bad,'dev-lead',True,'Pretend success')
    org.review_member(bad,'dev-lead',False,'Member failed; implement interface')
    good=org.delegate(rid,'dev','dev-lead',[spec('dev','fix',bad)])['children'][0]
    org.execute_member(good,'dev-lead',EditFixture({'dev.txt':'interface=v2'}))
    org.review_member(good,'dev-lead',True,'Actual interface verified')
    org.submit_team(rid,'dev','dev-lead','Corrected member evidence accepted')
    design=run_team(rid,'design','interface=v1')
    decision=org.evaluate_goal(rid,'dot','Design differs from current API',rework_team='design')
    assert decision['integration']['evidence']['passed'] is False
    replacement=org.rework_team(rid,'design','dot')['handoff']
    assert replacement!=prepared['teams']['design']['handoff']
    run_team(rid,'design','interface=v2')
    assert org.evaluate_goal(rid,'dot','Actual API and design bytes agree')['status']=='accepted'
    report=org.report_goal(rid);assert report['accepted'] and report['dispatches']==4
    assert org.evaluate_goal(rid,'dot','Resume final report')['status']=='existing'
    import os,shutil
    if os.environ.get('KARAJAN_HIERARCHY_EVIDENCE'):
        target=Path(os.environ['KARAJAN_HIERARCHY_EVIDENCE']);target.mkdir(parents=True,exist_ok=False)
        (target/'report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2))
        shutil.copytree(tmp_path/'.orchestrator',target/'state')
        for filename in ['dev.txt','design.txt']:shutil.copy2(tmp_path/filename,target/filename)
        (target/'README.txt').write_text('Offline fixture evidence. Authored mock data, not AI model performance. report.json was captured before stale-artifact tampering test. State execution_cwd records original temporary test directory. SHA-256 evidence matches the preserved files. No live model invocation.')
    kinds=[e['kind'] for e in report['events']]
    for expected in ['member_failed','member_rejected','member_rework_assigned','member_accepted','team_submitted','integration_rejected','team_rework_assigned','goal_accepted']:assert expected in kinds
    for e in report['events']:
        if e['team_room']:
            assert e['id'] in Path(storage.room_log_path(rid)).read_text()
            assert e['id'] in Path(storage.room_log_path(e['team_room'])).read_text()
    (tmp_path/'design.txt').write_text('forged later')
    assert not org.report_goal(rid)['accepted']


def test_authority_dependency_budget_and_resume(orch_state,tmp_path):
    r,p=setup(tmp_path);rid=org.prepare_goal(r,p,'dot')['room']
    with pytest.raises(ValueError):org.delegate(rid,'dev','design-lead',[spec('dev')])
    d=org.delegate(rid,'design','design-lead',[spec('design')])['children'][0]
    with pytest.raises(ValueError,match='not submitted'):org.execute_member(d,'design-lead',EditFixture({'design.txt':'interface=v2'}))
    h=org.delegate(rid,'dev','dev-lead',[spec('dev')])['children'][0]
    assert org.delegate(rid,'dev','dev-lead',[spec('dev')])['children']==[h]
    with pytest.raises(SystemExit):cmd_handoff_claim(Args(handoff_id=h,by='dev-member'))
    with pytest.raises(ValueError):org.execute_member(h,'design-lead',EditFixture({'dev.txt':'interface=v2'}))
    org.execute_member(h,'dev-lead',EditFixture({'dev.txt':'interface=v2'}))
    assert org.execute_member(h,'dev-lead',EditFixture({'dev.txt':'SHOULD NOT WRITE'}))['runtime']['state']=='returned'
    assert org.report_goal(rid)['dispatches']==1
    with pytest.raises(ValueError):org.submit_team(rid,'dev','dev-lead','Fabricated completion')
    with pytest.raises(SystemExit):cmd_handoff_approve(Args(handoff_id=h,by='dot',note='Bypass'))
    org.review_member(h,'dev-lead',True,'Evidence read')
    org.submit_team(rid,'dev','dev-lead','Accepted child proof')
    root,o=org._root(rid);o['policy']['limits']['max_dispatches']=1;org._save(rid,root)
    with pytest.raises(ValueError,match='budget'):org.execute_member(d,'design-lead',EditFixture({'design.txt':'interface=v2'}))
    assert org.report_goal(rid)['dispatches']==1


def test_missing_evidence_cannot_be_accepted(orch_state,tmp_path):
    r,p=setup(tmp_path);rid=org.prepare_goal(r,p,'dot')['room']
    h=org.delegate(rid,'dev','dev-lead',[spec('dev')])['children'][0]
    class Forged:
        def execute(self,order,attempt_id):return dict(status='success',exit_code=0,attempt_id=attempt_id,artifacts=['dev.txt'])
    org.execute_member(h,'dev-lead',Forged())
    with pytest.raises((ValueError,OSError)):org.review_member(h,'dev-lead',True,'Trust claimed result')
    assert not org._read(h).get('internal_review')


def test_team_budget_deadline_uncertain_and_escalation(orch_state,tmp_path):
    from datetime import datetime,timedelta,timezone
    r,p=setup(tmp_path);r['teams'][0]['max_dispatches']=1
    rid=org.prepare_goal(r,p,'dot')['room']
    h=org.delegate(rid,'dev','dev-lead',[spec('dev','bad')])['children'][0]
    org.execute_member(h,'dev-lead',EditFixture({'dev.txt':'bad'},'failed'))
    org.review_member(h,'dev-lead',False,'Fix concrete interface')
    fix=spec('dev','fix',h)
    successor=org.delegate(rid,'dev','dev-lead',[fix])['children'][0]
    assert org.delegate(rid,'dev','dev-lead',[fix])['children']==[successor]
    with pytest.raises(ValueError,match='Team dispatch budget'):org.execute_member(successor,'dev-lead',EditFixture({'dev.txt':'interface=v2'}))
    assert org.report_goal(rid)['dispatches']==1
    assert org.escalate(rid,'dev-lead','Team budget exhausted; CTO judgment required','dev')['status']=='needs_cto'
    with pytest.raises(ValueError):org.execute_member(successor,'dev-lead',EditFixture({'dev.txt':'interface=v2'}))
    assert org.resume_goal(rid,'dot','Stop dev execution; inspect existing evidence')['status']=='active'
    root,o=org._root(rid);o['prepared_at']=(datetime.now(timezone.utc)-timedelta(hours=1)).isoformat();org._save(rid,root)
    with pytest.raises(ValueError,match='deadline'):org.execute_member(successor,'dev-lead',EditFixture({'dev.txt':'interface=v2'}))
    assert org.escalate(rid,'dot','Deadline exceeded; authorize a new goal')['status']=='needs_user'
    with pytest.raises(ValueError,match='User decision'):org.resume_goal(rid,'dot','Pretend user agreed')


def test_dependency_mutation_and_forged_ledger(orch_state,tmp_path):
    r,p=setup(tmp_path);rid=org.prepare_goal(r,p,'dot')['room']
    dev=run_team(rid,'dev','interface=v2')
    design=run_team(rid,'design','interface=v2')
    parent=org._read(org._root(rid)[1]['teams']['design']['handoff'])
    parent['execution']['child_handoffs'][0]['id']='forged-child'
    storage.write_state(storage.handoff_path(parent['handoff']['id']),parent)
    with pytest.raises(ValueError,match='ledger'):org.evaluate_goal(rid,'dot','Forged ledger cannot approve')
    (tmp_path/'dev.txt').write_text('interface=v3')
    with pytest.raises(ValueError):org._member_proof(org._read(design))


def test_uncertain_started_no_repeat_and_no_accept(orch_state,tmp_path):
    r,p=setup(tmp_path);rid=org.prepare_goal(r,p,'dot')['room']
    h=org.delegate(rid,'dev','dev-lead',[spec('dev')])['children'][0]
    class Interrupted:
        def execute(self,order,attempt_id):raise KeyboardInterrupt('simulated host death')
    with pytest.raises(KeyboardInterrupt):org.execute_member(h,'dev-lead',Interrupted())
    assert org.execute_member(h,'dev-lead',EditFixture({'dev.txt':'interface=v2'}))['runtime']['state']=='started'
    assert not (tmp_path/'dev.txt').exists()
    assert org.report_goal(rid)['dispatches']==1
    with pytest.raises(ValueError,match='uncertain'):org.review_member(h,'dev-lead',True,'Trust uncertain run')


def test_configured_member_adapter_and_role_selection(orch_state,tmp_path):
    r,p=setup(tmp_path)
    p['actors'][3]['adapter']={'kind':'offline-fixture','enabled':True,'files':{'dev.txt':'interface=v2'}}
    rid=org.prepare_goal(r,p,'dot')['room'];h=org.delegate(rid,'dev','dev-lead',[spec('dev')])['children'][0]
    assert org.execute_member(h,'dev-lead')['state']=='returned'
    assert (tmp_path/'dev.txt').read_text()=='interface=v2'
    r2=copy.deepcopy(r);r2['request_id']='disabled'
    p['actors'][1]['tier']='small'
    with pytest.raises(ValueError,match='No available lead'):org.prepare_goal(r2,p,'dot')


def test_cto_can_reject_stale_team_and_resume_targeted_rework(orch_state,tmp_path):
    r,p=setup(tmp_path);rid=org.prepare_goal(r,p,'dot')['room']
    run_team(rid,'dev','interface=v2');run_team(rid,'design','interface=v2')
    (tmp_path/'design.txt').write_text('changed after internal acceptance')
    result=org.evaluate_goal(rid,'dot','Stale design evidence requires correction',rework_team='design')
    assert result['status']=='rework' and not result['integration']['evidence']['passed']
    successor=org.rework_team(rid,'design','dot')['handoff']
    assert org.rework_team(rid,'design','dot')['handoff']==successor
    with pytest.raises(ValueError):org.submit_team(rid,'design','design-lead','Ledger alone is not fresh delegated work')
    brief=org.brief_team(rid,'design','design-lead')
    assert brief['team_rework']['must_address']==['Stale design evidence requires correction']
