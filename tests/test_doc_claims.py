"""Fail when a document's containment wording changes without a reviewer reading it.

A security claim that overstates the boundary fails in the worst direction.
The idea of checking for it comes from yuting0624/antigravity-for-claude-code
(`tests/check-sandbox-claims.py`), but this test does not try to tell a claim
from a disclaimer: parsing negation in free prose produced new false results
in every review. Instead, any sentence that touches a topic where the plugin's
boundary is easy to overstate must appear, word for word, in
`tests/fixtures/approved-containment-wording.txt`. A new
or edited sentence fails until someone checks it against the code and adds it.

The topics:
- agy's `--sandbox` flag, which restricts terminal commands only;
- the word "sandboxed";
- the container and the network, which the container keeps;
- host read-only jobs and the operating system, which does not enforce them.

NOTES.md and CHANGELOG.md are records of what was observed or changed, so
they are not checked.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from conftest import REPO

PLUGIN = REPO / "plugins" / "agy"
DOCS = sorted({REPO / "README.md", REPO / "AGENTS.md", *PLUGIN.rglob("*.md")})

TOPICS = (
    (r"--sandbox\b",),
    (r"\bsandboxed\b",),
    (r"\bcontainer", r"\bnetwork|\binternet\b|\boffline\b"),
    (r"\bhost\b", r"\bread[- ]only\b", r"operating[- ]system|\bOS\b|sandbox-exec"),
)

# Markdown blocks that start a new unit even without a blank line before them.
BLOCK_START = re.compile(r"^\s*(?:#|\||[-*+] |\d+[.)] )")
SENTENCE_END = re.compile(r"([.!?][*_`'\")\]]*)\s+")

# Sentences checked against the code, by file, one per line.
APPROVED_FILE = REPO / "tests" / "fixtures" / "approved-containment-wording.txt"


def approved() -> dict[str, set[str]]:
    result: dict[str, set[str]] = {}
    for line in APPROVED_FILE.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.startswith("#"):
            name, sentence = line.split("\t", 1)
            result.setdefault(name, set()).add(sentence)
    return result


def units(text: str) -> list[str]:
    """Paragraphs, list items, table rows and headings, with wrapped lines joined."""
    blocks: list[list[str]] = []
    for line in text.splitlines():
        if not line.strip():
            blocks.append([])
        elif BLOCK_START.match(line) or not blocks:
            blocks.append([line.strip()])
        else:
            blocks[-1].append(line.strip())
    return [" ".join(block) for block in blocks if block]


def sentences(text: str) -> list[str]:
    split = (SENTENCE_END.sub("\\1\n", unit).split("\n") for unit in units(text))
    return [part.strip() for parts in split for part in parts if part.strip()]


def touches_topic(sentence: str) -> bool:
    return any(all(re.search(p, sentence, re.I) for p in topic) for topic in TOPICS)


def flagged(text: str) -> list[str]:
    return [s for s in sentences(text) if touches_topic(s)]


@pytest.mark.parametrize("path", DOCS, ids=lambda p: p.relative_to(REPO).as_posix())
def test_containment_wording_is_reviewed(path: Path):
    name = path.relative_to(REPO).as_posix()
    unreviewed = [s for s in flagged(path.read_text(encoding="utf-8")) if s not in approved().get(name, set())]
    assert not unreviewed, (
        f"{name} has containment wording no one has checked. Check each sentence against the code, "
        f"then add it to tests/fixtures/approved-containment-wording.txt:\n" + "\n".join(unreviewed)
    )


def test_approved_sentences_still_exist():
    stale = [
        f"{name}: {sentence}"
        for name, listed in approved().items()
        for sentence in listed - set(flagged((REPO / name).read_text(encoding="utf-8")))
    ]
    assert not stale, (
        "Remove these from tests/fixtures/approved-containment-wording.txt; the documents no longer say them:\n"
        + "\n".join(stale)
    )


@pytest.mark.parametrize(
    "text",
    [
        "Pass --sandbox for containment.",
        "Contained Antigravity is a sandboxed plugin for agy.",
        "The container has no network, so a prompt injection can't send anything out.",
        "The container runs offline.",
        "In host mode, read-only jobs are enforced by sandbox-exec.",
        "- **The container cannot reach the internet.** It needs no proxy.",
    ],
)
def test_topic_listedare_flagged(text):
    assert flagged(text)


def test_bold_lead_in_and_list_items_split_into_sentences():
    text = "- **The container runs offline.** It needs no proxy.\n- Host jobs use a hook."
    assert sentences(text) == [
        "- **The container runs offline.**",
        "It needs no proxy.",
        "- Host jobs use a hook.",
    ]
