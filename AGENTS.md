# AGENTS.md

Repository guidance for coding and review agents working on `contained-antigravity`.

## Runtime and portability constraints

- `plugins/agy` runs on Python 3.9 or later using the standard library only (including macOS Command Line Tools `/usr/bin/python3`). Do not import third-party packages under `plugins/agy/` and keep `from __future__ import annotations` in Python modules.
- `plugins/agy` drops into external plugin marketplaces unchanged (`tests/test_plugin_structure.py`):
  - Do not add `version` fields to `plugins/agy/.claude-plugin/plugin.json` or `.claude-plugin/marketplace.json`, and keep `description` and `author` identical in both files.
  - Quote any YAML Ain't Markup Language (YAML) frontmatter scalar containing `: ` across `agents/*.md`, `commands/*.md` and `skills/*/SKILL.md` (standard-library tests validate frontmatter without PyYAML).
  - Every `plugins/agy/skills/*/SKILL.md` requires a `description` frontmatter field and a `## Gotchas` heading.

## Development setup and checks

Development tool versions live in one place: the `dev` group in `pyproject.toml`, locked in `uv.lock`. CI, prek and the commands below all run those versions, and Dependabot proposes updates (with a seven-day cooldown) for them and for the GitHub Actions, which the workflow pins to full commit hashes. Do not pin a tool version anywhere else. The one exception is the uv inside the container image, which `containers/Dockerfile` pins by image digest and Dependabot updates.

Set up once per clone:

```text
uv run --only-group dev prek install
```

prek then runs on each commit: ruff (fixing and formatting), ty, zizmor on `.github/`, standard file checks, and the plugin structure, shell-quoting and documentation claim tests. Run every hook with `uv run --only-group dev prek run --all-files`.

Continuous Integration (CI) in `.github/workflows/ci.yml` runs a matrix of `ubuntu-latest` and `macos-latest` across Python `3.9` and `3.13`, plus a zizmor audit of the workflows. The macOS cells run on the maintainer's own runner when the repository variable `MAC_RUNNER` holds its label and the run is the maintainer's own push or pull request; forks, bots and a run without the variable use GitHub's `macos-latest`. It skips pull requests and pushes that change only documents no check reads (`CHANGELOG.md`, `NOTES.md` and the root `NOTICE`). Both READMEs, `AGENTS.md` and the Markdown under `plugins/agy/` are read by `tests/test_doc_claims.py`, which fails when a sentence about containment (agy's `--sandbox` flag, "sandboxed", the container and the network, host read-only jobs and the operating system) is not in `tests/fixtures/approved-containment-wording.txt`; check a new or edited sentence against the code before adding it. The structure checks also test the Markdown under `plugins/agy/commands`, `agents`, `skills` and `codex-skills`, both `LICENSE` files and `plugins/agy/NOTICE`, so all of these documents still run CI. CI's commands are below; `MATRIX_PYTHON` is the cell's Python, `3.9` or `3.13`:

```text
uv run --locked --only-group dev ruff check plugins tests
uv run --locked --only-group dev ruff format --check plugins tests
uv run --locked --only-group dev --isolated --python 3.13 ty check plugins tests
uv run --locked --only-group dev --python "$MATRIX_PYTHON" pytest -q
```

Locally, run the last line as `uv run --locked --only-group dev --python 3.13 pytest -q`, and on the oldest supported Python as `uv run --locked --only-group dev --isolated --python 3.9 pytest -q`. The dev group selects pytest 8.4 there, because pytest 9 needs Python 3.10, and `--isolated` keeps the run out of the project's `.venv`, which other commands and prek use with Python 3.13 (`.python-version`). Swapping that environment's Python while a suite runs from it breaks the run.

- **Scope iterative test runs.** Unscoped `pytest` exercises real stall, session-expiry and process-termination timers, macOS `sandbox-exec`, and a Docker image build in `tests/test_real_container.py`. During iterative edits and review passes, run targeted files or `-k` filters:
  - Structure, shell-quoting and documentation claim checks: `uv run --only-group dev pytest -q tests/test_plugin_structure.py tests/test_shell_snippets.py tests/test_doc_claims.py`
  - Companion and prompt checks: `uv run --only-group dev pytest -q tests/test_companion.py tests/test_review_refs.py tests/test_failure.py`
