"""Run agy inside a Linux container, with the container as the isolation boundary.

The container sees the job's working copy, one subdirectory of the job's
state directory (for agy's log, the exported patch and the job's own home)
and the plugin's own files (read-only). Each is mounted at its host path, so
paths in agy's output, in its log and in the plan artifact mean the same
thing on both sides and nothing has to be translated. Nothing else from the
host is mounted, so a prompt-injected "read ~/.aws/credentials" finds no
such file. The job record, the baseline snapshot and the result stay outside
the mount: the host trusts them, so nothing inside the container may write
them.

The job's home is seeded at the start of every round with a copy of the
newest agy sign-in: the host's own, from its token file or the macOS
Keychain, or the one containers/signin.sh wrote. The home is never shared:
one job cannot leave a setting, a hook or a cached package behind for the
next, whatever repository it was reviewing.

Inside the container agy runs with --dangerously-skip-permissions: it may
run any command and edit any file it can reach, and what it can reach is the
working copy. agy still runs PreToolUse hooks there. The job's home holds
one, mounted read-only with the job's policy file, which refuses agy's
built-in web, browser, MCP and subagent tools unless the job allows web
search. It does not stop a command such as curl from reaching the network.
The patch is computed inside the container as well, so the host never runs
git over files agy has written.
"""

from __future__ import annotations

import base64
import binascii
import fcntl
import json
import os
import pwd
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Generator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import agybin
from .state import (
    INHERITED_STATE_DIR_ENV,
    PLUGIN_DATA_ENV,
    codex_state_root,
    locked,
    read_json,
    state_root,
    write_json,
)

IMAGE_ENV = "AGY_IMAGE"
DEFAULT_IMAGE = "agy-sandbox:experiment"
HOME_ENV = "AGY_CONTAINER_HOME"
WORKSPACE_PROBE = ".agy-mount-probe-"  # plus a random suffix, see state_mountable
JOB_MOUNT = "container"  # the one job subdirectory the container may write
DOCKER_TIMEOUT = 60
# Git configuration for every command in the container, agy's included. The
# working copy was created by the host user; through a virtual machine's
# shared filesystem its owner can differ from the container's user, and git
# then refuses the repository as "dubious ownership". Nothing outside the
# working copy is mounted, so trusting every directory costs nothing. An
# identity lets agy commit inside the copy if it wants to (only the patch
# leaves the container), and signing is off because there is no key.
_GIT_CONFIG = (
    ("safe.directory", "*"),
    ("user.name", "agy plugin"),
    ("user.email", "agy-plugin@localhost"),
    ("commit.gpgsign", "false"),
)
GIT_ENV = (
    f"--env=GIT_CONFIG_COUNT={len(_GIT_CONFIG)}",
    *[
        flag
        for i, (key, value) in enumerate(_GIT_CONFIG)
        for flag in (f"--env=GIT_CONFIG_KEY_{i}={key}", f"--env=GIT_CONFIG_VALUE_{i}={value}")
    ],
)


# For every job container. Jobs run as the host user, who holds no
# capabilities, so dropping them all and refusing new privileges changes
# nothing a build or test needs; it closes setuid programs and file
# capabilities in the image. The process limit stops a fork bomb from taking
# the Docker virtual machine down with it.
HARDENING = ("--cap-drop=ALL", "--security-opt=no-new-privileges", "--pids-limit=8192")


def docker_bin() -> Path | None:
    found = shutil.which("docker")
    return Path(found) if found else None


def image_name() -> str:
    return os.environ.get(IMAGE_ENV) or DEFAULT_IMAGE


TOKEN_FILE = "antigravity-oauth-token"  # noqa: S105 -- a file name, not a secret
KEYCHAIN_TOOL = "/usr/bin/security"
KEYCHAIN_SERVICE = "gemini"
KEYCHAIN_ACCOUNT = "antigravity"
KEYRING_PREFIX = "go-keyring-base64:"
DEFAULT_SETTINGS = {"enableTerminalSandbox": False}
HOOKS_FILE = "hooks.json"  # agy reads PreToolUse hooks from this file in its home
# The directories under ~/.gemini where agy looks for HOOKS_FILE. In an image
# built with agy 1.5.24, agy ran the hook from config/ and, when only
# antigravity-cli/ had the file, logged that it loaded the hook but never ran
# it (observed 7 December 2026; see NOTES.md). The
# container mounts the trusted copy at both, so either layout gets the hook.
HOOK_DIRS = ("antigravity-cli", "config")
JOB_HOOKS = "container-hooks.json"  # the trusted copy, in the job directory, mounted over the home's
POLICY_FILE = "policy.json"


def signin_home() -> Path:
    """Where containers/signin.sh leaves a container-only sign-in and settings.

    One per user, beside the host's own ~/.gemini rather than inside a state
    directory, so every state directory (per plugin install, or per test)
    shares the one sign-in. It is never mounted into a job; each job gets a
    copy.
    """
    explicit = os.environ.get(HOME_ENV)
    if explicit:
        return Path(explicit).resolve()
    return Path.home() / ".gemini" / "agy-container-home"


def _readable_token(token: Path) -> tuple[float, bytes] | None:
    """The token file's modification time and contents, or None when it is missing, empty or not JSON.

    The contents returned are the bytes that were parsed, so a job copies
    exactly what was checked. A file agy is rewriting at this moment fails
    to parse and is skipped for this round rather than copied half-written.
    """
    try:
        mtime = token.stat().st_mtime
        data = token.read_bytes()
    except OSError:
        return None
    checked = _signin_json(data)
    return (mtime, checked) if checked else None


