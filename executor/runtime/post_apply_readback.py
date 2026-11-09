"""Two actual member invocations under one native assignment; no invented review.

The first returns awaiting_verification. Existing post-stop source application
preserves both versions. Only the distinct second process can claim read-back
success; original provider objects remain immutable and separately referenced.
"""

import copy, hashlib, json, time, uuid
from pathlib import Path

if __package__:
    from .evidence_files import regular as regular_evidence
else:
    from evidence_files import regular as regular_evidence
if __package__:
    from .stdout_contract import canonical, digest, safe_path
else:
    from stdout_contract import canonical, digest, safe_path
if __package__:
    from .stdout_materialize import exclusive
else:
    from stdout_materialize import exclusive


def regular(path):
    # Existing evidence_files API returns (bytes, identity, sha256).
    return regular_evidence(path)[0]


def ref(path):
    path = Path(path)
    data = regular(path)
    return {"path": str(path), "sha256": hashlib.sha256(data).hexdigest()}


def read_ref(reference):
    data = regular(Path(reference["path"]))
    if hashlib.sha256(data).hexdigest() != reference["sha256"]:
        raise PermissionError("Post-apply evidence reference changed")
    return json.loads(data)


def validate_version_context(order):
    ctx = order.get("_trusted_post_apply_versions")
    if not isinstance(ctx, dict) or set(ctx) != {
        "native_attempt",
        "implementation_attempt",
        "implementation_provider",
        "implementation_application",
        "implementation_stop",
        "task_sha256",
        "files",
    }:
        raise PermissionError("Exact post-apply version context required")
    if ctx["task_sha256"] != digest(order["task"]):
        raise PermissionError("Original task changed between implementation and verification")
    provider = read_ref(ctx["implementation_provider"])
    app = read_ref(ctx["implementation_application"])
    stop = read_ref(ctx["implementation_stop"])
    payload = provider.get("structured_output", {})
    if (
        provider.get("is_error")
        or payload.get("status") != "awaiting_verification"
        or payload.get("attempt_id") != ctx["implementation_attempt"]
    ):
        raise PermissionError("Implementation did not actually await verification")
    if (
        app.get("status") != "complete"
        or app.get("attempt_id") != ctx["implementation_attempt"]
        or app.get("actor") != order["peer"]
        or app.get("task_completion_claimed") is not False
        or app.get("model_payload_sha256") != digest(payload)
        or app.get("provider_stdout") != ctx["implementation_provider"]
    ):
        raise PermissionError("Source application differs from pending actual worker output")
    if (
        app.get("stop_proof") != ctx["implementation_stop"]
        or stop.get("attempt_id") != ctx["implementation_attempt"]
        or stop.get("actor") != order["peer"]
        or stop.get("captured_groups_stopped") is not True
        or stop.get("process_exit_codes", [None])[0] != 0
    ):
        raise PermissionError("Implementation stop is not bound to application")
    if type(app.get("completed_ns")) is not int:
        raise PermissionError("Observed post-apply completion time required")
    rows = {r["path"]: r for r in app["files"]}
    if rows != ctx["files"] or set(rows) != set(order["execution"]["hierarchy"]["owned_files"]):
        raise PermissionError("Post-apply ownership/version set differs")
    model_items = {r["path"]: r for r in payload["source_contents"]}
    for name, row in rows.items():
        path = safe_path(order["cwd"], name)
        model = model_items[name]["content"].encode("utf-8")
        if (
            str(path) != row["target"]
            or hashlib.sha256(regular(path)).hexdigest() != row["after_sha256"]
            or hashlib.sha256(model).hexdigest() != row["after_sha256"]
            or regular(Path(row["model_bytes"])) != model
        ):
            raise PermissionError("Applied current version differs from original model bytes")
        if (
            row["before_sha256"] is not None
            and hashlib.sha256(regular(Path(row["previous_bytes"]))).hexdigest()
            != row["before_sha256"]
        ):
            raise PermissionError("Preserved previous version changed")
    return rows


