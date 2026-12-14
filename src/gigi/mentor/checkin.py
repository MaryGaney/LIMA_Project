"""
Runs a LIMA one-on-one check-in script (Assets/mentor/checkins/*.json).

Step types:
  say        {"text"}                               robot says a line
  ask        {"text", "kind", "save_as", "acks", "branches", "for_mentor", "react"}
             kind: text | list | scale (1-5 -> low/mid/high) | yesno
             save_as fields listed in store.PROFILE_FIELDS become profile proposals for staff review
  resources  {"topics": [...]} or {"from_answer": "<save_as>"}
  events     shares upcoming events from mentor_config.json
  flag       {"level": note|followup|urgent, "reason"}   (reason must not quote the student)

Any step can have "months": ["september", "oct", 11, ...] to run only in those
months (one-on-ones are monthly, so each month can have its own questions).
An ask with "for_mentor": true flags a note for the Peer Mentor unless the student
says there's nothing; "mentor_reason" sets the flag text. A resources step with
"quiet_if_none": true says nothing when no resource matches (instead of saying
LIMA doesn't know and flagging the question). An ask with "react": true gets a
short conversational reply from the on-robot language model (a comment and one
follow-up question, see mentor/reactions.py) when the answer raised no safety
concern; otherwise, or if the model is unavailable, the scripted acks are used.

Any step can also have "if_profile"/"unless_profile": "<field>" (run only if LIMA
has, or lacks, a usable note for that field) and "if_returning": true/false (run
only for students who have, or have not, finished a check-in before).

Text can use {name}, {profile.<field>}, and {answer.<save_as>}. {profile.<field>}
is a short phrase ("crochet and watching movies"), never the student's whole
answer: the on-robot model shortens it, or only short notes are used (see mention()).
Students can say or type "skip" for any question and "stop" to end.

Spoken lines go through mentor_config.json's "pronunciations" and the Peer Mentor
roster ("say"), so the voice says "make her space" while the transcript keeps
"makerspace". On the robot the speech engine applies them just before synthesis,
so the virtual console and captions also show the real spelling. Voice speed and pitch are developer settings (core/voice_settings.py),
not something students change.

The robot is reached through a small I/O object (``say``, ``listen``), so the same
runner drives the real robot, the virtual robot, and unit tests.
"""

from __future__ import annotations

import re
import time
from typing import Any, Callable, Protocol

from gigi.mentor import emotion, safety
from gigi.mentor.store import PROFILE_FIELDS, MentorStore

STOP_WORDS = {"stop", "end", "quit", "/end", "end session", "stop please", "i want to stop"}
SKIP_WORDS = {"skip", "pass", "/skip", "skip it", "next", "i'd rather not say", "rather not say"}
SCALE_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5}
YES = re.compile(r"\b(yes|yeah|yep|sure|ok|okay|of course|definitely|please|y)\b", re.I)
NO = re.compile(r"\b(no|nope|nah|not really|don'?t|n)\b", re.I)


# "Walk-up" sessions start without a chosen check-in: LIMA asks the student's name, then
# which check-in they came for, and continues with that one (mentor_config.json "walk_up").
WALK_UP_ID = "walk_up"
WALK_UP_QUESTION = "Hi {name}! Are you here for the first time, or for your monthly check-in?"
WALK_UP_RETRY = "Sorry, I didn't catch that. You can say first time, or monthly check-in."
# Checked in order. A student who says "not my first time" has been here before.
WALK_UP_ROUTES = [
    {"flow": "monthly_checkin", "words": [r"not (my |the )?first", r"month\w*", r"been here before", r"came before",
                                          r"returning", r"\bback\b", r"again"]},
    {"flow": "first_meeting", "words": [r"first", r"\bnew\b", r"never", r"haven'?t (been|come|talked)"]},
    {"flow": "exam_prep", "words": [r"exams?", r"tests?", r"midterms?", r"finals?", r"study\w*"]},
    {"flow": "resource_finder", "words": [r"question", r"where (can|do|is)", r"how do i", r"looking for"]},
    {"flow": "belonging", "words": [r"meet (people|friends)", r"friends", r"clubs?", r"belong\w*"]},
    {"flow": "monthly_checkin", "words": [r"check[- ]?in", r"catch up"]},
]


