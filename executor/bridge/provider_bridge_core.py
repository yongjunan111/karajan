from pathlib import Path
import json,os,sys,subprocess,hashlib,uuid,time,threading,fcntl,shlex,re

def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def save(p,value):
 with Path(p).open('w') as stream:
  stream.write(json.dumps(value,indent=2));stream.flush();os.fsync(stream.fileno())
def session_limit(cfg,reservations):
 cap=cfg.get('max_sessions',11);spent=cfg.get('prior_reserved_sessions',0)
 if type(cap) is not int or type(spent) is not int or cap<1 or spent<0 or cap+spent>40:raise PermissionError('Scenario cap/baseline invalid')
 if spent:
  refs=cfg['prior_admissions'];refs=[refs] if isinstance(refs,dict) else refs
  if not isinstance(refs,list) or not refs:raise PermissionError('Prior reservation proofs required')
  total=0;seen=set()
  for ref in refs:
   path=Path(ref['path']);resolved=path.resolve()
   if resolved in seen or resolved==Path(reservations).resolve() or sha(path)!=ref['sha256']:raise PermissionError('Prior reservation proof changed/double-counted')
   seen.add(resolved);total+=len([x for x in path.read_text().splitlines() if x])
  if total!=spent:raise PermissionError('Prior reservation total mismatch')
 return cap
