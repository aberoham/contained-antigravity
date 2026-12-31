# Contained Antigravity: Claude Code plugin and Codex plugin for Google's Antigravity CLI (agy)

Run isolated read-only and adversarial code reviews with Google's Antigravity CLI (`agy`), including with Gemini 4 models, in Claude Code or local Codex. Both clients can plan, delegate tasks, draft prose, apply patches and resume jobs. They share one local Python runner and your `agy` sign-in. `agy` sends reviewed code to Google.

## Prerequisites

- **Python 3.9+**, **git**, and **agy 1.5.28+** on `PATH` or `AGY_BIN`
- A metered Google Cloud Agent Platform sign-in or an eligible Gemini Enterprise seat (see [docs/gemini-enterprise.md](docs/gemini-enterprise.md)). Sign in with `agy login` in a terminal and check `agy models`.
- **Docker or Colima** (optional) for container isolation. Build once from a checkout with `./containers/build.sh`; container jobs then keep agy in the image as new as your host's. Without Docker, jobs default to host mode and `--isolation container` fails. Linux keyring users run `./containers/signin.sh` for container sign-in.

## Install

To have Claude Code or Codex do the install for you, paste the [setup prompt](https://github.com/aberoham/contained-antigravity#setup-prompt) into it.

- **Claude Code:** Run `/plugin marketplace add aberoham/contained-antigravity` (or `/plugin marketplace add ./` locally), then `/plugin install agy@contained-antigravity` and `/agy:setup`. Update via `/plugin marketplace update contained-antigravity` and `/plugin`.
- **Codex CLI:** Run `codex plugin marketplace add aberoham/contained-antigravity` then `codex plugin add agy@contained-antigravity` to install the agy skills without cloning (for local plugin development, run `codex plugin marketplace add .` from a checkout instead).

From another marketplace that lists this plugin:

```
/plugin install agy@<marketplace>
```

The repository was called `aberoham/agy-cc`, then
`aberoham/contained-antigravity-for-claude-code`, until November 2026. GitHub
redirects the old names.

To try a local checkout: `claude --plugin-dir plugins/agy`.

Then run `/agy:setup`.

## Migrating from `agy-cc`

Run this once if you previously installed from the bundled `agy-cc` marketplace. Skip this section for fresh installs or unrelated external marketplaces (which keep their own ID).

Codex reads the new catalog name when its marketplace refreshes and then cannot find `agy@agy-cc`, so Codex installs must migrate. Claude Code keeps the name it recorded when you added the marketplace, so an existing `agy@agy-cc` install keeps updating. There, migrating is optional, and the new install does not see the old install's jobs.

1. Finish any active jobs. In Claude Code, resolve any `needs-approval` jobs, apply any patches you want to keep with `/agy:apply`, and save needed results before uninstalling `agy@agy-cc`.
2. Remove the old plugin and marketplace entry for your client.

   **Claude Code (terminal)**

   ```bash
   claude plugin uninstall agy@agy-cc --keep-data
   claude plugin marketplace remove agy-cc
   ```
   `--keep-data` preserves persistent data under the old plugin ID. Reinstalling does not transfer it to `agy@contained-antigravity`.

   **Codex**

   ```bash
   codex plugin remove agy@agy-cc
   codex plugin marketplace remove agy-cc
   ```

3. Follow the install steps above to add `aberoham/contained-antigravity` and install `agy@contained-antigravity`.
4. Update any team configs that reference `agy-cc` or `agy@agy-cc`.

## Commands

Use the slash commands below in Claude Code. In Codex, ask “Use agy to plan the retry change”, “Use agy to fix the failing
test in its own working copy”, or “Use agy to rewrite this pull request
description”. Writing runs read-only. To bring a rescue patch into your
checkout, ask “Apply agy job <full-job-id>”. For a job waiting on approval,
ask “Resume agy job <full-job-id> with these results” or supply a note
explaining which commands to skip. Use the same full ID in a new thread.

| Command | What it does |
| --- | --- |
| `/agy:review` | Reviews uncommitted changes, the branch against its base (`--base <ref>`), or another ref without checking it out (`--base <ref> --head <ref>`). Takes instructions: text after the flags, or `--instructions-file <path>`. Read-only. |
| `/agy:adversarial-review` | Review that challenges the design and assumptions. Takes focus text. Read-only. |
| `/agy:plan <request>` | Writes an implementation plan. Takes `--request-file <path>`. Read-only. |
| `/agy:rescue <request>` | Hands a debugging or implementation task to agy through the `agy-rescue` subagent (`--request-file <path>` supported). agy edits its own working copy unless `--read-only` is set. The subagent is also how Claude starts a review by itself. |
| `/agy:agy-writing <request>` | Drafts or rewrites prose such as pull request descriptions, comments and release notes. |
| `/agy:status [job]` | Lists jobs, or shows one job with a table of its rounds: duration, time waiting for Claude, tokens, stalls and queued commands. |
| `/agy:result [job]` | Shows a finished job's output. |
| `/agy:resume <job> [file]` | Sends the output of commands agy queued back to agy, and lets it continue. |
| `/agy:apply [job]` | Applies a finished task's changes to your checkout. Use `--check` to test first and list the files. Changes to files that tools run by themselves need `--allow-control-files`. |
| `/agy:cancel [job]` | Stops a running job. |
| `/agy:setup` | Checks that agy is installed and signed in. |

Most commands accept `--model`, `--background`, `--isolation
container|host`, `--read-dir <path>` and `--web` (see "Web search" below). `--model` takes a thinking level (`low`, `medium`, `high`,
`xhigh`), a family (`neon`), both (`neon-high`), or a full ID from `agy
models`. Without it, the Gemini model follows the calling Claude model:
Haiku and Sonnet get `gemini-4-hydrogen-high`, Opus and Fable
`gemini-4-neon-high`. The commands pass the
caller's model ID as `--caller-model`. If there is no caller model, a new
job uses the model chosen in agy's settings (the container sign-in's
settings for a container job), and with none set agy picks. A resumed job
keeps its model. A named Gemini family, Helium included, on its own gets Google's default
level for it; any other name gets Medium.
A level on its own keeps the family of that model, or uses Neon. Gemini 3.x and other models work by full ID. The
[main README](../../README.md#which-gemini-model-to-pick) explains the
mapping. The default isolation is the container when Docker, the image and a
sign-in a container can copy are all present, otherwise the host; `/agy:setup` says
which, and `/agy:status` shows it per job.

## How a job is contained

agy has no enforced read-only mode: `--mode plan` only adds an instruction to
the prompt. The plugin does not rely on it. Every job starts from a separate
working copy in the plugin's state directory, not in your repository, holding
your `HEAD` plus your uncommitted and untracked changes. The plugin's own git
calls turn off repository hooks, the fsmonitor helper and commit signing, so
setting up the copy runs no program your repository configures, and they pin
the patch format so your diff and colour settings cannot break it.

### Container mode

agy runs in a Linux container (`containers/Dockerfile`) that can see three
things, each mounted at its host path: the working copy, one subdirectory of
the job's state directory (agy's log, the exported patch and the job's own
home) and the plugin's own files (read-only). Two files from the job's
state directory are also mounted read-only: the job's tool policy, and the
`hooks.json` in the job's home that runs the plugin's hook on every tool
call (see the tool hook below). Nothing else from your machine
is mounted, so there is no `~/.aws`, `~/.ssh` or keychain to read, and the
job record, the baseline snapshot and the result, which the host trusts, are
out of the container's reach. The job's home belongs to that job alone: it
starts empty, receives a copy of the newest agy sign-in at the start of every
round (your own from `~/.gemini/antigravity-cli` or, on macOS, the Keychain,
or the container-only one
from `~/.gemini/agy-container-home`; neither directory is mounted into a
job), with settings that carry only the Google Cloud project and location, and keeps agy's conversation between rounds so a
resume works. A job therefore cannot leave a setting, a hook or a cached
package behind for the next job, whatever repository it was reviewing. The
patch export runs with an empty home, python in isolated mode and no user
git configuration, so nothing a round planted in the job's home runs there.
A `--read-dir` that overlaps either sign-in or the state directory is refused.
Inside the container agy runs with `--dangerously-skip-permissions`: it runs
the commands it needs, including your tests, and edits what it likes, and
all of that lands in the working copy. For a review, a plan or a task round
with `--read-only`, the working copy is mounted read-only, so agy cannot edit
it at all.

