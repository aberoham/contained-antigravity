"""Git helpers: review targets and context, job worktrees, and change export.

Every agy job runs in a detached worktree that starts from the user's HEAD
plus their uncommitted and untracked changes, so agy never touches the
user's checkout. The starting state is committed inside the worktree as a
baseline, and a rescue job's changes are the diff from that baseline.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path
from typing import Any

MAX_UNTRACKED_BYTES = 256 * 1024
MAX_INLINE_DIFF_BYTES = 400 * 1024
# A diff over the inline limit is written to this file at the root of
# the job's working copy, where agy reads it. A container copy has no history
# to compute the diff from.
REVIEW_DIFF_FILE = ".agy-review.diff"
LARGE_DIFF_NOTE = (
    f"(too large to include; read it from the file {REVIEW_DIFF_FILE} at the root of the working copy. "
    "That file is not part of the change.)"
)
AGENTS_DIR = ".agents"
# agy loads workspace customization manifests and hooks from both .agents and
# singular .agent (confirmed in agy 1.5.21).
AGENTS_DIRS = (AGENTS_DIR, ".agent")
HOOKS_PATH = os.path.join(AGENTS_DIR, "hooks.json")
# Never exported: files that commands run in the working copy leave behind,
# and in host mode the .agents/.agent directories, which install_hooks reserves
# for the plugin's own hook (matched case-insensitively, as a case-insensitive
# filesystem would). A container job keeps the repository's own .agents/.agent
# files on HEAD, so its edits there are exported like any other.
CONTAINER_EXPORT_EXCLUDES = (
    ":(exclude,glob)**/__pycache__/**",
    ":(exclude,glob)**/*.pyc",
    ":(exclude,glob)**/.pytest_cache/**",
)
EXPORT_EXCLUDES = (
    *(
        pattern
        for directory in AGENTS_DIRS
        for pattern in (f":(exclude,icase,glob){directory}", f":(exclude,icase,glob){directory}/**")
    ),
    *CONTAINER_EXPORT_EXCLUDES,
)
BASELINE_IDENTITY = ["-c", "user.name=agy plugin", "-c", "user.email=agy-plugin@localhost"]


class GitError(RuntimeError):
    pass


# The plugin's own git calls run outside every sandbox, so they must not run
# programs the repository configures: hooks (post-checkout and post-commit run
# even with --no-verify) and the fsmonitor helper. Diff commands also pass
# --no-ext-diff and --no-textconv. The remaining settings keep the output
# machine-readable whatever the user's own configuration says: colour would
# corrupt the patches that create_worktree and export_changes feed to git
# apply, line-ending conversion would make `git add` refuse agy's files, and
# commit signing would make the baseline commit prompt or fail.
SAFE_GIT = [
    "git",
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "core.fsmonitor=false",
    "-c",
    "color.ui=false",
    "-c",
    "color.diff=false",
    "-c",
    "color.status=false",
    "-c",
    "core.autocrlf=false",
    "-c",
    "core.safecrlf=false",
    "-c",
    "diff.orderFile=/dev/null",
    "-c",
    "commit.gpgsign=false",
    "-c",
    "log.showSignature=false",
]
# Options for every diff whose output is applied or shown as a patch. Each
# pins a detail that diff.* configuration could otherwise change: the a/ b/
# prefixes and the amount of context. (The order file is pinned in SAFE_GIT,
# because commit reads it too.)
PATCH_FORMAT = ["--no-ext-diff", "--no-textconv", "--src-prefix=a/", "--dst-prefix=b/", "--unified=3"]


def git(
    cwd: str | Path,
    *args: str,
    check: bool = True,
    input_bytes: bytes | None = None,
    env: dict[str, str] | None = None,
) -> str:
    proc = subprocess.run(
        [*SAFE_GIT, *args],
        cwd=str(cwd),
        input=input_bytes,
        capture_output=True,
        env=env,
    )
    if check and proc.returncode != 0:
        raise GitError(f"git {' '.join(args)}: {proc.stderr.decode(errors='replace').strip()}")
    return proc.stdout.decode(errors="replace")


def git_bytes(cwd: str | Path, *args: str) -> bytes:
    proc = subprocess.run([*SAFE_GIT, *args], cwd=str(cwd), capture_output=True)
    if proc.returncode != 0:
        raise GitError(f"git {' '.join(args)}: {proc.stderr.decode(errors='replace').strip()}")
    return proc.stdout


def repo_root(cwd: str | Path) -> Path:
    try:
        return Path(git(cwd, "rev-parse", "--show-toplevel").strip()).resolve()
    except (GitError, FileNotFoundError) as exc:
        raise GitError("agy jobs need a git repository; run this inside one") from exc


def has_head(cwd: str | Path) -> bool:
    return (
        subprocess.run([*SAFE_GIT, "rev-parse", "--verify", "HEAD"], cwd=str(cwd), capture_output=True).returncode == 0
    )


def untracked_files(cwd: str | Path) -> list[str]:
    out = git(cwd, "ls-files", "--others", "--exclude-standard", "-z")
    return [p for p in out.split("\0") if p]


def default_branch(cwd: str | Path) -> str:
    ref = git(cwd, "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD", check=False).strip()
    if ref:
        return ref.replace("refs/remotes/", "", 1)
    for name in ("main", "master", "trunk"):
        if git(cwd, "rev-parse", "--verify", "--quiet", name, check=False).strip():
            return name
    raise GitError("cannot find a default branch; pass --base <ref>")


def working_tree_dirty(cwd: str | Path) -> bool:
    return bool(git(cwd, "status", "--porcelain", "--untracked-files=all").strip())


def resolve_commit(cwd: str | Path, ref: str, option: str) -> str:
    """The commit a ref names, or a GitError that names the option the ref came from."""
    commit = ""
    if ref and not ref.startswith("-"):  # git would read a leading hyphen as an option
        commit = git(cwd, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", check=False).strip()
    if not commit:
        raise GitError(f"{option} {ref or '(empty)'} does not name a commit in this repository; fetch it first")
    return commit


def resolve_target(cwd: str | Path, base: str | None, scope: str, head: str | None = None) -> dict[str, Any]:
    """Choose what a review covers.

    With head, the review covers that ref against the base, whatever is
    checked out: the job's working copy is built from the ref's commit, and
    the user's uncommitted changes are left out.
    """
    if scope not in ("auto", "working-tree", "branch"):
        raise GitError(f"unknown --scope {scope}; use auto, working-tree or branch")
    if base is not None:
        resolve_commit(cwd, base, "--base")
    if head is not None:
        if scope == "working-tree":
            raise GitError("--head reviews a ref, so it cannot be combined with --scope working-tree")
        ref = base or default_branch(cwd)
        return {
            "mode": "branch",
            "base": ref,
            "head": head,
            "head_commit": resolve_commit(cwd, head, "--head"),
            "label": f"{head} against {ref}",
        }
    if base or scope == "branch":
        ref = base or default_branch(cwd)
        return {"mode": "branch", "base": ref, "label": f"branch diff against {ref}"}
    if scope == "working-tree" or working_tree_dirty(cwd):
        return {"mode": "working-tree", "label": "uncommitted changes"}
    ref = default_branch(cwd)
    return {"mode": "branch", "base": ref, "label": f"branch diff against {ref}"}


def _section(title: str, body: str) -> str:
    return f"## {title}\n\n{body.strip() or '(none)'}\n"


def _untracked_body(cwd: Path, rel: str) -> str:
    path = cwd / rel
    if path.is_symlink():
        # The link's target may lie outside the repository, where the job's
        # read policy would not let agy look, so only the link text goes in.
        return f"### {rel}\n(symlink to {os.readlink(path)})"
    try:
        # O_NOFOLLOW closes the gap between the check above and the open;
        # fstat on the open descriptor keeps devices and directories out.
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return f"### {rel}\n(skipped: unreadable)"
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return f"### {rel}\n(skipped: not a regular file)"
        if info.st_size > MAX_UNTRACKED_BYTES:
            return f"### {rel}\n(skipped: {info.st_size} bytes)"
        data = handle.read(MAX_UNTRACKED_BYTES)
    if b"\0" in data[:8192]:
        return f"### {rel}\n(skipped: binary)"
    return f"### {rel}\n```\n{data.decode(errors='replace').rstrip()}\n```"


def collect_context(cwd: str | Path, target: dict[str, Any]) -> dict[str, Any]:
    """Return a summary, the changed files and the context text for the prompt.

    "copy_files" maps a path in the job's working copy to text the prompt
    refers to there; add_copy_files writes them once the copy exists.
    """
    root = repo_root(cwd)
    copy_files: dict[str, str] = {}
    if target["mode"] == "working-tree":
        status = git(root, "status", "--short", "--untracked-files=all")
        staged = git(root, "diff", "--cached", *PATCH_FORMAT)
        unstaged = git(root, "diff", *PATCH_FORMAT)
        untracked = untracked_files(root)
        files = sorted(set(git(root, "diff", "--name-only", "HEAD").split() if has_head(root) else []) | set(untracked))
        diff = staged + unstaged
        parts = [_section("Git status", status)]
        if len(diff.encode()) <= MAX_INLINE_DIFF_BYTES:
            parts += [_section("Staged diff", staged), _section("Unstaged diff", unstaged)]
        else:
            copy_files[REVIEW_DIFF_FILE] = diff
            parts.append(_section("Diff", LARGE_DIFF_NOTE))
        parts.append(_section("Untracked files", "\n\n".join(_untracked_body(root, f) for f in untracked)))
        summary = f"{len(files)} changed file(s) in the working tree"
    else:
        base = target["base"]
        head = target.get("head_commit") or "HEAD"
        merge_base = git(root, "merge-base", head, base).strip()
        rng = f"{merge_base}..{head}"
        files = git(root, "diff", "--name-only", rng).split()
        log = git(root, "log", "--oneline", rng)
        stat = git(root, "diff", "--stat", rng)
        diff = git(root, "diff", *PATCH_FORMAT, rng)
        parts = [_section("Commit log", log), _section("Diff stat", stat)]
        if len(diff.encode()) <= MAX_INLINE_DIFF_BYTES:
            parts.append(_section("Branch diff", diff))
        else:
            copy_files[REVIEW_DIFF_FILE] = diff
            parts.append(_section("Branch diff", LARGE_DIFF_NOTE))
        where = target.get("head") or "this branch"
        summary = f"{len(files)} changed file(s) on {where} since {base}"
    return {"summary": summary, "files": files, "content": "\n".join(parts), "copy_files": copy_files}


def add_copy_files(dest: Path, files: dict[str, str]) -> None:
    """Write the plugin's own files at the root of a fresh working copy.

    Each is created exclusively and without following a link, so a tree
    that already holds the name, as a file or as a link to somewhere else,
    stops the job instead of being written through.
    """
    for name, text in files.items():
        if os.path.basename(name) != name or name in ("", ".", ".."):
            raise GitError(f"{name!r} is not a file name at the root of the working copy")
        try:
            fd = os.open(dest / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        except OSError as exc:
            raise GitError(f"cannot write {name} into the job's working copy: {exc.strerror}") from exc
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)


def _without_filters(root: Path) -> list[str]:
    """Git options that turn off every content filter the user has configured.

    A tree's .gitattributes chooses which configured filter runs on checkout
    and on add, on the host and before any isolation. For the user's own
    HEAD that is what their checkout already did. For another ref it would
    let someone else's tree pick a program to run and change the files the
    review reads, so those copies are made with the filters emptied.
    """
    names = git(
        root, "config", "--name-only", "--get-regexp", r"^filter\..*\.(clean|smudge|process|required)$", check=False
    )
    options: list[str] = []
    for driver in sorted({name[len("filter.") : name.rindex(".")] for name in names.split()}):
        for key, value in (("clean", ""), ("smudge", ""), ("process", ""), ("required", "false")):
            options += ["-c", f"filter.{driver}.{key}={value}"]
    return options


def create_worktree(
    cwd: str | Path, dest: Path, hook_command: str | None = None, head_commit: str | None = None
) -> str:
    """Make a detached worktree of HEAD plus the user's changes; return the baseline commit.

    With head_commit the worktree holds that commit's tree instead, without
    the user's changes, which belong to whatever they have checked out.

    The plugin's hook is installed before the baseline is committed, so the
    baseline already holds the emptied .agents directory and the hook file.
    A later export diffs against the baseline and therefore cannot show the
    removal of the repository's own .agents files, whatever the filesystem
    maps that name to. On any failure the worktree is removed again.
    """
    root = repo_root(cwd)
    if not has_head(root):
        raise GitError("the repository has no commits yet")
    dest.parent.mkdir(parents=True, exist_ok=True)
    plain = _without_filters(root) if head_commit else []
    git(root, *plain, "worktree", "add", "--detach", "--quiet", str(dest), head_commit or "HEAD")
    try:
        if head_commit is None:
            _populate_worktree(root, dest)
        if hook_command is not None:
            install_hooks(dest, hook_command)
        git(dest, *plain, "add", "-A")
        _commit_baseline(dest, plain)
        return git(dest, "rev-parse", "HEAD").strip()
    except Exception:
        remove_worktree(root, dest)
        raise


def create_copy(cwd: str | Path, dest: Path, head_commit: str | None = None) -> str:
    """Make a self-contained repository holding HEAD's tree plus the user's changes; return the baseline commit.

    With head_commit the copy holds that commit's tree instead, without the
    user's changes, which belong to whatever they have checked out, and
    without its .agents directory. Such a ref is often someone else's pull
    request, and agy would run the hooks it defines on every tool call, in a
    container that also holds a copy of the user's sign-in.

    A container job gets this instead of a linked worktree, because a
    worktree's objects and admin directory live in the user's .git, which is
    not mounted. The copy has its own .git, so git inside the container can
    stage and diff agy's edits without touching the user's repository, and
    the host never runs git in the copy once agy has written to it. The
    repository's history is not copied; the copy starts at the baseline.
    """
    root = repo_root(cwd)
    if not has_head(root):
        raise GitError("the repository has no commits yet")
    dest.mkdir(parents=True, exist_ok=False)
    try:
        plain = _without_filters(root) if head_commit else []
        _checkout_tree(root, dest, head_commit or "HEAD", plain)
        git(dest, "-c", "init.defaultBranch=agy-job", "init", "--quiet")
        if head_commit is None:
            _populate_worktree(root, dest)
        else:
            _remove_agents(dest)
        git(dest, *plain, "add", "-A")
        _commit_baseline(dest, plain)
        return git(dest, "rev-parse", "HEAD").strip()
    except Exception:
        shutil.rmtree(dest, ignore_errors=True)
        raise


def _remove_agents(dest: Path) -> None:
    """Remove a fresh copy's .agents and .agent entries, whatever kind of file they are."""
    for directory in AGENTS_DIRS:
        agents = dest / directory
        if agents.is_symlink() or agents.is_file():
            agents.unlink()  # a link is removed itself; its target is never followed
        elif agents.exists():
            shutil.rmtree(agents)