- **Never run `tests/test_real_container.py` in two processes at once.** Its module fixture runs `docker image prune --force --filter label=contained-antigravity.image=test`, and Docker fails concurrent prune calls with `a prune operation is already running`. Run the full suite (including `test_real_container.py`) once serially before opening or merging a pull request.
- **Keep external review passes fast.** When running `codex exec -s read-only` (or another review agent) over a diff here, tell it in the prompt to run targeted test files rather than the unscoped suite, and do not run `test_real_container.py` on the host at the same time.

## Versions and the changelog

How each client picks up a change decides the rule:

- Claude Code installs record the commit they came from and update from `main`, so they need no version number. Keep `version` out of the Claude manifests (see above).
- Codex installs from GitHub check the marketplace for new commits when a session starts and reinstall the plugin when there are any, whatever its version.
- Codex installs from a local marketplace, such as a development checkout added with `codex plugin marketplace add .`, refresh their copy only when the `version` in `plugins/agy/.codex-plugin/plugin.json` changes.

So every pull request that changes shipped plugin files (anything under `plugins/agy/` except its `README.md`) bumps that version: the patch number for fixes, the minor number for new features or breaking changes while the version is below 1.0. It also adds its `CHANGELOG.md` entries under a new heading `## <version> (<merge date, YYYY-MM-DD>)`. The `version bump` CI job (`scripts/check-version-bump.sh`) fails a pull request that changes plugin files without both. A pull request that changes only tests, CI or documents adds no version. If two open pull requests bump to the same number, the second to merge rebases and takes the next one; the same job runs on each push to `main` and fails if a merge slipped through without a higher version.

From 0.4.0 on, versions get no release tags or GitHub releases (0.3.0 was the last); the changelog and the manifest version are the record. Before a pull request that changes how the companion drives agy, run `scripts/live-smoke.sh --apply` on a machine where agy is signed in.

## Multi-round job invariants (`agy_companion.py`, `agylib/`)

Whenever changing flags, prompts, permissions, mounts or result rendering for `task`, trace all four round paths in both `container` and `host` isolation:

1. **Fresh writable `task`:** `writable=True`, `mode="accept-edits"`, working copy writable, patch exported on completion (`has_changes` gates the `/agy:apply` next-step hint in `render.py`, while `cmd_apply` itself reads `changes.patch`).
2. **Fresh read-only `task --read-only`:** `writable=False`, `mode=None`, read-only prompt contract (`READ_ONLY_TASK_ROLE` / `READ_ONLY_FINAL_REPORT`), no export container. Workspace writes are blocked by a read-only bind mount in `container` mode and by the `PreToolUse` hook policy in `host` mode (`sandbox-exec` in host mode still lists the worktree in `writable_paths`, so host read-only enforcement is hook-based rather than an operating-system guarantee).
3. **Follow-up `task --resume-last`:**
   - Round permissions come from `bool(job["writable"]) and not job.get("read_only_round")` in both `policy_for()` and `JobRunner._command()` (so a `--read-only` follow-up on a writable job drops `--mode accept-edits`, while `job["writable"]` stays `True` so earlier edits remain exportable).
   - A job started with `writable=False` stays read-only for life; resuming it without `--read-only` must fail fast with exit 2 (`UsageError`).
   - Follow-ups validate and persist newly passed `--read-dir` paths, reject conflicting explicit `--isolation` flags, and run `unreachable_names`.
4. **Approval `resume`:** keeps the interrupted round's `read_only_round` and `isolation`, retains existing `read_dirs` that still exist (dropping deleted ones with a note, revalidating survivors against protected paths in `container` mode, and merging any newly passed `--read-dir` directories), requires non-empty `results` or `--note`, and branches on `args.results_file is not None` so an empty results file accompanied by `--note` (such as `git diff --quiet`) still uses `prompts/resume-with-results.md` while a note-only resume states that the queued commands were not run.