- The working copy is a self-contained repository (your `HEAD` tree plus your
  changes as its only commit), not a linked worktree, so nothing inside the
  container reaches your `.git`.
- The patch is computed inside the container too. The host runs no git over
  files agy has written; it only runs `git apply` into your checkout, and
  compares your files against a snapshot of the baseline taken before agy
  started.
- Your repository's own `.agents` hooks and workspace plugins run, inside the
  container, as they would for a developer. A review with `--head <ref>`
  is the exception: its copy is built from that ref's tree with the `.agents`
  directory removed, because the ref is often someone else's pull request and
  its hooks would run beside the job's copy of your sign-in.
- A `PreToolUse` hook in the job's home refuses agy's built-in web search,
  browser, Model Context Protocol (MCP) and subagent tools, and allows web
  search only in a job started with `--web` (see "Web search" below). agy
  honours the hook under `--dangerously-skip-permissions`, and the hook and
  its policy are read-only mounts, so agy cannot edit them. This controls
  agy's built-in tools, not what a shell command can do: agy may run any
  command, so a container job can still reach any site with `curl`, move the
  directories in its home that hold the hook, or start a second agy without
  the hook.
- agy's own terminal sandbox is off inside the container (Docker blocks the
  user namespaces it needs); the container is the boundary.
