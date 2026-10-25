"""Policy-bound D1 entry. Synthetic mode never executes the configured live binary."""
from pathlib import Path
from datetime import datetime,timezone
import argparse,fcntl,hashlib,json,os,re,shlex,subprocess,sys,time,uuid
import yaml
from executor.bridge.provider_bridge_core import load_policy,BudgetCounters
from executor.bridge.evidence_contract import validate as validate_ledger
from executor.bridge.stage_inputs import ready_receipt
from executor.runtime.process_groups_frozen import GroupRegistry,snapshot
from executor.runtime.runtime_profile import build
from lib.execution_context import reference,max_route,max_environment
from lib.cli_pinned import configure_execution,BINARY,CHECKSUM
from lib.hierarchy_sequence import require_completed
from lib.validators import validate_slug

ROOT=Path(__file__).resolve().parents[1]
REWORK_QUESTION='rework requires overwrite of owned artifact; not supported in this profile version'

def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def ref(p):return {'path':str(Path(p).resolve()),'sha256':sha(p)}
def read_ref(r):
    r=reference(r,'execution input');p=Path(r['path'])
    if p.is_symlink() or sha(p)!=r['sha256']:raise ValueError('Execution input changed')
    return json.loads(p.read_text())
def save(p,value):
    with Path(p).open('x') as f:json.dump(value,f,ensure_ascii=False,indent=2);f.write('\n')
def source():
    names=subprocess.check_output(['git','--no-optional-locks','-C',str(ROOT),'ls-files','--cached','--others','--exclude-standard','-z']).decode().split('\0')
    rows=[{'relative_path':n,'sha256':sha(ROOT/n),'size':(ROOT/n).stat().st_size} for n in sorted(set(filter(None,names)))]
    return {'rows':rows,'sha256':hashlib.sha256(json.dumps(rows,sort_keys=True,separators=(',',':')).encode()).hexdigest(),'head':subprocess.check_output(['git','--no-optional-locks','-C',str(ROOT),'rev-parse','HEAD']).decode().strip(),'dirty':bool(subprocess.check_output(['git','--no-optional-locks','-C',str(ROOT),'status','--porcelain']))}

class Decision(RuntimeError):
    def __init__(self,question,refs=()):super().__init__(question);self.refs=list(refs)

def owned_register(process,registry,label):
    try:return registry.register(process,label,str(registry.raw))
    except Exception as exc:
        reaped=False
        try:
            process.terminate()
            try:process.wait(timeout=2)
            except subprocess.TimeoutExpired:process.kill();process.wait(timeout=2)
            reaped=True
        finally:
            path=registry.raw/'registration-stop-unproven.json'
            save(path,{'pid':process.pid,'direct_child_reaped':reaped,'stop_unproven':True,'error':type(exc).__name__+': '+str(exc)})
        raise Decision('Process registration/descendant stop unproven',[ref(path)])

