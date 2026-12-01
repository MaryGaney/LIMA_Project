"""Generate context-aware conversational turns for the educational robot.

This module connects the robot's lesson-step controller to its conversation
backend. ``InteractionManager`` builds prompts from recent dialogue, the current
step, a dynamically selected pedagogical strategy catalog, and optional visual
observations. The conversation backend produces the response and remains
responsible for retrieval-augmented generation (RAG) and sentence truncation.

The manager does not access cameras, microphones, actuators, or model services
directly. Visual observations, such as detected emotions and recognized faces,
are supplied as text by the caller. Model access and any associated network or
device requirements belong to the injected conversation backend. The strategy
catalog is supplied by ``gigi.interaction.strategies.StrategyCatalog``; other
imports are from the Python standard library.

Prompt construction deliberately keeps only the latest six history entries
(three exchanges when student and robot turns alternate). A fresh randomized
strategy catalog is interpolated into each system prompt, rather than cached or
left as a literal placeholder (BUG-261007-08). Step-closing instructions use the
``[NEXT_STEP]`` marker so downstream lesson orchestration can detect transitions.

When the backend emits a transition marker, a lightweight text filter removes
trailing question sentences from the text on either side of the first marker.
This discourages inviting another answer while advancing the lesson, without
rewriting ordinary, non-transition responses. The filter uses punctuation-based
sentence boundaries rather than a language-specific tokenizer.
"""

import re
from typing import Any

from gigi.interaction.strategies import StrategyCatalog


# --- Transition text filtering ---


def remove_trailing_questions(text: str) -> str:
    """Remove consecutive question sentences from the end of text.

    Sentence boundaries are recognized only after ``.``, ``!``, or ``?``
    followed by whitespace. All trailing sentences ending in ``?`` are removed,
    while earlier questions are retained if followed by a non-question sentence.
    Retained sentences are stripped and joined with single spaces.

    An empty or whitespace-only input returns an empty string. If a nonempty
    input consists entirely of question sentences, a default transition
    statement is returned instead.

    Args:
        text: Text to filter, typically adjacent to a next-step marker.

    Returns:
        Text without trailing question sentences, an empty string for empty
        input, or ``"Let's move on to the next step."`` when filtering removes
        every sentence.

    Raises:
        AttributeError: If ``text`` does not support string stripping.
        TypeError: If the stripped value is not compatible with string regex
            operations.

    Examples:
        >>> remove_trailing_questions("Great work! What comes next?")
        'Great work!'
        >>> remove_trailing_questions("Ready?")
        "Let's move on to the next step."
        >>> remove_trailing_questions("   ")
        ''
    """
    text = text.strip()
    if not text:
        return text

    # Keep punctuation attached to its sentence. A boundary requires whitespace,
    # so this intentionally does not attempt to parse abbreviations or sentences
    # joined without spaces.
    sentences = re.split(r'(?<=[.!?])\s+', text)

    # Remove every trailing question, not just the final one. Questions earlier
    # in the response are left intact when a later statement closes the text.
    while sentences and sentences[-1].strip().endswith('?'):
        sentences.pop()

    cleaned = " ".join(s.strip() for s in sentences if s.strip())
    if not cleaned:
        cleaned = "Let's move on to the next step."
    return cleaned


# --- Conversation turn generation ---


