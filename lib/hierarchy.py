"""Scoped CTO -> team lead -> member control over existing rooms/handoffs.

Agents own judgment and proposals; this module owns contracts, authority, budgets,
current evidence and public work events. No private reasoning is collected.
"""
import copy
from contextvars import ContextVar
from functools import wraps
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from types import SimpleNamespace as Args

import yaml

from . import storage
from .validators import validate_slug
from .cto import _texts
from .cto_runtime import validate_checks, artifact_path, adapter_from_config
from . import handoffs as core


_CONTROL = ContextVar('karajan_hierarchy_control', default=False)

def controlled(fn):
    @wraps(fn)
    def wrapped(*a, **kw):
        token = _CONTROL.set(True)
        try:
            return fn(*a, **kw)
        finally:
            _CONTROL.reset(token)
    return wrapped

def require_control(state):
    execution = state.get('execution')
    if isinstance(execution, dict) and execution.get('hierarchy') and not _CONTROL.get():
        raise ValueError('Hierarchical assignment requires scoped org commands; direct lifecycle bypass blocked')

def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _read(hid):
    validate_slug(hid, 'handoff_id')
    return storage.read_state(storage.handoff_path(hid))


def _root(rid):
    validate_slug(rid, 'root_room')
    state = storage.read_state(storage.room_state_path(rid))
    org = state.get('context', {}).get('organization')
    if not isinstance(org, dict):
        raise ValueError('Not a hierarchical goal room')
    return state, org


def _save(rid, state):
    storage.write_state(storage.room_state_path(rid), state)


def _note(note):
    if not isinstance(note, str) or not note.strip() or len(note) > 1000:
        raise ValueError('A short public decision reason (1..1000 characters) is required')
    return note


def _actor(org, peer, role=None):
    item = next((a for a in org['policy']['actors'] if a['peer'] == peer), None)
    if not item or role and role not in item['roles']:
        raise ValueError('Actor lacks the required scoped role')
    reg = storage.read_state(storage.PEER_REGISTRY_PATH).get('peers') or []
    current = next((p for p in reg if p.get('id') == peer), None)
    if not current:
        raise ValueError('Actor is not registered')
    return item, current


def _pick(org, role, capabilities, exclude=()):
    for actor in org['policy']['actors']:
        item, peer = _actor(org, actor['peer'])
        if role in item['roles'] and item['peer'] not in exclude and set(capabilities) <= set(item['capabilities']):
            tier = 'small' if role == 'member' else 'judgment'
            if item['tier'] != tier or not item['available'] or peer.get('status') != 'available':
                continue
            if item['remaining_minutes'] < org['policy']['limits']['max_minutes']:
                continue
            if role == 'lead' and 'team-lead' not in peer.get('capabilities', []):
                continue
            return item['peer']
    raise ValueError(f'No available {role} with required capabilities/tier/time allowance')


def _event(rid, root, kind, actor, note, *, team=None, handoff=None, refs=None):
    org = root['context']['organization']
    event = {'id': f"{rid}-e{len(org['events']) + 1}", 'at': storage.now_iso(),
             'kind': kind, 'actor': actor, 'root_room': rid,
             'team_room': org['teams'][team]['room'] if team else None,
             'handoff': handoff, 'reason': _note(note), 'references': refs or []}
    org['events'].append(event)
    _save(rid, root)
    # Identical event IDs in both logs give a public cross-room trajectory.
    for room in [rid] + ([event['team_room']] if team else []):
        storage.append_log(storage.room_log_path(room), '\n## ' + event['at'] + ' — ' + actor + '\n```json\n' +
                           json.dumps(event, ensure_ascii=False, sort_keys=True) + '\n```\n')
        if room != rid:
            state = storage.read_state(storage.room_state_path(room))
            state.setdefault('context', {}).setdefault('event_ids', []).append(event['id'])
            storage.write_state(storage.room_state_path(room), state)
    return event


def _contract(spec):
    if not isinstance(spec, dict) or not isinstance(spec.get('description'), str) or not spec['description'].strip():
        raise ValueError('Concrete task description is required')
    return {'description': spec['description'],
            **{key: _texts(spec.get(key, []), key, key in ('acceptance_criteria', 'validation'))
               for key in ('acceptance_criteria', 'validation', 'constraints', 'non_goals', 'invariants')},
            'scope': spec.get('scope', ''), 'failure_examples': [], 'report_back': 'Return artifacts, tests, risks and criterion evidence.'}


def _indices(items, maximum, name):
    if not isinstance(items, list) or not items or any(type(i) is not int or not 1 <= i <= maximum for i in items):
        raise ValueError(f'{name} requires valid 1-based criterion indexes')
    return set(items)