def walk_up_flow() -> dict[str, Any]:
    """The placeholder flow a walk-up session starts with (see CheckinRunner._route)."""
    return {"id": WALK_UP_ID, "title": "Walk-up (LIMA asks which check-in)", "route": True, "steps": []}


def match_route(text: str | None, routes: list[dict[str, Any]] | None = None) -> str | None:
    """The check-in a student's answer asks for ("first time" -> first_meeting), or None."""
    text = (text or "").lower()
    if not text:
        return None
    for route in routes or WALK_UP_ROUTES:
        if any(re.search(rf"(?<![\w'])(?:{w})", text) for w in route.get("words", [])):
            return route["flow"]
    return None


MONTH_NAMES = ("january", "february", "march", "april", "may", "june", "july", "august",
               "september", "october", "november", "december")


def month_number(value: Any) -> int:
    """1-12 from 10, "10", "October", or "oct"."""
    if isinstance(value, int) or (isinstance(value, str) and value.strip().isdigit()):
        n = int(value)
    else:
        name = str(value).strip().lower()[:3]
        n = next((i for i, m in enumerate(MONTH_NAMES, start=1) if m.startswith(name) and len(name) == 3), 0)
    if not 1 <= n <= 12:
        raise ValueError(f"not a month: {value!r}")
    return n


NOTHING_FOR_MENTOR = re.compile(r"\s*(no|nope|nothing|nah|not really|i'?m good|all good)\b", re.I)


class EndSession(Exception):
    pass


class RobotIO(Protocol):
    def say(self, text: str, muted: bool = False) -> None: ...
    def listen(self) -> str: ...


def pronunciation_rules(config: dict[str, Any]) -> list[tuple[re.Pattern, str]]:
    """(pattern, spoken form) pairs from "pronunciations" and the Peer Mentor roster."""
    words = dict(config.get("pronunciations") or {})
    for mentor in config.get("peer_mentors") or []:
        if mentor.get("say") and mentor.get("name"):
            words.setdefault(mentor["name"], mentor["say"])
    # Longest first, so "maker space" is replaced before a shorter entry could match inside it.
    return [(re.compile(r"\b" + r"\s+".join(map(re.escape, word.split())) + r"(s?)\b", re.I), spoken)
            for word, spoken in sorted(words.items(), key=lambda kv: -len(kv[0]))]


def pronounce(text: str, rules: list[tuple[re.Pattern, str]]) -> str:
    """Text as the voice should say it (only the audio uses this; transcripts keep the spelling)."""
    for pattern, spoken in rules:
        text = pattern.sub(lambda m, spoken=spoken: spoken + m.group(1), text)
    return text


_NOT_A_NOTE_START = ("i", "i'm", "im", "my", "me", "maybe", "not", "but", "and", "or", "so", "also",
                     "um", "uh", "like", "probably", "idk")
_FILLER_NOTES = {"stuff", "things", "etc", "more", "other stuff", "other things", "everything", "nothing",
                 "a lot", "lots", "whatever", "anything", "none", "n/a", "na"}


def _short_notes(items: Any) -> list[str]:
    """Notes short enough to say back as-is ("crochet", "calculus"), not sentences
    ("I'm not sure where to find club information") or filler ("stuff")."""
    items = [items] if isinstance(items, str) else list(items or [])
    keep = []
    for item in (str(i).strip().rstrip(".").strip() for i in items):
        words = item.split()
        first = words[0].lower() if words else ""
        if (0 < len(words) <= 6 and first not in _NOT_A_NOTE_START and item.lower() not in _FILLER_NOTES
                and not re.search(r"[,;:?!]", item)):
            keep.append(item)
    return keep


