"""Apply only validated model bytes after observed process termination.

No unlink or rename. Each previous version and proposed bytes are retained before
any owned source is opened. An incomplete pending receipt blocks further calls.
"""

import hashlib, json, os
from pathlib import Path

if __package__:
    from .shared_deadline import SharedDeadline
else:
    from shared_deadline import SharedDeadline
if __package__:
    from .stdout_contract import canonical, digest, safe_path, validate_bound
else:
    from stdout_contract import canonical, digest, safe_path, validate_bound
from lib.model_paths import require_model_target, require_host_decision_target


def exclusive(path, data):
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        raise


def apply(binding, payload, directory, stdout_ref, reads, stop_ref, *, write_bytes=None):
    validate_bound(payload, binding)
    directory = Path(directory)
    c = binding["output_contract"]
    clock = binding["deadline"]
    deadline = SharedDeadline(
        clock["hard_deadline_monotonic"],
        stop_reserve=clock["stop_reserve_seconds"],
        work_deadline=clock["work_deadline_monotonic"],
    )
    deadline.limit(1)

    # This is the host's validated call binding, not the provider payload.
    # A decision has one host-selected target; source names always pass the
    # model boundary. No payload flag can choose this branch or change its cwd.
    def require_target(path):
        if c["kind"] == "decision":
            if Path(path) != safe_path(binding["output_cwd"], "decision.json"):
                raise PermissionError("Decision differs from host-selected target")
            return require_host_decision_target(path)
        return require_model_target(path, binding["output_cwd"])

    items = []
    if c["kind"] == "readback":
        raise PermissionError("Post-apply verification cannot write or reapply source bytes")
    if (
        payload["status"] == "success"
        or payload["status"] == "awaiting_verification"
        and c.get("readback_phase") == "implementation"
    ):
        if c["kind"] == "decision":
            items = [
                {
                    "path": "decision.json",
                    "target": str(safe_path(binding["output_cwd"], "decision.json")),
                    "before_sha256": None,
                    "bytes": canonical(payload["decision"]),
                }
            ]
        else:
            observed = {r["path"]: r["sha256"] for r in reads}
            for item in payload["source_contents"]:
                owned = c["owned_files"][item["path"]]
                p = safe_path(binding["output_cwd"], item["path"])
                if str(p) != owned["path"]:
                    raise PermissionError("Output ownership path mismatch")
                if (
                    owned["before_sha256"] is not None
                    and observed.get(str(p)) != owned["before_sha256"]
                ):
                    raise PermissionError(
                        "Existing source lacks paired Read of bound previous version"
                    )
                items.append({**item, "target": str(p), "bytes": item["content"].encode("utf-8")})
    # Check the entire proposal before archives, pending receipts or any source
    # writes. Even a stale/forged contract cannot authorize state mutations.
    for item in items:
        require_target(item["target"])
    archive = directory / "model-output-versions"
    archive.mkdir(exist_ok=False)
    manifest = []
    # Validate all current versions and preserve all old/new bytes before writes.
    for index, item in enumerate(items):
        p = safe_path(binding["output_cwd"], item["path"])
        before = p.read_bytes() if p.exists() else None
        current = hashlib.sha256(before).hexdigest() if before is not None else None
        if current != item["before_sha256"]:
            raise PermissionError(
                "Owned source changed during model turn, or decision already exists"
            )
        if not p.parent.is_dir():
            raise PermissionError("Only existing owned parent directories supported")
        prior = archive / (str(index) + "-previous.bin")
        proposed = archive / (str(index) + "-model.bin")
        if before is not None:
            exclusive(prior, before)
        exclusive(proposed, item["bytes"])
        manifest.append(
            {
                "path": item["path"],
                "target": str(p),
                "before_sha256": current,
                "previous_bytes": str(prior) if before is not None else None,
                "model_bytes": str(proposed),
                "after_sha256": hashlib.sha256(item["bytes"]).hexdigest(),
            }
        )
    receipt = {
        "version": c["version"],
        "actor": binding["actor"],
        "attempt_id": binding["attempt_id"],
        "session_id": binding["expected_session_id"],
        "schema_sha256": c["schema_sha256"],
        "provider_stdout": stdout_ref,
        "model_payload_sha256": digest(payload),
        "stop_proof": stop_ref,
        "files": manifest,
        "deletions": 0,
        "renames": 0,
        "host_authored_decisions": 0,
        "status": "pending",
    }
    if c.get("readback_phase") == "implementation":
        receipt["task_completion_claimed"] = False
    pending = directory / "output-application-pending.json"
    exclusive(pending, canonical(receipt))
    try:
        for item, row in zip(items, manifest):
            deadline.limit(1)
            p = safe_path(binding["output_cwd"], item["path"])
            current = p.read_bytes() if p.exists() else None
            require_target(p)
            if (hashlib.sha256(current).hexdigest() if current is not None else None) != row[
                "before_sha256"
            ]:
                raise PermissionError("Owned source changed before application")
            flags = os.O_RDWR | os.O_NOFOLLOW | (os.O_CREAT | os.O_EXCL if current is None else 0)
            expected_stat = p.stat() if current is not None else None
            fd = os.open(str(p), flags, 0o600)
            with os.fdopen(fd, "wb") as stream:
                if os.fstat(stream.fileno()).st_nlink != 1:
                    raise PermissionError("Output acquired a hardlink")
                if current is not None:
                    actual_stat = os.fstat(stream.fileno())
                    if (actual_stat.st_dev, actual_stat.st_ino) != (
                        expected_stat.st_dev,
                        expected_stat.st_ino,
                    ):
                        raise PermissionError("Owned file identity changed before open")
                    opened = b""
                    while chunk := os.read(stream.fileno(), 65536):
                        opened += chunk
                    if hashlib.sha256(opened).hexdigest() != row["before_sha256"]:
                        raise PermissionError("Opened owned source differs from preserved version")
                    stream.seek(0)
                    stream.truncate(0)
                if write_bytes:
                    write_bytes(stream, item["bytes"])
                else:
                    stream.write(item["bytes"])
                stream.flush()
                os.fsync(stream.fileno())
            if hashlib.sha256(p.read_bytes()).hexdigest() != row["after_sha256"]:
                raise PermissionError("Applied model bytes differ from proposal")
        import time

        metadata = (
            {"completed_ns": time.time_ns()} if c.get("readback_phase") == "implementation" else {}
        )
        complete = directory / "output-application-complete.json"
        exclusive(complete, canonical({**receipt, "status": "complete", **metadata}))
        return {
            "path": str(complete),
            "sha256": hashlib.sha256(complete.read_bytes()).hexdigest(),
            "files": manifest,
            "model_payload_sha256": digest(payload),
            "actual_native_cli_verified": False,
        }
    except BaseException as error:
        interrupted = directory / "output-application-interrupted.json"
        exclusive(
            interrupted,
            canonical(
                {
                    **receipt,
                    "status": "interrupted",
                    "error": type(error).__name__ + ": " + str(error),
                    "restart_permitted": False,
                    "automatic_rollback": False,
                }
            ),
        )
        raise