def _new_handoff(hid, room, to, task, policy):
    validate_slug(hid, 'generated handoff')
    if os.path.lexists(storage.handoff_path(hid)):
        raise ValueError('Handoff ID already exists')
    storage.write_state(storage.handoff_path(hid), {
        'handoff': {'id': hid, 'room_id': room, 'from': 'orchestrator', 'to': to,
                    'status': 'open', 'priority': 'medium', 'kind': 'implementation'},
        'task': task, 'execution': policy,
        'timestamps': {'created_at': storage.now_iso(), 'claimed_at': None, 'completed_at': None}})


def _room(rid, goal, cwd):
    from .pipeline import _step_create_room, _step_set_room_memory
    _step_create_room(rid, goal, cwd)
    _step_set_room_memory(rid, goal, cwd)


@controlled
def prepare_goal(request, policy, by):
    with storage.transaction():
        if not isinstance(request, dict) or not isinstance(policy, dict):
            raise ValueError('Goal and policy must be mappings')
        key = request.get('request_id'); validate_slug(key, 'request_id')
        rid = 'goal-' + key; validate_slug(rid, 'root_room')
        task = _contract(request)
        cwd = request.get('cwd'); artifact_path(cwd, '.cwd-check')
        actors = policy.get('actors'); limits = policy.get('limits')
        if not isinstance(actors, list) or not actors or not isinstance(limits, dict):
            raise ValueError('Actors and bounded root limits are required')
        for k in ('max_dispatches', 'max_minutes', 'max_member_reworks', 'max_team_reworks'):
            if type(limits.get(k)) is not int or limits[k] < (0 if 'reworks' in k else 1):
                raise ValueError('Invalid bounded organization limit: ' + k)
        peers = set()
        for a in actors:
            if not isinstance(a, dict):raise ValueError('Actor must be a mapping')
            validate_slug(a.get('peer'), 'actor peer')
            if a['peer'] in peers:raise ValueError('Duplicate actor')
            peers.add(a['peer'])
            if not isinstance(a.get('roles'), list) or not a['roles'] or set(a['roles']) - {'cto','lead','member'}:
                raise ValueError('Invalid actor roles')
            _texts(a.get('capabilities'), 'actor capabilities')
            if a.get('tier') not in ('judgment','small') or type(a.get('available')) is not bool or type(a.get('remaining_minutes')) is not int:
                raise ValueError('Explicit tier/availability/time required')
        org = {'status': 'active', 'owner': by, 'task': task, 'policy': copy.deepcopy(policy),
               'prepared_at': storage.now_iso(), 'dispatches': 0, 'events': [], 'teams': {},
               'integration_checks': request.get('integration_checks', [])}
        actor, peer = _actor(org, by, 'cto')
        if actor['tier'] != 'judgment' or peer.get('type') != 'reviewer':
            raise ValueError('CTO must have judgment tier and official reviewer authority')
        specs = request.get('teams')
        if not isinstance(specs, list) or not specs:raise ValueError('CTO must propose appropriate team contracts')
        covered = set()
        for spec in specs:
            tid = spec.get('id'); validate_slug(tid, 'team id')
            if tid in org['teams']:raise ValueError('Duplicate team id')
            contract = _contract(spec)
            for key in ('constraints','non_goals','invariants'):
                contract[key]=list(dict.fromkeys(task[key]+contract[key]))
            covered |= _indices(spec.get('covers_goal'), len(task['acceptance_criteria']), 'covers_goal')
            lead = _pick(org, 'lead', _texts(spec.get('capabilities', []), 'team capabilities'), (by,))
            tr = rid + '-' + tid; hid = tr + '-lead'; validate_slug(tr, 'team room');validate_slug(hid, 'team handoff')
            org['teams'][tid] = {'room': tr, 'handoff': hid, 'lead': lead, 'task': contract,
                'covers_goal': spec['covers_goal'], 'depends_on': spec.get('depends_on', []),
                'children': [], 'revision': 0, 'dispatches': 0, 'reworks': 0,
                'max_dispatches': spec.get('max_dispatches', limits['max_dispatches'])}
        if covered != set(range(1,len(task['acceptance_criteria'])+1)):raise ValueError('Goal criterion coverage is incomplete')
        _validate_dependencies(org)
        _validate_integration(org)
        fingerprint = digest({'request': request, 'policy': policy, 'by': by})
        if os.path.isfile(storage.room_state_path(rid)):
            old, previous = _root(rid)
            if previous.get('request_sha256') != fingerprint:raise ValueError('Goal request ID changed')
            return {'status': 'existing', 'room': rid, 'teams': previous['teams']}
        org['request_sha256'] = fingerprint
        _room(rid, task['description'], cwd)
        root = storage.read_state(storage.room_state_path(rid));root['context']['organization'] = org
        for tid, team in org['teams'].items():
            _room(team['room'], team['task']['description'], cwd)
            ts = storage.read_state(storage.room_state_path(team['room']))
            ts['context']['parent_room'] = rid; ts['context']['team_id'] = tid
            storage.write_state(storage.room_state_path(team['room']), ts)
            _new_handoff(team['handoff'], team['room'], team['lead'], team['task'],
                {'mode':'delegate_required','child_handoffs':[], 'hierarchy':{'root':rid,'team':tid,'scope':'team'}})
        _save(rid, root)
        _event(rid, root, 'goal_planned', by, 'CTO linked team responsibilities and goal criteria', refs=list(org['teams']))
        for tid, team in org['teams'].items():
            _event(rid, root, 'team_assigned', by, 'Team lead owns delegation and internal evaluation', team=tid, handoff=team['handoff'])
        return {'status':'prepared','room':rid,'teams':org['teams']}


