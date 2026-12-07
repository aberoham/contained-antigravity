"""Resolve the Google grounding redirect links that agy cites after a web search.

agy's search_web tool returns Gemini grounding results, and agy cites each
source as a vertexaisearch.cloud.google.com/grounding-api-redirect/ link whose
target it never sees. Each link answers a HEAD request with a redirect to the
source page. Only the Location header is read: the plugin contacts Google's
redirect service, which agy already used, and never the cited site.
"""

from __future__ import annotations

import queue
import re
import threading
import time
import urllib.error
import urllib.request
from typing import Callable, Optional
from urllib.parse import urlsplit

REDIRECT_LINK = re.compile(r"https://vertexaisearch\.cloud\.google\.com/grounding-api-redirect/[A-Za-z0-9_\-]+=*")
MAX_LINKS = 200
TIMEOUT_SECONDS = 10
WORKERS = 8
# The whole batch gets this long, so a network fault delays a job's result by at most this much.
BUDGET_SECONDS = 30

Resolver = Callable[[str], Optional[str]]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Stops urllib following a redirect, so the 3xx arrives as an HTTPError carrying Location."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _location(url: str) -> str | None:
    """The redirect target of one grounding link, or None when it does not redirect to a web page."""
    opener = urllib.request.build_opener(_NoRedirect)
    # resolve() passes only REDIRECT_LINK matches, which are https URLs on Google's host.
    request = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "contained-antigravity"})  # noqa: S310
    try:
        with opener.open(request, timeout=TIMEOUT_SECONDS):
            return None
    except urllib.error.HTTPError as error:
        with error:
            target = error.headers.get("Location") if 300 <= error.code < 400 else None
    except (OSError, ValueError):
        return None
    return target if target and _is_web_address(target) else None


def _is_web_address(target: str) -> bool:
    """An http(s) address with a host and no whitespace or control characters, safe to print on one line."""
    if any(char.isspace() or not char.isprintable() for char in target):
        return False
    parts = urlsplit(target)
    return parts.scheme in ("http", "https") and bool(parts.hostname)


def links_in(text: str) -> list[str]:
    """The distinct grounding redirect links in text, in order of first appearance."""
    return list(dict.fromkeys(REDIRECT_LINK.findall(text or "")))


def _attempt(resolver: Resolver, link: str, deadline: float) -> str | None:
    """Two tries at one link; a live run of 41 links lost one to a fault that a retry cleared."""
    for _ in range(2):
        if time.monotonic() >= deadline:
            return None
        try:
            target = resolver(link)
        except Exception:  # noqa: BLE001 - any failure leaves the link unresolved, never fails the job
            target = None
        if target:
            return target
    return None


def resolve(text: str, resolver: Resolver = _location, budget: float = BUDGET_SECONDS) -> dict[str, str | None]:
    """Map each grounding link in text to its target, with None for a link that did not resolve.

    Best effort: links beyond MAX_LINKS, and links still pending when the budget runs out, stay
    unresolved. Worker threads are daemons, so a hung lookup cannot hold the process open.
    """
    links = links_in(text)[:MAX_LINKS]
    results: dict[str, str | None] = dict.fromkeys(links)
    pending: queue.Queue[str] = queue.Queue()
    for link in links:
        pending.put(link)

    deadline = time.monotonic() + budget

    def work() -> None:
        # No lookup or retry starts after the deadline; one already running ends within its socket timeout.
        while time.monotonic() < deadline:
            try:
                link = pending.get_nowait()
            except queue.Empty:
                return
            results[link] = _attempt(resolver, link, deadline)

    threads = [threading.Thread(target=work, daemon=True) for _ in range(min(WORKERS, len(links)))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(max(0.0, deadline - time.monotonic()))
    return dict(results)


def rewrite(text: str, resolved: dict[str, str | None]) -> str:
    """Replace each resolved grounding link in text with its target."""

    def target(match: re.Match[str]) -> str:
        return resolved.get(match.group(0)) or match.group(0)

    return REDIRECT_LINK.sub(target, text)


def summary(text: str, resolved: dict[str, str | None]) -> list[str]:
    """Lines that say how many cited links were resolved and what that does not prove."""
    cited = links_in(text)
    if not cited:
        return []
    done = sum(1 for link in cited if resolved.get(link))
    lines = [
        "",
        f"Cited links: {done} of {len(cited)} Google grounding redirect links were resolved to their "
        "source address. agy did not open these pages, so check that a page says what agy claims.",
    ]
    if done < len(cited):
        lines.append(
            "Links still in vertexaisearch.cloud.google.com/grounding-api-redirect/ form did not resolve; "
            "treat them as unverified."
        )
    return lines