def welcome_back_line(name: str, profile: dict[str, Any]) -> str:
    """Scripted welcome-back, used when the on-robot model is unavailable."""
    hobbies, classes = _short_notes(profile.get("hobbies")), _short_notes(profile.get("classes"))
    if hobbies:
        return f"Welcome back, {name}! Last time you told me you enjoy {join_list(hobbies[:3])}."
    if classes:
        return f"Welcome back, {name}! Last time you told me you're taking {join_list(classes[:3])}."
    return f"Welcome back, {name}! It's good to see you again."


def join_list(items: Any) -> str:
    if isinstance(items, str):
        return items
    items = [str(i) for i in items or []]
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def parse_scale(text: str) -> int | None:
    m = re.search(r"\b([1-5])\b", text)
    if m:
        return int(m.group(1))
    for word, value in SCALE_WORDS.items():
        if re.search(rf"\b{word}\b", text, re.I):
            return value
    return None


def parse_yesno(text: str) -> bool | None:
    if NO.search(text) and not re.search(r"\bwhy not\b", text, re.I):
        return False
    if YES.search(text):
        return True
    return None


class CheckinRunner:
    def __init__(self, io: RobotIO, store: MentorStore, flow: dict[str, Any], config: dict[str, Any],
                 session: dict[str, Any] | None = None, typed_timeout: float = 900.0, poll: float = 0.3,
                 clock: Callable[[], float] = time.time, sleep: Callable[[float], None] = time.sleep,
                 reactor: Any = None):
        self.io, self.store, self.flow, self.config = io, store, flow, config
        self.reactor = reactor  # mentor.reactions.Reactor, or None for scripted acks only
        self._pronunciations = pronunciation_rules(config)
        # Robots apply respellings inside the speech engine (audio only); other IOs get
        # the respelled text from say().
        set_pronouncer = getattr(io, "set_pronouncer", None)
        self._io_pronounces = callable(set_pronouncer)
        if self._io_pronounces:
            rules = self._pronunciations
            set_pronouncer(lambda text: pronounce(text, rules))
        self._last_triage = "none"
        self.session = session
        self.typed_timeout, self.poll = typed_timeout, poll
        self.clock, self.sleep = clock, sleep
        self.student: dict[str, Any] | None = None
        self.answers: dict[str, str] = {}
        self._ack_index = 0
        self._pedal_hint_given = False
        self._shared: set[str] = set()
        self.feeling = emotion.NEUTRAL_FEELING  # how the student seems, from their last reply
        self._mentions: dict[str, str] = {}  # profile field -> short phrase (see mention())

    # ------------------------------------------------------------------
    # Talking and listening
    # ------------------------------------------------------------------
    def _refresh(self) -> dict[str, Any]:
        self.session = self.store.get_session(self.session["id"]) or self.session
        return self.session

    def render(self, text: str) -> str:
        def sub(m: re.Match) -> str:
            key = m.group(1)
            if key == "name":
                return (self.student or {}).get("preferred_name", "friend")
            if key.startswith("profile."):
                return self.mention(key[8:])
            if key.startswith("answer."):
                return self.answers.get(key[7:], "")
            return m.group(0)

        return re.sub(r"\{([\w.]+)\}", sub, text)

    def mention(self, field: str) -> str:
        """A profile note as a short phrase for a line like "Have you had time for {profile.hobbies}?".

        Notes are the student's own sentences ("I like to crochet, I'm not sure where to
        find club information..."), so they are never pasted in whole: the on-robot model
        shortens them ("crochet and watching movies"), or only short notes are used. An
        empty result makes "if_profile" steps skip (the "unless_profile" version runs)."""
        if field not in self._mentions:
            items = ((self.student or {}).get("profile") or {}).get(field)
            phrase = None
            if items and self.reactor is not None and hasattr(self.reactor, "mention"):
                phrase = self.reactor.mention(field.replace("_", " "), join_list(items))
            self._mentions[field] = phrase or join_list(_short_notes(items)[:3])
        return self._mentions[field]

    def returning(self) -> bool:
        """Has this student finished a check-in with LIMA before?"""
        student = self.student or {}
        return bool(student.get("last_seen") or student.get("profile"))

    def applies(self, step: dict[str, Any]) -> bool:
        """Step conditions: "if_profile"/"unless_profile" (a usable profile note exists)
        and "if_returning" (true: only returning students; false: only new ones)."""
        if step.get("if_profile") and not self.mention(step["if_profile"]):
            return False
        if step.get("unless_profile") and self.mention(step["unless_profile"]):
            return False
        if "if_returning" in step and bool(step["if_returning"]) != self.returning():
            return False
        return True

    def _mood(self, mood: str, now: bool = True) -> None:
        """Show a facial expression, if the robot has a face (see mentor/emotion.py)."""
        set_mood = getattr(self.io, "set_mood", None)
        if callable(set_mood):
            try:
                set_mood(mood, now=now)
            except Exception:
                pass

    def _wait(self, seconds: float) -> None:
        """Wait between polls; a robot with a face keeps blinking meanwhile."""
        idle = getattr(self.io, "idle", None)
        if callable(idle):
            idle(seconds)
        else:
            self.sleep(seconds)

    def say(self, text: str) -> None:
        text = self.render(text)
        session = self._refresh()
        self.store.add_message(session["id"], "robot", text)
        # The face changes when the line starts playing, so "thinking" covers speech synthesis.
        self._mood(emotion.mood_for_line(text, self.feeling), now=False)
        spoken = text if self._io_pronounces else pronounce(text, self._pronunciations)
        self.io.say(spoken, muted=bool(session.get("muted")))

    def get_reply(self) -> str | None:
        """Next student reply (typed or spoken). Returns None for skip; raises EndSession for stop."""
        session = self._refresh()
        self._mood(emotion.LISTEN)
        text = self.store.take_typed(session["id"])
        channel = "typed"
        if text is None and session["mode"] == "type":
            deadline = self.clock() + self.typed_timeout
            while text is None and self.clock() < deadline:
                self._wait(self.poll)
                session = self._refresh()
                if session["status"] == "ended":
                    raise EndSession()
                text = self.store.take_typed(session["id"])
                if text is None and session["mode"] == "talk":
                    break
            if text is None and session["mode"] == "type":
                self.say("I'll stop here for now since I haven't heard back. You can start a new check-in any time.")
                raise EndSession()
        if text is None and self._pedal() is not None:
            text, channel = self._pedal_reply()
        elif text is None:
            text, channel = (self.io.listen() or "").strip(), "voice"
            if not text:
                text = self.store.take_typed(session["id"])
                channel = "typed"
        text = (text or "").strip()
        if text:
            self.store.add_message(session["id"], "student", text, channel=channel)
        lowered = text.lower().strip(" .!")
        if lowered in STOP_WORDS:
            raise EndSession()
        if text:
            self.feeling = emotion.read_student(text)
            self._mood(emotion.THINK)
        self._triage(text)
        if not text or lowered in SKIP_WORDS:
            return None
        return text

    # ------------------------------------------------------------------
    # Push-to-talk foot pedal
    # ------------------------------------------------------------------
    def _pedal(self):
        """The robot's push-to-talk pedal if one is plugged in (see perception/push_to_talk.py)."""
        get = getattr(self.io, "push_to_talk", None)
        pedal = get() if callable(get) else None
        return pedal if pedal is not None and getattr(pedal, "available", False) else None

    def _pedal_reply(self) -> tuple[str | None, str]:
        """
        Wait patiently for the student: no re-prompting while the pedal is up, so
        students who need time to think are not rushed. Typed replies still count.
        Ends the session after the same long timeout as typing.
        """
        if not self._pedal_hint_given:
            self._pedal_hint_given = True
            self.say(self.config.get("push_to_talk_hint",
                                     "Take your time. When you're ready, hold down the foot pedal while you talk, "
                                     "and let go when you're done. You can also type."))
        retries = 0
        while True:
            self._mood(emotion.LISTEN)
            deadline = self.clock() + self.typed_timeout
            while True:
                pedal = self._pedal()
                if pedal is None or pedal.pressed:
                    break
                if self.clock() >= deadline:
                    self.say("I'll stop here for now since I haven't heard back. You can start a new check-in any time.")
                    raise EndSession()
                self._wait(self.poll)
                session = self._refresh()
                if session["status"] == "ended":
                    raise EndSession()
                typed = self.store.take_typed(session["id"])
                if typed is not None:
                    return typed, "typed"
            text = (self.io.listen() or "").strip()
            if text or pedal is None or retries >= 1:
                return text, "voice"
            # The pedal was pressed but nothing was understood: ask again instead of skipping.
            retries += 1
            self.feeling = emotion.NEUTRAL_FEELING
            self.say(self.config.get("push_to_talk_retry",
                                     "Sorry, I didn't catch that. Hold the pedal down the whole time you're talking, "
                                     "then let go."))

    def ask(self, question: str) -> str | None:
        self.say(question)
        return self.get_reply()

    # ------------------------------------------------------------------
    # Safety
    # ------------------------------------------------------------------
    def _triage(self, text: str) -> None:
        result = safety.assess(text)
        self._last_triage = result.level
        if result.level == "urgent":
            self.feeling = emotion.DISTRESS  # calm face for the rest of the session
            self.store.flag_session(self.session["id"], "urgent", result.reason)
            for line in self.config["crisis"]["message"]:
                self.say(line)
            self.say(self.config["crisis"]["after"])
            self.get_reply_raw()
            self.say("Okay. A staff member has been notified. You can also go to the LLC front desk "
                     "or call or text 988 any time.")
            raise EndSession(True)
        if result.level == "followup":
            self.store.flag_session(self.session["id"], "followup", result.reason)
            self.say(self.config["followup_message"])
            self._share_resources(self._match_resources(text), limit=1)

    def get_reply_raw(self) -> str:
        """A reply without further triage (used right after crisis resources)."""
        session = self._refresh()
        self._mood(emotion.LISTEN)
        text = self.store.take_typed(session["id"])
        if text is None and session["mode"] != "type":
            text = self.io.listen()
        text = (text or "").strip()
        if text:
            self.store.add_message(session["id"], "student", text)
        return text

    # ------------------------------------------------------------------
    # Resources and events
    # ------------------------------------------------------------------
    def _match_resources(self, text: str) -> list[str]:
        """Resources whose keywords appear at the start of a word ("tutor" matches "tutoring", "eat" not "great")."""
        text = text.lower()
        return [key for key, r in self.config["resources"].items()
                if any(re.search(r"\b" + re.escape(k.lower()), text) for k in r["keywords"])]

    def _share_resources(self, keys: list[str], limit: int = 2, repeat: bool = False) -> None:
        # Automatic matches don't read the same resource out twice in one check-in;
        # resources the script offers on purpose (topics) are always read.
        for key in [k for k in keys if repeat or k not in self._shared][:limit]:
            self._shared.add(key)
            self.say(self.config["resources"][key]["text"])

    def step_resources(self, step: dict[str, Any]) -> None:
        keys = list(step.get("topics") or [])
        repeat = not step.get("from_answer")
        if step.get("from_answer"):
            keys = self._match_resources(self.answers.get(step["from_answer"], ""))
            if not keys and self.answers.get(step["from_answer"]) and not step.get("quiet_if_none"):
                self.say("I'm not sure about that one, and I don't want to guess. Your Peer Mentor or the LLC "
                         "front desk will know. I'll note your question so they can follow up.")
                self.store.flag_session(self.session["id"], "note", "Student asked a question LIMA could not answer.")
                return
        self._share_resources(keys, repeat=repeat)

    def step_events(self) -> None:
        events = self.config.get("events", [])[:3]
        if events:
            self.say("Here are a few things coming up in the LLC.")
            for e in events:
                self.say(re.sub(r"^SAMPLE:\s*", "", e))

    # ------------------------------------------------------------------
    # Steps
    # ------------------------------------------------------------------
    def _ack(self, step: dict[str, Any]) -> None:
        acks = step.get("acks") or []
        if acks:
            self.say(acks[self._ack_index % len(acks)])
            self._ack_index += 1

    def step_ask(self, step: dict[str, Any]) -> None:
        if not self.applies(step):
            return
        kind = step.get("kind", "text")
        answer = self.ask(step["text"])
        branch_key = None
        if answer and kind == "scale":
            value = parse_scale(answer)
            if value is None:
                answer = self.ask("Could you give me a number from one to five?")
                value = parse_scale(answer or "")
            if value is not None:
                branch_key = "low" if value <= 2 else "mid" if value == 3 else "high"
                self.feeling = emotion.feeling_from_scale(value)
        elif answer and kind == "yesno":
            value = parse_yesno(answer)
            branch_key = None if value is None else ("yes" if value else "no")
        if answer is None:
            self.say("No problem, we can skip that one.")
            return
        save_as = step.get("save_as")
        if save_as:
            self.answers[save_as] = answer
            if save_as in PROFILE_FIELDS:
                self.store.propose(self.session["id"], save_as, answer)
        if step.get("for_mentor"):
            if re.match(NOTHING_FOR_MENTOR, answer):
                self.say("Okay! You can always reach out to your Peer Mentor directly, too.")
                return
            self.store.flag_session(self.session["id"], "note",
                                    step.get("mentor_reason", "Student left a message for their Peer Mentor."))
        branches = step.get("branches") or {}
        if branch_key and branch_key in branches:
            self.run_steps(branches[branch_key])
        elif not (step.get("react") and self._react(step, answer)):
            self._ack(step)

    def _react(self, step: dict[str, Any], answer: str) -> bool:
        """A short LLM reply and the student's answer to its question; False to use the scripted ack."""
        if self.reactor is None or self._last_triage != "none":
            return False  # anything triage noticed gets the scripted, reviewed wording
        reply = self.reactor.react(self.render(step["text"]), answer,
                                   (self.student or {}).get("preferred_name", ""))
        if not reply:
            return False
        self.say(reply)
        if reply.rstrip().endswith("?"):
            follow_up = self.get_reply()  # triaged like any reply; "stop" still ends the session
            if follow_up and step.get("save_as"):
                self.answers[step["save_as"] + "_followup"] = follow_up
            if follow_up:
                self._ack(step)
        return True

    def current_month(self) -> int:
        return time.localtime(self.clock()).tm_mon

    def run_steps(self, steps: list[dict[str, Any]]) -> None:
        for step in steps:
            if step.get("months") and self.current_month() not in {month_number(m) for m in step["months"]}:
                continue
            if not self.applies(step):
                continue
            kind = step.get("type")
            if kind == "say":
                self.say(step["text"])
            elif kind == "ask":
                self.step_ask(step)
            elif kind == "resources":
                self.step_resources(step)
            elif kind == "events":
                self.step_events()
            elif kind == "flag":
                self.store.flag_session(self.session["id"], step.get("level", "note"), step.get("reason", ""))

    # ------------------------------------------------------------------
    # Session lifecycle
    # ------------------------------------------------------------------
    def _identify(self) -> None:
        if self.session and self.session.get("student_id"):
            self.student = self.store.get_student(self.session["student_id"])
            return
        if self.session is None:
            self.session = self.store.create_session(self.flow["id"], status="active")
            self.store.update_session(self.session["id"], started=self.clock())
        name = None
        for _ in range(2):
            name = self.ask(f"Hi! I'm {self.config.get('robot_name', 'LIMA')}. What is your name?")
            if name:
                break
        self._name_answer = name or ""
        name = re.sub(r"^(hi|hello|hey)( lima)?[,!.]?\s+", "", (name or "friend").strip(), flags=re.I)
        name = re.sub(r"^(my name is|my name'?s|i'?m|i am|call me|it'?s)\s+", "", name, flags=re.I)
        # "Sam, and I'm here for my monthly check-in": keep only the name.
        name = re.split(r"[,.!?;]|\s+(and|i'?m|i am|here)\b", name, maxsplit=1, flags=re.I)[0].strip() or "friend"
        self.student = self.store.find_or_create_student(name[:40])
        self.store.update_session(self.session["id"], student_id=self.student["id"])

    def _route(self) -> None:
        """Walk-up sessions: ask which check-in the student came for, then switch to it."""
        from gigi.mentor.content import list_flows, load_flow

        settings = self.config.get("walk_up") or {}
        routes = settings.get("routes") or WALK_UP_ROUTES
        available = {f["id"] for f in list_flows()}
        routes = [r for r in routes if r.get("flow") in available]
        choice = match_route(getattr(self, "_name_answer", ""), routes)  # "I'm Sam, here for my monthly"
        for attempt in range(2):
            if choice:
                break
            answer = self.ask(settings.get("question", WALK_UP_QUESTION) if attempt == 0
                              else settings.get("retry", WALK_UP_RETRY))
            choice = match_route(answer, routes)
        if not choice:
            choice = "monthly_checkin" if self.returning() else "first_meeting"
        self.flow = load_flow(choice)
        self.store.update_session(self.session["id"], flow=choice)

    def _consent(self) -> bool:
        for line in self.config["disclosure"]:
            self.say(line)
        for _ in range(2):
            answer = self.ask(self.config["consent_question"])
            if answer is None:
                continue
            value = parse_yesno(answer)
            if value is not None:
                return value
            self.say("Sorry, I didn't catch that. Please say yes or no.")
        return False

    def _greet(self) -> None:
        profile = self.student.get("profile", {})
        name = self.student["preferred_name"]
        notes = {"Hobbies": join_list(profile.get("hobbies")), "Classes": join_list(profile.get("classes"))}
        if not any(notes.values()):
            if self.returning():
                self.say(f"Welcome back, {name}! It's good to see you again.")
            else:
                self.say(f"Hi {name}, thanks for stopping by.")
            return
        # Profile notes are often whole sentences ("I like to crochet, I'm not sure..."), so
        # pasting them into a template sounds clunky. The on-robot model rephrases them; the
        # scripted fallback only quotes short notes such as "crochet and movies".
        line = None
        if self.reactor is not None and hasattr(self.reactor, "welcome_back"):
            line = self.reactor.welcome_back(name, notes)
        if not line:
            hobbies, classes = self.mention("hobbies"), self.mention("classes")
            if hobbies:
                line = f"Welcome back, {name}! Last time you told me you enjoy {hobbies}."
            elif classes:
                line = f"Welcome back, {name}! Last time you told me you're taking {classes}."
            else:
                line = f"Welcome back, {name}! It's good to see you again."
        self.say(line)

    def run(self) -> dict[str, Any]:
        session_id = self.session["id"] if self.session else None
        try:
            self._identify()
            session_id = self.session["id"]
            self.store.update_session(session_id, status="active")
            if self.flow.get("route"):
                self._route()
            if not self._consent():
                self.say(self.config["declined"])
                self.store.update_session(session_id, consent=0, status="declined", ended=self.clock())
                self.store.delete_transcript(session_id, actor="robot", reason="student declined")
                return self.store.get_session(session_id)
            self.store.update_session(session_id, consent=1)
            self._greet()
            self.run_steps(self.flow.get("steps", []))
            self.say(self.config["goodbye"])
        except EndSession as e:
            session_id = session_id or (self.session or {}).get("id")
            if session_id is not None and not (e.args and e.args[0]):
                self.say("Okay, we can stop here. Thanks for talking with me.")
        finally:
            if session_id is not None:
                final = self.store.get_session(session_id)
                if final and final["status"] == "active":
                    self.store.update_session(session_id, status="ended", ended=self.clock())
                if self.student:
                    s = self.store.get_session(session_id)
                    self.store.set_pref(self.student["id"], "input_mode", s["mode"])
                    self.store.set_pref(self.student["id"], "muted", bool(s["muted"]))
                    with self.store.connect() as db:
                        db.execute("UPDATE students SET last_seen = ? WHERE id = ?", (self.clock(), self.student["id"]))
        return self.store.get_session(session_id) if session_id else {}
