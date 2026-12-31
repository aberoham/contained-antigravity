# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/). Each pull request that changes the shipped plugin bumps the version in `plugins/agy/.codex-plugin/plugin.json` and adds its entries under a heading for that version and its merge date (see `AGENTS.md`).

## 0.9.2 (2026-12-31)

### Fixed

- Stopped jobs from hanging before agy read its prompt. The worker wrote the whole prompt to a pipe before it read any of agy's output, while agy wrote its first event before it read any input. When macOS runs short of pipe memory a new pipe holds only 512 bytes, so each side waited for the other, and neither the stall timer nor the time limit covered that wait. agy now reads its prompt from an unnamed temporary file.
- A job whose agy sends no event within 90 seconds (180 in a container) is started once more with the same message, then fails with the new class `no-start` (exit 18).
- Output from agy that is not an event no longer counts as progress, so it cannot keep a hung job alive past the stall timer and the time limit.
- A job cancelled while it was about to resume after a stall no longer starts agy again. A container started at the moment of a cancel is recorded on the job, so cleanup can remove it.

### Added

- A failed job has a `Fault:` line that says whether the fault is on Google's side, on this machine or not determined.
- A result that Google's model slowed down says how long the round waited for it, and `/agy:status <job>` says what a running job is waiting for.
- A cancelled job's result says it was cancelled, and labels an earlier round's result as such. It used to say `No result yet.` or show the earlier result unmarked.

## 0.9.1 (2026-12-29)

### Fixed

- Disabled agy's own auto-update check inside job containers (`AGY_CLI_DISABLE_AUTO_UPDATE=true`). Container jobs already refresh the image's agy layer from the host, and `/opt/agy/bin/agy` inside the container is owned by root.
- Locked appends to `hook.ndjson` and `queued.ndjson` in `agy_hook.py` with `fcntl.flock` so parallel `PreToolUse` hook processes (up to 16 per turn from agy 1.6.2) cannot interleave writes.

## 0.9.0 (2026-12-28)

### Security

These come from a security review of the plugin.

- **Host mode: a job can no longer plant a nested repository.** The tool policy protected only the top-level `.git`, so a writable task could write `sub/.git/config` (or a `sub/.git` file naming a directory elsewhere). In a repository with a submodule, git runs `git status` inside the submodule's directory during `git add` and `git status`, under that directory's own configuration: a clean filter there ran on the host, outside `sandbox-exec`, when the plugin exported the job's changes, and `core.fsmonitor` ran when anyone ran a plain git command in the working copy. The policy now refuses any path with a `.git` component at any depth, and the host export leaves submodule directories out.
- **Slash commands pre-approve only the companion.** `review`, `adversarial-review`, `plan`, `result`, `apply`, `status`, `cancel` and `setup` listed `Bash(python3:*)`, and some `Bash(git:*)`, which let any `python3` or `git` command run without a permission prompt in a turn that shows agy's reply, including a queued `python3 -m pytest` over files agy edited. They now list the companion script alone and the exact git forms their own steps use. A test fails a broader rule.
- **Host mode: one spelling per argument name.** agy is a Go program, and Go's JSON decoder matches names without regard to case. A tool call that carried a second spelling of a name the policy reads (`commandline` beside `CommandLine`, `target_file`) is refused, and a write that names paths under more than one key has every one of them checked. Not confirmed against a live agy; the policy no longer depends on how agy decodes its arguments.
- **Container mode: the host reads the file list from the patch.** The export container runs git under configuration agy can write, so the summary it left beside the patch could describe a different patch. The host now takes only the patch, as a plain file and never through a link, and reads the changed files from its bytes with `git apply --numstat`. The export no longer writes `changes.json`.
- **Breaking:** `/agy:apply` refuses a patch that touches files tools load or run by themselves (`.claude/`, `.mcp.json`, `CLAUDE.md`, `AGENTS.md`, `.envrc`, `.gitattributes`, `.vscode/`, CI workflows and similar) unless `--allow-control-files` is passed. `--check` and a job's result list the patch's files and name the ones held back. `--force` does not cover them.
- A container job's copy of the sign-in is deleted when each round ends, where it used to stay until the job was cleaned up (up to seven idle days).
- The state directory and each repository's directory in it are created `0700` and closed if they were open, and a state directory that belongs to another user is refused. The fallback location in the system temporary directory is shared on Linux.
- Job containers run with `--cap-drop=ALL`, `--security-opt=no-new-privileges` and `--pids-limit=8192`.
- Removing a job's files no longer changes the mode of a symlink's target, and a queued command that holds a line break is shown quoted on one line.
- The container's Debian base image is pinned by digest; Dependabot proposes updates.