class InteractionManager:
    """Build robot-turn prompts and filter step-transition responses.

    The manager coordinates injected collaborators rather than owning their
    lifecycle. The conversation backend must provide
    ``get_response(system_prompt, user_prompt) -> str``; the strategy catalog
    supplies pedagogical guidance through
    ``get_randomized_catalog_string()``.

    Closing-condition evaluation is delegated to the conversation backend via
    the prompt. This class neither advances the lesson nor independently checks
    the condition: it preserves any transition marker for the caller to handle.

    Args:
        conversation: Conversation backend, normally an instance of
            ``Character.conversation.Conversation``.
        strategy_catalog: Catalog used to obtain randomized pedagogical
            strategies for each turn.

    Attributes:
        conversation: Injected backend used to generate response text.
        strategy_catalog: Injected catalog used to populate the system prompt.

    Examples:
        With initialized backend and catalog instances::

            manager = InteractionManager(conversation, strategy_catalog)
            reply = manager.generate_turn(
                history=[{"role": "user", "content": "I see a triangle."}],
                step={
                    "image_prompt": "Identify shapes in the picture.",
                    "closing_condition": "The child identifies a triangle.",
                },
                vision_context="Emotion: happy; recognized face: student.",
            )
    """

    def __init__(
        self, conversation: Any, strategy_catalog: StrategyCatalog
    ) -> None:
        """Store the collaborators used to generate conversation turns.

        No model calls, catalog lookups, or hardware initialization occur here.
        Collaborators are stored unchanged and are not validated at construction.

        Args:
            conversation: Backend exposing
                ``get_response(system_prompt, user_prompt) -> str``.
            strategy_catalog: Catalog exposing
                ``get_randomized_catalog_string()``.

        Returns:
            None.

        Raises:
            No collaborator-specific exceptions are raised during
            initialization; collaborator methods are called by
            ``generate_turn``.
        """
        self.conversation = conversation
        self.strategy_catalog = strategy_catalog

    def generate_turn(
        self, history: list, step: dict, vision_context: str | None = None
    ) -> str:
        """Generate a robot response for the current lesson step.

        The system prompt contains the robot's speaking rules, the step's
        closing condition, a shortened topic description, and the dynamically
        retrieved strategy catalog. The user prompt contains recent dialogue
        and, when supplied, textual visual observations.

        Only the last six history entries are included. Entries whose role is
        ``"user"`` are labeled ``"student"``; all other roles are labeled
        ``"robot"``. The topic description is capped at 80 characters, including
        an ellipsis when truncated.

        If a response contains ``[NEXT_STEP]`` or ``[NEXT STEP]`` in any letter
        case, the text before and after the first marker is independently
        filtered with ``remove_trailing_questions``. The matched marker's
        spelling is preserved. Responses without a marker are returned
        unchanged.

        Args:
            history: Ordered list of dialogue entries. Each included entry must
                provide ``"role"`` and ``"content"`` keys. An empty list is valid.
            step: Current lesson-step dictionary. Optional
                ``"closing_condition"`` and ``"image_prompt"`` fields default
                to empty strings; ``"image_prompt"`` must be a string when
                supplied.
            vision_context: Optional preformatted visual context, such as
                detected emotion or recognized faces. Truthy values are
                inserted into the user prompt verbatim; no visual inference is
                performed here.

        Returns:
            Backend response text, with trailing questions filtered around the
            first transition marker when one is present.

        Raises:
            KeyError: If an included history entry lacks ``"role"`` or
                ``"content"``.
            AttributeError: If a collaborator lacks a required method, or
                ``step`` does not provide ``get``.
            TypeError: If inputs do not support the required list, mapping,
                string, or regex operations, including a non-string backend
                response.

        Notes:
            Catalog and conversation backend exceptions propagate to the
            caller. The backend handles RAG retrieval and sentence truncation;
            this method does not duplicate those responsibilities.
        """
        # Retrieve and interpolate strategies on every turn. Keeping this value
        # inside the f-string ensures actual catalog guidance reaches the model
        # rather than a placeholder (BUG-261007-08).
        catalog_str = self.strategy_catalog.get_randomized_catalog_string()

        # Window by entry count, not exchange count. Six entries correspond to
        # three exchanges only when student and robot turns alternate.
        history_lines = []
        for e in history[-6:]:
            role = "student" if e["role"] == "user" else "robot"
            history_lines.append(f"{role}: {e['content']}")
        history_str = "\n".join(history_lines)

        closing_cond = step.get("closing_condition", "")
        topic_desc = (
            step.get("image_prompt")
            or step.get("goal")
            or (
                ", ".join(step["suggested_topics"])
                if isinstance(step.get("suggested_topics"), list)
                else step.get("suggested_topics")
            )
            or ""
        )
        if len(topic_desc) > 80:
            topic_desc = topic_desc[:77] + "..."

        # The backend determines whether the closing condition is satisfied.
        # The marker makes its decision visible to downstream step control.
        system_prompt = f"""You are Gigi, a friendly educational robot talking to a child.
Speak in the first person ("I", "my"). You are the speaker.
RULES:
1. Never say the name "Gigi" or refer to yourself by name.
2. Reply directly to the child in 1 or 2 short sentences.
3. Adopt relevant pedagogical behaviors from the strategy catalog where appropriate.
4. If the closing condition is met (Condition: {closing_cond}), say a closing sentence and add: [NEXT_STEP]
Otherwise, continue the conversation.

Step Topic: {topic_desc}

{catalog_str}"""

        user_prompt = f"""Recent History:
{history_str}

"""
        # Perception components supply text describing observations such as
        # emotion and recognized faces; this layer only forwards that context.
        if vision_context:
            user_prompt += f"{vision_context}\n\n"

        user_prompt += "Generate Robot Response:"

        # The backend owns retrieval and response-length processing.
        response = self.conversation.get_response(system_prompt, user_prompt)

        # Match the first supported transition marker, preserving its original
        # spelling and case for compatibility with existing callers.
        next_step_match = re.search(r"\[NEXT[ _]STEP\]", response, re.IGNORECASE)
        if next_step_match:
            pre_text = response[:next_step_match.start()].strip()
            tag = next_step_match.group(0)
            post_text = response[next_step_match.end():].strip()

            # Filter both sides independently: an all-question segment becomes
            # a default statement, whereas an empty segment stays empty.
            cleaned_pre = remove_trailing_questions(pre_text)
            response = f"{cleaned_pre} {tag}"
            if post_text:
                cleaned_post = remove_trailing_questions(post_text)
                if cleaned_post:
                    response = f"{cleaned_pre} {tag} {cleaned_post}"
            response = response.strip()

        return response
