"""How --model, the calling Claude model and agy's settings pick the Gemini model."""

from __future__ import annotations

import json

import pytest
from agylib import agybin

NEON_MEDIUM = {"model": "Gemini 4 Neon (Medium)"}


@pytest.mark.parametrize(
    ("name", "caller", "settings", "expected"),
    [
        (None, None, {}, None),
        (None, None, NEON_MEDIUM, "gemini-4-neon-medium"),
        (None, None, {"model": "Gemini Neon (Medium)"}, "gemini-4-neon-medium"),
        (None, None, {"model": "Gemini Carbon (High)"}, "gemini-4-carbon-high"),
        (None, None, {"model": "Gemini Hydrogen (Low)"}, "gemini-4-hydrogen-low"),
        (None, None, {"model": "Gemini Argon (Medium)"}, "gemini-4-argon-medium"),
        (None, None, {"model": "Gemini Helium (High)"}, "gemini-helium-high"),
        (None, None, {"model": "Gemini Helium (Extra High)"}, "gemini-helium-xhigh"),
        (None, None, {"model": "Gemini Helium (Extra)"}, "gemini-helium-xhigh"),
        (None, None, {"model": "Gemini 4 Neon (Extra High)"}, "gemini-4-neon-xhigh"),
        (None, None, {"model": "Gemini 4 Neon (XHigh)"}, "gemini-4-neon-xhigh"),
        (None, None, {"model": "Gemini 3.8 Flash (High)"}, "gemini-3.8-flash-high"),
        (None, None, {"model": "Orchestrator"}, None),
        (None, None, {"model": "Gemini Not A Model (High)"}, None),
        (None, None, {"model": "Gemini Flash (High)"}, None),
        (None, "claude-haiku-5-5", NEON_MEDIUM, "gemini-4-hydrogen-high"),
        (None, "claude-sonnet-5-5", {}, "gemini-4-hydrogen-high"),
        (None, "claude-opus-5-5[1m]", {}, "gemini-4-neon-high"),
        (None, "claude-fable-5-2", {}, "gemini-4-neon-high"),
        (None, "gpt-6", NEON_MEDIUM, "gemini-4-neon-medium"),
        ("high", None, {}, "gemini-4-neon-high"),
        ("low", "claude-sonnet-5-5", {}, "gemini-4-hydrogen-low"),
        ("xhigh", None, {"model": "Gemini 4 Carbon (High)"}, "gemini-4-carbon-xhigh"),
        ("low", None, {"model": "Gemini 3.8 Flash (High)"}, "gemini-3.8-flash-low"),
        ("low", None, {"model": "Gemini Carbon (High)"}, "gemini-4-carbon-low"),
        ("low", None, {"model": "Gemini Helium (High)"}, "gemini-helium-low"),
        ("high", None, {"model": "Orchestrator"}, "gemini-4-neon-high"),
        ("low", None, {"model": "Gemini Not A Model (High)"}, "gemini-4-neon-low"),
        ("hydrogen", "claude-fable-5-2", {}, "gemini-4-hydrogen-high"),
        ("helium", None, {}, "gemini-helium-high"),
        ("helium-xhigh", None, {}, "gemini-helium-xhigh"),
        ("Helium-Low", None, {}, "gemini-helium-low"),
        ("carbon-low", None, {}, "gemini-4-carbon-low"),
        ("carbon", None, {}, "gemini-4-carbon-medium"),
        ("gemini-3.1-pro-high", "claude-opus-5-5", {}, "gemini-3.1-pro-high"),
        ("neon-max", None, {}, "neon-max"),
        ("neon-", None, {}, "neon-"),
        ("Neon", None, {}, "gemini-4-neon-high"),
        ("Neon-High", None, {}, "gemini-4-neon-high"),
        ("XHigh", "claude-sonnet-5-5", {}, "gemini-4-hydrogen-xhigh"),
        ("High", None, {}, "gemini-4-neon-high"),
        ("unknown", None, {}, "gemini-4-unknown-medium"),
        (None, "octopus-opus-1", {"model": "Gemini 4 Hydrogen (Low)"}, "gemini-4-hydrogen-low"),
        (None, " Claude-Opus-5-5 ", {}, "gemini-4-neon-high"),
    ],
)
def test_resolve_model(name, caller, settings, expected):
    assert agybin.resolve_model(name, caller=caller, settings=settings) == expected


