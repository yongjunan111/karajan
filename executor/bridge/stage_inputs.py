"""Stage-only presentation of existing verified inputs. Never changes native decisions/state."""
from pathlib import Path
import copy,json,hashlib
PUBLIC_RECEIPT='.validation/receipt.json'
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def regular(p):
 p=Path(p)
 return p.is_file() and not any(x.is_symlink() for x in [p,*p.parents]) and p.stat().st_nlink==1

def ready_receipt(task,run):
 task=Path(task);run=Path(run);public=task/PUBLIC_RECEIPT;binding=run/'oracle-ready-input.json';code=task/'summarize.py';stdout=run/'oracle-stdout.txt'
 if not all(regular(p) for p in [public,binding,code,stdout]):return None
 b=json.loads(binding.read_text());value=json.loads(public.read_text());observed=json.loads(stdout.read_text())
 if set(value)!={'status','candidate_sha256','count'} or value['status']!='PASS' or type(value['count']) is not int or value['count']<1:return None
 if value!=observed or value['candidate_sha256']!=sha(code):return None
 if b!={'receipt_path':str(public),'receipt_sha256':sha(public),'candidate_sha256':sha(code),'oracle_stdout_sha256':sha(stdout)}:return None
 return {'path':str(public),'sha256':sha(public),'candidate_sha256':sha(code),'status':'PASS'}

def scrub(value,task):
 if isinstance(value,str):return value.replace(str(Path(task)/PUBLIC_RECEIPT),'host independent validation, supplied only after production').replace(PUBLIC_RECEIPT,'host independent validation, supplied only after production')
 if isinstance(value,list):return [scrub(x,task) for x in value]
 if isinstance(value,dict):return {k:scrub(v,task) for k,v in value.items()}
 return value

def prepare_inputs(order,task,run,attempt):
 task=Path(task);run=Path(run);protocol=order.get('host_protocol') or {};role=protocol.get('role','member');turn=Path(order['cwd']).name
 inspection=role!='member' and (turn in ('lead-review','lead-submit','cto-evaluate','cto-final-report') or bool(protocol.get('member_inspection_contexts')))
 receipt=ready_receipt(task,run) if inspection else None
 # Keep canonical order intact. This is only the outbound stage projection.
 view=copy.deepcopy(order) if receipt else scrub(copy.deepcopy(order),task)
 public=run/'stage-inputs'/attempt;public.mkdir(parents=True,exist_ok=False)
 original=task/'REQUIREMENTS.md';requirements=original.read_text() if regular(original) else json.dumps(view.get('task',{}),ensure_ascii=False)
 if not receipt:requirements=scrub(requirements,task)
 req=public/'requirements.md';req.write_text(requirements)
 inputs=[{'path':str(req),'sha256':sha(req),'kind':'requirements'}]
 code=task/'summarize.py'
 if regular(code):inputs.append({'path':str(code),'sha256':sha(code),'kind':'current-worker-artifact'})
 if receipt:inputs.append({'path':receipt['path'],'sha256':receipt['sha256'],'kind':'independent-validation'})
 view['runtime_inputs']={'readable_inputs':inputs,'independent_validation_available':receipt is not None,'input_rule':'Read only verified readable_inputs. Planned outputs are not current inputs.'}
 manifest=public/'manifest.json';manifest.write_text(json.dumps(view['runtime_inputs'],indent=2));return view,{'public_root':str(public),'manifest':str(manifest),'requirements':str(req),'readable_files':[r['path'] for r in inputs],'receipt_exposed':receipt is not None,'source_order_sha256':hashlib.sha256(json.dumps(order,sort_keys=True).encode()).hexdigest(),'view_sha256':hashlib.sha256(json.dumps(view,sort_keys=True).encode()).hexdigest()}