def _checkout_tree(root: Path, dest: Path, commit: str, options: list[str]) -> None:
    """Write a commit's tree into dest through a temporary index, so the user's own index is untouched."""
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, GIT_INDEX_FILE=os.path.join(tmp, "index"))
        git(root, "read-tree", commit, env=env)
        git(root, *options, f"--work-tree={dest}", "checkout-index", "--all", "--force", env=env)


def _commit_baseline(dest: Path, options: list[str]) -> None:
    git(
        dest,
        *options,  # a commit rehashes files whose timestamps match the index, through the clean filter
        *BASELINE_IDENTITY,
        "commit",
        "--quiet",
        "--no-verify",
        "--allow-empty",
        "--cleanup=verbatim",  # commit.cleanup with an odd core.commentChar could empty the message
        "-m",
        "agy job baseline",
    )


def baseline_tree(dest: Path, baseline: str) -> dict[str, list[str]]:
    """Mode and blob id of every path in the baseline, read before agy runs.

    apply compares the user's files against this snapshot instead of running
    git in the working copy, which agy may have reconfigured by then.
    """
    out = git(dest, "ls-tree", "-r", "-z", baseline)
    tree: dict[str, list[str]] = {}
    for entry in out.split("\0"):
        if not entry:
            continue
        meta, path = entry.split("\t", 1)
        mode, _kind, blob = meta.split()
        tree[path] = [mode, blob]
    return tree


