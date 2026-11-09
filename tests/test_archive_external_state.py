"""Archive boundaries: product code, live state, and task git are independent."""

import argparse
import hashlib
import os
from pathlib import Path
import subprocess
import sys

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lib import (
    session_archive,
    session_archive_bundle,
    session_archive_report,
    session_archive_validate,
    storage,
)


SID, HID, RID = "external-session", "external-handoff", "external-room"


def git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"},
    ).stdout.strip()


def make_repo(path):
    path.mkdir()
    git(path, "init", "-q")
    git(path, "config", "user.name", "Archive Test")
    git(path, "config", "user.email", "archive@example.invalid")
    git(path, "config", "commit.gpgsign", "false")
    (path / "tracked.txt").write_text(path.name + "\n")
    (path / ".gitignore").write_text(".orchestrator/\n")
    git(path, "add", ".")
    git(path, "commit", "-qm", "fixture")
    return path


def write_yaml(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(value))


def state_files(root, cwd, label):
    paths = {
        "session": root / "runtime" / "sessions" / f"{SID}.yaml",
        "handoff": root / "handoffs" / f"{HID}.yaml",
        "room": root / "rooms" / RID / "state.yaml",
    }
    write_yaml(
        paths["session"],
        {
            "session": {
                "id": SID,
                "handoff_id": HID,
                "room_id": RID,
                "status": "idle",
                "cwd": str(cwd),
                "peer_id": label,
            }
        },
    )
    write_yaml(
        paths["handoff"],
        {
            "handoff": {"id": HID, "status": "completed", "label": label},
            "review": {"outcome": "approved"},
        },
    )
    write_yaml(paths["room"], {"room": {"id": RID, "label": label}})
    return paths


@pytest.fixture
def separated(tmp_path, monkeypatch):
    product = make_repo(tmp_path / "product")
    task = make_repo(tmp_path / "task")
    state = tmp_path / "host-state"
    live = state_files(state, task, "live")
    decoy = state_files(product / ".orchestrator", product, "decoy")
    monkeypatch.setenv("KARAJAN_STATE_ROOT", str(state))
    for name, value in {
        "ORCHESTRATOR_DIR": state,
        "RUNTIME_DIR": state / "runtime",
        "SESSIONS_DIR": state / "runtime" / "sessions",
        "HANDOFFS_DIR": state / "handoffs",
        "ROOMS_DIR": state / "rooms",
    }.items():
        monkeypatch.setattr(storage, name, str(value))
    monkeypatch.setattr(session_archive, "_repo_root", lambda: str(product))
    monkeypatch.setattr(session_archive_report, "_repo_root", lambda: str(product))
    return {"product": product, "task": task, "state": state, "live": live, "decoy": decoy}


def report_for(fixture, *, root=None, files=None, task=None):
    files = files or fixture["live"]
    task = task or fixture["task"]
    report = {
        "session_id": SID,
        "audit_verdict": "promoted",
        "snapshots": {
            f"{name}_yaml_sha256": hashlib.sha256(path.read_bytes()).hexdigest()
            for name, path in files.items()
        },
        "git": {
            "cwd": str(task.resolve()),
            "head_sha": git(task, "rev-parse", "HEAD"),
            "worktree_dirty": bool(git(task, "status", "--porcelain")),
        },
    }
    path = (root or fixture["state"]) / "runtime" / "session-archive-reports" / SID / "report.yaml"
    write_yaml(path, report)
    return path


def archive(path):
    return session_archive.cmd_session_archive(
        argparse.Namespace(session_id=SID, from_report=str(path))
    )


def assert_unmarked(fixture):
    for paths in (fixture["live"], fixture["decoy"]):
        assert "archive" not in yaml.safe_load(paths["session"].read_text())["session"]


def test_report_reads_external_state_and_actual_task_git(separated, capsys):
    before = {p: p.read_bytes() for p in separated["decoy"].values()}
    session_archive_report.cmd_session_archive_report(argparse.Namespace(session_id=SID))
    path = Path(capsys.readouterr().out.strip())
    assert path.is_relative_to(separated["state"].resolve())
    report = yaml.safe_load(path.read_text())
    assert report["git"]["cwd"] == str(separated["task"].resolve())
    assert report["git"]["head_sha"] == git(separated["task"], "rev-parse", "HEAD")
    assert (
        report["snapshots"]["session_yaml_sha256"]
        == hashlib.sha256(separated["live"]["session"].read_bytes()).hexdigest()
    )
    assert all(p.read_bytes() == content for p, content in before.items())
    assert not (separated["product"] / ".orchestrator/runtime/session-archive-reports").exists()


