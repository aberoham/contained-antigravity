"""Resolve the Google grounding redirect links that agy cites after a web search.

agy's search_web tool returns Gemini grounding results, and agy cites each
source as a vertexaisearch.cloud.google.com/grounding-api-redirect/ link whose
target it never sees. Each link answers a HEAD request with a redirect to the
source page. Only the Location header is read: the plugin contacts Google's
redirect service, which agy already used, and never the cited site.
"""

from __future__ import annotations

import re
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Optional
from urllib.parse import urlsplit

REDIRECT_LINK = re.compile(r"https://vertexaisearch\.cloud\.google\.com/grounding-api-redirect/[A-Za-z0-9_\-]+=*")
MAX_LINKS = 200
TIMEOUT_SECONDS = 10
WORKERS = 8

Resolver = Callable[[str], Optional[str]]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Stops urllib following a redirect, so the 3xx arrives as an HTTPError carrying Location."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _location(url: str) -> str | None:
    """The redirect target of one grounding link, or None when it does not redirect to a web page."""
    opener = urllib.request.build_opener(_NoRedirect)
    # resolve() passes only REDIRECT_LINK matches, which are https URLs on Google's host.
    request = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "agy-cc"})  # noqa: S310
    try:
        with opener.open(request, timeout=TIMEOUT_SECONDS):
            return None
    except urllib.error.HTTPError as error:
        target = error.headers.get("Location") if 300 <= error.code < 400 else None
    except (OSError, ValueError):
        return None
    if not target or urlsplit(target).scheme not in ("http", "https"):
        return None
    return target


def links_in(text: str) -> list[str]:
    """The distinct grounding redirect links in text, in order of first appearance."""
    return list(dict.fromkeys(REDIRECT_LINK.findall(text or "")))


def resolve(text: str, resolver: Resolver = _location) -> dict[str, str | None]:
    """Map each grounding link in text to its target, with None for a link that did not resolve.

    Links beyond MAX_LINKS are left out, so they stay as redirect links in the result.
    """
    links = links_in(text)[:MAX_LINKS]
    if not links:
        return {}

    def attempt(link: str) -> str | None:
        # A live run of 41 links lost one to a transient failure that a second request resolved.
        return resolver(link) or resolver(link)

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        return dict(zip(links, pool.map(attempt, links)))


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
