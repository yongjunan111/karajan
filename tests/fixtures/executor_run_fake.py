# Synthetic external auth/provider endpoint. No product/core imports.
import hashlib,json,os,shlex,subprocess,sys,uuid
from pathlib import Path
SCENARIO=__SCENARIO_DATA__
CASE=__FIXTURE_CASE__
args=sys.argv[1:]
if args[-2:]==['auth','status']:
    print(json.dumps({'loggedIn':True,'authMethod':'claude.ai','subscriptionType':'max','apiProvider':'firstParty','test_author':True,'email':'synthetic-not-an-account@example.invalid','accountUuid':uuid.uuid4().hex}));sys.exit(0)
prompt=sys.stdin.read();envelope=json.loads(prompt[prompt.index('{'):]);order=envelope['work_order'];attempt=envelope['attempt_id']
if CASE=='terminal-provider-error' and Path(order['cwd']).name=='cto-final-report':sys.stderr.write('synthetic terminal provider failure\n');sys.exit(1)
if CASE=='provider-error':sys.stderr.write('synthetic provider failure\n');sys.exit(1)
settings=json.loads(Path(args[args.index('--settings')+1]).read_text());session=args[args.index('--session-id')+1];model=args[args.index('--model')+1]
def hook(kind,tool=None,path=None,content=None,ident=None,error=None):
    event={'hook_event_name':kind,'session_id':session,'cwd':order['cwd'],'model':model}
    if tool:
        event.update(tool_name=tool,tool_use_id=ident,tool_input={'file_path':str(path)})
        if content is not None:event['tool_input']['content']=content
    if error is not None:event['error']=error
    command=settings['hooks'][kind][0]['hooks'][0]['command']
    p=subprocess.run(shlex.split(command),input=json.dumps(event),capture_output=True,text=True)
    if p.returncode or p.stderr:sys.stderr.write('synthetic actual hook failed: '+p.stdout+p.stderr);sys.exit(1)
    value=json.loads(p.stdout)
    if value.get('continue') is False or value.get('hookSpecificOutput',{}).get('permissionDecision')=='deny':sys.stderr.write('synthetic hook denial: '+p.stdout);sys.exit(1)
def read(path,index):
    ident='synthetic-read-'+str(index);hook('PreToolUse','Read',path,ident=ident);data=Path(path).read_bytes();hook('PostToolUse','Read',path,ident=ident);return data
def write(path,content):
    hook('PreToolUse','Write',path,content,'synthetic-write');Path(path).write_text(content);hook('PostToolUse','Write',path,content,'synthetic-write')
def digest(value):return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
hook('SessionStart')
protocol=order.get('host_protocol')
if Path(order['cwd']).name=='cto-final-report' and CASE=='terminal-denial':hook('PreToolUse','Read',Path(protocol['project_cwd'])/'undeclared-terminal-input.txt',ident='terminal-denied')
if Path(order['cwd']).name=='cto-final-report' and CASE=='terminal-tool-failure':
    for i in range(3):hook('PostToolUseFailure','Read',order['runtime_inputs']['readable_inputs'][0]['path'],ident='terminal-failure-'+str(i),error='SYNTHETIC terminal Read failure')
for index,row in enumerate(order['runtime_inputs']['readable_inputs']):
    if (CASE=='missing-receipt' and Path(order['cwd']).name=='cto-evaluate' or CASE=='inspection-missing-read' and Path(order['cwd']).name.startswith('cto-evaluate-answer-')) and row['path'].endswith('.validation/receipt.json'):continue
    read(row['path'],index)
def inspection(context,accept=True):
    sources=sorted(context['sources'])
    value={'version':1,'scope':context['scope'],'context_sha256':context['context_sha256'],'conclusion':'accept' if accept else 'rework',
           'checks':[{'requirement':r['id'],'sources':sources,'observation':'Test-author synthetic inspection of current provided sources; source version '+context['context_sha256'],'passed':accept} for r in context['requirements']],
           'findings':[] if accept else [{'id':'fixture-rework','requirement':context['requirements'][0]['id'],'sources':sources,'observation':'Test-author requested rework fixture','requested_change':'Revise the implementation under the same owned target'}]}
    value['root_room' if context['scope']=='goal' else 'handoff_id']=context.get('root_room') if context['scope']=='goal' else context['handoff_id'];return value