def _validate_dependencies(org):
    graph = {k:t['depends_on'] for k,t in org['teams'].items()}
    for tid, deps in graph.items():
        if not isinstance(deps,list) or any(d not in graph or d==tid for d in deps):raise ValueError('Invalid team dependency')
        if type(org['teams'][tid]['max_dispatches']) is not int or org['teams'][tid]['max_dispatches']<1:raise ValueError('Invalid team budget')
    def visit(node, path):
        if node in path:raise ValueError('Cyclic team dependency')
        for d in graph[node]:visit(d,path|{node})
    for node in graph:visit(node,set())


def _validate_integration(org):
    covered = set()
    if not isinstance(org['integration_checks'],list) or not org['integration_checks']:raise ValueError('Integration checks are required')
    for c in org['integration_checks']:
        if not isinstance(c,dict) or set(c)-{'criterion','team','path','contains','sha256','equals'}:raise ValueError('Invalid integration check')
        if c.get('team') not in org['teams']:raise ValueError('Unknown integration team')
        artifact_path(os.getcwd(), c.get('path'))
        covered |= _indices([c.get('criterion')],len(org['task']['acceptance_criteria']),'integration criterion')
        if 'contains' in c and (not isinstance(c['contains'],str) or not c['contains']):raise ValueError('Invalid contains assertion')
        if 'sha256' in c and (not isinstance(c['sha256'],str) or len(c['sha256'])!=64 or any(x not in '0123456789abcdef' for x in c['sha256'])):raise ValueError('Invalid hash assertion')
        if 'equals' in c:
            other = c['equals']
            if not isinstance(other,dict) or set(other)!={'team','path'} or other['team'] not in org['teams']:raise ValueError('Invalid cross-team comparison')
            artifact_path(os.getcwd(), other['path'])
        elif not any(k in c for k in ('contains','sha256')):raise ValueError('Integration check must assert content/hash/cross-team equality')
    if covered != set(range(1,len(org['task']['acceptance_criteria'])+1)):raise ValueError('Every goal criterion requires an integration check')


def _active(state):
    h = state['execution']['hierarchy'];root, org = _root(h['root']);team = org['teams'][h['team']]
    if state['handoff']['id'] != team['handoff'] and state['handoff']['id'] not in team['children']:
        raise ValueError('Historical assignment is not active; resume its successor')
    return h,root,org,team


def _lead(org, team, by):
    _actor(org,by,'lead')
    if by != team['lead']:raise ValueError('Only this team lead may perform the operation')


