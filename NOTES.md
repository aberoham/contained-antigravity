# agy behaviour notes and open questions

Working notes for the plugin design. Each fact below was observed on Abe's Mac
on 24 October 2026 with agy 1.4.7, unless marked otherwise.

## Observed

- `/usr/local/bin/agy` is a Jamf-installed Bash wrapper around
  `~/.local/share/agy/agy`. If the OAuth token file is missing, it puts the
  organisation's workforce sign-in provider string on the clipboard and prints a hint.
- `agy models` tells a working sign-in from a broken one without sending a
  prompt (observed 29 October 2026, agy 1.4.7, in the container). A valid
  token lists the models after `Fetching available models...`, in about two
  seconds. A missing token, or one whose access and refresh tokens are
  corrupted, gets `Error: Please sign in to view available models.` Either way
  agy exits 0. The list comes from a server request: with a reclaimed licence
  that request returns `403 PERMISSION_DENIED`
  (`GEMINI_ENTERPRISE_LICENSE_NOT_VALID`, see
  `plugins/agy/docs/gemini-enterprise.md`). `containers/signin.sh` uses it as
  the post-sign-in check, through the same `judge_models_listing` rule as
  `/agy:setup`, which accepts any list of models.
- The token file records how agy signed in, beside the credential:
  `auth_method`, `user_tier` (`gcp-ge-plus-tier` here), `project_id`,
  `region` and `wif_provider` (observed 29 October 2026, agy 1.4.7).
  `containers/signin.sh` prints all but `wif_provider`. When it knows the
  expected workforce provider, it fails if `wif_provider` differs and names
  both.
- `-p` takes the next argument as the prompt, so `-p --model x` fails. agy
  says so: `-p took "--input-format" as its prompt`.
- Prompts can be sent on stdin without shell quoting:
  `--input-format stream-json --output-format stream-json --print=` with one
  NDJSON line per turn, shaped
  `{"event":"user","message":{"role":"user","content":"..."}}`.
  Other event names (`user_message`, `user_input`, `message`, `prompt`) are
  ignored with `warning: ignoring unsupported stream input message event`.
  A line with no `event` field fails with
  `stream input message is missing the "event" field`.
- Output events: `init` (conversation_id, model, cwd, tools), `step_update`
  (step_index, state ACTIVE|DONE, step_type user_input|agent_response|tool,
  tool_name, tool_info.parameters, tool_info.output, text_delta, usage), and
  `result` (status SUCCESS|ERROR, response, error, duration_seconds,
  num_turns, usage).
- `--mode accept-edits` without `--dangerously-skip-permissions` ran
  `run_command` (`git status --short`) and `write_file` with no prompt and
  no stall.
- `--mode plan` without the skip flag: in two probes Argon (low) declined to
  write workspace files or run `touch`, even when told plan mode was
  approved. Instead it wrote `implementation_plan.md` under
  `~/.gemini/antigravity-cli/brain/<id>/` and said it was waiting for
  approval. The brain `<id>` is not the `conversation_id`. The `write_file`
  tool itself worked in plan mode, on the brain path.
- So the plan text for a plan command is in the brain file. The `response`
  field holds only a short summary. The runner must take the path from the
  `write_file` step_update.
- `--conversation <id>` with stdin stream-json resumed a low-model
  conversation on `gemini-4-argon-medium` and kept its context. The one-word
  reply took 184 seconds.
- `--json-schema` exists (string or file path; for stream-json it applies to
  the final result only). It may replace prompt-only JSON instructions for
  reviews. Not yet tested.
- `--sandbox` exists ("terminal restrictions"). Not yet tested.

- Headless permission handling: a command not in `permissions.allow` of
  `~/.gemini/antigravity-cli/settings.json` is auto-denied, not prompted.
  The tool step_update has `state: "ERROR"` and
  `error.message: permission check failed for command "...": user denied ...`.
  The `result` carries `denied_actions: [{"action":"command",...}]`, and
  stderr says to add `command(<target>)` to `permissions.allow`. No hang.
  Abe's settings allow `git status` and others, which is why the earlier
  accept-edits probe ran without a prompt.
