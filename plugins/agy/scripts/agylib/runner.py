"""Run one agy turn for a job, follow its event stream, and recover from stalls.

agy can stall on a model for minutes: its log shows "stream idle timeout"
while it retries quietly. The worker treats that log line, or a long
gap with no stream event, as a stall. A web search that does not return within
its own, shorter limit is a stall too. The worker stops agy and resumes the same
conversation on the same model. A stall is a service fault, not a sign that the
model is wrong for the task, so the job never changes model on its own.
"""

from __future__ import annotations

import json
import os
import queue
import re
import secrets
import signal
import stat
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, NamedTuple

from . import agybin, citations, container, failure, gitctx, sandbox
from .policy import WEB_SEARCH_TOOL, WRITE_TOOLS
from .state import JobStore, now_iso, read_json, write_json

DEFAULT_STALL_SECONDS = 330  # agy's own idle timeout returned to 5 minutes in 1.5.26
# agy sends its init event within a few seconds, before it contacts the model.
# Until then nothing depends on Google's model, so a silent start is cut short.
# In 724 jobs up to 31 December 2026 a host start took at most 9 s, and all but
# one container start at most 49 s.
DEFAULT_START_SECONDS = 90
DEFAULT_CONTAINER_START_SECONDS = 180  # includes Docker creating the container
MAX_START_RETRIES = 1  # in a row; they do not use up the resumes for a stalled model
# While a tool step is ACTIVE the stream is silent until the tool finishes
# (a hook or a long command), so allow much longer before calling it a stall.
DEFAULT_TOOL_STALL_SECONDS = 1800
# agy sets no timeout on a web search, so one that hangs would otherwise get the
# limit above. In 712 jobs up to 23 December 2026 the longest of 1,382
# successful searches took 106 s.
DEFAULT_SEARCH_STALL_SECONDS = 180
# After this many hung searches in a round, the round goes on without web search.
MAX_SEARCH_STALLS = 2
STOP_GRACE_SECONDS = 10
DEFAULT_MAX_STALL_RESUMES = 2
DEFAULT_MAX_MINUTES = 60
PROGRESS_WRITE_INTERVAL = 1.0
EXPORT_TIMEOUT_SECONDS = 600
PERMISSION_DENIED = re.compile(r'permission check failed for command "(.*)": ', re.S)

ACTIVE = ("running", "resuming")  # the statuses of a job this worker is still running

CONTINUE_AFTER_STALL = (
    "Your previous attempt stopped because the model stream stalled. Continue the same "
    "task from where you stopped and give the complete final answer."
)


def _continue_after_search_stall(queries: list[str], interrupted: list[str], web_stopped: bool) -> str:
    """The message that resumes agy after a web search hung.

    It names every unfinished search, and the other tools that were stopped
    with it, which agy could otherwise take to have finished.
    """
    advice = (
        "Web search is now off for the rest of this round, so do not call search_web again."
        if web_stopped
        else "Do not repeat any query listed here."
    )
    listed = ", ".join(json.dumps(query[:300]) for query in queries)
    others = (
        f"These tools were still running and were stopped too: {', '.join(interrupted)}. Do not assume they "
        "finished; check what they left behind and run them again if you need them. "
        if interrupted
        else ""
    )
    return (
        "Your previous attempt stopped because a web search did not return. Unfinished searches: "
        f"{listed}. {advice} {others}Continue the same task from where you stopped, "
        "without those results, and give the complete final answer. Say in it what you "
        "could not check because the search failed."
    )


class TurnOutcome(NamedTuple):
    kind: str  # "result", "stall", "no-start", "exited", "timeout", "signin"
    detail: str
    result: dict[str, Any] | None
    hung_searches: tuple[str, ...] = ()  # every unfinished query, when a web search caused the stall
    interrupted: tuple[str, ...] = ()  # the other tools stopped with it
    silent_s: float = 0.0  # how long agy had made no progress when the turn ended


class ActiveTool(NamedTuple):
    """A tool step agy has started and not yet reported as finished."""

    name: str
    query: str
    started: float  # time.monotonic()


def _search_query(params: dict[str, Any]) -> str:
    return str(params.get("query") or params.get("Query") or "")


def _reader(stream: Any, sink: queue.Queue) -> None:
    for raw in iter(stream.readline, b""):
        sink.put(raw.decode("utf-8", errors="replace"))
    sink.put(None)


