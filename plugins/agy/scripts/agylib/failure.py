"""Why an agy job failed, as one of a fixed set of classes with fixed exit codes.

A failed job records its class as "failure", and the companion exits with
that class's code, so Claude Code or a script can act on the kind of failure
(sign in again, start Colima, wait for quota) without parsing agy's prose.
The idea, and the codes for the classes both plugins share (quota, sign-in,
timeout, agy missing, model), come from yuting0624/antigravity-for-claude-code.

Matching reads agy's stderr, agy's own log and its error text, never the
model's reply, so a review that quotes an error message cannot change the
class.
"""

from __future__ import annotations

EXIT_CODES = {
    "agy-failed": 1,  # agy failed for a reason none of the classes below name
    # 2 is a usage error: a bad argument, or no repository
    "quota": 10,
    "signin": 11,
    "timeout": 12,
    "agy-missing": 13,
    "model": 14,
    "licence": 15,
    "stall": 16,
    "container": 17,
    "no-start": 18,
}

# What agy logs when it has received nothing from Google's model for its idle limit (5 minutes).
MODEL_SILENT = "stream idle timeout"

# When Google reclaims the Gemini Enterprise seat behind a saved sign-in,
# agy cannot list its models and rejects every model name as unknown. The
# reason appears only in agy's log, as this error code on a 403 response.
LICENCE_NOT_VALID = "GEMINI_ENTERPRISE_LICENSE_NOT_VALID"
# The workforce pool's session ended. agy then retries the refresh without
# end (86,296 such log lines were found across this machine's agy logs on
# 7 November 2026), so a job would otherwise wait for the stall timer.
SESSION_EXPIRED = "Refresh token has expired"
# agy's fast-fail messages for an exhausted balance. These are quota failures
# (exit 10), but waiting does not help: someone has to add funds or credits.
_BALANCE_NEEDLES = ("prepaid balance is insufficient", "ai credits balance is too low")

# Lower-case substrings. Each was observed in agy's log, stderr or result,
# or in docker's error output, unless its comment says otherwise.
_PATTERNS = (
    ("licence", (LICENCE_NOT_VALID.lower(),)),
    (
        "signin",
        (
            "authentication required",
            "authentication timed out",
            "not signed in",
            "please sign in",
            SESSION_EXPIRED.lower(),
        ),
    ),
    # Google's statuses for an exhausted quota, its HTTP code, and agy's own
    # fast-fail quota and balance messages (1.5.16–1.5.28).
    (
        "quota",
        (
            "resource_exhausted",
            "non_retryable_quota_exceeded",
            "code 429",
            *_BALANCE_NEEDLES,
            "5-hour usage limit reached",
        ),
    ),
    ("model", ("is not recognized as a known model",)),
    (
        "container",
        (
            "failed to connect to the docker api",
            "cannot connect to the docker daemon",
            "unable to find image",
            "no such image",
            # The worker's own message when a container survives removal.
            "docker did not remove the job's container",
        ),
    ),
)

ADVICE = {
    "signin": (
        "agy is not signed in, or the sign-in expired. Run `agy login` (or `agy`) in a terminal, then resume this job."
    ),
    "licence": (
        f"Google rejected agy's Gemini Enterprise licence ({LICENCE_NOT_VALID}), so agy could not list its "
        "models. Run `agy logout` then `agy login` (or `agy` and `/logout`) in a terminal and choose a valid "
        "licence, then resume this job."
    ),
    "quota": "Google refused the request for quota. Wait, then resume this job.",
    "container": (
        "Docker could not run the job's container. Start Colima (`colima start`) or Docker Desktop, "
        "rebuild a missing image with containers/build.sh, then start the job again. A note above may say "
        "why updating agy in the image failed."
    ),
}
# Who has to act, by failure class. A class whose cause the evidence does not
# settle is absent, and fault() says so rather than blaming either side.
_FAULTS = {
    "signin": "the agy sign-in on this machine.",
    "licence": "the Gemini Enterprise licence, which Google rejected.",
    "quota": "Google refused the request for quota or balance.",
    "container": "Docker on this machine.",
    "no-start": (
        "this machine, agy or the plugin, not Google's model: agy never reported that it had started, which it "
        "does before it calls the model."
    ),
}
_MODEL_FAULT = (
    "Google's side. agy reported that it called the model and received nothing until its own idle limit ran "
    "out. That means Google's service or the network path to it, not the plugin."
)
_UNKNOWN_FAULT = "not determined from the evidence the job left."
BALANCE_ADVICE = (
    "agy's prepaid balance or AI credits ran out, so Google refused the request. Ask the account's "
    "administrator to add funds or credits, then resume this job."
)


def advice(name: str | None, default: str | None, *texts: str) -> str | None:
    """The message to show for a failure class, or default when the class has none.

    An exhausted balance is a quota failure whose fix is adding funds, not
    waiting, so it gets its own advice from the same texts classify read.
    """
    if name == "quota":
        haystack = "\n".join(texts).lower()
        if any(needle in haystack for needle in _BALANCE_NEEDLES):
            return BALANCE_ADVICE
    return ADVICE.get(name or "", default)


def fault(name: str | None, *details: str | None) -> str:
    """Where the fault behind a failure lies, in a sentence that claims no more than was observed."""
    if name in ("stall", "agy-failed") and is_model_silence(*details):
        return _MODEL_FAULT
    return _FAULTS.get(name or "", _UNKNOWN_FAULT)


def is_model_silence(*details: str | None) -> bool:
    """Whether agy itself reported that the model's reply stream went silent."""
    return any(MODEL_SILENT in (detail or "") for detail in details)


def classify(outcome_kind: str, *texts: str) -> str:
    """The failure class of a finished turn.

    Args:
        outcome_kind: how the turn ended: "result", "exited", "stall", "no-start" or "timeout".
        *texts: agy's stderr, its log and its error text for the round.
    """
    haystack = "\n".join(texts).lower()
    for name, needles in _PATTERNS:
        if any(needle in haystack for needle in needles):
            return name
    if outcome_kind in ("stall", "no-start", "timeout"):
        return outcome_kind
    return "agy-failed"


def exit_code(name: str | None) -> int:
    return EXIT_CODES.get(name or "agy-failed", 1)