@controlled
def delegate(rid, tid, by, specs):
    with storage.transaction():
        root,org = _root(rid);team=org['teams'][tid];_lead(org,team,by)
        if org['status']!='active':raise ValueError('Goal is accepted or paused for a decision')
        parent=_read(team['handoff'])
        if parent['handoff']['status']!='open':raise ValueError('Team is submitted; CTO must request team rework first')
        if not isinstance(specs,list) or not specs:raise ValueError('Team lead must supply concrete member contracts')
        planned=[];owns=set()
        for spec in specs:
            cid=spec.get('id');validate_slug(cid,'member task id');hid=team['handoff']+'-'+cid;validate_slug(hid,'member handoff')
            task=_contract(spec)
            task['constraints']=list(dict.fromkeys(parent['task']['constraints']+task['constraints']))
            task['non_goals']=list(dict.fromkeys(parent['task']['non_goals']+task['non_goals']))
            task['constraints'] += ['Team rework: '+item for item in parent.get('rework',{}).get('must_address',[])]
            task['invariants']=list(dict.fromkeys(parent['task']['invariants']+task['invariants']))
            _indices(spec.get('covers_team'),len(parent['task']['acceptance_criteria']),'covers_team')
            _indices(spec.get('covers_validation'),len(parent['task']['validation']),'covers_validation')
            checks=validate_checks(spec.get('evidence_checks'),task['acceptance_criteria'],task['validation'])
            paths={c['path'] for c in checks}
            if owns & paths:raise ValueError('Overlapping member file ownership')
            owns |= paths
            member=_pick(org,'member',spec.get('capabilities',[]),(org['owner'],by))
            marker={'root':rid,'team':tid,'scope':'member','parent':team['handoff'],
                    'covers_team':spec['covers_team'],'covers_validation':spec['covers_validation'],
                    'owned_files':sorted(paths),'rework_depth':0,'request_sha256':digest(spec)}
            source=spec.get('rework_of')
            if os.path.isfile(storage.handoff_path(hid)):
                existing=_read(hid)
                if existing['execution']['hierarchy'].get('request_sha256')!=digest(spec):raise ValueError('Member request ID changed')
                if hid not in team['children']:raise ValueError('Historical member request; resume active successor')
                planned.append((hid,None,source));continue
            if source:
                old=_read(source);_active(old)
                if source not in team['children'] or old.get('internal_review',{}).get('outcome')!='rework':raise ValueError('Member rework requires lead refusal')
                if old.get('rework_children'):raise ValueError('Resume existing rework child')
                marker['rework_depth']=old['execution']['hierarchy']['rework_depth']+1
                if marker['rework_depth']>org['policy']['limits']['max_member_reworks']:raise ValueError('Member rework limit exhausted; escalate to CTO')
            for other_team in org['teams'].values():
                for other_id in other_team['children']:
                    if other_id==source:continue
                    other=_read(other_id)
                    if paths & set(other['execution']['hierarchy']['owned_files']):raise ValueError('File already owned by an active member')
            policy={'mode':'direct','hierarchy':marker,'cto':{'reviewer':by,'designer':None,
                'limits':{'max_dispatches':1,'max_reworks':org['policy']['limits']['max_member_reworks'],'max_minutes':org['policy']['limits']['max_minutes']},
                'prepared_at':org['prepared_at'],'dispatches':0,'rework_depth':marker['rework_depth'],'evidence_checks':checks}}
            planned.append((hid,(member,task,policy),source))
        for hid, data, source in planned:
            if data is None:continue
            member,task,policy=data
            _new_handoff(hid,team['room'],member,task,policy)
            if source:
                child=_read(hid);old=_read(source)
                child['rework']={'source_handoff':source,'must_address':[old['internal_review']['reason']]}
                child['execution']['cto']['evidence_checks'][0]['must_address']=1
                storage.write_state(storage.handoff_path(hid),child)
            if source:
                old=_read(source);old['rework_children']=[hid];storage.write_state(storage.handoff_path(source),old)
                team['children'].remove(source)
            team['children'].append(hid)
            _event(rid,root,'member_rework_assigned' if source else 'member_assigned',by,task['description'],team=tid,handoff=hid,refs=[source] if source else [team['handoff']])
        _save(rid,root)
        return {'children':[h for h,_,_ in planned]}


def reserve_member(state, actor):
    h,root,org,team=_active(state)
    if h['scope']!='member':raise ValueError('A team lead assignment cannot execute as a direct worker')
    if actor not in (team['lead'],state['handoff']['to']):raise ValueError('Unauthorized member execution')
    _actor(org,actor)
    if org['status']!='active' or _read(team['handoff'])['handoff']['status']!='open':raise ValueError('Team is not open for member execution')
    h['dependencies']={dep:digest(_team_proof(org['teams'][dep],org)) for dep in team['depends_on']}
    item,peer=_actor(org,state['handoff']['to'],'member')
    if not item['available'] or peer.get('status')!='available':raise ValueError('Member is unavailable')
    _budget(org,team)
    org['dispatches']+=1;team['dispatches']+=1
    _event(h['root'],root,'member_started',actor,'Execution reserved under team and root budgets',team=h['team'],handoff=state['handoff']['id'])
    return copy.deepcopy(item)