## 0.8.2 (2026-12-28)

### Fixed

- Stopped a hung web search from holding a job for 30 minutes. agy puts no time limit on `search_web`, and the runner gave it the 30-minute limit meant for long commands. A search now gets 180 seconds from its own start, even while other tools report progress; other tools keep the 30-minute limit.
- After a hung search, agy is told which queries did not finish, which other tools were stopped with them, and to continue without the results. After a second one in a round, web search is turned off for the rest of that round, and the result says so. Hung searches no longer use up the two resumes kept for other stalls.
- `/agy:status <job>`, and the message a waiting command prints when the job is still running, show the tool agy is running and for how long. A stall's reason names the tool.
- A container job's next round rewrites its policy file in place. Under Colima, a container started within a second of the file's replacement could find no policy, and the hook then refused every tool.

## 0.8.1 (2026-12-21)

### Fixed

- Parsed unversioned Gemini display names in agy's `settings.json` (such as `"Gemini Neon (Medium)"`, `"Gemini Carbon (High)"`, `"Gemini Argon (Medium)"` and `"Gemini Helium (High)"`, plus `(Extra)` alongside `(Extra High)`), so bare-level overrides (`--model low`), `/agy:setup`, and the retired-Argon check keep working after agy dropped `4` from Gemini 4 display names.
- Resolved `--model helium` and `--model helium-<level>` shorthand to `gemini-helium-<level>` (defaulting to `high`) instead of `gemini-4-helium-medium`.

## 0.8.0 (2026-12-13)

### Changed