def _signin_json(data: bytes) -> bytes | None:
    """`data` when it is a JSON object holding a token, the shape of agy's token file; otherwise None."""
    try:
        parsed = json.loads(data)
    except (ValueError, RecursionError):
        return None
    return data if isinstance(parsed, dict) and parsed.get("token") else None


def _keychain_signin() -> tuple[float, bytes] | None:
    """The host agy's sign-in from the macOS Keychain as token-file bytes, with its modification time.

    Unless WSL_INTEROP is set, agy on macOS keeps its sign-in in the login
    Keychain (service "gemini", account "antigravity") and leaves a null
    token in its token file. The Keychain value is the JSON the file would
    hold, stored base64-encoded behind go-keyring's prefix, so a job gets
    what a file sign-in would have given it. Reading it raises no prompt,
    because go-keyring writes the item through /usr/bin/security.

    The Keychain belongs to the user rather than to $HOME, so it is read only
    when $HOME is the user's own home directory. A test, or anything else
    that points HOME elsewhere, gets no sign-in from it.

    Any failure means no sign-in from the Keychain, never an error, so a
    usable token file or container sign-in still serves the job.
    """
    if sys.platform != "darwin" or Path.home() != _own_home():
        return None
    query = [KEYCHAIN_TOOL, "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", KEYCHAIN_ACCOUNT]
    try:
        attributes = _ask_keychain(query)
        value = _ask_keychain([*query, "-w"])
    except (OSError, subprocess.TimeoutExpired):
        return None
    if attributes.returncode != 0 or value.returncode != 0:
        return None
    checked = _signin_json(_keyring_value(value.stdout.strip()))
    return (_keychain_mtime(attributes.stdout), checked) if checked else None


def _ask_keychain(command: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=10, check=False)


def _own_home() -> Path | None:
    """The user's home directory from the user database, or None when it has no entry."""
    try:
        return Path(pwd.getpwuid(os.getuid()).pw_dir)
    except KeyError:
        return None


def _keyring_value(stored: str) -> bytes:
    """The bytes go-keyring stored: base64 behind its prefix, or the plain text without one."""
    if not stored.startswith(KEYRING_PREFIX):
        return stored.encode()
    try:
        return base64.b64decode(stored[len(KEYRING_PREFIX) :].encode("ascii"), validate=True)
    except (binascii.Error, UnicodeEncodeError):
        return b""


def _keychain_mtime(attributes: str) -> float:
    """The item's modification time from `security find-generic-password` output, or 0 when absent.

    The line reads `"mdat"<timedate>=0x... "20261124033118Z\\000"`, a UTC time.
    """
    match = re.search(r'"mdat"<timedate>=\S+\s+"(\d{14})Z', attributes)
    if not match:
        return 0.0
    try:
        stamp = datetime.strptime(match.group(1), "%Y%m%d%H%M%S")
    except ValueError:
        return 0.0
    return stamp.replace(tzinfo=timezone.utc).timestamp()


def _newest_signin() -> tuple[str, Path, bytes] | None:
    """The label, directory and checked token bytes of the newest readable sign-in.

    The host's sign-in is in its token file or in the Keychain, depending on
    whether agy ran with WSL_INTEROP set. Both are labelled "host" and take
    their settings from the host's agy home.
    """
    host = agybin.agy_home()
    signin = signin_home() / ".gemini" / "antigravity-cli"
    candidates = (
        ("host", host, _readable_token(host / TOKEN_FILE)),
        ("host", host, _keychain_signin()),
        ("container", signin, _readable_token(signin / TOKEN_FILE)),
    )
    best: tuple[float, str, Path, bytes] | None = None
    for label, directory, readable in candidates:
        if readable is not None and (best is None or readable[0] > best[0]):
            best = (readable[0], label, directory, readable[1])
    return best[1:] if best else None


def signin_source() -> tuple[str, Path] | None:
    """Which sign-in a job copies: ("host", dir) or ("container", dir), whichever token is newer.

    The host's own `agy` sign-in works inside a container unchanged (a fresh
    container listed the Gemini 4 Argon models with a copy, 7 November
    2026), so a morning sign-in on the host covers container jobs too. It is
    read from ~/.gemini/antigravity-cli or, on macOS, from the Keychain. The
    container sign-in from containers/signin.sh is used when it is newer,
    or when the host has no sign-in a container can use, as on a Linux host
    whose agy keeps its token in the Secret Service keyring.
    """
    found = _newest_signin()
    return (found[0], found[1]) if found else None


def _job_settings(label: str, source: Path) -> bytes:
    """settings.json for a job's home.

    The container sign-in's settings were written for containers by
    containers/signin.sh and are copied as they are. From the host's settings
    only the Google Cloud project and location are taken: its permission
    rules, hooks and servers belong to the host, and agy's own terminal
    sandbox cannot start under Docker's default seccomp profile.
    """
    path = source / "settings.json"
    if label == "container" and path.is_file():
        return path.read_bytes()
    settings = dict(DEFAULT_SETTINGS)
    try:
        host = json.loads(path.read_bytes())
    except (OSError, ValueError):
        host = {}
    if isinstance(host, dict) and "gcp" in host:
        settings["gcp"] = host["gcp"]
    return (json.dumps(settings) + "\n").encode()