def _budget(org,team):
    elapsed=(datetime.now(timezone.utc)-datetime.fromisoformat(org['prepared_at'])).total_seconds()/60
    if elapsed>=org['policy']['limits']['max_minutes']:raise ValueError('Root deadline expired; user decision required')
    if org['dispatches']>=org['policy']['limits']['max_dispatches']:raise ValueError('Root dispatch budget exhausted')
    if team['dispatches']>=team['max_dispatches']:raise ValueError('Team dispatch budget exhausted')


def observe_member(state):
    h,root,org,team=_active(state);rt=state['execution']['cto']['runtime']
    result=rt.get('result') or {}
    refs=[rt['attempt_id']]+[p for p in result.get('artifacts',[]) if isinstance(p,str) and not os.path.isabs(p) and '..' not in p.split('/')]
    _event(h['root'],root,'member_result' if rt['state']=='returned' else 'member_failed',state['handoff']['to'],
           'Adapter outcome recorded; internal team acceptance is still pending',team=h['team'],handoff=state['handoff']['id'],refs=refs)


@controlled
def execute_member(hid, by, adapter=None, allow_live=False):
    from .cto_runtime import execute
    state=_read(hid);h,root,org,team=_active(state)
    if by not in (team['lead'],state['handoff']['to']):raise ValueError('Unauthorized execution')
    item,_=_actor(org,state['handoff']['to'],'member')
    selected=adapter if adapter is not None else adapter_from_config(item.get('adapter'),allow_live=allow_live)
    return execute(hid,selected,actor=by)


def _member_proof(state):
    from .cto_runtime import _inspect
    h,root,org,team=_active(state)
    expected={dep:digest(_team_proof(org['teams'][dep],org)) for dep in team['depends_on']}
    if h.get('dependencies',{}) != expected:raise ValueError('Dependency evidence changed; rework dependent member')
    if state.get('internal_review',{}).get('outcome')!='accepted':raise ValueError('Member lacks internal team acceptance')
    room=storage.read_state(storage.room_state_path(state['handoff']['room_id']))
    actual=_inspect(state,room)
    if actual!=state['internal_review']['proof']:raise ValueError('Member artifact/contract changed after acceptance')
    return actual


@controlled
def review_member(hid, by, accept, note):
    from .cto_runtime import _inspect
    with storage.transaction():
        state=_read(hid);h,root,org,team=_active(state);_lead(org,team,by);_note(note)
        if accept and org['status']!='active':raise ValueError('Goal paused or accepted; member acceptance blocked')
        if h['scope']!='member' or by==state['handoff']['to']:raise ValueError('Member cannot evaluate own work')
        rt=state['execution']['cto'].get('runtime')
        if not rt or rt['state']=='started':raise ValueError('No terminal worker observation; inspect uncertain execution')
        previous=state.get('internal_review')
        if previous:
            if previous['outcome']!=('accepted' if accept else 'rework') or previous['reason']!=note:raise ValueError('Decision already recorded; use a successor contract')
            if accept:_member_proof(state)
            return previous
        proof=None
        if accept:
            room=storage.read_state(storage.room_state_path(state['handoff']['room_id']));proof=_inspect(state,room)
            covers={'task_criterion_covers':[],'validation_covers':[],'must_address_covers':[]}
            for r in proof['records']:
                text=f"{r['path']} sha256={r['actual_sha256']}; public assertion passed"
                for k,a in [('criterion','task_criterion_covers'),('validation','validation_covers'),('must_address','must_address_covers')]:
                    if r.get(k):covers[a].append(f"{r[k]}:{text}")
            core.cmd_handoff_complete(Args(handoff_id=hid,by=state['handoff']['to'],summary='Team lead checked returned artifacts',
                files=rt['result']['artifacts'],verifications=['Independent team artifact assertions passed'],risks=rt['result'].get('risks') or [],**covers))
            state=_read(hid)
        decision={'outcome':'accepted' if accept else 'rework','by':by,'reason':note,'at':storage.now_iso(),'proof':proof}
        state['internal_review']=decision;storage.write_state(storage.handoff_path(hid),state)
        _event(h['root'],root,'member_accepted' if accept else 'member_rejected',by,note,team=h['team'],handoff=hid,
               refs=[r['path'] for r in proof['records']] if proof else [])
        return decision


def _team_proof(team, org):
    parent=_read(team['handoff'])
    if parent['handoff']['status']!='completed' or not parent.get('team_submission'):raise ValueError('Dependency/team has not submitted accepted member results')
    room=storage.read_state(storage.room_state_path(parent['handoff']['room_id']))
    snapshot=core._contract_snapshot(parent,room)
    if parent.get('resolution',{}).get('contract_snapshot')!=snapshot or parent['resolution'].get('contract_sha256')!=core._contract_digest(snapshot):
        raise ValueError('Team contract changed after submission')
    proofs={hid:_member_proof(_read(hid)) for hid in team['children']}
    if digest(proofs)!=parent['team_submission']['children_sha256']:raise ValueError('Team evidence changed since submission')
    # Child ledger must reference exactly the real, currently accepted assignments.
    ledger=parent['execution'].get('child_handoffs') or []
    if {c['id'] for c in ledger}!=set(team['children']):raise ValueError('Child ledger does not match actual assignments')
    return proofs