if not protocol:
    rework=order['execution']['hierarchy']['rework_depth']>0
    code=SCENARIO['bad_code'] if CASE=='oracle-error' or CASE.startswith('rework-') and not rework else SCENARIO['code']
    target=Path(order['cwd'])/('other.py' if CASE=='rework-outside' and rework else 'summarize.py');write(target,code);artifacts=['summarize.py']
else:
    turn=Path(order['cwd']).name;logical=turn.split('-answer-')[0];context=protocol['context'];action=None;arguments={}
    if CASE=='planning-question' and protocol['role']=='planning':action='escalate'
    elif CASE in ('inspection-question','inspection-missing-read') and turn=='cto-evaluate':action='escalate'
    elif CASE=='report-question' and turn=='cto-final-report':action='escalate'
    elif protocol['role']=='planning':
        action='prepare';sid=protocol['user_request']['request_id'];cwd=protocol['project_cwd']
        goal={'request_id':sid,'cwd':cwd,'description':'Synthetic D1 development fixture','acceptance_criteria':['A working summarize function'],'validation':['Independent host oracle'],
              'teams':[{'id':'dev','description':'Implement summarize.py','acceptance_criteria':['Function is implemented'],'validation':['Read the current implementation'],'covers_goal':[1],'capabilities':['python'],'depends_on':[],'scope':'Own summarize.py only','owned_files':['summarize.py']}],
              'interfaces':[],'integration_checks':[{'criterion':1,'team':'dev','path':'summarize.py','contains':'def summarize'}]}
        arguments={'goal':goal}
    elif turn=='lead-allocation':
        action='allocation-review';a=context['allocation'];arguments={'receipt':{'version':a['version'],'allocation_sha256':a['sha256'],'outcome':'accept','checks':[{'team':name,'team_sha256':digest(team),'scope':'Test-author inspected explicit scope','ownership':'Test-author inspected summarize.py ownership','interfaces':'Test-author inspected no cross-team interface','dependencies':'Test-author inspected no dependencies'} for name,team in a['snapshot']['teams'].items()],'conflicts':[]}}
    elif turn=='lead-delegate':
        action='delegate';arguments={'tasks':[{'id':'implement','description':'Implement the summarize function in summarize.py','acceptance_criteria':['Function is implemented'],'validation':['Read the implementation'],'covers_team':[1],'covers_validation':[1],'capabilities':['python'],'evidence_checks':[{'path':'summarize.py','contains':'def summarize','criterion':1,'validation':1}]}]}
    elif turn.startswith('lead-rework-delegate-'):
        action='delegate';source=next(iter(context['children']));cycle=turn.rsplit('-',1)[1]
        arguments={'tasks':[{'id':'fix'+cycle,'description':'Correct the rejected summarize implementation','acceptance_criteria':['Function is implemented'],'validation':['Read the corrected implementation'],'covers_team':[1],'covers_validation':[1],'capabilities':['python'],'rework_of':source,'evidence_checks':[{'path':'summarize.py','contains':'def summarize','criterion':1,'validation':1,'must_address':1}]}]}
    elif turn=='lead-execute' or turn.startswith('lead-rework-execute-'):action='execute';arguments={'handoff':next(iter(context['children']))}
    elif turn=='lead-review' or turn.startswith('lead-rework-review-'):
        action='review';hid=next(iter(protocol['member_inspection_contexts']));accept=CASE not in ('rework','rework-repeat') and (not CASE.startswith('rework-') or turn.startswith('lead-rework-review-'));arguments={'handoff':hid,'accept':accept,'inspection':inspection(protocol['member_inspection_contexts'][hid],accept)}
    elif turn=='lead-submit':action='submit';arguments={'inspection':inspection(protocol['team_inspection_context'])}
    elif logical=='cto-evaluate':action='evaluate';arguments={'inspection':inspection(protocol['goal_inspection_context'])}
    elif logical=='cto-final-report':
        action='report'
        if CASE=='terminal-rejected':arguments={'unexpected':'Test-author safely rejected presentation'}
    else:raise RuntimeError('Unsupported test-author turn: '+turn)
    decision={'attempt_id':attempt,'action':action,'arguments':arguments,'note':'Test-author synthetic judgment, not model quality'}
    write(Path(order['cwd'])/'decision.json',json.dumps(decision));artifacts=['decision.json']
worker={'attempt_id':attempt,'status':'success','summary':'Synthetic external endpoint, no model','artifacts':artifacts,'tests':[],'risks':[]}
print(json.dumps({'type':'result','is_error':False,'total_cost_usd':0,'structured_output':worker}))
if CASE=='stderr-error':sys.stderr.write('synthetic provider stderr failure\n')