def job_home(job_dir: Path) -> Path:
    """The job's own HOME inside its mounted subdirectory."""
    return job_mount(job_dir) / "home"


def hook_settings(plugin_root: Path, job_dir: Path) -> bytes:
    """The hooks.json that runs the plugin's policy hook on every tool call in the container.

    The hook reads the job's policy file, which is mounted read-only at its
    host path, and logs into the job's mounted subdirectory.
    """
    command = agybin.hook_shell_command("python3", plugin_root / "scripts" / "agy_hook.py", job_dir, job_mount(job_dir))
    hooks = {
        "agy-plugin-policy": {
            "PreToolUse": [{"matcher": ".*", "hooks": [{"type": "command", "command": command, "timeout": 30}]}]
        }
    }
    return (json.dumps(hooks, indent=2) + "\n").encode()


def seed_home(job_dir: Path, hooks: bytes | None = None) -> Path:
    """Give the job its own home with a copy of the newer sign-in and settings, and return it.

    The home belongs to one job: a new job starts empty, so nothing a job on
    another repository did can reach it. Within a job the home persists
    between rounds, because agy keeps the conversation it resumes with
    (conversations/<id>.db) and its plan artifacts there; only the sign-in
    and settings are written afresh each round, so a new sign-in or a
    setting agy changed does not carry over. The refresh token in the copy
    keeps working: refreshing does not rotate it, so copies refreshed
    independently stay valid until the pool session ends.

    With hooks, the job directory gets the trusted copy that the container
    mounts read-only over each of the home's hooks.json files (HOOK_DIRS),
    and the home gets the same bytes at each mount point.
    """
    if hooks is not None:
        (job_dir / JOB_HOOKS).write_bytes(hooks)
    found = _newest_signin()
    # Every directory below the job directory is agent-writable, so a round
    # could have replaced one with a link to somewhere on the host. Descend
    # with directory descriptors that refuse links, and write through them.
    fd = os.open(str(job_dir), os.O_RDONLY | os.O_DIRECTORY)
    try:
        for name in (JOB_MOUNT, "home", ".gemini", "antigravity-cli"):
            fd = _descend(fd, name)
        if found is None:
            _write_private(fd, "settings.json", (json.dumps(DEFAULT_SETTINGS) + "\n").encode())
        else:
            label, source, token = found
            _write_private(fd, TOKEN_FILE, token)
            _write_private(fd, "settings.json", _job_settings(label, source))
        if hooks is not None:
            _write_private(fd, HOOKS_FILE, hooks)
    finally:
        os.close(fd)
    if hooks is not None:
        for directory in HOOK_DIRS[1:]:
            fd = os.open(str(job_dir), os.O_RDONLY | os.O_DIRECTORY)
            try:
                for name in (JOB_MOUNT, "home", ".gemini", directory):
                    fd = _descend(fd, name)
                _write_private(fd, HOOKS_FILE, hooks)
            finally:
                os.close(fd)
    return job_home(job_dir)


