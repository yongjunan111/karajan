"""Policy-bound D1 entry. Synthetic mode never executes the configured live binary."""

from pathlib import Path
from datetime import datetime, timezone, timedelta
import argparse, fcntl, hashlib, json, os, re, shlex, subprocess, sys, time, uuid
import yaml
from executor.bridge.provider_bridge_core import load_policy, BudgetCounters
from executor.bridge.evidence_contract import validate as validate_ledger
from executor.bridge.stage_inputs import ready_receipt, CONTINUATION_PHASES
from executor.runtime.process_groups_frozen import GroupRegistry, snapshot
from executor.runtime.runtime_profile import build
from lib.execution_context import reference, max_route, max_environment
from lib.cli_pinned import configure_execution, BINARY, CHECKSUM
from lib.hierarchy_sequence import require_completed
from lib.validators import validate_slug

ROOT = Path(__file__).resolve().parents[1]
REWORK_QUESTION = (
    "rework requires overwrite of owned artifact; not supported in this profile version"
)


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def ref(p):
    return {"path": str(Path(p).resolve()), "sha256": sha(p)}


def read_ref(r):
    r = reference(r, "execution input")
    p = Path(r["path"])
    if p.is_symlink() or sha(p) != r["sha256"]:
        raise ValueError("Execution input changed")
    return json.loads(p.read_text())


def save(p, value):
    with Path(p).open("x") as f:
        json.dump(value, f, ensure_ascii=False, indent=2)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())


def source():
    names = (
        subprocess.check_output(
            [
                "git",
                "--no-optional-locks",
                "-C",
                str(ROOT),
                "ls-files",
                "--cached",
                "--others",
                "--exclude-standard",
                "-z",
            ]
        )
        .decode()
        .split("\0")
    )
    rows = [
        {"relative_path": n, "sha256": sha(ROOT / n), "size": (ROOT / n).stat().st_size}
        for n in sorted(set(filter(None, names)))
    ]
    return {
        "rows": rows,
        "sha256": hashlib.sha256(
            json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest(),
        "head": subprocess.check_output(
            ["git", "--no-optional-locks", "-C", str(ROOT), "rev-parse", "HEAD"]
        )
        .decode()
        .strip(),
        "dirty": bool(
            subprocess.check_output(
                ["git", "--no-optional-locks", "-C", str(ROOT), "status", "--porcelain"]
            )
        ),
    }


def read_evidence(value):
    value = reference(value, "decision input")
    path = Path(value["path"])
    if (
        any(p.is_symlink() for p in [path, *path.parents])
        or not path.is_file()
        or path.stat().st_nlink != 1
        or path.stat().st_size > 1048576
    ):
        raise ValueError("Decision input must be a bounded singly linked regular file")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != value["sha256"]:
        raise ValueError("Decision input hash changed")
    return raw


def apply_native_answer(state_root, packet_path, packet_sha, answer_path, answer_sha):
    """Only called in a fresh, state-root-bound control subprocess; no provider."""
    from lib import hierarchy as org, storage, host_protocol as host

    packet_ref = {"path": packet_path, "sha256": packet_sha}
    answer_ref = {"path": answer_path, "sha256": answer_sha}
    packet = json.loads(read_evidence(packet_ref))
    answer = json.loads(read_evidence(answer_ref))
    native = packet["native"]
    expected = Path(packet["run"]) / "state"
    if (
        Path(state_root) != expected
        or Path(storage.ORCHESTRATOR_DIR) != expected
        or Path(packet_path).parent != Path(packet["run"]) / "decisions"
    ):
        raise ValueError("Native answer state/run scope mismatch")
    if (
        not packet["resumable"]
        or answer["option"] != "resume"
        or answer["decision_id"] != packet["id"]
        or answer["decision_sha256"] != packet_sha
    ):
        raise ValueError("Native answer binding mismatch")
    if datetime.now(timezone.utc) > datetime.fromisoformat(packet["deadline"]):
        raise ValueError("Decision deadline expired")
    source = {"decision_ref": packet_ref, "answer_ref": answer_ref}
    with storage.transaction():
        root, organization = org._root(native["room"])
        if host._read(packet["session"])["root_room"] != native["room"]:
            raise ValueError("Native session/room mismatch")
        prior = [
            d for d in organization.get("user_directives", []) if d.get("input_source") == source
        ]
        if prior:
            if len(prior) != 1:
                raise ValueError("Ambiguous consumed native answer")
            directive = prior[0]
            resumed = [
                e
                for e in organization["events"]
                if e["kind"] == "goal_resumed"
                and e["references"] == [directive["id"], native["question_id"]]
            ]
            if len(resumed) != 1:
                raise ValueError("Consumed answer has no unique native resume")
            event = resumed[0]
        else:
            for item in packet["guard_refs"]:
                read_evidence(item)
            if (
                organization["status"] != "needs_user"
                or organization.get("pending_question") != native["question_id"]
            ):
                raise ValueError("Native question is no longer pending")
            directive = org.user_directive(
                native["room"],
                answer["answer"],
                {"scope": "cto"},
                reply_to=native["question_id"],
                by="executor-inbox",
                input_source=source,
            )
            org.resume_goal(
                native["room"], "executor-inbox", answer["answer"], user_answer=directive["id"]
            )
            event = org._root(native["room"])[1]["events"][-1]
        if (
            event["details"].get("budget_reset") is not False
            or event["details"].get("quality_decision") != "not_performed"
        ):
            raise ValueError("Unexpected native resume semantics")
        return {
            "source": source,
            "room": native["room"],
            "question_id": native["question_id"],
            "directive_id": directive["id"],
            "resumed_event": event,
        }


def install_continuation_writer(protected):
    """Caller-installed writer runs after native reservation, before real Popen."""

    def write(order, attempt):
        from executor.bridge.stage_inputs import phase_continuation

        config = json.loads(Path(os.environ["KJ_BRIDGE_CONFIG"]).read_text())
        run = Path(config["task"]).parent
        path = run / "control/phase-intents" / (Path(order["cwd"]).name + ".json")
        if not path.exists():
            return
        intent = json.loads(read_evidence(ref(path)))
        intent["utc"] = datetime.now(timezone.utc).isoformat()
        valid = phase_continuation(
            order, Path(config["task"]), run, attempt, record=intent, indexed=False
        )
        if not valid:
            return
        policy = load_policy(config["policy_ref"]["path"], config["policy_ref"]["sha256"])
        if (
            intent["policy_sha256"] != policy["approval"]["policy_sha256"]
            or intent["source_sha256"] != config["candidate_sha256"]
        ):
            raise ValueError("Continuation policy/source drift")
        folder = run / "phase-continuation"
        folder.mkdir(exist_ok=True)
        target = folder / (attempt + ".json")
        if target.exists():
            if json.loads(read_evidence(ref(target))) != intent:
                raise ValueError("Continuation attempt already bound")
        else:
            save(target, intent)
        counter = BudgetCounters(
            policy["budget"]["counters_path"],
            config["goal_id"],
            config["run_id"],
            policy["approval"]["policy_sha256"],
            require_history=policy["mode"] == "live",
        )
        counter.note_continuation(attempt, ref(target))

    protected.write_phase_continuation = staticmethod(write)


class Decision(RuntimeError):
    def __init__(self, question, refs=()):
        super().__init__(question)
        self.refs = list(refs)


def owned_register(process, registry, label):
    try:
        return registry.register(process, label, str(registry.raw))
    except Exception as exc:
        reaped = False
        try:
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=2)
            reaped = True
        finally:
            path = registry.raw / "registration-stop-unproven.json"
            save(
                path,
                {
                    "pid": process.pid,
                    "direct_child_reaped": reaped,
                    "stop_unproven": True,
                    "error": type(exc).__name__ + ": " + str(exc),
                },
            )
        raise Decision("Process registration/descendant stop unproven", [ref(path)])


