"""Google grounding redirect links in agy's replies are resolved to their source address."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from agylib import citations, render

LINK = "https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQ"
A, B, C = LINK + "Aa1", LINK + "Bb-2==", LINK + "Cc_3"
JOB = {"id": "task-1", "kind": "task", "status": "completed"}


class Handler(BaseHTTPRequestHandler):
    def do_HEAD(self) -> None:  # noqa: N802
        targets = {
            "/docs": "https://docs.example.com/intro.html",
            "/script": "javascript:alert(1)",
            "/empty": "",
            "/nohost": "https:///path",
            "/control": "https://a.example/\x1bX",
        }
        if self.path not in targets:
            self.send_response(200)
        else:
            self.send_response(302)
            if targets[self.path]:
                self.send_header("Location", targets[self.path])
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        pass


@pytest.fixture
def server():
    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def test_location_reads_the_redirect_without_following_it(server):
    assert citations._location(server + "/docs") == "https://docs.example.com/intro.html"


@pytest.mark.parametrize("path", ["/page", "/script", "/empty", "/nohost", "/control"])
def test_location_refuses_non_redirects_and_non_web_targets(server, path):
    assert citations._location(server + path) is None


def test_location_returns_none_when_the_service_is_unreachable():
    assert citations._location("http://127.0.0.1:9/") is None


def test_only_google_grounding_links_are_resolved_once_each():
    text = f"See [docs]({A}) and {A}, then {B}. Not https://example.com/grounding-api-redirect/x."
    seen: list[str] = []

    def resolver(url: str) -> str | None:
        seen.append(url)
        return {A: "https://a.example/"}.get(url)

    assert citations.resolve(text, resolver) == {A: "https://a.example/", B: None}
    assert sorted(seen) == [A, B, B]  # an unresolved link is tried twice
    assert citations.resolve("no links", resolver) == {}


def test_links_past_the_cap_are_left_alone():
    text = " ".join(f"{LINK}x{i}" for i in range(citations.MAX_LINKS + 5))
    resolved = citations.resolve(text, lambda url: "https://ok.example/")
    assert len(resolved) == citations.MAX_LINKS


def test_the_result_shows_source_addresses_and_flags_unresolved_links():
    stored = {"response": f"Intro [1]({A}). Pricing {B}. Old {C}.", "cited_links": {A: "https://a.example/x", B: None}}
    text = render.result_text(JOB, stored)
    assert "Intro [1](https://a.example/x)." in text and A not in text
    assert f"Pricing {B}." in text and f"Old {C}." in text
    assert "Cited links: 1 of 3 Google grounding redirect links were resolved" in text
    assert "treat them as unverified" in text


def test_a_result_with_every_link_resolved_has_no_unverified_line():
    stored = {"response": f"See {A}", "cited_links": {A: "https://a.example/"}}
    text = render.result_text(JOB, stored)
    assert "1 of 1" in text and "unverified" not in text


def test_a_result_without_grounding_links_is_unchanged():
    assert "Cited links" not in render.result_text(JOB, {"response": "See https://example.com/"})


def test_base64_padding_is_part_of_the_link():
    padded = LINK + "Pad=="
    stored = {"response": f"See [x]({padded}).", "cited_links": citations.resolve(padded, lambda url: url + "#ok")}
    assert "See [x](" + padded + "#ok)." in render.result_text(JOB, stored)


def test_a_failing_resolver_leaves_links_unresolved():
    def boom(url: str) -> str | None:
        raise RuntimeError("bad status line")

    assert citations.resolve(A, boom) == {A: None}


def test_the_batch_stops_at_its_budget():
    import time

    release = threading.Event()

    def hang(url: str) -> str | None:
        release.wait(5)
        return "https://late.example/"

    started = time.monotonic()
    assert citations.resolve(A, hang, budget=0.2) == {A: None}
    assert time.monotonic() - started < 2
    release.set()


def test_links_only_in_a_structured_review_are_rewritten():
    job = {"id": "review-1", "kind": "review", "status": "completed"}
    review = {"verdict": "approve", "summary": f"See {A}", "findings": [], "next_steps": []}
    text = render.result_text(job, {"response": "", "review": review, "cited_links": {A: "https://a.example/"}})
    assert A not in text and "https://a.example/" in text


def test_a_resolved_address_survives_read_only_path_rewriting():
    job = dict(JOB, worktree="/wt", repo_root="/repo", target={"head_commit": "abc"})
    stored = {"response": f"Source {A}", "cited_links": {A: "https://x.example/?path=/repo/docs&w=/wt"}}
    assert "https://x.example/?path=/repo/docs&w=/wt" in render.result_text(job, stored)


def test_a_job_without_web_never_resolves_links(companion):
    proc = companion.run("task", "--no-os-sandbox", "--read-only", "look", scenario="cited")
    stored = json.loads((companion.job_dir(companion.job()["id"]) / "result.json").read_text())
    assert "cited_links" not in stored
    assert LINK + "fake==" in proc.stdout and "Cited links" not in proc.stdout


@pytest.mark.parametrize(
    "target", ["https://:443/path", "https://a.example/x\ny", "https://a.example/\u2028", "https://a.example/ x"]
)
def test_an_address_that_would_break_a_line_is_refused(target):
    assert not citations._is_web_address(target)


def test_no_lookup_starts_after_the_budget():
    import time

    started: list[str] = []

    def slow(url: str) -> str | None:
        started.append(url)
        time.sleep(0.3)
        return None

    text = " ".join(f"{LINK}n{i}" for i in range(citations.WORKERS * 4))
    citations.resolve(text, slow, budget=0.1)
    time.sleep(0.8)
    assert len(started) == citations.WORKERS
