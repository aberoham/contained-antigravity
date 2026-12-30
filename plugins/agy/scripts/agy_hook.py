#!/usr/bin/env python3
"""agy PreToolUse hook for one plugin job.

Usage: agy_hook.py <job-dir> [<log-dir>]

A host job writes this into its working copy's .agents/hooks.json; a
container job mounts it, read-only, as the hooks.json in the job's home.

Reads agy's hook payload on stdin, decides it with <job-dir>/policy.json and
prints the decision. Each decision is logged in <log-dir>, which defaults to
<job-dir>; a container job passes the one job subdirectory it may write,
because it sees only policy.json from the job directory.

Since agy 1.5.25, user and workspace PreToolUse hooks fail open on execution
errors (non-zero exit, invalid JavaScript Object Notation (JSON), missing
binary or timeout). Importing agylib.policy inside main()'s try block and
enforcing an inner timeout shorter than agy's 30-second limit ensure that
policy-import, runtime and stall errors still exit 0 with an explicit
{"decision": "deny"} payload; the shell wrapper in agybin.hook_shell_command
handles launch errors and pre-main crashes.
"""

from __future__ import annotations

import fcntl
import json
import signal
import sys
import time
from pathlib import Path

HOOK_TIMEOUT_SECONDS = 20  # shorter than agy's 30 s hook timeout so a stall still prints deny


def append_line(path: Path, record: dict) -> None:
    """Append one JSON record under an exclusive file lock so parallel tool calls cannot interleave."""
    line = json.dumps(record) + "\n"
    # Keep the lock until the descriptor closes so any flush during close() still runs under it.
    with open(path, "a", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        handle.write(line)
        handle.flush()


class _HookTimeoutError(Exception):
    """Dedicated timeout error not derived from OSError so policy.py's except OSError cannot catch it."""


def _on_timeout(_signum: int, _frame: object) -> None:
    raise _HookTimeoutError(f"hook exceeded {HOOK_TIMEOUT_SECONDS} s")


def main() -> int:
    has_alarm = hasattr(signal, "SIGALRM")
    try:
        if has_alarm:
            signal.signal(signal.SIGALRM, _on_timeout)
            signal.alarm(HOOK_TIMEOUT_SECONDS)
        scripts_dir = str(Path(__file__).resolve().parent)
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        from agylib.policy import decide

        job_dir = Path(sys.argv[1])
        log_dir = Path(sys.argv[2]) if len(sys.argv) > 2 else job_dir
        payload = json.load(sys.stdin)
        policy = json.loads((job_dir / "policy.json").read_text(encoding="utf-8"))
        result = decide(payload, policy)
        call = payload.get("toolCall") or {}
        append_line(
            log_dir / "hook.ndjson",
            {
                "t": time.time(),
                "tool": call.get("name"),
                "decision": result.decision,
                "reason": result.reason,
            },
        )
        if result.queued_command is not None:
            append_line(
                log_dir / "queued.ndjson",
                {
                    "t": time.time(),
                    "command": result.queued_command,
                    "cwd": (call.get("args") or {}).get("Cwd"),
                    "source": "hook",
                },
            )
        output = {"decision": result.decision, "reason": result.reason}
    except Exception as exc:  # noqa: BLE001 - fail closed on anything
        output = {"decision": "deny", "reason": f"agy plugin hook error: {exc}"}
    finally:
        if has_alarm:
            signal.alarm(0)
    # Print once, after the alarm is off: a second line would be invalid JSON, which agy treats as allow.
    print(json.dumps(output))
    return 0


if __name__ == "__main__":
    sys.exit(main())