- Jobs run as your user id, and `/agy:setup` refuses an image built for a
  different one, so files the image created and files on the bind mounts
  have one owner without any ownership fix-up at start. Inside the container
  git trusts the working copy and has an identity (`agy plugin`), so agy may
  commit there; only the patch leaves.
- When a container job starts and the image's agy is older than the agy on
  your host, the companion first rebuilds only the image's agy layer from
  Google's latest release. This takes about 15 seconds, and never more than a
  minute, which counts against `--wait`. It leaves the base image
  (`agy-sandbox:experiment-base`, built by `containers/build.sh`) as it is. If
  the update fails, the job runs on the current image, provided it still meets
  the minimum version, and the next job tries again. When Google's latest Linux
  release is still older than your host's agy, jobs wait an hour before
  downloading it again, unless your host's agy changes first.

The container design follows Matt Pocock's
[Sandcastle](https://github.com/mattpocock/sandcastle) (MIT): a bind-mounted
working copy, the host user's ids baked into the image at build time with a
pre-flight check, git trust and identity set inside the sandbox, caches in the
sandbox home, and container removal on every exit path. No Sandcastle code is
used, so `NOTICE` is unchanged.

What the container does not change: agy still has the network, because it
must reach Google, so a prompt injection in the repository can send out
anything the container can read: the repository, any `--read-dir`
directory, and the job's copy of the sign-in. The repository
already goes to Google for the review, so that part is not new, but it is
not nothing. The job's copy is the same credential as your own `agy`
sign-in, and it is not limited to Gemini: on 10 November 2026, with agy 1.5.4
and a workforce identity federation sign-in, the access token was accepted by
the Resource Manager, Cloud Storage and IAM APIs, so it can do in Google Cloud
whatever your own account can. The file also holds the refresh token; with workforce identity federation it expires with the pool's
session duration (see `NOTES.md`). And a Docker virtual machine on
macOS shares only some directories: the plugin's state directory must be
under your home (Colima's default share), which `/agy:setup` checks.

### Host mode

Without a container, each job gets three layers:

1. **A linked worktree** of your repository as the working copy.
2. **A tool policy.** The plugin installs an agy `PreToolUse` hook in that
   working copy. The copy's `.agents` directory is emptied first and holds
   only that hook, because agy would otherwise run any hooks and workspace
   plugins the repository tracks there on every tool call, outside the policy
   and the sandbox. Your own `.agents` directory is not touched, and edits
   agy makes under `.agents` are not exported.
   - Reads are limited to the working copy and agy's artifact directory. To
     let agy read another directory, pass `--read-dir <path>` (repeatable);
     the prompt tells agy it may read there. A shell command runs without
     approval only when its program and every option are on a short
     allow-list (`ls`, `cat`, `head`, `tail`, `wc`, `grep`, `find`, `stat`,
     `pwd`, `echo`) and every path it names stays inside those directories.
     A `~` or glob, an option that follows symlinks or reads a list of
     further files, or a file name attached to an option sends the command
     to the approval queue.
   - Reviews and plans may write only agy's own plan artifact. Tasks may write
     only inside the working copy, and never its `.git` or `.agents`
     directory, under any spelling the filesystem maps to them.
   - Web search, browser, MCP and subagent tools are blocked, except web
     search in a job started with `--web`. Because shell commands are
     policy-checked, agy cannot reach the web through a shell command.
   - A symlinked `.agents` directory stops the job before it starts, so the
     plugin never removes or writes through a link into your checkout.
3. **A write sandbox on macOS.** agy runs under `sandbox-exec`. It may write
   only to the working copy, `~/.gemini`, the job's state directory and
   temporary directories, and never to your checkout, even when your checkout
   is itself under a temporary directory. Pass `--no-os-sandbox` to turn this
   off. On Linux there is no equivalent layer yet.

In host mode the plugin never passes `--dangerously-skip-permissions`.

### Web search (`--web`)

Web search is off by default in both modes. `review`, `adversarial-review`,
`plan` and `task` (and so `/agy:rescue`) accept `--web`, which lets agy run
its `search_web` tool, for example to check a public API's documentation. A
`task --resume-last --web` round, or an approval resume with `--web`, turns
it on for the rest of that job; without the flag a later round keeps the
job's setting. No agy `permissions.allow` entry is
needed: on 27 November 2026 agy 1.5 ran `search_web` in print mode whenever
the hook allowed it, on the host and in the container.

- **What stays blocked.** Browser, MCP and subagent tools, and
  `read_url_content`. agy 1.5 lists `read_url_content` among its tools but
  tells the model it is not available in print mode, so agy cannot fetch a
  page and there is no domain allow-list yet.
- **What the result shows.** Every search agy started in the round, as a
  quoted query marked `ran`, `failed` (with the error) or `unfinished` (the
  turn stopped first), read from agy's own event stream. The result covers
  the latest round only: a follow-up replaces it, and the job's round table
  keeps only a count. Earlier rounds' searches remain in the job's
  `events.ndjson`.
  agy's events and log carry the query but not the results. agy cites its
  sources as `vertexaisearch.cloud.google.com/grounding-api-redirect/` links,
  whose target agy did not see. When a round of a `--web` job ends, the
  plugin sends each such link a HEAD request (to Google's redirect service
  only, never the cited site), replaces it in the result with the address it
  redirects to, and says how many it resolved. This is best effort: it
  covers the first 200 distinct links and starts no lookup after 30 seconds, and a link
  that fails or is not reached stays in redirect form. The links expire, so
  this happens when the round ends. A job without `--web` sends no such
  request. A resolved address is where agy's source was, not proof that the page
  says what agy claims; check it before you rely on it. When the
  flag was on but no search ran or succeeded in the round, the result says
  so. When the flag was off, the result still lists what agy tried.
- **The trade-off.** A search query is an outbound channel to Google's
  search service. A prompt injection in the reviewed repository could put
  data from the repository, from any `--read-dir` directory or, in a
  container, from the job's copy of the sign-in into a query. The prompt
  tells agy never to put repository content, credentials or internal names
  in a query, but that is an instruction, not a control. Without `--web`, a
  host job has no route to the web except its calls to Gemini. A container
  job has one either way: the tool hook does not stop `curl`.

## Commands agy wants to run (host mode)

In a container agy runs its own commands. On the host, in print mode agy
refuses any shell command that is not in its own
`permissions.allow` list (in `~/.gemini/antigravity-cli/settings.json`), and
an agy hook cannot override that. The plugin's policy is stricter still. It
lets a command through only when the program is one of `ls`, `cat`, `head`,
`tail`, `wc`, `pwd`, `grep`, `stat`, `echo` or `find` (without `-exec`,
`-delete` or `-fprint`), is named without a path, uses no shell syntax, and
reads only inside the job's allowed directories. git is not on that list,
because repository configuration can make even `git diff` run a program.

Every other command is queued, and the job ends as `needs-approval`. Claude Code
or Codex can run each appropriate command under its normal shell permissions.
Use `/agy:resume` in Claude Code or ask Codex to resume the full job ID.
agy continues the same conversation in the same working copy.
`/agy:status <job>` shows each round's duration, the time agy waited for
Claude, and the tokens used, so you can see what the approval loop costs.

## Stalls

agy sometimes stalls: its log shows `stream idle timeout: context deadline
exceeded` while it retries the model without output. The timer is agy's
own: 5 minutes again since agy 1.5.26 (raised to 10 minutes in 1.5.10, then
restored for 6-minute corporate proxies). The job runner treats
that log line, or about five and a half minutes without a stream event, as a
stall. While a tool step is running, the stream is silent until
the tool finishes, so the runner then waits up to 30 minutes. A web search
gets 3 minutes from its own start, because agy puts no time limit on one and it
can hang (the longest successful search in 712 jobs took 106 seconds). On a stall it
stops agy and everything agy started, and resumes the same conversation on
the same model, up to two times. It never moves a job to a lower model: a stall
is not a sign that the model is wrong for the task, and finishing on a weaker model returned weaker
work. `/agy:status <job>` shows each stall, and the tool agy is running now with its age.
With no tool running it shows what the job is waiting for: agy to start, or
Google's model, with the time since agy last made progress. A result that Google's
model slowed down says how many seconds of the round went on waiting for it.

agy reports that it has started within a few seconds, before it calls the model.
If it sends no event for 90 seconds (180 in a container, which Docker has to
create first), the runner stops it and starts it once more with the same
message. If that start is silent too, the job fails as `no-start`.

After a hung search the runner names the unfinished queries to agy, and any
other tools it stopped with them, and tells it to go on without those results. After a second one it turns web search off for the rest of
the round and the result says so; the job's next round has it on again. Hung
searches do not count towards the two resumes for other stalls.

An expired sign-in is not a stall. When the workforce pool's session ends,
agy logs `"invalid_grant" "Refresh token has expired"` and retries without
end; the runner stops the job at that line and reports a sign-in failure,
instead of waiting for the stall timer and resuming.

## Failure classes and exit codes

A failed job records why as `failure`, shown by `/agy:status` and
`/agy:result`, and a command that waits for the job exits with that class's
code. The idea, and the codes for the classes both plugins share, come from
yuting0624/antigravity-for-claude-code.

| Exit | Class         | Meaning                                                   |
|------|---------------|-----------------------------------------------------------|
| 0    |               | Completed, needs approval, or still running in background |
| 1    | `agy-failed`  | agy failed for a reason no other class names              |
| 2    |               | Usage error: a bad argument, or no git repository         |
| 10   | `quota`       | Google refused the request for quota                      |
| 11   | `signin`      | Not signed in, or the sign-in expired                     |
| 12   | `timeout`     | The job ran past its time limit                           |
| 13   | `agy-missing` | Host agy is missing or its version could not be confirmed as supported |
| 14   | `model`       | agy did not recognise the model                           |
| 15   | `licence`     | Google reclaimed the Gemini Enterprise seat               |
| 16   | `stall`       | Still stalled after the allowed resumes on the same model |
| 17   | `container`   | Docker is not running, the image is missing or incompatible, or Docker did not remove a job's container |
| 18   | `no-start`    | agy sent no event after it was started, twice in a row |

A failed job also has a `Fault:` line that says where the fault lies: Google's
side, the sign-in, Docker, or this machine. It names Google's side for a stall only when agy
itself reported the model's silence; when the evidence does not settle the
cause, it says so.

The class comes from agy's stderr, agy's own log and its error text, never
from the model's reply. The quota class matches Google's `RESOURCE_EXHAUSTED`
and `NON_RETRYABLE_QUOTA_EXCEEDED` statuses, HTTP 429, agy's 5-hour usage
limit, and an exhausted prepaid balance or AI credits balance. The balance
cases need funds or credits added before a resume can succeed; for the
others, wait before resuming.

## Using a Gemini Enterprise licence

See [docs/gemini-enterprise.md](docs/gemini-enterprise.md) for what an
organisation needs before agy works with its Gemini Enterprise licence, and
for the sign-in quirks we hit.

## Testing

`tests/` in the source repository runs the companion against a fake agy that
copies the behaviour recorded from agy 1.4.7, including permission denials,
hook calls, stalls and recorded streams replayed unchanged, and against a
fake docker that runs containers as host processes. CI runs it on Linux and
macOS with Python 3.9 and 3.13; the macOS run exercises the real
`sandbox-exec` profile, and where a Docker daemon is reachable
`test_real_container.py` runs the fake agy inside a real container and checks
that a repository hook, a file outside the working copy and a git clean
filter all stay inside it. The tests use no Gemini licence and no Claude
account. They show the plugin handles agy's recorded behaviour, not that a
live model still behaves that way.

For that, run `scripts/live-smoke.sh --apply` from the source repository on a
machine where agy is signed in (`AGY_SMOKE_ISOLATION=container` or `host`
picks the mode; the default is whatever `/agy:setup` would choose). In a
throwaway repository it runs the
companion's setup, review, adversarial review, plan, task, resume (or, when
agy queued nothing, a `--resume-last` follow-up that must recall a code word
from the first round), result, apply check and cancel against the real agy,
checks each result, and prints the approval-round table. `/agy:rescue` itself is not run: it is a Claude
subagent that calls the same `task` command. Code agy wrote runs only under a
write sandbox, so on Linux those checks are skipped. It uses your Gemini
licence, so without `--apply` it only lists the steps. `--with-claude` also
drives `/agy:setup` and `/agy:review` through `claude --plugin-dir`.

## Gotchas

- **Check what agy quotes.** agy has presented invented text as an exact copy
  of a real file. Claude verifies agy's quotes and `file:line` claims before
  relaying them, and says which it checked.
- **Plans go to agy's artifact directory.** In plan mode agy writes
  `implementation_plan.md` under `~/.gemini/antigravity-cli/brain/<id>/` (for
  a container job, under the job's own home in its state directory); its
  reply only summarises it. `/agy:result` shows the file.
- **Resumes cost tokens.** A resumed conversation carries its history, so
  each approval round costs more input tokens than the last.
- **`--wait` returns after 100 seconds** with the job still running in the
  background, so the Bash call stays inside Claude Code's default timeout.
  The output ends with a `result <job> --wait-seconds 590` command that waits
  for the result. The `agy-rescue` subagent waits up to 590 seconds for
  read-only jobs, with a ten-minute Bash timeout.
- **A container job sees one commit.** Its copy has no history, remotes or
  other refs, and nothing outside the repository. A review therefore gets its
  diff from the host: in the prompt, or, over 400 KiB, as the file
  `.agy-review.diff` in the copy. A task gets only its request text, so the
  companion prints a `Note:` when the request names `origin/...`, `refs/...`,
  `pr/<n>` or a path outside the repository.
- **A web claim needs its query.** agy may say it searched when no search
  ran. Trust the `Web searches` lines in the result over agy's prose.
- **`Cannot review:` means no review.** When the diff or a file it needs is
  missing, agy is told to return the verdict `cannot-review`, which the
  result shows as `Cannot review: <what is missing>` with no verdict line.
- **`Clearcut responded with HTTP code: 401`** lines in agy's logs are
  telemetry noise.
- **Working copies.** A review's or plan's working copy is removed when the
  job finishes, unless it is waiting on queued commands. A task's working copy
  stays for `/agy:resume` and `/agy:apply`. A finished job idle for seven
  days, in any repository, loses its working copy and its container home;
  its result and patch stay, so `/agy:apply` still works but `/agy:resume`
  does not. The newest 50 finished jobs per repository are kept. To free the
  space at once, run `python3 scripts/agy_companion.py cleanup`. Job state lives under
  `$CLAUDE_PLUGIN_DATA/state`, or the system temporary directory, in
  directories only your user can open; a state directory that belongs to
  another user is refused. The
  session-start hook exports that directory to the session as
  `AGY_COMPANION_STATE_DIR`, so commands and hooks share it.
- **Claude Code filters jobs by session.** `/agy:status`,
  and `/agy:cancel`, `/agy:result`, `/agy:apply` and `--resume-last` without
  a job id, see only this session's jobs. Pass a job id to reach another
  session's job; `/agy:status --all` lists them. Run from a plain terminal,
  where no session id is set, the commands see every Claude job. Codex keeps
  jobs in `~/.cache/agy-codex/state` and uses full IDs across threads.
- **The tool hook has two known gaps.** agy 1.5.25 allows a tool call when
  the plugin's hook prints anything besides one JSON decision, or runs past
  agy's 30-second limit. The hook covers its own errors, stalls and a failed
  start, but not these two cases:
  - Text that Python prints to stdout while it starts, such as from a
    system-wide `sitecustomize` or `.pth` file, makes agy allow the call.
    Only someone who can already change the system Python can cause this.
  - The hook's 20-second timer starts after Python has started. If Python
    takes more than about 10 seconds to start and the policy check then
    stalls, agy's 30-second limit runs out first and agy allows the call.
- **`/agy:apply` checks for drift.** It refuses when a file the task changed
  has changed in your checkout since the job started, in content or mode.
  `--force` skips that check; git still refuses a patch that does not apply.
- **`/agy:apply` holds back files that tools run by themselves.** A patch
  that touches an assistant's instructions, settings or hooks (`.claude/`,
  `.mcp.json`, `CLAUDE.md`, `AGENTS.md`, `.agents/`, `.codex/`, `.cursor/`),
  an editor's or direnv's start-up files (`.vscode/`, `.devcontainer/`,
  `.envrc`), git's attribute and module files, a hook manager's files
  (`.husky/`, `.pre-commit-config.yaml`), package-manager settings (`.npmrc`)
  or a CI workflow is refused as a whole, because such a change takes effect
  without anyone running the changed code on purpose. `--check` lists the
  patch's files and names the ones held back. Read them in the patch, then
  pass `--allow-control-files`. `--force` does not cover this. The list is in
  `gitctx.py` (`CONTROL_DIRECTORIES`, `CONTROL_FILES`); ordinary source,
  build and test files are not on it, so read a patch before you run its
  code.
- **What apply says about a patch comes from the patch.** The file list in a
  result, in `--check` and in the drift check is read on the host from the
  patch's own bytes with `git apply --numstat`, which changes nothing. A
  container job's export runs under git configuration agy can write, so
  nothing else the export says is used.
- **Nested repositories.** A host job may not write any path with a `.git`
  component, at any depth, and its export skips the directories of the
  repository's submodules: git runs `git status` inside a submodule's
  directory under whatever configuration it finds there.
- **Argument names.** A host job's tool call is refused when an argument
  name is a second spelling of a name the policy reads (`commandline` beside
  `CommandLine`, `target_file`), or when a write names paths under two keys
  and one is outside the working copy.

## Open questions

- **Host mode's future.** Once container mode has run live for a while, the
  host-side policy, sandbox and `/agy:resume` loop are due for removal.
- **The Antigravity Python SDK** offers real permission callbacks, but it
  bills through Gemini Enterprise Agent Platform (formerly Vertex AI) rather
  than a Gemini Enterprise seat.
- **Live tests in CI.** The live smoke test runs by hand only: a live agy
  needs a saved agy sign-in, which is a long-lived secret.

## Licence

Apache License 2.0. Parts are adapted from OpenAI's codex-plugin-cc; see
`NOTICE` for what was changed.
