#!/usr/bin/env python3
# Fake Claude CLI for transport testing. Not a model. Honors --version and prints a JSON envelope.
import sys, json, os, time, subprocess
args = sys.argv[1:]
if args == ['--version']:
    print('9.9.9 (Claude Code)'); sys.exit(0)
mode = os.environ.get('FAKE_MODE', 'ok')
prompt = sys.stdin.read()
try:
    order = json.loads(prompt[prompt.index('{'):])
except Exception:
    order = {}
attempt = order.get('attempt_id', 'unknown')
cwd = os.getcwd()
if mode == 'hang':
    # spawn a grandchild that detaches into its own session, then hang
    subprocess.Popen([sys.executable, '-c', 'import time,os; open(os.environ["FAKE_MARK"],"w").write(str(os.getpid())); time.sleep(120)'],
                     start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(120)
with open(os.path.join(cwd, 'fixture.txt'), 'w') as f:
    f.write('expected content')
env = {'type': 'result', 'is_error': False, 'total_cost_usd': 0.0,
       'structured_output': {'attempt_id': attempt if mode != 'wrong-attempt' else 'x', 'status': 'success',
                             'summary': 'fake worker (not a model)', 'artifacts': ['fixture.txt'],
                             'tests': [] if mode != 'failing-test' else [{'command': 'pytest', 'exit_code': 1, 'output_summary': 'fail'}],
                             'risks': []}}
print(json.dumps(env))
sys.stderr.write('argv=' + json.dumps(args) + '\n')