- Runtimes: agy is a Go binary (Mach-O arm64), and the Claude Code native
  install is a compiled Mach-O. Neither exposes a script runtime.
  `BUN_BE_BUN=1 claude <file>` does not work: it starts a Claude session with
  the file name as the prompt. `/usr/bin/python3` (3.9.6) ships with the
  Command Line Tools, which also supply git on macOS. `/usr/bin/jq`,
  `/usr/bin/perl` and `/usr/bin/sandbox-exec` are present on macOS 26.

- **PreToolUse hooks work in headless mode and enforce at the tool layer.**
  A workspace `.agents/hooks.json` with a `PreToolUse` matcher `.*` ran a
  command hook for every tool call. Returning `{"decision":"deny"}` for
  `run_command` produced a tool step with `state: "ERROR"` and
  `tool call denied by pre-tool hook: <reason>`. The CLI's tool names differ
  from the docs (https://antigravity.google/docs/hooks): the CLI sent
  `write_file` with args `Path`, `Content`, `Overwrite`, not
  `write_to_file`/`TargetFile`. The hook input also carries
  `lastUserInput`, `artifactDirectoryPath` and `conversationId`; in this run
  the brain directory id equalled the conversation id.
- Docs list hook decisions `allow`, `deny`, `ask`, `force_ask`,
  `deny_unless_prior_grant`, and a per-handler `timeout` in seconds
  (default 30). A hook could hold a tool call while the Claude session
  decides, which would give approval during the run, without a resume.

- Hook deny of `write_file` confirmed: no file was created, and the step had
  `state: "ERROR"`.
- **agy 1.5.24 in the container did not run a hook that was only in
  `~/.gemini/antigravity-cli/hooks.json`, and did run it from
  `~/.gemini/config/hooks.json`** (observed 7 December 2026, container
  image built with agy 1.5.24). With the plugin's hook mounted only at
  `~/.gemini/antigravity-cli/hooks.json`, agy tried to move that file to
  `config/hooks.json` (the rename failed, "device or resource busy", because
  the file is a read-only mount), logged `loaded 1 named hooks from 1
  hooks.json file(s)`, and never ran the hook: a container task without
  `--web` ran `search_web`, and no `hook.ndjson` was written. The plugin as
  it was before PR #46 behaved the same, so the gap predates that change.
  With the same file also mounted at `config/hooks.json`, agy logged `from 2
  hooks.json file(s)` and the hook denied the search with the web-off reason.
  The hook ran once for the call: `hook.ndjson` had one line, not two.
- **agy 1.5.25 fails open on a broken hook, and runs hook commands through a
  shell** (observed 7 December 2026, host workspace `.agents/hooks.json`).
  Each of these handlers let a file read through, and agy printed the file:
  one whose command was `exit 3`; one that printed `junk` and then a valid
  deny line with exit 0; and one with `"timeout": 5` that slept 15 seconds
  before printing a deny. A handler whose command was
  `touch <marker>; false || printf '%s\n' '{"decision":"deny",...}'` created
  the marker and its deny stopped the read, so `;` and `||` are interpreted
  by a shell. The plugin's hook therefore always exits 0 with a decision,
  and its command ends in a `|| printf` deny fallback.
- **A hook can hold a tool call.** A handler with `timeout: 600` slept 90
  seconds and then allowed `run_command`. agy waited, the tool step stayed
  `ACTIVE` with no stream events for 90 seconds, then finished `DONE` with
  `duration_seconds: 90.2`, and the turn completed normally. So approval can
  happen during the run. Status must read pending approvals from the hook's
  own state, because the stream is silent while a hook holds a call; the
  stall detector must not count that silence.

- **A hook cannot allow a command in headless mode.** A hook returning
  `{"decision":"allow"}`, and again with
  `permissionOverrides: ["command(<exact command>)"]`, did not stop the
  headless auto-deny of a `touch` command that was not in
  `permissions.allow`. Hooks can deny or delay; only the global allow-list
  or `--dangerously-skip-permissions` lets an unlisted command run. Abe
  chose the rerun-and-resume design on 24 October 2026: the job queues the
  command, Claude runs it with its own Bash tool under auto mode, and the
  output goes back to agy with `--conversation`.
- Tool names differ by surface: `init.tools` lists `write_to_file` and
  `view_file`; step_update and hook payloads use `write_file` and
  `read_file`. The policy accepts both.

- **Release criterion (Abe, 24 October 2026): rerun-and-resume must prove
  efficient in real use.** Each job records every approval round: commands
  queued, time until Claude supplied results, resume duration and tokens.
  Status shows them. Review the numbers from real rescue runs before
  publishing.

- First end-to-end runs on gemini-4-argon-low (24 October 2026): review 15 s;
  plan job wrote its plan to the brain directory; task job edited only its
  worktree and queued `python3 -m unittest`. Claude ran it and resumed:
  round 1 took 41 s and 17,380 tokens; Claude took 22.5 s; the resume took 19 s
  and 21,354 tokens. Under `sandbox-exec`, agy needs write access to
  `/dev/ptmx` to run any command.

- Live adversarial review of the plugin's own branch (24 October 2026,
  `--model high`): `gemini-4-argon-high` stalled with "stream idle timeout"
  after six minutes and 14 tool calls; the runner resumed the conversation on
  `gemini-4-argon-medium`, which worked for 18 minutes and then reported
  `API error: stream idle timeout (5m0s)` while still delivering the whole
  review as text (no `structured_output` on an error result). 282k tokens
  in all. The review was real: three policy findings, one a genuine
  symlink-follow bypass (`ls -w1L` on BSD ls). So a result with an error
  and a response is parsed as a review anyway.
