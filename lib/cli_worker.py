"""Opt-in one-shot CLI workers with explicit API or verified existing Max execution."""
import json
import os
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from . import storage
from .validators import validate_slug

RESULT_SCHEMA = {
    'type': 'object', 'additionalProperties': False,
    'properties': {
        'attempt_id': {'type': 'string'},
        'status': {'type': 'string', 'enum': ['success', 'blocked', 'failed']},
        'summary': {'type': 'string'},
        'artifacts': {'type': 'array', 'items': {'type': 'string'}},
        'tests': {'type': 'array', 'items': {
            'type': 'object', 'additionalProperties': False,
            'properties': {'command': {'type': 'string'}, 'exit_code': {'type': 'integer'},
                           'output_summary': {'type': 'string'}},
            'required': ['command', 'exit_code', 'output_summary']}},
        'risks': {'type': 'array', 'items': {'type': 'string'}},
    },
    'required': ['attempt_id', 'status', 'summary', 'artifacts', 'tests', 'risks'],
}


# Fixed ps metadata launcher only; worker Popen still uses the current safety guard.
_PS_POPEN = subprocess.Popen


def _descendants(root_pid):
    try:
        with _PS_POPEN(['/bin/ps', '-axo', 'pid=,ppid=,pgid=,sess=,lstart='],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as probe:
            try:
                output, error = probe.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                probe.kill()
                probe.communicate()
                return None
        if probe.returncode or error:
            return None
        records = {}
        for line in output.splitlines():
            if not line.strip():
                continue
            pid, parent, group, session, started = line.split(None, 4)
            records[int(pid)] = (int(parent), started.strip())
    except (OSError, ValueError, TypeError):
        return None
    owned = {root_pid}
    changed = True
    while changed:
        changed = False
        for pid, (parent, started) in records.items():
            if parent in owned and pid not in owned:
                owned.add(pid)
                changed = True
    return {pid: records[pid][1] for pid in owned if pid != root_pid and pid in records}


def _stop_descendants(seen):
    if not seen:
        return {'seen': 0, 'stopped': [], 'remaining': []}

    def current():
        try:
            with _PS_POPEN(['/bin/ps', '-p', ','.join(str(p) for p in sorted(seen)),
                            '-o', 'pid=,stat=,lstart='],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as probe:
                try:
                    output, error = probe.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    probe.kill()
                    probe.communicate()
                    return None
            if probe.returncode not in (0, 1) or error:
                return None
            live = {}
            for line in output.splitlines():
                if not line.strip():
                    continue
                pid, state, started = line.split(None, 2)
                pid = int(pid)
                if pid in seen and started.strip() == seen[pid] and not state.startswith('Z'):
                    live[pid] = started.strip()
            return live
        except (OSError, ValueError, TypeError):
            return None

    live = current()
    if live is None:
        return {'seen': len(seen), 'stopped': [], 'remaining': None, 'unavailable': True}
    for sig in (signal.SIGTERM, signal.SIGKILL):
        if not live:
            break
        for pid in sorted(live):
            try:
                os.kill(pid, sig)
            except (ProcessLookupError, PermissionError):
                pass
        if sig == signal.SIGTERM:
            time.sleep(2)
        live = current()
        if live is None:
            return {'seen': len(seen), 'stopped': [], 'remaining': None, 'unavailable': True}
    remaining = sorted(live)
    return {'seen': len(seen), 'stopped': sorted(set(seen) - set(remaining)),
            'remaining': remaining}


class CLIWorkerAdapter:
    def __init__(self, config, *, allow_live=False):
        if config.get('enabled') is not True or allow_live is not True:
            raise ValueError('CLI execution requires enabled: true and explicit --allow-live')
        self.provider = config.get('provider', 'codex')
        if self.provider not in ('codex', 'claude'):
            raise ValueError('CLI provider must be codex or claude; no fallback provider')
        self.timeout = config.get('timeout_seconds', 300)
        if type(self.timeout) is not int or not 1 <= self.timeout <= 3600:
            raise ValueError('CLI timeout_seconds must be 1..3600')
        self.binary = config.get('binary')
        if not isinstance(self.binary, str) or not self.binary or not Path(self.binary).is_absolute():
            raise ValueError('Explicit CLI binary required; no PATH default')
        self.preflight_receipt=config.get('preflight_receipt')
        self.preflight_max_age=config.get('preflight_max_age_minutes',60)
        self.identity=None
        self.model = config.get('model')
        if self.model is not None and (not isinstance(self.model, str) or not self.model or self.model.startswith('-')):
            raise ValueError('model must be a non-empty name')
        from .execution_context import reference, max_environment
        self.pinned_readiness = config.get('pinned_readiness')
        self.cli_policy = config.get('cli_policy', 'pinned_readiness' if 'pinned_readiness' in config else 'official_latest')
        if self.cli_policy not in ('official_latest', 'pinned_readiness'):
            raise ValueError('cli_policy must be official_latest or pinned_readiness; no fallback')
        if self.cli_policy == 'pinned_readiness' and (self.provider != 'claude' or self.pinned_readiness is None):
            raise ValueError('Pinned mode requires Claude and explicit pinned_readiness')
        if self.cli_policy == 'official_latest' and self.pinned_readiness is not None:
            raise ValueError('Conflicting CLI policy and pinned_readiness')
        if self.pinned_readiness is not None:
            self.pinned_readiness = reference(self.pinned_readiness, 'pinned_readiness')
        self.billing_mode = config.get('billing_mode', 'api')
        if self.billing_mode not in ('api', 'oauth_max'):
            raise ValueError('billing_mode must be api or oauth_max; no fallback')
        self.oauth_route = config.get('oauth_route')
        self.oauth_status_max_age = config.get('oauth_status_max_age_minutes', 60)
        self.subscription_route = None
        self.budget = config.get('max_budget_usd')
        if self.billing_mode == 'oauth_max':
            if self.provider != 'claude' or 'max_budget_usd' in config:
                raise ValueError('Max OAuth is Claude-only and has no API max_budget_usd field')
            if self.pinned_readiness is None:
                raise ValueError('Max OAuth requires explicit pinned_readiness')
            self.oauth_route = reference(self.oauth_route, 'oauth_route')
            if type(self.oauth_status_max_age) is not int or not 1 <= self.oauth_status_max_age <= 1440:
                raise ValueError('oauth_status_max_age_minutes must be 1..1440')
            max_environment(os.environ)
        elif 'oauth_route' in config or 'oauth_status_max_age_minutes' in config:
            raise ValueError('OAuth route fields require explicit oauth_max mode')
        elif self.provider == 'claude':
            if type(self.budget) not in (int, float) or not 0 < self.budget <= 100:
                raise ValueError('Claude requires explicit max_budget_usd in (0,100]')
        elif self.budget is not None:
            raise ValueError('Codex CLI has no confirmed dollar-cap flag; use time/allocation limits')
        self.tools = config.get('allowed_tools', [])
        if not isinstance(self.tools, list) or any(not isinstance(x, str) or not x or x.startswith('-') for x in self.tools):
            raise ValueError('allowed_tools must be text tool patterns')
        if set(config) - {'kind', 'enabled', 'provider', 'binary', 'model', 'timeout_seconds',
                          'max_budget_usd', 'allowed_tools','preflight_receipt','preflight_max_age_minutes',
                          'pinned_readiness','billing_mode','oauth_route','oauth_status_max_age_minutes','cli_policy'}:
            raise ValueError('Unknown CLI option; arbitrary args/fallback/permission bypass are not supported')

    def preflight(self):
        if self.cli_policy == 'pinned_readiness':
            from .cli_pinned import configure_execution
            from .cli_latest import preflight_cli
            self.pin_context = configure_execution(self.pinned_readiness)
            observed = preflight_cli(self.binary, self.provider, mode=self.cli_policy, pinned_context=self.pin_context)
            self.identity = {'cli': observed['cli'], 'requested_model': self.model,
                'model_catalog': 'not verified by Codex-specific preflight',
                'subscription_observation': 'not performed', 'billing_mode': self.billing_mode,
                **observed}
            if self.billing_mode == 'oauth_max':
                from .execution_context import max_route
                self.subscription_route = max_route(self.oauth_route,
                    observed['cli']['entrypoint_sha256'], self.oauth_status_max_age)
                self.identity['subscription_observation'] = self.subscription_route
            return self.identity
        if self.provider=='codex':
            from .cli_preflight import verify_receipt
            self.identity=verify_receipt(self.binary,self.model,self.preflight_receipt,self.preflight_max_age)
        else:
            from .cli_preflight import inspect_cli
            self.identity={'cli':inspect_cli(self.binary,'claude'),'requested_model':self.model,
                'model_catalog':'not verified by Codex-specific preflight','subscription_observation':'not performed'}
        from .cli_latest import preflight_cli
        self.identity.update(preflight_cli(self.binary,self.provider,self.identity['cli']))
        return self.identity

    def _command(self, order, directory):
        if self.provider == 'codex':
            command = [self.binary, 'exec', '--skip-git-repo-check', '--ephemeral', '--ignore-user-config',
                       '--sandbox', 'workspace-write', '--json', '--color', 'never',
                       '--output-schema', str(directory / 'schema.json'),
                       '--output-last-message', str(directory / 'final.json'),
                       '--cd', order['cwd'], '-']
            if self.model:
                command[2:2] = ['--model', self.model]
        else:
            # One-shot instead of existing interactive worker_launch. No bypass flags,
            # persisted permission edits, browser/MCP configuration or fallback model.
            command = [self.binary, '--print', '--output-format', 'json',
                       '--json-schema', json.dumps(RESULT_SCHEMA, separators=(',', ':')),
                       '--no-session-persistence', '--permission-mode', 'acceptEdits',
                       '--permission-prompts', 'none', '--no-chrome']
            if self.billing_mode == 'api':
                command += ['--max-budget-usd', str(self.budget)]
            if self.model:
                command += ['--model', self.model]
            if self.tools:
                command += ['--allowedTools', ','.join(self.tools)]
        return command

    def execute(self, work_order, attempt_id):
        from .cto_runtime import artifact_path
        self.preflight()
        validate_slug(attempt_id, 'attempt_id')
        timeout = min(self.timeout, work_order.get('remaining_seconds', self.timeout))
        if timeout <= 0:
            raise ValueError('CTO execution deadline has expired')
        # Check cwd without reading credentials or invoking the provider.
        artifact_path(work_order['cwd'], '.karajan-cwd-check')
        base_path = os.path.join(storage.RUNTIME_DIR, 'cto-invocations')
        storage._check_parent_chain_no_symlinks(storage.ORCHESTRATOR_DIR, base_path)
        base = storage.ensure_safe_runtime_dir(base_path)
        directory = Path(tempfile.mkdtemp(prefix=attempt_id + '-', dir=base))
        (directory / 'schema.json').write_text(json.dumps(RESULT_SCHEMA), encoding='utf-8')
        prompt = ('You are a delegated Karajan worker. Execute only this work contract. '
                  'Preserve unrelated changes. Do not delete files, commit, push, deploy, change credentials, '
                  'make purchases or start unmanaged billable workers. Authorized child work must use Karajan scoped delegation and shared budgets. Stop and return blocked if needed. '
                  'Run the requested checks when permitted. Return only the structured result matching '
                  'the supplied schema, with relative artifact paths, actual test commands/exit codes, '
                  'risks and this exact attempt_id. Success is a worker claim, not approval.\n' +
                  json.dumps({'attempt_id': attempt_id, 'work_order': work_order}, ensure_ascii=False))
        (directory / 'work-order.json').write_text(json.dumps(work_order, ensure_ascii=False), encoding='utf-8')
        command = self._command(work_order, directory)
        paths = {'stdout': str(directory / 'stdout.log'), 'stderr': str(directory / 'stderr.log'),
                 'work_order': str(directory / 'work-order.json')}
        result = {'status': 'failed', 'exit_code': 127, 'attempt_id': attempt_id,
                  'artifacts': [], 'summary': '', 'provider': self.provider, 'logs': paths,
                  'timeout_seconds': timeout, 'tests': [], 'risks': [],'preflight':self.identity}
        with open(paths['stdout'], 'w', encoding='utf-8') as out, open(paths['stderr'], 'w', encoding='utf-8') as err:
            seen = {}
            observing_done = threading.Event()
            observing_unavailable = threading.Event()
            observed_successfully = threading.Event()
            observer = None
            observer_started = False
            cleanup_done = False

            def cleanup(stop_direct):
                nonlocal cleanup_done
                cleanup_done = True
                observing_done.set()
                direct_error = None
                if stop_direct:
                    try:
                        try:
                            os.killpg(process.pid, signal.SIGTERM)
                        except ProcessLookupError:
                            pass
                        try:
                            process.communicate(timeout=2)
                        except subprocess.TimeoutExpired:
                            pass
                        try:
                            os.killpg(process.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        process.communicate(timeout=2)
                    except BaseException as exc:
                        direct_error = exc
                if observer_started:
                    observer.join(timeout=5)
                # A failed later sample never erases responsibility for seen PIDs.
                descendants = (_stop_descendants(dict(seen)) if seen or observed_successfully.is_set()
                               else {'unavailable': True})
                result['descendants'] = descendants
                if (direct_error is not None or descendants.get('remaining') or
                        (seen and descendants.get('unavailable'))):
                    error = RuntimeError('Owned descendant stop unproven')
                    error.stop_unproven = True
                    error.descendants = descendants
                    if direct_error is not None:
                        error.direct_stop_error = str(direct_error)
                    raise error

            try:
                if self.billing_mode == 'oauth_max':
                    from .execution_context import max_environment
                    max_environment(os.environ)
                if self.cli_policy == 'pinned_readiness':
                    from .cli_pinned import check_environment
                    check_environment({**os.environ, 'DISABLE_AUTOUPDATER':'1', 'DISABLE_UPDATES':'1'})
                process = subprocess.Popen(command, cwd=work_order['cwd'], stdin=subprocess.PIPE,
                                           stdout=out, stderr=err, text=True, start_new_session=True,
                                           env={**os.environ,'DISABLE_AUTOUPDATER':'1','DISABLE_UPDATES':'1'} if self.provider=='claude' else None)
            except OSError as exc:
                result['summary'] = f'CLI startup failed: {exc}'
                return result
            try:
                seen.update(_descendants(process.pid) or {})
                def observe():
                    while not observing_done.is_set():
                        current = _descendants(process.pid)
                        if current is None:
                            observing_unavailable.set()
                        else:
                            observing_unavailable.clear()
                            observed_successfully.set()
                            seen.update(current)
                        if observing_done.wait(2):
                            break

                observer = threading.Thread(target=observe, daemon=True)
                observer.start()
                observer_started = True
                timed_out = False
                try:
                    process.communicate(input=prompt, timeout=timeout)
                except subprocess.TimeoutExpired:
                    # Keep the direct-group timeout stop; never retry the worker.
                    try:
                        os.killpg(process.pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                    try:
                        process.communicate(timeout=5)
                    except subprocess.TimeoutExpired:
                        try:
                            os.killpg(process.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        process.communicate(timeout=5)
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    timed_out = True
            except BaseException:
                current = _descendants(process.pid) if not observer_started else {}
                if not observer_started and current is not None:
                    seen.update(current)
                    observed_successfully.set()
                if not cleanup_done:
                    cleanup(True)
                if current is None:
                    error = RuntimeError('Owned descendant stop unproven')
                    error.stop_unproven = True
                    error.descendants = result['descendants']
                    raise error
                raise
            finally:
                if not cleanup_done:
                    cleanup(False)
            descendants = result['descendants']
            summary_suffix = ('; descendant stop not verified'
                              if descendants.get('unavailable') else '')
            if timed_out:
                stop_fact = ('descendant stop not verified' if descendants.get('unavailable')
                             else 'descendants: '+str(len(descendants['stopped']))+' stopped, 0 remaining')
                result.update(exit_code=124, summary='CLI timeout; process group stopped; '+stop_fact+'; no automatic retry', timed_out=True)
                return result
            result['exit_code'] = process.returncode
        if process.returncode != 0:
            result['summary'] = 'CLI exited unsuccessfully; inspect local logs; no fallback'+summary_suffix
            return result
        try:
            source = directory / ('final.json' if self.provider == 'codex' else 'stdout.log')
            if source.is_symlink() or source.stat().st_size > 5 * 1024 * 1024:
                raise ValueError('Structured result is symlinked or exceeds 5 MiB')
            envelope = json.loads(source.read_text(encoding='utf-8'))
            if self.provider == 'claude':
                if not isinstance(envelope, dict) or envelope.get('is_error') is True:
                    raise ValueError('Claude returned an error envelope')
                payload = envelope.get('structured_output')
                result['reported_cost_usd'] = envelope.get('total_cost_usd')
            else:
                payload = envelope
            if not isinstance(payload, dict) or payload.get('attempt_id') != attempt_id:
                raise ValueError('Malformed/mismatched structured result')
            if payload.get('status') not in ('success', 'blocked', 'failed') or not isinstance(payload.get('summary'), str):
                raise ValueError('Invalid worker status/summary')
            artifacts, tests, risks = payload.get('artifacts'), payload.get('tests'), payload.get('risks')
            if not isinstance(artifacts, list) or any(not isinstance(x, str) for x in artifacts):
                raise ValueError('Artifact list is missing/invalid')
            for path in artifacts:
                artifact_path(work_order['cwd'], path)
            if not isinstance(tests, list) or any(not isinstance(t, dict) or type(t.get('exit_code')) is not int
                 or not isinstance(t.get('command'), str) or not isinstance(t.get('output_summary'), str) for t in tests):
                raise ValueError('Test evidence is missing/invalid')
            if not isinstance(risks, list) or any(not isinstance(x, str) for x in risks):
                raise ValueError('Risk list is missing/invalid')
            result.update(status=payload['status'], summary=payload['summary']+summary_suffix, artifacts=artifacts, tests=tests, risks=risks)
            if any(t['exit_code'] != 0 for t in tests) and result['status'] == 'success':
                result.update(status='failed', summary='Worker claimed success despite failing test evidence'+summary_suffix)
        except (ValueError, OSError, TypeError) as exc:
            result.update(status='failed', summary=f'Invalid structured worker result: {exc}'+summary_suffix)
        return result
