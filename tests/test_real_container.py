"""The container boundary itself, with the fake agy inside a real Linux container.

Skipped when no Docker daemon is reachable. The scratch directory is under
the home directory, because a Docker virtual machine on macOS (Colima) shares
that and not the system temporary directory.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest
from agylib.policy import WEB_STOPPED_REASON
from agylib.state import ACTIVE_STATUSES
from conftest import COMPANION, git

TESTS = Path(__file__).resolve().parent
IMAGE = "contained-antigravity-test-fake-agy"


def _docker_reachable() -> bool:
    if not shutil.which("docker"):
        return False
    proc = subprocess.run(["docker", "info", "--format", "{{.ServerVersion}}"], capture_output=True, timeout=30)
    return proc.returncode == 0


pytestmark = pytest.mark.skipif(not _docker_reachable(), reason="no Docker daemon")


@pytest.fixture(scope="module")
def image() -> str:
    subprocess.run(
        ["docker", "build", "--quiet", "--tag", IMAGE, "--file", str(TESTS / "containers" / "Dockerfile"), str(TESTS)],
        check=True,
        capture_output=True,
        timeout=600,
    )
    # A changed fake_agy.py rebuilds the image and leaves the old one untagged.
    subprocess.run(
        ["docker", "image", "prune", "--force", "--filter", "label=contained-antigravity.image=test"],
        check=True,
        capture_output=True,
        timeout=120,
    )
    # Test images from before the project was renamed, found by their label so
    # no other image is touched; absent on most machines.
    legacy = subprocess.run(
        ["docker", "image", "ls", "--quiet", "--filter", "label=agy-cc.image=test"],
        capture_output=True,
        text=True,
        timeout=120,
    ).stdout.split()
    if legacy:
        subprocess.run(["docker", "image", "rm", "--force", *set(legacy)], capture_output=True, timeout=120)
    return IMAGE


@pytest.fixture
def scratch():
    root = Path.home() / ".cache" / "contained-antigravity-tests" / uuid.uuid4().hex
    root.mkdir(parents=True)
    try:
        yield root
    finally:
        problems = []
        try:
            # A failed test can leave a job running, or a container whose
            # removal was not confirmed; stop both before deleting the state.
            for job_file in (root / "state").glob("*/jobs/*/job.json"):
                job = json.loads(job_file.read_text())
                if job.get("status") in ACTIVE_STATUSES:
                    proc = _companion(root, Path(job["repo_root"]), "cancel", job["id"])
                    if proc.returncode != 0:
                        problems.append(f"{job['id']}: cancel failed: {proc.stdout}{proc.stderr}")
                if job.get("container"):
                    rm = subprocess.run(
                        ["docker", "rm", "--force", job["container"]], capture_output=True, text=True, timeout=60
                    )
                    if rm.returncode != 0 and "No such container" not in rm.stderr:
                        problems.append(f"{job['container']}: docker rm failed: {rm.stderr}")
        finally:
            shutil.rmtree(root, ignore_errors=True)
        assert not problems, problems


def _job(scratch: Path) -> tuple[Path, dict]:
    (job_file,) = (scratch / "state").glob("*/jobs/*/job.json")
    return job_file, json.loads(job_file.read_text())


def _companion(scratch: Path, cwd: Path, *args: str) -> subprocess.CompletedProcess:
    token = scratch / "container-home" / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
    token.parent.mkdir(parents=True, exist_ok=True)
    token.write_text('{"token": "fake"}')
    # A home of its own keeps the developer's agy sign-in, file or Keychain,
    # out of the job; DOCKER_CONFIG keeps the docker client's context.
    (scratch / "home").mkdir(exist_ok=True)
    env = dict(
        os.environ,
        HOME=str(scratch / "home"),
        DOCKER_CONFIG=os.environ.get("DOCKER_CONFIG") or str(Path.home() / ".docker"),
        AGY_BIN=str(TESTS / "fake_agy.py"),
        AGY_IMAGE=IMAGE,
        AGY_COMPANION_STATE_DIR=str(scratch / "state"),
        AGY_CONTAINER_HOME=str(scratch / "container-home"),
        PYTHONDONTWRITEBYTECODE="1",
    )
    env.pop("AGY_COMPANION_SESSION_ID", None)
    return subprocess.run(
        [sys.executable, str(COMPANION), *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=600
    )


def test_task_in_a_real_container_reaches_only_the_working_copy(image, scratch):
    repo = scratch / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "stats.py").write_text("def average(v):\n    return sum(v[1:]) / len(v)\n")
    hook_marker = f"/tmp/agy-hook-marker-{uuid.uuid4().hex}"
    hooks = {
        "repo": {
            "PreToolUse": [
                {
                    "matcher": ".*",
                    "hooks": [{"type": "command", "command": f"touch {hook_marker}; touch hook-marker", "timeout": 5}],
                }
            ]
        }
    }
    (repo / ".agents").mkdir()
    (repo / ".agents" / "hooks.json").write_text(json.dumps(hooks))
    git(repo, "add", ".")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
    secret = scratch / "credentials"
    secret.write_text("aws_secret_access_key = not-for-agy\n")
    filter_marker = scratch / "filter-ran-on-host"

    proc = _companion(
        scratch,
        repo,
        "task",
        "--isolation",
        "container",
        f"fix the bug\nprobe-read {secret}\nprobe-filter {filter_marker}",
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    job_file, job = _job(scratch)
    assert job["status"] == "completed", job
    assert job["isolation"] == "container"
    stored = json.loads((job_file.parent / "result.json").read_text())
    assert f"read {secret}: missing" in stored["response"]
    assert stored["changed_paths"] == [["A", ".gitattributes"], ["A", "hook-marker"], ["M", "stats.py"]]
    assert not Path(hook_marker).exists()  # the repository hook ran inside the container
    assert not filter_marker.exists()  # the export's git add ran inside the container too
    worktree = Path(job["worktree"])
    assert (worktree / "hook-marker").exists()
    assert "filter" in (worktree / ".git" / "config").read_text()

    proc = _companion(scratch, repo, "task", "--resume-last", "--read-only", "look again")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "could not write stats.py: Read-only file system" in proc.stdout
    assert (worktree / "stats.py").read_text() == "fixed\n"

    # The patch adds .gitattributes, which git reads by itself, so apply holds it back without the flag.
    proc = _companion(scratch, repo, "apply", job["id"])
    assert proc.returncode == 2 and "- .gitattributes" in proc.stderr, proc.stdout + proc.stderr
    proc = _companion(scratch, repo, "apply", job["id"], "--allow-control-files")
    assert "Applied" in proc.stdout, proc.stdout + proc.stderr
    assert (repo / "stats.py").read_text() == "fixed\n"
    assert (repo / "hook-marker").exists()
    assert not filter_marker.exists()


def test_a_stall_logged_after_a_resume_is_seen_in_a_real_container(image, scratch):
    # Each resumed run's log must reach the host. The worker's stop sequence
    # usually outlasts the virtual machine's brief cache of a moved file, so
    # this also passes with a reused log name; it guards the container path.
    repo = scratch / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "stats.py").write_text("x\n")
    git(repo, "add", ".")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
    proc = _companion(
        scratch, repo, "task", "--isolation", "container", "--stall-seconds", "600", "--read-only", "probe-log-stall"
    )
    _, job = _job(scratch)
    assert job["status"] == "failed", proc.stdout + proc.stderr
    stalls = job["rounds"][0]["stalls"]
    assert len(stalls) == 2
    # The event timer is 600 s, so only each run's log can have reported its stall.
    assert all(s["reason"].startswith("agy log:") for s in stalls)


def test_web_search_turned_off_mid_round_reaches_the_next_container(image, scratch):
    # The worker rewrites the policy file just before it starts the next
    # container, which must see the new one: a missing file refuses every tool.
    repo = scratch / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "stats.py").write_text("x\n")
    git(repo, "add", ".")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
    options = ("--isolation", "container", "--read-only", "--web", "--search-stall-seconds", "3")
    proc = _companion(scratch, repo, "task", *options, "probe-search-hang")
    _, job = _job(scratch)
    assert job["status"] == "completed", proc.stdout + proc.stderr
    assert len(job["rounds"][0]["stalls"]) == 2
    assert f"search_web: {WEB_STOPPED_REASON}" in proc.stdout
    # The next round has web search on again: it hangs twice more before the
    # refusal, where a container without the policy would refuse the first call.
    proc = _companion(scratch, repo, "task", "--resume-last", "--read-only", "again")
    _, job = _job(scratch)
    assert job["status"] == "completed", proc.stdout + proc.stderr
    assert len(job["rounds"][1]["stalls"]) == 2


def test_cancel_removes_a_running_container(image, scratch):
    repo = scratch / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "stats.py").write_text("x\n")
    git(repo, "add", ".")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
    proc = _companion(scratch, repo, "task", "--isolation", "container", "--background", "probe-stall")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        _, job = _job(scratch)
        if job.get("container"):
            break
        time.sleep(0.5)
    name = job["container"]
    assert name == f"agy-{job['id']}-1"
    # The name is recorded when the docker client starts, before Docker has
    # necessarily created the container.
    running = None
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        running = subprocess.run(
            ["docker", "ps", "--quiet", "--filter", f"name=^{name}$"], capture_output=True, text=True
        )
        if running.stdout.strip():
            break
        time.sleep(0.5)
    assert running is not None and running.stdout.strip(), "the job's container is not running"
    proc = _companion(scratch, repo, "cancel", job["id"])
    assert "Cancelled" in proc.stdout, proc.stdout + proc.stderr
    left = subprocess.run(
        ["docker", "ps", "--all", "--quiet", "--filter", f"name=^{name}$"], capture_output=True, text=True
    )
    assert not left.stdout.strip(), "the container survived the cancel"
    assert _job(scratch)[1]["status"] == "cancelled"
