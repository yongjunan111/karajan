"""Private test-author oracle. No model-supplied imports or attributes are allowed."""
from pathlib import Path
import ast,hashlib,json,sys
path=Path(sys.argv[1])/'summarize.py';data=path.read_bytes();tree=ast.parse(data)
allowed=(ast.Module,ast.FunctionDef,ast.arguments,ast.arg,ast.Return,ast.Dict,ast.Constant,ast.Call,ast.Name,ast.Load)
if any(not isinstance(n,allowed) for n in ast.walk(tree)):raise ValueError('Fixture oracle forbids executable syntax outside the small function')
if len(tree.body)!=1 or not isinstance(tree.body[0],ast.FunctionDef) or tree.body[0].name!='summarize':raise ValueError('Expected one summarize function')
if any(isinstance(n,ast.Call) and (not isinstance(n.func,ast.Name) or n.func.id not in ('sum','len')) for n in ast.walk(tree)):raise ValueError('Unexpected function call')
scope={'__builtins__':{'sum':sum,'len':len}};exec(compile(tree,str(path),'exec'),scope)
cases=[[],[1],[-3,2,8],[0,0],[-1,-2],[10,20,30]]
for values in cases:
    if scope['summarize'](values)!={'count':len(values),'sum':sum(values)}:raise ValueError('Independent fixture oracle result differs')
print(json.dumps({'status':'PASS','candidate_sha256':hashlib.sha256(data).hexdigest(),'count':len(cases)}))
