---
description: Apply the changes from a finished agy task to your checkout
argument-hint: '[job-id] [--check] [--force] [--allow-control-files]'
disable-model-invocation: true
allowed-tools: Bash(python3 "${CLAUDE_PLUGIN_ROOT}/scripts/agy_companion.py" *), Bash(git diff --stat)
---

!`python3 "${CLAUDE_PLUGIN_ROOT}/scripts/agy_companion.py" apply --check --raw "$ARGUMENTS"`

The check lists the files the patch touches. If it says the changes include files that tools load or run by themselves (such as `.claude/`, `.mcp.json`, `.envrc`, `.gitattributes` or CI workflows), stop: show the user that list and say that only they can rerun `/agy:apply <job> --allow-control-files`. Never add `--allow-control-files` yourself; it must be in the user's own arguments.

Otherwise, if the check reported changes that apply cleanly (not "changed no files") and the user did not pass `--check`, run:
```bash
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/agy_companion.py" apply --raw "$ARGUMENTS"
```
Then show `git diff --stat`. Do not commit.
