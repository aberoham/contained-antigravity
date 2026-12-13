"""Fail when a document claims containment the plugin does not provide.

A security claim that overstates the boundary fails in the worst direction, so
the known false claims get a check rather than a habit. The idea comes from
yuting0624/antigravity-for-claude-code (`tests/check-sandbox-claims.py`).

Each rule is judged per sentence and per pair of adjacent sentences, after
joining wrapped lines: a sentence alone misses a claim split across two, and a
pair alone lets a correct neighbour's negation excuse a wrong sentence. A
negation anywhere in a sentence excuses it, and a claim spread over three
sentences gets through; this guards against drift and does not replace
reading the prose.

NOTES.md and CHANGELOG.md are records of what was observed or changed, so
they are not checked.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from conftest import REPO

PLUGIN = REPO / "plugins" / "agy"
DOCS = sorted(
    {
        REPO / "README.md",
        REPO / "AGENTS.md",
        *PLUGIN.glob("*.md"),
        *PLUGIN.glob("docs/*.md"),
        *PLUGIN.glob("commands/*.md"),
        *PLUGIN.glob("agents/*.md"),
        *PLUGIN.glob("skills/*/SKILL.md"),
        *PLUGIN.glob("codex-skills/*/SKILL.md"),
    }
)

NEGATION = re.compile(r"\bnot\b|n't\b|\bnever\b|\bno longer\b|\brather than\b|\bwithout\b", re.I)

# Each rule: the reason shown on failure, and patterns that must all match
# the text, in any order, with no negation present.
RULES = [
    (
        "agy's --sandbox flag restricts terminal commands only and is not containment",
        [r"--sandbox\b", r"contain|isolat|confin|protect"],
    ),
    (
        "host isolation is not sandboxed; the plugin as a whole is not either",
        [r"\bsandboxed\b"],
    ),
    (
        "host read-only jobs are enforced by the tool hook, not by the operating system",
        [r"\bhost\b", r"read-only", r"operating[- ]system|\bOS\b|sandbox-exec", r"enforc|guarantee|block"],
    ),
    (
        "the container keeps network access, because agy must reach Google",
        [
            r"\bcontainer",
            r"no network|offline|network (?:is |are )?(?:blocked|disabled|cut|isolated)|"
            r"(?:cannot|can't) reach (?:the )?(?:network|internet|any site)",
        ],
    ),
]


def sentences(text: str) -> list[tuple[int, str]]:
    """Join wrapped lines into paragraphs, then split into numbered sentences."""
    paragraphs: list[tuple[int, str]] = []
    lines: list[str] = []
    start = 1
    for number, line in enumerate([*text.splitlines(), ""], 1):
        if line.strip():
            if not lines:
                start = number
            lines.append(line.strip())
        elif lines:
            paragraphs.append((start, " ".join(lines)))
            lines = []
    return [
        (start, part)
        for start, paragraph in paragraphs
        for part in re.split(r"(?<=[.!?])\s+", paragraph)
        if part.strip()
    ]


def broken_rule(text: str) -> str | None:
    if NEGATION.search(text):
        return None
    for reason, patterns in RULES:
        if all(re.search(pattern, text, re.I) for pattern in patterns):
            return reason
    return None


def overclaims(text: str) -> list[str]:
    found = []
    parts = sentences(text)
    pairs = [(number, f"{first} {second}") for (number, first), (_, second) in zip(parts, parts[1:])]
    for number, sentence in [*parts, *pairs]:
        reason = broken_rule(sentence)
        if reason:
            found.append(f"line {number}: {reason}: {sentence[:160]}")
    return found


@pytest.mark.parametrize("path", DOCS, ids=lambda p: str(p.relative_to(REPO)))
def test_document_makes_no_containment_overclaim(path: Path):
    assert overclaims(path.read_text(encoding="utf-8")) == []


@pytest.mark.parametrize(
    "text",
    [
        "Pass --sandbox for containment.",
        "Run it with --sandbox.\nThat isolates the agent from your files.",
        "Contained Antigravity is a sandboxed plugin for agy.",
        "In host mode, read-only jobs are enforced by sandbox-exec.",
        "The container has no network, so a prompt injection cannot send anything out.",
        "agy reviews code. The container cannot reach the internet.",
    ],
)
def test_overclaims_are_caught(text):
    assert overclaims(text)


@pytest.mark.parametrize(
    "text",
    [
        "agy's --sandbox flag does not contain the agent.",
        "Host read-only enforcement is hook-based rather than an operating-system guarantee.",
        "This controls agy's tools, not the network: in a container agy may still run curl.",
        "Isolation is optional.\nThe container is the boundary.",
    ],
)
def test_accurate_statements_pass(text):
    assert overclaims(text) == []