def _populate_worktree(root: Path, dest: Path) -> None:
    """Copy the user's uncommitted and untracked changes into the fresh worktree."""
    patch = git_bytes(root, "diff", "--binary", "--full-index", *PATCH_FORMAT, "HEAD")
    if patch.strip():
        git(dest, "apply", "--binary", "--whitespace=nowarn", input_bytes=patch)
    for rel in untracked_files(root):
        source = root / rel
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.is_symlink():
            os.symlink(os.readlink(source), target)  # copy the link, never its target
        elif source.is_file():
            shutil.copy2(source, target)


def install_hooks(dest: Path, hook_command: str) -> None:
    """Make the plugin's PreToolUse hook the only agy configuration in the worktree.

    agy runs every hook in the workspace's .agents directory for every tool
    call, from .agents/hooks.json and from each workspace plugin under
    .agents/plugins, outside the plugin's policy and outside any sandbox. A
    repository that tracks such files would therefore run programs it chose,
    including on a branch checked out only to review it. So the worktree's
    .agents directory is emptied and holds only the plugin's hook. This runs
    before the baseline commit, so the user's copy is never touched and the
    change never reaches an export; the export also excludes the directory, so
    agy's edits there, if any, are not applied either.

    A symlinked .agents could point back into the user's checkout, so the job
    refuses to start rather than remove or write through it. Nothing is written
    under .agent, so a symlinked .agent (often a compatibility link to .agents)
    is unlinked; removing a link never follows it.
    """
    for directory in AGENTS_DIRS:
        agents = dest / directory
        if agents.is_symlink() and directory == AGENTS_DIR:
            raise GitError(f"{directory} is a symlink; agy jobs cannot run in this repository")
        if agents.is_symlink() or agents.is_file():
            agents.unlink()
        elif agents.exists():
            shutil.rmtree(agents)
    path = dest / HOOKS_PATH
    hooks = {
        "agy-plugin-policy": {
            "PreToolUse": [
                {
                    "matcher": ".*",
                    "hooks": [{"type": "command", "command": hook_command, "timeout": 30}],
                }
            ]
        }
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(hooks, indent=2) + "\n", encoding="utf-8")