@controlled
def submit_team(rid, tid, by, note):
    with storage.transaction():
        root,org=_root(rid);team=org['teams'][tid];_lead(org,team,by);_note(note)
        if org['status']!='active':raise ValueError('Goal paused or accepted; submission blocked')
        parent=_read(team['handoff'])
        if parent['handoff']['status']=='completed':return {'status':'existing','proof':_team_proof(team,org)}
        if not team['children']:raise ValueError('Team cannot submit without member delegation')
        proofs={};criteria=set();validations=set()
        for hid in team['children']:
            child=_read(hid);proofs[hid]=_member_proof(child)
            criteria.update(child['execution']['hierarchy']['covers_team']);validations.update(child['execution']['hierarchy']['covers_validation'])
        if criteria!=set(range(1,len(parent['task']['acceptance_criteria'])+1)) or validations!=set(range(1,len(parent['task']['validation'])+1)):
            raise ValueError('Member evidence does not cover the full team contract')
        parent['execution']['child_handoffs']=[];storage.write_state(storage.handoff_path(team['handoff']),parent)
        for hid,proof in proofs.items():
            child=_read(hid)
            core.cmd_handoff_add_subtask(Args(handoff_id=team['handoff'],id=hid,model_target='configured-small-tier',
                owned_files=child['execution']['hierarchy']['owned_files'],status='completed',evidence=digest(proof),parent_criterion='linked indexed criteria'))
        core.cmd_handoff_claim(Args(handoff_id=team['handoff'],by=by))
        text='Actual accepted child contracts: '+','.join(proofs)
        core.cmd_handoff_complete(Args(handoff_id=team['handoff'],by=by,summary=note,
            files=sorted({r['path'] for p in proofs.values() for r in p['records']}),verifications=['Member proofs refreshed'],risks=[],
            task_criterion_covers=[f'{i}:{text}' for i in sorted(criteria)],validation_covers=[f'{i}:{text}' for i in sorted(validations)],
            must_address_covers=[f'{i+1}:{text}; team revision={team["revision"]}' for i in range(len(parent.get('rework',{}).get('must_address',[])))]))
        parent=_read(team['handoff']);parent['team_submission']={'by':by,'children_sha256':digest(proofs),'reason':note}
        storage.write_state(storage.handoff_path(team['handoff']),parent)
        _event(rid,root,'team_submitted',by,note,team=tid,handoff=team['handoff'],refs=list(proofs))
        return {'status':'submitted','handoff':team['handoff']}


def _integration(root,org):
    proofs={tid:_team_proof(t,org) for tid,t in org['teams'].items()};records=[]
    def read(tid,path):
        known={r['path'] for p in proofs[tid].values() for r in p['records']}
        if path not in known:raise ValueError('Integration artifact is not in accepted team evidence')
        return artifact_path(root['context']['execution_cwd'],path).read_bytes()
    for c in org['integration_checks']:
        data=read(c['team'],c['path']);ok=True
        if 'contains' in c:ok &= c['contains'].encode() in data
        if 'sha256' in c:ok &= hashlib.sha256(data).hexdigest()==c['sha256']
        other=None
        if 'equals' in c:
            other=read(c['equals']['team'],c['equals']['path']);ok &= data==other
        records.append({**c,'passed':bool(ok),'actual_sha256':hashlib.sha256(data).hexdigest(),
                        'other_sha256':hashlib.sha256(other).hexdigest() if other is not None else None})
    return {'teams_sha256':digest(proofs),'records':records,'passed':all(r['passed'] for r in records)}


