"""Connects the check-in runner to a GigiRobot (real or virtual) without leaking transcripts."""

from __future__ import annotations

import os
import random
import time


class NullInteractionLogger:
    """
    Replaces the robot's InteractionLogger during LIMA sessions. The normal logger
    writes conversations to data/<user>/ folders, which would keep transcripts
    outside the review-then-delete workflow.
    """

    is_initialized = False
    conversation_buffer: list = []
    visuals_buffer: list = []
    variables_buffer: dict = {}

    def __getattr__(self, name):
        return lambda *args, **kwargs: None


class GigiRobotIO:
    def __init__(self, robot):
        self.robot = robot
        robot.logger = NullInteractionLogger()
        self._next_blink = time.time() + random.uniform(2.0, 4.0)

    # ------------------------------------------------------------------
    # Face
    # ------------------------------------------------------------------
    def set_mood(self, mood: str, now: bool = True) -> None:
        """
        Set LIMA's resting expression (see CHARACTERS["lima"]["moods"]).
        now=False only stores it: the face keeps showing the current expression
        (e.g. "think" while speech is synthesized) until the next frame is drawn,
        which for a spoken line is the moment the audio starts.
        """
        face = self.robot.face
        if face is None or not hasattr(face, "set_mood"):
            return
        try:
            face.set_mood(mood, render=now)
        except Exception as e:  # the face must never break a check-in
            print(f"[LIMA] Could not show mood '{mood}': {e}")

    def _blink(self) -> None:
        face = self.robot.face
        blink = face.blink_sequence() if face is not None and hasattr(face, "blink_sequence") else {}
        if blink:
            try:
                face.generate_face(parts_selected=blink, delay=0.06)
            except Exception:
                pass
        self._next_blink = time.time() + random.uniform(2.5, 5.5)

    def idle(self, seconds: float) -> None:
        """Wait while looking alive: blink every few seconds instead of freezing."""
        end = time.time() + max(0.0, seconds)
        has_face = self.robot.face is not None
        while True:
            now = time.time()
            if now >= end:
                return
            if has_face and now >= self._next_blink:
                self._blink()
                continue
            wake = min(end, self._next_blink) if has_face else end
            time.sleep(max(0.005, min(wake - now, 0.1)))

    # ------------------------------------------------------------------
    # Talking and listening
    # ------------------------------------------------------------------
    def set_pronouncer(self, pronounce) -> None:
        """Respell words for the voice only (e.g. "hobbies" -> "hobbeez").

        The speech engine applies it just before synthesis, so captions, the virtual
        console and transcripts keep the real spelling."""
        speech = getattr(self.robot, "speech", None)
        if speech is not None:
            speech.pronounce = pronounce

    def say(self, text: str, muted: bool = False) -> None:
        if muted:
            # Text-only mode for students who prefer no voice: the line shows in the web app,
            # and the face shows the mood chosen for it (not always a smile).
            face = self.robot.face
            if face is not None:
                try:
                    face.display_face(face.set_face({}))
                except Exception:
                    pass
            self.idle(min(4.0, 0.6 + len(text.split()) / 4.0))
            return
        # natural_blinks: the robot adds a blink track the length of the speech.
        self.robot.run_character(viseme_data={"text": text, "file": None},
                                 face_data={"parts": {}, "natural_blinks": True})
        self._next_blink = time.time() + random.uniform(1.5, 4.0)

    def push_to_talk(self):
        """The foot pedal, or None. With a pedal, listen() records only while it is held."""
        return getattr(self.robot.hearing, "push_to_talk", None) if self.robot.hearing else None

    def listen(self) -> str:
        if not self.robot.hearing:
            return ""
        self.robot.hearing.texts = []
        self.set_mood("listen")
        self.robot.listen_backchannel(show_camera_feed=False)
        texts = self.robot.hearing.texts
        return texts[-1] if texts else ""

    def restore(self) -> None:
        """Put the face back to neutral and remove cached audio of this session.

        Voice settings are developer-only and never changed here."""
        self.set_mood("neutral")
        speech = getattr(self.robot, "speech", None)
        records = getattr(speech, "recorded_audio", None)
        key = getattr(speech, "cache_key", None)
        if not records or key not in records:
            return
        # Personalized lines ("Welcome back, Sam") must not stay on disk as audio or index text.
        for path in list(records[key]):
            for p in (path, path.replace(".wav", ".npy")):
                try:
                    os.remove(p)
                except OSError:
                    pass
        records.pop(key, None)
        try:
            speech.save_recorded_audio()
        except Exception:
            pass