def _submodule_excludes(dest: Path, baseline: str) -> list[str]:
    """Pathspecs that keep git out of every submodule directory the baseline records.

    For a submodule in the index, `git add` runs `git status` inside its
    directory, and that status obeys whatever repository it finds there. A
    linked worktree's submodule directories start empty, so anything in one
    was written by the job; the path is left out of the add altogether.
    """
    out = git(dest, "ls-tree", "-r", "-z", baseline)
    paths = [entry.split("\t", 1)[1] for entry in out.split("\0") if entry.startswith("160000 ")]
    return [f":(exclude,literal){path}" for path in paths]


def export_changes(
    dest: Path, baseline: str, excludes: tuple[str, ...] = EXPORT_EXCLUDES, skip_submodules: bool = True
) -> dict[str, Any]:
    """Return agy's changes in the working copy: a byte-exact patch, a file list, and the paths.

    This runs git in a copy agy has written to, so in container mode it runs
    inside the container (the companion's _export command), never on the host.
    On the host, skip_submodules keeps git from entering a submodule directory
    (see _submodule_excludes); the container export passes False.
    """
    if skip_submodules:
        excludes = (*excludes, *_submodule_excludes(dest, baseline))
    git(dest, "add", "-A", "--", ".", *excludes)
    try:
        files = git(dest, "diff", "--cached", "--name-status", baseline, "--", ".", *excludes)
        raw = git(dest, "diff", "--cached", "--name-status", "-z", "--no-renames", baseline, "--", ".", *excludes)
        patch = git_bytes(
            dest,
            "diff",
            "--cached",
            "--binary",
            "--full-index",
            "--no-renames",  # each path is then added, deleted or modified, which patch_paths relies on
            *PATCH_FORMAT,
            baseline,
            "--",
            ".",
            *excludes,
        )
    finally:
        git(dest, "reset", "--quiet")
    fields = [f for f in raw.split("\0") if f]
    paths = [[status, path] for status, path in zip(fields[0::2], fields[1::2])]
    return {"name_status": files.strip(), "patch": patch, "paths": paths}