def verify_readback_collection(binding, payload, reads, stop_ref, directory, checks=()):
    c = binding["output_contract"]
    ctx = c["readback_versions"]
    # The trusted contract validated the unchanged task/context before startup.
    app = read_ref(ctx["implementation_application"])
    read_ref(ctx["implementation_provider"])
    read_ref(ctx["implementation_stop"])
    if app["files"] != list(ctx["files"].values()) or app["status"] != "complete":
        raise PermissionError("Post-apply receipt changed during verification")
    verification_stop = read_ref(stop_ref)
    if (
        verification_stop.get("attempt_id") != binding["attempt_id"]
        or verification_stop.get("actor") != binding["actor"]
        or verification_stop.get("captured_groups_stopped") is not True
    ):
        raise PermissionError("Verification process stop missing")
    observed = []
    if payload["status"] == "success":
        for row in payload["readback_observations"]:
            version = ctx["files"][row["path"]]
            path = safe_path(binding["output_cwd"], row["path"])
            if (
                hashlib.sha256(regular(path)).hexdigest() != version["after_sha256"]
                or row["sha256"] != version["after_sha256"]
                or row["matches_contract"] is not True
            ):
                raise PermissionError("Readback success differs from current applied version")
            candidates = [
                r
                for r in reads
                if r["path"] == str(path)
                and r["sha256"] == version["after_sha256"]
                and r["attempt_id"] == binding["attempt_id"]
                and r["session_id"] == binding["expected_session_id"]
                and r.get("pre_recorded_ns", 0) > app["completed_ns"]
                and r.get("post_recorded_ns", 0) > r["pre_recorded_ns"]
            ]
            if not candidates:
                raise PermissionError(
                    "Success lacks actual separate-process Read after implementation application"
                )
            observed.append(
                {
                    "path": row["path"],
                    "sha256": row["sha256"],
                    "actual_read": candidates[-1],
                    "model_comparison": row,
                }
            )
    negative_checks = []
    negative = payload["status"] in {"blocked", "failed"}
    if negative:
        if __package__:
            from .negative_readback_review import negative_observations
        else:
            from negative_readback_review import negative_observations
        observed, negative_checks = negative_observations(binding, payload, reads, checks, stop_ref)
    receipt = {
        "negative_review_eligible": negative,
        "negative_check_evidence": negative_checks,
        "kind": "protected-post-apply-readback-collection",
        "actor": binding["actor"],
        "native_attempt": ctx["native_attempt"],
        "implementation_attempt": ctx["implementation_attempt"],
        "verification_attempt": binding["attempt_id"],
        "implementation_provider": ctx["implementation_provider"],
        "implementation_application": ctx["implementation_application"],
        "implementation_stop": ctx["implementation_stop"],
        "verification_stop": stop_ref,
        "observations": observed,
        "actual_model_status": payload["status"],
        "readback_after_apply": payload["status"] == "success",
        "source_writes_in_verification": 0,
        "host_authored_judgment": False,
        "collected_ns": time.time_ns(),
    }
    path = Path(directory) / "post-apply-readback-collection.json"
    exclusive(path, canonical(receipt))
    return ref(path)


class ReadbackWorker:
    """Native adapter schedules explicit implementation + verification, not retries."""

    synthetic = False

    def __init__(self, factory):
        self.factory = factory
        self.identity = None

    def for_profile(self, profile):
        worker = copy.copy(self)
        worker.execution_profile = copy.deepcopy(profile)
        return worker

    def _adapter(self):
        profile = getattr(self, "execution_profile", None)
        return (
            self.factory.adapter("member", profile)
            if profile is not None
            else self.factory.adapter("member")
        )

    def preflight(self):
        adapter = self._adapter()
        value = adapter.preflight()
        self.identity = adapter.identity
        return value

    def execute(self, order, attempt):
        attempts = [attempt]
        try:
            return self._execute(order, attempt, attempts)
        finally:
            # Bind the completed evidence bytes to the native Room before review.
            # This observes integrity only; it does not certify model output.
            if __package__:
                from .negative_readback_review import capture_review_integrity
            else:
                from negative_readback_review import capture_review_integrity
            capture_review_integrity(order, attempts, raw=self.factory.raw)

    def _execute(self, order, attempt, attempts):
        before = copy.deepcopy(order["task"])
        implementation = copy.deepcopy(order)
        implementation["_trusted_readback_phase"] = "implementation"
        first = self._adapter().execute(implementation, attempt)
        if first.get("status") != "awaiting_verification" or first.get("exit_code") != 0:
            return first
        directory = self.factory.raw / attempt
        envelope = json.loads((directory / "transport-envelope.json").read_text())
        app_ref = envelope["model_output_application"]
        application = read_ref(app_ref)
        ctx = {
            "native_attempt": attempt,
            "implementation_attempt": attempt,
            "implementation_provider": envelope["provider_stdout"],
            "implementation_application": {"path": app_ref["path"], "sha256": app_ref["sha256"]},
            "implementation_stop": application["stop_proof"],
            "task_sha256": digest(before),
            "files": {r["path"]: r for r in application["files"]},
        }
        verification = copy.deepcopy(order)
        verification["_trusted_readback_phase"] = "verification"
        verification["_trusted_post_apply_versions"] = ctx
        validate_version_context(verification)
        verify_attempt = uuid.uuid4().hex
        attempts.append(verify_attempt)
        second = self._adapter().execute(verification, verify_attempt)
        if before != order["task"] or before != verification["task"]:
            raise PermissionError("Original task changed during member lifecycle")
        if second.get("status") == "success" and not second.get("post_apply_readback"):
            raise PermissionError(
                "Actual verification success has no protected readback collection"
            )
        result = copy.deepcopy(second)
        # Native runtime addresses its original assignment attempt. Preserve the
        # different original provider ID explicitly; never edit provider bytes.
        result.update(
            attempt_id=attempt,
            provider_attempt_id=verify_attempt,
            collection_kind="two-actual-member-phases-native-attempt-binding",
            implementation_result=first,
            verification_result=second,
            original_task_sha256=digest(before),
            source_application=app_ref,
        )
        exclusive(directory / "native-worker-collected-result.json", canonical(result))
        return result