def test_archive_bundle_and_marker_stay_in_same_external_state(separated, capsys):
    before = {
        p: p.read_bytes()
        for p in [
            *separated["decoy"].values(),
            separated["live"]["handoff"],
            separated["live"]["room"],
        ]
    }
    report = report_for(separated)
    assert archive(report) == 0, capsys.readouterr().err
    marker = yaml.safe_load(separated["live"]["session"].read_text())["session"]["archive"]
    bundle = Path(marker["archive_path"])
    assert bundle.is_absolute()
    assert bundle.is_relative_to(separated["state"].resolve())
    assert bundle.is_file() and bundle.with_suffix(".md").is_file()
    content = yaml.safe_load(bundle.read_text())
    assert content["session_summary"]["peer_id"] == "live"
    assert content["git_info"]["cwd"] == str(separated["task"].resolve())
    assert all(p.read_bytes() == content for p, content in before.items())
    assert not (separated["product"] / ".orchestrator/runtime/session-archives").exists()
    assert all(p.exists() for p in separated["live"].values())


@pytest.mark.parametrize("drift", ["head", "dirty"])
def test_actual_task_git_drift_is_rejected_with_product_unchanged(separated, capsys, drift):
    report = report_for(separated)
    product_head = git(separated["product"], "rev-parse", "HEAD")
    (separated["task"] / "tracked.txt").write_text("task changed\n")
    if drift == "head":
        git(separated["task"], "add", ".")
        git(separated["task"], "commit", "-qm", "task drift")
    assert git(separated["product"], "rev-parse", "HEAD") == product_head
    assert not git(separated["product"], "status", "--porcelain")
    assert archive(report) == 1
    assert "stale_report" in capsys.readouterr().err
    assert_unmarked(separated)
    assert not (separated["state"] / "runtime/session-archives").exists()


def test_product_local_decoy_report_cannot_authorize_external_archive(separated, capsys):
    report = report_for(
        separated,
        root=separated["product"] / ".orchestrator",
        files=separated["decoy"],
        task=separated["product"],
    )
    assert archive(report) == 1
    assert "unsafe_to_archive" in capsys.readouterr().err
    assert_unmarked(separated)
    assert not (separated["product"] / ".orchestrator/runtime/session-archives").exists()


@pytest.mark.parametrize("field", ["session", "handoff", "room"])
def test_external_state_drift_after_bundle_prevents_marker(separated, monkeypatch, capsys, field):
    report = report_for(separated)
    original = session_archive_bundle.write_archive_bundle

    def mutate_after_bundle(context, product):
        result = original(context, product)
        with separated["live"][field].open("a") as stream:
            stream.write("# concurrent state change\n")
        return result

    monkeypatch.setattr(session_archive_bundle, "write_archive_bundle", mutate_after_bundle)
    assert archive(report) == 1
    assert "stale_report" in capsys.readouterr().err
    assert_unmarked(separated)
    # Failed archive rolls back its derived bundle as well as the marker.
    assert not list((separated["state"] / "runtime/session-archives").rglob("*.yaml"))


@pytest.mark.parametrize("cwd", [None, "relative-task", "/nonexistent-karajan-task-fixture"])
def test_external_report_requires_usable_explicit_session_cwd(separated, capsys, cwd):
    path = separated["live"]["session"]
    state = yaml.safe_load(path.read_text())
    if cwd is None:
        del state["session"]["cwd"]
    else:
        state["session"]["cwd"] = cwd
    write_yaml(path, state)
    with pytest.raises(SystemExit) as failure:
        session_archive_report.cmd_session_archive_report(argparse.Namespace(session_id=SID))
    assert failure.value.code == 1
    assert "cwd" in capsys.readouterr().err
    assert not (separated["state"] / "runtime/session-archive-reports").exists()


@pytest.mark.parametrize("field", ["session", "handoff", "room"])
def test_external_source_symlink_is_refused_by_report_and_archive(separated, capsys, field):
    report = report_for(separated)
    source = separated["live"][field]
    original = source.with_suffix(".original")
    source.rename(original)
    source.symlink_to(original)
    before = original.read_bytes()
    with pytest.raises(SystemExit):
        session_archive_report.cmd_session_archive_report(argparse.Namespace(session_id=SID))
    assert "symlink" in capsys.readouterr().err
    assert archive(report) == 1
    assert "unsafe_to_archive" in capsys.readouterr().err
    assert original.read_bytes() == before
    assert_unmarked(separated)
    assert not (separated["state"] / "runtime/session-archives").exists()


def test_external_state_root_symlink_is_refused(separated, capsys):
    report = report_for(separated)
    root = separated["state"]
    original = root.with_name("original-state")
    root.rename(original)
    root.symlink_to(original, target_is_directory=True)
    before = {p.relative_to(original): p.read_bytes() for p in original.rglob("*.yaml")}
    with pytest.raises(SystemExit):
        session_archive_report.cmd_session_archive_report(argparse.Namespace(session_id=SID))
    assert "symlink" in capsys.readouterr().err
    assert archive(report) == 1
    assert "unsafe_to_archive" in capsys.readouterr().err
    assert {p.relative_to(original): p.read_bytes() for p in original.rglob("*.yaml")} == before


def test_external_report_symlink_is_refused(separated, capsys):
    report = report_for(separated)
    link = report.with_name("linked-report.yaml")
    link.symlink_to(report)
    assert archive(link) == 1
    assert "unsafe_to_archive" in capsys.readouterr().err
    assert_unmarked(separated)