def patch_paths(cwd: str | Path, patch: bytes) -> list[list[str]]:
    """[status, path] for every file a patch touches, read from the patch itself.

    A container job's patch comes out of a container whose git configuration
    agy controls, so anything else the export says about it (a file list, a
    count) could describe a different patch. The paths here come from git's
    own patch parser (`git apply --numstat`, which reads only standard input
    and changes nothing), and what the user is shown, the drift check and the
    control-file check all use them. A patch git reads differently from the
    form export_changes writes is refused.
    """
    if not patch.strip():
        return []
    fields = git(cwd, "apply", "--numstat", "-z", input_bytes=patch).split("\0")
    names = []
    for field in fields:
        if not field:
            continue
        parts = field.split("\t", 2)
        if len(parts) != 3 or not parts[2]:
            raise GitError("the job's patch could not be read")
        names.append(parts[2])
    blocks = _patch_blocks(patch)
    if len(blocks) != len(names):
        raise GitError("the job's patch is not in the form the export writes; review it by hand before applying it")
    paths: list[list[str]] = []
    for (status, renamed_from), name in zip(blocks, names):
        if renamed_from is not None:
            # Only a patch from before the export passed --no-renames has one.
            paths += [["D", renamed_from], ["A", name]]
        else:
            paths.append([status, name])
    return paths


