# Contained Antigravity: Claude Code plugin and Codex plugin for Google's Antigravity CLI (agy)

Contained Antigravity is a Claude Code plugin and Codex plugin that runs Google's Antigravity CLI (`agy`) for read-only code reviews and adversarial reviews, including with Gemini 4 models. By default it runs `agy` in a Docker container when one is available, and otherwise in a separate git worktree under a tool policy hook. In host mode it never passes `agy` the `--dangerously-skip-permissions` flag. Both clients support planning, rescue tasks, writing, patch application and approval resumes. They share the same local Python runner and `agy` sign-in. `agy` sends reviewed code to Google.

See [CHANGELOG.md](CHANGELOG.md) for notable changes and upgrade notes.

## Prerequisites

- **Python 3.9+** and **git**
- **agy 1.5.28+** on `PATH` or set via `AGY_BIN`
- A working metered Google Cloud Agent Platform sign-in or an eligible Gemini Enterprise seat (see the [Gemini Enterprise guide](plugins/agy/docs/gemini-enterprise.md)). Run `agy login` in a terminal to sign in to your Google Cloud project, then verify with `agy models`.
- **Docker or Colima** (optional) for container isolation. Build the image once from your checkout with `./containers/build.sh`. After that, a container job that finds an older agy in the image than on your host rebuilds the image's agy layer before it runs. If your network intercepts TLS, put its root certificates in `containers/certs/` as PEM-format `.crt` files before building. If that directory has none, the script copies `.crt` files directly inside `~/.docker/certs.d`, but not from subfolders. To change them later, replace the files in `containers/certs/` and rebuild. Without a usable container runtime, jobs default to host isolation. Passing `--isolation container` requires Docker and fails if it is unavailable. On Linux hosts using a system keyring for `agy`, run `./containers/signin.sh` from the clone to create a container-only sign-in.

## Setup prompt

Paste this into Claude Code or Codex, and the agent installs the plugin for
you:

```text
Set up https://github.com/aberoham/contained-antigravity for me.

1. Run `"${AGY_BIN:-agy}" --version` and `"${AGY_BIN:-agy}" models`. If agy is missing, older than 1.5.28, or not signed in, stop and tell me what to install, or that I must run `"${AGY_BIN:-agy}" login` in a terminal to sign in. Do not try to sign in for me.
2. Install the plugin for the client you are running in, with its command-line commands:
   - Claude Code: `claude plugin marketplace add aberoham/contained-antigravity`, then `claude plugin install agy@contained-antigravity`.
   - Codex: `codex plugin marketplace add aberoham/contained-antigravity`, then `codex plugin add agy@contained-antigravity`.
   If the marketplace is already added, update it instead of adding it again.
3. Clone the repository into a new directory under my home directory. If `docker info` succeeds, run `./containers/build.sh` from that clone to build the container image. If my network intercepts TLS and the build fails on certificates, read the README's Prerequisites and tell me which root certificates to put in `containers/certs/`. If Docker is not running, tell me that jobs will use host isolation.
4. In Codex, run `python3 plugins/agy/scripts/agy_codex.py setup` from the clone and show me its output.
5. Tell me to restart Claude Code and run `/agy:setup`, or to open a new Codex thread, so the plugin loads. Then suggest a first review to try.
6. If `gh auth status` shows I am signed in to GitHub, ask me whether you should star aberoham/contained-antigravity. Star it with `gh api -X PUT user/starred/aberoham/contained-antigravity` only if I say yes.
```

To install by hand instead, follow the steps below.

## Installation

### Claude Code

Add the marketplace and install:

```text
/plugin marketplace add aberoham/contained-antigravity
/plugin install agy@contained-antigravity
```

For a local branch preview, substitute `/plugin marketplace add ./`. Run `/agy:setup` to verify your setup, then try `/agy:review`. Update existing installs with `/plugin marketplace update contained-antigravity` and the `/plugin` menu.

