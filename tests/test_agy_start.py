"""Starting agy: its message must reach it whatever the pipes hold, and a failure must name where the fault lies."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from agylib import failure, render
from agylib.runner import TurnOutcome, run_turn

HOST = ("--no-os-sandbox", "--isolation", "host", "--read-only")


def _turn(
    tmp_path: Path,
    source: str,
    message: str = "hi",
    stall_seconds: float = 20,
    start_seconds: float = 90,
    on_start=None,
    on_stop=None,
):
    script = tmp_path / "agy.py"
    script.write_text(source)
    return run_turn(
        [sys.executable, str(script)],
        cwd=tmp_path,
        message=message,
        events_path=tmp_path / "e",
        log_path=tmp_path / "l",
        stderr_path=tmp_path / "s",
        deadline=time.monotonic() + 30,
        on_event=lambda e: None,
        stall_seconds=stall_seconds,
        start_seconds=start_seconds,
        on_start=on_start,
        on_stop=on_stop,
    )


CHATTY_START = """
import json, sys
print(json.dumps({"event": "init", "pad": "x" * 1000000}), flush=True)
text = json.loads(sys.stdin.readline())["message"]["content"]
print(json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": str(len(text))}}))
"""


def test_agy_may_write_more_than_a_pipe_holds_before_it_reads_its_message(tmp_path):
    # Run in a child with a time limit: the fault this guards against blocks
    # run_turn itself, where neither of its own timers can end it.
    code = (
        f"import sys; sys.path[:0] = {[str(Path(__file__).parent), *sys.path]!r}\n"
        "from pathlib import Path\n"
        "from test_agy_start import CHATTY_START, _turn\n"
        "outcome = _turn(Path(sys.argv[1]), CHATTY_START, 'm' * 1000000)\n"
        "print(outcome.kind, outcome.result['response'])\n"
    )
    proc = subprocess.run([sys.executable, "-c", code, str(tmp_path)], capture_output=True, text=True, timeout=25)
    assert proc.stdout.split() == ["result", "1000000"], proc.stderr


def test_an_agy_that_sends_no_event_is_stopped_at_the_start_limit(tmp_path):
    began = time.monotonic()
    outcome = _turn(tmp_path, "import time\ntime.sleep(60)\n", start_seconds=1)
    assert outcome.kind == "no-start"
    assert time.monotonic() - began < 15


def test_the_start_limit_does_not_apply_once_agy_has_started(tmp_path):
    source = (
        "import json, time\n"
        "print(json.dumps({'event': 'init'}), flush=True)\n"
        "time.sleep(5)\n"
        "print(json.dumps({'event': 'result', 'result': {'status': 'SUCCESS'}}), flush=True)\n"
    )
    assert _turn(tmp_path, source, start_seconds=1).kind == "result"


def _silent_starts(companion, tmp_path, count: int) -> None:
    counter = tmp_path / "silent-starts"
    counter.write_text(str(count))
    companion.env["FAKE_AGY_SILENT_STARTS"] = str(counter)


def test_a_silent_start_is_run_again_with_the_same_message(companion, tmp_path):
    _silent_starts(companion, tmp_path, 1)
    companion.run("task", *HOST, "--stall-seconds", "2", "explain it")
    job = companion.job()
    assert job["status"] == "completed"
    assert [s["reason"] for s in job["rounds"][0]["stalls"]] == ["agy sent no event within 2 s of starting"]
    call = companion.agy_calls()[-1]
    assert "--conversation" not in call["argv"]
    assert "explain it" in json.loads(call["stdin"])["message"]["content"]


def test_an_agy_that_never_starts_fails_without_blaming_google(companion, tmp_path):
    _silent_starts(companion, tmp_path, 9)
    proc = companion.run("task", *HOST, "--stall-seconds", "1", "explain it", check=False)
    assert proc.returncode == failure.EXIT_CODES["no-start"]
    assert "Failure: no-start (exit 18)" in proc.stdout
    assert "not Google's model" in proc.stdout


def test_a_model_that_stays_silent_is_reported_as_googles_side(companion):
    companion.env["FAKE_AGY_STALL_RESUMES"] = "1"
    proc = companion.run("task", *HOST, "--model", "high", "explain it", scenario="stall-log", check=False)
    assert proc.returncode == failure.EXIT_CODES["stall"]
    assert "Fault: Google's side." in proc.stdout


@pytest.mark.parametrize("name", ["stall", "timeout", "agy-failed", None])
def test_a_fault_without_evidence_is_not_blamed_on_anyone(name):
    assert failure.fault(name, "no agy progress for 330 s").startswith("not determined")


def test_a_result_slowed_by_the_model_says_so():
    stall = {"reason": "agy log: stream idle timeout", "silent_s": 301}
    hung = {"reason": "search_web did not return within 180 s", "silent_s": 180}
    job = {"id": "j", "kind": "task", "status": "completed", "rounds": [{"duration_s": 700.4, "stalls": [stall, hung]}]}
    text = render.result_text(job, {"response": "done"})
    assert "the model stopped responding once, which took 301 s of this round's 700 s" in text
    job["rounds"][0]["stalls"] = [hung]
    assert "Google" not in render.result_text(job, {"response": "done"})


def test_status_says_what_a_running_job_is_waiting_for():
    job: dict[str, Any] = {"id": "j", "kind": "task", "status": "running"}
    assert "Waiting for: agy to start" in render.job_detail(job)
    job["progress"] = {"last_event_at": "2026-01-01T00:00:00Z"}
    assert "Waiting for: Google's model (agy is running; it last made progress" in render.job_detail(job)
    job["progress"] = {"active_tools": [{"name": "read_file"}]}
    assert "Waiting for" not in render.job_detail(job)


def test_a_cancelled_job_does_not_promise_a_result():
    text = render.result_text({"id": "j", "kind": "review", "status": "cancelled"}, None)
    assert "cancelled before a result was saved" in text and "No result yet" not in text


def test_a_failed_or_active_job_does_not_count_an_earlier_wait_as_its_own():
    stall = {"reason": "agy log: stream idle timeout", "silent_s": 301}
    job = {"id": "j", "kind": "task", "rounds": [{"duration_s": 905, "stalls": [stall]}]}
    for status in ("failed", "running"):
        assert "Slow because" not in render.job_detail({**job, "status": status})


def test_status_does_not_blame_the_model_once_agy_has_finished():
    job = {"id": "j", "kind": "task", "status": "running", "phase": "finishing"}
    assert "Waiting for" not in render.job_detail(job)


def test_output_that_is_not_an_event_does_not_count_as_a_start(tmp_path):
    outcome = _turn(tmp_path, "import time\nprint('warning', flush=True)\ntime.sleep(60)\n", start_seconds=1)
    assert outcome.kind == "no-start" and outcome.silent_s > 1


def test_a_failed_export_says_where_the_fault_lies(companion, monkeypatch):
    from agylib import gitctx
    from agylib.runner import JobRunner
    from agylib.state import JobStore

    companion.run("task", "--no-os-sandbox", "--isolation", "host", "do it", scenario="reply")
    job = companion.job()
    monkeypatch.setenv("AGY_COMPANION_STATE_DIR", companion.env["AGY_COMPANION_STATE_DIR"])
    store = JobStore(job["repo_root"])
    store.update(job["id"], lambda r: r.update({"status": "running"}))
    runner = JobRunner(store, job["id"])

    def broken_export():
        raise gitctx.GitError("no space")

    monkeypatch.setattr(runner, "_export_changes", broken_export)
    record = runner._finish(
        TurnOutcome("result", "SUCCESS", {"status": "SUCCESS", "response": "ok"}), {"final_model": "m"}, 0
    )
    assert record["failure"] == "agy-failed" and record["fault"].startswith("not determined")


@pytest.mark.parametrize("line", ["warning", "{}", "[1]"])
def test_a_stream_of_output_without_events_cannot_hold_the_job(tmp_path, line):
    began = time.monotonic()
    outcome = _turn(
        tmp_path, f"import time\nwhile True:\n    print({line!r}, flush=True)\n    time.sleep(0.2)\n", start_seconds=2
    )
    assert outcome.kind == "no-start" and time.monotonic() - began < 15


def test_failed_starts_and_model_stalls_have_separate_allowances():
    from agylib.runner import JobRunner

    runner = JobRunner.__new__(JobRunner)
    runner.search_stalls = 0
    runner.failed_starts = 1
    assert runner._may_resume(TurnOutcome("no-start", "", None), 2, 2)  # after two model stalls
    assert runner._may_resume(TurnOutcome("stall", "", None), 1, 2)
    runner.failed_starts = 2
    assert not runner._may_resume(TurnOutcome("no-start", "", None), 0, 2)


def test_a_job_cancelled_during_a_stall_is_not_started_again(companion, tmp_path, monkeypatch):
    from agylib import runner as runner_module
    from agylib.state import JobStore

    companion.run("task", *HOST, "do it", scenario="reply")
    job = companion.job()
    monkeypatch.setenv("AGY_COMPANION_STATE_DIR", companion.env["AGY_COMPANION_STATE_DIR"])
    store = JobStore(job["repo_root"])
    store.update(job["id"], lambda r: r.update({"status": "running"}))
    turns = []

    def cancelled_mid_turn(*args, **kwargs):
        turns.append(1)
        store.update(job["id"], lambda r: r.update({"status": "stopping"}))
        return TurnOutcome("no-start", "silent", None)

    monkeypatch.setattr(runner_module, "run_turn", cancelled_mid_turn)
    result = store.job_dir(job["id"]) / "result.json"
    before = result.read_bytes()
    record = runner_module.JobRunner(store, job["id"]).run()
    assert len(turns) == 1 and record["status"] == "stopping"
    assert result.read_bytes() == before and len(record["rounds"]) == len(job["rounds"])


def test_an_agy_started_just_after_a_cancel_is_stopped(companion, tmp_path, monkeypatch):
    from agylib import runner as runner_module
    from agylib.state import JobStore

    companion.run("task", *HOST, "do it", scenario="reply")
    job = companion.job()
    monkeypatch.setenv("AGY_COMPANION_STATE_DIR", companion.env["AGY_COMPANION_STATE_DIR"])
    store = JobStore(job["repo_root"])
    store.update(job["id"], lambda r: r.update({"status": "stopping"}))
    pids = []
    real_record = runner_module.JobRunner._record_agy_pid

    def record_pid(self, pid):
        pids.append(pid)
        real_record(self, pid)

    monkeypatch.setattr(runner_module.JobRunner, "_record_agy_pid", record_pid)
    monkeypatch.setattr(
        runner_module.JobRunner, "_command", lambda *_: [sys.executable, "-c", "import time; time.sleep(60)"]
    )
    assert runner_module.JobRunner(store, job["id"]).run()["status"] == "stopping"
    with pytest.raises(ProcessLookupError):
        os.kill(pids[0], 0)


def test_the_wait_for_a_silent_model_is_measured_when_agy_reports_it(tmp_path):
    source = (
        "import json, time\n"
        "emit = lambda e: print(json.dumps(e), flush=True)\n"
        "emit({'event': 'init'})\n"
        "time.sleep(4)\n"
        f"open({str(tmp_path / 'l')!r}, 'w').write('stream idle timeout (5m0s)\\n')\n"
        "time.sleep(2.5)\n"
        "emit({'event': 'step_update', 'step_update': {'step_type': 'agent_response'}})\n"
        "time.sleep(60)\n"
    )
    outcome = _turn(tmp_path, source)
    assert outcome.kind == "stall" and outcome.silent_s > 3


def test_a_silent_start_whose_container_stays_is_a_container_failure(companion, monkeypatch):
    from agylib import runner as runner_module
    from agylib.state import JobStore

    companion.run("task", *HOST, "do it", scenario="reply")
    job = companion.job()
    monkeypatch.setenv("AGY_COMPANION_STATE_DIR", companion.env["AGY_COMPANION_STATE_DIR"])
    store = JobStore(job["repo_root"])
    store.update(job["id"], lambda r: r.update({"status": "running"}))
    runner = runner_module.JobRunner(store, job["id"])
    runner.leftover_container = "left-behind"
    record = runner._finish(TurnOutcome("no-start", "agy sent no event", None), {"final_model": "m"}, 0)
    assert record["failure"] == "container" and record["fault"] == failure.fault("container")
    assert "agy sent no event" in record["error"] and "left-behind" in record["error"]


def test_a_cancelled_job_says_which_round_its_result_is_from():
    job = {"id": "j", "kind": "task", "status": "cancelled", "generation": 2}
    text = render.result_text(job, {"response": "round one", "generation": 1})
    assert "An earlier round's follows" in text and "round one" in text
    text = render.result_text(job, {"response": "round two", "generation": 2})
    assert "just after this round's result was saved" in text and "earlier" not in text


def _container_runner(companion, monkeypatch, status):
    from agylib import runner as runner_module
    from agylib.state import JobStore

    companion.run("task", *HOST, "do it", scenario="reply")
    job = companion.job()
    monkeypatch.setenv("AGY_COMPANION_STATE_DIR", companion.env["AGY_COMPANION_STATE_DIR"])
    store = JobStore(job["repo_root"])
    store.update(job["id"], lambda r: r.update({"status": status, "isolation": "container"}))
    return runner_module, store, runner_module.JobRunner(store, job["id"])


def test_a_container_started_just_after_a_cancel_is_named_on_the_job(companion, monkeypatch):
    runner_module, store, runner = _container_runner(companion, monkeypatch, "stopping")
    with pytest.raises(runner_module.JobNoLongerActive):
        runner._record_agy_pid(12345)
    record = store.read(runner.job_id)
    assert record["container"] == runner._container_name() and record.get("agy_pid") != 12345


def test_a_second_container_start_has_its_own_name_and_the_first_is_removed_again(companion, monkeypatch):
    runner_module, store, runner = _container_runner(companion, monkeypatch, "running")
    removed = []
    monkeypatch.setattr(runner_module.container, "remove", lambda name, **_: removed.append(name) or True)
    monkeypatch.setattr(runner_module.container, "seed_home", lambda *_, **__: None)
    monkeypatch.setattr(runner_module.container, "hook_settings", lambda *_: {})
    monkeypatch.setattr(runner_module.JobRunner, "_command", lambda self, *_: [self._container_name()])
    monkeypatch.setattr(runner_module.JobRunner, "_finish", lambda self, outcome, *_: {"kind": outcome.kind})
    used = []

    def silent(command, *, on_stop, **_):
        used.append(command[0])
        on_stop()
        return TurnOutcome("no-start", "silent", None)

    monkeypatch.setattr(runner_module, "run_turn", silent)
    assert runner.run() == {"kind": "no-start"}
    first, second = used
    assert first != second and removed == [first, first, second]


def test_an_interrupted_stop_still_kills_agy_and_removes_the_container(tmp_path, monkeypatch):
    from agylib import runner as runner_module

    pids, stopped = [], []

    def interrupted(self, timeout=None):
        raise SystemExit(1)

    def cancel(pid):
        pids.append(pid)
        time.sleep(1)  # until agy ignores SIGTERM
        monkeypatch.setattr(runner_module.subprocess.Popen, "wait", interrupted)
        raise runner_module.JobNoLongerActive("j")

    source = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)"
    with pytest.raises(SystemExit):
        _turn(tmp_path, source, on_start=cancel, on_stop=lambda: stopped.append(1))
    monkeypatch.undo()
    assert stopped == [1]
    try:
        assert os.waitpid(pids[0], 0)[1] == signal.SIGKILL
    except ChildProcessError:
        pass  # already collected, so it has exited


def test_a_cancelled_start_keeps_the_name_of_a_container_docker_did_not_remove(companion, monkeypatch):
    from agylib import runner as runner_module
    from agylib.state import JobStore

    companion.run("task", *HOST, "do it", scenario="reply")
    job = companion.job()
    monkeypatch.setenv("AGY_COMPANION_STATE_DIR", companion.env["AGY_COMPANION_STATE_DIR"])
    store = JobStore(job["repo_root"])
    store.update(job["id"], lambda r: r.update({"status": "stopping"}))
    runner = runner_module.JobRunner(store, job["id"])

    def cancelled_start(*args, **kwargs):
        runner.leftover_container = "left-behind"
        raise runner_module.JobNoLongerActive(job["id"])

    monkeypatch.setattr(runner_module, "run_turn", cancelled_start)
    record = runner.run()
    assert record["container"] == "left-behind" and record["status"] == "stopping"
