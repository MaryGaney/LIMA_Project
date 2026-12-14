"""
Short conversational replies to what a student shares during a check-in.

After an ask step marked ``"react": true`` (light topics such as classes, hobbies,
or a favorite event), LIMA can answer like a person would: a brief comment plus
one follow-up question ("Oh, how are you liking INFO-I 101 so far?"). The reply
comes from a language model running **on the robot** (Ollama), so the student's
words never leave it.

Guard rails (see CLAUDE.md: crisis responses stay scripted, scope is low-risk):
- The check-in only asks for a reply when safety triage found nothing in the answer.
- Replies are one or two short sentences, checked by the same keyword triage, and
  dropped if they look like advice, links, or anything off-topic for a peer mentor.
- Any failure (model not installed, slow, odd output) returns ``None`` and the
  check-in falls back to its scripted acknowledgement.

Retrieval of LLC facts (RAG) is not part of this; it comes later.
"""

from __future__ import annotations

import os
import re
from typing import Any, Callable

from gigi.mentor import safety

SYSTEM_PROMPT = (
    "You are LIMA, a friendly robot peer mentor for first-year college students in the "
    "Luddy Living Learning Center at Indiana University. A student just answered one of "
    "your check-in questions. Reply like a warm, casual peer: one short comment on what "
    "they said, then one short, curious follow-up question about it. Use at most two "
    "sentences and about 30 words. Do not give advice, opinions on politics or religion, "
    "medical or mental-health guidance, links, or promises. Do not claim personal "
    "experiences. Do not repeat their whole answer back. Reply with only what LIMA says."
)

WELCOME_PROMPT = (
    "You are LIMA, a friendly robot peer mentor for first-year college students in the "
    "Luddy Living Learning Center at Indiana University. A student you have met before is "
    "back. Write a warm welcome-back greeting in one or two short sentences (about 30 words). "
    "Use their name. Mention one or two things from the notes, rephrased naturally in your own "
    "words and in the second person (for example 'you're into crocheting'). Do not quote the "
    "notes, do not add anything that is not in them, do not ask a question, and do not give "
    "advice. Reply with only what LIMA says."
)

MENTION_PROMPT = (
    "You turn a student's notes into a short phrase that a robot peer mentor can drop into a "
    "sentence. Reply with only a noun phrase listing the things themselves, at most 12 words, "
    "with no period: for example 'crochet and watching movies' or 'intro to programming, "
    "writing, and calculus'. Leave out filler (like 'and stuff'), uncertainty, questions, "
    "and anything that is not one of the student's {label}. Do not add anything that is not in "
    "the notes. If nothing in the notes fits, reply with NONE."
)

# Phrases that are not things a student does or takes ("stuff", "I'm not sure ...").
_NOT_A_MENTION = re.compile(r"^(i|i'm|im|my|me|we|maybe|not|but|and|or|so|also|um|uh|none)\b|[?!;:]", re.I)

# Replies containing these are dropped: LIMA must not sound like it gives professional advice.
_BLOCKED = re.compile(
    r"https?://|www\.|\b(diagnos|medicat|therap|prescri|doctor|counsel|lawyer|legal advice|"
    r"you should see|as an ai|language model|i'?m an ai|i remember when|when i was)",
    re.I,
)