For container mounts (`--read-dir`), `_resolve_read_dirs()` verifies that each directory exists and `container.overlaps_protected()` refuses paths overlapping the configured sign-in directories (`~/.gemini/antigravity-cli`, `~/.gemini/agy-container-home` or `AGY_CONTAINER_HOME`) or plugin state directory (`state_root()`), including parent directories such as `~` or `~/.claude`. Under Colima's default macOS configuration, only `$HOME` is shared into the virtual machine, so container-mounted directories must sit under `$HOME` rather than `/tmp` or `/var/folders`.

## Container image and agy updates

- `containers/Dockerfile` builds only the base image (certificates, uv, the user), tagged by `container.base_image_name()` as the image's tag plus `-base`. The agy layer has one definition, `AGY_LAYER` in `agylib/container.py`, which `containers/build.sh` (through `build_cli()`) and job starts both use. Installed plugins ship only `plugins/agy/`, so nothing at job time may read `containers/`.
- `container.refresh_image()` runs only from `refresh_container_image()` in the two job-start paths (`choose_isolation()` for fresh jobs, `continue_job()` for follow-ups and approval resumes), never from `report()`, `unavailable_reason()` or `/agy:setup`. It never fails a job; `unavailable_reason()` still refuses an image below `MIN_VERSION`. It does nothing when the job could not run in a container anyway (no sign-in to copy, a state directory the container cannot write), so an auto-isolation job that falls back to host mode never waits for a build.
- A new image is tagged only after its agy runs and meets `MIN_VERSION`. The whole refresh, the lock wait included, stays within `REFRESH_SECONDS`, because `--wait-seconds` counts from the command's start (`args.started`). Only a successful or timed-out build that leaves the image short of the host's version, or a base image docker confirms is missing, is remembered and skipped for `RETRY_SECONDS`; any other failure, and any image below the minimum, is retried by the next job. An image whose version cannot be read is never rebuilt, so a slow probe never downloads agy. `image_version()` keeps only successful probes, and `main()` clears them per command.

## Claude Code command, agent and prompt rules

- **`allowed-tools` in `commands/*.md` pre-approves matching calls for the turn**, and every command that prints a job's result puts agy's text into that turn. Never list bare `Bash`, `Bash(python3:*)` or `Bash(git:*)`: they pre-approve `python3 -c ...`, a queued `python3 -m unittest` over files agy edited, and `git -c alias.x='!...' x`. Approve the companion only, as `Bash(python3 "${CLAUDE_PLUGIN_ROOT}/scripts/agy_companion.py" *)` (Claude Code expands the variable in the rule and in the body), and the exact git forms a command's own steps use (`git status --short *`, `git diff --shortstat *`, `git show *`, `git diff --stat`). `tests/test_plugin_structure.py` fails a broader rule. `resume.md` keeps `Read, Write` only, because its turn runs queued commands.
- **`$ARGUMENTS` expands textually across `commands/*.md` before the model sees the prompt.** Never put literal `$ARGUMENTS` inside `--raw "$ARGUMENTS"` in model-constructed command blocks (`review.md`, `adversarial-review.md`, `plan.md`), because quotes in user arguments break shell quoting. Parse and quote flags individually (`<QUOTED_FLAGS>`) and pass free-form text as one positional argument after `--` (`-- "<ESCAPED_...>"`).
- **`--raw` fallback parsing (`_split_prose_preserving_quotes`).** Inline `!` commands (`status.md`, `result.md`, `apply.md`, `cancel.md`) still use `--raw`, which protects unquoted prose apostrophes before shell splitting and falls back to `_split_prose_preserving_quotes` for incomplete quoting. Any change to that fallback must preserve `#` issue references (`#91`), backslashes (`C:\temp`), inline JavaScript Object Notation (JSON) quotes (`{"id":"1"}`), quoted paths containing spaces, and prose apostrophes.
- **Prompt templates (`plugins/agy/prompts/*.md`).** `template()` renders `{{PLACEHOLDER}}` tokens in a single regex pass so user input containing literal `{{...}}` text is never expanded. Place `<repository_context>` blocks before `<reviewer_instructions>`, `<grounding_rules>` and output contracts. Preserve test-pinned contracts (`cannot-review`, `Cannot review: `, and ``Paths and lines are as of <head>; read a file with `git show <head>:<path>`.``).
