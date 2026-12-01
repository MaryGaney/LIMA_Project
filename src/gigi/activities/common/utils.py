"""
Name-extraction helpers shared by Gigi robot activities.

Activities use :func:`extract_name` to turn spoken input into a display name for
greetings and other personalized interactions. When a robot exposes an available
``conversation`` service, extraction first uses that service's prompt-based
language model interface. A local regular-expression fallback keeps activities
usable when the service is absent, fails, or returns an unsuitable response.

The fallback recognizes common introductions, rejects a small set of non-name
words, and accepts the final word of short utterances as a last-resort heuristic.
Accepted names are normalized with ``str.capitalize()``; unresolved or empty
input produces ``"Friend"``. These heuristics are intentionally lightweight:
they do not validate names against a dictionary or guarantee that an accepted
word is a person's name.

This module requires only Python's standard library and does not directly access
robot hardware, microphones, or speech-recognition systems. Callers supply
already-transcribed text. The optional robot conversation service may have its
own model, network, or runtime dependencies; failures during its extraction
attempt are suppressed so local processing can continue.
"""

import re
from typing import Any, Optional


# --- Public Name-Extraction Helper ---


def extract_name(text: str, robot: Optional[Any] = None, gigi: Optional[Any] = None) -> str:
    """Extract a name using a conversation service, then local heuristics.

    The optional conversation service receives a system prompt requesting only a
    capitalized first name and a user prompt containing the supplied text. Its
    response is stripped of surrounding whitespace and periods, exclamation
    marks, and question marks. A nonempty, single-token response other than
    ``"Friend"`` or ``"Unknown"`` is accepted.

    If that attempt fails or yields an unsuitable response, punctuation is
    removed from the input while word characters and whitespace are retained.
    Case-insensitive patterns are tried in this order: ``"my name is"``,
    ``"i am"``, ``"call me"``, and ``"this is"``. Each pattern captures the next
    word, which is accepted unless it belongs to the local stopword set.

    As a final heuristic, an utterance containing one to three cleaned words
    contributes its last word if that word is not a stopword. All accepted
    results use ``str.capitalize()``, which uppercases the initial character
    and lowercases the remainder.

    Args:
        text: Spoken input already converted to text. Empty or whitespace-only
            input returns ``"Friend"``. A falsey value also returns ``"Friend"``
            before any string processing occurs.
        robot: Optional robot object exposing a truthy ``conversation``
            attribute with a
            ``get_response(system_prompt=..., user_prompt=...)`` method that
            returns a string. No conversation service is required for local
            extraction.

    Returns:
        A capitalized name candidate, or ``"Friend"`` when no candidate is
        accepted. Heuristic candidates are not guaranteed to be actual names.

    Raises:
        AttributeError: If a truthy ``text`` value does not support string
            operations, or accessing the robot's conversation attribute fails
            before the guarded service call.
        TypeError: If ``text`` is not compatible with the regular-expression
            operations. Callers should supply a string.

    Examples:
        >>> extract_name("my name is alice")
        'Alice'
        >>> extract_name("call me SAM")
        'Sam'
        >>> extract_name("hello")
        'Friend'
        >>> extract_name("   ")
        'Friend'
    """
    if robot is None and gigi is not None:
        robot = gigi

    if not text or not text.strip():
        return "Friend"

    # --- Conversation-Service Extraction ---

    # Prefer model extraction when available; it can interpret introductions
    # that do not match the limited local patterns.
    if robot and hasattr(robot, "conversation") and robot.conversation:
        try:
            system_prompt = (
                "You are a name extraction assistant. Return ONLY the person's first name, capitalized. "
                "If the text does not contain a name, output 'Friend'."
            )
            user_prompt = f"Extract the name: '{text}'"
            response = robot.conversation.get_response(system_prompt=system_prompt, user_prompt=user_prompt)
            extracted = response.strip().replace(".", "").replace("!", "").replace("?", "")

            # Reject multi-token responses and explicit uncertainty markers.
            # The fallback stopwords below are not applied to model responses.
            if extracted and len(extracted.split()) == 1 and extracted.lower() not in ["friend", "unknown"]:
                return extracted.capitalize()
        except Exception:
            # Model/service errors and malformed responses must not prevent
            # extraction through the local fallback.
            pass

    # --- Local Pattern and Short-Utterance Fallback ---

    # Delete punctuation rather than replacing it with spaces. Python's default
    # Unicode regex behavior retains word characters, including underscores
    # and digits; this is a heuristic cleaner, not strict name validation.
    clean = re.sub(r"[^\w\s]", "", text).strip()
    weird_words = {"it", "this", "that", "yes", "no", "hello", "the", "what", "robot", "is", "me", "hi"}
    patterns = [r"\bmy name is\s+(\w+)", r"\bi am\s+(\w+)", r"\bcall me\s+(\w+)", r"\bthis is\s+(\w+)"]

    # Pattern order determines precedence, not the position of an introduction
    # in the utterance. Each search considers its first matching introduction.
    for pat in patterns:
        m = re.search(pat, clean, re.IGNORECASE)
        if m and m.group(1).lower() not in weird_words:
            return m.group(1).capitalize()

    # A short reply may simply be a name or a greeting followed by a name.
    # Restrict this guess to at most three words to avoid guessing from longer
    # statements that did not contain a recognized introduction.
    words = clean.split()
    if words and len(words) <= 3 and words[-1].lower() not in weird_words:
        return words[-1].capitalize()

    return "Friend"
