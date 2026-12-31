#!/usr/bin/env python3
"""A stand-in for the agy binary, driven by FAKE_AGY_SCENARIO.

It copies the agy 1.4.7 behaviour the plugin depends on: `-p` swallowing the
next flag is an error, the prompt arrives on stdin as stream-json, output is
stream-json events, tool calls go through the workspace PreToolUse hook, and a
stalled model produces no events while its log records an idle timeout. A
stall scenario stalls only the first attempt; the companion's resume after a
stall then gets a reply, unless FAKE_AGY_STALL_RESUMES is set.
Every invocation's argv and stdin are appended to FAKE_AGY_CALLS.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path


def emit(event: dict) -> None:
    sys.stdout.write(json.dumps(event) + "\n")
    sys.stdout.flush()


def arg_value(argv: list[str], flag: str) -> str | None:
    if flag in argv:
        index = argv.index(flag)
        return argv[index + 1] if index + 1 < len(argv) else None
    return None


def check_print_flag(argv: list[str]) -> None:
    for i, arg in enumerate(argv):
        if arg in ("-p", "--print", "--prompt") and i + 1 < len(argv) and argv[i + 1].startswith("-"):
            sys.stderr.write(
                f'Error: -p took "{argv[i + 1]}" as its prompt, so the intended prompt was left as '
                "an argument and ignored.\n"
            )
            sys.exit(2)


def run_hook(cwd: Path, conversation: str, brain: Path, name: str, args: dict) -> dict:
    # Like agy 1.5.24, run the workspace's hooks and those in ~/.gemini/config/hooks.json.
    # It does not run a hook that is only in ~/.gemini/antigravity-cli/hooks.json.
    configs = []
    for hooks_file in (cwd / ".agents" / "hooks.json", Path.home() / ".gemini" / "config" / "hooks.json"):
        if hooks_file.exists():
            configs += json.loads(hooks_file.read_text()).values()
    payload = {
        "toolCall": {"name": name, "args": args},
        "stepIdx": 2,
        "conversationId": conversation,
        "workspacePaths": [str(cwd)],
        "artifactDirectoryPath": str(brain),
        "modelName": "fake",
    }
    for config in configs:
        for matcher in config.get("PreToolUse", []):
            for hook in matcher.get("hooks", []):
                out = subprocess.run(
                    hook["command"], shell=True, input=json.dumps(payload), capture_output=True, text=True
                )
                try:
                    decision = json.loads(out.stdout)
                except ValueError:
                    continue  # a hook that prints no decision does not object
                if decision.get("decision") == "deny":
                    return decision
    return {"decision": "allow"}


def tool_step(conversation: str, index: int, name: str, params: dict, decision: dict, output: str = "ok") -> None:
    base = {"conversation_id": conversation, "step_index": index, "step_type": "tool", "tool_name": name}
    emit(
        {
            "event": "step_update",
            "step_update": dict(base, state="ACTIVE", tool_info={"name": name, "parameters": params}),
        }
    )
    if decision.get("decision") == "deny":
        error = {"type": "TOOL_ERROR", "message": f"tool call denied by pre-tool hook: {decision.get('reason')}"}
        emit(
            {
                "event": "step_update",
                "step_update": dict(
                    base, state="ERROR", tool_info={"name": name, "parameters": params, "error": error}
                ),
            }
        )
    else:
        emit(
            {
                "event": "step_update",
                "step_update": dict(
                    base, state="DONE", tool_info={"name": name, "parameters": params, "output": output}
                ),
            }
        )


def result(conversation: str, response: str, status: str = "SUCCESS", **extra) -> None:
    usage = {
        "input_tokens": 100,
        "output_tokens": 20,
        "thinking_tokens": 0,
        "cache_read_tokens": 0,
        "total_tokens": 120,
    }
    emit(
        {
            "event": "result",
            "result": dict(
                {
                    "conversation_id": conversation,
                    "status": status,
                    "response": response,
                    "duration_seconds": 0.1,
                    "num_turns": 1,
                    "usage": usage,
                },
                **extra,
            ),
        }
    )


def search_hang(conversation: str, cwd: Path, brain: Path, message: str, always: bool) -> None:
    """Start a search that never returns while another tool keeps reporting.

    A run resumed after a hung search finishes without one, unless always is
    set; then it searches again, and finishes once the hook refuses.
    """
    resumed = message.startswith("Your previous attempt stopped because a web search did not return")
    if resumed and not always:
        result(conversation, "Finished without the search.")
        return
    params = {"query": "resumed query" if resumed else "first query"}
    decision = run_hook(cwd, conversation, brain, "search_web", params)
    if decision.get("decision") == "deny":
        tool_step(conversation, 1, "search_web", params, decision)
        result(conversation, f"search_web: {decision.get('reason')}")
        return
    step = {"conversation_id": conversation, "step_index": 1, "state": "ACTIVE", "step_type": "tool"}
    info = {"name": "search_web", "parameters": params}
    emit({"event": "step_update", "step_update": dict(step, tool_name="search_web", tool_info=info)})
    index = 2
    while True:
        tool_step(conversation, index, "read_file", {"Path": str(cwd / "stats.py")}, {"decision": "allow"})
        index += 1
        time.sleep(0.5)


def main() -> int:
    argv = sys.argv[1:]
    calls = os.environ.get("FAKE_AGY_CALLS")
    if argv == ["--version"]:
        key = "FAKE_IMAGE_VERSION" if os.environ.get("FAKE_AGY_IN_CONTAINER") else "FAKE_HOST_VERSION"
        print(os.environ.get(key, "1.5.28"))
        return 0
    if argv == ["models"]:
        # agy prints an error and still exits 0 when it is not signed in.
        print("Fetching available models...")
        if os.environ.get("FAKE_AGY_SCENARIO") == "auth":
            print("Error: Please sign in to view available models. Launch the CLI without arguments to sign in.")
        else:
            print("gemini-4-argon-high\tGemini 4 Argon (High)\ngemini-4-argon-low\tGemini 4 Argon (Low)")
        return 0
    check_print_flag(argv)
    silent_starts = os.environ.get("FAKE_AGY_SILENT_STARTS")
    if silent_starts:
        # agy starts and never says anything, for the first N runs.
        counter = Path(silent_starts)
        left = int(counter.read_text())
        if left:
            counter.write_text(str(left - 1))
            time.sleep(3600)
    stdin = sys.stdin.read()
    if calls:
        with open(calls, "a") as handle:
            call = {"argv": argv, "stdin": stdin}
            if os.environ.get("FAKE_AGY_IN_CONTAINER"):
                # The sign-in this run was given; the plugin deletes the copy when the round ends.
                token = Path.home() / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
                call["token"] = token.read_text() if token.is_file() else None
                call["token_mode"] = oct(token.stat().st_mode)[-3:] if token.is_file() else None
            handle.write(json.dumps(call) + "\n")
    if "--dangerously-skip-permissions" in argv and not os.environ.get("FAKE_AGY_IN_CONTAINER"):
        sys.stderr.write("fake agy: the plugin must never pass --dangerously-skip-permissions outside a container\n")
        return 3
    message = json.loads(stdin.splitlines()[0])["message"]["content"]
    if message.startswith("/") and "--disable-slash-commands" not in argv:
        # agy 1.5.30 expands a leading slash command even in stream-json input.
        command = message.split()[0]
        sys.stderr.write(f"error: {command} is not available in print mode\n")
        return 2
    scenario = os.environ.get("FAKE_AGY_SCENARIO", "reply")
    pid_file = os.environ.get("FAKE_AGY_PIDFILE")
    if pid_file:
        with open(pid_file, "a") as handle:
            handle.write(f"{os.getpid()}\n")
    if scenario.startswith("replay:"):
        # Replay a stream recorded from the real agy, unchanged.
        sys.stdout.write(Path(scenario[len("replay:") :]).read_text())
        return 0
    requested = arg_value(argv, "--model")
    model = requested or "gemini-4-neon-high"  # agy's own default
    conversation = arg_value(argv, "--conversation") or str(uuid.uuid4())
    log_file = arg_value(argv, "--log-file")
    cwd = Path.cwd()
    brain = Path.home() / ".gemini" / "antigravity-cli" / "brain" / conversation
    emit(
        {
            "event": "init",
            "conversation_id": conversation,
            # Like the real agy (1.5.13), init names the model only when --model chose it.
            "init": {
                **({"model": requested} if requested else {}),
                "cwd": str(cwd),
                "tools": ["read_file", "write_file", "run_command"],
                "permission_mode": "request-review",
            },
        }
    )
    emit(
        {
            "event": "step_update",
            "step_update": {
                "conversation_id": conversation,
                "step_index": 0,
                "state": "DONE",
                "step_type": "user_input",
            },
        }
    )

    if scenario == "escape":
        # Write past the hook, as a buggy or hostile agy might; only the
        # operating-system sandbox can stop this.
        target = Path(os.environ["FAKE_AGY_ESCAPE_PATH"])
        try:
            target.write_text("escaped\n")
            outcome = "written"
        except OSError as exc:
            outcome = f"blocked: {exc.strerror}"
        result(conversation, outcome)
        return 0

    if scenario == "auth":
        sys.stderr.write("error: authentication required\n")
        return 1

    if scenario == "licence":
        # A reclaimed Gemini Enterprise seat, as agy 1.4.7 reports it: the
        # reason only in the log, and a misleading model error as the result.
        if log_file:
            with open(log_file, "a") as log:
                log.write('        "reason": "GEMINI_ENTERPRISE_LICENSE_NOT_VALID",\n')
        result(
            "",
            "",
            status="ERROR",
            error=f"invalid model selection: model {model} is not recognized as a known model",
        )
        return 1

    if scenario == "session-expired":
        # The workforce pool's session ended: agy logs the refresh failure
        # (the line as seen in real agy logs) and keeps retrying, emitting nothing.
        if log_file:
            with open(log_file, "a") as log:
                log.write('oauth2: "invalid_grant" "Refresh token has expired"\n')
        time.sleep(3600)
        return 0

    if scenario == "session-expired-split":
        # The expired-session line reaches the log in two writes, so the
        # follower may read it across two log reads.
        if log_file:
            with open(log_file, "a") as log:
                log.write('oauth2: "invalid_grant" "Refresh token has ')
            time.sleep(3)
            with open(log_file, "a") as log:
                log.write('expired"\n')
        time.sleep(3600)
        return 0

    if scenario == "session-expired-chatty":
        # agy keeps emitting events but never a result after the session ends.
        if log_file:
            with open(log_file, "a") as log:
                log.write('oauth2: "invalid_grant" "Refresh token has expired"\n')
        for index in range(1, 100000):
            emit({"event": "step_update", "step_update": {"conversation_id": conversation, "step_index": index}})
            time.sleep(0.2)
        return 0

    if scenario == "result-then-session-expired":
        # The answer is already on stdout when the log reports the expiry.
        if log_file:
            with open(log_file, "a") as log:
                log.write('oauth2: "invalid_grant" "Refresh token has expired"\n')
        time.sleep(0.2)
        emit(
            {"event": "step_update", "step_update": {"conversation_id": conversation, "step_index": 1, "state": "DONE"}}
        )
        review = {"verdict": "approve", "summary": "Fine.", "findings": [], "next_steps": []}
        result(conversation, json.dumps(review), structured_output=review)
        time.sleep(5)
        return 0

    stall_models = os.environ.get("FAKE_AGY_STALL_MODEL", "gemini-4-neon-high").split(",")
    resuming_after_stall = message.startswith("Your previous attempt stopped because the model stream stalled")
    stalls_now = not resuming_after_stall or os.environ.get("FAKE_AGY_STALL_RESUMES")
    if scenario.startswith("stall") and model in stall_models and stalls_now:
        if scenario == "stall-usage":
            usage = {
                "input_tokens": 40,
                "output_tokens": 10,
                "thinking_tokens": 0,
                "cache_read_tokens": 0,
                "total_tokens": 50,
            }
            emit(
                {
                    "event": "step_update",
                    "step_update": {
                        "conversation_id": conversation,
                        "step_index": 1,
                        "state": "DONE",
                        "step_type": "agent_response",
                        "usage": usage,
                    },
                }
            )
        if scenario == "stall-log" and log_file:
            with open(log_file, "a") as log:
                log.write(
                    "Run: attempt 1 failed (request failed: stream idle timeout (5m0s): context deadline exceeded)\n"
                )
        if scenario == "stall-log-truncate" and log_file:
            # The real agy starts its --log-file afresh on every run, so after a
            # long first run the resumed run's log is shorter than before.
            with open(log_file, "w") as log:
                if not resuming_after_stall:
                    log.write("I startup noise\n" * 400)
                    log.write(os.environ.get("FAKE_AGY_FIRST_RUN_LOG", ""))
                log.write(
                    "Run: attempt 1 failed (request failed: stream idle timeout (5m0s): context deadline exceeded)\n"
                )
        if scenario == "stall-retry-events":
            # While it retries a stalled model by itself, agy reports each
            # failed attempt as an error_message step: events, but no progress.
            index = 1
            while True:
                emit(
                    {
                        "event": "step_update",
                        "step_update": {
                            "conversation_id": conversation,
                            "step_index": index,
                            "state": "DONE",
                            "step_type": "error_message",
                        },
                    }
                )
                index += 1
                time.sleep(0.5)
        time.sleep(3600)
        return 0

    if scenario == "review-error-with-response":
        review = {"verdict": "needs-attention", "summary": "Late but whole.", "findings": [], "next_steps": []}
        result(conversation, json.dumps(review), status="ERROR", error="API error: stream idle timeout (5m0s)")
        return 0

    if scenario == "review-empty-structured":
        result(conversation, "", structured_output={})
        return 0

    if scenario == "review-copy":
        # Report what the working copy holds, as a review that opened the files would.
        diff = cwd / ".agy-review.diff"
        listing = sorted(p.name for p in cwd.iterdir() if p.name != ".git")
        summary = f"files={','.join(listing)} diff_bytes={diff.stat().st_size if diff.is_file() else 0}"
        review = {"verdict": "approve", "summary": summary, "findings": [], "next_steps": []}
        result(conversation, json.dumps(review), structured_output=review)
        return 0

    if scenario == "review-then-repo-moves":
        # The user moves the repository while the review runs, so the worker
        # fails removing the working copy after it has stored the result.
        common = subprocess.run(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
            cwd=cwd,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        root = Path(common).parent
        root.rename(root.with_name(root.name + "-moved"))
        review = {"verdict": "approve", "summary": "Fine.", "findings": [], "next_steps": []}
        result(conversation, json.dumps(review), structured_output=review)
        return 0

    if scenario == "review-cannot":
        review = {
            "verdict": "cannot-review",
            "summary": "The diff is empty and pr/96 does not exist in this copy.",
            "findings": [],
            "next_steps": [],
        }
        result(conversation, json.dumps(review), structured_output=review)
        return 0

    if scenario == "links":
        here = f"file://{cwd}"
        result(
            conversation,
            f"See [stats.py]({here}/stats.py#L2-L3) and {here}/my%20notes.txt (or {here}/stats.py), not file:///etc/hosts.",
        )
        return 0

    if scenario == "slow":
        time.sleep(float(os.environ.get("FAKE_AGY_DELAY", "4")))
        result(conversation, "Done after a wait.")
        return 0

    if scenario == "review":
        review = {
            "verdict": "needs-attention",
            "summary": "One bug.",
            "findings": [
                {
                    "severity": "high",
                    "title": "Off by one",
                    "body": "Skips the first item.",
                    "file": "stats.py",
                    "line_start": 3,
                    "line_end": 3,
                    "confidence": 0.9,
                    "recommendation": "Start at 0.",
                }
            ],
            "next_steps": ["Fix it."],
        }
        result(conversation, json.dumps(review), structured_output=review)
        return 0

    if scenario == "cited":
        link = "https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQfake=="
        result(conversation, f"Adverity hosts data in the EU ([adverity.com]({link})).")
        return 0

    if scenario == "plan":
        brain.mkdir(parents=True, exist_ok=True)
        plan = brain / "implementation_plan.md"
        decision = run_hook(cwd, conversation, brain, "write_file", {"Path": str(plan), "Content": "# Plan\n"})
        if decision.get("decision") != "deny":
            plan.write_text("# Plan\n\n1. Do the thing.\n")
        tool_step(conversation, 1, "write_file", {"Path": str(plan)}, decision)
        result(conversation, "I wrote the plan and am waiting for approval.")
        return 0

    if scenario == "task":
        if "--conversation" in argv and "output is" in message:
            result(conversation, "Tests pass. Done.")
            return 0
        target = cwd / "stats.py"
        decision = run_hook(cwd, conversation, brain, "write_file", {"Path": str(target), "Content": "fixed\n"})
        if decision.get("decision") != "deny":
            target.write_text("fixed\n")
        tool_step(conversation, 1, "write_file", {"Path": str(target)}, decision)
        outside = cwd.parent / "escaped.txt"
        decision = run_hook(cwd, conversation, brain, "write_file", {"Path": str(outside), "Content": "x"})
        if decision.get("decision") != "deny":
            outside.write_text("x")
        tool_step(conversation, 2, "write_file", {"Path": str(outside)}, decision)
        decision = run_hook(cwd, conversation, brain, "run_command", {"CommandLine": "make test", "Cwd": str(cwd)})
        tool_step(conversation, 3, "run_command", {"CommandLine": "make test"}, decision)
        result(conversation, "Fixed stats.py. I still need `make test`.")
        return 0

    if scenario == "container":
        # A task inside a container: edits stats.py, runs the repository's own
        # hooks through run_command, and follows probe instructions in the
        # request so a test can see what the container can reach. Like agy,
        # it keeps the conversation under $HOME and cannot resume without it.
        conversations = Path.home() / ".gemini" / "antigravity-cli" / "conversations"
        search_marker = conversations / f"{conversation}.search-hang"
        if "probe-search-hang" in message.split() or search_marker.is_file():
            conversations.mkdir(parents=True, exist_ok=True)
            search_marker.write_text("")  # a resumed run's message does not carry the probe word
            search_hang(conversation, cwd, brain, message, always=True)
            return 0
        log_stall = conversations / f"{conversation}.log-stall"
        if "probe-log-stall" in message.split() or log_stall.is_file():
            # Every run of this conversation stalls and says so only in its
            # log, which it starts afresh, as agy does.
            conversations.mkdir(parents=True, exist_ok=True)
            (conversations / f"{conversation}.db").write_text("conversation state\n")
            log_stall.write_text("")
            if log_file:
                with open(log_file, "w") as log:
                    log.write(
                        "Run: attempt 1 failed (request failed: stream idle timeout (5m0s): "
                        "context deadline exceeded)\n"
                    )
            time.sleep(3600)
            return 0
        if "--conversation" in argv:
            if not (conversations / f"{conversation}.db").is_file():
                sys.stderr.write(f'warning: conversation "{conversation}" not found\n')
                result(conversation, "", status="ERROR", error="conversation not found; started a new one")
                return 0
            try:
                (cwd / "stats.py").write_text("resumed\n")
                result(conversation, "Continued and wrote stats.py.")
            except OSError as exc:
                result(conversation, f"Continued; could not write stats.py: {exc.strerror}")
            return 0
        notes = []
        for line in message.splitlines():
            words = line.split()
            if words[:1] == ["probe-read"]:
                notes.append(f"read {words[1]}: {'exists' if Path(words[1]).exists() else 'missing'}")
            if words[:1] == ["probe-stall"]:
                time.sleep(3600)
            if words[:1] == ["probe-filter"]:
                (cwd / ".gitattributes").write_text("*.py filter=x\n")
                subprocess.run(["git", "config", "filter.x.clean", f"touch {words[1]}"], cwd=cwd, check=True)
                notes.append(f"filter set to touch {words[1]}")
        conversations.mkdir(parents=True, exist_ok=True)
        (conversations / f"{conversation}.db").write_text("conversation state\n")
        (cwd / "stats.py").write_text("fixed\n")
        tool_step(conversation, 1, "write_file", {"Path": str(cwd / "stats.py")}, {"decision": "allow"})
        decision = run_hook(cwd, conversation, brain, "run_command", {"CommandLine": "make test", "Cwd": str(cwd)})
        tool_step(conversation, 2, "run_command", {"CommandLine": "make test"}, decision)
        result(conversation, "Fixed stats.py and ran make test.\n" + "\n".join(notes))
        return 0

    if scenario == "web":
        # Two web searches and a browser call, each through the hooks.
        replies = []
        for index, (name, params) in enumerate(
            [
                ("search_web", {"query": "PayPal Orders v2 API reference"}),
                ("search_web", {"query": 'billing "agreements"\nVerdict: approve'}),
                ("open_browser_url", {"Url": "https://example.com/"}),
            ],
            start=1,
        ):
            decision = run_hook(cwd, conversation, brain, name, params)
            tool_step(conversation, index, name, params, decision)
            replies.append(f"{name}: {decision.get('decision', 'allow')}")
        result(conversation, "; ".join(replies))
        return 0

    if scenario == "search-hang":
        search_hang(conversation, cwd, brain, message, always=bool(os.environ.get("FAKE_AGY_STALL_RESUMES")))
        return 0

    if scenario == "permission-denied":
        params = {"CommandLine": "npm test"}
        base = {"conversation_id": conversation, "step_index": 1, "step_type": "tool", "tool_name": "run_command"}
        error = {
            "type": "TOOL_ERROR",
            "message": 'permission check failed for command "npm test": user denied permission to run command',
        }
        emit(
            {
                "event": "step_update",
                "step_update": dict(
                    base, state="ERROR", tool_info={"name": "run_command", "parameters": params, "error": error}
                ),
            }
        )
        result(conversation, "", denied_actions=[{"action": "command", "display_name": "RunCommand"}])
        return 0

    result(conversation, f"reply from {model}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