@pytest.mark.parametrize(
    ("current", "expected"),
    [
        ("gemini-4-carbon-low", "gemini-4-carbon-high"),
        ("gemini-helium-low", "gemini-helium-high"),
        ("gemini-3.1-pro-low", "gemini-3.1-pro-high"),
        ("gemini-pro-orchestrator", "gemini-4-neon-high"),
    ],
)
def test_a_level_on_resume_keeps_the_job_family(current, expected):
    assert agybin.resolve_model("high", caller="claude-opus-5-5", current=current) == expected


def test_an_unreplaced_placeholder_falls_back_to_agy_settings():
    assert agybin.resolve_model(None, caller="<your model ID>", settings=NEON_MEDIUM) == "gemini-4-neon-medium"


def test_no_model_flag_when_agy_chooses(tmp_path):
    argv = agybin.build_command(tmp_path / "agy", model=None, mode=None, log_file=tmp_path / "log")
    assert "--model" not in argv


def test_agy_chooses_and_a_stall_resumes_without_a_model(companion):
    proc = companion.run("task", "--no-os-sandbox", "--stall-seconds", "3", "do it", scenario="stall")
    job = companion.job()
    assert job["status"] == "completed"
    first, second = companion.agy_calls()
    assert "--model" not in first["argv"]
    assert "--model" not in second["argv"]
    assert second["argv"][second["argv"].index("--conversation") + 1] == job["conversation_id"]
    assert job["model"] is None
    status = companion.run("status", job["id"]).stdout
    assert "Model: agy default" in status
    assert "None" not in status
    assert "None" not in proc.stdout


def test_caller_model_picks_the_gemini_model(companion):
    companion.run("task", "--no-os-sandbox", "--caller-model", "claude-sonnet-5-5", "do it")
    (call,) = companion.agy_calls()
    assert call["argv"][call["argv"].index("--model") + 1] == "gemini-4-hydrogen-high"


def test_agy_settings_model_is_the_default(companion, tmp_path):
    settings = tmp_path / "home" / ".gemini" / "antigravity-cli" / "settings.json"
    settings.write_text(json.dumps({"model": "Gemini 4 Hydrogen (Low)"}))
    companion.run("task", "--no-os-sandbox", "do it")
    (call,) = companion.agy_calls()
    assert call["argv"][call["argv"].index("--model") + 1] == "gemini-4-hydrogen-low"


def test_a_container_job_uses_the_container_sign_in_settings(contained, tmp_path):
    host = tmp_path / "home" / ".gemini" / "antigravity-cli" / "settings.json"
    host.write_text(json.dumps(NEON_MEDIUM))
    signin = tmp_path / "container-home" / ".gemini" / "antigravity-cli" / "settings.json"
    signin.write_text(json.dumps({"model": "Gemini 4 Hydrogen (Low)"}))
    contained.run("review", "--model", "high", scenario="review")
    assert contained.job()["model"] == "gemini-4-hydrogen-high"


def test_a_job_that_fails_before_agy_starts_shows_agy_default(companion):
    proc = companion.run("review", "--no-os-sandbox", scenario="auth", check=False)
    job = companion.job()
    assert job["status"] == "failed"
    assert job["model"] is None
    for text in (proc.stdout, companion.run("status").stdout, companion.run("status", job["id"]).stdout):
        assert "agy default" in text
        assert "None" not in text


@pytest.mark.parametrize(
    ("model", "retired"),
    [
        ("gemini-4-argon-medium", True),
        ("Gemini-4-Argon-High", True),
        ("gemini-4-argon", True),
        ("gemini-4-argonaut-high", False),
        ("gemini-4-carbon-medium", False),
        (None, False),
    ],
)
def test_retired_models_are_named(model, retired):
    reason = agybin.retired_model(model) or ""
    assert bool(reason) == retired
    if retired:
        assert "--model neon" in reason and "--model carbon" in reason


@pytest.mark.parametrize(
    "args",
    [
        ("--model", "argon"),
        ("--model", "argon-low"),
        ("--model", "gemini-4-argon-high"),
    ],
)
def test_a_job_on_argon_is_refused_before_agy_runs(companion, args):
    proc = companion.run("task", "--no-os-sandbox", *args, "do it", check=False)
    assert proc.returncode == 2
    assert "Gemini 4 Argon is retired" in proc.stderr
    assert companion.agy_calls() == []


@pytest.mark.parametrize("display_name", ["Gemini 4 Argon (Medium)", "Gemini Argon (Medium)"])
def test_agy_settings_on_argon_are_refused(companion, tmp_path, display_name):
    settings = tmp_path / "home" / ".gemini" / "antigravity-cli" / "settings.json"
    settings.write_text(json.dumps({"model": display_name}))
    proc = companion.run("task", "--no-os-sandbox", "do it", check=False)
    assert proc.returncode == 2 and "--model neon" in proc.stderr
    assert companion.agy_calls() == []


