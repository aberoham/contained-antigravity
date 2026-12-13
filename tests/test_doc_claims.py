"""Fail when a document claims containment the plugin does not provide.

A security claim that overstates the boundary fails in the worst direction, so
the known false claims get a check rather than a habit. The idea comes from
yuting0624/antigravity-for-claude-code (`tests/check-sandbox-claims.py`).

Rules are judged per sentence, after joining wrapped lines, and most also per
pair of adjacent sentences in one paragraph: a sentence alone misses a claim
split across two, and a pair alone lets a correct neighbour's negation excuse
a wrong sentence. A negation word outside the claim's own words excuses the
text, so "cannot reach the internet" is still a claim while "does not mean the
container has no network" is not. A claim spread over three sentences gets
through; this guards against drift and does not replace reading the prose.

NOTES.md and CHANGELOG.md are records of what was observed or changed, so
they are not checked.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import NamedTuple

import pytest
from conftest import REPO

PLUGIN = REPO / "plugins" / "agy"
DOCS = sorted(
    {
        REPO / "README.md",
        REPO / "AGENTS.md",
        *PLUGIN.glob("*.md"),
        *PLUGIN.glob("docs/*.md"),
        *PLUGIN.glob("prompts/*.md"),
        *PLUGIN.glob("commands/*.md"),
        *PLUGIN.glob("agents/*.md"),
        *PLUGIN.glob("skills/*/SKILL.md"),
        *PLUGIN.glob("codex-skills/*/SKILL.md"),
    }
)

NEGATION = re.compile(r"\bnot\b|n't\b|\bnever\b|\bno longer\b|\brather than\b|\bwithout\b", re.I)


class Rule(NamedTuple):
    reason: str
    patterns: tuple[str, ...]  # all must match, in any order
    pairs: bool = True  # also judge adjacent sentences together


RULES = (
    Rule(
        "agy's --sandbox flag restricts terminal commands only and is not containment",
        (r"--sandbox\b", r"\bcontain(?:s|ed|ing|ment)?\b|\bisolat|\bconfin|\bprotect"),
    ),
    Rule(
        "host isolation is not sandboxed; the plugin as a whole is not either",
        (r"\bsandboxed\b",),
    ),
    Rule(
        # Single sentences only: "the hook enforces read-only access" beside a
        # sentence about sandbox-exec is accurate.
        "host read-only jobs are enforced by the tool hook, not by the operating system",
        (r"\bhost\b", r"read-only", r"operating[- ]system|\bOS\b|sandbox-exec", r"\benforc|\bguarantee|\bblock"),
        pairs=False,
    ),
    Rule(
        "the container keeps network access, because agy must reach Google",
        (
            r"\bcontainer",
            r"\bno network\b(?! (?:restriction|limit|filter))|\boffline\b|\bwithout (?:any )?network"
            r"|\bnetwork (?:is |are )?(?:blocked|disabled|cut off|isolated)"
            r"|(?:cannot|can't|can not) reach (?:the )?(?:network|internet|any site)",
        ),
    ),
)


def paragraphs(text: str) -> list[list[tuple[int, str]]]:
    """Join wrapped lines into paragraphs of numbered sentences."""
    result: list[list[tuple[int, str]]] = []
    lines: list[str] = []
    start = 1
    for number, line in enumerate([*text.splitlines(), ""], 1):
        if line.strip():
            if not lines:
                start = number
            lines.append(line.strip())
        elif lines:
            parts = re.split(r"(?<=[.!?])\s+", " ".join(lines))
            result.append([(start, part) for part in parts if part.strip()])
            lines = []
    return result


def claims(rule: Rule, text: str) -> bool:
    if not all(re.search(pattern, text, re.I) for pattern in rule.patterns):
        return False
    rest = text
    for pattern in rule.patterns:
        rest = re.sub(pattern, " ", rest, flags=re.I)
    return not NEGATION.search(rest)


def overclaims(text: str) -> list[str]:
    found = []
    for sentences in paragraphs(text):
        pairs = [(number, f"{first} {second}") for (number, first), (_, second) in zip(sentences, sentences[1:])]
        for rule in RULES:
            candidates = [*sentences, *pairs] if rule.pairs else sentences
            for number, candidate in candidates:
                if claims(rule, candidate):
                    found.append(f"line {number}: {rule.reason}: {candidate[:160]}")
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
        "The container can't reach the internet.",
        "The container runs without network access.",
        "The network is blocked inside the container.",
    ],
)
def test_overclaims_are_caught(text):
    assert overclaims(text)


@pytest.mark.parametrize(
    "text",
    [
        "agy's --sandbox flag does not contain the agent.",
        "Pass --sandbox inside the container.",
        "Host read-only enforcement is hook-based rather than an operating-system guarantee.",
        "In host mode, the hook enforces read-only access. macOS also runs agy under sandbox-exec.",
        "This controls agy's tools, not the network: in a container agy may still run curl.",
        "The container has no network restrictions.",
        "Isolation is optional.\nThe container is the boundary.",
        "Run agy with --sandbox.\n\nContainment comes from the container.",
    ],
)
def test_accurate_statements_pass(text):
    assert overclaims(text) == []