### Codex CLI

Install directly from GitHub without cloning the repository:

```bash
codex plugin marketplace add aberoham/contained-antigravity
codex plugin add agy@contained-antigravity
```

This installs the `agy:agy-review` skill. If you want to build the optional container image, run the build from a source checkout or the downloaded marketplace root.

For plugin development from a local checkout, add the repository root as a local marketplace source instead:

```bash
codex plugin marketplace add .
codex plugin add agy@contained-antigravity
```

Open a new thread in your target repository and ask, `"Use agy to review this branch against main"`. Codex invokes the `agy:agy-review` skill and prompts for shell approval as usual. Use the full job ID for status, results, or cancellation. Jobs continue after thread closure, store state in `~/.cache/agy-codex/state`, and accept `--isolation container`.

## Use

**Claude Code:** use the slash commands below.

In Codex, ask “Use agy to plan the retry change”, “Use agy to fix the failing
test in its own working copy”, or “Use agy to rewrite this pull request
description”. Writing runs read-only. To bring a rescue patch into your
checkout, ask “Apply agy job <full-job-id>”. For a job waiting on approval,
ask “Resume agy job <full-job-id> with these results” or supply a note
explaining which commands to skip. Use the same full ID in a new thread.

| Command | What it does |
| --- | --- |
| `/agy:review` | Reviews your uncommitted changes, or, on a clean checkout, the branch against the default branch. |
| `/agy:review --scope working-tree` | Reviews only the uncommitted changes. |
| `/agy:review --base main` | Reviews the current branch against `main`. |
| `/agy:review --base main --head <ref>` | Reviews another ref, such as a fetched pull request, without checking it out. |
| `/agy:adversarial-review [focus]` | A review that challenges the design and its assumptions. |
| `/agy:plan <request>` | Writes an implementation plan. |
| `/agy:rescue <request>` | Hands a debugging or implementation task to agy. agy edits its own copy of the repository. |
| `/agy:agy-writing <request>` | Drafts or rewrites prose such as pull request descriptions, comments and release notes. |
| `/agy:status [job]` | Lists jobs, or shows one job's rounds, stalls and token use. |
| `/agy:result [job]` | Shows a finished job's output. |
| `/agy:apply [job]` | Applies a finished task's changes to your checkout. `--check` tests first and lists the files. Changes to files that tools run by themselves, such as `.claude/` or CI workflows, need `--allow-control-files`. |
| `/agy:resume <job>` | Sends the output of commands agy queued back to agy (host mode). |
| `/agy:cancel [job]` | Stops a running job. |
| `/agy:setup` | Checks that agy is installed and signed in, and which isolation jobs will use. |

You can also ask Claude in plain words, for example "get agy to review this
branch", "ask agy why this test fails" or "have agy write the pull request
description for this change". Claude starts code and review jobs through the
plugin's `agy-rescue` subagent, drafts human-facing prose through the
`agy-writing` skill, and checks agy's quotes and `file:line` claims before
relaying them.

Common options, written for Claude Code. In Codex, name the one you want in
your request:

- `--model` picks the Gemini model: a thinking level (`low`, `medium`,
  `high`, `xhigh`), a family (`neon`), both (`neon-high`), or a full ID from
  `agy models`. Without it, a new job gets the Gemini model mapped to the
  Claude model you are running (see the table below). If it cannot tell, it
  uses the model set in agy itself, and with none set agy picks. A resumed
  job keeps its model. A named family on its own gets Google's default
  level for it (High for Neon, Hydrogen and Helium, Medium for Carbon); any
  other name gets Medium. A level on its own keeps the family of that model, or
  uses Neon. Gemini 4 Argon is retired, so the plugin refuses it (see
  below).
- `--background` returns at once. Check on the job with `/agy:status`.
- `--isolation container|host` overrides the isolation that `/agy:setup`
  reported.
