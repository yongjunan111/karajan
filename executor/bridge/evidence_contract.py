"""Host-private evidence validator; no receipt fabrication or model execution."""
from pathlib import Path
import json,hashlib,math
class InvalidEvidence(ValueError):pass
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def validate(rows,capture,candidate_sha,*,require_real=True):
 capture=Path(capture).resolve();starts={};finished={};refs=[]
 for r in rows:
  if require_real and r.get('synthetic') is not False:raise InvalidEvidence('Real receipt required')
  if r.get('candidate_sha256')!=candidate_sha:raise InvalidEvidence('Candidate drift')
  attempt=r.get('attempt')
  if r.get('event')=='start':
   if attempt in starts:raise InvalidEvidence('Duplicate reservation')
   starts[attempt]=r
   if len(starts)>11:raise InvalidEvidence('Session cap')
  elif r.get('event')=='finish':
   if attempt not in starts or attempt in finished:raise InvalidEvidence('Unknown/duplicate completion')
   n=r.get('seconds')
   if type(n) not in (int,float) or not math.isfinite(n) or not 0<=n<=180 or r.get('stopped') is not True or r.get('success') is not True:raise InvalidEvidence('Timeout/failure/stop unproven')
   finished[attempt]=r
  elif r.get('event') in ('worker-artifact','review-read'):
   if attempt not in finished:raise InvalidEvidence('Artifact/read lacks completed native attempt')
  else:raise InvalidEvidence('Unknown provider ledger event')
  for ref in r.get('raw_refs',[]):
   p=Path(ref['path'])
   if any(x.is_symlink() for x in [p,*p.parents]) or not p.resolve().is_relative_to(capture) or not p.is_file() or p.stat().st_nlink!=1 or sha(p)!=ref['sha256']:raise InvalidEvidence('Raw evidence absent/drift/outside capture')
   refs.append(ref)
  if not r.get('raw_refs'):raise InvalidEvidence('No underlying evidence')
 if set(starts)!=set(finished):raise InvalidEvidence('Uncertain provider call')
 return {'sessions':len(starts),'raw_refs':len(refs),'all_finished':True}