@controlled
def evaluate_goal(rid,by,note,rework_team=None):
    with storage.transaction():
        root,org=_root(rid);_actor(org,by,'cto');_note(note)
        if by!=org['owner']:raise ValueError('Only the assigned CTO can evaluate this goal')
        if org['status'] not in ('active','accepted'):raise ValueError('Goal paused for decision; acceptance blocked')
        try:
            evidence=_integration(root,org)
        except (ValueError,OSError) as exc:
            if rework_team is None:raise
            evidence={'passed':False,'error':str(exc),'records':[],'teams_sha256':None}
        if rework_team is not None:
            if rework_team not in org['teams']:raise ValueError('Unknown rework team')
            team=org['teams'][rework_team];parent=_read(team['handoff'])
            if parent.get('review',{}).get('outcome')=='approved':raise ValueError('Approved team is immutable; plan a new goal revision')
            if parent.get('review',{}).get('outcome')=='changes_requested':return {'status':'existing','integration':org.get('integration')}
            core.cmd_handoff_request_changes(Args(handoff_id=team['handoff'],by=by,note=note,must_address=[note]))
            org['integration']={'outcome':'rework','by':by,'reason':note,'evidence':evidence,'team':rework_team}
            _event(rid,root,'integration_rejected',by,note,team=rework_team,handoff=team['handoff'],refs=[r['path'] for r in evidence['records']])
            return {'status':'rework','integration':org['integration']}
        if not evidence['passed']:
            _event(rid,root,'integration_failed',by,note,refs=[r['path'] for r in evidence['records'] if not r['passed']])
            return {'status':'integration_failed','evidence':evidence}
        if org['status']=='accepted':return {'status':'existing','integration':org['integration']}
        org['integration']={'outcome':'accepted','by':by,'reason':note,'evidence':evidence};_save(rid,root)
        for tid,team in org['teams'].items():
            parent=_read(team['handoff'])
            # Existing independent adversarial artifact gate is preserved.
            fm={'handoff_id':team['handoff'],'reviewer':by,'verdict':'ship-as-is','findings_count':0,
                'review_target_completed_at':parent['timestamps']['completed_at'],
                'review_target_evidence_revision':parent['resolution'].get('evidence_revision',0)}
            core._write_adversarial_review_atomic(team['handoff'],storage.now_iso(),
                '---\n'+yaml.safe_dump(fm)+'---\n\nPublic decision: '+note+'\nEvidence sha256: '+digest(evidence)+'\n')
            core.cmd_handoff_approve(Args(handoff_id=team['handoff'],by=by,note=note))
        org['status']='accepted';_event(rid,root,'goal_accepted',by,note,refs=[t['handoff'] for t in org['teams'].values()])
        return {'status':'accepted','integration':org['integration']}


def require_team_approval(state, by):
    marker=state.get('execution',{}).get('hierarchy')
    if not marker:return
    if marker['scope']!='team':raise ValueError('Members receive internal acceptance, not official approval')
    h,root,org,team=_active(state)
    if by!=org['owner'] or org.get('integration',{}).get('outcome')!='accepted':raise ValueError('CTO integration evaluation required before formal team approval')
    actual=_integration(root,org)
    if not actual['passed'] or actual!=org['integration']['evidence']:raise ValueError('Stale integration evidence')


@controlled
def rework_team(rid,tid,by):
    with storage.transaction():
        root,org=_root(rid);team=org['teams'][tid];_actor(org,by,'cto')
        if by!=org['owner']:raise ValueError('Only assigned CTO may rework a team')
        source=_read(team['handoff'])
        if source.get('review',{}).get('outcome')!='changes_requested':
            if source.get('rework') and source['handoff']['status']=='open':return {'status':'existing','handoff':team['handoff']}
            raise ValueError('CTO refusal required before team rework')
        if source.get('rework_children'):return {'status':'existing','handoff':source['rework_children'][0]}
        if team['reworks']>=org['policy']['limits']['max_team_reworks']:raise ValueError('Team rework budget exhausted; user decision required')
        core.cmd_handoff_rework(Args(handoff_id=team['handoff'],by=by,to=team['lead']))
        new=_read(team['handoff'])['rework_children'][0]
        team['handoff']=new;team['children']=[];team['revision']+=1;team['reworks']+=1
        org.pop('integration',None)
        _event(rid,root,'team_rework_assigned',by,source['review']['note'],team=tid,handoff=new,refs=[source['handoff']['id']])
        return {'status':'rework_created','handoff':new}


def brief_team(rid,tid,by):
    root,org=_root(rid);team=org['teams'][tid];_lead(org,team,by)
    return {'root_room':rid,'team_room':team['room'],'handoff':team['handoff'],
            'lead_profile':copy.deepcopy(_actor(org,by,'lead')[0]),
            'goal':org['task'],'contract':_read(team['handoff'])['task'],
            'team_rework':_read(team['handoff']).get('rework'),
            'members':[copy.deepcopy(a) for a in org['policy']['actors'] if 'member' in a['roles']],
            'depends_on':team['depends_on'],'children':team['children'],
            'remaining_root_dispatches':org['policy']['limits']['max_dispatches']-org['dispatches'],
            'remaining_team_dispatches':team['max_dispatches']-team['dispatches'],
            'instructions':['Propose concrete child contracts and indexed criterion coverage.',
                'Delegate using org delegate; execution uses org execute under shared limits.',
                'Evaluate actual artifacts using org review; reject with a concrete public reason.',
                'Submit only accepted current member proofs; escalate uncertainty to CTO.']}