- `--read-dir <path>` lets agy read one more directory, such as a sibling
  repository. Repeat it for several. What agy reads there goes to Google too.
  In Codex, name each directory you want agy to read in your request.
- `--web` lets agy run its `search_web` tool, for example to check a public
  API's documentation. Searches are off without it. The result lists each
  query. agy cannot fetch pages, so check any URL it cites. Queries go to
  Google, and a prompt injection in the repository could put repository
  content in one.
- Reviews also take instructions on what to check: text after the flags, or
  `--instructions-file <path>`.

Reviews and plans are read-only. A task's changes stay in the job's copy
until you run `/agy:apply`, which refuses if the same files changed in your
checkout meanwhile, or if the changes touch files that tools load or run by
themselves (pass `--allow-control-files` once you have read them).

### Which Gemini model to pick

`--model` also takes any full model ID that `agy models` lists, such as
`gemini-4-neon-medium`.

**What Google says each model is for.** The names are chemical elements
and do not show an order.

| Model | Google's description | Thinking levels (Google's default in bold) |
| --- | --- | --- |
| Neon | Complex coding, analytical reasoning and production enterprise workflows; frontier reasoning at speed | Low, Medium, **High**, XHigh |
| Hydrogen | A general-purpose model for speed and everyday work: coding, tool-using agents, parallel subagents | Low, Medium, **High**, XHigh |
| Carbon | Google's strongest reasoning model, for the hardest long-running work: architecture, root-cause debugging, security audits. It spends more thinking per turn | Low, **Medium**, High |

`agy models` lists XHigh as "Extra High". On a Gemini Enterprise seat on
13 December 2026, with agy 1.5.30, Neon XHigh answered, and `agy models`
listed no XHigh for Hydrogen.

