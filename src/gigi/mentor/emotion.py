"""
Choose LIMA's facial expression ("mood") from the conversation.

LIMA's face should match what is being said, the way a person's does: a warm
smile for good news, a soft, sympathetic look when a student is struggling, and
a calm, steady face (never a grin) while giving crisis resources.

Two small, transparent steps:

* ``read_student(text)`` labels what the student just said as "up", "down",
  "distress", or "neutral". Distress and most "down" signals come from the
  safety triage (``mentor/safety.py``) so the face and the escalation rules
  always agree; a short word list adds everyday feelings ("stressed", "tired",
  "excited") that need no escalation.
* ``mood_for_line(line, feeling)`` picks the face for LIMA's next sentence from
  that label and from the sentence itself.

Like the safety screen, this is keyword matching, not emotion recognition. It is
easy to read, test, and change, and it fails toward a neutral face rather than
a wrong one. Never replace it with an LLM judgement alone; if a smarter model is
added later, keep these rules as the floor (especially: distress -> calm).
"""

from __future__ import annotations

import re

from gigi.mentor import safety

# Faces (moods) the LIMA face defines; see CHARACTERS["lima"]["moods"].
NEUTRAL, HAPPY, LISTEN, THINK, EMPATHY, CALM = "neutral", "happy", "listen", "think", "empathy", "calm"

UP, DOWN, DISTRESS, NEUTRAL_FEELING = "up", "down", "distress", "neutral"

_POSITIVE = [
    r"\bgood\b", r"\bgreat\b", r"\bawesome\b", r"\bamazing\b", r"\bhappy\b", r"\bexcited\b", r"\bfun\b",
    r"\blove\w*\b", r"\benjoy\w*\b", r"\bbetter\b", r"\bproud\b", r"\bglad\b", r"\bnice\b", r"\b(doing|going) (really |pretty )?well\b",
    r"\bfantastic\b", r"\bexcellent\b", r"\bpumped\b", r"\bthrilled\b", r"\bgot (an?|the) (a|job|internship)\b",
    r"\baced\b", r"\bpassed\b", r"\bmade (a )?friends?\b", r"\bpretty good\b", r"\bnot bad\b",
]
_NEGATIVE = [
    r"\bstress\w*\b", r"\bsad\b", r"\btired\b", r"\bexhaust\w*\b", r"\bbad\b", r"\brough\b", r"\bhard\b",
    r"\bworr\w*\b", r"\bnervous\b", r"\bupset\b", r"\bfrustrat\w*\b", r"\bstruggl\w*\b", r"\bawful\b",
    r"\bterrible\b", r"\bbehind\b", r"\bconfus\w*\b", r"\blost\b", r"\bscared\b", r"\bafraid\b", r"\bmeh\b",
    r"\bbored\b", r"\bsick\b", r"\bmiss (home|my)\b", r"\balone\b", r"\bdifficult\b", r"\bbusy\b",
]
_NEGATION = re.compile(r"(?:\b(?:not|never|no|hardly|barely)|n't)\W+(\w+\W+)?$", re.I)

_POS = [re.compile(p, re.I) for p in _POSITIVE]
_NEG = [re.compile(p, re.I) for p in _NEGATIVE]

# LIMA's own sentences that call for a smile.
_CHEERFUL_LINE = re.compile(
    r"\b(great|awesome|glad|congrat\w*|welcome|love|nice|fun|exciting|excited|happy|amazing|"
    r"proud|good to (see|hear)|thanks for stopping by|have a (great|good|nice)|well done|yay)\b",
    re.I,
)
# Sentences about serious matters stay calm even when the student seemed fine.
_SERIOUS_LINE = re.compile(r"\b(988|crisis|emergency|CAPS|counsel\w*|safe|staff member has been notified)\b", re.I)


def _hits(patterns, text: str) -> int:
    """Count pattern matches, ignoring ones directly negated ("not good" is not positive)."""
    count = 0
    for p in patterns:
        for m in p.finditer(text):
            if not _NEGATION.search(text[: m.start()]):
                count += 1
    return count


def read_student(text: str | None) -> str:
    """Label a student's reply: "distress", "down", "up", or "neutral"."""
    if not text or not text.strip():
        return NEUTRAL_FEELING
    triage = safety.assess(text)
    if triage.level == "urgent":
        return DISTRESS
    if triage.level == "followup":
        return DOWN
    lowered = text.lower()
    # "not good", "not great", "not doing well" express a low mood.
    negated_positive = sum(
        1 for p in _POS for m in p.finditer(lowered) if _NEGATION.search(lowered[: m.start()])
    )
    pos, neg = _hits(_POS, lowered), _hits(_NEG, lowered) + negated_positive
    if neg > pos:
        return DOWN
    if pos > neg:
        return UP
    return NEUTRAL_FEELING


def feeling_from_scale(value: int | None) -> str:
    """A 1-5 self-rating ("how are you feeling?") as a feeling label."""
    if value is None:
        return NEUTRAL_FEELING
    return DOWN if value <= 2 else UP if value >= 4 else NEUTRAL_FEELING


def mood_for_line(line: str, feeling: str = NEUTRAL_FEELING) -> str:
    """Pick LIMA's face for the sentence it is about to say."""
    if feeling == DISTRESS:
        return CALM
    if _SERIOUS_LINE.search(line or ""):
        return CALM
    if feeling == DOWN:
        return EMPATHY
    if feeling == UP or _CHEERFUL_LINE.search(line or ""):
        return HAPPY
    return NEUTRAL