def install(config_path):
 cfg=json.loads(Path(config_path).read_text());candidate=Path(cfg['candidate']);task=Path(cfg['task']);private=Path(cfg['oracle_private']);run=task.parent;capture=run/'private-provider-capture';capture.mkdir(exist_ok=True)
 sys.path.insert(0,str(candidate/'executor'/'runtime'))
 from runtime_profile import build
 from process_groups_frozen import GroupRegistry,birth
 from preserve_cleanup import PreservationObserver,create_root
 # No file deletion; state cleanup uses the unchanged approved archive observer.
 archive=run/'state-cleanup-preserved';archive.mkdir(exist_ok=True);state=run/'state'
 receipt=archive/('root-'+hashlib.sha256(str(state.resolve()).encode()).hexdigest()+'.json')
 if not receipt.exists():save(receipt,{'path':str(state.resolve()),'inode':state.stat().st_ino})
 PreservationObserver(archive,[state],[candidate]).install()
 raw=subprocess.Popen;ledger=run/'provider-ledger.jsonl';ledger.touch(exist_ok=True)
 def append(row,refs):
  row.update(candidate_sha256=cfg['candidate_sha256'],synthetic=bool(cfg.get('dry_run_binary')),raw_refs=[{'path':str(p),'sha256':sha(p)} for p in refs])
  with ledger.open('a') as f:fcntl.flock(f,fcntl.LOCK_EX);f.write(json.dumps(row)+'\n');f.flush();os.fsync(f.fileno())
 def prepare_files(call,order,attempt,tokens,kw,work_order_path):
  actor=order['peer'];model=cfg['models'][actor];protocol=order.get('host_protocol');role=protocol['role'] if protocol else 'member';cwd=Path(order['cwd']);target=cwd/'decision.json' if protocol else task/'summarize.py'
  from executor.bridge.stage_inputs import prepare_inputs
  outbound,stage=prepare_inputs(order,task,run,attempt)
  save(call/'outbound-work-order.json',outbound);save(call/'input-lifecycle.json',stage)
  sid=str(uuid.uuid4());native_session=Path(cfg.get('session_env_root', str(Path.home()/'.claude'/'session-env')))/sid
  binding={'actor':actor,'role':role,'attempt_id':attempt,'expected_session_id':sid,'model':model,'capture_root':str(call),'visible_roots':[str(task),stage['public_root']],'readable_files':stage['readable_files']+[str(target)],'readable_dirs':[str(task),str(cwd)],'private_roots':[str(private),str(run/'state'),str(capture),str(Path(__file__).parent)],'writable_files':[str(target)],'runtime_root':str(candidate/'executor'/'runtime')}
  bp=call/'hook-binding.json';save(bp,binding);hook=Path(__file__).parent/'provider_hook.py';handler={'type':'command','command':shlex.join([sys.executable,'-I','-B',str(hook),str(bp),sha(bp)]),'timeout':10}
  settings=call/'settings.json';save(settings,{'env':{'DISABLE_AUTOUPDATER':'1','DISABLE_UPDATES':'1'},'cleanupPeriodDays':999999,'fastMode':False,'hooks':{e:[{'hooks':[handler]}] for e in ['SessionStart','PreToolUse','PostToolUse','PostToolUseFailure']},'permissions':{'deny':['Bash','Agent','WebFetch','WebSearch','Edit']}})
  profile_binary=cfg.get('dry_run_binary',cfg['binary'])
  dry_run_trusted=[Path(cfg['dry_run_binary'])] if cfg.get('dry_run_binary') else []
  profile=build(call,task,cwd,native_session,bindings=[bp,settings,*[Path(p) for p in stage['readable_files']],Path(stage['manifest'])],trusted_code=[hook,*dry_run_trusted,*[candidate/'executor'/'runtime'/n for n in ['cli_hook.py','stdout_contract.py','read_usage_evidence.py']]],binary=profile_binary,writes=[target],network=True)
  # Preserve existing exact-file + atomic temp pattern, including unlink exception only for its temp.
  expression='^'+re.escape(str(target)+'.tmp.')+'[0-9]+\\.[0-9a-f]+$';line=next(x for x in profile.splitlines() if x.startswith('(deny file-write* '));profile=profile.replace(line,line[:-3]+' (regex '+json.dumps(expression)+')'+line[-3:],1).replace('(deny file-write-unlink)\n','(deny file-write-unlink (require-not (regex '+json.dumps(expression)+')))\n')
  for p in task.rglob('*'):
   if p.is_file():profile+='(deny file-write* (literal '+json.dumps(str(p))+'))\n'
  allowed_paths=stage['readable_files']+[str(target)]
  allowed_paths+=[str(task),str(task/'.karajan-host-output'),str(cwd.parent),str(cwd)]
  allowed_reads='(require-any '+''.join('(literal '+json.dumps(p)+')' for p in allowed_paths)+')'
  profile+='(deny file-read-data (require-all (subpath '+json.dumps(str(task))+') (require-not '+allowed_reads+')))\n'
  sb=call/'role.sb';sb.write_text(profile);actual=['/usr/bin/sandbox-exec','-f',str(sb),*tokens,'--strict-mcp-config','--mcp-config','{"mcpServers":{}}','--setting-sources','','--settings',str(settings),'--session-id',sid,'--disable-slash-commands','--tools','Read,Write']
  command=call/'command.json';save(command,{'original':tokens,'executed':actual,'binding_sha256':sha(bp),'profile_sha256':sha(sb),'settings_sha256':sha(settings),'native_work_order_sha256':sha(work_order_path),'profile_allowed_executable':str(Path(profile_binary).resolve())})
  kw['env']={**kw['env'],'TMPDIR':str(call/'runtime-scratch'),'TMP':str(call/'runtime-scratch'),'TEMP':str(call/'runtime-scratch')}
  return actual,kw,command
 class Protected(raw):
  def __init__(self,argv,*args,**kw):
   tokens=list(argv);self.is_provider=False
   if tokens[0]!=cfg['binary']:
    super().__init__(argv,*args,**kw);return
   if cfg.get('live_hold',True):raise PermissionError('Actual provider held; no model start')
   from executor.bridge.evidence_contract import validate
   prior_ledger=[json.loads(x) for x in ledger.read_text().splitlines() if x]
   validate(prior_ledger,capture,cfg['candidate_sha256'],require_real=True)
   if list(capture.glob('*/lifecycle-abort.json')):raise PermissionError('Unresolved bridge lifecycle failure; no new admission')
   if args or kw.get('shell') or '--print' not in tokens or any(x in tokens for x in ['--max-budget-usd','--fallback-model']):raise PermissionError('Only exact Max provider command')
   if sha(cfg['binary'])!=cfg['binary_sha256']:raise PermissionError('Provider binary drift')
   from lib.execution_context import max_environment
   max_environment(kw['env'])
   if json.loads(Path(cfg.get('account_config_path', str(Path.home()/'.claude.json'))).read_text())['oauthAccount']['hasExtraUsageEnabled'] is not False:raise PermissionError('Extra usage must stay OFF')
   native=Path(kw['stdout'].name).parent;order=json.loads((native/'work-order.json').read_text());actor=order['peer'];model=cfg['models'][actor]
   if tokens[tokens.index('--model')+1]!=model:raise PermissionError('Actor model mismatch')
   if str(private) in json.dumps(order) or cfg['oracle_canary'] in json.dumps(order):raise PermissionError('Private oracle leaked to work-order')
   # Reserve globally before spawning. No reset/replay after any failed admission.
   reservations=run/'provider-admissions.jsonl'
   with reservations.open('a+') as f:
    fcntl.flock(f,fcntl.LOCK_EX);f.seek(0);prior=[json.loads(x) for x in f if x]
    if len(prior)!=len([r for r in prior_ledger if r['event']=='start']):raise PermissionError('Admission/launch ledger incomplete; no new admission')
    if len(prior)>=session_limit(cfg,reservations):raise PermissionError('Remaining scenario session cap')
    began=prior[0]['monotonic'] if prior else time.monotonic()
    if time.monotonic()-began>=1800:raise PermissionError('30-minute cap')
    f.seek(0,2);f.write(json.dumps({'monotonic':time.monotonic(),'actor':actor,'native':str(native)})+'\n');f.flush();os.fsync(f.fileno())
   attempt=native.name.split('-',1)[0];call=capture/attempt;call.mkdir(exist_ok=False);(call/'runtime-scratch').mkdir();protocol=order.get('host_protocol');role=protocol['role'] if protocol else 'member';cwd=Path(order['cwd']);target=cwd/'decision.json' if protocol else task/'summarize.py'
   if target.exists():raise PermissionError('No overwrite/rework scope in first scenario')
   actual,kw,command=prepare_files(call,order,attempt,tokens,kw,native/'work-order.json')
   if 'dry_run_binary' in cfg:
    fake=cfg['dry_run_binary']
    if cfg.get('live_hold') is not False:raise PermissionError('Actual provider held; no model start')
    if not isinstance(fake,str) or not Path(fake).is_absolute() or not Path(fake).is_file():raise ValueError('Explicit dry-run fake binary required')
    if Path(fake).resolve()==Path(cfg['binary']).resolve() or sha(fake)==cfg['binary_sha256']:raise PermissionError('Dry-run must never execute the live binary')
    if sha(fake)!=cfg['dry_run_binary_sha256']:raise PermissionError('Dry-run binary checksum drift')
    actual=[fake if token==cfg['binary'] else token for token in actual]
    observed=json.loads(command.read_text())
    observed.update(dry_run=True,executed_binary=fake,original_binary=cfg['binary'],executed=actual)
    save(command,observed)
   # Every path/record dependency is resolved BEFORE the real child exists.
   start_refs=[command,call/'hook-binding.json',call/'role.sb',call/'settings.json',call/'outbound-work-order.json',call/'input-lifecycle.json']
   for ref in start_refs:
    if ref.is_symlink() or not ref.is_file():raise PermissionError('Missing/linked launch evidence: '+str(ref))
    sha(ref)
   with ledger.open('a') as ready:ready.flush();os.fsync(ready.fileno())
   self.call=call;self.order=order;self.actor=actor;self.attempt=attempt;self.role=role;self.started=time.monotonic();self.group_registry=GroupRegistry(call);self.group=None;self.command=command;self.stopped=False;self.stop_lock=threading.Lock();self.watchdog=None;self.communication_error=False
   save(call/'launch-intent.json',{'attempt':attempt,'actor':actor,'reservation_count':len(prior)+1,'state':'reserved_before_spawn','start_refs':[{'path':str(r),'sha256':sha(r)} for r in start_refs]})
   try:
    super().__init__(actual,**kw);self.is_provider=True
    save(call/'spawned-pid.json',{'pid':self.pid,'attempt':attempt,'owner':actor+':'+attempt,'start_new_session':kw.get('start_new_session') is True})
    self.group=self.group_registry.register(self,'actual-Max-role',actor+':'+attempt)
    save(call/'registered-group.json',self.group)
    self.watchdog=threading.Timer(min(180,1800-(time.monotonic()-began)),self.stop_owned);self.watchdog.daemon=True;self.watchdog.start()
    append({'event':'start','attempt':attempt,'role':role},start_refs+[call/'launch-intent.json',call/'spawned-pid.json',call/'registered-group.json'])
   except BaseException as error:
    self.abort_lifecycle('constructor',error)
    raise
  def abort_lifecycle(self,phase,error):
   if self.watchdog is not None:self.watchdog.cancel()
   pid=getattr(self,'pid',None);cleanup_error=None
   try:
    if pid:
     if self.group is None:
      # Popen PID plus its just-created session must both be observed, never guessed.
      if os.getpgid(pid)!=pid:raise RuntimeError('Own session identity unavailable')
      observed=birth(pid)
      if observed is None:raise RuntimeError('Own birth observation unavailable')
      self.group={'group':pid,'birth':observed,'token':uuid.uuid4().hex,'owner':self.actor+':'+self.attempt}
     self.stop_owned()
   except BaseException as stop_error:
    cleanup_error=type(stop_error).__name__+': '+str(stop_error)
    # Even if group observation fails, terminate/reap only this direct Popen child.
    if pid:
     try:
      try:self.terminate()
      except ProcessLookupError:pass
      try:self.wait(timeout=2)
      except subprocess.TimeoutExpired:self.kill();self.wait(timeout=2)
     except BaseException:pass
   finally:
    fact={'phase':phase,'pid':pid,'attempt':self.attempt,'error_type':type(error).__name__,'error':str(error),'stop_proven':self.stopped,'cleanup_error':cleanup_error,'reservation_preserved':True,'retry_allowed':False}
    try:save(self.call/'lifecycle-abort.json',fact)
    except BaseException:sys.stderr.write('BRIDGE_LIFECYCLE_ABORT '+json.dumps(fact)+'\n');sys.stderr.flush()
  def stop_owned(self):
   with self.stop_lock:
    if not self.stopped:self.stopped=self.group_registry.stop(self.group,'provider-watchdog-or-finally',self)
  def communicate(self,*args,**kw):
   if not self.is_provider:return super().communicate(*args,**kw)
   kw['timeout']=min(kw.get('timeout',180),180)
   try:
    if kw.get('input') is not None:
     prefix,payload=kw['input'].split('\n',1);envelope=json.loads(payload)
     if envelope.get('work_order')!=self.order:raise PermissionError('Original native work order drift before input presentation')
     envelope['work_order']=json.loads((self.call/'outbound-work-order.json').read_text())
     original_input_sha256=hashlib.sha256(kw['input'].encode()).hexdigest()
     kw['input']=prefix+'\n'+json.dumps(envelope,ensure_ascii=False)
     save(self.call/'input-presentation.json',{'original_input_sha256':original_input_sha256,'sent_input_sha256':hashlib.sha256(kw['input'].encode()).hexdigest(),'native_order_unchanged':True,'view_sha256':sha(self.call/'outbound-work-order.json')})
    return super().communicate(*args,**kw)
   except BaseException as error:
    self.communication_error=True;self.abort_lifecycle('communicate',error);raise
   finally:
    try:self.finish_lifecycle()
    except BaseException as error:self.abort_lifecycle('finish-or-ledger',error);raise
  def finish_lifecycle(self):
    if self.watchdog is not None:self.watchdog.cancel()
    self.stop_owned();hooks=[(p,json.loads(p.read_text())) for p in self.call.glob('hook-*.json')]
    denials=[r for p,r in hooks if r.get('denied')]
    tool_failures=[r for p,r in hooks if r.get('hook_event')=='PostToolUseFailure']
    try:envelope=json.loads((Path(self.order_capture())/'stdout.log').read_text());worker=envelope.get('structured_output',{});success=not self.communication_error and self.returncode==0 and not envelope.get('is_error') and worker.get('status')=='success' and self.stopped and not denials and len(tool_failures)<cfg.get('max_tool_failures',3)
    except Exception:success=False
    end=self.call/'finished.json';save(end,{'exit':self.returncode,'stopped':self.stopped,'seconds':time.monotonic()-self.started,'success':success,'hook_denials':denials,'tool_failures':tool_failures})
    registry=self.call/'own-process-groups.jsonl'
    stop_snapshot=self.call/'stopped-group.json';save(stop_snapshot,{'raw_registry':str(registry),'sha256_at_stop':sha(registry),'raw_records':[json.loads(x) for x in registry.read_text().splitlines() if x]})
    append({'event':'finish','attempt':self.attempt,'seconds':time.monotonic()-self.started,'success':success,'stopped':self.stopped,'tool_failures':len(tool_failures),'denials':len(denials)},[end,stop_snapshot])
    if success:
     writes=[(p,json.loads(p.read_text())) for p in self.call.glob('write-*.json')]
     for p,w in writes:
      pre=next((q for q,v in writes if v['event']=='PreToolUse' and v['tool_use_id']==w['tool_use_id'] and v['session']==w['session'] and v['content_sha256']==w['content_sha256']),None)
      if self.role=='member' and w['event']=='PostToolUse' and pre and w['allowed'] and w['applied_sha256']==w['content_sha256'] and w['path']==str(task/'summarize.py'):append({'event':'worker-artifact','attempt':self.attempt,'role':'member','path':w['path'],'sha256':w['applied_sha256']},[pre,p,end])
     if self.actor=='wire-cto' and Path(self.order['cwd']).name=='cto-evaluate':
      matched=[]
      for name in ['summarize.py','.validation/receipt.json']:
       target=task/name;post=next(((p,r) for p,r in hooks if r.get('tool')=='Read' and r.get('hook_event')=='PostToolUse' and r.get('observed')=={'path':str(target),'sha256':sha(target)}),None)
       if post:
        pre=next((p for p,r in hooks if r.get('hook_event')=='PreToolUse' and r.get('tool_use_id')==post[1].get('tool_use_id') and r.get('session_id')==post[1].get('session_id') and r.get('observed')==post[1]['observed']),None)
        if pre:matched.extend([pre,post[0]])
      if len(matched)==4:append({'event':'review-read','attempt':self.attempt,'role':'cto','phase':'cto-evaluate','artifact_sha256':sha(task/'summarize.py'),'oracle_receipt_sha256':sha(task/'.validation/receipt.json')},matched+[end])
    if not self.stopped:raise PermissionError('Owned provider stop unproven; no next call')
  def order_capture(self):return str(next((run/'state/runtime/cto-invocations').glob(self.attempt+'-*')))
 subprocess.Popen=Protected
 return prepare_files
