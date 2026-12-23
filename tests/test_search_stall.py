"""A web search that never returns is stopped at its own limit, and the job goes on without it."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest
from agylib import render
from agylib.policy import WEB_STOPPED_REASON, decide
from agylib.runner import DEFAULT_SEARCH_STALL_SECONDS, DEFAULT_TOOL_STALL_SECONDS, JobRunner, TurnOutcome, run_turn

OPTIONS = ("--no-os-sandbox", "--isolation", "host", "--read-only", "--web", "--search-stall-seconds", "3")


def _turn(tmp_path: Path, tool: str, seconds_active: float, search_limit: float = 180, tool_limit: float = 1800):
    """Run a stand-in agy that starts one tool, stays silent, then finishes it."""
    step = {"step_index": 1, "step_type": "tool", "tool_name": tool, "tool_info": {"parameters": {"query": "q"}}}
    script = tmp_path / "one_tool.py"
    script.write_text(
        "import json, sys, time\n"
        "sys.stdin.read()\n"
        f"step = {step!r}\n"
        "def emit(event):\n    print(json.dumps(event), flush=True)\n"
        "emit({'event': 'step_update', 'step_update': dict(step, state='ACTIVE')})\n"
        f"time.sleep({seconds_active})\n"
        "emit({'event': 'step_update', 'step_update': dict(step, state='DONE')})\n"
        "emit({'event': 'result', 'result': {'status': 'SUCCESS', 'response': 'ok'}})\n"
    )
    return run_turn(
        [sys.executable, str(script)],
        cwd=tmp_path,
        message="hi",
        events_path=tmp_path / "e",
        log_path=tmp_path / "l",
        stderr_path=tmp_path / "s",
        stall_seconds=1,
        deadline=time.monotonic() + 40,
        on_event=lambda e: None,
        search_stall_seconds=search_limit,
        tool_stall_seconds=tool_limit,
    )


def test_a_silent_search_is_stopped_at_the_search_limit(tmp_path):
    started = time.monotonic()
    outcome = _turn(tmp_path, "search_web", 30, search_limit=1)
    assert outcome.kind == "stall" and outcome.hung_searches == ("q",)
    assert outcome.detail == "search_web did not return within 1 s"
    assert time.monotonic() - started < 15


def test_agy_is_told_of_every_unfinished_search_and_interrupted_tool(tmp_path):
    def active(index: int, tool: str, query: str) -> str:
        info = {"parameters": {"query": query}}
        update = {"step_index": index, "step_type": "tool", "tool_name": tool, "state": "ACTIVE", "tool_info": info}
        return json.dumps({"event": "step_update", "step_update": update})

    lines = "\n".join([active(1, "search_web", "A"), active(2, "search_web", "B"), active(3, "run_command", "")])
    script = tmp_path / "three_tools.py"
    script.write_text(f"import sys, time\nsys.stdin.read()\nprint({lines!r}, flush=True)\ntime.sleep(30)\n")
    outcome = run_turn(
        [sys.executable, str(script)],
        cwd=tmp_path,
        message="hi",
        events_path=tmp_path / "e",
        log_path=tmp_path / "l",
        stderr_path=tmp_path / "s",
        stall_seconds=30,
        deadline=time.monotonic() + 40,
        on_event=lambda e: None,
        search_stall_seconds=1,
    )
    assert outcome.hung_searches == ("A", "B") and outcome.interrupted == ("run_command",)
    runner = JobRunner.__new__(JobRunner)
    runner.search_stalls = 0
    message = runner._message_after_stall(outcome)
    assert '"A", "B"' in message and "stopped too: run_command. Do not assume they finished" in message


def test_a_silent_command_keeps_the_longer_tool_limit(tmp_path):
    outcome = _turn(tmp_path, "run_command", 5, search_limit=1)
    assert outcome.kind == "result"
    assert DEFAULT_SEARCH_STALL_SECONDS < DEFAULT_TOOL_STALL_SECONDS


def test_a_stalled_command_is_named_in_the_reason(tmp_path):
    outcome = _turn(tmp_path, "run_command", 30, tool_limit=1)
    assert outcome.kind == "stall" and not outcome.hung_searches
    assert outcome.detail == "no agy progress for 1 s while running run_command"


def test_a_search_that_finishes_in_time_is_not_a_stall(tmp_path):
    assert _turn(tmp_path, "search_web", 3, search_limit=20).kind == "result"


def test_a_hung_search_is_caught_behind_other_tools_and_named_on_resume(companion):
    proc = companion.run("task", *OPTIONS, "look", scenario="search-hang")
    assert "Finished without the search." in proc.stdout
    assert '- unfinished: "first query"' in proc.stdout
    (stall,) = companion.job()["rounds"][0]["stalls"]
    assert stall["reason"] == "search_web did not return within 3 s"
    message = json.loads(companion.agy_calls()[1]["stdin"])["message"]["content"]
    assert '"first query"' in message and "Do not repeat any query listed here" in message
    assert "turned off partway" not in proc.stdout


def test_a_second_hung_search_turns_web_search_off_for_the_round_only(companion):
    proc = companion.run("task", *OPTIONS, "look", scenario="search-hang", FAKE_AGY_STALL_RESUMES="1")
    job = companion.job()
    assert job["status"] == "completed" and len(job["rounds"][0]["stalls"]) == 2
    assert f"search_web: {WEB_STOPPED_REASON}" in proc.stdout
    assert "Web search was turned off partway through this round" in proc.stdout
    message = json.loads(companion.agy_calls()[2]["stdin"])["message"]["content"]
    assert "do not call search_web again" in message
    # The fake agy reuses step 1 in every run, and each search keeps its own record.
    stored = json.loads((companion.job_dir(job["id"]) / "result.json").read_text())
    searches = [(s["query"], s["outcome"]) for s in stored["web_searches"]]
    assert searches == [("first query", "unfinished"), ("resumed query", "unfinished"), ("resumed query", "failed")]
    follow_up = [option for option in OPTIONS if option != "--web"]
    proc = companion.run("task", *follow_up, "--resume-last", "again", scenario="web")
    assert "search_web: allow" in proc.stdout


def test_status_shows_the_running_tool_and_its_age(companion):
    options = (*OPTIONS[:-1], "600")
    companion.run("task", *options, "--background", "look", scenario="search-hang")
    job = companion.wait_for(lambda j: (j.get("progress") or {}).get("active_tools"))
    assert "Running now: search_web for " in companion.run("status", job["id"]).stdout
    companion.run("cancel", job["id"])
    assert "Running now" not in companion.run("status", job["id"]).stdout


def test_a_resumed_job_does_not_show_the_cancelled_rounds_tools(companion):
    companion.run("task", *OPTIONS[:-1], "600", "--background", "look", scenario="search-hang")
    job = companion.wait_for(lambda j: (j.get("progress") or {}).get("active_tools"))
    companion.run("cancel", job["id"])
    companion.run(
        "task", *OPTIONS, "--resume-last", "--background", "--model", "gemini-4-neon-high", "again", scenario="stall"
    )
    companion.wait_for(lambda j: j["status"] == "running" and j.get("agy_pid"))
    assert "Running now" not in companion.run("status", job["id"]).stdout


@pytest.mark.parametrize("read_delay", [1.5, 13])
def test_events_already_queued_are_read_before_a_search_is_called_hung(tmp_path, read_delay):
    def step(index: int, tool: str, state: str) -> dict:
        update = {"step_index": index, "step_type": "tool", "tool_name": tool, "state": state}
        return {"event": "step_update", "step_update": update}

    events = [step(1, "search_web", "ACTIVE"), step(2, "read_file", "ACTIVE"), step(1, "search_web", "DONE")]
    events.append({"event": "result", "result": {"status": "SUCCESS", "response": "ok"}})
    script = tmp_path / "all_at_once.py"
    text = "\n".join(json.dumps(e) for e in events)
    script.write_text(f"import sys\nsys.stdin.read()\nprint({text!r}, flush=True)\n")
    waits = iter([1.0, read_delay])  # let everything queue, then pass the limit before the search's end is read
    outcome = run_turn(
        [sys.executable, str(script)],
        cwd=tmp_path,
        message="hi",
        events_path=tmp_path / "e",
        log_path=tmp_path / "l",
        stderr_path=tmp_path / "s",
        stall_seconds=30,
        deadline=time.monotonic() + 40,
        on_event=lambda e: time.sleep(next(waits, 0)),
        search_stall_seconds=1,
    )
    assert outcome.kind == "result"


def test_hung_searches_do_not_use_up_the_resumes_for_other_stalls():
    runner = JobRunner.__new__(JobRunner)
    stall = TurnOutcome("stall", "no agy progress", None)
    hung = stall._replace(hung_searches=("q",))
    runner.search_stalls = 0
    assert runner._may_resume(hung, 2, 2)  # after two model stalls
    runner.search_stalls = 2
    assert runner._may_resume(stall, 3, 2)
    assert not runner._may_resume(stall, 4, 2)
    assert not runner._may_resume(hung, 4, 2)  # hung although searches are refused
    assert not runner._may_resume(TurnOutcome("timeout", "", None), 0, 2)


def test_a_host_policy_rewrite_does_not_follow_a_link(tmp_path):
    target = tmp_path / "users-file.json"
    target.write_text('{"kind": "task"}')
    (tmp_path / "policy.json").symlink_to(target)
    runner = JobRunner.__new__(JobRunner)
    runner.dir, runner.job = tmp_path, {"isolation": "host"}
    runner._stop_web_search()
    assert target.read_text() == '{"kind": "task"}'
    assert json.loads((tmp_path / "policy.json").read_text())["web_stopped"] is True


def test_policy_says_why_a_stopped_search_is_refused():
    call = {"toolCall": {"name": "search_web", "args": {"query": "q"}}}
    for isolation in ("host", "container"):
        decision = decide(call, {"isolation": isolation, "web": False, "web_stopped": True})
        assert decision.decision == "deny" and decision.reason == WEB_STOPPED_REASON


def test_status_without_active_tools_adds_no_line():
    job = {"id": "task-1", "status": "running", "progress": {"steps": 1, "tools": 0, "last_tool": None}}
    assert "Running now" not in render.job_detail(job)