def _patch_blocks(patch: bytes) -> list[tuple[str, str | None]]:
    """(A, D or M; the path a rename or copy came from, if any) for each `diff --git` block, in order."""
    blocks: list[tuple[str, str | None]] = []
    in_header = False
    for line in patch.split(b"\n"):
        if line.startswith(b"diff --git "):
            blocks.append(("M", None))
            in_header = True
        elif not in_header:
            continue
        elif line.startswith(b"new file mode "):
            blocks[-1] = ("A", blocks[-1][1])
        elif line.startswith(b"deleted file mode "):
            blocks[-1] = ("D", blocks[-1][1])
        elif line.startswith((b"rename from ", b"copy from ")):
            source = line.split(b" from ", 1)[1].decode(errors="replace")
            if source.startswith('"'):  # git quotes an unusual name; refuse rather than unquote it wrongly
                raise GitError("the job's patch renames a file with an unusual name; review it by hand")
            blocks[-1] = (blocks[-1][0], source)
        elif line.startswith((b"@@", b"GIT binary patch", b"Binary files ")):
            in_header = False
    return blocks


def name_status(paths: list[list[str]]) -> str:
    """The paths as `git diff --name-status` prints them; an odd name is quoted so it stays on its line."""
    return "\n".join(f"{status}\t{path if path.isprintable() else json.dumps(path)}" for status, path in paths)