- Container jobs keep agy in the image up to date. When a job starts or resumes in a container and the image's agy is older than the host's (or the plugin's minimum), the companion rebuilds only the image's agy layer from Google's latest release, which takes about 15 seconds and at most a minute, then runs the job. The base image must have been built for the same user. A failed update leaves the image in place, the job runs on it if it still meets the minimum, and the next job tries again. When Google's latest Linux release is still older than the host's agy, or the update ran out of time, jobs wait an hour before trying again unless the host's agy changes. Each update removes the image and build cache the previous agy layer left. `/agy:setup` shows the image's agy version and never builds, and a foreground job's `--wait-seconds` now counts from the moment the command starts, so an update does not extend it.
- **Breaking:** `containers/build.sh` now builds a base image without agy, tagged as the image name with `-base` appended to the tag (`agy-sandbox:experiment-base`), then adds the agy layer the plugin defines. Images built by earlier versions have no base image, so they cannot be updated automatically until you run `containers/build.sh` once; until then jobs print a note and run on the existing image.

### Security

- The container image copies uv from Astral's uv image pinned by digest (uv 0.13.13), so Docker verifies it, in place of running uv's install script unverified. Dependabot proposes updates to the pin.

## 0.7.1 (2026-12-13)

### Fixed

- Passed `--disable-slash-commands` to agy on every run. agy expands a leading slash command even in the stream-json input the plugin sends, so a `task --resume-last` follow-up such as "/clear the cache, then rerun" failed before reaching the model; it now arrives as text. It also stops a skill name at the start of a message from expanding into one of agy's skills.

### Tests

- Added a check on containment wording: any sentence in the READMEs, `AGENTS.md` or the plugin's Markdown that mentions agy's `--sandbox` flag, "sandboxed", the container and the network, or host read-only jobs and the operating system must be in `tests/fixtures/approved-containment-wording.txt`, so a new or edited claim fails until someone checks it against the code. The idea comes from yuting0624/antigravity-for-claude-code.
- CI now runs on pull requests that change only a README, because the check reads them.

## 0.7.0 (2026-12-13)

### Changed

- **Breaking:** Refused Gemini 4 Argon. Google deprecated it and from 15 December 2026 runs requests for it on Gemini 4 Carbon at Carbon's prices, so `--model argon`, any `gemini-4-argon` ID, an agy default set to Argon, and resuming a job that ran on Argon now exit 2 and name Neon and Carbon instead. Pass `--model neon` (or `--model carbon`) to resume such a job.
- `/agy:setup` reports an agy default model of Argon as a problem.
- Changed sign-in instructions in `/agy:setup`, the container sign-in check, the result-handling skill and the docs to `agy login`.
- Corrected the reason the agent instructions give for never choosing `--model xhigh`: Neon XHigh now works on agy 1.5.30, but it makes turns slower and costlier, and Hydrogen still has no XHigh on Gemini Enterprise.

### Documentation

- Removed Argon from the README's model guide, and stopped calling Hydrogen Google's default model.

## 0.6.0 (2026-12-13)

### Changed

- **Breaking:** Raised the minimum agy version from 1.5.26 to 1.5.28, for host jobs and the container image, so jobs require agy 1.5.27's PreToolUse deny fix and atomic OAuth token writes and agy 1.5.28's `NON_RETRYABLE_QUOTA_EXCEEDED` fast-fail and `agy login`/`agy logout` subcommands. Update agy, then rebuild the image with `containers/build.sh`.
- Updated sign-in and reclaimed-licence failure advice to suggest `agy login` and `agy logout`.

### Security

- Blocked `run_workflow`, `swarm` and `schedule` in container job PreToolUse hooks so container jobs cannot spawn subagent workflows or swarm workers outside the single-agent job contract.
- Protected and stripped singular `.agent/` alongside `.agents/` in host worktree hook installation, `--head <ref>` container copies, host write-policy checks and patch export excludes, matching agy 1.5.21's manifest discovery. A symlinked `.agent` is unlinked in the job's working copy without following it; a symlinked `.agents` still stops the job.
- Protected `~/.gemini` (including `~/.gemini/config`) in container `--read-dir` overlap checks so shared agy configuration and local Model Context Protocol (MCP) credentials cannot be mounted into a job. Resuming a container job checks its recorded read directories against these paths again; a recorded directory that no longer exists is dropped with a note instead of blocking the resume.

### Fixed

- Added `edit_file` to `WRITE_TOOLS` and `update_steps` to `PATHLESS_TOOLS` so host-mode writable tasks can use agy's `edit_file` tool (and plan read-back tracks it) and host jobs allow `update_steps`.
- Classified agy's fast-fail prepaid balance, AI credits balance and 5-hour usage limit messages as `quota` failures (exit 10). An exhausted balance tells the user to have funds or credits added rather than to wait.
- Parsed `Gemini ... (Extra High)` display names in `settings.json` to `-xhigh` model IDs.

## 0.5.0 (2026-12-11)

### Changed

- **Breaking:** Raised the minimum agy version from 1.5.10 to 1.5.26, for host jobs and the container image. Update agy, then rebuild the image with `containers/build.sh`.
- Lowered the default silent-stream stall timer (`DEFAULT_STALL_SECONDS`) from 630 s to 330 s and updated the stall documentation to match agy 1.5.26 restoring its stream idle timeout from 10 minutes back to 5 minutes.

### Fixed

- Classified `NON_RETRYABLE_QUOTA_EXCEEDED` (which agy 1.5.28 fails fast on instead of retrying) as a `quota` failure (exit 10).

## 0.4.1 (2026-12-07)

### Security

- Container jobs run the plugin's PreToolUse hook again. In an image built with agy 1.5.24, agy did not run the hook from `~/.gemini/antigravity-cli/hooks.json`, so the hook screened no tool calls: a container job without `--web` could search the web, and the browser, Model Context Protocol (MCP) and subagent tools went unchecked. The container now also mounts the read-only hook at `~/.gemini/config/hooks.json`, where that agy runs it. Rebuilding the image is not needed ([PR #49](https://github.com/aberoham/contained-antigravity/pull/49)).
- Seeding a container job's home replaces each file it writes instead of truncating it, so a named pipe or hard link a round left there can neither block the next round nor change a file outside the home. The README now says that a shell command in a container job can move the directories that hold the hook or start a second agy without it ([PR #49](https://github.com/aberoham/contained-antigravity/pull/49)).

## 0.4.0 (2026-12-07)

### Added

- The README has a setup prompt that Claude Code or Codex follows to check agy, install the plugin, build the container image and run the setup check ([PR #48](https://github.com/aberoham/contained-antigravity/pull/48)).

### Changed

- The container image's label is now `contained-antigravity.image`; `containers/build.sh` also removes untagged images left under the old `agy-cc.image` label, so the next build cleans up after the rename ([PR #48](https://github.com/aberoham/contained-antigravity/pull/48)).
- The Codex manifest version is bumped in every pull request that changes the plugin, because Codex installs from a local marketplace refresh only when it changes; a CI job enforces the bump and a matching changelog heading, and release tags are no longer made ([PR #48](https://github.com/aberoham/contained-antigravity/pull/48)).
- Development tools are pinned once, in `pyproject.toml`'s dev group and the committed `uv.lock`, which CI, prek and Dependabot all use; prek hooks run ruff, ty, zizmor and the structure tests on each commit ([PR #48](https://github.com/aberoham/contained-antigravity/pull/48)).

### Security

- The plugin's PreToolUse hook denies a tool call whenever it cannot reach a decision, because agy 1.5.25 lets a call through when its hook exits non-zero, prints invalid JSON, cannot start or times out. Import errors, input that is not valid JSON and policy stalls past 20 seconds print a deny with exit 0, a shell fallback prints a deny when Python or the hook script cannot start, and the `web` and `writable` policy flags take effect only when they are JSON `true` ([PR #46](https://github.com/aberoham/contained-antigravity/pull/46)).
- The README's Gotchas list two known cases where agy still allows a call: text printed while Python starts, and a Python start-up slow enough that agy's 30-second limit runs out before the hook's 20-second timer ([PR #47](https://github.com/aberoham/contained-antigravity/pull/47)).

## 0.3.0 (Codex preview)

### Added

- Codex can plan work, delegate rescue tasks, draft prose, continue a task with a new request (`task --resume-job`), apply a job's patch and resume a job waiting for approval, selecting jobs by full ID from any thread ([PR #41](https://github.com/aberoham/contained-antigravity/pull/41)).
- `--web` lets review, adversarial-review, plan and task jobs use agy's `search_web` tool; web search is off by default, a follow-up or approval resume with `--web` turns it on for the rest of the job, and each result lists the round's search queries ([PR #42](https://github.com/aberoham/contained-antigravity/pull/42)).
- A writable job that stops for approval with recorded changes names the `apply` command, because its edits can be applied without another round ([PR #43](https://github.com/aberoham/contained-antigravity/pull/43)).

### Changed

- The agy 1.5.10 minimum is enforced when building the container image and checked for each new or resumed job; setup checks the version used by the default isolation mode, and automatic isolation falls back to the host when the image is older or cannot be checked ([PR #38](https://github.com/aberoham/contained-antigravity/pull/38)).
- The README documents `/agy:agy-writing`, `/agy:setup`, `--read-dir`, review instructions, which client each command belongs to, and how `containers/build.sh` finds root certificates on networks that intercept TLS; the Codex review skill passes `--read-dir` once per directory ([PR #39](https://github.com/aberoham/contained-antigravity/pull/39)).
- The `agy-rescue` agent and `gemini-prompting` skill tell callers to apply agy's edits, run checks themselves in host isolation, and not ask agy to save output outside its working copy ([PR #43](https://github.com/aberoham/contained-antigravity/pull/43)).

### Security

- Container jobs run the plugin's PreToolUse hook. It refuses the browser, Model Context Protocol (MCP), subagent and URL-reading tools, and allows web search only with `--web`. Previously, container jobs had no plugin hook to refuse these calls ([PR #42](https://github.com/aberoham/contained-antigravity/pull/42)).

### Fixed

- Reviews using `--head` cite the resolved commit, so a ref that moves afterwards no longer points readers at a different commit ([PR #38](https://github.com/aberoham/contained-antigravity/pull/38)).
- `--raw` parsing no longer merges arguments around paired prose apostrophes ([PR #38](https://github.com/aberoham/contained-antigravity/pull/38)).

## 0.2.0 (Codex preview)

### Changed

- **Breaking:** Renamed the bundled plugin install ID from `agy@agy-cc` to `agy@contained-antigravity` (the plugin name remains `agy`). See the [migration guide](README.md#migrating-from-agy-cc) to upgrade an existing installation.

## 0.1.0 (Codex preview)

### Added

- Initial Codex preview supporting read-only reviews and adversarial reviews, with a separate Codex job store and full review IDs for follow-up commands.

### Security

- Container `--read-dir` checks refuse directories that overlap either client's job state, because per-job homes can contain copies of sign-in material. Claude Code jobs refuse the Codex job-state root. Codex jobs refuse Claude Code's plugin data (the default location, `CLAUDE_PLUGIN_DATA` and `CLAUDE_CONFIG_DIR`), an inherited state directory and the fallback state directory ([PR #36](https://github.com/aberoham/contained-antigravity/pull/36)).

### Fixed

- Missing `agy` errors point Codex users to `agy_codex.py setup` ([PR #36](https://github.com/aberoham/contained-antigravity/pull/36)).
- A Codex review that stops for approval reports the queued commands, or says that none were recorded, and removes its git worktree, because Codex cannot resume it ([PR #36](https://github.com/aberoham/contained-antigravity/pull/36)).
- `agy_codex.py` imports its modules under `python3 -P` and `PYTHONSAFEPATH` ([PR #36](https://github.com/aberoham/contained-antigravity/pull/36)).