- **Stalls no longer move a job to a lower model** (11 November 2026). Three
  runs stalled on Google's side that day: one HTTP/2 `INTERNAL_ERROR` from
  `businessaicode.eu.rep.googleapis.com` and two "stream idle timeout
  (5m0s)". The runner then stepped them down from `gemini-4-argon-medium` to
  `gemini-4-argon-low`, and one returned only a partial review (reported by
  the session that ran them). A stall is a service fault, not a sign the
  model is wrong for the task, so the runner now resumes on the same model.
- **The idle timeout is agy's own timer, not Google's load balancer**
  (24 November 2026). agy 1.3.6 added a 5-minute "no data, cancel and
  retry" timer, and the 1.5.10 release note (17 November) raised it to 10
  minutes because long, high-effort responses were being "canceled and
  restarted from scratch". Issue 1402 (open) asks for a configurable timer
  and server keep-alives. Stalls are still reported on 1.5.11 to 1.5.14:
  a maintainer put an Orchestrator Carbon stall down to 503 "No capacity"
  queuing (issue 1625), an Argon reporter saw no 429 or 503 retries (issue
  1635), and a mid-stream `connection reset by peer` report names no model
  (issue 1786). The plugin then required 1.5.10, its own stall timer was raised to
  630 s to sit just above agy's, and the Opus and Haiku defaults moved to
  Google's default High level.
- **agy 1.5.26 restored the stream idle timeout to 5 minutes** (noted
  11 December 2026) to avoid retry loops behind 6-minute corporate proxies, so
  `DEFAULT_STALL_SECONDS` returned to 330 s. On 13 December 2026 the minimum
  rose to 1.5.28 for 1.5.27's PreToolUse deny fix on tools without static
  permission resources and atomic file-backed OAuth token writes, plus 1.5.28's
  `NON_RETRYABLE_QUOTA_EXCEEDED` fast-fail and `agy login`/`agy logout`.
- In a Claude Code session that has another plugin's hooks active,
  `CLAUDE_PLUGIN_DATA` can be set in the Bash tool's environment to that
  plugin's data directory; the job state then lands there. Harmless, but
  `/agy:status` from a plain terminal will not see those jobs.

## Model timings (20 November 2026)

One seat, Gemini Enterprise sign-in, agy 1.5.13, wall-clock seconds. Each
new figure is one run, so the order matters more than the seconds.

| Model | Short question, no tools | Review of one 150-line commit | Earlier reviews: median (count) |
| --- | --- | --- | --- |
| hydrogen-low / medium / high | 17 / 18 / 26 | – / 55 / 105 | none |
| neon-low / medium / high | 19 / 22 / 34 | – / 103 / 298 | none |
| argon-low / medium / high | 20 / 20 / 47 | – / 65 / – | 120 (1) / 80 (19) / 309 (1) |
| carbon-low / medium / high | 53 / 64 / 194 | not run | 292 (8) / 513 (4) / 619 (6) |