def remove_signin(job_dir: Path) -> None:
    """Delete the sign-in copy from the job's home once a round has ended.

    seed_home writes a fresh copy at the start of every round, so between
    rounds the file would only be a plain-text credential left on disk. Best
    effort: a home a round has rearranged is refused by the next seed_home.
    """
    try:
        fd = os.open(str(job_dir), os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return
    try:
        for name in (JOB_MOUNT, "home", ".gemini", "antigravity-cli"):
            child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        os.unlink(TOKEN_FILE, dir_fd=fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _descend(parent_fd: int, name: str) -> int:
    """Open (creating if needed) the directory `name` under parent_fd, refusing a link.

    On success the parent descriptor is closed and the child returned; on
    failure the parent stays open for the caller to close.
    """
    try:
        os.mkdir(name, 0o700, dir_fd=parent_fd)
    except FileExistsError:
        pass
    try:
        child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
    except OSError as exc:
        raise RuntimeError(f"the job's home component {name!r} is not a plain directory: {exc.strerror}") from exc
    os.close(parent_fd)
    return child


def _write_private(dir_fd: int, name: str, data: bytes) -> None:
    """Replace a file under dir_fd with a new one of mode 0600, never writing through what a round left.

    Whatever is at `name` is removed first: a link, a named pipe (opening it
    would block) or a hard link to a file elsewhere (truncating it would
    change that file). A directory there cannot be unlinked, so seeding fails.
    """
    try:
        os.unlink(name, dir_fd=dir_fd)
    except FileNotFoundError:
        pass
    except (IsADirectoryError, PermissionError) as exc:
        raise RuntimeError(f"the job's home file {name!r} is not a plain file: {exc.strerror}") from exc
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dir_fd)
    with os.fdopen(fd, "wb") as handle:
        os.fchmod(handle.fileno(), 0o600)  # the umask may have narrowed it; never widened
        handle.write(data)


def export_home(job_dir: Path) -> Path:
    """An empty home for the export container, created afresh each time.

    The export runs python and git with the working copy writable, so it
    must not pick up start-up files a round planted in the job's home
    (a sitecustomize module, a user git configuration).
    """
    home = job_mount(job_dir) / "export-home"
    if home.is_symlink() or home.is_file():
        home.unlink()
    elif home.is_dir():
        remove_tree(home)
    home.mkdir(parents=True)
    return home


def remove_tree(path: Path) -> None:
    """rmtree that first makes directories a round left read-only writable again."""

    def retry(func, target, _exc):
        parent = os.path.dirname(target)
        for candidate in (target, parent):
            try:
                # Never through a link: the tree is agy-written, and a link's target is not ours to change.
                os.chmod(candidate, 0o700, follow_symlinks=False)
            except (OSError, NotImplementedError):
                pass
        func(target)

    shutil.rmtree(path, onerror=retry)


def _same_existing_file(left: Path, right: Path) -> bool:
    try:
        return os.path.samefile(left, right)
    except OSError:
        return False


def _paths_overlap(wanted: Path, real: Path) -> bool:
    """True when wanted and real are equal or one is an ancestor of the other.

    Checks both canonical path strings and filesystem identity (for existing
    paths on case-insensitive filesystems where realpath preserves caller case).
    """
    if wanted == real or wanted in real.parents or real in wanted.parents:
        return True
    if any(_same_existing_file(candidate, real) for candidate in (wanted, *wanted.parents)):
        return True
    return any(_same_existing_file(wanted, candidate) for candidate in (real, *real.parents))


def overlaps_protected(directory: Path) -> str | None:
    """Why a --read-dir may not be mounted: it would expose the sign-in or other jobs' state."""
    wanted = Path(os.path.realpath(directory))
    gemini_root = agybin.agy_home().parent
    protected_dirs = [
        ("the container sign-in", signin_home()),
        ("the host's agy sign-in", agybin.agy_home()),
        # agy 1.5.23+ stores shared config, hooks.json, projects and local MCP
        # credentials under ~/.gemini/config alongside antigravity-cli/. List
        # config/ explicitly too so a symlinked ~/.gemini/config is still caught.
        ("the host's agy configuration", gemini_root / "config"),
        ("the host's agy configuration", gemini_root),
        ("the plugin's state directory", state_root()),
        # Both clients' jobs keep token copies in their homes. A Codex run points
        # state_root() at its own directory, so Claude Code's default locations
        # are listed here too.
        ("the Codex job state directory", codex_state_root()),
        ("Claude Code's plugin data", Path.home() / ".claude" / "plugins" / "data"),
        ("the fallback job state directory", Path(tempfile.gettempdir()) / "agy-companion"),
    ]
    if inherited := os.environ.get(INHERITED_STATE_DIR_ENV):
        protected_dirs.append(("the inherited job state directory", Path(inherited)))
    if plugin_data := os.environ.get(PLUGIN_DATA_ENV):
        protected_dirs.append(("Claude Code's plugin data", Path(plugin_data)))
    if config_dir := os.environ.get("CLAUDE_CONFIG_DIR"):
        protected_dirs.append(("Claude Code's configured plugin data", Path(config_dir) / "plugins" / "data"))
    for label, protected in protected_dirs:
        real = Path(os.path.realpath(protected))
        if _paths_overlap(wanted, real):
            return f"{directory} overlaps {label} ({protected})"
    return None


# The time a refresh must finish by, while one runs. Every docker call made in
# that time is cut short at it, so REFRESH_SECONDS bounds the whole refresh.
_refresh_deadline: float | None = None


def _remaining() -> float:
    return float("inf") if _refresh_deadline is None else _refresh_deadline - time.monotonic()


def _docker(*args: str, timeout: float = DOCKER_TIMEOUT) -> subprocess.CompletedProcess | None:
    binary = docker_bin()
    if not binary:
        return None
    timeout = max(1.0, min(timeout, _remaining()))
    try:
        return subprocess.run([str(binary), *args], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None


def daemon_reachable() -> bool:
    proc = _docker("info", "--format", "{{.ServerVersion}}", timeout=15)
    return bool(proc and proc.returncode == 0)


def image_present(image: str | None = None) -> bool:
    proc = _docker("image", "inspect", "--format", "{{.Id}}", image or image_name(), timeout=15)
    return bool(proc and proc.returncode == 0)


_image_versions: dict[str, tuple[int, ...]] = {}


def image_version(image: str | None = None, *, fresh: bool = False) -> tuple[int, ...] | None:
    """The agy version in an image, asked once per command unless fresh is set.

    A job start asks twice, once to decide on a refresh and once to check the
    minimum, and each asking starts a container. Only an answer is kept: a
    probe that failed (a timeout, a busy daemon) is asked again next time.
    """
    image = image or image_name()
    if fresh or image not in _image_versions:
        version = _ask_image_version(image)
        if version is None:
            _image_versions.pop(image, None)
            return None
        _image_versions[image] = version
    return _image_versions[image]


def forget_image_versions() -> None:
    """Drop the kept versions, at the start of a command or when another process may have retagged the image."""
    _image_versions.clear()


def _ask_image_version(image: str) -> tuple[int, ...] | None:
    proc = _docker(
        "run",
        "--rm",
        "--pull=never",
        "--network=none",
        f"--user={os.getuid()}:{os.getgid()}",
        image,
        "--version",
        timeout=30,
    )
    return agybin.parse_version(proc.stdout + proc.stderr) if proc and proc.returncode == 0 else None


def image_user(image: str | None = None) -> str | None:
    """The image's USER as docker reports it ("501:20", "agent" or ""), or None when the inspection failed."""
    proc = _docker("image", "inspect", "--format", "{{.Config.User}}", image or image_name(), timeout=15)
    if not proc or proc.returncode != 0:
        return None
    return proc.stdout.strip()


def image_user_matches(user: str | None) -> bool:
    """Whether the image was built for this user.

    Jobs run as the host user so bind-mounted files have one owner, and the
    image's own files (agy's home skeleton, uv) must belong to that same
    user. A numeric USER is compared; a name or no USER cannot be checked
    and passes; a failed inspection does not.
    """
    if user is None:
        return False
    uid, _, gid = user.partition(":")
    if not (uid.isdigit() and gid.isdigit()):
        return True
    return user == f"{os.getuid()}:{os.getgid()}"


# The agy layer ------------------------------------------------------------------
#
# containers/build.sh builds a base image (certificates, uv and the user) and
# tags it as base_image_name(). The image jobs run is that base plus one
# layer holding agy, built from AGY_LAYER. Google publishes agy releases most
# days and its installer always installs the latest, so a container job
# rebuilds only this layer when the image's agy is older than the host's.
# The Dockerfile reaches docker on standard input with no build context,
# because an installed plugin has no containers/ directory.

BASE_SUFFIX = "-base"
AGY_INSTALLER = "https://antigravity.google/cli/install.sh"
# Google's installer checks the download's SHA-512 against its manifest.
# Running agy in the same layer catches a failed download that still exits 0.
AGY_LAYER = """\
FROM {base}
USER root
RUN curl -fsSL --connect-timeout 20 --max-time 60 {installer} -o /tmp/install.sh \\
    && bash /tmp/install.sh --dir /opt/agy/bin \\
    && /opt/agy/bin/agy --version \\
    && rm /tmp/install.sh
ENV PATH=/opt/agy/bin:${{PATH}}
USER {user}
ENTRYPOINT ["agy"]
"""
REFRESH_SECONDS = 60  # the most a job start spends updating agy; one update took about 15 seconds on Colima
BUILD_TIMEOUT = 600  # for containers/build.sh, which shows the build's progress
PRUNE_TIMEOUT = 15
TAG_RESERVE = 15  # kept back from a refresh's build for checking and tagging the new image
RETRY_SECONDS = 3600
IMAGE_LABEL = "contained-antigravity.image=sandbox"
BUILD_TIMED_OUT = "the build took longer than"


def base_image_name(image: str | None = None) -> str:
    """The base image's tag: the image's tag with -base appended, such as agy-sandbox:experiment-base."""
    image = image or image_name()
    repository, colon, tag = image.rpartition(":")
    if colon and "/" not in tag:
        return f"{repository}:{tag}{BASE_SUFFIX}"
    return f"{image}:latest{BASE_SUFFIX}"


def refresh_record() -> Path:
    """The lock file and the record of the last refresh attempt for this image.

    It sits beside the container sign-in, not in a state directory, because
    the Claude Code and Codex installs keep separate state but share the image.
    """
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", image_name())
    return signin_home().parent / f"contained-antigravity-refresh-{safe}.json"


def _version_text(version: tuple[int, ...] | None) -> str:
    return ".".join(map(str, version)) if version else "unknown"


def _last_line(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1] if lines else ""


def _run_build(dockerfile: str, iidfile: Path, show_progress: bool, timeout: float) -> str | None:
    """Run docker build with the Dockerfile on standard input; None on success, else the reason."""
    binary = docker_bin()
    if not binary:
        return "docker is not installed or not on PATH"
    command = [str(binary), "build", "--no-cache", f"--iidfile={iidfile}", "-"]
    try:
        proc = subprocess.run(command, input=dockerfile, capture_output=not show_progress, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return f"{BUILD_TIMED_OUT} {int(timeout)} seconds"
    except OSError as exc:
        return f"docker could not start: {exc}"
    if proc.returncode != 0 or not iidfile.is_file():
        return _last_line(proc.stderr or "") or f"docker build exited with status {proc.returncode}"
    return None


def _base_state(base: str) -> tuple[str, str | None]:
    """Whether the base image is "present" (with its USER), "missing", or "unknown" because docker did not say."""
    proc = _docker("image", "inspect", "--format", "{{.Config.User}}", base, timeout=15)
    if proc is None:
        return "unknown", None
    if proc.returncode == 0:
        return "present", proc.stdout.strip()
    if "no such image" in (proc.stderr or "").lower():
        return "missing", None
    return "unknown", None


def build_agy_layer(show_progress: bool = False, timeout: float = BUILD_TIMEOUT) -> tuple[tuple[int, ...] | None, str]:
    """Build the base image plus a fresh agy layer and tag the result as the image.

    Returns the new image's agy version and an empty string, or None and the
    reason it failed. The base must have been built for this user, and the
    new image is tagged only after its agy runs and meets the minimum
    version, so a failed build leaves the previous image in place. Untagged
    images and build cache this project's builds left behind are deleted.
    """
    base = base_image_name()
    state, user = _base_state(base)
    if state == "missing":
        return None, f"the base image {base} is not built; run containers/build.sh from the plugin's source repository"
    if user is None:
        return None, f"docker could not inspect the base image {base}"
    if user != f"{os.getuid()}:{os.getgid()}":
        return (
            None,
            f"the base image {base} was built for user {user}, not {os.getuid()}:{os.getgid()}; "
            "run containers/build.sh",
        )
    dockerfile = AGY_LAYER.format(base=base, installer=AGY_INSTALLER, user=user or "root")
    with tempfile.TemporaryDirectory() as tmp:
        iidfile = Path(tmp) / "image-id"
        problem = _run_build(dockerfile, iidfile, show_progress, timeout)
        if problem:
            return None, problem
        image_id = iidfile.read_text().strip()
    if not image_id:
        return None, "docker build reported no image ID"
    version = image_version(image_id)
    problem = agybin.version_problem(version)
    if version is None or problem:
        _docker("image", "rm", image_id)
        return None, f"in the new image, {problem}"
    tagged = _docker("tag", image_id, image_name())
    if not tagged or tagged.returncode != 0:
        return None, f"docker could not tag {image_id} as {image_name()}"
    _image_versions[image_name()] = version
    _prune()
    return version, ""


def _prune() -> None:
    """Delete what earlier builds left, unless a refresh has run out of time; the next build catches up.

    A prune fails when another runs at the same time, such as the test
    suite's, and that failure is ignored for the same reason. Each build
    also leaves its agy layer, about 440 MB, in the build cache, which an
    image prune does not touch; the builder prune removes those entries
    except the one the new image still uses.
    """
    for command in (
        ("image", "prune", "--force", "--filter", f"label={IMAGE_LABEL}"),
        ("builder", "prune", "--force", "--filter", f"description~={re.escape(AGY_INSTALLER)}"),
    ):
        if _remaining() < 2:
            return
        _docker(*command, timeout=PRUNE_TIMEOUT)


def _tried_recently(record: object, wanted: tuple[int, ...], current: tuple[int, ...] | None) -> bool:
    """Whether a recent attempt already left the image at current, short of wanted.

    Only an image that meets the minimum is ever left alone, because a job
    cannot run on one that does not.
    """
    if current is None or current < agybin.MIN_VERSION or not isinstance(record, dict):
        return False
    at = record.get("at")
    return (
        record.get("wanted") == _version_text(wanted)
        and record.get("image") == _version_text(current)
        and isinstance(at, (int, float))
        and 0 <= time.time() - at < RETRY_SECONDS
    )


@contextmanager
def _refresh_lock(seconds: float) -> Generator[bool, None, None]:
    """Hold the refresh lock, giving up after seconds; yields whether it is held.

    It shares its file with state.locked(refresh_record()), which build_cli uses.
    """
    path = refresh_record()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(f"{path}.lock", "w") as lock:
        deadline = time.monotonic() + seconds
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    yield False
                    return
                time.sleep(0.5)
        try:
            yield True
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _note(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def refresh_image(host_version: tuple[int, ...] | None) -> None:
    """Rebuild the image's agy layer before a container job when its agy is older than the host's.

    The wanted version is the host's agy or the plugin's minimum, whichever
    is newer. A refresh never stops a job: when the image cannot be updated
    the job runs on it as it is, and unavailable_reason() still refuses an
    image below the minimum. The whole refresh, waiting for another job's
    included, is bounded by REFRESH_SECONDS, which a foreground job's wait
    also counts. A build that succeeds or runs out of time and leaves the
    image short of the wanted version, or a base image docker says is
    missing, is not tried again for the same two versions within
    RETRY_SECONDS: the Linux release can lag the macOS one, and each attempt
    downloads agy again. Any other failure is tried again by the next job.
    Notes go to standard error.
    """
    global _refresh_deadline
    _refresh_deadline = time.monotonic() + REFRESH_SECONDS
    try:
        _refresh(host_version)
    except OSError as exc:
        _note(f"Note: could not update agy in the image: {exc}.")
    finally:
        _refresh_deadline = None


def _refresh(host_version: tuple[int, ...] | None) -> None:
    wanted = max(agybin.MIN_VERSION, host_version or agybin.MIN_VERSION)
    # A job that cannot run in a container anyway (no sign-in to copy, a state
    # directory the container cannot write) falls back to host isolation, so
    # it would only wait for an image it does not use.
    if signin_source() is None or not (daemon_reachable() and image_present() and image_user_matches(image_user())):
        return
    current = image_version()
    # An unreadable version (a slow start, a busy daemon) is not a reason to
    # download agy again; unavailable_reason() asks once more and refuses an
    # image whose version it still cannot read.
    if current is None or current >= wanted or not state_mountable():
        return
    with _refresh_lock(max(0.0, _remaining())) as held:
        if not held:
            # The other job may retag the image; the minimum check asks again.
            forget_image_versions()
            _note(f"Note: another job is still updating agy in the image {image_name()}; this one did not wait.")
            return
        # Another job may have refreshed the image while this one waited.
        current = image_version(fresh=True)
        if current is None or current >= wanted or _tried_recently(read_json(refresh_record()), wanted, current):
            return
        _refresh_locked(current, wanted)


def _remember(wanted: tuple[int, ...], image: tuple[int, ...] | None) -> None:
    write_json(refresh_record(), {"wanted": _version_text(wanted), "image": _version_text(image), "at": time.time()})


def _refresh_locked(current: tuple[int, ...] | None, wanted: tuple[int, ...]) -> None:
    """Rebuild the agy layer if the base image exists, and remember an outcome that retrying soon would not change."""
    image, base = image_name(), base_image_name()
    state, _user = _base_state(base)
    if state != "present":
        if state == "missing":
            _remember(wanted, current)
        _note(
            f"Note: agy in the image {image} is {_version_text(current)}, older than {_version_text(wanted)}, "
            + (
                f"and the base image {base} it would be rebuilt from is missing. Run containers/build.sh once "
                "from the plugin's source repository so that later jobs update agy themselves."
                if state == "missing"
                else f"and docker could not inspect the base image {base}; the next job tries again."
            )
        )
        return
    budget = _remaining() - TAG_RESERVE
    if budget < 10:
        _note("Note: no time was left to update agy in the image; the next job tries again.")
        return
    _note(
        f"Updating agy in the image {image} from {_version_text(current)} to Google's latest release "
        f"(the host has {_version_text(wanted)}); only the agy layer is rebuilt."
    )
    version, problem = build_agy_layer(timeout=budget)
    if not version:
        if problem.startswith(BUILD_TIMED_OUT):
            _remember(wanted, current)
            problem += f"; containers/build.sh allows {BUILD_TIMEOUT // 60} minutes"
        _note(f"Note: could not update agy in the image: {problem}.")
        return
    _note(f"The image now has agy {_version_text(version)}.")
    _remember(wanted, version)
    if version < wanted:
        _note(
            f"Note: Google's latest Linux release is still older than {_version_text(wanted)}; "
            f"jobs try again after {RETRY_SECONDS // 60} minutes."
        )


def build_cli() -> int:
    """Add the agy layer to the base image, for containers/build.sh."""
    with locked(refresh_record()):
        version, problem = build_agy_layer(show_progress=True)
    if not version:
        print(f"Could not add agy to {base_image_name()}: {problem}.", file=sys.stderr)
        return 1
    print(f"Built {image_name()} with agy {_version_text(version)}.")
    return 0


def job_mount(job_dir: Path) -> Path:
    return job_dir / JOB_MOUNT


def state_mountable() -> bool:
    """Whether the container can write into the plugin's state directory.

    A Docker virtual machine on macOS shares only some host directories
    (Colima shares the home directory, not /var/folders), so a state root in
    the system temporary directory cannot hold a job. The probe touches a
    file in the state root from inside the container. The name is fresh
    each time: the virtual machine's shared filesystem caches a file the host
    has since deleted, and touching that name again creates nothing the host
    can see.
    """
    probes = []
    for directory in (state_root(),):
        directory.mkdir(parents=True, exist_ok=True)
        probes.append(directory / (WORKSPACE_PROBE + secrets.token_hex(4)))
    proc = _docker(
        "run",
        "--rm",
        f"--user={os.getuid()}:{os.getgid()}",
        "--entrypoint",
        "touch",
        *[f"--volume={p.parent}:{p.parent}" for p in probes],
        image_name(),
        *[str(p) for p in probes],
        timeout=DOCKER_TIMEOUT,
    )
    written = all(p.is_file() for p in probes)
    for probe in probes:
        probe.unlink(missing_ok=True)
    return bool(proc and proc.returncode == 0 and written)


def report() -> dict[str, object]:
    binary = docker_bin()
    reachable = bool(binary) and daemon_reachable()
    present = reachable and image_present()
    user = image_user() if present else None
    version = image_version() if present else None
    source = signin_source()
    return {
        "image_agy_version": ".".join(map(str, version)) if version else None,
        "image_version_problem": agybin.version_problem(version) if present else None,
        "docker": str(binary) if binary else None,
        "docker_reachable": reachable,
        "image": image_name(),
        "image_present": present,
        "image_user": user,
        "image_user_matches": present and image_user_matches(user),
        "image_base": base_image_name(),
        "image_base_state": _base_state(base_image_name())[0] if present else None,
        "state_mountable": present and state_mountable(),
        "signin_home": str(signin_home()),
        "container_signed_in": source is not None,
        "signin_source": (source or ("none",))[0],
    }


def unavailable_reason(status: dict[str, object] | None = None) -> str | None:
    """Why a container job cannot start, or None when one can."""
    status = status if status is not None else report()
    if not status["docker"]:
        return "docker is not installed or not on PATH"
    if not status["docker_reachable"]:
        if shutil.which("colima"):
            return "the Docker daemon is not reachable; Colima is probably stopped: run `colima start`"
        return "the Docker daemon is not reachable (is Docker Desktop running?)"
    if not status["image_present"]:
        return (
            f"the image {status['image']} is not built (or was deleted); run containers/build.sh "
            "from the plugin's source repository. The container sign-in is kept, so no new sign-in is needed"
        )
    if not status["image_user_matches"]:
        if status["image_user"] is None:
            return f"docker could not inspect the image {status['image']}"
        return (
            f"the image {status['image']} was built for user {status['image_user']}, not "
            f"{os.getuid()}:{os.getgid()}; rebuild it with containers/build.sh"
        )
    if status["image_version_problem"]:
        if status["image_base_state"] == "present" and status["image_agy_version"]:
            return (
                f"image {status['image']}: {status['image_version_problem']}. Container jobs update agy in the "
                "image when they start and print a note when that fails; or run containers/build.sh"
            )
        return f"image {status['image']}: {status['image_version_problem']}; rebuild it with containers/build.sh"
    if not status["state_mountable"]:
        return (
            f"the container cannot write to the state directory {state_root()}; "
            "set AGY_COMPANION_STATE_DIR to a directory under your home"
        )
    if not status["container_signed_in"]:
        return (
            "agy is not signed in: run `agy login` in a terminal (containers use a copy of that "
            f"sign-in), or run containers/signin.sh for a container-only sign-in in {signin_home()}"
        )
    return None


def rewrite_policy(job_dir: Path, policy: dict[str, Any], isolation: str | None) -> None:
    """Change the policy of a job that has already run, while agy is stopped.

    A container job's file is rewritten in place: a container started within
    a second of a replacement can find no file at the mount (seen under Colima
    on 23 December 2026), and the hook would then refuse every tool. A host
    job's file is replaced, because agy can write to the job directory there
    and a write in place would follow a link it left.
    """
    path = job_dir / POLICY_FILE
    if isolation == "container":
        path.write_text(json.dumps(policy, indent=2) + "\n", encoding="utf-8")
    else:
        write_json(path, policy)


def container_name(job_id: str, generation: int) -> str:
    return f"agy-{job_id}-{generation}"


class Mounts:
    """What a job's containers may see, shared by the agy turn and the export
    so that a program agy relies on (a git filter in the home, say) is there
    for both."""

    def __init__(self, worktree: Path, job_dir: Path, plugin_root: Path, read_dirs: list[Path], writable: bool):
        self.worktree = worktree
        self.job_dir = job_dir
        self.job_mount = job_mount(job_dir)
        self.plugin_root = plugin_root
        self.read_dirs = read_dirs
        self.writable = writable
        self.home = job_home(job_dir)

    def prefix(self, name: str) -> list[str]:
        """docker run options: identity, environment and the volumes."""
        binary = docker_bin()
        if not binary:
            raise RuntimeError("docker is not installed or not on PATH")
        if not self.home.is_dir():
            raise RuntimeError(f"the job's home {self.home} has not been seeded")
        policy = self.job_dir / POLICY_FILE
        hooks = self.job_dir / JOB_HOOKS
        # Docker would create a missing source as a directory on the host.
        for path in (policy, hooks):
            if not path.is_file():
                raise RuntimeError(f"the job's {path.name} has not been written")
        home_hooks = [self.home / ".gemini" / directory / HOOKS_FILE for directory in HOOK_DIRS]
        command = [
            str(binary),
            "run",
            "--rm",
            "--init",
            *HARDENING,
            f"--name={name}",
            f"--user={os.getuid()}:{os.getgid()}",
            f"--env=HOME={self.home}",
            "--env=PYTHONDONTWRITEBYTECODE=1",
            # The plugin updates agy in the image through refresh_image(); /opt/agy/bin/agy is root-owned.
            "--env=AGY_CLI_DISABLE_AUTO_UPDATE=true",
            *GIT_ENV,
            f"--volume={self.worktree}:{self.worktree}" + ("" if self.writable else ":ro"),
            f"--volume={self.job_mount}:{self.job_mount}",
            f"--volume={self.plugin_root}:{self.plugin_root}:ro",
            # Read-only, so agy cannot change its own policy or remove the hook.
            f"--volume={policy}:{policy}:ro",
            *(f"--volume={hooks}:{target}:ro" for target in home_hooks),
        ]
        for directory in self.read_dirs:
            command.append(f"--volume={directory}:{directory}:ro")
        command.append(f"--workdir={self.worktree}")
        return command


def wrap(agy_args: list[str], *, name: str, mounts: Mounts) -> list[str]:
    """The docker command that runs agy's arguments inside the container.

    agy_args comes from agybin.build_command without the binary, which the
    image's entrypoint supplies. --init gives the container a real init, so
    the SIGTERM that docker forwards on stop reaches agy and its children.
    A read-only round (a review, a plan, or a task round with --read-only)
    mounts the working copy read-only, which is what enforces it: inside the
    container agy has no permission checks.
    """
    command = mounts.prefix(name)
    command.insert(2, "--interactive")
    return command + [image_name(), *agy_args[1:], *agybin.SKIP_PERMISSIONS_FLAGS]


def export_command(baseline: str, *, name: str, mounts: Mounts, home: Path) -> list[str]:
    """A docker command that computes the job's patch inside the container,
    into the job's mounted subdirectory.

    It runs with an empty home, python in isolated mode and no user or
    system git configuration, so nothing a round left behind runs here.
    """
    companion = mounts.plugin_root / "scripts" / "agy_companion.py"
    prefix = [f"--env=HOME={home}" if o.startswith("--env=HOME=") else o for o in mounts.prefix(name)]
    return [
        *prefix,
        "--env=GIT_CONFIG_GLOBAL=/dev/null",
        "--env=GIT_CONFIG_NOSYSTEM=1",
        "--entrypoint",
        "python3",
        image_name(),
        "-I",
        str(companion),
        "_export",
        str(mounts.worktree),
        baseline,
        str(mounts.job_mount),
    ]


def remove(name: str, timeout: float = 30) -> bool:
    """Stop and remove the container, if it still exists, and say whether it is gone.

    Stopping the docker client does not stop the container, so this runs
    after every turn. When the removal itself fails or times out, Docker is
    asked whether the container still exists; False means it does, or that
    Docker could not say.
    """
    removed = _docker("rm", "--force", name, timeout=timeout)
    if removed is not None and removed.returncode == 0:
        return True
    listed = _docker("ps", "--all", "--quiet", "--filter", f"name=^{name}$", timeout=timeout)
    return bool(listed and listed.returncode == 0 and not listed.stdout.strip())