def test_external_archive_directory_symlink_cannot_redirect_bundle(separated, tmp_path, capsys):
    report = report_for(separated)
    outside = tmp_path / "outside-bundle"
    outside.mkdir()
    (separated["state"] / "runtime/session-archives").symlink_to(outside, target_is_directory=True)
    assert archive(report) == 1
    assert "bundle write failed" in capsys.readouterr().err
    assert list(outside.iterdir()) == []
    assert_unmarked(separated)


def test_configured_state_is_pinned_through_marker_write(separated, monkeypatch, capsys):
    report = report_for(separated)
    original = session_archive_bundle.write_archive_bundle
    decoy_before = separated["decoy"]["session"].read_bytes()

    def switch_global_after_bundle(context, product):
        result = original(context, product)
        monkeypatch.setattr(
            storage, "ORCHESTRATOR_DIR", str(separated["product"] / ".orchestrator")
        )
        monkeypatch.setattr(storage, "SESSIONS_DIR", str(separated["decoy"]["session"].parent))
        return result

    monkeypatch.setattr(session_archive_bundle, "write_archive_bundle", switch_global_after_bundle)
    assert archive(report) == 0, capsys.readouterr().err
    assert (
        yaml.safe_load(separated["live"]["session"].read_text())["session"]["archive"]["status"]
        == "archived"
    )
    assert separated["decoy"]["session"].read_bytes() == decoy_before


@pytest.mark.parametrize("reported_cwd", ["product", "missing"])
def test_external_report_cannot_choose_or_omit_git_target(separated, capsys, reported_cwd):
    report = report_for(separated)
    content = yaml.safe_load(report.read_text())
    if reported_cwd == "missing":
        del content["git"]["cwd"]
    else:
        content["git"]["cwd"] = str(separated["product"])
    write_yaml(report, content)
    assert archive(report) == 1
    assert "cwd" in capsys.readouterr().err
    assert_unmarked(separated)
    assert not (separated["state"] / "runtime/session-archives").exists()


def test_external_validator_also_rejects_missing_session_cwd(separated, capsys):
    path = separated["live"]["session"]
    state = yaml.safe_load(path.read_text())
    del state["session"]["cwd"]
    write_yaml(path, state)
    report = report_for(separated)
    assert archive(report) == 1
    assert "session.cwd" in capsys.readouterr().err
    assert_unmarked(separated)


def test_non_git_task_cwd_does_not_fallback_to_product(separated, tmp_path, capsys):
    task = tmp_path / "not-a-git-repo"
    task.mkdir()
    path = separated["live"]["session"]
    state = yaml.safe_load(path.read_text())
    state["session"]["cwd"] = str(task)
    write_yaml(path, state)
    with pytest.raises(SystemExit):
        session_archive_report.cmd_session_archive_report(argparse.Namespace(session_id=SID))
    assert "git state unavailable" in capsys.readouterr().err
    assert not (separated["state"] / "runtime/session-archive-reports").exists()


def redirect_git_environment(monkeypatch, product):
    """A parent process's Git context must not override the recorded task cwd."""
    monkeypatch.setenv("GIT_DIR", str(product / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(product))
    monkeypatch.setenv("GIT_INDEX_FILE", str(product / ".git/index"))
    monkeypatch.setenv("GIT_COMMON_DIR", str(product / ".git"))


@pytest.mark.parametrize("module", [session_archive_report, session_archive_validate])
def test_git_read_ignores_inherited_repository_environment(separated, monkeypatch, module):
    task_head = git(separated["task"], "rev-parse", "HEAD")
    assert task_head != git(separated["product"], "rev-parse", "HEAD")
    (separated["task"] / "tracked.txt").write_text("task is dirty\n")
    assert not git(separated["product"], "status", "--porcelain")
    redirect_git_environment(monkeypatch, separated["product"])
    state, error = module._read_git_state(str(separated["task"]))
    assert error is None
    assert state == {"head_sha": task_head, "worktree_dirty": True}


@pytest.mark.parametrize("drift", [False, True])
def test_report_then_archive_uses_task_git_under_hostile_environment(
    separated, monkeypatch, capsys, drift
):
    task_head = git(separated["task"], "rev-parse", "HEAD")
    redirect_git_environment(monkeypatch, separated["product"])
    session_archive_report.cmd_session_archive_report(argparse.Namespace(session_id=SID))
    report_path = Path(capsys.readouterr().out.strip())
    report = yaml.safe_load(report_path.read_text())
    assert report["git"]["cwd"] == str(separated["task"].resolve())
    assert report["git"]["head_sha"] == task_head
    assert report["git"]["worktree_dirty"] is False
    if drift:
        (separated["task"] / "tracked.txt").write_text("task changed after report\n")
        assert archive(report_path) == 1
        assert "stale_report" in capsys.readouterr().err
        assert_unmarked(separated)
    else:
        assert archive(report_path) == 0, capsys.readouterr().err
        marker = yaml.safe_load(separated["live"]["session"].read_text())["session"]["archive"]
        bundle = yaml.safe_load(Path(marker["archive_path"]).read_text())
        assert bundle["git_info"] == report["git"]