class Reactor:
    """Builds one conversational reply, or returns None so the script carries on."""

    def __init__(self, complete: Callable[[str, str], str | None], max_chars: int = 220):
        self.complete = complete
        self.max_chars = max_chars

    def react(self, question: str, answer: str, student_name: str = "") -> str | None:
        prompt = (f"Your question: {question}\n"
                  f"Student{f' ({student_name})' if student_name else ''} answered: {answer}\n"
                  "Your reply:")
        try:
            raw = self.complete(SYSTEM_PROMPT, prompt)
        except Exception as e:  # never let the model break a check-in
            print(f"[LIMA] LLM reply failed: {e}")
            return None
        return clean_reply(raw, self.max_chars)

    def welcome_back(self, name: str, notes: dict[str, Any]) -> str | None:
        """A natural welcome-back line built from the student's reviewed profile notes."""
        lines = [f"- {label}: {value}" for label, value in notes.items() if value]
        if not lines:
            return None
        prompt = "\n".join([f"Student's name: {name}",
                            "Notes from earlier check-ins (the student's own words, reviewed by staff):",
                            *lines, "Greeting:"])
        try:
            raw = self.complete(WELCOME_PROMPT, prompt)
        except Exception as e:  # never let the model break a check-in
            print(f"[LIMA] LLM welcome failed: {e}")
            return None
        text = clean_reply(raw, self.max_chars)
        if not text or "?" in text:
            return None
        if name and name.lower() not in text.lower():
            text = f"Welcome back, {name}! {text}"
        return text

    def mention(self, label: str, notes: str) -> str | None:
        """A short phrase for a profile note ("crochet and movies"), for lines such as
        "Have you had any time for {profile.hobbies} this month?". None if unusable."""
        if not notes or not notes.strip():
            return None
        try:
            raw = self.complete(MENTION_PROMPT.replace("{label}", label.lower()),
                                f"Notes about the student's {label.lower()} (their own words): {notes}\nPhrase:")
        except Exception as e:  # never let the model break a check-in
            print(f"[LIMA] LLM mention failed: {e}")
            return None
        text = re.sub(r"\s+", " ", raw or "").strip().strip('"“”\'').strip()
        text = re.sub(r"^(phrase|lima|assistant)\s*:\s*", "", text, flags=re.I).rstrip(".").strip()
        if not text or len(text.split()) > 12 or _NOT_A_MENTION.search(text):
            return None
        if _BLOCKED.search(text) or safety.assess(text).level != "none":
            return None
        return text


def clean_reply(raw: str | None, max_chars: int = 220) -> str | None:
    """Trim a model reply to at most two sentences, or None if it is unusable."""
    if not raw:
        return None
    text = re.sub(r"\s+", " ", raw).strip()
    text = re.sub(r"^(lima|assistant|robot)\s*:\s*", "", text, flags=re.I)
    text = text.strip().strip('"“”').strip()
    sentences = re.findall(r"[^.!?]+[.!?]+", text) or [text]
    text = " ".join(s.strip() for s in sentences[:2]).strip()
    if not text or len(text) > max_chars or len(text) < 4:
        return None
    if _BLOCKED.search(text) or safety.assess(text).level != "none":
        return None
    return text


def ollama_completer(model: str, timeout: float, base_url: str | None = None) -> Callable[[str, str], str | None]:
    """A completion function for an Ollama server on the robot (short timeout, no retries)."""
    import requests

    url = (base_url or os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434")).rstrip("/")

    def complete(system_prompt: str, user_prompt: str) -> str | None:
        r = requests.post(f"{url}/api/chat", timeout=timeout, json={
            "model": model, "stream": False,
            "options": {"temperature": 0.6, "num_predict": 80},
            "messages": [{"role": "system", "content": system_prompt},
                         {"role": "user", "content": user_prompt}],
        })
        r.raise_for_status()
        return r.json()["message"]["content"]

    return complete


def make_reactor(config: dict[str, Any]) -> Reactor | None:
    """The Reactor described by mentor_config.json's ``llm_replies``, or None when disabled."""
    settings = config.get("llm_replies") or {}
    if not settings.get("enabled") or os.environ.get("LIMA_LLM_REPLIES", "").lower() in ("0", "off", "false"):
        return None
    if settings.get("provider", "ollama") != "ollama":
        # Only the on-robot model is allowed: student answers must not leave the robot
        # until IU/LLC approve another provider.
        print("[LIMA] llm_replies.provider must be 'ollama' (on-robot); replies disabled.")
        return None
    model = os.environ.get("LIMA_LLM_MODEL") or settings.get("model", "qwen2.5:1.5b")
    return Reactor(ollama_completer(model, float(settings.get("timeout_seconds", 12))),
                   max_chars=int(settings.get("max_chars", 220)))