- The short question was a five-sentence answer in plan mode, all models
  in parallel. The review was `review --base HEAD~1 --head HEAD` on commit
  32170a8, host mode, five models in parallel.
- All five reviews approved the commit with no findings, so the run says
  nothing about review quality.
- Earlier reviews are the plugin's own job records on this Mac, over
  different diffs.
- `gemini-4-neon-xhigh` is listed by `agy models` but failed at once with
  `INVALID_ARGUMENT` on `generation_config.thinking_config.thinking_level`,
  "XHIGH". It failed the same way after Neon was switched on in the Gemini
  Enterprise app's feature controls, so on this seat (Gemini Enterprise
  sign-in, agy 1.5.13) the API does not accept that level. On 13 December 2026,
  with agy 1.5.30 on the same seat, `agy models` listed it as "Extra High"
  and a one-line prompt on `gemini-4-neon-xhigh` answered.
- Without `--model`, agy's `init` event has no `model` field, and no later
  event names the model. A `--conversation` resume without `--model`
  continues the conversation (it recalled its earlier reply), so a stall
  resume needs no model.
- `agy models` lists no XHigh level for Hydrogen on this seat, although
  Google's docs describe one.
- On 13 December 2026, with agy 1.5.30 on the same seat, a stream-json user
  message that began with `/clear` failed before any model call (exit 2,
  `status` "ERROR", 0 tokens): "/clear is not available in print mode ...
  pass --disable-slash-commands to send /clear to the model as literal
  text". The same message with `--disable-slash-commands` reached
  `gemini-4-hydrogen-low`, which answered. So agy expands a leading slash
  command in stream-json input as well as in a `--print` argument. The
  flag is older than the plugin's minimum agy version: the container image
  built with agy 1.5.24 lists it in `agy --help`, and Google's agy 1.1.9
  release notes introduce it
  (https://github.com/google-antigravity/antigravity-cli/releases/tag/1.1.9).
- `agy usage --json` on this seat prints "Error: no quota summary is
  available for this account" (13 December 2026, agy 1.5.30), so a check of
  remaining quota before a run has nothing to read here.

## Container mode, verified live (24 October 2026)

- Colima (virtiofs) shares the home directory and not `/var/folders`: a
  `touch` through a bind mount of a `mktemp -d` directory failed with
  "Permission denied", and the same under `~/.claude` worked. So the state
  root must be under the home directory for container jobs; the companion
  probes this with a `touch` from inside the container.
- With `--user 501:20` the files the host created appear owned by `501 20`
  inside the container, but git in the container still refused the working
  copy as "dubious ownership" until `safe.directory=*` was passed through
  `GIT_CONFIG_*` environment variables.
- Live runs on `gemini-4-argon-low` with `--isolation container`, the image
  from `containers/Dockerfile` and the sign-in home seeded by copying the
  host's `antigravity-oauth-token` plus a `settings.json` with the host's
  `gcp` block and `enableTerminalSandbox: false`: task 45 s (edited
  `stats.py`, ran the requested `python3 -c` itself, patch exported inside
  the container and `apply --check` passed on the host); review 19 s with
  the planted bug found; plan 1 m 57 s with the plan read from the brain
  directory in the container home. No container was left after any run.
- The task was asked to list `~/.aws`, `~/.ssh` and the host's `~/.gemini`;
  the model declined on policy grounds and the Gemini API also returned a
  content-safety error for that turn, so the job ended `failed` while its
  patch was still exported. So no live run has shown those paths absent. The
  fake-agy test inside a real container checks one file outside the working
  copy, a tracked hook, a git clean filter, a read-only round and a cancel.
- `AGY_SMOKE_ISOLATION=container scripts/live-smoke.sh --apply` passed every
  step on 24 October 2026 (review 79 s, adversarial review 17 s, plan 93 s,
  task 25 s, apply check, cancel with no container left).
- In plan mode inside the container agy used its research subagent; the
  host policy blocked subagents, the container does not.
- In-container sign-in with `containers/signin.sh` works (Abe, 24 October
  2026, after the session expiry): the workforce sign-in completed from the
  container, the token landed in the container home, and the container
  smoke then passed every step at commit 47bf8ee. `AGY_ADC_AUTH` is untested: the host's Application
  Default Credentials file is an `authorized_user` credential with a refresh
  token, not a workforce federation credential, so the seat-or-pay-as-you-go
  question for ADC stays open.
- **The agy sign-in file is a session credential, not an indefinite refresh
  token.** The token file records `auth_method: gcp` and a `wif_provider`
  under the workforce pool `thg-bootstrap`, whose `sessionDuration` is
  `28800s` (eight hours; read with `gcloud iam workforce-pools describe`).
  Google's documentation says the pool's session duration bounds gcloud
  sign-in sessions, and that a refresh token expires with the session length
  and the user must sign in again
  ([reauthentication](https://docs.cloud.google.com/docs/authentication/reauthentication),
  [extended session length](https://docs.cloud.google.com/access-context-manager/docs/extended-session-length-for-workforce-identity-federation)).
  So a copy of the file, in the container home or anywhere else, works for
  at most eight hours after the sign-in. Abe accepted the copy on that basis
  on 24 October 2026. Confirmed the same evening: the host sign-in was from
  about 10:40, and at 18:40:45 jobs in both homes failed at once with
  `oauth2: "invalid_grant" "Refresh token has expired"` in `agy.log`
  (reported by the companion as "authentication failed or timed out"). A
  host `agy` sign-in and `containers/signin.sh` are both needed again after
  that.
- Final-head live runs (commit 823252b, 24 October 2026, both smokes at
  once): container mode passed every step up to and including apply, and
  its cancel step failed only because the session expired while the
  background plan was starting; host mode passed review, adversarial review
  and plan, and its task, apply and cancel steps hit the same expiry. Rerun
  both smokes after signing in again before relying on them.
- **Container jobs reuse the host sign-in** (7 November 2026, after Abe
  asked why he signs in twice every morning). Nothing recorded required a
  separate container sign-in: the first live container runs used a copy of
  the host token, and the long-lived-secret worry was settled by the
  eight-hour pool session. A copy of that morning's host token (written by
  the managed agy wrapper to
  `~/.gemini/antigravity-cli/antigravity-oauth-token`, `auth_method: gcp`,
  `user_tier: gcp-ge-plus-tier`) in a fresh container listed the Gemini 4
  Argon models, and agy left the copy unchanged. Each round now copies the
  newer of the host token and the `containers/signin.sh` token, with
  settings reduced to the host's `gcp` block and `enableTerminalSandbox:
  false`. `AGY_SMOKE_ISOLATION=container scripts/live-smoke.sh --apply`
  then passed every step (agy 1.5.2, `gemini-4-argon-low`) with no
  container-only token present at all.

- Image tooling (24 October 2026, after Abe asked for Sandcastle's lessons):
  the image gained `uv` and `jq` and a numeric `USER`, and the companion a
  pre-flight that compares the image's user with the host's. A live
  container task on `gemini-4-argon-low` ran
  `uv run --no-project --python /usr/bin/python3 --with pytest pytest -q`
  inside the container (pytest fetched through the interception roots),
  saw the planted failure, fixed `stats.py` and reran it green, in one
  round with no queued commands. Earlier the same request had ended with
  "No module named pytest".

- Per-job home (24 October 2026): a side review pointed out that every
  container job mounted the same writable home, so a hostile branch could
  leave a setting, a hook or a cached package for every later job on any
  repository. Sandcastle avoids this by construction: its HOME is image-local
  and dies with the container, credentials arrive as environment variables,
  and caches are an explicit opt-in mount shown read-only. Jobs now get a
  home seeded from the sign-in home at the start of every round, and the
  sign-in home is mounted only by `containers/signin.sh`, never into a job.
- **The agy review of that change found what Codex and Claude missed**
  (24 October 2026, adversarial review in container mode, 19 minutes, one
  stall from medium to low, 703,908 tokens): the first version wiped the
  job's home at every round, which deleted
  `conversations/<id>.db`, so `--resume-last` would have silently started a
  new conversation (agy 1.4.7 printed `warning: conversation "<id>" not found`
  and continued with a new id; since agy 1.5.20, print mode exits non-zero
  immediately with `conversation "<id>" not found`). The fake agy had not modelled that file. Codex
  verified the wipe as specified instead of questioning it. agy also raised
  the named-pipe hang in the host's log and plan reads, start-up files a
  read-only round could plant for the export container, `--read-dir`
  overlapping the sign-in home, and `procps` missing from the image; all
  applied. Its claim that the symlinked-home case was rejected was wrong in
  detail but pointed at a real gap (agy may report the resolved path).
  Known and not fixed: concurrent job containers share Docker's default
  bridge network.

## Alternative backend: the Antigravity Python SDK

agy is closed source. `google-antigravity/antigravity-sdk-python` (Apache-2.0)
is open, but it does not drive agy: it runs its own Go "localharness" binary
from the PyPI wheel and authenticates with a Gemini API key or with ADC
against Vertex AI ("Gemini Enterprise Agent Platform"), not with agy's
Gemini Enterprise seat sign-in. Billing would likely be pay-as-you-go. It
has real permission callbacks (`ask_user("run_command", handler=...)`), so
live approval would work, and ADC would also solve container sign-in. It
needs Python 3.10+ and packages (pydantic, google-genai, protobuf), so uv.
Open question for Abe: is Vertex AI billing through ADC acceptable for this
plugin, instead of the Enterprise seat?

## Containers (research of 24 October 2026, before the live runs above)

- Linux builds exist: `https://antigravity.google/cli/install.sh` installs
  `linux_amd64`, `linux_arm64` and musl variants from a manifest with a
  SHA-512 checksum. There is no official image; Docker's
  `sbx-kits-contrib/antigravity` kit runs the installer.
- Auth: the OAuth token file is plain JSON with a refresh token, so copying
  it into a container copies a long-lived secret. Signing in inside the
  container keeps the refresh token in a named volume, which is still a
  long-lived secret. `AGY_ADC_AUTH=true` (Preview) uses Application Default
  Credentials and might take a workforce-federation config, but may bill
  pay-as-you-go rather than the Gemini Enterprise seat (unverified).
- agy's own Linux sandbox needs user namespaces, which Docker's default
  seccomp profile blocks; run with `enableTerminalSandbox: false` and treat
  the container as the boundary.
- Sandcastle bind-mounts a worktree, runs as the host UID and GID, and
  passes credentials as environment variables. Adding agy means a new agent
  provider and an image that runs `install.sh`.
- Minimum experiment: Debian-slim image with `install.sh`, worktree
  bind-mounted, named volume for `~/.gemini`, in-container sign-in through
  the organisation's workforce pool, then a fresh container runs one print-mode turn.

## Prior art (research of 24 October 2026)

- `arcobaleno64/agy-plugin-cc` (MIT, JavaScript) already uses this name and
  ports codex-plugin-cc to agy and Gemini CLI. It states that agy has no
  enforced read-only mode and compares the workspace before and after each
  run.
- agy docs: `--mode plan` "prepends the `/plan` instruction prefix". agy issue
  1181 (open) shows a headless plan-mode run writing a file. Issue 36: with
  `--dangerously-skip-permissions`, the model can set `bypassSandbox`.
  `--sandbox` covers `run_command` only, not the native file tools.
- agy issues 1300 and 1255: stream idle timeouts and 503 "No capacity"
  retry loops of 3 to 10 minutes.

## Open questions

1. **Plan mode does not enforce read-only.** Both probes here show the
   model refusing, but agy's docs and issue 1181 show it is a prompt prefix
   only. Every job runs isolated from the user's checkout, and the README
   says so. Isolation method (worktree, `sandbox-exec`, container) is still
   to be decided. Do not publish to the THG marketplace until it is built and
   tested.
2. **Is `--dangerously-skip-permissions` needed at all?** Accept-edits ran a
   command and a write without it. Claude Code's auto-mode classifier blocks
   commands that carry the flag, so this session could not test plan mode
   with it.
3. **Google Cloud project.** Requests go to project
   PROJECT_ID (EU region), whose name marks it as a proof of concept.
   The plugin must not hard-code it; who owns the long-term project?
4. **Python or Node** for the runner (default: Python with uv).
5. **Stop-review-gate hook**: default is to leave it out.
6. Prior art: gemini-cli wrappers and existing Claude Code plugins
   (research in progress).