# Files that a tool loads or runs by itself once they are in a checkout: an
# assistant's instructions, settings and hooks, an editor's or direnv's
# start-up files, git's own attribute and module files, hook managers,
# package-manager settings and continuous-integration workflows. A change to
# one takes effect without anyone running the changed code on purpose, so
# apply refuses a patch that touches one unless --allow-control-files is
# passed. Ordinary source, build and test files are not listed: they run only
# when someone runs them. Names are compared case-insensitively.
CONTROL_DIRECTORIES = frozenset(
    {
        ".claude",
        ".agents",
        ".agent",
        ".codex",
        ".gemini",
        ".cursor",
        ".vscode",
        ".idea",
        ".devcontainer",
        ".husky",
        ".githooks",
        ".circleci",
    }
)
CONTROL_PATH_PREFIXES = (".github/workflows/", ".github/actions/")
CONTROL_FILES = frozenset(
    {
        "claude.md",
        "claude.local.md",
        "agents.md",
        "gemini.md",
        ".mcp.json",
        ".cursorrules",
        ".envrc",
        ".gitattributes",
        ".gitmodules",
        ".pre-commit-config.yaml",
        ".pre-commit-hooks.yaml",
        ".gitlab-ci.yml",
        ".npmrc",
        ".yarnrc",
        ".yarnrc.yml",
        ".pnpmfile.cjs",
        "sitecustomize.py",
        "usercustomize.py",
    }
)


def control_files(paths: list[list[str]]) -> list[str]:
    """The paths of a patch that a tool would load or run by itself (see CONTROL_DIRECTORIES)."""
    found = []
    for _status, path in paths:
        folded = path.casefold()
        parts = folded.split("/")
        if (
            parts[-1] in CONTROL_FILES
            or any(part in CONTROL_DIRECTORIES for part in parts[:-1])
            or any(folded.startswith(prefix) or f"/{prefix}" in folded for prefix in CONTROL_PATH_PREFIXES)
        ):
            found.append(path)
    return list(dict.fromkeys(found))


def _user_entry(root: Path, rel: str) -> tuple[str, str] | None:
    """(mode, blob id) of a path in the user's working tree, as git would record it."""
    path = root / rel
    if path.is_symlink():
        blob = git(root, "hash-object", "--stdin", input_bytes=os.readlink(path).encode(), check=False).strip()
        return "120000", blob
    if not path.is_file():
        return None
    mode = "100755" if os.access(path, os.X_OK) else "100644"
    return mode, git(root, "hash-object", "--no-filters", "--", rel, check=False).strip()


def baseline_mismatches(root: Path, tree: dict[str, list[str]], paths: list[list[str]]) -> list[str]:
    """Paths whose content, type or mode in the user's tree no longer matches the job's baseline snapshot."""
    mismatched = []
    for status, rel in paths:
        if os.path.isabs(rel) or ".." in rel.split("/"):
            mismatched.append(rel)  # git apply refuses such a path; never look outside the checkout for it
            continue
        actual = _user_entry(root, rel)
        if status == "A":
            if actual is not None or (root / rel).exists():
                mismatched.append(rel)
            continue
        listed = tree.get(rel)
        expected = (listed[0], listed[1]) if listed else None
        if actual != expected:
            mismatched.append(rel)
    return mismatched


def apply_patch(cwd: str | Path, patch: bytes, check_only: bool = False) -> str:
    """Apply a job's patch to the user's working tree.

    The patch is relative to the job's baseline, which included the user's
    uncommitted changes, so it applies to the working tree, not the index.
    """
    root = repo_root(cwd)
    args = ["apply", "--binary", "--whitespace=nowarn"]
    if check_only:
        args.append("--check")
    return git(root, *args, input_bytes=patch)


def remove_worktree(cwd: str | Path, dest: Path) -> None:
    root = repo_root(cwd)
    git(root, "worktree", "remove", "--force", str(dest), check=False)
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    git(root, "worktree", "prune", check=False)