**Gemini 4 Argon is retired.** Google deprecated it, and from 15 December
2026 runs requests for it on Gemini 4 Carbon at Carbon's prices
(https://aistudio.google.com/docs/deprecations). Carbon is the slowest
model here, so the plugin refuses `--model argon` and any `gemini-4-argon`
ID instead of letting a quick job run there. Use Neon for speed, as Google
recommends, or Carbon for the hardest work.

**The plugin's defaults.** Without `--model`, a new job maps the calling
Claude model to a Gemini model at Google's default level: Haiku and Sonnet
get `gemini-4-hydrogen-high`, Opus and Fable `gemini-4-neon-high`. The
mapping is our own choice, from the scores and review times below, not a
claim by Google or Anthropic.

| Gemini family | Nearest Claude | Scores | A review here took | Use it for |
| --- | --- | --- | --- | --- |
| Hydrogen | Sonnet 5.5 | Index 51 at High. Sonnet scores 42 at high, 50 at XHigh. | about 1 min at Medium, 2 at High | Quick second opinions and most reviews |
| Neon | Opus 5.5 | Index 55 at Medium, 60 at High. Opus scores 52 at high, 57 at XHigh. | about 2 min at Medium, 5 at High | Reviews where depth matters more than waiting |
| Carbon | Between Opus 5.5 and Fable 5.2 | Index 60 at High; Fable scores 62 at High and XHigh. | median 5 to 10 min, longest 13 min 20 s | Hard, long-running tasks in the background |

- Hydrogen High scores 51 on the index, against 36 for Haiku 5.5 at Max.
- No Gemini 4 model reaches Fable 5.2 at Max (65).
- "Index" is the Artificial Analysis Intelligence Index v5, read on
  20 November 2026. Review times are from this plugin on one seat and
  measure speed only, not review quality; the detail is in
  [NOTES.md](NOTES.md).

**Carbon is opt-in.** Google reserves Carbon for the hardest work, and it
is the slowest model here. Use `--model carbon` with `--background` when a
hard task is worth a wait of ten minutes or more.

**Long turns.** agy 1.5.10 raised its stream idle timeout from 5 to 10
minutes, and agy 1.5.26 restored it to 5 minutes so turns do not stall behind
6-minute corporate proxies. The plugin's own stall timer allows 330 seconds without
progress, just over agy's 300. The plugin requires agy 1.5.28 or later (for the
5-minute timeout, PreToolUse deny fixes, atomic token writes and fast-fail quota
handling). A turn that stays silent longer
is cancelled and retried, and Carbon still stalls at times (agy issue
[1402](https://github.com/google-antigravity/antigravity-cli/issues/1402)).

Sources:

- Google's model guides, such as
  https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/guides/gemini-4-neon
  and https://aistudio.google.com/docs/thinking
- Google's model cards, such as
  https://deepmind.google/models/model-cards/gemini-4-neon/
- https://antigravity.google/docs/models/
- Artificial Analysis model pages, such as
  https://artificialanalysis.ai/models/gemini-4-neon and
  https://artificialanalysis.ai/models/claude-opus-5-5

## How agy is contained

- **Container mode** (Docker or Colima): `agy` runs inside a Linux container with access only to the job's repository copy, mounted job data, plugin files, and `--read-dir` paths. The host home and Keychain stay unmounted. Each job gets a `0600` token copy and project settings in its private `HOME`; the token copy is deleted when each round ends.
- **Host mode** (no container): agy runs in a git worktree under a tool
  policy hook and, on macOS, a `sandbox-exec` write sandbox. Shell commands
  outside a short read-only allow-list are queued. Claude Code or Codex can run
  them under its normal permission checks and resume the job with the output.
- In both modes a hook refuses agy's built-in web search, browser, Model
  Context Protocol (MCP) and subagent tools, except web search in a job
  started with `--web`. This controls agy's tools, not the network: in a
  container agy may still run `curl` to reach any site.
- In both modes agy still reaches Google over the network, and the
  repository content goes to Google for the review.

The [plugin README](plugins/agy/README.md) has the full detail: the
containment model and its limits, stall handling, failure classes and exit
codes, and known problems.

## More

- [`plugins/agy/README.md`](plugins/agy/README.md): full reference for the
  plugin.
- [`plugins/agy/docs/gemini-enterprise.md`](plugins/agy/docs/gemini-enterprise.md):
  what an organisation needs before agy works with a Gemini Enterprise
  licence.
- [`NOTES.md`](NOTES.md): how agy was observed to behave, and open
  questions.
- [`containers/`](containers): the image and the sign-in script. The design
  follows Matt Pocock's [Sandcastle](https://github.com/mattpocock/sandcastle).

The repository was called `aberoham/agy-cc`, then
`aberoham/contained-antigravity-for-claude-code`, until November 2026. GitHub
redirects the old names.

## Development

Try a local checkout with `claude --plugin-dir plugins/agy`.

Development tools come from the `dev` group in `pyproject.toml`, locked in
`uv.lock`, so CI, prek and your machine run the same versions. Set up prek
once per clone, and it runs ruff, ty, zizmor and the fast structure tests on
each commit:

```
uv run --only-group dev prek install
```

Checks, matching CI:

```
uv run --locked --only-group dev ruff check plugins tests
uv run --locked --only-group dev ruff format --check plugins tests
uv run --locked --only-group dev --isolated --python 3.13 ty check plugins tests
uv run --locked --only-group dev --python 3.13 pytest -q
```

To test on the oldest supported Python, run
`uv run --locked --only-group dev --isolated --python 3.9 pytest -q`;
`--isolated` leaves the project's Python 3.13 `.venv` alone.

[`AGENTS.md`](AGENTS.md) has the contributor rules for people and agents,
including which tests to scope during edits and which must run before a
pull request.

Before a pull request that changes how the companion drives agy, run
`scripts/live-smoke.sh --apply` on a machine where agy
is signed in. It checks the companion's commands against the real agy.

## Licence

Apache License 2.0. See [NOTICE](NOTICE) for the parts adapted from OpenAI's
codex-plugin-cc.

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