class Execution:
    def __init__(self, policy_path, request_path, out):
        self.policy_path = Path(policy_path).resolve()
        self.request_path = Path(request_path).resolve()
        self.out = Path(out).resolve()
        self.policy_ref = ref(self.policy_path)
        self.p = load_policy(self.policy_path, self.policy_ref["sha256"])
        self.synthetic = self.p["mode"] == "dry_run"
        self.commands = []
        self.started = time.monotonic()
        self.oracle_summary = None
        self.prepared = False
        self.task = self.out / "task"
        self.state = self.out / "state"
        self.control = self.out / "control"
        self.capture = self.out / "private-provider-capture"
        self.python = str(Path(sys.executable).resolve())
        self.request = yaml.safe_load(self.request_path.read_text())
        needed = {"version", "request_id", "goal_id", "goal", "requirements_file", "acceptance"}
        if (
            not isinstance(self.request, dict)
            or not needed <= set(self.request)
            or set(self.request) - needed - {"dry_run_case"}
        ):
            raise ValueError("Exact D1 request fields required")
        if (
            type(self.request["version"]) is not int
            or self.request["version"] != 1
            or self.request["goal_id"] != "d1-summarize"
        ):
            raise ValueError("Unsupported D1 request")
        validate_slug(self.request["request_id"], "request_id")
        if (
            not isinstance(self.request["goal"], str)
            or not self.request["goal"].strip()
            or not isinstance(self.request["acceptance"], list)
            or not self.request["acceptance"]
            or any(not isinstance(x, str) or not x for x in self.request["acceptance"])
        ):
            raise ValueError("Explicit goal/acceptance required")
        self.sid = self.request["request_id"]
        self.case = self.request.get("dry_run_case", "normal")
        if (
            self.case
            not in (
                "normal",
                "rework",
                "provider-error",
                "oracle-error",
                "missing-receipt",
                "stderr-error",
                "rework-success",
                "rework-repeat",
                "rework-outside",
                "planning-question",
                "inspection-question",
                "inspection-missing-read",
                "report-question",
                "terminal-rejected",
                "terminal-provider-error",
                "terminal-denial",
                "terminal-tool-failure",
            )
            or not self.synthetic
            and "dry_run_case" in self.request
        ):
            raise ValueError("Synthetic request cannot enter live")
        self.requirements = Path(self.request["requirements_file"]).resolve()
        self.requirements.read_bytes()
        approved_oracle = reference(self.p["validation"]["oracle"], "oracle")
        self.oracle = Path(approved_oracle["path"]).resolve()
        if sha(self.oracle) != approved_oracle["sha256"]:
            raise ValueError("Oracle source hash mismatch")
        self.private = self.oracle.parent
        if (
            self.private.is_relative_to(self.out)
            or self.out.is_relative_to(self.private)
            or self.out.is_relative_to(ROOT)
            or ROOT.is_relative_to(self.out)
        ):
            raise ValueError("Code/run/private oracle scopes overlap")
        counter = Path(self.p["budget"]["counters_path"]).resolve()
        if (
            counter.is_relative_to(self.out)
            or counter.is_relative_to(ROOT)
            or counter.is_relative_to(self.private)
        ):
            raise ValueError("Persistent counter must be outside run/code/oracle")
        self.budgets = BudgetCounters(
            counter,
            "d1-summarize",
            self.out.name,
            self.p["approval"]["policy_sha256"],
            require_history=not self.synthetic,
        )
        if not self.synthetic:
            self.budgets.validate_history(self.p["budget"]["baseline_refs"])
        binary = self.p["live"]["binary"]
        if binary["path"] != BINARY or binary["sha256"] != CHECKSUM:
            raise ValueError("D1 uses the existing pinned authority only")
        self.pin = reference(binary.get("readiness_ref"), "pinned_readiness")
        pin = read_ref(self.pin)
        if not self.synthetic and (pin.get("test_author") or pin.get("synthetic")):
            raise ValueError("Synthetic readiness cannot enter live")
        configure_execution(self.pin)  # Actual unchanged gate; no metadata subprocess.
        self.identity = source()
        if not self.synthetic and self.identity["dirty"]:
            raise ValueError("Live requires a committed clean source")
        self.binding = {
            "source_sha256": self.identity["sha256"],
            "head": self.identity["head"],
            "policy": dict(self.policy_ref),
            "request": ref(self.request_path),
            "requirements": ref(self.requirements),
            "oracle": dict(approved_oracle, path=str(self.oracle)),
            "mode": self.p["mode"],
        }
        # The approval is the expectation; later host bytes never become a new baseline.
        if sha(self.oracle) != approved_oracle["sha256"]:
            raise ValueError("Oracle source hash mismatch during initialization")
        if ref(self.policy_path) != self.policy_ref:
            raise ValueError("Policy source hash changed during initialization")

    def check_policy(self):
        if ref(self.policy_path) != self.policy_ref:
            raise Decision("Signed policy source changed")

    def prepare(self):
        self.check_policy()
        self.out.parent.mkdir(parents=True, exist_ok=True)
        lockpath = self.out.parent / (self.out.name + ".executor-lock")
        if lockpath.resolve() == self.budgets.path.resolve():
            raise ValueError("Counter/run lock scopes overlap")
        self.run_lock = lockpath.open("a+")
        try:
            fcntl.flock(self.run_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.run_lock.close()
            raise Decision("Run already active; no duplicate controller")
        if self.out.exists():
            if (
                not (self.out / "manifest.json").is_file()
                or json.loads((self.out / "manifest.json").read_text())["binding"] != self.binding
            ):
                raise Decision("Existing output is not the same bound run")
            self.started = (
                time.monotonic()
                - (
                    datetime.now(timezone.utc)
                    - datetime.fromisoformat(
                        json.loads((self.out / "manifest.json").read_text())["started_utc"]
                    )
                ).total_seconds()
            )
            self.prepared = True
        else:
            self.out.mkdir()
            self.task.mkdir()
            self.state.mkdir()
            self.control.mkdir()
            (self.out / "cli").mkdir()
            (self.task / "REQUIREMENTS.md").write_bytes(self.requirements.read_bytes())
            save(
                self.out / "manifest.json",
                {
                    "binding": self.binding,
                    "source": self.identity,
                    "started_utc": datetime.now(timezone.utc).isoformat(),
                },
            )
            self.prepared = True
        self.budgets.path.parent.mkdir(parents=True, exist_ok=True)
        self.budgets.initialize(self.p["budget"]["baseline_refs"])
        self.fake = None
        if self.synthetic:
            fake = self.control / "synthetic-provider"
            if not fake.exists():
                fixture = ROOT / "tests/fixtures/executor_run_fake.py"
                scenario = ROOT / "tests/fixtures/executor_run_scenario.json"
                template = (
                    fixture.read_text()
                    .replace("__SCENARIO_DATA__", repr(json.loads(scenario.read_text())))
                    .replace("__FIXTURE_CASE__", repr(self.case))
                )
                header = (
                    '#!/bin/sh\n""":"\nunset KJ_BRIDGE_CONFIG PYTHONPATH\nexec '
                    + shlex.quote(self.python)
                    + ' -I -B "$0" "$@"\n":"""\n'
                )
                fake.write_text(header + template)
                fake.chmod(0o700)
                save(
                    self.control / "synthetic-source.json",
                    {
                        "test_author": True,
                        "fixture": ref(fixture),
                        "scenario": ref(scenario),
                        "binary": ref(fake),
                    },
                )
            self.fake = fake
            account = self.control / "synthetic-account.json"
            if not account.exists():
                save(
                    account, {"test_author": True, "oauthAccount": {"hasExtraUsageEnabled": False}}
                )
            self.account = account
        else:
            self.account = Path.home() / ".claude.json"

    def check_budget(self):
        s = self.budgets.snapshot()
        b = self.p["budget"]
        if s["pending"]:
            raise Decision("Unresolved provider reservation; no replay")
        remaining = min(
            b["per_run_sessions"] - s["run"],
            b["per_goal_sessions"] - s["goal"],
            b["total_sessions"] - s["total"],
        )
        if remaining <= 0:
            raise Decision("Provider session budget exhausted")
        return remaining

    def process(self, argv, folder, *, cwd, env=None, timeout=None):
        folder.mkdir(parents=True, exist_ok=False)
        g = GroupRegistry(folder)
        save(folder / "invocation.json", {"argv": argv, "cwd": str(cwd)})
        with (folder / "stdout.txt").open("x") as out, (folder / "stderr.txt").open("x") as err:
            p = subprocess.Popen(
                argv,
                cwd=cwd,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=err,
                text=True,
                start_new_session=True,
                env=env,
            )
            row = owned_register(p, g, "executor-owned-process")
            stopped = False
            timed_out = False
            try:
                p.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
            finally:
                stopped = g.stop(row, "executor-finally", p)
        save(
            folder / "result.json",
            {
                "pid": p.pid,
                "exit": p.returncode,
                "stopped": stopped,
                "timed_out": timed_out,
                "group": row,
            },
        )
        stdout = (folder / "stdout.txt").read_text()
        stderr = (folder / "stderr.txt").read_text()
        if not stopped or timed_out or p.returncode != 0 or stderr:
            raise Decision(
                "Process failed, stderr present or stop unproven",
                [ref(folder / "result.json"), ref(folder / "stderr.txt")],
            )
        return stdout

    def observe_auth(self):
        self.check_policy()
        self.check_budget()
        max_environment(os.environ)
        folder = self.out / ("auth-" + uuid.uuid4().hex)
        folder.mkdir()
        (folder / "runtime-scratch").mkdir()
        settings = folder / "settings.json"
        save(
            settings,
            {
                "env": {"DISABLE_AUTOUPDATER": "1", "DISABLE_UPDATES": "1"},
                "cleanupPeriodDays": 999999,
            },
        )
        binary = self.fake if self.synthetic else Path(self.p["live"]["binary"]["path"])
        native = (
            self.control / "sessions" if self.synthetic else Path.home() / ".claude/session-env"
        ) / str(uuid.uuid4())
        profile = build(
            folder,
            self.task,
            self.task,
            native,
            bindings=[settings],
            trusted_code=[binary] if self.synthetic else [],
            binary=binary,
            writes=[],
            network=False,
        )
        sb = folder / "auth.sb"
        sb.write_text(profile)
        argv = [
            "/usr/bin/sandbox-exec",
            "-f",
            str(sb),
            str(binary),
            "--setting-sources",
            "",
            "--settings",
            str(settings),
            "auth",
            "status",
        ]
        process_dir = folder / "process"
        process_dir.mkdir()
        registry = GroupRegistry(process_dir)
        save(
            process_dir / "invocation.json",
            {"argv": argv, "cwd": str(self.task), "raw_identity_fields_saved": False},
        )
        p = subprocess.Popen(
            argv,
            cwd=self.task,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
            env={**os.environ, "DISABLE_AUTOUPDATER": "1", "DISABLE_UPDATES": "1"},
        )
        owned = owned_register(p, registry, "readonly-auth-status")
        timed_out = False
        try:
            text, err = p.communicate(timeout=min(20, self.p["limits"]["per_call_seconds"]))
        except subprocess.TimeoutExpired:
            timed_out = True
            registry.stop(owned, "readonly-auth-timeout", p)
            text, err = p.communicate(timeout=2)
        finally:
            stopped = registry.stop(owned, "readonly-auth-finally", p)
        raw_hash = hashlib.sha256(text.encode()).hexdigest()
        try:
            filtered = {
                k: json.loads(text).get(k)
                for k in ["loggedIn", "authMethod", "subscriptionType", "apiProvider"]
            }
        except ValueError:
            filtered = {}
        save(
            process_dir / "stdout-filtered.json",
            {"fields": filtered, "stdout_sha256": raw_hash, "bytes": len(text.encode())},
        )
        save(
            process_dir / "stderr-metadata.json",
            {"bytes": len(err.encode()), "sha256": hashlib.sha256(err.encode()).hexdigest()},
        )
        save(
            process_dir / "result.json",
            {
                "pid": p.pid,
                "exit": p.returncode,
                "stopped": stopped,
                "timed_out": timed_out,
                "group": owned,
            },
        )
        if p.returncode != 0 or not stopped or timed_out or err:
            raise Decision(
                "Readonly auth status failed or stop unproven", [ref(process_dir / "result.json")]
            )
        raw = json.loads(text)
        auth = {
            k: raw.get(k) for k in ["loggedIn", "authMethod", "subscriptionType", "apiProvider"]
        }
        if not self.synthetic and (raw.get("test_author") or raw.get("synthetic")):
            raise Decision("Synthetic auth cannot enter live")
        extra = (
            json.loads(self.account.read_text()).get("oauthAccount", {}).get("hasExtraUsageEnabled")
        )
        status = {
            "utc": datetime.now(timezone.utc).isoformat(),
            "status": "PASS",
            "exit": 0,
            "owned_group_stopped": True,
            "auth_status": auth,
            "extra_usage": {"hasExtraUsageEnabled": extra},
            "stdout_sha256": hashlib.sha256(text.encode()).hexdigest(),
            "raw_identity_fields_saved": False,
            "synthetic": self.synthetic,
        }
        save(folder / "status.json", status)
        route = {
            "status": "PASS",
            "auth_preserved": True,
            "binary_sha256": self.p["live"]["binary"]["sha256"],
            "oauth_status_receipt": ref(folder / "status.json"),
            "synthetic": self.synthetic,
        }
        save(folder / "route.json", route)
        max_route(
            ref(folder / "route.json"),
            self.p["live"]["binary"]["sha256"],
            self.p["auth"]["max_age_minutes"],
        )
        self.route = ref(folder / "route.json")
        return self.route

    def configure(self):
        self.check_policy()
        models = {
            "wire-" + role: self.p["live"]["models"][role] for role in ["cto", "lead", "member"]
        }
        cfg = {
            "candidate": str(ROOT),
            "candidate_sha256": self.identity["sha256"],
            "task": str(self.task),
            "oracle_private": str(self.private),
            "oracle_canary": self.p["validation"]["oracle"]["sha256"],
            "binary": self.p["live"]["binary"]["path"],
            "binary_sha256": self.p["live"]["binary"]["sha256"],
            "models": models,
            "account_config_path": str(self.account),
            "session_env_root": str(self.control / "sessions"),
            "policy_ref": dict(self.policy_ref),
            "goal_id": "d1-summarize",
            "run_id": self.out.name,
        }
        if self.synthetic:
            cfg.update(dry_run_binary=str(self.fake), dry_run_binary_sha256=sha(self.fake))
        config = self.control / ("bridge-" + uuid.uuid4().hex + ".json")
        save(config, cfg)
        self.config = config
        native = {
            "user_authority": True,
            "failure_policy": "strict",
            "budget_mode": "overall",
            "limits": {
                "max_dispatches": self.p["budget"]["per_run_sessions"],
                "max_minutes": max(1, self.p["limits"]["overall_seconds"] // 60),
            },
            "actors": [],
        }
        for role, caps in [
            ("cto", ["review"]),
            ("lead", ["team-lead", "python", "review"]),
            ("member", ["python"]),
        ]:
            adapter = {
                "kind": "cli",
                "enabled": True,
                "provider": "claude",
                "cli_policy": "pinned_readiness",
                "billing_mode": "oauth_max",
                "binary": cfg["binary"],
                "model": models["wire-" + role],
                "pinned_readiness": self.pin,
                "oauth_route": self.route,
                "oauth_status_max_age_minutes": self.p["auth"]["max_age_minutes"],
                "timeout_seconds": self.p["limits"]["per_call_seconds"],
                "allowed_tools": ["Read", "Write"],
            }
            native["actors"].append(
                {
                    "peer": "wire-" + role,
                    "roles": [role],
                    "tier": "small" if role == "member" else "judgment",
                    "available": True,
                    "remaining_minutes": native["limits"]["max_minutes"],
                    "capabilities": caps,
                    "adapter": adapter,
                }
            )
        native["actors"].append(
            {
                "peer": "executor-inbox",
                "roles": ["user"],
                "tier": "judgment",
                "available": True,
                "remaining_minutes": native["limits"]["max_minutes"],
                "capabilities": [],
                "tools": [],
            }
        )
        policy = self.control / ("native-policy-" + uuid.uuid4().hex + ".json")
        save(policy, native)
        self.native_policy = policy
        with (self.out / "config-bindings.jsonl").open("a") as f:
            f.write(json.dumps({"bridge": ref(config), "native_policy": ref(policy)}) + "\n")
            f.flush()
            os.fsync(f.fileno())

    def cli(self, args, *, terminal_report=False):
        if time.monotonic() - self.started >= self.p["limits"]["overall_seconds"]:
            raise Decision("Overall policy deadline")
        if (
            source()["sha256"] != self.identity["sha256"]
            or ref(self.policy_path) != self.binding["policy"]
        ):
            raise Decision("Source or signed policy changed")
        env = {
            **os.environ,
            "KARAJAN_STATE_ROOT": str(self.state),
            "PYTHONDONTWRITEBYTECODE": "1",
            "DISABLE_AUTOUPDATER": "1",
            "DISABLE_UPDATES": "1",
            "KJ_BRIDGE_CONFIG": str(self.config),
            "PYTHONPATH": os.pathsep.join(
                [str(ROOT / "executor/bridge"), str(Path(yaml.__file__).resolve().parents[1])]
            ),
        }
        index = len(list((self.out / "cli").iterdir())) + 1
        folder = self.out / "cli" / f"{index:04d}"
        # A fresh process for every public CLI call. Refuse to enter orchctl if
        # startup did not install the exact bridge; never fall through to live Popen.
        guard = "import sys,subprocess,runpy;from pathlib import Path;entry=Path(sys.argv[1]).resolve();assert subprocess.Popen.__name__=='Protected' and Path(subprocess.Popen.__init__.__code__.co_filename).resolve()==entry.parent/'executor/bridge/provider_bridge_core.py','Expected bridge not installed';sys.path.insert(0,str(entry.parent));from executor.run import install_continuation_writer;install_continuation_writer(subprocess.Popen);sys.argv=sys.argv[1:];runpy.run_path(str(entry),run_name='__main__')"
        argv = [self.python, "-B", "-c", guard, str(ROOT / "orchctl"), *args]
        self.commands.append(
            {
                "argv": argv,
                "public_entrypoint": str(ROOT / "orchctl"),
                "execution": "fresh-process-public-cli-with-startup-assertion",
                "evidence": str(folder),
            }
        )
        try:
            return self.process(
                argv,
                folder,
                cwd=self.task,
                env=env,
                timeout=max(
                    0.1, self.p["limits"]["overall_seconds"] - (time.monotonic() - self.started)
                ),
            )
        except Decision:
            expected = [
                "host",
                "step",
                self.sid,
                "--turn",
                "cto-final-report",
                "--by",
                "wire-cto",
                "--allow-live",
            ]
            if not terminal_report or args != expected:
                raise
            result = json.loads(read_evidence(ref(folder / "result.json")))
            stderr = read_evidence(ref(folder / "stderr.txt"))
            stdout = read_evidence(ref(folder / "stdout.txt")).decode()
            if (
                type(result.get("exit")) is not int
                or result["exit"] != 2
                or result.get("stopped") is not True
                or result.get("timed_out") is not False
                or stderr
            ):
                raise
            turn = self.read_state()["turns"].get("cto-final-report")
            decoded = yaml.safe_load(stdout)
            if (
                not isinstance(turn, dict)
                or turn.get("state") != "rejected"
                or not isinstance(decoded, dict)
                or any(
                    decoded.get(k) != turn.get(k)
                    for k in ["id", "attempt_id", "actor", "scope", "state"]
                )
            ):
                raise
            observation = self.terminal_report_observation(turn)
            save(
                folder / "terminal-application-observation.json",
                {
                    "classification": "native application rejected; provider/lifecycle verified",
                    "process_result": ref(folder / "result.json"),
                    "stdout": ref(folder / "stdout.txt"),
                    "stderr": ref(folder / "stderr.txt"),
                    "terminal": observation,
                },
            )
            return stdout

    def read_state(self):
        return yaml.safe_load(
            (self.state / "runtime/host-sessions" / (self.sid + ".yaml")).read_text()
        )

    def ledger(self):
        path = self.out / "provider-ledger.jsonl"
        rows = [json.loads(x) for x in path.read_text().splitlines() if x]
        validate_ledger(
            rows,
            self.capture,
            self.identity["sha256"],
            limits={
                "per_run_sessions": self.p["budget"]["per_run_sessions"],
                "per_call_seconds": self.p["limits"]["per_call_seconds"],
            },
            require_real=not self.synthetic,
        )
        for start in [r for r in rows if r["event"] == "start"]:
            attempts = list((self.state / "runtime/cto-invocations").glob(start["attempt"] + "-*"))
            if len(attempts) != 1:
                raise Decision("Native capture missing/ambiguous")
            for name in ["stdout.log", "stderr.log"]:
                p = attempts[0] / name
                data = p.read_bytes()
                if name == "stderr.log" and data:
                    raise Decision("Provider stderr present", [ref(p)])
        return rows

    def run_oracle(self):
        if sha(self.oracle) != self.binding["oracle"]["sha256"]:
            raise Decision("Oracle source drift before execution", [ref(self.oracle)])
        rows = self.ledger()
        target = self.task / "summarize.py"
        if not target.is_file() or not any(
            r.get("event") == "worker-artifact" and r.get("sha256") == sha(target) for r in rows
        ):
            raise Decision("Missing actual worker Write receipt")
        folder = self.out / ("oracle-" + uuid.uuid4().hex)
        text = self.process(
            [self.python, "-I", "-B", str(self.oracle), str(self.task)],
            folder,
            cwd=self.private,
            timeout=self.p["limits"]["per_call_seconds"],
        )
        if sha(self.oracle) != self.binding["oracle"]["sha256"]:
            raise Decision("Oracle source drift after execution", [ref(self.oracle)])
        result = json.loads(text)
        if (
            set(result) != {"status", "candidate_sha256", "count"}
            or result["status"] != "PASS"
            or result["candidate_sha256"] != sha(target)
            or type(result["count"]) is not int
            or result["count"] < 1
        ):
            raise Decision("Unbound oracle result")
        self.oracle_summary = result
        stdout = self.out / "oracle-stdout.txt"
        if stdout.exists():
            if stdout.read_text() != text:
                raise Decision("Existing oracle evidence changed")
        else:
            stdout.write_text(text)
        receipt = self.task / ".validation/receipt.json"
        receipt.parent.mkdir(exist_ok=True)
        if receipt.exists():
            if json.loads(receipt.read_text()) != result:
                raise Decision("Existing public oracle receipt changed")
        else:
            save(receipt, result)
        ready = self.out / "oracle-ready-input.json"
        binding = {
            "receipt_path": str(receipt),
            "receipt_sha256": sha(receipt),
            "candidate_sha256": sha(target),
            "oracle_stdout_sha256": sha(stdout),
        }
        if not ready.exists():
            save(ready, binding)
        elif json.loads(ready.read_text()) != binding:
            raise Decision("Oracle ready binding changed")

    def rework_step(self, turn, action, team):
        state = self.read_state()
        for previous in state.get("turns", {}).values():
            require_completed(previous)
        if state.get("status") in ("needs_user", "needs_cto", "stopped"):
            raise Decision("Native decision/stop pending")
        if turn not in state.get("turns", {}):
            self.check_budget()
            self.cli(
                [
                    "host",
                    "step",
                    self.sid,
                    "--turn",
                    turn,
                    "--by",
                    "wire-lead",
                    "--team",
                    team,
                    "--allow-live",
                ]
            )
        actual = self.read_state()["turns"].get(turn)
        require_completed(actual)
        self.ledger()
        if actual["proposal"]["action"] != action:
            raise Decision("Unexpected native rework action; no automatic correction calls")
        return actual

    def member_rework(self, review, team):
        while review["proposal"]["arguments"].get("accept") is False:
            if self.p["retry"]["member_rework_max"] == 0:
                raise Decision(
                    REWORK_QUESTION,
                    [ref(self.state / "runtime/host-sessions" / (self.sid + ".yaml"))],
                )
            hid = review["proposal"]["arguments"]["handoff"]
            trail = []
            seen = set()
            while hid:
                if hid in seen:
                    raise Decision("Native rework lineage cycle")
                seen.add(hid)
                validate_slug(hid, "rework handoff")
                path = self.state / "handoffs" / (hid + ".yaml")
                child = yaml.safe_load(path.read_text())
                inspection = child.get("internal_review") or {}
                if inspection.get("outcome") != "rework" or not inspection.get(
                    "inspection", {}
                ).get("findings"):
                    raise Decision("Native independent rework findings missing", [ref(path)])
                marker = child["execution"]["hierarchy"]
                if marker.get("owned_files") != ["summarize.py"] or marker.get("team") != team:
                    raise Decision("Unsupported rework ownership", [ref(path)])
                causes = tuple(
                    sorted(
                        (f["requirement"], "summarize.py", f["id"])
                        for f in inspection["inspection"]["findings"]
                    )
                )
                trail.append(
                    {
                        "handoff": hid,
                        "path": path,
                        "depth": marker["rework_depth"],
                        "causes": causes,
                    }
                )
                hid = (child.get("rework") or {}).get("source_handoff")
            current = trail[0]
            streak = 0
            for prior in trail:
                if prior["causes"] != current["causes"]:
                    break
                streak += 1
            if streak >= self.p["retry"]["same_cause_consecutive_max"]:
                raise Decision(
                    "Same cause consecutive rework limit reached",
                    [ref(p["path"]) for p in trail[:streak]],
                )
            if current["depth"] >= self.p["retry"]["member_rework_max"]:
                raise Decision("Member rework policy limit reached", [ref(current["path"])])
            cycle = current["depth"] + 1
            self.rework_step("lead-rework-delegate-" + str(cycle), "delegate", team)
            self.rework_step("lead-rework-execute-" + str(cycle), "execute", team)
            review = self.rework_step("lead-rework-review-" + str(cycle), "review", team)
        return review

    def terminal_report_observation(self, turn, *, record=True):
        """Final presentation application is optional; execution safety is not."""
        if (
            not isinstance(turn, dict)
            or turn.get("id") != "cto-final-report"
            or turn.get("actor") != "wire-cto"
            or turn.get("scope") != "cto"
            or turn.get("team") is not None
            or turn.get("state") not in ("applied", "rejected")
            or turn.get("stop_unproven")
            or turn.get("budget_exhaustion")
        ):
            raise Decision("Terminal report outcome missing, unsafe or uncertain")
        for name, previous in self.read_state().get("turns", {}).items():
            if name != "cto-final-report":
                require_completed(previous)
        observation = turn.get("adapter_observation") or {}
        descendants = observation.get("descendants") or {}
        if (
            observation.get("status") != "success"
            or type(observation.get("exit_code")) is not int
            or observation["exit_code"] != 0
            or observation.get("attempt_id") != turn.get("attempt_id")
            or observation.get("timed_out")
            or observation.get("stop_unproven")
            or descendants.get("observed") is not True
            or descendants.get("remaining") != []
            or descendants.get("final_sample") != "ok"
        ):
            raise Decision("Terminal provider failure or descendant stop unproven")
        if turn["state"] == "applied":
            require_completed(turn)
        elif (
            turn.get("result") is not None
            or not isinstance(turn.get("rejection"), dict)
            or turn["rejection"].get("attempt_id") != turn["attempt_id"]
        ):
            raise Decision("Ambiguous rejected terminal application")
        ledger = self.ledger()
        starts = [r for r in ledger if r["event"] == "start" and r["attempt"] == turn["attempt_id"]]
        ends = [r for r in ledger if r["event"] == "finish" and r["attempt"] == turn["attempt_id"]]
        if (
            len(starts) != 1
            or len(ends) != 1
            or ends[0].get("success") is not True
            or ends[0].get("stopped") is not True
            or self.budgets.snapshot()["pending"]
        ):
            raise Decision("Terminal provider completion or reservation unproven")
        proposal = turn.get("proposal") or turn.get("public_proposal") or {}
        value = {
            "turn": "cto-final-report",
            "state": turn["state"],
            "error": turn.get("error"),
            "attempt_id": turn["attempt_id"],
            "action": proposal.get("action"),
            "application_required_for_acceptance": False,
            "provider_finish": ends[0],
            "native_adapter_observation": observation,
            "rejection": turn.get("rejection"),
        }
        if record:
            folder = self.out / "terminal-observations"
            folder.mkdir(exist_ok=True)
            path = folder / (turn["attempt_id"] + ".json")
            if path.exists():
                if read_ref(ref(path)) != value:
                    raise Decision("Terminal observation changed")
            else:
                save(path, value)
        return value

    def final_native_result(self, state, turn, *, existing=False, record=True):
        terminal = self.terminal_report_observation(turn, record=record)
        if self.advisory_terminal(turn):
            self.publish_advisory(turn)
        receipt = ready_receipt(self.task, self.out)
        if not receipt:
            raise Decision("Current oracle acceptance evidence missing or stale")
        self.oracle_summary = json.loads((self.task / ".validation/receipt.json").read_text())
        ledger = self.ledger()
        evaluation = state["turns"].get(self.phase_turn("cto-evaluate"))
        require_completed(evaluation)
        if not any(
            r.get("event") == "review-read"
            and r.get("attempt") == evaluation["attempt_id"]
            and r.get("phase") == "cto-evaluate"
            and r.get("artifact_sha256") == receipt["candidate_sha256"]
            and r.get("oracle_receipt_sha256") == receipt["sha256"]
            for r in ledger
        ):
            raise Decision("Current CTO code/oracle receipt Read proof missing")
        report = yaml.safe_load(self.cli(["org", "report", state["root_room"]]))
        if (
            report.get("accepted") is not True
            or report.get("evidence_current") is not True
            or report.get("issues")
        ):
            raise Decision("Native final acceptance missing/stale")
        if record and not (self.out / "native-final-report.json").exists():
            save(self.out / "native-final-report.json", report)
        result = {
            "status": "DRY_RUN_ACCEPTED" if self.synthetic else "ACCEPTED",
            "accepted": True,
            "oracle": self.oracle_summary,
            "terminal_turn_state": terminal["state"],
            "terminal_action": terminal["action"],
            "terminal_error": terminal["error"],
            "terminal_observation": terminal,
            "advisories": getattr(self, "advisory_refs", []),
        }
        if existing:
            result["existing"] = True
        return result

    def execute(self):
        self.prepare()
        waiting = self.consume_inbox()
        if waiting is not None:
            return waiting
        self.native_pause()
        receipt = ready_receipt(self.task, self.out)
        if receipt:
            self.oracle_summary = json.loads((self.task / ".validation/receipt.json").read_text())
        statepath = self.state / "runtime/host-sessions" / (self.sid + ".yaml")
        terminal = self.phase_turn("cto-final-report")
        if statepath.exists() and terminal in self.read_state().get("turns", {}):
            bindings = [
                json.loads(x)
                for x in (self.out / "config-bindings.jsonl").read_text().splitlines()
                if x
            ]
            bound = bindings[-1]
            read_ref(bound["bridge"])
            self.config = Path(bound["bridge"]["path"])
            state = self.read_state()
            return self.final_native_result(state, state["turns"][terminal], existing=True)
        self.observe_auth()
        self.configure()
        if not statepath.exists():
            if list(self.state.iterdir()):
                raise Decision("Prepared native state has no matching session")
            self.cli(["init"])
            for role, kind, caps in [
                ("cto", "reviewer", "review"),
                ("lead", "worker", "team-lead,python,review"),
                ("member", "worker", "python"),
            ]:
                self.cli(
                    [
                        "peer",
                        "add",
                        "wire-" + role,
                        "--type",
                        kind,
                        "--name",
                        "wire-" + role,
                        "--cwd",
                        str(self.task),
                        "--capabilities",
                        caps,
                    ]
                )
            self.cli(
                [
                    "peer",
                    "add",
                    "executor-inbox",
                    "--type",
                    "specialist",
                    "--name",
                    "executor-inbox",
                    "--cwd",
                    str(self.task),
                    "--capabilities",
                    "",
                ]
            )
            seed = self.control / "request.json"
            save(
                seed,
                {
                    "request_id": self.sid,
                    "cwd": str(self.task),
                    "message": self.request["goal"]
                    + "\n"
                    + (self.task / "REQUIREMENTS.md").read_text(),
                    "constraints": self.request["acceptance"],
                },
            )
            self.cli(
                [
                    "host",
                    "prepare",
                    "--file",
                    str(seed),
                    "--policy",
                    str(self.native_policy),
                    "--by",
                    "wire-cto",
                ]
            )
        phases = [
            ("cto-plan", "wire-cto", "prepare"),
            ("lead-allocation", "wire-lead", "allocation-review"),
            ("lead-delegate", "wire-lead", "delegate"),
            ("lead-execute", "wire-lead", "execute"),
            ("lead-review", "wire-lead", "review"),
            ("lead-submit", "wire-lead", "submit"),
            ("cto-evaluate", "wire-cto", "evaluate"),
            ("cto-final-report", "wire-cto", "report"),
        ]
        team = None
        for phase, actor, action in phases:
            self.phase = phase
            turn = self.phase_turn(phase)
            self.active_turn = turn
            state = self.read_state()
            for previous in state.get("turns", {}).values():
                require_completed(previous)
            if state.get("status") in ("needs_user", "needs_cto", "stopped"):
                raise Decision("Native decision/stop pending")
            if actor == "wire-lead" and team is None:
                report = yaml.safe_load(self.cli(["org", "report", state["root_room"]]))
                if len(report.get("teams", {})) != 1:
                    raise Decision("Unsupported non-single-team assignment")
                team, assigned = next(iter(report["teams"].items()))
                if assigned["lead"] != actor:
                    raise Decision("Native lead differs from D1 profile")
            if turn not in state.get("turns", {}):
                self.check_budget()
                self.cli(
                    [
                        "host",
                        "step",
                        self.sid,
                        "--turn",
                        turn,
                        "--by",
                        actor,
                        *(["--team", team] if actor == "wire-lead" else []),
                        "--allow-live",
                    ],
                    terminal_report=phase == "cto-final-report",
                )
            actual = self.read_state()["turns"].get(turn)
            if phase == "cto-final-report":
                return self.final_native_result(self.read_state(), actual)
            require_completed(actual)
            self.ledger()
            proposal = actual["proposal"]
            if proposal["action"] != action:
                raise Decision("Unexpected native action; no automatic correction calls")
            if action == "review" and proposal["arguments"].get("accept") is False:
                self.member_rework(actual, team)
            if action == "evaluate" and proposal["arguments"].get("rework_team"):
                raise Decision(REWORK_QUESTION, [ref(statepath)])
            if (
                phase == "lead-execute"
                and self.p["retry"]["member_rework_max"] == 0
                and self.oracle_summary is None
            ):
                self.run_oracle()
            if (
                phase == "lead-review"
                and self.p["retry"]["member_rework_max"] > 0
                and self.oracle_summary is None
            ):
                self.run_oracle()
            if (
                self.oracle_summary
                and sha(self.task / "summarize.py") != self.oracle_summary["candidate_sha256"]
            ):
                raise Decision("Artifact changed after oracle")
            if phase == "cto-evaluate":
                rows = self.ledger()
                receipt = self.task / ".validation/receipt.json"
                if not any(
                    r.get("event") == "review-read"
                    and r.get("phase") == "cto-evaluate"
                    and r.get("attempt") == actual["attempt_id"]
                    and r.get("artifact_sha256") == sha(self.task / "summarize.py")
                    and r.get("oracle_receipt_sha256") == sha(receipt)
                    for r in rows
                ):
                    raise Decision(
                        "Current CTO code/oracle receipt Read proof missing",
                        [ref(self.out / "provider-ledger.jsonl"), ref(receipt)],
                    )
        raise Decision("Final report turn was not observed")

    def native_pause(self):
        path = self.state / "runtime/host-sessions" / (self.sid + ".yaml")
        if not path.exists():
            return
        state = self.read_state()
        if not state.get("root_room"):
            return
        root = yaml.safe_load(
            (self.state / "rooms" / state["root_room"] / "state.yaml").read_text()
        )["context"]["organization"]
        if root["status"] == "needs_user":
            remaining = [
                phase
                for phase in [
                    "cto-plan",
                    "lead-allocation",
                    "lead-delegate",
                    "lead-execute",
                    "lead-review",
                    "lead-submit",
                    "cto-evaluate",
                    "cto-final-report",
                ]
                if phase not in state["turns"]
            ]
            self.phase = remaining[0] if remaining else None
            self.active_turn = self.phase
            raise Decision("Native user question pending")

    def inbox_files(self):
        folder = self.out / "decisions"
        if folder.is_symlink():
            raise Decision("Decision inbox cannot be a symlink")
        folder.mkdir(exist_ok=True)
        return folder

    def phase_turn(self, phase):
        turn = phase
        seen = set()
        receipts = [json.loads(p.read_text()) for p in self.inbox_files().glob("*.consumed.json")]
        while True:
            matches = [
                {**r, **r["followups"][phase]}
                for r in receipts
                if phase in r.get("followups", {})
                and r["followups"][phase]["previous_turn"] == turn
            ]
            if not matches:
                return turn
            if len(matches) != 1 or turn in seen:
                raise Decision("Ambiguous decision continuation")
            seen.add(turn)
            row = matches[0]
            packet = read_ref(row["decision_ref"])
            observed = row["native"]
            root = yaml.safe_load(
                (self.state / "rooms" / observed["room"] / "state.yaml").read_text()
            )["context"]["organization"]
            event = next(
                (e for e in root["events"] if e["id"] == observed["resumed_event"]["id"]), None
            )
            directive = next(
                (d for d in root["user_directives"] if d["id"] == observed["directive_id"]), None
            )
            if (
                packet["binding"] != self.binding
                or event != observed["resumed_event"]
                or not directive
                or directive.get("input_source") != observed["source"]
            ):
                raise Decision("Consumed answer native proof changed")
            turn = row["followup"]

    def advisory_terminal(self, turn):
        if (
            not isinstance(turn, dict)
            or turn.get("state") != "applied"
            or turn.get("actor") != "wire-cto"
            or turn.get("scope") != "cto"
            or turn.get("error")
            or turn.get("proposal", {}).get("action") != "escalate"
        ):
            return None
        state = self.read_state()
        root = yaml.safe_load(
            (self.state / "rooms" / state["root_room"] / "state.yaml").read_text()
        )["context"]["organization"]
        result = turn.get("result", {})
        decision = result.get("decision", {})
        item = next(
            (d for d in root.get("decisions", []) if d.get("event_id") == decision.get("event_id")),
            None,
        )
        event = next((e for e in root["events"] if e["id"] == decision.get("event_id")), None)
        if (
            root["status"] != "accepted"
            or root.get("pending_question")
            or result.get("status") != "accepted"
            or item != decision
            or not item
            or item.get("target") != "user"
            or item.get("by") != "wire-cto"
            or item.get("advisory") is not True
            or item.get("post_acceptance") is not True
        ):
            return None
        if (
            not event
            or event["kind"] != "decision_required"
            or event["actor"] != "wire-cto"
            or event.get("details", {}).get("target") != "user"
            or event["details"].get("advisory") is not True
            or event["details"].get("post_acceptance") is not True
        ):
            return None
        return {
            "room": state["root_room"],
            "decision": item,
            "event": event,
            "turn": {
                "id": turn["id"],
                "attempt_id": turn["attempt_id"],
                "actor": turn["actor"],
                "scope": turn["scope"],
                "state": turn["state"],
                "proposal": turn["proposal"],
                "result": result,
            },
        }

    def publish_advisory(self, turn):
        native = self.advisory_terminal(turn)
        if not native:
            raise Decision("Final-report question lacks native post-acceptance advisory proof")
        folder = self.inbox_files()
        identity = {
            "binding": self.binding,
            "kind": "post-acceptance-advisory",
            "event": native["event"]["id"],
            "turn": turn["id"],
        }
        ident = hashlib.sha256(
            json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()[:32]
        path = folder / (ident + ".json")
        if not path.exists():
            evidence = folder / (ident + ".evidence")
            evidence.mkdir()
            facts = evidence / "native.json"
            save(facts, native)
            started = datetime.fromisoformat(
                json.loads((self.out / "manifest.json").read_text())["started_utc"]
            )
            packet = {
                "version": 1,
                "run": str(self.out),
                "session": self.sid,
                "id": ident,
                "status": "advisory",
                "question": native["decision"]["reason"],
                "options": [],
                "evidence_refs": [ref(facts)],
                "deadline": (
                    started + timedelta(seconds=self.p["limits"]["overall_seconds"])
                ).isoformat(),
                "binding": self.binding,
                "native": native,
                "phase": "cto-final-report",
                "previous_turn": turn["id"],
                "resumable": False,
                "requires_new_goal": False,
                "advisory": True,
                "post_acceptance": True,
                "answer_expected": False,
            }
            save(path, packet)
            save(
                folder / (ident + ".published.json"),
                {"packet_ref": ref(path), "binding": self.binding},
            )
        published = read_ref(ref(folder / (ident + ".published.json")))
        packet = read_ref(published["packet_ref"])
        if (
            packet["native"] != native
            or packet["binding"] != self.binding
            or published["packet_ref"] != ref(path)
        ):
            raise Decision("Published advisory evidence changed")
        self.advisory_refs = getattr(self, "advisory_refs", [])
        if ref(path) not in self.advisory_refs:
            self.advisory_refs.append(ref(path))
        return ref(path)

    def observe_advisory_answer(self, path, published, packet):
        if (
            published["packet_ref"] != ref(path)
            or packet["binding"] != self.binding
            or published["binding"] != self.binding
            or packet.get("post_acceptance") is not True
            or packet.get("answer_expected") is not False
            or packet.get("resumable") is not False
            or packet.get("status") != "advisory"
        ):
            raise Decision("Invalid advisory publication")
        turn = self.read_state()["turns"].get(packet["previous_turn"])
        native = self.advisory_terminal(turn)
        if not native or packet["native"] != native:
            raise Decision("Advisory native proof changed")
        for item in packet["evidence_refs"]:
            read_evidence(item)
        self.advisory_refs = getattr(self, "advisory_refs", [])
        if ref(path) not in self.advisory_refs:
            self.advisory_refs.append(ref(path))
        answer_path = path.with_name(path.stem + ".answer.json")
        if answer_path.exists():
            submitted = ref(answer_path)
            raw = read_evidence(submitted)
            archive = self.out / "answer-observations"
            archive.mkdir(exist_ok=True)
            copy = archive / (submitted["sha256"] + ".json")
            if copy.exists():
                read_evidence({"path": str(copy), "sha256": submitted["sha256"]})
            else:
                with copy.open("xb") as f:
                    f.write(raw)
                    f.flush()
                    os.fsync(f.fileno())
            observed = path.with_name(path.stem + ".ignored-" + submitted["sha256"] + ".json")
            if not observed.exists():
                save(
                    observed,
                    {
                        "decision_ref": ref(path),
                        "submitted_answer_ref": submitted,
                        "answer_ref": ref(copy),
                        "ignored": True,
                        "reason": "post-acceptance advisory; answer_expected=false",
                        "native_applied": False,
                    },
                )

    def publish_decision(self, result):
        if result.get("status") != "decision_required":
            return result
        if getattr(self, "pending_packet_ref", None):
            packet = read_ref(self.pending_packet_ref)
            result.update(
                answer_error=result["question"],
                question=packet["question"],
                options=packet["options"],
                evidence_refs=packet["evidence_refs"],
                decision_ref=self.pending_packet_ref,
            )
        if result.get("decision_ref"):
            read_ref(result["decision_ref"])
            return result
        folder = self.inbox_files()
        guard = []
        native = None
        statepath = self.state / "runtime/host-sessions" / (self.sid + ".yaml")
        phase = getattr(self, "phase", None)
        turn = getattr(self, "active_turn", phase)
        resumable = False
        new_goal = False
        if statepath.is_file():
            state = self.read_state()
            guard.append(ref(statepath))
            if state.get("root_room"):
                rootpath = self.state / "rooms" / state["root_room"] / "state.yaml"
                root = yaml.safe_load(rootpath.read_text())
                org = root["context"]["organization"]
                guard.append(ref(rootpath))
                qid = org.get("pending_question")
                question = next((e for e in org["events"] if e["id"] == qid), None)
                if org["status"] == "needs_user" and question:
                    native = {
                        "room": state["root_room"],
                        "question_id": qid,
                        "question": question["reason"],
                    }
                    # Reserved inspection resumes require native-bound continuation;
                    # report questions after acceptance are advisory, never pending.
                    new_goal = False
                    resumable = bool(
                        phase
                        and not new_goal
                        and result.get("remaining_owned_pids") == []
                        and not result.get("finalization_errors")
                        and result.get("counter", {}).get("pending") == []
                    )
                    if resumable:
                        try:
                            for previous in state.get("turns", {}).values():
                                require_completed(previous)
                            self.ledger()
                        except Exception:
                            resumable = False
            elif state.get("status") == "needs_user":
                new_goal = True
        options = (
            ["stop", "resume"]
            if resumable
            else ["stop", "new-goal"]
            if new_goal
            else ["stop", "manual"]
        )
        question = native["question"] if native else result["question"]
        identity = {
            "binding": self.binding,
            "question": question,
            "native": native,
            "phase": phase,
            "turn": turn,
            "guard_refs": guard,
            "options": options,
        }
        ident = hashlib.sha256(
            json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()[:32]
        path = folder / (ident + ".json")
        if not path.exists():
            evidence = folder / (ident + ".evidence")
            evidence.mkdir()
            frozen = []
            for index, item in enumerate(result.get("evidence_refs", [])):
                original = reference(item, "decision evidence")
                source = Path(original["path"])
                raw = source.read_bytes()
                if hashlib.sha256(raw).hexdigest() != original["sha256"]:
                    raise Decision("Decision evidence changed before publication")
                copy = evidence / str(index)
                with copy.open("xb") as f:
                    f.write(raw)
                    f.flush()
                    os.fsync(f.fileno())
                frozen.append(ref(copy))
            facts = evidence / "native.json"
            save(facts, {"native": native, "guard_refs": guard, "result": result})
            frozen.append(ref(facts))
            started = datetime.fromisoformat(
                json.loads((self.out / "manifest.json").read_text())["started_utc"]
            )
            deadline = (
                started + timedelta(seconds=self.p["limits"]["overall_seconds"])
            ).isoformat()
            packet = {
                "version": 1,
                "run": str(self.out),
                "session": self.sid,
                "id": ident,
                "status": "decision_required",
                "question": question,
                "options": options,
                "evidence_refs": frozen,
                "deadline": deadline,
                "binding": self.binding,
                "native": native,
                "guard_refs": guard,
                "phase": phase,
                "previous_turn": turn,
                "resumable": resumable,
                "requires_new_goal": new_goal,
                "reason": "A new bound goal is required; existing state and budgets are preserved"
                if new_goal
                else result["question"],
            }
            save(path, packet)
            save(
                folder / (ident + ".published.json"),
                {"packet_ref": ref(path), "binding": self.binding},
            )
        published = read_ref(ref(folder / (ident + ".published.json")))
        packet = read_ref(published["packet_ref"])
        result.update(
            question=packet["question"],
            options=packet["options"],
            evidence_refs=packet["evidence_refs"],
            decision_ref=ref(path),
            requires_new_goal=packet["requires_new_goal"],
        )
        return result

    def consume_inbox(self):
        folder = self.inbox_files()
        pending = []
        for p in sorted(folder.glob("*.json")):
            if (
                not re.fullmatch("[0-9a-f]{32}", p.stem)
                or (folder / (p.stem + ".consumed.json")).exists()
            ):
                continue
            published = read_ref(ref(folder / (p.stem + ".published.json")))
            try:
                packet = read_ref(published["packet_ref"])
            except Exception:
                self.pending_packet_ref = published["packet_ref"]
                raise
            if packet.get("advisory") is True:
                self.observe_advisory_answer(p, published, packet)
            else:
                pending.append(p)
        if not pending:
            stopped = [
                json.loads(p.read_text())
                for p in folder.glob("*.consumed.json")
                if json.loads(p.read_text())["option"] != "resume"
            ]
            if stopped:
                return {
                    "status": "STOPPED",
                    "accepted": False,
                    "requires_new_goal": any(r["option"] == "new-goal" for r in stopped),
                    "consumed_answers": stopped,
                }
            return None
        if len(pending) != 1:
            raise Decision("Ambiguous pending decisions; no automatic continuation")
        path = pending[0]
        published = read_ref(ref(folder / (path.stem + ".published.json")))
        packet_ref = published["packet_ref"]
        self.pending_packet_ref = packet_ref
        packet = read_ref(packet_ref)
        if packet_ref["path"] != str(path) or published["binding"] != self.binding:
            raise Decision("Published decision reference changed")
        if packet["binding"] != self.binding:
            raise Decision("Decision binding changed; no answer consumption")
        for item in packet["evidence_refs"]:
            read_evidence(item)
        answer_path = folder / (path.stem + ".answer.json")
        waiting = {
            "status": "decision_required",
            "accepted": False,
            "question": packet["question"],
            "options": packet["options"],
            "evidence_refs": packet["evidence_refs"],
            "decision_ref": packet_ref,
            "requires_new_goal": packet["requires_new_goal"],
        }
        if not answer_path.exists():
            return waiting
        answer_ref = ref(answer_path)
        raw = read_evidence(answer_ref)
        archive = self.out / "answer-observations"
        archive.mkdir(exist_ok=True)
        copy = archive / (answer_ref["sha256"] + ".json")
        if copy.exists():
            read_evidence({"path": str(copy), "sha256": answer_ref["sha256"]})
        else:
            with copy.open("xb") as f:
                f.write(raw)
                f.flush()
                os.fsync(f.fileno())
        submitted = answer_ref
        answer_ref = ref(copy)
        answer = json.loads(raw)
        if (
            set(answer) != {"version", "decision_id", "decision_sha256", "option", "answer"}
            or type(answer["version"]) is not int
            or answer["version"] != 1
            or answer["decision_id"] != packet["id"]
            or answer["decision_sha256"] != packet_ref["sha256"]
            or answer["option"] not in packet["options"]
            or not isinstance(answer["answer"], str)
            or not 1 <= len(answer["answer"].strip()) <= 1000
        ):
            raise Decision(
                "Answer does not match the immutable decision contract", [packet_ref, answer_ref]
            )
        receipt = {
            "decision_ref": packet_ref,
            "answer_ref": answer_ref,
            "submitted_answer_ref": submitted,
            "phase": packet["phase"],
            "previous_turn": packet["previous_turn"],
            "option": answer["option"],
            "followup": None,
        }
        if answer["option"] != "resume":
            save(folder / (path.stem + ".consumed.json"), receipt)
            self.pending_packet_ref = None
            return {
                "status": "STOPPED",
                "accepted": False,
                "requires_new_goal": answer["option"] == "new-goal",
                "consumed_answers": [receipt],
            }
        if not packet["resumable"] or not packet["native"]:
            raise Decision("This decision cannot authorize native resume")
        if datetime.now(timezone.utc) > datetime.fromisoformat(packet["deadline"]):
            raise Decision("Decision deadline expired; no resume")
        audit = self.finish(waiting.copy())
        if audit.get("remaining_owned_pids") != [] or audit.get("finalization_errors"):
            raise Decision("Answer cannot override unproven process stop", packet["evidence_refs"])
        for previous in self.read_state().get("turns", {}).values():
            require_completed(previous)
        self.ledger()
        self.check_policy()
        self.check_budget()
        script = "import json,sys;from executor.run import apply_native_answer;print(json.dumps(apply_native_answer(*sys.argv[1:])))"
        env = {
            **os.environ,
            "KARAJAN_STATE_ROOT": str(self.state),
            "PYTHONPATH": str(ROOT),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        env.pop("KJ_BRIDGE_CONFIG", None)
        observed = json.loads(
            self.process(
                [
                    self.python,
                    "-B",
                    "-c",
                    script,
                    str(self.state),
                    str(path),
                    packet_ref["sha256"],
                    str(copy),
                    answer_ref["sha256"],
                ],
                self.out / ("answer-" + uuid.uuid4().hex),
                cwd=ROOT,
                env=env,
                timeout=self.p["limits"]["per_call_seconds"],
            )
        )
        receipt.update(native=observed, followup=None, followups={})
        state = self.read_state()
        intents = self.control / "phase-intents"
        intents.mkdir(exist_ok=True)
        phases = (
            [packet["phase"]]
            if packet["phase"] in CONTINUATION_PHASES and packet["previous_turn"] in state["turns"]
            else []
        )
        for phase in phases:
            previous = self.phase_turn(phase)
            original = state["turns"][previous]
            require_completed(original)
            new_turn = phase + "-answer-" + packet["id"]
            metadata = {
                "logical_phase": phase,
                "original_attempt": original["attempt_id"],
                "original_turn": previous,
                "question_event_id": observed["question_id"],
                "directive_id": observed["directive_id"],
                "resumed_event_id": observed["resumed_event"]["id"],
                "room": observed["room"],
                "host_session": self.sid,
                "run_id": self.out.name,
                "policy_sha256": self.p["approval"]["policy_sha256"],
                "source_sha256": self.identity["sha256"],
                "actor": original["actor"],
                "role": original["scope"],
                "utc": datetime.now(timezone.utc).isoformat(),
            }
            save(intents / (new_turn + ".json"), metadata)
            receipt["followups"][phase] = {"previous_turn": previous, "followup": new_turn}

        save(folder / (path.stem + ".consumed.json"), receipt)
        self.pending_packet_ref = None
        return None

    def failure(self, exc):
        refs = list(exc.refs) if isinstance(exc, Decision) else []
        result = {
            "status": "decision_required",
            "accepted": False,
            "question": str(exc)
            if isinstance(exc, Decision)
            else type(exc).__name__ + ": " + str(exc),
            "options": ["stop", "manual"],
            "evidence_refs": refs,
        }
        if self.prepared:
            fact = self.out / ("execution-error-" + uuid.uuid4().hex + ".json")
            try:
                save(
                    fact,
                    {
                        "error_type": type(exc).__name__,
                        "error": str(exc),
                        "commands": self.commands,
                    },
                )
                refs.append(ref(fact))
            except Exception as error:
                result["evidence_errors"] = [type(error).__name__ + ": " + str(error)]
        return result

    def finish(self, result):
        if not self.prepared:
            result.update(synthetic=self.synthetic, commands=self.commands)
            return result
        stopped = True
        groups = []
        errors = []
        registries = []

        def note(phase, path, error):
            errors.append(
                {
                    "phase": phase,
                    "path": str(path),
                    "error_type": type(error).__name__,
                    "error": str(error),
                }
            )

        try:
            for registry in self.out.rglob("own-process-groups.jsonl"):
                registries.append(registry)
        except Exception as error:
            note("registry-discovery", self.out, error)
            stopped = False
        for registry in sorted(registries):
            try:
                rows = [json.loads(x) for x in registry.read_text().splitlines() if x]
                required = {
                    "created": {"group", "birth", "owner", "token"},
                    "stopped": {"group", "owner", "token", "remaining_pids"},
                    "identity_mismatch": {"token", "reason"},
                }
                for row in rows:
                    if (
                        not isinstance(row, dict)
                        or row.get("event") not in required
                        or not required[row["event"]] <= set(row)
                    ):
                        raise ValueError("Malformed process registry record")
                    if row["event"] in ("created", "stopped") and (
                        type(row["group"]) is not int or row["group"] < 1
                    ):
                        raise ValueError("Malformed process registry group")
                    if row["event"] == "stopped" and (
                        not isinstance(row["remaining_pids"], list)
                        or any(type(pid) is not int or pid < 1 for pid in row["remaining_pids"])
                    ):
                        raise ValueError("Unproven process registry remaining list")
            except Exception as error:
                note("registry-read", registry, error)
                stopped = False
                continue
            for row in [x for x in rows if x.get("event") == "created"]:
                groups.append(row)
                try:
                    if not GroupRegistry(registry.parent).stop_owner(
                        row["owner"], "executor-final-audit"
                    ):
                        stopped = False
                except Exception as error:
                    note("owned-stop", registry, error)
                    stopped = False
        try:
            live = snapshot()
            remaining = [
                pid
                for row in groups
                for pid, r in live.items()
                if r["pgid"] == row["group"]
                and not r["stat"].startswith("Z")
                and (pid != row["group"] or r["birth"] == row["birth"])
            ]
        except Exception as error:
            note("ps-observation", self.out, error)
            remaining = None
            stopped = False
        try:
            if list(self.out.rglob("registration-stop-unproven.json")):
                stopped = False
                remaining = None
        except Exception as error:
            note("registration-audit", self.out, error)
            stopped = False
            remaining = None
        try:
            counter = self.budgets.snapshot()
        except Exception as error:
            note("counter-audit", self.budgets.path, error)
            counter = None
        if errors:
            remaining = None
        audit = self.out / ("finalization-" + uuid.uuid4().hex + ".json")
        audit_ref = []
        try:
            save(
                audit,
                {
                    "previous_result": result,
                    "stopped": stopped,
                    "remaining_owned_pids": remaining,
                    "counter": counter,
                    "errors": errors,
                    "registries": [str(p) for p in registries],
                },
            )
            audit_ref = [ref(audit)]
        except Exception as error:
            note("finalization-evidence", audit, error)
        if errors or not stopped or remaining is None or remaining:
            result = {
                "status": "decision_required",
                "accepted": False,
                "question": "Owned process stop or finalization unproven",
                "options": ["stop", "manual"],
                "evidence_refs": audit_ref,
                "finalization_errors": errors,
            }
        result.update(
            synthetic=self.synthetic,
            commands=self.commands,
            owned_groups=len(groups),
            remaining_owned_pids=remaining,
            source_sha256=self.identity["sha256"],
            counter=counter,
        )
        resultpath = self.out / ("result-" + uuid.uuid4().hex + ".json")
        try:
            save(resultpath, result)
            result["result_path"] = str(resultpath)
        except Exception as error:
            note("result-evidence", resultpath, error)
            result.update(
                status="decision_required",
                accepted=False,
                question="Finalization result evidence unavailable",
                options=["stop", "manual"],
                evidence_refs=audit_ref,
                finalization_errors=errors,
            )
        return result


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--policy", required=True)
    parser.add_argument("--request", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    execution = None
    try:
        execution = Execution(args.policy, args.request, args.out)
        try:
            result = execution.execute()
        except Exception as exc:
            # Before prepare() completes this process does not control the run
            # (another controller holds it, or --out belongs to another bound
            # run), so it must not publish a decision into that run's inbox.
            if not execution.prepared:
                raise
            result = execution.failure(exc)
        result = execution.finish(result)
        result = execution.publish_decision(result)
        print(json.dumps(result))
        return 0 if result.get("accepted") is True else 3
    except Exception as exc:
        if execution is not None and execution.prepared:
            result = {
                "status": "decision_required",
                "accepted": False,
                "question": "Unexpected post-start finalization failure",
                "options": ["stop", "manual"],
                "evidence_refs": [],
                "finalization_errors": [type(exc).__name__ + ": " + str(exc)],
            }
            try:
                result = execution.publish_decision(result)
            except Exception as error:
                result["inbox_error"] = type(error).__name__ + ": " + str(error)
            print(json.dumps(result))
            return 3
        print(
            json.dumps(
                {
                    "status": "REJECTED",
                    "error": type(exc).__name__ + ": " + str(exc),
                    "accepted": False,
                }
            )
        )
        return 2
    finally:
        if execution is not None and getattr(execution, "run_lock", None) is not None:
            execution.run_lock.close()


if __name__ == "__main__":
    sys.exit(main())
