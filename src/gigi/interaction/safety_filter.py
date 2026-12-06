"""
Provide an offline, rule-based behavior filter for robot interactions.

The interaction layer can call :func:`check_behavior` before generating or
speaking a reply. When configured profanity or bullying language is detected,
the filter returns a canned, supportive response that encourages kind speech.
Clean input returns ``None``, allowing the caller to continue its normal response
flow. This module does not itself speak, control hardware, or invoke other
components of the robot framework.

The filter has no external dependencies, network requests, model inference, or
hardware requirements. Its lightweight checks avoid the latency of an LLM-based
moderation service, although execution still takes a small amount of local CPU
time. Rules are intentionally simple, deterministic, and easy to extend:

* Profanity is detected by intersecting a set of lowercased, whitespace-separated
  input tokens with ``SWEAR_LIST``.
* Bullying is detected by scanning the lowercased input for substrings from
  ``BULLY_PHRASES``.
* If both categories match, the profanity response takes precedence.

Whitespace splitting prevents matches inside larger tokens, such as ``"class"``
matching ``"ass"``, but is not punctuation-aware word-boundary matching:
``"damn!"`` does not match ``"damn"``. Bullying phrases require the configured
spacing and punctuation, and may match within longer text. This filter does not
infer intent, distinguish quotations, or provide comprehensive content
moderation. Preserve these matching semantics when extending the rules.

Requires Python 3.10 or later for the ``str | None`` return annotation.
"""

# --- Configurable Behavior Rules ---

# Tokens must be lowercase because check_behavior lowercases input before
# comparing it. A set supports direct intersection with the input token set.
SWEAR_LIST: set[str] = {
    "damn", "hell", "crap", "shit", "fuck", "ass", "bastard",
    "bitch", "piss", "dick", "cunt", "wtf", "stfu"
}

# Phrases must be lowercase. Matching is literal substring matching, so
# apostrophes, spaces, and other punctuation remain significant.
BULLY_PHRASES: list[str] = [
    "shut up", "you're stupid", "you're dumb", "i hate you",
    "go away", "you suck", "you're ugly", "i don't like you"
]

# --- Supportive Robot Responses ---

CANNED_SWEAR_RESPONSE: str = "Let's use kind words while we play together!"
CANNED_BULLY_RESPONSE: str = (
    "I feel sad when I hear that. Let's be kind to each other!"
)


# --- Public Behavior Check ---

def check_behavior(text: str) -> str | None:
    """Check text for configured profanity and bullying without model inference.

    Matching is case-insensitive through ``str.lower()``. Profanity is checked
    first using exact whitespace-separated tokens; bullying is then checked
    using literal phrase substrings. No punctuation removal, whitespace
    normalization, or contextual interpretation is performed.

    Args:
        text: Text from the interaction layer to inspect. Empty or
            whitespace-only strings are considered clean.

    Returns:
        The canned profanity response if any input token is in ``SWEAR_LIST``.
        Otherwise, the canned bullying response if any configured bullying
        phrase appears in the input. Returns ``None`` if neither check matches.

    Raises:
        AttributeError: If an input outside the string contract does not
            provide a ``lower`` method, such as ``None``. Input types are not
            coerced or explicitly validated.

    Examples:
        >>> check_behavior("Let's play together!") is None
        True
        >>> check_behavior("DAMN") == CANNED_SWEAR_RESPONSE
        True
        >>> check_behavior("Please shut up") == CANNED_BULLY_RESPONSE
        True
        >>> check_behavior("damn!") is None
        True
        >>> check_behavior("") is None
        True
    """
    lowered = text.lower()

    # split() treats runs of whitespace as separators and returns no tokens
    # for empty input. Exact token matching avoids matches within larger words,
    # but deliberately leaves punctuation attached to tokens.
    words = set(lowered.split())
    if words & SWEAR_LIST:
        return CANNED_SWEAR_RESPONSE

    # Scan the original lowercased text rather than its tokens so multiword
    # phrases can match. any() stops at the first matching phrase.
    if any(phrase in lowered for phrase in BULLY_PHRASES):
        return CANNED_BULLY_RESPONSE

    return None
