"""
Tests for LIMA peer-mentor features: data store lifecycle, safety triage, the check-in
runner (with a fake robot), the LIMA web app, voice settings, and the LIMA face.

All names are fictional. No robot hardware, audio, or network is used.
"""

import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = str(PROJECT_ROOT / "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from gigi.mentor import safety  # noqa: E402
from gigi.mentor.checkin import CheckinRunner, parse_scale, parse_yesno  # noqa: E402
from gigi.mentor.content import list_flows, load_config, load_flow  # noqa: E402
from gigi.mentor.store import MentorStore  # noqa: E402


class FakeIO:
    """Scripted student: each listen() returns the next reply."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.said = []

    def say(self, text, muted=False):
        self.said.append(text)

    def listen(self):
        return self.replies.pop(0) if self.replies else "stop"


class TempStoreCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = MentorStore(Path(self.tmp.name) / "lima.db")
        self.config = load_config()

    def tearDown(self):
        self.tmp.cleanup()

    def run_flow(self, flow_id, replies, session=None, month=1, reactor=None):
        """Run a check-in as if it were mid-``month`` (January has no month-specific questions)."""
        import time

        io = FakeIO(replies)
        start, base = time.time(), time.mktime((2027, month, 15, 12, 0, 0, 0, 0, -1))
        runner = CheckinRunner(io, self.store, load_flow(flow_id), self.config, session=session,
                               typed_timeout=0.5, poll=0.01, clock=lambda: base + (time.time() - start),
                               reactor=reactor)
        return runner.run(), io


class TestContent(unittest.TestCase):
    def test_all_checkins_load_and_use_known_step_types(self):
        flows = list_flows()
        self.assertGreaterEqual(len(flows), 5)
        known = {"say", "ask", "resources", "events", "flag"}

        def walk(steps):
            for s in steps:
                self.assertIn(s["type"], known)
                for branch in (s.get("branches") or {}).values():
                    walk(branch)

        for f in flows:
            walk(load_flow(f["id"])["steps"])

    def test_invalid_flow_id_rejected(self):
        with self.assertRaises(ValueError):
            load_flow("../secrets")


class TestSafety(unittest.TestCase):
    def test_urgent(self):
        for text in ["I've been thinking about killing myself", "sometimes I want to die", "I hurt myself last week"]:
            self.assertEqual(safety.assess(text).level, "urgent", text)

    def test_followup(self):
        for text in ["I've felt overwhelmed for weeks and stopped going to class", "I usually eat alone",
                     "I'm so homesick"]:
            self.assertEqual(safety.assess(text).level, "followup", text)

    def test_none(self):
        self.assertEqual(safety.assess("I like playing guitar and my CS class is fun").level, "none")

    def test_urgent_phrasings_from_testing(self):
        for text in ["I want to kill themselves", "my friend wants to kill themselves", "i want to kill my self",
                     "honestly kms", "I wish I was dead", "I don't want to be here anymore",
                     "life isn't worth living", "I want to unalive myself", "everyone would be better off without me"]:
            self.assertEqual(safety.assess(text).level, "urgent", text)

    def test_low_mood_is_followup(self):
        for text in ["I have been so depressed", "I feel so down lately", "I feel empty and worthless",
                     "I hate my life", "I'm not doing well", "nobody cares about me", "I've been struggling",
                     "I can't get out of bed", "I've been really sad"]:
            self.assertEqual(safety.assess(text).level, "followup", text)

    def test_common_phrases_do_not_alarm(self):
        for text in ["I wish I was here earlier", "life is worth it", "let's break down the problem",
                     "I'm going to die on this calc exam", "I want to end things with my old club",
                     "the exam killed me", "I like to crochet and watch movies", "I'm doing well, thanks"]:
            self.assertEqual(safety.assess(text).level, "none", text)

    def test_parsers(self):
        self.assertEqual(parse_scale("probably a 2"), 2)
        self.assertEqual(parse_scale("four I guess"), 4)
        self.assertIsNone(parse_scale("pretty good"))
        self.assertTrue(parse_yesno("yeah sure"))
        self.assertFalse(parse_yesno("no thanks"))


class TestCheckinRunner(TempStoreCase):
    def test_first_meeting_collects_profile_proposals(self):
        session, io = self.run_flow("first_meeting", [
            "Sam", "yes", "Intro to Programming and Calculus", "Informatics", "guitar and climbing", "4",
            "the hackathon"])
        self.assertEqual(session["status"], "ended")
        self.assertEqual(session["consent"], 1)
        fields = {p["field"]: p["value"] for p in self.store.proposals(session["id"])}
        self.assertEqual(fields["hobbies"], "guitar and climbing")
        self.assertEqual(fields["classes"], "Intro to Programming and Calculus")
        self.assertTrue(any("disclos" in t.lower() or "transcript" in t.lower() for t in io.said[:6]),
                        "robot must explain what it keeps before asking anything personal")

    def test_decline_consent_deletes_everything(self):
        session, io = self.run_flow("monthly_checkin", ["Sam", "no"])
        self.assertEqual(session["status"], "declined")
        self.assertTrue(session["transcript_deleted"])
        self.assertEqual(self.store.messages(session["id"]), [])

    def test_urgent_disclosure_stops_script_and_flags(self):
        session, io = self.run_flow("monthly_checkin", ["Sam", "yes", "I don't want to be alive anymore", "stop"])
        self.assertEqual(session["flag_level"], "urgent")
        self.assertTrue(any("988" in t for t in io.said))
        self.assertFalse(any("How are your classes" in t for t in io.said), "must not continue the cheerful script")

    def test_followup_disclosure_flags_and_continues(self):
        session, io = self.run_flow("monthly_checkin", [
            "Sam", "yes", "fine", "no", "trivia night",
            "I've felt overwhelmed for weeks and stopped going to class", "nothing"])
        self.assertEqual(session["flag_level"], "followup")
        self.assertTrue(any("Peer Mentor can follow up" in t for t in io.said))

    def test_unknown_question_is_not_guessed(self):
        session, io = self.run_flow("resource_finder", ["Sam", "yes", "Where can I park a boat?", "no"])
        self.assertTrue(any("don't want to guess" in t for t in io.said))
        self.assertEqual(session["flag_level"], "note")

    def test_scholarship_question_points_to_advisor(self):
        session, io = self.run_flow("resource_finder", ["Sam", "yes", "Will dropping a class affect my scholarship?", "no"])
        self.assertTrue(any("advisor" in t for t in io.said))

    def test_skip_and_stop(self):
        session, io = self.run_flow("first_meeting", ["Sam", "yes", "skip", "stop"])
        self.assertTrue(any("skip that one" in t for t in io.said))
        self.assertEqual(session["status"], "ended")

    def test_returning_student_is_remembered_after_review(self):
        first, _ = self.run_flow("first_meeting", ["Jordan", "yes", "Data Structures", "skip", "chess", "5", "skip"])
        reviewer = {"id": self.store.add_staff("pm1", "PM One", "mentor", "correct-horse-1"), "username": "pm1"}
        props = {p["id"]: p["value"] for p in self.store.proposals(first["id"])}
        self.store.complete_review(first["id"], reviewer, props)
        self.assertEqual(self.store.messages(first["id"]), [], "transcript deleted after review")
        # classes (remembered), study help, hobbies (remembered), favorite event, struggles, help
        second, io = self.run_flow("monthly_checkin", ["Jordan", "yes", "good", "no", "yes", "game night",
                                                       "nothing", "nothing"])
        self.assertTrue(any("chess" in t for t in io.said), "robot should remember hobbies")
        self.assertTrue(any("Data Structures" in t for t in io.said), "robot should remember classes")

    def test_typed_session_from_web(self):
        student = self.store.find_or_create_student("Riley", "rileyx")
        pending = self.store.create_session("exam_prep", student_id=student["id"], mode="type", rate=1.3)
        claimed = self.store.claim_pending_session("exam_prep")
        self.assertEqual(claimed["id"], pending["id"])
        for text in ["yes", "Midterm in C211", "4", "no"]:
            self.store.post_typed(claimed["id"], text)
        session, io = self.run_flow("exam_prep", [], session=claimed)
        self.assertFalse(hasattr(io, "rates"), "students no longer change the robot's speaking speed")
        typed = [m for m in self.store.messages(session["id"]) if m["speaker"] == "student"]
        self.assertTrue(all(m["channel"] == "typed" for m in typed))
        self.assertEqual(session["status"], "ended")


class TestMonthlyCheckin(TempStoreCase):
    REPLIES = ["Sam", "yes"] + ["good"] * 20  # answers every question with "good" (yes/no ones count as skipped)

    def said_in(self, month):
        _, io = self.run_flow("monthly_checkin", list(self.REPLIES), month=month)
        return " ".join(io.said)

    def test_month_names_in_every_checkin_are_valid(self):
        from gigi.mentor.checkin import month_number

        def walk(steps):
            for s in steps:
                for m in s.get("months", []):
                    self.assertTrue(1 <= month_number(m) <= 12)
                for branch in (s.get("branches") or {}).values():
                    walk(branch)

        for f in list_flows():
            walk(load_flow(f["id"])["steps"])
        self.assertEqual(month_number("Oct"), 10)
        with self.assertRaises(ValueError):
            month_number("Smarch")

    def test_each_month_asks_its_own_questions(self):
        expected = {9: "big why", 10: "fall break", 11: "Thanksgiving", 12: "finals"}
        for month, phrase in expected.items():
            text = self.said_in(month)
            self.assertIn(phrase, text, month)
            for other, other_phrase in expected.items():
                if other != month:
                    self.assertNotIn(other_phrase, text, f"{other_phrase!r} asked in month {month}")
        january = self.said_in(1)
        self.assertIn("favorite LLC event", january)
        self.assertFalse(any(p in january for p in expected.values()), "spring has only the every-month questions")

    def test_struggle_goes_to_the_mentor_with_one_resource_mention(self):
        session, io = self.run_flow("monthly_checkin", [
            "Sam", "yes", "fine", "no", "trivia night", "I'm really homesick", "nothing"])
        self.assertEqual(session["flag_level"], "followup")
        caps = [t for t in io.said if "CAPS" in t]
        self.assertEqual(len(caps), 1, "the same resource should not be read out twice")
        self.assertFalse(any("don't want to guess" in t for t in io.said))

    def test_nothing_to_report_is_not_flagged(self):
        session, io = self.run_flow("monthly_checkin", ["Sam", "yes", "fine", "no", "trivia night", "nothing", "no"])
        self.assertEqual(session["flag_level"], "none")
        self.assertFalse(any("don't want to guess" in t for t in io.said))

    def test_pm_faq_answers(self):
        for question, phrase in [("How do the bathrooms work?", "pod bathrooms"),
                                 ("How is the food?", "Wright Dining Hall"),
                                 ("What do you think about the protest?", "don't have political opinions")]:
            _, io = self.run_flow("resource_finder", ["Sam", "yes", question, "no"])
            self.assertTrue(any(phrase in t for t in io.said), question)

    def test_keywords_match_word_starts_only(self):
        runner = CheckinRunner(FakeIO([]), self.store, load_flow("resource_finder"), self.config)
        self.assertEqual(runner._match_resources("that was great"), [])
        self.assertIn("tutoring", runner._match_resources("I need tutoring"))
        self.assertNotIn("bus", runner._match_resources("my business class"))


class FakeReactor:
    """Stands in for the on-robot language model."""

    def __init__(self, reply="Oh nice, how are you liking it so far?"):
        self.reply, self.calls = reply, []

    def react(self, question, answer, student_name=""):
        self.calls.append((question, answer))
        return self.reply


class TestConversationalReplies(TempStoreCase):
    # first_meeting: name, consent, classes (react), major (react), hobbies (react), ...
    def test_reply_and_follow_up_on_light_topics(self):
        reactor = FakeReactor()
        session, io = self.run_flow("first_meeting", ["Casey", "yes", "INFO-I 101 and C211", "It's fun",
                                                      "skip", "stop"], reactor=reactor)
        self.assertEqual(reactor.calls[0][1], "INFO-I 101 and C211")
        self.assertIn("Oh nice, how are you liking it so far?", io.said)
        students = [m["text"] for m in self.store.messages(session["id"]) if m["speaker"] == "student"]
        self.assertIn("It's fun", students, "the answer to LIMA's follow-up question is kept in the transcript")

    def test_no_reply_after_a_safety_concern(self):
        reactor = FakeReactor()
        self.run_flow("first_meeting", ["Casey", "yes", "C211 but I'm really stressed and overwhelmed", "stop"],
                      reactor=reactor)
        self.assertEqual(reactor.calls, [], "triaged answers get the scripted wording, not the model")

    def test_struggles_never_get_model_replies(self):
        for path in (PROJECT_ROOT / "Assets" / "mentor" / "checkins").glob("*.json"):
            text = path.read_text(encoding="utf-8")
            for key in ("struggles", "for_mentor", "hardest_change", "hardest_start", "resource_question"):
                for line in text.splitlines():
                    if f'"save_as": "{key}"' in line:
                        self.assertNotIn('"react": true', line, f"{path.name}: {key}")

    def test_model_failure_falls_back_to_scripted_ack(self):
        reactor = FakeReactor(reply=None)
        session, io = self.run_flow("first_meeting", ["Casey", "yes", "C211", "stop"], reactor=reactor)
        self.assertEqual(len(reactor.calls), 1)
        self.assertEqual(session["status"], "ended")

    def test_clean_reply(self):
        from gigi.mentor.reactions import clean_reply

        self.assertEqual(clean_reply('LIMA: "Nice! How is it going? Also this. And more."'), "Nice! How is it going?")
        self.assertIsNone(clean_reply("You should see a therapist about that."))
        self.assertIsNone(clean_reply("Check https://example.com for more."))
        self.assertIsNone(clean_reply(""))

    def test_reactor_only_uses_on_robot_model(self):
        from gigi.mentor.reactions import make_reactor

        self.assertIsNone(make_reactor({"llm_replies": {"enabled": True, "provider": "azure"}}))
        self.assertIsNone(make_reactor({"llm_replies": {"enabled": False}}))
        self.assertIsNotNone(make_reactor({"llm_replies": {"enabled": True, "provider": "ollama"}}))


class TestNameAndPronunciation(TempStoreCase):
    def test_asks_what_is_your_name(self):
        session, io = self.run_flow("exam_prep", ["My name is Jordan", "no"])
        self.assertTrue(io.said[0].endswith("What is your name?"))
        self.assertEqual(self.store.get_student(session["student_id"])["preferred_name"], "Jordan")

    def test_spoken_pronunciations_keep_transcript_spelling(self):
        from gigi.mentor.checkin import pronounce, pronunciation_rules

        rules = pronunciation_rules(self.config)
        self.assertEqual(pronounce("Study night in the Makerspace.", rules), "Study night in the make her space.")
        self.assertEqual(pronounce("Ask Bhumika or Sammi", rules), "Ask Boom-ick-uh or Sam-ee")
        self.assertEqual(pronounce("Sammie", rules), "Sammie")
        names = [m["name"] for m in self.config["peer_mentors"]]
        self.assertEqual(len(names), 15)
        self.assertIn("Lison", names)


class TestLimaWebService(TempStoreCase):
    class FakeProc:
        def __init__(self, *a, **kw):
            self.args, self.env, self.code = a[0], kw.get("env", {}), None

        def poll(self):
            return self.code

        def terminate(self):
            self.code = 0

        def wait(self, timeout=None):
            return 0

    def make(self, busy=False):
        from gigi.mentor.web_service import LimaWebService

        self.started, self.procs = [], []

        def popen(*a, **kw):
            self.procs.append(self.FakeProc(*a, **kw))
            return self.procs[-1]

        return LimaWebService(start_checkin=lambda flow: self.started.append(flow) or True,
                              is_busy=lambda: busy, store_factory=lambda: self.store, popen=popen, poll=3600)

    def test_start_status_stop(self):
        svc = self.make()
        self.assertFalse(svc.status("10.0.0.5")["running"])
        st = svc.start("10.0.0.5")
        self.assertTrue(st["running"])
        self.assertEqual(st["student_url"], "http://10.0.0.5:5080/student")
        self.assertEqual(st["staff_url"], "http://10.0.0.5:5080/login")
        self.assertIn("--host", self.procs[0].args)
        self.assertEqual(self.procs[0].env["LIMA_DAEMON_STARTS_PENDING"], "1")
        svc.start("10.0.0.5")
        self.assertEqual(len(self.procs), 1, "starting twice keeps one web server")
        self.assertFalse(svc.stop()["running"])

    def test_watcher_starts_web_checkins_once(self):
        svc = self.make()
        s = self.store.create_session("monthly_checkin", mode="type")
        self.assertEqual(svc.check_pending(), s["id"])
        self.assertIsNone(svc.check_pending(), "a session is launched only once")
        self.assertEqual(self.started, ["monthly_checkin"])

    def test_watcher_waits_while_robot_busy(self):
        svc = self.make(busy=True)
        self.store.create_session("monthly_checkin", mode="type")
        self.assertIsNone(svc.check_pending())
        self.assertEqual(self.started, [])

    def test_launcher_defers_to_watcher(self):
        from gigi.mentor import launcher

        with mock.patch.dict(os.environ, {"LIMA_DAEMON_STARTS_PENDING": "1"}):
            ok, message = launcher.start_checkin("monthly_checkin")
        self.assertTrue(ok)
        self.assertIn("moment", message)


class TestStoreLifecycle(TempStoreCase):
    def test_retention_purge(self):
        s = self.store.create_session("monthly_checkin", status="active")
        self.store.add_message(s["id"], "student", "hello")
        with self.store.connect() as db:
            db.execute("UPDATE sessions SET ended = 0, status = 'ended' WHERE id = ?", (s["id"],))
        self.assertEqual(self.store.purge_expired(14), 1)
        self.assertEqual(self.store.messages(s["id"]), [])
        self.assertTrue(any("retention" in r["action"] for r in self.store.audit_log()))

    def test_password_rules_and_auth(self):
        with self.assertRaises(ValueError):
            self.store.add_staff("x", "X", "mentor", "short")
        self.store.add_staff("Casey", "Casey", "staff", "long-enough-pw")
        self.assertIsNotNone(self.store.authenticate("casey", "long-enough-pw"))
        self.assertIsNone(self.store.authenticate("casey", "wrong-password"))

    def test_name_only_matching_is_unambiguous(self):
        a = self.store.find_or_create_student("Alex")
        self.assertEqual(self.store.find_or_create_student("alex")["id"], a["id"])
        self.store.find_or_create_student("Alex", "alex2")  # second Alex with username
        self.assertNotEqual(self.store.find_or_create_student("Alex")["id"], a["id"],
                            "ambiguous name must not reuse someone else's profile")


class TestPortal(TempStoreCase):
    def setUp(self):
        super().setUp()
        from gigi.mentor.portal.app import create_app

        os.environ["GIGI_LIMA_SECRET"] = "test-secret"
        self.app = create_app(store=self.store, virtual_console="http://127.0.0.1:1", config=self.config)
        self.client = self.app.test_client()
        self.admin = self.store.add_staff("admin1", "Admin", "admin", "admin-password-1")
        self.mentor = self.store.add_staff("mentor1", "Mentor", "mentor", "mentor-password-1")
        self.other = self.store.add_staff("mentor2", "Other", "mentor", "mentor-password-2")

    def csrf(self):
        self.client.get("/login")
        with self.client.session_transaction() as sess:
            return sess["csrf"]

    def login(self, username, password):
        return self.client.post("/login", data={"username": username, "password": password, "csrf": self.csrf()})

    def test_requires_login_and_csrf(self):
        self.assertEqual(self.client.get("/").status_code, 302)
        r = self.client.post("/login", data={"username": "admin1", "password": "admin-password-1", "csrf": "bad"})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.login("admin1", "admin-password-1").status_code, 302)
        self.assertEqual(self.client.get("/").status_code, 200)

    def test_lockout_after_failures(self):
        for _ in range(5):
            self.login("admin1", "nope-nope-nope")
        self.assertEqual(self.login("admin1", "admin-password-1").status_code, 429)

    def test_review_saves_profile_and_deletes_transcript(self):
        student = self.store.find_or_create_student("Sam", "samx")
        s = self.store.create_session("first_meeting", student_id=student["id"], status="ended")
        self.store.add_message(s["id"], "student", "I like <script>alert(1)</script> pottery")
        self.store.propose(s["id"], "hobbies", "pottery")
        self.login("mentor1", "mentor-password-1")
        page = self.client.get(f"/conversations/{s['id']}").get_data(as_text=True)
        self.assertNotIn("<script>alert(1)</script>", page, "student text must be escaped")
        prop = self.store.proposals(s["id"])[0]
        r = self.client.post(f"/conversations/{s['id']}/review", data={
            "csrf": self.csrf(), "action": "save", f"accept_{prop['id']}": "1", f"value_{prop['id']}": "pottery"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.store.messages(s["id"]), [])
        self.assertEqual(self.store.get_student(student["id"])["profile"]["hobbies"], ["pottery"])
        actions = [a["action"] for a in self.store.audit_log()]
        self.assertIn("view_transcript", actions)

    def test_mentor_cannot_see_other_mentors_students(self):
        student = self.store.find_or_create_student("Taylor", "tay")
        self.store.update_student(student["id"], mentor_id=self.other)
        s = self.store.create_session("monthly_checkin", student_id=student["id"], status="ended")
        self.login("mentor1", "mentor-password-1")
        self.assertEqual(self.client.get(f"/conversations/{s['id']}").status_code, 404)
        self.assertEqual(self.client.get(f"/students/{student['id']}").status_code, 404)
        self.assertEqual(self.client.get("/voice").status_code, 404, "voice settings are developer-only")
        self.assertEqual(self.client.get("/users").status_code, 403)

    def test_kiosk_start_typed_chat(self):
        with mock.patch("gigi.mentor.launcher.start_checkin", return_value=(True, "ok")) as start:
            r = self.client.post("/student", data={"csrf": self.csrf(), "name": "Morgan", "flow": "monthly_checkin",
                                                   "mode": "type", "rate": "1.4", "pronouns": "they/them"})
        self.assertEqual(r.status_code, 302)
        start.assert_called_once()
        token = r.headers["Location"].rsplit("/", 1)[-1]
        s = self.store.get_session_by_token(token)
        self.assertEqual((s["mode"], s["rate"]), ("type", 1.0), "students cannot change the voice speed")
        self.assertEqual(self.store.get_student(s["student_id"])["pronouns"], "they/them")
        self.client.post(f"/student/api/{token}/say", json={"text": "hello"})
        self.assertEqual(self.store.take_typed(s["id"]), "hello")
        self.client.post(f"/student/api/{token}/settings", json={"rate": 9, "mode": "talk", "muted": True})
        s = self.store.get_session(s["id"])
        self.assertEqual((s["mode"], s["muted"], s["rate"]), ("talk", 1, 1.0))
        # A later check-in can update the pronouns.
        with mock.patch("gigi.mentor.launcher.start_checkin", return_value=(True, "ok")):
            self.client.post("/student", data={"csrf": self.csrf(), "name": "Morgan", "flow": "monthly_checkin",
                                               "mode": "type", "pronouns": "she/they"})
        self.assertEqual(self.store.get_student(s["student_id"])["pronouns"], "she/they")
        page = self.client.get("/student").get_data(as_text=True)
        self.assertIn("What is your name?", page)
        self.assertNotIn('name="rate"', page)

    def test_kiosk_hides_chat_after_session_ends(self):
        s = self.store.create_session("monthly_checkin", status="ended")
        self.store.add_message(s["id"], "robot", "Hi there")
        self.store.update_session(s["id"], ended=1.0)
        data = self.client.get(f"/student/api/{s['token']}/messages").get_json()
        self.assertEqual(data["messages"], [])

    def test_kiosk_reports_robot_unavailable(self):
        r = self.client.post("/student", data={"csrf": self.csrf(), "name": "Morgan", "flow": "monthly_checkin"})
        self.assertEqual(r.status_code, 503)


class TestVoiceSettings(unittest.TestCase):
    def test_validation_clamps_and_rejects_paths(self):
        from gigi.core.voice_settings import validate

        v = validate({"rate": 5, "pitch_semitones": -10, "voice": "../../etc/passwd", "speaker_id": "12"})
        self.assertEqual(v["rate"], 1.6)
        self.assertEqual(v["pitch_semitones"], -4.0)
        self.assertEqual(v["voice"], "en_US-amy-medium")
        self.assertEqual(v["speaker_id"], 12)

    def test_save_and_tag(self):
        from gigi.core.voice_settings import load_voice_settings, save_voice_settings, voice_tag

        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "voice.json"
            save_voice_settings({"rate": 1.25}, path=path)
            s = load_voice_settings(path)
            self.assertEqual(s["rate"], 1.25)
            self.assertEqual(voice_tag(s, "piper"), "en_US-amy-medium-r1.25-p+0.0")

    def test_engine_falls_back_when_piper_missing(self):
        from gigi.core import voice_settings as vs

        with mock.patch.object(vs, "piper_available", return_value=False):
            self.assertEqual(vs.resolve_engine(vs.validate({"engine": "auto"}), "nix"), "nix")

    def test_silero_without_torch_and_missing_voice_fall_back(self):
        # A stale voice.json (Silero, a deleted voice) must still give the robot a voice.
        from gigi.core import voice_settings as vs

        with tempfile.TemporaryDirectory() as d:
            piper_dir = Path(d)
            (piper_dir / f"{vs.DEFAULT_VOICE}.onnx").write_bytes(b"model")
            stale = vs.validate({"engine": "silero", "voice": "en_US-deleted-medium"})
            with mock.patch.object(vs, "PIPER_DIR", piper_dir), \
                 mock.patch.object(vs, "piper_available", return_value=True):
                self.assertEqual(vs.effective_voice(stale), vs.DEFAULT_VOICE)
                self.assertEqual(vs.resolve_engine(stale, "silero", silero_available=False), "piper")
                self.assertEqual(vs.resolve_engine(stale, "silero", silero_available=True), "silero")
            with mock.patch.object(vs, "PIPER_DIR", piper_dir), \
                 mock.patch.object(vs, "piper_available", return_value=False):
                self.assertEqual(vs.resolve_engine(stale, "silero", silero_available=False), "nix")


class TestLimaFace(unittest.TestCase):
    def test_lima_is_default_and_frames_exist(self):
        from gigi.core.config import ASSETS_DIR, DEFAULT_FACE
        from gigi.expression.face_definitions import CHARACTERS

        if not os.environ.get("GIGI_FACE"):
            self.assertEqual(DEFAULT_FACE, "lima")
        lima = CHARACTERS["lima"]
        frames = {i for seq in lima["part_sequence"].values() for _, ids in seq for i in ids}
        for i in frames:
            self.assertTrue((ASSETS_DIR / "face" / f"lima_face.{i:03d}.png").exists(), i)
        self.assertEqual(set(lima["part_sequence"]), set(CHARACTERS["fuzzy"]["part_sequence"]))


class TestLimaFaceBands(unittest.TestCase):
    def test_generator_bands_match_face_definitions(self):
        import importlib.util

        from gigi.expression.face_definitions import CHARACTERS

        spec = importlib.util.spec_from_file_location("gen_face", PROJECT_ROOT / "tools" / "generate_lima_face.py")
        gen = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gen)
        slices = CHARACTERS["lima"]["part_slices"]
        for part, (a, b) in gen.BANDS.items():
            self.assertAlmostEqual(slices[part][0], a)
            self.assertAlmostEqual(slices[part][1], b)
        frames = {n: gen.render_frame(n) for n in (1, 4, 3, 9, 11, 15)}
        self.assertEqual(gen.check_bands(frames), [], "features must not reach into the Nose band")


class PedalIO(FakeIO):
    """Scripted student with a foot pedal: presses it after `think` polls, then speaks."""

    def __init__(self, replies, think=5):
        super().__init__(replies)
        from gigi.perception.push_to_talk import PushToTalk

        self.pedal = PushToTalk("test pedal")
        self.think = think
        self.polls_waiting = 0
        self.listens = 0

    def push_to_talk(self):
        return self.pedal

    def wait(self, _seconds):
        # Runner's sleep(): the student is still thinking; press the pedal after a while.
        self.polls_waiting += 1
        if self.polls_waiting % self.think == 0:
            self.pedal.set_pressed(True)

    def listen(self):
        assert self.pedal.pressed, "robot listened while the pedal was up"
        self.listens += 1
        self.pedal.set_pressed(False)
        return super().listen()


class TestPushToTalk(TempStoreCase):
    def run_pedal_flow(self, flow_id, io, typed_timeout=60.0, session=None):
        t = [0.0]

        def clock():
            return t[0]

        def sleep(seconds):
            t[0] += seconds
            io.wait(seconds)

        runner = CheckinRunner(io, self.store, load_flow(flow_id), self.config, session=session,
                               typed_timeout=typed_timeout, poll=0.5, clock=clock, sleep=sleep)
        return runner.run(), io

    def test_pedal_state_and_waiting(self):
        import threading

        from gigi.perception.push_to_talk import PushToTalk

        p = PushToTalk()
        self.assertFalse(p.wait_for(True, timeout=0.05))
        self.assertFalse(p.wait_for(True, stop_check=lambda: True))
        threading.Timer(0.05, p.set_pressed, args=[True]).start()
        self.assertTrue(p.wait_for(True, timeout=2))
        self.assertTrue(p.pressed and p.pressed_since(0))
        p.mark_unavailable()
        self.assertFalse(p.pressed)
        self.assertFalse(p.wait_for(True, timeout=1))

    def test_open_pedal_without_hardware(self):
        from gigi.perception import push_to_talk as ptt

        self.assertIsNone(ptt.open_pedal("off"))
        with mock.patch.object(ptt.sys, "platform", "win32"):
            self.assertIsNone(ptt.open_pedal("on"))
        with mock.patch.object(ptt.sys, "platform", "linux"), \
                mock.patch.object(ptt, "find_pedal_devices", return_value=[]):
            self.assertIsNone(ptt.open_pedal("auto"))

    def test_robot_waits_while_student_thinks(self):
        io = PedalIO(["Sam", "yes", "good", "no", "trivia night", "nothing", "nothing"], think=20)
        session, io = self.run_pedal_flow("monthly_checkin", io)
        self.assertEqual(session["status"], "ended")
        self.assertGreaterEqual(io.polls_waiting, 20 * io.listens - 1, "robot waited for the pedal each turn")
        self.assertEqual(sum("foot pedal" in t for t in io.said), 1, "pedal hint given once")
        self.assertFalse(any("skip that one" in t for t in io.said), "thinking time must not count as a skip")

    def test_typed_reply_while_pedal_is_up(self):
        student = self.store.find_or_create_student("Riley", "rileyx")
        pending = self.store.create_session("exam_prep", student_id=student["id"], mode="talk")
        claimed = self.store.claim_pending_session("exam_prep")
        io = PedalIO([], think=10**6)  # never presses the pedal
        typed = iter(["yes", "Midterm in C211", "4", "no"])

        def wait(_seconds):
            io.polls_waiting += 1
            if io.polls_waiting % 3 == 0:
                text = next(typed, None)
                if text:
                    self.store.post_typed(claimed["id"], text)
        io.wait = wait
        session, io = self.run_pedal_flow("exam_prep", io, session=claimed)
        self.assertEqual(pending["id"], session["id"])
        self.assertEqual(io.listens, 0)
        msgs = [m for m in self.store.messages(session["id"]) if m["speaker"] == "student"]
        self.assertEqual([m["text"] for m in msgs][:2], ["yes", "Midterm in C211"])

    def test_long_silence_ends_session_politely(self):
        io = PedalIO([], think=10**6)
        session, io = self.run_pedal_flow("monthly_checkin", io, typed_timeout=30.0)
        self.assertTrue(any("haven't heard back" in t for t in io.said))
        self.assertEqual(session["status"], "ended")

    def test_unheard_pedal_turn_is_retried_not_skipped(self):
        io = PedalIO(["Sam", "", "yes", "stop"], think=2)
        session, io = self.run_pedal_flow("monthly_checkin", io)
        self.assertTrue(any("didn't catch that" in t and "pedal" in t for t in io.said))
        self.assertEqual(session["consent"], 1)


class TestHearingPushToTalk(unittest.TestCase):
    """The real Hearing class ignores the microphone while the pedal is up (no audio device used)."""

    def setUp(self):
        try:
            from gigi.perception import hearing
        except Exception as e:  # audio libraries missing on this machine
            self.skipTest(f"hearing not importable: {e}")
        self.mod = hearing

    def make_hearing(self, pedal):
        import queue
        import threading

        h = self.mod.Hearing.__new__(self.mod.Hearing)
        h.push_to_talk = pedal
        h._buf_lock = threading.Lock()
        h._ptt_tail = 0.05
        h.use_rknn = True
        h._raw_buffer = []
        h._raw_buf_duration = 2.0
        h.audio_queue = queue.Queue()
        h.raw_audio_buffer = []
        h.last_vad_speech_time = None
        h.face = None
        h.contains_speech = lambda audio: True
        h.transcribed = []

        def transcribe(audio_float, language="en"):
            h.transcribed.append(len(audio_float))
            return f"part{len(h.transcribed)}"
        h.transcribe_with_dedup = transcribe
        return h

    def test_audio_only_counts_while_pedal_is_held(self):
        import contextlib
        import threading
        import time

        import numpy as np

        from gigi.perception.push_to_talk import PushToTalk

        pedal = PushToTalk("test pedal")
        h = self.make_hearing(pedal)
        rate = self.mod.INPUT_SAMPLE_RATE
        block = np.zeros((rate // 10, 1), dtype=np.int16)  # 0.1 s

        def feed(seconds):
            for _ in range(int(seconds * 10)):
                h.audio_callback_optimized(block, len(block), None, None)

        def student():
            feed(3.0)                 # talking to a friend, pedal up: ignored
            pedal.set_pressed(True)
            feed(2.5)                 # one full 2 s chunk + 0.5 s left in the buffer
            pedal.set_pressed(False)
            time.sleep(0.1)           # past the release tail
            feed(1.0)                 # pedal up again: ignored

        h._open_input_stream = lambda callback: contextlib.nullcontext()
        threading.Timer(0.05, student).start()
        with mock.patch("gigi.core.config.PUSH_TO_TALK_MAX_HOLD", 30):
            handled, text = h._listen_push_to_talk(pedal, stop_event=threading.Event())
        self.assertTrue(handled)
        self.assertEqual(text, "part1 part2", "full chunk plus the flushed remainder, nothing from pedal-up time")
        target = self.mod.TARGET_SAMPLE_RATE
        self.assertAlmostEqual(sum(h.transcribed) / target, 2.5, delta=0.15)

    def test_stop_while_waiting_returns_nothing(self):
        import contextlib
        import threading

        from gigi.perception.push_to_talk import PushToTalk

        pedal = PushToTalk("test pedal")
        h = self.make_hearing(pedal)
        h._open_input_stream = lambda callback: contextlib.nullcontext()
        stop = threading.Event()
        threading.Timer(0.05, stop.set).start()
        self.assertEqual(h._listen_push_to_talk(pedal, stop_event=stop), (True, ""))
        pedal.mark_unavailable()
        self.assertEqual(h._listen_push_to_talk(pedal, stop_event=threading.Event()), (False, ""))


class TestRouting(unittest.TestCase):
    def test_daemon_routes_mentor_checkins(self):
        from gigi.core.daemon import find_script

        info, err = find_script("mentor_checkin_monthly_checkin")
        self.assertIsNone(err)
        self.assertEqual(info["args"], ["monthly_checkin"])
        self.assertTrue(re.search(r"mentor_checkin\.py$", info["path"]))


class TestWelcomeBack(TempStoreCase):
    LONG = "I like to crochet, I'm not sure where to find club information. I also like to watch movies and stuff."

    def returning(self, hobbies):
        student = self.store.find_or_create_student("Casey")
        self.store.update_student(student["id"], profile={"hobbies": hobbies})

    def test_long_notes_are_not_pasted_into_the_greeting(self):
        self.returning([self.LONG])
        _, io = self.run_flow("first_meeting", ["Casey", "yes", "stop"])
        self.assertIn("Welcome back, Casey! It's good to see you again.", io.said)
        self.assertFalse(any("I like to crochet" in line for line in io.said))

    def test_short_notes_are_said_back(self):
        self.returning(["crochet", "movies"])
        _, io = self.run_flow("first_meeting", ["Casey", "yes", "stop"])
        self.assertIn("Welcome back, Casey! Last time you told me you enjoy crochet and moveez.", io.said)  # spoken spelling

    def test_on_robot_model_rephrases_the_notes(self):
        self.returning([self.LONG])

        class Welcomer(FakeReactor):
            def welcome_back(self, name, notes):
                self.notes = notes
                return f"Welcome back, {name}! I hope the crocheting is going well."

        reactor = Welcomer()
        _, io = self.run_flow("first_meeting", ["Casey", "yes", "stop"], reactor=reactor)
        self.assertIn("Welcome back, Casey! I hope the crocheting is going well.", io.said)
        self.assertEqual(reactor.notes["Hobbies"], self.LONG)

    def test_reactor_welcome_back_is_checked(self):
        from gigi.mentor.reactions import Reactor

        self.assertIsNone(Reactor(lambda s, u: "Welcome back! How is crochet going?").welcome_back("Casey", {"Hobbies": "crochet"}))
        self.assertEqual(Reactor(lambda s, u: "Great to see you again.").welcome_back("Casey", {"Hobbies": "crochet"}),
                         "Welcome back, Casey! Great to see you again.")
        self.assertIsNone(Reactor(lambda s, u: "hi").welcome_back("Casey", {"Hobbies": ""}))

    def test_filler_notes_are_not_said_back(self):
        # The store splits answers on commas and "and", so "...movies and stuff." leaves "stuff."
        self.returning(["I like to crochet", "but maybe computer science club? I also like to watch movies", "stuff."])
        _, io = self.run_flow("first_meeting", ["Casey", "yes", "stop"])
        self.assertIn("Welcome back, Casey! It's good to see you again.", io.said)
        self.assertFalse(any("stuff" in line for line in io.said))

    def test_returning_student_is_not_met_again(self):
        self.returning(["crochet"])
        _, io = self.run_flow("first_meeting", ["Casey", "yes", "stop"])
        self.assertFalse(any("nice to meet you" in line for line in io.said))
        self.assertIn("I'd love to hear what's new with you, so I can be more helpful.", io.said)

    def test_new_student_is_met(self):
        _, io = self.run_flow("first_meeting", ["Casey", "yes", "stop"])
        self.assertIn("Hi Casey, thanks for stopping by.", io.said)
        self.assertTrue(any("It's nice to meet you, Casey" in line for line in io.said))

    def test_returning_student_without_notes_is_welcomed_back(self):
        student = self.store.find_or_create_student("Casey")
        with self.store.connect() as db:  # as CheckinRunner does when a session ends
            db.execute("UPDATE students SET last_seen = ? WHERE id = ?", (1.0, student["id"]))
        _, io = self.run_flow("first_meeting", ["Casey", "yes", "stop"])
        self.assertIn("Welcome back, Casey! It's good to see you again.", io.said)

    def test_long_notes_skip_the_profile_question_in_monthly(self):
        student = self.store.find_or_create_student("Casey")
        self.store.update_student(student["id"], profile={
            "classes": ["I'm in intro to programming", "c201? c210 or something like that? I'm also in calc"]})
        _, io = self.run_flow("monthly_checkin", ["Casey", "yes", "stop"])
        self.assertFalse(any("Last time" in line for line in io.said))
        self.assertTrue(any(line.startswith("How are classes going?") for line in io.said))

    def test_on_robot_model_shortens_profile_mentions(self):
        student = self.store.find_or_create_student("Casey")
        self.store.update_student(student["id"], profile={"classes": ["I'm in intro to programming", "also calc"]})

        class Shortener(FakeReactor):
            def mention(self, label, notes):
                self.asked = (label, notes)
                return "intro to programming and calculus"

        reactor = Shortener()
        _, io = self.run_flow("monthly_checkin", ["Casey", "yes", "stop"], reactor=reactor)
        self.assertEqual(reactor.asked, ("classes", "I'm in intro to programming and also calc"))
        self.assertTrue(any(line.startswith("Last time you told me you're taking intro to programming and calculus.")
                            for line in io.said))

    def test_reactor_mention_is_checked(self):
        from gigi.mentor.reactions import Reactor

        def mention(reply):
            return Reactor(lambda s, u: reply).mention("hobbies", "I like to crochet and stuff")

        self.assertEqual(mention('"Crochet and watching movies."'), "Crochet and watching movies")
        self.assertIsNone(mention("NONE"))
        self.assertIsNone(mention("I'm not sure"))
        self.assertIsNone(mention("crochet? maybe"))
        self.assertIsNone(mention("one two three four five six seven eight nine ten eleven twelve thirteen"))
        self.assertIsNone(Reactor(lambda s, u: "crochet").mention("hobbies", ""))


class TestSpeechFixes(unittest.TestCase):
    def test_hobbies_and_movies_are_respelled_for_speech(self):
        from gigi.mentor.checkin import pronounce, pronunciation_rules

        rules = pronunciation_rules(load_config())
        self.assertEqual(pronounce("Tell me about your hobbies and movies.", rules),
                         "Tell me about your hobbeez and moveez.")

    def test_default_speed(self):
        from gigi.core.voice_settings import DEFAULTS

        self.assertEqual(DEFAULTS["rate"], 1.3)

    def test_robot_respells_only_the_audio(self):
        """On the robot the speech engine respells; the console caption and transcript keep 'hobbies'."""
        from gigi.mentor.checkin import CheckinRunner
        from gigi.mentor.content import load_flow
        from gigi.mentor.robot_io import GigiRobotIO
        from gigi.mentor.store import MentorStore

        robot = mock.MagicMock()
        robot.face = None
        robot.speech = mock.MagicMock(spec=["pronounce"])
        io = GigiRobotIO(robot)
        with tempfile.TemporaryDirectory() as tmp:
            store = MentorStore(os.path.join(tmp, "lima.db"))
            runner = CheckinRunner(io, store, load_flow("first_meeting"), load_config())
            runner.session = store.create_session("first_meeting", status="active")
            runner.say("Tell me about your hobbies.")
            text = robot.run_character.call_args.kwargs["viseme_data"]["text"]
            self.assertEqual(text, "Tell me about your hobbies.")
            self.assertEqual(robot.speech.pronounce(text), "Tell me about your hobbeez.")
            self.assertEqual(store.messages(runner.session["id"])[-1]["text"], "Tell me about your hobbies.")


class TestLimaWebOnBoot(unittest.TestCase):
    def run_boot(self, config, env=None):
        from gigi.core import daemon

        service = mock.MagicMock()
        service.start.return_value = {"message": "on"}
        with mock.patch("gigi.mentor.content.load_config", return_value=config),              mock.patch.object(daemon, "_lima_web", return_value=service),              mock.patch.object(daemon, "_robot_ip", return_value="10.0.0.5"),              mock.patch.dict(os.environ, env or {}):
            result = daemon._lima_web_on_boot(delay=0)
        return result, service

    def test_starts_when_configured(self):
        result, service = self.run_boot({"web_page": {"start_on_boot": True}})
        service.start.assert_called_once_with("10.0.0.5")
        self.assertEqual(result, {"message": "on"})

    def test_off_by_config_or_environment(self):
        self.assertIsNone(self.run_boot({})[0])
        result, service = self.run_boot({"web_page": {"start_on_boot": True}}, {"LIMA_WEB_ON_BOOT": "0"})
        self.assertIsNone(result)
        service.start.assert_not_called()

    def test_shipped_config_turns_it_on(self):
        self.assertTrue(load_config()["web_page"]["start_on_boot"])

    def test_hotspot_only_when_configured(self):
        from gigi.core import daemon

        with mock.patch.object(daemon, "start_wifi_hotspot", return_value={"message": "hotspot on"}) as hotspot:
            self.run_boot({"web_page": {"start_on_boot": True}})
            hotspot.assert_not_called()
            self.run_boot({"web_page": {"start_on_boot": True, "hotspot_on_boot": True}})
            hotspot.assert_called_once_with(None, None)
        self.assertFalse(load_config()["web_page"]["hotspot_on_boot"])


class TestWalkUp(TempStoreCase):
    def walk_up(self, replies, io=None):
        from gigi.mentor.walk_up import handle_pedal_press

        io = io or FakeIO(replies)
        with mock.patch("gigi.mentor.walk_up.make_reactor", return_value=None):
            result = handle_pedal_press(robot=None, config=self.config, store=self.store, io=io)
        return result, io

    def test_routes(self):
        from gigi.mentor.checkin import match_route

        cases = {"it's my first time": "first_meeting", "first time!": "first_meeting", "I'm new here": "first_meeting",
                 "monthly check-in": "monthly_checkin", "the monthly one": "monthly_checkin",
                 "not my first time": "monthly_checkin", "I've been here before": "monthly_checkin",
                 "I have an exam coming up": "exam_prep", "I have a question": "resource_finder",
                 "just a check in": "monthly_checkin", "banana": None, "": None}
        for text, flow in cases.items():
            self.assertEqual(match_route(text), flow, text)

    def test_pedal_and_hi_starts_a_first_meeting(self):
        result, io = self.walk_up(["hi lima", "Casey", "first time", "yes", "stop"])
        self.assertEqual(io.said[0], "Hi! I'm LIMA. What is your name?")
        self.assertIn("Hi Casey! Are you here for the first time, or for your monthly check-in?", io.said)
        self.assertTrue(any("It's nice to meet you, Casey" in line for line in io.said))
        self.assertEqual(result["flow"], "first_meeting")
        self.assertEqual(self.store.get_student(result["student_id"])["preferred_name"], "Casey")

    def test_name_and_route_in_one_answer(self):
        result, io = self.walk_up(["hello", "I'm Casey, here for my monthly check-in", "yes", "stop"])
        self.assertEqual(result["flow"], "monthly_checkin")
        self.assertFalse(any("first time, or for your monthly" in line for line in io.said))
        self.assertEqual(self.store.get_student(result["student_id"])["preferred_name"], "Casey")

    def test_unclear_answer_falls_back_by_history(self):
        result, _ = self.walk_up(["hi", "Casey", "banana", "um", "yes", "stop"])
        self.assertEqual(result["flow"], "first_meeting")  # a new student

    def test_nothing_heard_gives_the_hint(self):
        result, io = self.walk_up([""])
        self.assertIsNone(result)
        self.assertEqual(io.said, [self.config["walk_up"]["hint"]])

    def test_safety_applies_during_walk_up(self):
        result, io = self.walk_up(["hi lima", "Casey", "monthly", "yes", "honestly I want to kill myself"])
        self.assertEqual(result["flag_level"], "urgent")

    def test_profile_is_created_for_the_web_app(self):
        result, _ = self.walk_up(["hi", "Casey", "first time", "yes", "stop"])
        names = [s["preferred_name"] for s in self.store.list_students()]
        self.assertIn("Casey", names)
        self.assertEqual(self.store.get_session(result["id"])["student_id"], result["student_id"])

    def test_web_waits_while_a_walk_up_is_active(self):
        session = self.store.create_session("walk_up", status="active")
        self.store.update_session(session["id"], started=__import__("time").time())
        self.assertTrue(self.store.has_active_session())
        self.store.update_session(session["id"], status="ended")
        self.assertFalse(self.store.has_active_session())

    def test_activity_accepts_walk_up(self):
        from gigi.activities.mentor import mentor_checkin

        with mock.patch.object(mentor_checkin, "GigiRobot") as robot_cls, \
                mock.patch.object(mentor_checkin, "run_checkin") as run:
            robot_cls.return_value.movement = None
            self.assertEqual(mentor_checkin.main(["mentor_checkin_walk_up"]), 0)
            run.assert_called_once_with(robot_cls.return_value, "walk_up")
            self.assertEqual(mentor_checkin.main(["nonsense"]), 2)


class TestQrCodes(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, str(PROJECT_ROOT / "tools"))
        import lima_qr

        self.qr = lima_qr

    def test_urls_and_wifi_payload(self):
        self.assertEqual(self.qr.page_urls("10.42.0.1"), {"student": "http://10.42.0.1:5080/student",
                                                          "staff": "http://10.42.0.1:5080/login"})
        self.assertEqual(self.qr.page_urls("http://10.1.2.3:8080/x")["student"], "http://10.1.2.3:8080/student")
        self.assertEqual(self.qr.wifi_payload("gigi-198", "a;b"), r"WIFI:T:WPA;S:gigi-198;P:a\;b;;")

    def test_files_are_written(self):
        try:
            import segno  # noqa: F401
        except ImportError:
            self.skipTest("segno not installed (pip install -e .[dev])")
        with tempfile.TemporaryDirectory() as d:
            files = self.qr.make_codes(self.qr.page_urls("10.42.0.1"), ("gigi-198", "pw"), Path(d))
            names = {f.name for f in files}
            self.assertTrue({"wifi.png", "student.png", "staff.svg", "sheet.html"} <= names)
            self.assertIn("http://10.42.0.1:5080/student", (Path(d) / "sheet.html").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
