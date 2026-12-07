"""
Tests for LIMA's facial expressions: choosing a mood from the conversation, the
face engine's mood handling, natural blinks, and the generated sprite frames.

No display, audio, or robot hardware is used: the face engine is exercised with
tiny stand-in sprites.
"""

import copy
import random
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = str(PROJECT_ROOT / "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from gigi.mentor import emotion  # noqa: E402
from gigi.mentor.checkin import CheckinRunner  # noqa: E402
from gigi.mentor.content import load_config, load_flow  # noqa: E402
from gigi.mentor.store import MentorStore  # noqa: E402


class TestReadStudent(unittest.TestCase):
    def test_labels(self):
        cases = {
            "I'm doing well, thanks": emotion.UP,
            "pretty good actually, I got an internship": emotion.UP,
            "not bad": emotion.UP,
            "I'm so stressed about my exams": emotion.DOWN,
            "it isn't great": emotion.DOWN,
            "not doing well": emotion.DOWN,
            "I feel lonely here": emotion.DOWN,           # from the safety follow-up list
            "I don't want to be alive anymore": emotion.DISTRESS,
            "I'm not stressed": emotion.NEUTRAL_FEELING,
            "Well, I dunno": emotion.NEUTRAL_FEELING,
            "C211 and M211": emotion.NEUTRAL_FEELING,
            "": emotion.NEUTRAL_FEELING,
        }
        for text, label in cases.items():
            self.assertEqual(emotion.read_student(text), label, text)

    def test_scale(self):
        self.assertEqual(emotion.feeling_from_scale(1), emotion.DOWN)
        self.assertEqual(emotion.feeling_from_scale(3), emotion.NEUTRAL_FEELING)
        self.assertEqual(emotion.feeling_from_scale(5), emotion.UP)
        self.assertEqual(emotion.feeling_from_scale(None), emotion.NEUTRAL_FEELING)


class TestMoodForLine(unittest.TestCase):
    def test_distress_is_always_calm(self):
        for line in ["Great job!", "Welcome back!", "Please call or text 988.", "What classes are you taking?"]:
            self.assertEqual(emotion.mood_for_line(line, emotion.DISTRESS), emotion.CALM, line)

    def test_serious_lines_are_calm_even_when_student_seems_fine(self):
        self.assertEqual(emotion.mood_for_line("You can call or text 988 any time.", emotion.UP), emotion.CALM)

    def test_empathy_when_student_is_down(self):
        self.assertEqual(emotion.mood_for_line("That sounds really hard.", emotion.DOWN), emotion.EMPATHY)
        self.assertEqual(emotion.mood_for_line("Great, thanks!", emotion.DOWN), emotion.EMPATHY)

    def test_happy_and_neutral(self):
        self.assertEqual(emotion.mood_for_line("Welcome back, Sam!"), emotion.HAPPY)
        self.assertEqual(emotion.mood_for_line("What classes are you taking?", emotion.UP), emotion.HAPPY)
        self.assertEqual(emotion.mood_for_line("What classes are you taking?"), emotion.NEUTRAL)


def stub_face():
    """A Face that never opens a window: sprites are 1x1 arrays tagged with their frame number."""
    from gigi.expression import face_display
    from gigi.expression.face_definitions import CHARACTERS

    face = face_display.Face.__new__(face_display.Face)
    face.IMAGE_OPTION = "cv"
    face.character = copy.deepcopy(CHARACTERS["lima"])
    face.character["images"] = {}
    for part, seqs in face.character["part_sequence"].items():
        face.character["images"][part] = {}
        for name, frames in seqs:
            face.character["images"][part][name] = {
                str(f): np.full((1, 1, 3), f, dtype=np.uint8) for f in frames
            }
    face.mood, face._mood_parts = "neutral", {}
    face.show_face, face.rendering_sequence = True, False
    face.shown = []
    face.display_face = lambda img: face.shown.append(img)
    return face


def frames_of(image):
    """(eyes frame, nose frame, mouth frame) of a stub composite."""
    return tuple(int(v) for v in image[:, 0, 0])


class TestFaceMoods(unittest.TestCase):
    def test_every_mood_has_sprites(self):
        face = stub_face()
        for mood in face.available_moods():
            self.assertTrue(face.set_mood(mood), mood)
            face.set_face({})          # raises KeyError if a sprite is missing
            face.set_face(face.blink_sequence() and {
                "Eyes": (face.blink_sequence()["Eyes"][0], face.blink_sequence()["Eyes"][1][3])})

    def test_mood_fills_parts_and_closed_mouth(self):
        face = stub_face()
        face.set_mood("empathy")
        self.assertEqual(frames_of(face.shown[-1]), (24, 1, 24))
        # Talking: open mouths animate; the closed mouth is the mood's, not a smile.
        self.assertEqual(frames_of(face.set_face({"Mouth": ("talk", "3")})), (24, 1, 3))
        self.assertEqual(frames_of(face.set_face({"Mouth": ("talk", "1")})), (24, 1, 24))
        face.set_mood("neutral")
        self.assertEqual(frames_of(face.set_face({})), (1, 1, 1))

    def test_unknown_mood_falls_back_to_neutral(self):
        face = stub_face()
        self.assertFalse(face.set_mood("ecstatic"))
        self.assertEqual(face.mood, "neutral")

    def test_set_mood_waits_for_running_animation_or_render_false(self):
        face = stub_face()
        face.rendering_sequence = True
        face.set_mood("listen")
        face.rendering_sequence = False
        face.set_mood("think", render=False)
        self.assertEqual(face.shown, [])
        self.assertEqual(face.mood, "think")

    def test_blink_matches_mood(self):
        face = stub_face()
        face.set_mood("listen")
        name, frames = face.blink_sequence()["Eyes"]
        self.assertEqual(name, "blink_listen")
        self.assertEqual(frames[0], "16")
        face.set_mood("happy")
        self.assertEqual(face.blink_sequence(), {})

    def test_speaking_eyes_blink_every_few_seconds(self):
        face = stub_face()
        track = face.speaking_eyes(12.0, delay=0.05, rng=random.Random(1))["Eyes"][1]
        self.assertEqual(len(track), 240)
        closed = [i for i, f in enumerate(track) if f == "4"]
        self.assertTrue(closed, "expected at least one blink in 12 seconds")
        starts = [i for i in closed if i == 0 or track[i - 1] != "4"]
        self.assertTrue(2 <= len(starts) <= 6, starts)
        self.assertEqual(track[0], "1", "speech starts with open eyes")
        self.assertEqual(face.speaking_eyes(0), {})


class TestGeneratedFrames(unittest.TestCase):
    def test_all_frames_keep_the_nose_band_clean(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location("gen_face", PROJECT_ROOT / "tools" / "generate_lima_face.py")
        gen = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gen)
        gen.set_style("mascot")
        frames = {n: gen.render_frame(n) for n in range(1, gen.FRAME_COUNT + 1)}
        self.assertEqual(gen.check_bands(frames), [], "mascot")
        for theme in gen.THEMES:
            gen.set_theme(theme)
            frames = {n: gen.render_frame(n) for n in (1, 4, 9, 16, 19, 22, 24, 27, 31)}
            self.assertEqual(gen.check_bands(frames), [], theme)


class MoodIO:
    """Scripted student that records the face LIMA shows for each line."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.mood = "neutral"
        self.events = []  # ("mood", name) / ("say", text, mood) / ("listen", mood)

    def set_mood(self, mood, now=True):
        self.mood = mood
        self.events.append(("mood", mood))

    def say(self, text, muted=False):
        self.events.append(("say", text, self.mood))

    def listen(self):
        self.events.append(("listen", self.mood))
        return self.replies.pop(0) if self.replies else "stop"

    def set_rate(self, rate):
        pass

    def idle(self, seconds):
        pass

    def lines(self):
        return [(e[1], e[2]) for e in self.events if e[0] == "say"]


class TestConversationMoods(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = MentorStore(Path(self.tmp.name) / "lima.db")
        self.config = load_config()

    def tearDown(self):
        self.tmp.cleanup()

    def run_flow(self, flow_id, replies):
        io = MoodIO(replies)
        CheckinRunner(io, self.store, load_flow(flow_id), self.config,
                      typed_timeout=0.5, poll=0.01).run()
        return io

    def test_listens_with_the_listening_face_then_thinks(self):
        io = self.run_flow("monthly_checkin", ["Sam", "yes", "stop"])
        listens = [e for e in io.events if e[0] == "listen"]
        self.assertTrue(listens)
        self.assertTrue(all(mood == "listen" for _, mood in listens))
        i = io.events.index(("listen", "listen"))
        self.assertEqual(io.events[i + 1], ("mood", "think"), "a reply should get a thinking face right away")

    def test_crisis_lines_are_calm_never_happy(self):
        io = self.run_flow("monthly_checkin", ["Sam", "yes", "I don't want to be alive anymore", "ok"])
        lines = io.lines()
        crisis_at = next(i for i, (t, _) in enumerate(lines) if "988" in t)
        after = lines[crisis_at:]
        self.assertTrue(after)
        for text, mood in after:
            self.assertEqual(mood, "calm", text)

    def test_struggling_student_gets_empathy(self):
        io = self.run_flow("monthly_checkin", [
            "Sam", "yes", "fine", "no", "trivia night",
            "I've felt overwhelmed for weeks and stopped going to class", "nothing"])
        moods = {t: m for t, m in io.lines()}
        followup = next(t for t in moods if "Peer Mentor can follow up" in t)
        self.assertEqual(moods[followup], "empathy")

    def test_greeting_is_happy(self):
        io = self.run_flow("monthly_checkin", ["Sam", "yes", "stop"])
        moods = {t: m for t, m in io.lines()}
        self.assertIn("happy", {m for t, m in moods.items() if t.startswith("Hi Sam")})


if __name__ == "__main__":
    unittest.main()