@controlled
def escalate(rid, by, note, tid=None):
    """Persist a public stop; no implicit budget increase or worker retry."""
    with storage.transaction():
        root,org=_root(rid);_note(note)
        if tid is not None:
            team=org['teams'][tid];_lead(org,team,by)
            target='cto'
        else:
            _actor(org,by,'cto')
            if by!=org['owner']:raise ValueError('Only assigned CTO may ask for user decision')
            target='user'
        item={'by':by,'target':target,'team':tid,'reason':note}
        if item in org.get('decisions',[]):return {'status':'existing','decision':item}
        org.setdefault('decisions',[]).append(item)
        org['status']='needs_'+target
        _event(rid,root,'decision_required',by,note,team=tid,refs=[target])
        return {'status':org['status'],'decision':item}

@controlled
def resume_goal(rid,by,note):
    with storage.transaction():
        root,org=_root(rid);_actor(org,by,'cto');_note(note)
        if by!=org['owner']:raise ValueError('Only assigned CTO can resume')
        if org['status']=='active':return {'status':'existing'}
        if org['status']!='needs_cto':raise ValueError('User decision requires a new authorized goal; no automatic resume')
        _budget(org,{'dispatches':0,'max_dispatches':org['policy']['limits']['max_dispatches']})
        org['status']='active';_event(rid,root,'goal_resumed',by,note)
        return {'status':'active'}


def report_goal(rid):
    root,org=_root(rid);fresh=False;issues=[]
    try:
        evidence=_integration(root,org)
        fresh=evidence['passed'] and org.get('integration',{}).get('evidence')==evidence
    except (ValueError,OSError) as exc:issues.append(str(exc))
    members={}
    for tid,team in org['teams'].items():
        members[tid]={}
        for hid in team['children']:
            state=_read(hid);rt=state['execution']['cto'].get('runtime') or {};review=state.get('internal_review') or {}
            members[tid][hid]={'peer':state['handoff']['to'],'state':state['handoff']['status'],
                'attempt_id':rt.get('attempt_id'),'runtime_state':rt.get('state'),
                'internal_outcome':review.get('outcome'),'public_reason':review.get('reason'),
                'evidence':review.get('proof')}
    return {'room':rid,'goal':org['task']['description'],'status':org['status'],'accepted':org['status']=='accepted' and fresh,
            'evidence_current':fresh,'members':members,'integration':org.get('integration'),'teams':org['teams'],'dispatches':org['dispatches'],
            'limits':org['policy']['limits'],'decisions':org.get('decisions',[]),'events':org['events'],'issues':issues,'requirements':['KJ-%03d'%i for i in range(1,11)]}


def cmd_org(args):
    try:
        payload=None
        if getattr(args,'file',None):
            with open(args.file,encoding='utf-8') as stream:payload=yaml.safe_load(stream)
        action=args.org_command
        if action=='prepare':
            with open(args.policy,encoding='utf-8') as stream:policy=yaml.safe_load(stream)
            result=prepare_goal(payload,policy,args.by)
        elif action=='delegate':result=delegate(args.room,args.team,args.by,payload)
        elif action=='execute':result=execute_member(args.handoff,args.by,allow_live=args.allow_live)
        elif action=='review':result=review_member(args.handoff,args.by,args.accept,args.note)
        elif action=='submit':result=submit_team(args.room,args.team,args.by,args.note)
        elif action=='evaluate':result=evaluate_goal(args.room,args.by,args.note,args.rework_team)
        elif action=='rework-team':result=rework_team(args.room,args.team,args.by)
        elif action=='brief':result=brief_team(args.room,args.team,args.by)
        elif action=='escalate':result=escalate(args.room,args.by,args.note,args.team)
        elif action=='resume':result=resume_goal(args.room,args.by,args.note)
        elif action=='report':result=report_goal(args.room)
        else:raise ValueError('Unknown hierarchy action')
        print(yaml.safe_dump(result,sort_keys=False,allow_unicode=True))
        return 2 if result.get('status')=='integration_failed' or result.get('state')=='failed' else 0
    except (ValueError,OSError,KeyError,TypeError,yaml.YAMLError) as exc:
        print('Error: '+str(exc),file=sys.stderr);return 2