def _signal_group(pgid: int, sig: int) -> bool:
    try:
        os.killpg(pgid, sig)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def _stop(proc: subprocess.Popen) -> None:
    """Stop agy and everything it started; agy leads its own process group."""
    if proc.poll() is not None:
        _signal_group(proc.pid, signal.SIGKILL)  # reap any orphans left in the group
        return
    _signal_group(proc.pid, signal.SIGTERM)
    try:
        proc.wait(timeout=STOP_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        _signal_group(proc.pid, signal.SIGKILL)
        proc.wait()
    finally:
        # Also when a cancel stops this worker during the wait.
        _signal_group(proc.pid, signal.SIGKILL)


def run_turn(
    command: list[str],
    *,
    cwd: Path,
    message: str,
    events_path: Path,
    log_path: Path,
    stderr_path: Path,
    stall_seconds: float,
    deadline: float,
    on_event: Callable[[dict[str, Any]], None],
    env: dict[str, str] | None = None,
    tool_stall_seconds: float = DEFAULT_TOOL_STALL_SECONDS,
    search_stall_seconds: float = DEFAULT_SEARCH_STALL_SECONDS,
    on_start: Callable[[int], None] | None = None,
    on_stop: Callable[[], None] | None = None,
    start_seconds: float = DEFAULT_START_SECONDS,
) -> TurnOutcome:
    """Run one agy turn and follow it. on_stop runs after agy's process group
    is stopped, for whatever the process group does not cover (a container).

    agy gets its message from an unnamed temporary file, not a pipe. It writes
    its init event before it reads any input, and a pipe holds as little as
    512 bytes when macOS is short of pipe memory. Writing the message to a pipe
    before reading agy's output then left each side waiting for the other,
    outside the reach of the stall timer and the deadline.
    """
    # agy starts its --log-file afresh on every run, so this run's lines are
    # read from the start. The caller sets an earlier run's log aside first.
    log_offset = 0
    with open(stderr_path, "ab") as stderr, tempfile.TemporaryFile() as stdin:
        stdin.write(agybin.user_message(message).encode())
        stdin.seek(0)
        proc = subprocess.Popen(
            command,
            cwd=str(cwd),
            stdin=stdin,
            stdout=subprocess.PIPE,
            stderr=stderr,
            env=env,
            start_new_session=True,
        )
    try:
        if on_start:
            on_start(proc.pid)
        return _follow(
            proc,
            events_path,
            log_path,
            log_offset,
            stall_seconds,
            tool_stall_seconds,
            search_stall_seconds,
            deadline,
            on_event,
            start_seconds,
        )
    finally:
        try:
            _stop(proc)
        finally:
            if on_stop:
                on_stop()


def _follow(
    proc: subprocess.Popen,
    events_path: Path,
    log_path: Path,
    log_offset: int,
    stall_seconds: float,
    tool_stall_seconds: float,
    search_stall_seconds: float,
    deadline: float,
    on_event: Callable[[dict[str, Any]], None],
    start_seconds: float,
) -> TurnOutcome:
    assert proc.stdout is not None
    lines: queue.Queue = queue.Queue()
    threading.Thread(target=_reader, args=(proc.stdout, lines), daemon=True).start()

    last_event = time.monotonic()
    started = False  # whether agy has sent any event
    active_tools: dict[int, ActiveTool] = {}
    unread: int | None = None  # events still to read before a search is called hung
    result: dict[str, Any] | None = None
    log_tail = ""
    log_outcome: TurnOutcome | None = None
    log_seen = 0.0
    with open(events_path, "a", encoding="utf-8") as events:
        while True:
            try:
                line = lines.get(timeout=2)
            except queue.Empty:
                line = ""
            if line is None:
                break
            now = time.monotonic()
            if line.strip():
                events.write(line if line.endswith("\n") else line + "\n")
                events.flush()
                event = _parse_event(line)
                started = started or bool(event)
                step = event.get("step_update") or {}
                # agy reports each of its own failed retries of a stalled model
                # as an error_message step; that is not progress, and neither
                # is output that is not an event.
                if event and step.get("step_type") != "error_message":
                    last_event = now
                if event:
                    on_event(event)
                if event.get("event") == "result":
                    result = event.get("result") or {}
                if step.get("step_type") == "tool":
                    index = int(step.get("step_index") or 0)
                    if step.get("state") == "ACTIVE":
                        params = (step.get("tool_info") or {}).get("parameters") or {}
                        tool = ActiveTool(str(step.get("tool_name") or "tool"), _search_query(params), now)
                        active_tools.setdefault(index, tool)
                    else:
                        active_tools.pop(index, None)
            if now > deadline:
                return TurnOutcome("timeout", "job exceeded its time limit", result)
            hung = _hung_search(active_tools, now, search_stall_seconds)
            # Events already queued may hold the search's end or the result, so
            # those are read first; ones that arrive later do not extend the wait.
            if hung is None:
                unread = None
            elif unread is None:
                unread = lines.qsize()
            else:
                unread -= 1
            if hung and result is None and (lines.empty() or (unread or 0) <= 0):
                detail = f"{WEB_SEARCH_TOOL} did not return within {int(search_stall_seconds)} s"
                tools = active_tools.values()
                searches = tuple(tool.query for tool in tools if tool.name == WEB_SEARCH_TOOL)
                others = tuple(tool.name for tool in tools if tool.name != WEB_SEARCH_TOOL)
                return TurnOutcome("stall", detail, None, searches, others, now - last_event)
            if not started and now - last_event > min(start_seconds, stall_seconds):
                limit = min(start_seconds, stall_seconds)
                return TurnOutcome(
                    "no-start", f"agy sent no event within {int(limit)} s of starting", None, silent_s=now - last_event
                )
            limit = tool_stall_seconds if active_tools else stall_seconds
            if now - last_event > limit:
                detail = f"no agy progress for {int(limit)} s"
                if active_tools:
                    detail += " while running " + ", ".join(sorted({t.name for t in active_tools.values()}))
                return TurnOutcome("stall", detail, result, silent_s=now - last_event)
            chunk, log_offset = _read_log_chunk(log_path, log_offset)
            if chunk and log_outcome is None:
                # The previous read's tail is searched again, so a line split
                # between two reads still matches.
                window = log_tail + chunk
                log_tail = window[-LOG_TAIL_CHARS:]
                log_outcome = _log_outcome(window)
                if log_outcome is not None:
                    log_outcome = log_outcome._replace(silent_s=now - last_event)
                log_seen = now
            if result is not None:
                log_outcome = None
            elif log_outcome is not None and (not line or now - log_seen > LOG_DRAIN_SECONDS):
                # Act on the log once agy's output has gone quiet, so a result
                # already written to stdout is never thrown away, or after a
                # short wait if agy keeps emitting events without a result.
                return log_outcome
    if result is None and log_outcome is None:
        # agy can write its last log line and close stdout between two polls.
        chunk, log_offset = _read_log_chunk(log_path, log_offset)
        log_outcome = _log_outcome(log_tail + chunk)
        if log_outcome is not None:
            log_outcome = log_outcome._replace(silent_s=time.monotonic() - last_event)
    if result is None and log_outcome is not None:
        return log_outcome
    # stdout is closed; agy should exit now, but keep enforcing the deadline.
    # The tool limit no longer applies: no event can report a tool finishing,
    # so waiting longer for one would only delay the turn's end.
    limit = stall_seconds if started else min(start_seconds, stall_seconds)
    while proc.poll() is None:
        if time.monotonic() > deadline:
            return TurnOutcome("timeout", "job exceeded its time limit", result)
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            if result is not None or time.monotonic() - last_event > limit:
                break  # the turn is over or agy is hung; the caller's finally stops it
    if result is not None:
        return TurnOutcome("result", str(result.get("status", "")), result)
    if proc.returncode is None:
        return TurnOutcome("exited", "agy closed its output without a result and did not exit", None)
    return TurnOutcome("exited", f"agy exited with code {proc.returncode} and no result", None)


def _parse_event(line: str) -> dict[str, Any]:
    """The agy event on a line of its output, or {} when the line is not one."""
    try:
        value = json.loads(line)
    except ValueError:
        return {}
    return value if isinstance(value, dict) and value.get("event") else {}


def _hung_search(active_tools: dict[int, ActiveTool], now: float, limit: float) -> ActiveTool | None:
    """A web search that has run past limit, if any.

    It is timed from its own start, because another tool's events would
    otherwise hide a search that never returns.
    """
    for tool in active_tools.values():
        if tool.name == WEB_SEARCH_TOOL and now - tool.started > limit:
            return tool
    return None


LOG_TAIL_CHARS = 512
# How long a log outcome waits for a result while agy keeps emitting events.
LOG_DRAIN_SECONDS = 10.0


def _log_outcome(text: str) -> TurnOutcome | None:
    """How agy's log says the turn has ended, if it does."""
    if failure.SESSION_EXPIRED in text:
        # Resuming cannot help; only a new sign-in can.
        return TurnOutcome("signin", f"agy log: {failure.SESSION_EXPIRED}", None)
    match = agybin.STALL_LOG_PATTERN.search(text)
    if match:
        return TurnOutcome("stall", f"agy log: {match.group(0)}", None)
    return None


def _open_regular(path: str | Path) -> int | None:
    """Open a regular file for reading without following a final link or blocking on a special file.

    agy writes the log and the plan artifact, so either could be replaced
    by a link or a named pipe; a pipe would hang the worker in open(2).
    """
    try:
        fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        return None
    return fd


def _read_log_chunk(log_path: Path, offset: int) -> tuple[str, int]:
    """New text in agy's log since offset, and the new offset.

    A log shorter than offset was started afresh, so it is read from the start.
    """
    fd = _open_regular(log_path)
    if fd is None:
        return "", offset
    with os.fdopen(fd, "rb") as log:
        if os.fstat(log.fileno()).st_size < offset:
            offset = 0
        log.seek(offset)
        chunk = log.read().decode("utf-8", errors="replace")
        return chunk, log.tell()


# agy's log for each run, and the names earlier versions of the worker used.
LOG_NAME = re.compile(r"agy-\d+-[0-9a-f]+\.log|agy\.log(\.\d+)?")


def _new_log_path(log_dir: Path, turn: int) -> Path:
    """A log name that no run in log_dir has used, for turn (1, 2, ...) of a round.

    agy starts its --log-file afresh, so each run is read from the start of
    its own file. A name is never reused: a Docker virtual machine on macOS
    briefly keeps serving a file the host has renamed or deleted (under two
    seconds under Colima on 16 November 2026), and a container that opened
    the old name in that time would write into the old file, unseen by the
    host.
    """
    return log_dir / f"agy-{turn}-{secrets.token_hex(4)}.log"


def _clear_logs(log_dir: Path) -> None:
    """Delete earlier rounds' logs, so a job keeps only the last round's.

    Deleting on the host is safe only because no later run reuses a name.
    """
    try:
        for path in log_dir.iterdir():
            if LOG_NAME.fullmatch(path.name):
                path.unlink(missing_ok=True)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise RuntimeError(f"could not delete agy's earlier logs in {log_dir}: {exc}") from exc


class ContainerNotRemoved(RuntimeError):
    """Docker did not remove a job's container; name is the container's."""

    def __init__(self, name: str):
        super().__init__(
            f"Docker did not remove the job's container {name}. "
            f"Run `docker rm --force {name}`, then start or resume the job again."
        )
        self.name = name


class JobNoLongerActive(RuntimeError):
    """The job was cancelled, or a newer worker owns it, so this worker must stop and write nothing more."""


def _remove_container(name: str) -> None:
    """Remove a job's container, or stop the job: a container left running
    could still write into the job directory, and the next run needs its name."""
    if not container.remove(name):
        raise ContainerNotRemoved(name)


def _file_size(path: Path) -> int:
    try:
        return path.lstat().st_size
    except OSError:
        return 0


class JobRunner:
    """Runs a job's pending turn, then resumes after stalls until it finishes."""

    def __init__(self, store: JobStore, job_id: str):
        self.store = store
        self.job_id = job_id
        self.dir = store.job_dir(job_id)
        self.job = store.read(job_id) or {}
        self.progress: dict[str, Any] = {"steps": 0, "tools": 0, "last_tool": None, "text": ""}
        self.plan_paths: list[str] = []
        self.denied_commands: list[str] = []
        # Read from agy's own event stream, which the container cannot forge,
        # rather than from the hook log, which a container job may write.
        self.web_searches: list[dict[str, str]] = []
        self._searches_by_step: dict[Any, dict[str, str]] = {}
        self.search_stalls = 0
        self.failed_starts = 0  # in a row
        self.start_retries = 0  # in the whole round
        self.container_names: list[str] = []
        self._active_tools: dict[Any, dict[str, str]] = {}  # for status: name and start time
        self.step_usage: dict[str, int] = {}
        self.stderr_path = self.dir / "agy.stderr.txt"
        self.stderr_start = 0
        self.round_logs: list[Path] = []
        self.leftover_container: str | None = None
        self.written: set[str] = set()  # files in the job directory this round has written
        self._last_write = 0.0

    # Event handling -------------------------------------------------------

    def _save_progress(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._last_write < PROGRESS_WRITE_INTERVAL:
            return
        self._last_write = now
        snapshot = dict(self.progress)
        snapshot["text"] = snapshot["text"][-400:]
        self.store.update(self.job_id, lambda r: r.update({"progress": snapshot}))

    def _record_search(self, step: dict[str, Any], params: dict[str, Any], info: dict[str, Any]) -> None:
        """Note a search when it starts, as unfinished, and its outcome when agy reports one."""
        key = (step.get("conversation_id"), step.get("step_index"))
        search = self._searches_by_step.get(key)
        if search is None or search["outcome"] != "unfinished":
            search = {"query": _search_query(params), "outcome": "unfinished"}
            self._searches_by_step[key] = search
            self.web_searches.append(search)
        state = step.get("state")
        if state == "DONE":
            search["outcome"] = "ran"
        elif state == "ERROR":
            search["outcome"] = "failed"
            search["error"] = str((info.get("error") or {}).get("message", ""))[:300]

    def on_event(self, event: dict[str, Any]) -> None:
        kind = event.get("event")
        if kind == "result":
            self._mark_finishing()
        if (event.get("step_update") or {}).get("step_type") != "error_message":
            self.progress["last_event_at"] = now_iso()
        if kind == "init":
            self._save_progress(force=True)
            conversation = event.get("conversation_id")
            if conversation and conversation != self.job.get("conversation_id"):
                self.job["conversation_id"] = conversation
                self.store.update(self.job_id, lambda r: r.update({"conversation_id": conversation}))
            return
        if kind != "step_update":
            return
        step = event.get("step_update") or {}
        if step.get("state") == "DONE":
            for key, value in (step.get("usage") or {}).items():
                if isinstance(value, int):
                    self.step_usage[key] = self.step_usage.get(key, 0) + value
        self.progress["steps"] = max(self.progress["steps"], int(step.get("step_index") or 0))
        if step.get("text_delta"):
            self.progress["text"] += step["text_delta"]
        if step.get("step_type") == "tool":
            name = step.get("tool_name")
            info = step.get("tool_info") or {}
            params = info.get("parameters") or {}
            self.progress["last_tool"] = name
            key = (step.get("conversation_id"), step.get("step_index"))
            if step.get("state") == "ACTIVE":
                self._active_tools.setdefault(key, {"name": str(name or "tool"), "started_at": now_iso()})
            else:
                self._active_tools.pop(key, None)
            self.progress["active_tools"] = list(self._active_tools.values())
            if step.get("state") == "DONE":
                self.progress["tools"] += 1
                path = params.get("Path") or params.get("TargetFile")
                if name in WRITE_TOOLS and isinstance(path, str) and path.endswith(".md"):
                    # Only a file under the brain directory is read back on the host.
                    if os.path.normpath(path).startswith(self._plan_root()):
                        self.plan_paths.append(path)
            if name == WEB_SEARCH_TOOL:
                self._record_search(step, params, info)
            if step.get("state") == "ERROR":
                message = str((info.get("error") or {}).get("message", ""))
                match = PERMISSION_DENIED.search(message)
                if match:
                    self.denied_commands.append(match.group(1))
            self._save_progress(force=True)
        else:
            self._save_progress()

    # Turn loop --------------------------------------------------------------

    def _record_agy_pid(self, pid: int) -> None:
        generation = self.job.get("generation")
        active = False

        def mutate(record: dict[str, Any]) -> None:
            nonlocal active
            if record.get("generation") != generation:
                return
            active = record.get("status") in ACTIVE
            # The container is named even on a cancelled job, so that cleanup can remove it.
            record["container"] = self._container_name()
            if active:
                record["agy_pid"] = pid

        self.store.update(self.job_id, mutate)
        # A cancel that came before this could not see the new agy, so agy is stopped here:
        # raising makes run_turn stop it.
        if not active:
            raise JobNoLongerActive(self.job_id)

    def _container_name(self) -> str | None:
        if self.job.get("isolation") != "container":
            return None
        name = container.container_name(self.job_id, int(self.job.get("generation") or 1))
        # Docker may still be creating the container of a start that was given up,
        # so the next start does not reuse its name.
        return f"{name}-start{self.start_retries + 1}" if self.start_retries else name

    def _mounts(self, writable: bool) -> container.Mounts:
        return container.Mounts(
            Path(self.job["worktree"]),
            self.dir,
            Path(self.job["plugin_root"]),
            [Path(p) for p in self.job.get("read_dirs") or []],
            writable=writable,
        )

    @property
    def log_dir(self) -> Path:
        """Where agy's logs go. A container job writes them into the one job subdirectory the container may see."""
        if self.job.get("isolation") == "container":
            return container.job_mount(self.dir)
        return self.dir

    def _plan_anchor(self) -> tuple[Path, Path]:
        """(trusted directory, brain directory relative to it) for plan artifacts.

        The trusted directory is one agy cannot alter: the job's mounted
        subdirectory for a container job, the user's home for a host job.
        Everything below it is agy-written and is checked for links.
        """
        if self.job.get("isolation") == "container":
            return container.job_mount(self.dir), Path("home") / ".gemini" / "antigravity-cli" / "brain"
        return Path.home(), Path(".gemini") / "antigravity-cli" / "brain"

    def _plan_root(self) -> str:
        """Where a plan artifact may be read from: agy's brain directory for the job's home."""
        trusted, brain = self._plan_anchor()
        return str(trusted / brain) + os.sep

    def _stop_container(self) -> None:
        """Remove the turn's container, and that of any start given up before
        it, which Docker may have created late. A failure is recorded, not
        raised, so the turn's own outcome still decides how the round is reported."""
        name = self._container_name()
        if name and name not in self.container_names:
            self.container_names.append(name)
        for started in self.container_names:
            if not container.remove(started):
                self.leftover_container = started

    def _command(self, model: str | None, conversation: str | None, log_path: Path) -> list[str]:
        binary = Path(self.job["agy_bin"])
        schema = self.job.get("json_schema")
        writable = bool(self.job.get("writable")) and not self.job.get("read_only_round")
        mode = None if (self.job.get("kind") == "task" and not writable) else self.job["mode"]
        command = agybin.build_command(
            binary,
            model=model,
            mode=mode,
            log_file=log_path,
            conversation_id=conversation,
            json_schema=Path(schema) if schema else None,
        )
        name = self._container_name()
        if name:
            return container.wrap(command, name=name, mounts=self._mounts(writable))
        if self.job.get("os_sandbox"):
            command = sandbox.wrap(
                command,
                self.dir / "sandbox.sb",
                [Path(p) for p in self.job["writable_paths"]],
                protected=[Path(self.job["repo_root"])],
            )
        return command

    def _mark_finishing(self) -> bool:
        """agy has answered; what is left, such as exporting a patch, waits for no model."""
        return self._update_if_active({"phase": "finishing"})

    def _update_if_active(self, changes: dict[str, Any]) -> bool:
        """Update the job unless it was cancelled or a newer worker owns it; whether it was updated."""
        generation = self.job.get("generation")
        applied = False

        def mutate(record: dict[str, Any]) -> None:
            nonlocal applied
            applied = record.get("status") in ACTIVE and record.get("generation") == generation
            if applied:
                record.update(changes)

        self.store.update(self.job_id, mutate)
        return applied

    def _forget_turn_steps(self) -> None:
        """Drop the ended turn's step records: status must not show its tools as
        running, and a step number used again must not alter an earlier search."""
        self._active_tools = {}
        self._searches_by_step = {}
        self.progress["active_tools"] = []
        self._save_progress(force=True)

    def _stop_web_search(self) -> None:
        """Refuse further searches in this round. The next round writes its own policy."""
        policy = dict(read_json(self.dir / container.POLICY_FILE, {}), web=False, web_stopped=True)
        container.rewrite_policy(self.dir, policy, self.job.get("isolation"))

    def _message_after_stall(self, outcome: TurnOutcome) -> str:
        if not outcome.hung_searches:
            return CONTINUE_AFTER_STALL
        # Capped, so a hang despite the refusal counts as an ordinary stall.
        self.search_stalls = min(self.search_stalls + 1, MAX_SEARCH_STALLS)
        web_stopped = self.search_stalls >= MAX_SEARCH_STALLS
        if web_stopped:
            self._stop_web_search()
        return _continue_after_search_stall(list(outcome.hung_searches), sorted(set(outcome.interrupted)), web_stopped)

    def _may_resume(self, outcome: TurnOutcome, stalls: int, max_resumes: int) -> bool:
        """Whether to resume after a stall. Hung searches have their own allowance,
        so they do not use up the resumes kept for a stalled model. A turn that
        never started did no work, so it is run again with the same message, also
        on its own allowance."""
        if outcome.kind == "no-start":
            return self.failed_starts <= MAX_START_RETRIES
        if outcome.kind != "stall":
            return False
        if outcome.hung_searches and self.search_stalls < MAX_SEARCH_STALLS:
            return True
        return stalls - self.search_stalls < max_resumes

    def run(self) -> dict[str, Any]:
        try:
            return self._run_round()
        except JobNoLongerActive:
            return self._keep_leftover_container()
        finally:
            if self.job.get("isolation") == "container":
                # The next round is seeded afresh, so the sign-in copy has no use once agy has stopped.
                container.remove_signin(self.dir)

    def _keep_leftover_container(self) -> dict[str, Any]:
        """The job's record, naming a container Docker did not remove, so that cleanup tries it again."""

        def mutate(record: dict[str, Any]) -> None:
            if self.leftover_container and record.get("generation") == self.job.get("generation"):
                record["container"] = self.leftover_container

        return self.store.update(self.job_id, mutate)

    def _run_round(self) -> dict[str, Any]:
        message = (self.dir / "next-message.md").read_text(encoding="utf-8")
        model = self.job.get("model")
        conversation = self.job.get("conversation_id")
        stall_seconds = float(self.job.get("stall_seconds", DEFAULT_STALL_SECONDS))
        contained = self.job.get("isolation") == "container"
        start_default = DEFAULT_CONTAINER_START_SECONDS if contained else DEFAULT_START_SECONDS
        start_seconds = float(self.job.get("start_seconds", start_default))
        model_stalls = 0  # hung searches included, failed starts not
        max_resumes = int(self.job.get("max_stall_resumes", DEFAULT_MAX_STALL_RESUMES))
        deadline = time.monotonic() + 60 * float(self.job.get("max_minutes", DEFAULT_MAX_MINUTES))
        queued_before = _count_lines(self.dir / "queued.ndjson")
        round_record: dict[str, Any] = {
            "started_at": now_iso(),
            "model": model,
            "stalls": [],
            "kind": self.job.get("next_round_kind", "initial"),
        }
        if self.job.get("pending_approval_wait_s") is not None:
            round_record["approval_wait_s"] = self.job["pending_approval_wait_s"]
        started = time.monotonic()
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        usage_total: dict[str, int] = {}
        leftover = self.job.get("container")
        if leftover:
            # An earlier round's container whose removal was not confirmed
            # could still write into the working copy this round uses.
            _remove_container(leftover)
        if self.job.get("isolation") == "container":
            # A fresh home for this round, from the sign-in, with the policy hook.
            container.seed_home(self.dir, hooks=container.hook_settings(Path(self.job["plugin_root"]), self.dir))
        # stderr is appended to across rounds; earlier rounds' errors are not this round's.
        self.stderr_start = _file_size(self.stderr_path)
        # Each run writes its own log; only this round's are kept.
        _clear_logs(self.log_dir)
        self.round_logs = []

        while True:
            self.step_usage = {}
            log_path = _new_log_path(self.log_dir, len(self.round_logs) + 1)
            self.round_logs.append(log_path)
            outcome = run_turn(
                self._command(model, conversation, log_path),
                cwd=Path(self.job["worktree"]),
                message=message,
                events_path=self.dir / "events.ndjson",
                log_path=log_path,
                stderr_path=self.stderr_path,
                stall_seconds=stall_seconds,
                deadline=deadline,
                on_event=self.on_event,
                env=env,
                tool_stall_seconds=float(self.job.get("tool_stall_seconds", DEFAULT_TOOL_STALL_SECONDS)),
                search_stall_seconds=float(self.job.get("search_stall_seconds", DEFAULT_SEARCH_STALL_SECONDS)),
                on_start=self._record_agy_pid,
                on_stop=self._stop_container,
                start_seconds=start_seconds,
            )
            self._forget_turn_steps()
            # A finished turn reports its total; an interrupted one only its steps.
            turn_usage = (outcome.result or {}).get("usage") or self.step_usage
            for key, value in turn_usage.items():
                if isinstance(value, int):
                    usage_total[key] = usage_total.get(key, 0) + value
            if self.leftover_container:
                break  # no further turn while the last container may still be running
            conversation = self.job.get("conversation_id") or conversation
            no_start = outcome.kind == "no-start"
            self.failed_starts = self.failed_starts + 1 if no_start else 0
            if (conversation or no_start) and self._may_resume(outcome, model_stalls, max_resumes):
                if not self._update_if_active({}):
                    raise JobNoLongerActive(self.job_id)  # before the retry changes the policy or the progress
                round_record["stalls"].append(
                    {
                        "at": now_iso(),
                        "model": model,
                        "reason": outcome.detail,
                        "resumed_on": model,
                        "silent_s": round(outcome.silent_s),
                    }
                )
                self.progress["last_event_at"] = None  # the next turn's agy has not started yet
                self._save_progress(force=True)
                if no_start:
                    self.start_retries += 1
                    phase = "agy did not start; starting it again"
                else:
                    model_stalls += 1
                    message = self._message_after_stall(outcome)
                    cause = "web search hung" if outcome.hung_searches else "stalled"
                    phase = f"{cause} on {model or 'agy default'}; resuming on the same model"
                update = {
                    "status": "resuming",
                    "phase": phase,
                    "current_stalls": list(round_record["stalls"]),
                }
                if not self._update_if_active(update):
                    raise JobNoLongerActive(self.job_id)
                continue
            break

        round_record.update(
            {
                "finished_at": now_iso(),
                "duration_s": round(time.monotonic() - started, 1),
                "final_model": model,
                "usage": usage_total or None,
            }
        )
        return self._finish(outcome, round_record, queued_before)

    # Completion -------------------------------------------------------------

    def _finish(self, outcome: TurnOutcome, round_record: dict[str, Any], queued_before: int) -> dict[str, Any]:
        if not self._mark_finishing():
            raise JobNoLongerActive(self.job_id)  # an earlier round's result and patch stay as they are
        result = outcome.result or {}
        queued = _read_lines(self.dir / "queued.ndjson")[queued_before:]
        commands = [q["command"] for q in queued] + self.denied_commands
        commands = list(dict.fromkeys(c for c in commands if c))
        round_record["queued_commands"] = commands

        # With --json-schema the reply may be only in structured_output; keep
        # it readable as text in case it fails the shape check below.
        response = result.get("response") or ""
        if not response and "structured_output" in result:
            response = json.dumps(result["structured_output"], indent=2)
        stored: dict[str, Any] = {
            "kind": self.job["kind"],
            "generation": self.job.get("generation"),  # which round's result this is
            "agy_status": result.get("status"),
            "response": response,
            "error": result.get("error"),
            "usage": result.get("usage"),
            "denied_actions": result.get("denied_actions"),
            "queued_commands": commands,
            "web": bool(self.job.get("web")),
            "web_searches": self.web_searches,
            "web_stopped": self.search_stalls >= MAX_SEARCH_STALLS,
        }
        round_record["web_searches"] = len(self.web_searches)
        error = None
        failure_class = None
        fault = None
        stderr_tail = _tail(self.stderr_path, self.stderr_start)
        if outcome.kind != "result":
            error = outcome.detail
            stored["stderr_tail"] = stderr_tail
        elif result.get("status") != "SUCCESS":
            error = result.get("error") or f"agy finished with status {result.get('status')}"
        if error is not None:
            log_text = "\n".join(_read_log_chunk(path, 0)[0] for path in self.round_logs)
            texts = (stderr_tail, log_text, str(result.get("error") or ""))
            failure_class = failure.classify(outcome.kind, *texts)
            fault = failure.fault(failure_class, error, outcome.detail)
            error = failure.advice(failure_class, error, *texts)

        kind = self.job["kind"]
        # agy can report an error (a stream idle timeout, seen live) and still
        # deliver the whole reply, so a review is parsed whenever there is one.
        if kind in ("review", "adversarial-review") and (error is None or response):
            schema = read_json(Path(self.job["json_schema"]), {}) if self.job.get("json_schema") else {}
            stored["review"], stored["parse_error"] = _parse_review(result, schema)
        if kind == "plan" and self.plan_paths:
            plan_file = Path(self.plan_paths[-1])
            plan_text = self._read_plan(plan_file)
            if plan_text is not None:
                stored["plan_path"] = str(plan_file)
                stored["plan_markdown"] = plan_text
        # Grounding links expire, so they are resolved now rather than when the result is read.
        # Only a job allowed to search contacts Google; a reply that quotes old links stays offline.
        structured = json.dumps(result["structured_output"]) if "structured_output" in result else ""
        cited_text = "\n".join([response, structured, stored.get("plan_markdown") or ""])
        if self.job.get("web") and citations.links_in(cited_text):
            stored["cited_links"] = citations.resolve(cited_text)
        if self.leftover_container:
            # The turn's container may still be changing the working copy, so
            # nothing is exported from it.
            note = str(ContainerNotRemoved(self.leftover_container))
            if error is None:
                error, failure_class = note, "container"
            else:
                error = f"{error}\n\nAlso, {note}"
                if failure_class == "no-start":
                    # The second start was never tried, because the first one's container is still there.
                    failure_class, fault = "container", None
        patch_file = self.dir / "changes.patch"
        if patch_file.exists():
            patch_file.unlink()  # never leave an earlier round's patch for apply
        if self.job.get("writable") and not self.leftover_container:
            try:
                changes = self._export_changes()
                patch_file.write_bytes(changes["patch"])
                self.written.add(patch_file.name)
                stored["changed_files"] = changes["name_status"]
                stored["changed_paths"] = changes["paths"]
            except (gitctx.GitError, RuntimeError) as exc:
                if isinstance(exc, ContainerNotRemoved):
                    # Kept on the job: the next round, or deleting the job, tries again.
                    self.leftover_container = exc.name
                if error is None:
                    failed_class = "container" if isinstance(exc, ContainerNotRemoved) else "agy-failed"
                    error, failure_class = f"could not export agy's changes: {exc}", failed_class
                else:
                    error = f"{error}\n\nAlso, could not export agy's changes: {exc}"

        if failure_class is not None and fault is None:
            fault = failure.fault(failure_class)
        write_json(self.dir / "result.json", stored)
        self.written.add("result.json")
        if error is not None:
            status = "failed"
        elif commands:
            status = "needs-approval"
        else:
            status = "completed"

        def mutate(record: dict[str, Any]) -> None:
            record.setdefault("rounds", []).append(round_record)
            record.pop("pending_approval_wait_s", None)
            if record.get("status") in ("cancelled", "stopping") or record.get("generation") != self.job.get(
                "generation"
            ):
                return  # cancelled, or a newer worker owns the job
            record.update(
                {
                    "status": status,
                    "phase": "done" if status == "completed" else status,
                    "error": error,
                    "failure": failure_class,
                    "fault": fault,
                    "pid": None,
                    "agy_pid": None,
                    "container": self.leftover_container,
                    "model": round_record["final_model"],
                    "completed_at": now_iso(),
                    "queued_commands": commands,
                    "has_changes": bool(stored.get("changed_paths")),
                    "progress": dict(self.progress, text=self.progress["text"][-400:]),
                }
            )
            record.pop("current_stalls", None)

        record = self.store.update(self.job_id, mutate)
        # A review's or plan's working copy has no further use unless agy is
        # waiting on queued commands, so remove it rather than leave it
        # registered in the user's repository. Tasks keep theirs for
        # --resume-last and apply. While a container may still be running in
        # it, the copy stays; pruning or cleanup retries the removal first.
        finished = ("completed", "failed", "cancelled")
        if self.job.get("kind") != "task" and record.get("status") in finished and not self.leftover_container:
            gitctx.remove_worktree(self.job["repo_root"], Path(self.job["worktree"]))
        return record

    def _read_plan(self, path: Path) -> str | None:
        """The plan artifact's text, or None unless the file really sits under the brain directory.

        agy writes everything below the trusted directory, so a link planted
        anywhere in that part of the path, the brain directory itself
        included, could point at any file the host user can read. The path
        must lie under the brain directory, no component below the trusted
        directory may be a link (the trusted part may: a home behind a
        symlink still works), and the file is opened without following a
        final link.
        """
        trusted, brain = self._plan_anchor()
        wanted = os.path.normpath(str(path))
        real_trusted = os.path.realpath(str(trusted))
        # agy may report the path through the trusted directory's real name.
        for base in {os.path.normpath(str(trusted)), real_trusted}:
            root = os.path.join(base, str(brain))
            if wanted.startswith(root + os.sep):
                relative = os.path.relpath(wanted, base)
                break
        else:
            return None
        if os.path.realpath(wanted) != os.path.join(real_trusted, relative):
            return None  # a link somewhere below the trusted directory
        fd = _open_regular(wanted)
        if fd is None:
            return None
        with os.fdopen(fd, "rb") as handle:
            return handle.read().decode("utf-8", errors="replace")

    def _export_changes(self) -> dict[str, Any]:
        """agy's changes as a patch. A container job computes it inside the
        container, so the host runs no git over files agy has written."""
        worktree = Path(self.job["worktree"])
        if self.job.get("isolation") != "container":
            return gitctx.export_changes(worktree, self.job["baseline"])
        mount = container.job_mount(self.dir)
        (mount / "changes.patch").unlink(missing_ok=True)
        # The export container is recorded on the job like the turn's, so a
        # cancel or a session end removes it too.
        name = f"{self._container_name()}-export"
        # The export stages agy's edits in the copy's own index, so it needs
        # the copy writable even after a read-only round.
        command = container.export_command(
            self.job["baseline"], name=name, mounts=self._mounts(writable=True), home=container.export_home(self.dir)
        )
        self.store.update(self.job_id, lambda r: r.update({"container": name}))
        proc: subprocess.CompletedProcess | None = None
        removed = False
        try:
            proc = subprocess.run(command, capture_output=True, text=True, timeout=EXPORT_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            pass
        finally:
            # Also when a cancel or session end stops the worker mid-export.
            removed = container.remove(name)
        if proc is not None and proc.returncode == 0:
            if not removed:
                raise ContainerNotRemoved(name)
        else:
            # The export's own failure comes first; a removal failure is added to it.
            why = (
                f"the export container did not finish within {EXPORT_TIMEOUT_SECONDS} s"
                if proc is None
                else f"the export container failed: {proc.stderr.strip()[-500:]}"
            )
            if not removed:
                self.leftover_container = name
                why += f"\n\nAlso, {ContainerNotRemoved(name)}"
            raise RuntimeError(why)
        # The export ran git under the copy's own configuration, which agy may
        # have written, so only the patch is taken from it, as a plain file,
        # and everything said about the patch is read from its bytes here.
        fd = _open_regular(mount / "changes.patch")
        if fd is None:
            raise RuntimeError("the export container wrote no result")
        with os.fdopen(fd, "rb") as handle:
            patch = handle.read()
        paths = gitctx.patch_paths(self.job["repo_root"], patch)
        return {"patch": patch, "name_status": gitctx.name_status(paths), "paths": paths}


def _parse_review(result: dict[str, Any], schema: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    structured = result.get("structured_output")
    if isinstance(structured, dict):
        return _checked_review(structured, schema)
    text = str(result.get("response", "")).strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text[text.find("\n") + 1 :] if "\n" in text else text
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return None, "agy did not return JSON"
    try:
        value = json.loads(text[start : end + 1])
    except ValueError as exc:
        return None, f"agy returned invalid JSON: {exc}"
    if not isinstance(value, dict):
        return None, "agy returned JSON that is not an object"
    return _checked_review(value, schema)


def _checked_review(review: dict[str, Any], schema: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    """Accept a review only when it has the schema's required keys and types.

    Enumerations and bounds are not enforced: a review with an unexpected
    severity word is still worth showing, while a wrong type would make the
    rendering fail or print nonsense. On rejection the reply is shown raw.
    """
    problem = _type_mismatch(review, schema, "review")
    if problem:
        return None, f"agy returned a review that does not match the schema: {problem}"
    return review, None


JSON_TYPES = {
    "object": dict,
    "array": list,
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
}


def _type_mismatch(value: Any, schema: dict[str, Any], where: str) -> str | None:
    """Describe the first place value's types or required keys differ from schema, or None."""
    expected = schema.get("type")
    if expected in JSON_TYPES and (
        not isinstance(value, JSON_TYPES[expected]) or isinstance(value, bool) != (expected == "boolean")
    ):
        return f"{where} should be {'an' if expected[0] in 'aeiou' else 'a'} {expected}"
    if expected == "object":
        for key in schema.get("required", []):
            if key not in value:
                return f"{where} lacks {key}"
        for key, subschema in schema.get("properties", {}).items():
            if key in value:
                problem = _type_mismatch(value[key], subschema, f"{where}.{key}")
                if problem:
                    return problem
    if expected == "array" and "items" in schema:
        for index, item in enumerate(value):
            problem = _type_mismatch(item, schema["items"], f"{where}[{index}]")
            if problem:
                return problem
    return None


def _read_lines(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    records = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            records.append(json.loads(line))
        except ValueError:
            continue
    return records


def _count_lines(path: Path) -> int:
    return len(_read_lines(path))


def _tail(path: Path, start: int = 0, limit: int = 2000) -> str:
    """The last limit bytes of path that lie at or after start, read without following a link."""
    fd = _open_regular(path)
    if fd is None:
        return ""
    with os.fdopen(fd, "rb") as handle:
        handle.seek(max(start, os.fstat(handle.fileno()).st_size - limit))
        return handle.read(limit).decode("utf-8", errors="replace")


def _pid_exists(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _command_line(pid: int) -> str | None:
    """The process's command line, or None when ps cannot report it."""
    try:
        proc = subprocess.run(["ps", "-ww", "-o", "args=", "-p", str(pid)], capture_output=True, text=True)
    except OSError:
        return None
    return proc.stdout if proc.returncode == 0 else None


def terminate_job_processes(
    jobs: list[dict[str, Any]],
    grace: float = STOP_GRACE_SECONDS,
    unchecked: dict[str, list[int]] | None = None,
) -> bool:
    """Stop the workers and agy process groups of several jobs at once,
    escalating to SIGKILL after one shared grace period.

    A live process whose command line ps cannot report is not signalled,
    because it might no longer be the job's; its pid is added to
    unchecked under the job id, so the caller can say it may still be running.
    """
    groups = set()
    containers = [str(job["container"]) for job in jobs if job.get("container")]
    for job in jobs:
        for key in ("pid", "agy_pid"):
            pid = job.get(key)
            if not pid:
                continue
            try:
                group = os.getpgid(int(pid))
            except (ProcessLookupError, PermissionError, ValueError):
                continue
            # Both processes were started with start_new_session, so a live one
            # leads its own group and carries the job id on its command line
            # (the worker as an argument, agy in its --log-file path). A stale
            # record whose pid the system has since given to another process
            # fails these tests, and signalling that process's group would
            # stop the user's own programs.
            if group != int(pid):
                continue
            command_line = _command_line(int(pid))
            if command_line is None:
                # ps also fails for a process that exited after getpgid.
                if unchecked is not None and _pid_exists(int(pid)):
                    unchecked.setdefault(str(job.get("id", "")), []).append(int(pid))
            elif str(job.get("id", "")) in command_line:
                groups.add(group)
    for group in groups:
        _signal_group(group, signal.SIGTERM)
    # Containers after the signals, all at once and under the same deadline,
    # so a slow Docker daemon neither delays the signals nor stretches a
    # session-end hook past its budget.
    deadline = time.monotonic() + grace
    removals = [
        threading.Thread(target=container.remove, args=(name,), kwargs={"timeout": grace}, daemon=True)
        for name in containers
    ]
    for thread in removals:
        thread.start()
    while time.monotonic() < deadline:
        if not any(_signal_group(group, 0) for group in groups) and not any(t.is_alive() for t in removals):
            return bool(groups or containers)
        time.sleep(0.2)
    for group in groups:
        _signal_group(group, signal.SIGKILL)
    return bool(groups or containers)


__all__ = ["JobRunner", "run_turn", "terminate_job_processes", "read_json"]