class Execution:
    def __init__(self,policy_path,request_path,out):
        self.policy_path=Path(policy_path).resolve();self.request_path=Path(request_path).resolve();self.out=Path(out).resolve()
        self.policy_ref=ref(self.policy_path)
        self.p=load_policy(self.policy_path,self.policy_ref['sha256']);self.synthetic=self.p['mode']=='dry_run';self.commands=[];self.started=time.monotonic();self.oracle_summary=None;self.prepared=False
        self.task=self.out/'task';self.state=self.out/'state';self.control=self.out/'control';self.capture=self.out/'private-provider-capture'
        self.python=str(Path(sys.executable).resolve());self.request=yaml.safe_load(self.request_path.read_text())
        needed={'version','request_id','goal_id','goal','requirements_file','acceptance'}
        if not isinstance(self.request,dict) or not needed<=set(self.request) or set(self.request)-needed-{'dry_run_case'}:raise ValueError('Exact D1 request fields required')
        if type(self.request['version']) is not int or self.request['version']!=1 or self.request['goal_id']!='d1-summarize':raise ValueError('Unsupported D1 request')
        validate_slug(self.request['request_id'],'request_id')
        if not isinstance(self.request['goal'],str) or not self.request['goal'].strip() or not isinstance(self.request['acceptance'],list) or not self.request['acceptance'] or any(not isinstance(x,str) or not x for x in self.request['acceptance']):raise ValueError('Explicit goal/acceptance required')
        self.sid=self.request['request_id'];self.case=self.request.get('dry_run_case','normal')
        if self.case not in ('normal','rework','provider-error','oracle-error','missing-receipt','stderr-error','rework-success','rework-repeat','rework-outside') or not self.synthetic and 'dry_run_case' in self.request:raise ValueError('Synthetic request cannot enter live')
        self.requirements=Path(self.request['requirements_file']).resolve();self.requirements.read_bytes()
        approved_oracle=reference(self.p['validation']['oracle'],'oracle')
        self.oracle=Path(approved_oracle['path']).resolve()
        if sha(self.oracle)!=approved_oracle['sha256']:raise ValueError('Oracle source hash mismatch')
        self.private=self.oracle.parent
        if self.private.is_relative_to(self.out) or self.out.is_relative_to(self.private) or self.out.is_relative_to(ROOT) or ROOT.is_relative_to(self.out):raise ValueError('Code/run/private oracle scopes overlap')
        counter=Path(self.p['budget']['counters_path']).resolve()
        if counter.is_relative_to(self.out) or counter.is_relative_to(ROOT) or counter.is_relative_to(self.private):raise ValueError('Persistent counter must be outside run/code/oracle')
        self.budgets=BudgetCounters(counter,'d1-summarize',self.out.name,self.p['approval']['policy_sha256'],require_history=not self.synthetic)
        if not self.synthetic:self.budgets.validate_history(self.p['budget']['baseline_refs'])
        binary=self.p['live']['binary']
        if binary['path']!=BINARY or binary['sha256']!=CHECKSUM:raise ValueError('D1 uses the existing pinned authority only')
        self.pin=reference(binary.get('readiness_ref'),'pinned_readiness');pin=read_ref(self.pin)
        if not self.synthetic and (pin.get('test_author') or pin.get('synthetic')):raise ValueError('Synthetic readiness cannot enter live')
        configure_execution(self.pin)  # Actual unchanged gate; no metadata subprocess.
        self.identity=source()
        if not self.synthetic and self.identity['dirty']:raise ValueError('Live requires a committed clean source')
        self.binding={'source_sha256':self.identity['sha256'],'head':self.identity['head'],'policy':dict(self.policy_ref),'request':ref(self.request_path),'requirements':ref(self.requirements),'oracle':dict(approved_oracle,path=str(self.oracle)),'mode':self.p['mode']}
        # The approval is the expectation; later host bytes never become a new baseline.
        if sha(self.oracle)!=approved_oracle['sha256']:raise ValueError('Oracle source hash mismatch during initialization')
        if ref(self.policy_path)!=self.policy_ref:raise ValueError('Policy source hash changed during initialization')

    def check_policy(self):
        if ref(self.policy_path)!=self.policy_ref:raise Decision('Signed policy source changed')

    def prepare(self):
        self.check_policy()
        self.out.parent.mkdir(parents=True,exist_ok=True)
        lockpath=self.out.parent/(self.out.name+'.executor-lock')
        if lockpath.resolve()==self.budgets.path.resolve():raise ValueError('Counter/run lock scopes overlap')
        self.run_lock=lockpath.open('a+')
        try:fcntl.flock(self.run_lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:self.run_lock.close();raise Decision('Run already active; no duplicate controller')
        if self.out.exists():
            if not (self.out/'manifest.json').is_file() or json.loads((self.out/'manifest.json').read_text())['binding']!=self.binding:raise Decision('Existing output is not the same bound run')
            self.prepared=True
        else:
            self.out.mkdir();self.task.mkdir();self.state.mkdir();self.control.mkdir();(self.out/'cli').mkdir()
            (self.task/'REQUIREMENTS.md').write_bytes(self.requirements.read_bytes())
            save(self.out/'manifest.json',{'binding':self.binding,'source':self.identity});self.prepared=True
        self.budgets.path.parent.mkdir(parents=True,exist_ok=True);self.budgets.initialize(self.p['budget']['baseline_refs'])
        self.fake=None
        if self.synthetic:
            fake=self.control/'synthetic-provider'
            if not fake.exists():
                fixture=ROOT/'tests/fixtures/executor_run_fake.py';scenario=ROOT/'tests/fixtures/executor_run_scenario.json'
                template=fixture.read_text().replace('__SCENARIO_DATA__',repr(json.loads(scenario.read_text()))).replace('__FIXTURE_CASE__',repr(self.case))
                header='#!/bin/sh\n""":"\nunset KJ_BRIDGE_CONFIG PYTHONPATH\nexec '+shlex.quote(self.python)+' -I -B "$0" "$@"\n":"""\n'
                fake.write_text(header+template);fake.chmod(0o700)
                save(self.control/'synthetic-source.json',{'test_author':True,'fixture':ref(fixture),'scenario':ref(scenario),'binary':ref(fake)})
            self.fake=fake
            account=self.control/'synthetic-account.json'
            if not account.exists():save(account,{'test_author':True,'oauthAccount':{'hasExtraUsageEnabled':False}})
            self.account=account
        else:self.account=Path.home()/'.claude.json'

    def check_budget(self):
        s=self.budgets.snapshot();b=self.p['budget']
        if s['pending']:raise Decision('Unresolved provider reservation; no replay')
        remaining=min(b['per_run_sessions']-s['run'],b['per_goal_sessions']-s['goal'],b['total_sessions']-s['total'])
        if remaining<=0:raise Decision('Provider session budget exhausted')
        return remaining

    def process(self,argv,folder,*,cwd,env=None,timeout=None):
        folder.mkdir(parents=True,exist_ok=False);g=GroupRegistry(folder)
        save(folder/'invocation.json',{'argv':argv,'cwd':str(cwd)})
        with (folder/'stdout.txt').open('x') as out,(folder/'stderr.txt').open('x') as err:
            p=subprocess.Popen(argv,cwd=cwd,stdin=subprocess.DEVNULL,stdout=out,stderr=err,text=True,start_new_session=True,env=env)
            row=owned_register(p,g,'executor-owned-process');stopped=False;timed_out=False
            try:p.wait(timeout=timeout)
            except subprocess.TimeoutExpired:timed_out=True
            finally:stopped=g.stop(row,'executor-finally',p)
        save(folder/'result.json',{'pid':p.pid,'exit':p.returncode,'stopped':stopped,'timed_out':timed_out,'group':row})
        stdout=(folder/'stdout.txt').read_text();stderr=(folder/'stderr.txt').read_text()
        if not stopped or timed_out or p.returncode!=0 or stderr:raise Decision('Process failed, stderr present or stop unproven',[ref(folder/'result.json'),ref(folder/'stderr.txt')])
        return stdout

    def observe_auth(self):
        self.check_policy()
        self.check_budget();max_environment(os.environ)
        folder=self.out/('auth-'+uuid.uuid4().hex);folder.mkdir();(folder/'runtime-scratch').mkdir()
        settings=folder/'settings.json';save(settings,{'env':{'DISABLE_AUTOUPDATER':'1','DISABLE_UPDATES':'1'},'cleanupPeriodDays':999999})
        binary=self.fake if self.synthetic else Path(self.p['live']['binary']['path']);native=(self.control/'sessions' if self.synthetic else Path.home()/'.claude/session-env')/str(uuid.uuid4())
        profile=build(folder,self.task,self.task,native,bindings=[settings],trusted_code=[binary] if self.synthetic else [],binary=binary,writes=[],network=False)
        sb=folder/'auth.sb';sb.write_text(profile)
        argv=['/usr/bin/sandbox-exec','-f',str(sb),str(binary),'--setting-sources','','--settings',str(settings),'auth','status']
        process_dir=folder/'process';process_dir.mkdir();registry=GroupRegistry(process_dir)
        save(process_dir/'invocation.json',{'argv':argv,'cwd':str(self.task),'raw_identity_fields_saved':False})
        p=subprocess.Popen(argv,cwd=self.task,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,start_new_session=True,env={**os.environ,'DISABLE_AUTOUPDATER':'1','DISABLE_UPDATES':'1'})
        owned=owned_register(p,registry,'readonly-auth-status');timed_out=False
        try:text,err=p.communicate(timeout=min(20,self.p['limits']['per_call_seconds']))
        except subprocess.TimeoutExpired:
            timed_out=True;registry.stop(owned,'readonly-auth-timeout',p);text,err=p.communicate(timeout=2)
        finally:stopped=registry.stop(owned,'readonly-auth-finally',p)
        raw_hash=hashlib.sha256(text.encode()).hexdigest()
        try:filtered={k:json.loads(text).get(k) for k in ['loggedIn','authMethod','subscriptionType','apiProvider']}
        except ValueError:filtered={}
        save(process_dir/'stdout-filtered.json',{'fields':filtered,'stdout_sha256':raw_hash,'bytes':len(text.encode())})
        save(process_dir/'stderr-metadata.json',{'bytes':len(err.encode()),'sha256':hashlib.sha256(err.encode()).hexdigest()})
        save(process_dir/'result.json',{'pid':p.pid,'exit':p.returncode,'stopped':stopped,'timed_out':timed_out,'group':owned})
        if p.returncode!=0 or not stopped or timed_out or err:raise Decision('Readonly auth status failed or stop unproven',[ref(process_dir/'result.json')])
        raw=json.loads(text);auth={k:raw.get(k) for k in ['loggedIn','authMethod','subscriptionType','apiProvider']}
        if not self.synthetic and (raw.get('test_author') or raw.get('synthetic')):raise Decision('Synthetic auth cannot enter live')
        extra=json.loads(self.account.read_text()).get('oauthAccount',{}).get('hasExtraUsageEnabled')
        status={'utc':datetime.now(timezone.utc).isoformat(),'status':'PASS','exit':0,'owned_group_stopped':True,'auth_status':auth,'extra_usage':{'hasExtraUsageEnabled':extra},'stdout_sha256':hashlib.sha256(text.encode()).hexdigest(),'raw_identity_fields_saved':False,'synthetic':self.synthetic}
        save(folder/'status.json',status);route={'status':'PASS','auth_preserved':True,'binary_sha256':self.p['live']['binary']['sha256'],'oauth_status_receipt':ref(folder/'status.json'),'synthetic':self.synthetic}
        save(folder/'route.json',route);max_route(ref(folder/'route.json'),self.p['live']['binary']['sha256'],self.p['auth']['max_age_minutes'])
        self.route=ref(folder/'route.json');return self.route

    def configure(self):
        self.check_policy()
        models={'wire-'+role:self.p['live']['models'][role] for role in ['cto','lead','member']}
        cfg={'candidate':str(ROOT),'candidate_sha256':self.identity['sha256'],'task':str(self.task),'oracle_private':str(self.private),'oracle_canary':self.p['validation']['oracle']['sha256'],'binary':self.p['live']['binary']['path'],'binary_sha256':self.p['live']['binary']['sha256'],'models':models,'account_config_path':str(self.account),'session_env_root':str(self.control/'sessions'),'policy_ref':dict(self.policy_ref),'goal_id':'d1-summarize','run_id':self.out.name}
        if self.synthetic:cfg.update(dry_run_binary=str(self.fake),dry_run_binary_sha256=sha(self.fake))
        config=self.control/('bridge-'+uuid.uuid4().hex+'.json');save(config,cfg);self.config=config
        native={'failure_policy':'strict','budget_mode':'overall','limits':{'max_dispatches':self.p['budget']['per_run_sessions'],'max_minutes':max(1,self.p['limits']['overall_seconds']//60)},'actors':[]}
        for role,caps in [('cto',['review']),('lead',['team-lead','python','review']),('member',['python'])]:
            adapter={'kind':'cli','enabled':True,'provider':'claude','cli_policy':'pinned_readiness','billing_mode':'oauth_max','binary':cfg['binary'],'model':models['wire-'+role],'pinned_readiness':self.pin,'oauth_route':self.route,'oauth_status_max_age_minutes':self.p['auth']['max_age_minutes'],'timeout_seconds':self.p['limits']['per_call_seconds'],'allowed_tools':['Read','Write']}
            native['actors'].append({'peer':'wire-'+role,'roles':[role],'tier':'small' if role=='member' else 'judgment','available':True,'remaining_minutes':native['limits']['max_minutes'],'capabilities':caps,'adapter':adapter})
        policy=self.control/('native-policy-'+uuid.uuid4().hex+'.json');save(policy,native);self.native_policy=policy
        with (self.out/'config-bindings.jsonl').open('a') as f:f.write(json.dumps({'bridge':ref(config),'native_policy':ref(policy)})+'\n');f.flush();os.fsync(f.fileno())

    def cli(self,args):
        if time.monotonic()-self.started>=self.p['limits']['overall_seconds']:raise Decision('Overall policy deadline')
        if source()['sha256']!=self.identity['sha256'] or ref(self.policy_path)!=self.binding['policy']:raise Decision('Source or signed policy changed')
        env={**os.environ,'KARAJAN_STATE_ROOT':str(self.state),'PYTHONDONTWRITEBYTECODE':'1','DISABLE_AUTOUPDATER':'1','DISABLE_UPDATES':'1','KJ_BRIDGE_CONFIG':str(self.config),'PYTHONPATH':os.pathsep.join([str(ROOT/'executor/bridge'),str(Path(yaml.__file__).resolve().parents[1])])}
        index=len(list((self.out/'cli').iterdir()))+1;folder=self.out/'cli'/f'{index:04d}'
        # A fresh process for every public CLI call. Refuse to enter orchctl if
        # startup did not install the exact bridge; never fall through to live Popen.
        guard="import sys,subprocess,runpy;from pathlib import Path;entry=Path(sys.argv[1]).resolve();assert subprocess.Popen.__name__=='Protected' and Path(subprocess.Popen.__init__.__code__.co_filename).resolve()==entry.parent/'executor/bridge/provider_bridge_core.py','Expected bridge not installed';sys.argv=sys.argv[1:];runpy.run_path(str(entry),run_name='__main__')"
        argv=[self.python,'-B','-c',guard,str(ROOT/'orchctl'),*args];self.commands.append({'argv':argv,'public_entrypoint':str(ROOT/'orchctl'),'execution':'fresh-process-public-cli-with-startup-assertion','evidence':str(folder)})
        return self.process(argv,folder,cwd=self.task,env=env,timeout=max(.1,self.p['limits']['overall_seconds']-(time.monotonic()-self.started)))

    def read_state(self):
        return yaml.safe_load((self.state/'runtime/host-sessions'/(self.sid+'.yaml')).read_text())

    def ledger(self):
        path=self.out/'provider-ledger.jsonl'
        rows=[json.loads(x) for x in path.read_text().splitlines() if x]
        validate_ledger(rows,self.capture,self.identity['sha256'],limits={'per_run_sessions':self.p['budget']['per_run_sessions'],'per_call_seconds':self.p['limits']['per_call_seconds']},require_real=not self.synthetic)
        for start in [r for r in rows if r['event']=='start']:
            attempts=list((self.state/'runtime/cto-invocations').glob(start['attempt']+'-*'))
            if len(attempts)!=1:raise Decision('Native capture missing/ambiguous')
            for name in ['stdout.log','stderr.log']:
                p=attempts[0]/name;data=p.read_bytes()
                if name=='stderr.log' and data:raise Decision('Provider stderr present',[ref(p)])
        return rows

    def run_oracle(self):
        if sha(self.oracle)!=self.binding['oracle']['sha256']:raise Decision('Oracle source drift before execution',[ref(self.oracle)])
        rows=self.ledger();target=self.task/'summarize.py'
        if not target.is_file() or not any(r.get('event')=='worker-artifact' and r.get('sha256')==sha(target) for r in rows):raise Decision('Missing actual worker Write receipt')
        folder=self.out/('oracle-'+uuid.uuid4().hex)
        text=self.process([self.python,'-I','-B',str(self.oracle),str(self.task)],folder,cwd=self.private,timeout=self.p['limits']['per_call_seconds'])
        if sha(self.oracle)!=self.binding['oracle']['sha256']:raise Decision('Oracle source drift after execution',[ref(self.oracle)])
        result=json.loads(text)
        if set(result)!={'status','candidate_sha256','count'} or result['status']!='PASS' or result['candidate_sha256']!=sha(target) or type(result['count']) is not int or result['count']<1:raise Decision('Unbound oracle result')
        self.oracle_summary=result
        stdout=self.out/'oracle-stdout.txt'
        if stdout.exists():
            if stdout.read_text()!=text:raise Decision('Existing oracle evidence changed')
        else:stdout.write_text(text)
        receipt=self.task/'.validation/receipt.json';receipt.parent.mkdir(exist_ok=True)
        if receipt.exists():
            if json.loads(receipt.read_text())!=result:raise Decision('Existing public oracle receipt changed')
        else:save(receipt,result)
        ready=self.out/'oracle-ready-input.json'
        binding={'receipt_path':str(receipt),'receipt_sha256':sha(receipt),'candidate_sha256':sha(target),'oracle_stdout_sha256':sha(stdout)}
        if not ready.exists():save(ready,binding)
        elif json.loads(ready.read_text())!=binding:raise Decision('Oracle ready binding changed')


    def rework_step(self,turn,action,team):
        state=self.read_state()
        for previous in state.get('turns',{}).values():require_completed(previous)
        if state.get('status') in ('needs_user','needs_cto','stopped'):raise Decision('Native decision/stop pending')
        if turn not in state.get('turns',{}):
            self.check_budget();self.cli(['host','step',self.sid,'--turn',turn,'--by','wire-lead','--team',team,'--allow-live'])
        actual=self.read_state()['turns'].get(turn);require_completed(actual);self.ledger()
        if actual['proposal']['action']!=action:raise Decision('Unexpected native rework action; no automatic correction calls')
        return actual

    def member_rework(self,review,team):
        while review['proposal']['arguments'].get('accept') is False:
            if self.p['retry']['member_rework_max']==0:raise Decision(REWORK_QUESTION,[ref(self.state/'runtime/host-sessions'/(self.sid+'.yaml'))])
            hid=review['proposal']['arguments']['handoff'];trail=[];seen=set()
            while hid:
                if hid in seen:raise Decision('Native rework lineage cycle')
                seen.add(hid);validate_slug(hid,'rework handoff');path=self.state/'handoffs'/(hid+'.yaml');child=yaml.safe_load(path.read_text());inspection=child.get('internal_review') or {}
                if inspection.get('outcome')!='rework' or not inspection.get('inspection',{}).get('findings'):raise Decision('Native independent rework findings missing',[ref(path)])
                marker=child['execution']['hierarchy']
                if marker.get('owned_files')!=['summarize.py'] or marker.get('team')!=team:raise Decision('Unsupported rework ownership',[ref(path)])
                causes=tuple(sorted((f['requirement'],'summarize.py',f['id']) for f in inspection['inspection']['findings']))
                trail.append({'handoff':hid,'path':path,'depth':marker['rework_depth'],'causes':causes});hid=(child.get('rework') or {}).get('source_handoff')
            current=trail[0];streak=0
            for prior in trail:
                if prior['causes']!=current['causes']:break
                streak+=1
            if streak>=self.p['retry']['same_cause_consecutive_max']:raise Decision('Same cause consecutive rework limit reached',[ref(p['path']) for p in trail[:streak]])
            if current['depth']>=self.p['retry']['member_rework_max']:raise Decision('Member rework policy limit reached',[ref(current['path'])])
            cycle=current['depth']+1
            self.rework_step('lead-rework-delegate-'+str(cycle),'delegate',team)
            self.rework_step('lead-rework-execute-'+str(cycle),'execute',team)
            review=self.rework_step('lead-rework-review-'+str(cycle),'review',team)
        return review

    def execute(self):
        self.prepare()
        statepath=self.state/'runtime/host-sessions'/(self.sid+'.yaml')
        if statepath.exists() and self.read_state().get('turns',{}).get('cto-final-report',{}).get('state')=='applied':
            bindings=[json.loads(x) for x in (self.out/'config-bindings.jsonl').read_text().splitlines() if x];bound=bindings[-1];read_ref(bound['bridge']);self.config=Path(bound['bridge']['path'])
            state=self.read_state()
            for turn in state['turns'].values():require_completed(turn)
            receipt=ready_receipt(self.task,self.out)
            if not receipt:raise Decision('Existing acceptance evidence changed')
            self.oracle_summary=json.loads((self.task/'.validation/receipt.json').read_text())
            report=yaml.safe_load(self.cli(['org','report',state['root_room']]))
            rows=self.ledger()
            if report.get('accepted') is not True or report.get('evidence_current') is not True or report.get('issues') or not any(r.get('event')=='review-read' and r.get('artifact_sha256')==receipt['candidate_sha256'] and r.get('oracle_receipt_sha256')==receipt['sha256'] for r in rows):raise Decision('Existing acceptance is not current')
            return {'status':'DRY_RUN_ACCEPTED' if self.synthetic else 'ACCEPTED','accepted':True,'existing':True,'oracle':self.oracle_summary}
        self.observe_auth();self.configure()
        if not statepath.exists():
            if list(self.state.iterdir()):raise Decision('Prepared native state has no matching session')
            self.cli(['init'])
            for role,kind,caps in [('cto','reviewer','review'),('lead','worker','team-lead,python,review'),('member','worker','python')]:self.cli(['peer','add','wire-'+role,'--type',kind,'--name','wire-'+role,'--cwd',str(self.task),'--capabilities',caps])
            seed=self.control/'request.json';save(seed,{'request_id':self.sid,'cwd':str(self.task),'message':self.request['goal']+'\n'+(self.task/'REQUIREMENTS.md').read_text(),'constraints':self.request['acceptance']})
            self.cli(['host','prepare','--file',str(seed),'--policy',str(self.native_policy),'--by','wire-cto'])
        phases=[('cto-plan','wire-cto','prepare'),('lead-allocation','wire-lead','allocation-review'),('lead-delegate','wire-lead','delegate'),('lead-execute','wire-lead','execute'),('lead-review','wire-lead','review'),('lead-submit','wire-lead','submit'),('cto-evaluate','wire-cto','evaluate'),('cto-final-report','wire-cto','report')]
        team=None
        for turn,actor,action in phases:
            state=self.read_state()
            for previous in state.get('turns',{}).values():require_completed(previous)
            if state.get('status') in ('needs_user','needs_cto','stopped'):raise Decision('Native decision/stop pending')
            if actor=='wire-lead' and team is None:
                report=yaml.safe_load(self.cli(['org','report',state['root_room']]))
                if len(report.get('teams',{}))!=1:raise Decision('Unsupported non-single-team assignment')
                team,assigned=next(iter(report['teams'].items()))
                if assigned['lead']!=actor:raise Decision('Native lead differs from D1 profile')
            if turn not in state.get('turns',{}):
                self.check_budget();self.cli(['host','step',self.sid,'--turn',turn,'--by',actor,*(['--team',team] if actor=='wire-lead' else []),'--allow-live'])
            actual=self.read_state()['turns'].get(turn);require_completed(actual);self.ledger()
            proposal=actual['proposal']
            if proposal['action']!=action:raise Decision('Unexpected native action; no automatic correction calls')
            if action=='review' and proposal['arguments'].get('accept') is False:
                self.member_rework(actual,team)
            if action=='evaluate' and proposal['arguments'].get('rework_team'):
                raise Decision(REWORK_QUESTION,[ref(statepath)])
            if turn=='lead-execute' and self.p['retry']['member_rework_max']==0:self.run_oracle()
            if turn=='lead-review' and self.p['retry']['member_rework_max']>0:self.run_oracle()
            if self.oracle_summary and sha(self.task/'summarize.py')!=self.oracle_summary['candidate_sha256']:raise Decision('Artifact changed after oracle')
            if turn=='cto-evaluate':
                rows=self.ledger();receipt=self.task/'.validation/receipt.json'
                if not any(r.get('event')=='review-read' and r.get('phase')=='cto-evaluate' and r.get('artifact_sha256')==sha(self.task/'summarize.py') and r.get('oracle_receipt_sha256')==sha(receipt) for r in rows):raise Decision('Current CTO code/oracle receipt Read proof missing',[ref(self.out/'provider-ledger.jsonl'),ref(receipt)])
        state=self.read_state();report=yaml.safe_load(self.cli(['org','report',state['root_room']]))
        if report.get('accepted') is not True or report.get('evidence_current') is not True or report.get('issues'):raise Decision('Native final acceptance missing/stale')
        save(self.out/'native-final-report.json',report);return {'status':'DRY_RUN_ACCEPTED' if self.synthetic else 'ACCEPTED','accepted':True,'oracle':self.oracle_summary}

    def failure(self,exc):
        refs=list(exc.refs) if isinstance(exc,Decision) else []
        result={'status':'decision_required','accepted':False,'question':str(exc) if isinstance(exc,Decision) else type(exc).__name__+': '+str(exc),'options':['stop','manual'],'evidence_refs':refs}
        if self.prepared:
            fact=self.out/('execution-error-'+uuid.uuid4().hex+'.json')
            try:
                save(fact,{'error_type':type(exc).__name__,'error':str(exc),'commands':self.commands});refs.append(ref(fact))
            except Exception as error:result['evidence_errors']=[type(error).__name__+': '+str(error)]
        return result

    def finish(self,result):
        if not self.prepared:
            result.update(synthetic=self.synthetic,commands=self.commands);return result
        stopped=True;groups=[];errors=[];registries=[]
        def note(phase,path,error):
            errors.append({'phase':phase,'path':str(path),'error_type':type(error).__name__,'error':str(error)})
        try:
            for registry in self.out.rglob('own-process-groups.jsonl'):registries.append(registry)
        except Exception as error:note('registry-discovery',self.out,error);stopped=False
        for registry in sorted(registries):
            try:
                rows=[json.loads(x) for x in registry.read_text().splitlines() if x]
                required={'created':{'group','birth','owner','token'},'stopped':{'group','owner','token','remaining_pids'},'identity_mismatch':{'token','reason'}}
                for row in rows:
                    if not isinstance(row,dict) or row.get('event') not in required or not required[row['event']]<=set(row):raise ValueError('Malformed process registry record')
                    if row['event'] in ('created','stopped') and (type(row['group']) is not int or row['group']<1):raise ValueError('Malformed process registry group')
                    if row['event']=='stopped' and (not isinstance(row['remaining_pids'],list) or any(type(pid) is not int or pid<1 for pid in row['remaining_pids'])):raise ValueError('Unproven process registry remaining list')
            except Exception as error:note('registry-read',registry,error);stopped=False;continue
            for row in [x for x in rows if x.get('event')=='created']:
                groups.append(row)
                try:
                    if not GroupRegistry(registry.parent).stop_owner(row['owner'],'executor-final-audit'):stopped=False
                except Exception as error:note('owned-stop',registry,error);stopped=False
        try:
            live=snapshot();remaining=[pid for row in groups for pid,r in live.items() if r['pgid']==row['group'] and not r['stat'].startswith('Z') and (pid!=row['group'] or r['birth']==row['birth'])]
        except Exception as error:note('ps-observation',self.out,error);remaining=None;stopped=False
        try:
            if list(self.out.rglob('registration-stop-unproven.json')):stopped=False;remaining=None
        except Exception as error:note('registration-audit',self.out,error);stopped=False;remaining=None
        try:counter=self.budgets.snapshot()
        except Exception as error:note('counter-audit',self.budgets.path,error);counter=None
        if errors:remaining=None
        audit=self.out/('finalization-'+uuid.uuid4().hex+'.json');audit_ref=[]
        try:
            save(audit,{'previous_result':result,'stopped':stopped,'remaining_owned_pids':remaining,'counter':counter,'errors':errors,'registries':[str(p) for p in registries]});audit_ref=[ref(audit)]
        except Exception as error:note('finalization-evidence',audit,error)
        if errors or not stopped or remaining is None or remaining:
            result={'status':'decision_required','accepted':False,'question':'Owned process stop or finalization unproven','options':['stop','manual'],'evidence_refs':audit_ref,'finalization_errors':errors}
        result.update(synthetic=self.synthetic,commands=self.commands,owned_groups=len(groups),remaining_owned_pids=remaining,source_sha256=self.identity['sha256'],counter=counter)
        resultpath=self.out/('result-'+uuid.uuid4().hex+'.json')
        try:save(resultpath,result);result['result_path']=str(resultpath)
        except Exception as error:
            note('result-evidence',resultpath,error);result.update(status='decision_required',accepted=False,question='Finalization result evidence unavailable',options=['stop','manual'],evidence_refs=audit_ref,finalization_errors=errors)
        return result

def main(argv=None):
    parser=argparse.ArgumentParser();parser.add_argument('--policy',required=True);parser.add_argument('--request',required=True);parser.add_argument('--out',required=True);args=parser.parse_args(argv)
    execution=None
    try:
        execution=Execution(args.policy,args.request,args.out)
        try:result=execution.execute()
        except Exception as exc:result=execution.failure(exc)
        result=execution.finish(result);print(json.dumps(result));return 0 if result.get('accepted') is True else 3
    except Exception as exc:
        if execution is not None and execution.prepared:
            print(json.dumps({'status':'decision_required','accepted':False,'question':'Unexpected post-start finalization failure','options':['stop','manual'],'evidence_refs':[],'finalization_errors':[type(exc).__name__+': '+str(exc)]}));return 3
        print(json.dumps({'status':'REJECTED','error':type(exc).__name__+': '+str(exc),'accepted':False}));return 2
    finally:
        if execution is not None and getattr(execution,'run_lock',None) is not None:execution.run_lock.close()

if __name__=='__main__':sys.exit(main())
