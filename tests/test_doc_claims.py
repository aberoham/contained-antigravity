"""Fail when a document claims containment the plugin does not provide.

A security claim that overstates the boundary fails in the worst direction, so
the known false claims get a check rather than a habit. The idea comes from
yuting0624/antigravity-for-claude-code (`tests/check-sandbox-claims.py`).

Rules are judged per sentence, after joining wrapped lines, and per pair of
adjacent sentences in one paragraph: a sentence alone misses a claim
split across two, and a pair alone lets a correct neighbour's negation excuse
a wrong sentence; each clause is judged too, so a negation in one clause
cannot excuse a claim in another. A negation word outside the claim's own
wording excuses the text, so "cannot reach the internet" is still a claim
while "does not mean the container has no network" is not. A claim spread over three sentences gets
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

NEGATION = re.compile(r"\bnot\b|\bcannot\b|n't\b|\bnever\b|\bno longer\b|\brather than\b|\bwithout\b", re.I)
# Clauses are judged too, so a negation in one clause cannot excuse a claim in
# another: "has no network, so it can't send anything out".
CLAUSE_BREAK = re.compile(r"[,;:]\s+|\s+(?:so|and|but|because|which)\s+", re.I)
OS_ENFORCES = r"(?:operating[- ]system|\bOS\b|sandbox-exec)"
ENFORCES = r"\b(?:enforc|guarantee|block)\w*"
NO_RESTRICTION = r"(?! (?:restriction|limit|filter))"
# Claims whose own wording contains a negation word, removed before the
# negation check so they are not excused by themselves.
NEGATED_CLAIMS = r"(?:cannot|can't|can not) reach|(?<!run )\bwithout (?:any )?network\b"


class Rule(NamedTuple):
    reason: str
    patterns: tuple[str, ...]  # all must match, in any order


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
        # The operating system and the enforcing verb must share a sentence:
        # "the hook enforces read-only access" beside a sentence about
        # sandbox-exec is accurate.
        "host read-only jobs are enforced by the tool hook, not by the operating system",
        (
            r"\bhost\b",
            r"read-only",
            rf"{OS_ENFORCES}[^.]*{ENFORCES}|{ENFORCES}[^.]*{OS_ENFORCES}",
        ),
    ),
    Rule(
        "the container keeps network access, because agy must reach Google",
        (
            r"\bcontainer",
            rf"\bno network\b{NO_RESTRICTION}|\boffline\b|(?<!run )\bwithout (?:any )?network\b{NO_RESTRICTION}"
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
    return not NEGATION.search(re.sub(NEGATED_CLAIMS, " ", text, flags=re.I))


def overclaims(text: str) -> list[str]:
    found = []
    for sentences in paragraphs(text):
        pairs = [(number, f"{first} {second}") for (number, first), (_, second) in zip(sentences, sentences[1:])]
        clauses = [(number, part) for number, sentence in sentences for part in CLAUSE_BREAK.split(sentence)]
        for rule in RULES:
            for number, candidate in [*sentences, *pairs, *clauses]:
                if claims(rule, candidate):
                    found.append(f"line {number}: {rule.reason}: {candidate[:160]}")
                    break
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
        "The container has no network, so a prompt injection can't send anything out.",
        "The container can't reach the internet, so it can't leak your code.",
        "In host mode, tasks are read-only. The OS enforces this.",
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
        "The container runs without network restrictions.",
        "The container cannot run without network access.",
        "Container isolation does not mean the container has no network.",
        "Isolation is optional.\nThe container is the boundary.",
        "Run agy with --sandbox.\n\nContainment comes from the container.",
    ],
)
def test_accurate_statements_pass(text):
    assert overclaims(text) == []