def test_a_job_started_on_argon_must_change_model_to_resume(companion, repo, monkeypatch):
    from agylib import state

    monkeypatch.setenv("AGY_COMPANION_STATE_DIR", companion.env["AGY_COMPANION_STATE_DIR"])
    companion.run("task", "--no-os-sandbox", "--model", "neon", "do it", scenario="reply")
    job = companion.job()
    state.JobStore(repo).update(job["id"], lambda r: r.update({"model": "gemini-4-argon-medium"}))
    before = companion.job()
    refused = companion.run("task", "--no-os-sandbox", "--resume-last", "more", check=False)
    assert refused.returncode == 2 and "Gemini 4 Argon is retired" in refused.stderr
    assert companion.job() == before
    companion.run("task", "--no-os-sandbox", "--resume-last", "--model", "neon", "more", scenario="reply")
    assert companion.job()["model"] == "gemini-4-neon-high"


def test_an_explicit_argon_model_is_refused_before_agy_is_probed(companion):
    # An agy too old to run would fail the version check; the model check comes first.
    proc = companion.run(
        "task", "--no-os-sandbox", "--model", "argon", "do it", check=False, FAKE_HOST_VERSION="1.5.20"
    )
    assert proc.returncode == 2 and "Gemini 4 Argon is retired" in proc.stderr
    assert "1.5.20" not in proc.stderr


@pytest.mark.parametrize("isolation", [(), ("--isolation", "container")])
def test_an_explicit_argon_model_is_refused_before_docker_is_probed(contained, isolation):
    proc = contained.run("review", *isolation, "--model", "gemini-4-argon-high", scenario="review", check=False)
    assert proc.returncode == 2 and "Gemini 4 Argon is retired" in proc.stderr
    assert not contained.docker_calls.exists() or contained.docker_calls.read_text() == ""


def test_an_argon_job_needs_a_named_replacement_on_either_resume(companion, repo, tmp_path, monkeypatch):
    from agylib import state

    monkeypatch.setenv("AGY_COMPANION_STATE_DIR", companion.env["AGY_COMPANION_STATE_DIR"])
    companion.run("task", "--no-os-sandbox", "--model", "neon", "fix the bug", scenario="task")
    job = companion.job()
    state.JobStore(repo).update(job["id"], lambda r: r.update({"model": "gemini-4-argon-medium"}))
    before = companion.job()
    results = tmp_path / "results.txt"
    results.write_text("$ make test\nok\n")
    for args in (
        ("task", "--no-os-sandbox", "--resume-last", "--model", "low", "more"),
        ("resume", job["id"], str(results), "--no-os-sandbox"),
        ("resume", job["id"], str(results), "--no-os-sandbox", "--model", "high"),
        ("resume", job["id"], str(results), "--no-os-sandbox", "--model", "argon"),
    ):
        refused = companion.run(*args, check=False, FAKE_HOST_VERSION="1.5.20")
        assert refused.returncode == 2 and "Gemini 4 Argon is retired" in refused.stderr, args
        assert companion.job() == before
    companion.run("resume", job["id"], str(results), "--no-os-sandbox", "--model", "carbon", scenario="reply")
    assert companion.job()["model"] == "gemini-4-carbon-medium"


def test_setup_reports_a_retired_default_model(companion, tmp_path):
    settings = tmp_path / "home" / ".gemini" / "antigravity-cli" / "settings.json"
    settings.write_text(json.dumps({"model": "Gemini 4 Argon (Medium)"}))
    report = json.loads(companion.run("setup", "--json").stdout)
    assert report["ready"] is False
    assert any("gemini-4-argon-medium" in p and "--model neon" in p for p in report["problems"])


def test_a_job_without_a_model_is_refused_when_agy_now_defaults_to_argon(companion, tmp_path):
    companion.run("task", "--no-os-sandbox", "do it", scenario="reply")
    assert companion.job()["model"] is None
    before = companion.job()
    settings = tmp_path / "home" / ".gemini" / "antigravity-cli" / "settings.json"
    settings.write_text(json.dumps({"model": "Gemini 4 Argon (Medium)"}))
    refused = companion.run("task", "--no-os-sandbox", "--resume-last", "more", check=False)
    assert refused.returncode == 2 and "Gemini 4 Argon is retired" in refused.stderr
    assert companion.job() == before
