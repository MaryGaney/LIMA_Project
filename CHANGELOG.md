# Changelog

Record every change under **Unreleased**: what changed, why, files touched, how it was validated (unit, virtual, or physical), and known gaps. Move entries under a dated heading when the robot image or a release is cut.

## Unreleased

### Added: expressive LIMA face (moods, natural blinks, listening badge) (2026-12-07)

**Why:** students should feel LIMA is listening and reacting, without awkward pauses or a stiff, robotic face. The face should match the conversation (warm for good news, sympathetic for struggles, calm for serious topics) and look lighter and more uplifting. The listening status indicator promised in our ethical statement also needed to actually show.

**What:**
- **New look:** `tools/generate_lima_face.py` v4. The default "mascot" style has glowing aqua eyes, eyebrows and a mouth on a deep navy screen. The eyebrows carry the emotion, thought dots appear while thinking, and open mouths are rounded. The older shapes remain as the "classic" style in four color themes (`--theme sunrise|sky|lavender|plum`); `--compare` shows them all. There are 31 frames (was 15).
- **Moods:** `listen`, `think`, `happy`, `empathy` and `calm`, each with its own eyes, mouth and blink (frames 16-31). They're registered in `face_definitions.py` (`moods`). `Face.set_mood()` makes a mood the resting face. Parts an animation doesn't use, and the closed mouth between words, follow the mood.
- **Choosing a mood:** new `mentor/emotion.py` uses transparent keyword rules built on the safety triage. Distress means calm for the rest of the session, struggling means empathy, good news means happy. `checkin.py` shows `listen` while waiting, `think` right after an answer, and the line's mood when speech starts.
- **Natural motion:** `Face.speaking_eyes()` and `run_character(face_data={"natural_blinks": True})` blink every few seconds while talking, over exactly the speech length. `GigiRobotIO.idle()` blinks while waiting for typing or the pedal. Listening blinks in `robot.py` use the mood's eyes. Muted (text-only) mode shows the line's mood instead of always smiling.
- **Listening badge:** `Assets/face/listening_ear.png` is now a transparent microphone badge. The old one was an RGB image with a checkerboard painted in, which showed as a gray square.
- Robot sync: `tools/bt_fleet_updater.py` (run by `update_gigis_bt.bat`) only copied the `fuzzy` face slices. It now also copies `lima_face.*.png` and the listening badge.
- Docs: new `docs/LIMA_FACE.md` (with images), updated `docs/LIMA_MENTOR.md` and `CLAUDE.md`. Tests: new `tests/test_lima_expressions.py`, added to CI.

**Validation:** unit tests: `test_lima_expressions` (17 tests) passes. `test_local_subsystems`, `test_activity_logic` and `test_bluetooth_compatibility` pass. `test_lima_mentor` and `test_virtual_robot` show the same 3 errors as before these changes (see known gaps). Virtual: a full December `monthly_checkin` was run on the virtual robot under Xvfb with the real face renderer. Faces were recorded per frame: listen, then think about 0.25 s after each answer, empathy for "stressed about my CS exam" and a finals rating of 2, happy for the greeting and "trivia night was so fun", and blinks during speech. Not run on the physical robot.

**Known gaps:** keyword rules miss sarcasm and indirect language. Colors and the badge are unchecked on the 7-inch screen.

### Fixed: LIMA changes re-applied on top of upstream's Bluetooth update (2026-12-06)

**Why:** merging upstream's Bluetooth SSH and fleet-updater changes (85b4868, f542f1e) into `main` resolved every conflict in favor of upstream. That dropped LIMA code from 20 shared files and left `main` unable to start: `config.py` used `VIRTUAL_ROBOT` without defining it, and the daemon's LIST reply called a missing `_mentor_checkins()`.

**What:** upstream's code is kept as is (Bluetooth SSH, hotspot, `remote_access.py`, new activities, typed rewrites); these LIMA pieces were restored inside it:
- `core/config.py`: `VIRTUAL_ROBOT`, `DEFAULT_FACE` (`lima`), push-to-talk settings, movement enabled in virtual mode
- `core/robot.py`: virtual stand-in imports and console mirrors, default face, no look-at calibration in virtual mode, and the pedal-aware listen timeout (now returns a cancellable handle to match upstream's `timer.cancel()` cleanup)
- `perception/hearing.py`: push-to-talk pedal hooks in `listen()` and `listen_fluid()` plus the pedal helpers
- `expression/speech.py`: Piper engine and voice settings (cache namespace, live settings refresh, pitch/rate effects)
- `expression/face_display.py`: default face and re-slicing only stale sprites; `expression/visemes.py`: default face
- `core/daemon.py`: `_mentor_checkins()` for `available_mentor_checkins`
- `cli.py`: help text for `gigi virtual`, `gigi lima`, `gigi lima-user`
- `tools/sync_to_robot.py`: robot IP as an argument, LIMA docstring, pedal check uses `ROBOT_PASSWORD` (upstream's `ROBOT_USER`/`ROBOT_PASSWORD`/`REMOTE_BASE` variables kept)
- Activities and `verify_follow_face.py`: no hard-coded `fuzzy` face
- `virtual/vision.py`: motion-detection state that upstream's `Vision.found` now reads

**Validation:** unit (127 tests pass on Windows, Python 3.12); Ruff F/E9/B on the changed files has no new findings and 9 fewer than the merged `main`; the daemon lists the five LIMA check-ins. Not tested on the Orange Pi, with the pedal, or over Bluetooth.

**Known gaps:** upstream's `tools/bt_fleet_updater.py` / `update_gigis_bt.bat` push upstream's file set and do not copy `Assets/mentor`; use `tools/sync_to_robot.py` for LIMA. CI still runs only the named test modules (not upstream's new `test_dance_activity.py` or `test_reading_fluency.py`).

### Changed: monthly one-on-ones, Peer Mentor resources and FAQ, major requirements reference (2026-12-02)

**Why:** LLC one-on-ones happen monthly, not weekly. LLC staff supplied the 1:1 question list, Peer Mentor training answers, and resource links.

**What:**
- `weekly_checkin` is replaced by `monthly_checkin` (file renamed). It asks every-month questions from the LLC 1:1 list (classes and tests, favorite LLC event, struggles, what the LLC can help with), plus month-specific questions for September to December. The struggles and help questions flag a note for the Peer Mentor unless the student says there's nothing; matching resources are shared without guessing. Not done by the robot: noting meeting location and describing the student's demeanor. The meeting time is recorded on the session; location and demeanor are for the Peer Mentor to add when reviewing (the robot does not judge demeanor).
- Check-in engine (`mentor/checkin.py`): steps can have `"months"`; asks can set `"mentor_reason"`; resources steps can be `"quiet_if_none"`; automatically matched resources are not repeated in a session; resource keywords match at word starts (so "eat" no longer matches "great").
- `mentor_config.json`: 21 resources, rewritten from the 2026-27 Peer Mentor training and resource links (campus resources plus the questions Peer Mentors are trained to answer). LIMA states facts only, never a "personal experience", and has no political opinions. No staff names.
- Staff dashboard: the urgent banner lists the LLC protocol (911 plus Director, GA, and Front Desk for emergencies; a Care Referral every time otherwise).
- `first_meeting`: removed the confusing "and Why?" from a one-to-five question.
- New `docs/knowledge/luddy_major_requirements_2026-27.md`: required courses for CS, CE, Data Science, Informatics, ISE, BIDS, and Cybersecurity and Global Policy, from the 2026-27 bulletins, with gaps listed.
- Updated: `docs/LIMA_MENTOR.md`, `CLAUDE.md`, `activities/mentor/mentor_checkin.py` (default check-in), `tests/test_lima_mentor.py`.

**Validation:** unit. All tests in `tests/test_lima_mentor.py` pass (45), including new ones for month-specific questions in each month, the struggle hand-off without repeating a resource, FAQ answers, and word-start matching. A simulated October check-in was read through end to end. Not run on the robot or by voice.

**Known gaps:** no spring (January to April) questions yet. Older sessions in a robot's database still show "weekly checkin" as their name. Events and crisis wording are still sample text. The crisis lines say staff are being notified, but nobody is notified automatically. Content from the LLC training goes into a public repository when pushed.

### Added: push-to-talk foot pedal; friendlier LIMA face; easier robot sync (2026-12-02)

**Why:** students who need time to think were cut off after 15 seconds and the robot moved on, which counted as a skip. With a USB foot pedal (PCsensor / iKKEGOL FootSwitch), the robot listens only while the pedal is held and waits quietly otherwise. The first LIMA face also looked ominous: large blank eyes, a distant mouth, and wide-set cheek marks that read as a stretched nose.

**What:**
- **Pedal:** new `perception/push_to_talk.py` reads the pedal with `python-evdev` (any key; the device is grabbed so its key does not reach the desktop). `Hearing` drops microphone audio while the pedal is up. For the Whisper/SenseVoice path, it waits for a press, records while the pedal is held, and finishes on release (0.4 s tail, buffered audio flushed). `GigiRobot` listen timeouts only apply until the pedal is pressed. The check-in runner waits without re-prompting, still accepts typed replies, gives a one-time pedal hint, retries once on an empty pedal turn, and ends politely after `typed_timeout`. Settings: `GIGI_PUSH_TO_TALK` (auto/on/off), `GIGI_PTT_DEVICE`, `GIGI_PTT_RELEASE_TAIL`, `GIGI_PTT_MAX_HOLD`. With no pedal, behavior is unchanged. `VirtualHearing.push_to_talk = None`.
- **Face:** `tools/generate_lima_face.py` v2 draws round eyes with highlights, set lower and closer to a wide rounded smile, with pink cheeks under the eyes and a softly lit screen. `lima` now uses its own band split (Eyes 0-0.60, Nose 0.60-0.64, Mouth 0.64-1). The generator refuses frames that draw into the Nose band, so mixed eye and mouth frames line up. All 15 frames were regenerated.
- **Robot setup/sync:** `evdev` added to the `[robot]` extra (Linux only). `setup_orangepi.sh` installs it and adds the user to `input`. `sync_to_robot.py` takes the robot IP as an argument or `ROBOT_IP`, uses the same venv as the daemon (`venv/`, then `.venv/`), installs evdev, and reports whether the pedal is detected.
- `mentor_config.json`: `push_to_talk_hint`, `push_to_talk_retry` (sample wording).
- Docs: `docs/LIMA_MENTOR.md` (pedal section, face, "Getting code onto the robot").
- Files: `src/gigi/perception/push_to_talk.py` (new), `perception/hearing.py`, `core/config.py`, `core/robot.py`, `mentor/checkin.py`, `mentor/robot_io.py`, `virtual/hearing.py`, `expression/face_definitions.py`, `Assets/face/lima_face.*.png`, `Assets/mentor/mentor_config.json`, `tools/generate_lima_face.py`, `tools/sync_to_robot.py`, `Setup/setup_orangepi.sh`, `pyproject.toml`, `tests/test_lima_mentor.py`.

**Validation:**
- Unit: 116/116 pass on Windows, Python 3.12. Nine new tests cover pedal state, the runner (waits while thinking, typed replies, timeout, retry), the real `Hearing` gate with a simulated audio stream (audio before the press and after the release is dropped, and the buffered remainder is transcribed on release; the test fails when the gate is disabled), and the face bands.
- Face: frames reviewed visually; a blink + talk frame assembled with the face engine's crop formula has no seams.
- **Not tested on hardware:** no pedal was read through evdev (Windows workstation), nothing was run on the Orange Pi, and the sync script changes were not run against a robot.

**Known gaps:** the virtual console has no pedal button; the pedal is ignored by the Vosk and `sr` hearing options; if the pedal is unplugged mid-answer, that answer ends; the face has not been viewed on the 7-inch screen or tried with students.

### Added: LIMA face, gender-neutral voice, typed check-ins, mentor activities, and staff web app (2026-11-15)

**Why:** adapt Gigi into LIMA, the LLC peer-mentor robot, per the design research. See `docs/LIMA_MENTOR.md`.

**What:**
- **Face:** new `lima` character (mint on deep plum, robot-like) generated by `tools/generate_lima_face.py`. It is the default for all activities via `DEFAULT_FACE` / `GIGI_FACE`. The face renderer no longer re-saves unchanged sprite slices on every start, which removes the Git churn.
- **Voice:** Piper TTS engine in `expression/speech.py`. Default voice `en_US-sam-medium` (open non-binary voice dataset). Speed and pitch settings in `core/voice_settings.py` (`data/settings/voice.json`) apply from the next sentence. Audio for non-default voices is cached separately in git-ignored `data/speech_cache/`. Falls back to Nix TTS when Piper is missing. New tools: `download_voices.py` and `voice_audition.py` (a listening page with median pitch). Optional `[voice]` extra (`piper-tts`, GPL-3.0).
- **Check-ins:** `src/gigi/mentor/` (store, check-in engine, safety triage, launcher, robot I/O) and the `activities/mentor/mentor_checkin.py` runner. Five check-in scripts plus editable content in `Assets/mentor/`. The robot explains what it keeps and asks for consent, handles skip/stop, remembers reviewed profile facts, and flags urgent, follow-up, and note conditions.
- **Typed input:** students can type or talk and switch mid-session, mute the robot's voice, and set speed. All from the web app.
- **Web app:** `gigi lima` / `gigi lima-user`. Student kiosk; mentor/staff/admin portal with login, CSRF protection, lockout after failed logins, role scoping, review that saves to the profile and deletes the transcript, 14-day retention purge, profile deletion, voice settings, accounts, and an audit log.
- **Integration:** daemon routes `mentor_checkin_<id>` and lists `available_mentor_checkins`; the virtual console lists LIMA check-ins; virtual captions follow the speed setting; `sync_to_robot.py` and `setup_orangepi.sh` install Piper and the voice and copy the new assets.
- Tests: `tests/test_lima_mentor.py` (30 tests), added to CI.

**Validation:**
- Unit: 107/107 pass on Windows, Python 3.12.
- Virtual end to end (virtual console + web app):
  - Typed first-meeting check-in with disclosure and consent; the speed change mid-session reached the robot; follow-up flag shown.
  - Staff review saved classes and hobbies and deleted the transcript (0 messages left).
  - Weekly check-in greeted the returning student with remembered hobbies and classes.
- Piper synthesis checked on Windows: about 0.04 seconds of compute per second of audio after warm-up; speed change took effect.
- LIMA face rendered through the real face engine.
- **Not tested on the Orange Pi**: Piper on aarch64, face on the 7-inch screen, microphone in Talk mode, and the setup/sync script changes.

**Known gaps:** urgent flags notify no one automatically; local passwords instead of IU SSO; no HTTPS; the kiosk trusts the typed name; safety triage is keyword-based; all resource, event, and crisis text is sample text; the daemon's system log may contain recognized speech.

### Fixed: "real TTS" virtual mode crashed without PyTorch (2026-11-15)

**Why:** choosing `Speech: real TTS` in the console crashed activities at start-up (`AttributeError: 'NoneType' object has no attribute 'hub'`) because Silero TTS on Windows needs PyTorch, which is not a project dependency.

**What:** `virtual/speech.py` `make_speech` falls back to captions when the real engine fails and sends a `notice` event, which the console shows as a ⚠ line. `docs/VIRTUAL_ROBOT.md` explains how to install PyTorch for real TTS.

**Validation:** unit (new test `test_real_tts_failure_falls_back_to_captions`).

### Added: virtual robot and Virtual Robot Console (2026-11-15)

**Why:** test activities and LIMA mentor conversations on a laptop before using the physical robot.

**What:**
- `GIGI_VIRTUAL=1` mode (`core/config.py`): forces `IS_ROBOT=false`, disables NPU paths, enables a virtual joint model.
- `src/gigi/virtual/`: `VirtualHearing` (typed input), `VirtualSpeech` (captions with timing; optional real TTS), `VirtualVision` (simulated room built on the real `Vision` class), `VirtualMovement` (real `Movement` trajectory code with a recording controller), face mirror, LLM routing with a Wizard-of-Oz fallback, and `sandbox_chat.py`.
- `core/robot.py` and `interaction/robot_interface.py` import the virtual classes when `GIGI_VIRTUAL` is set. Activities are unchanged.
- `gigi virtual` CLI command and console (`virtual/console/`): runs any activity, shows the transcript, mirrored face, and joints; lets the tester type the student's lines, edit the room, answer as the wizard, use LIMA scenario presets, and export a transcript. Motor calibration is excluded from the console.
- Docs: `docs/VIRTUAL_ROBOT.md`, `docs/TESTING_GUIDE.md`, README section, `CLAUDE.md`.
- Tests: `tests/test_virtual_robot.py` (19 tests), added to CI.

**Validation:** unit (76/76 tests pass on Windows, Python 3.12). Virtual end-to-end through the console API: the sandbox (greeting, typed reply, wizard reply, clean exit, face mirrored) and Math Quest (5 questions answered, gestures, joint stream) ran unchanged. Not tested on Linux CI or on the physical robot.

**Known gaps:** no speech-recognition errors, pronunciation scoring, or speaker ID in virtual mode; the face renderer still opens its own window and re-saves its sprite PNGs; the joint view shows commanded positions only.
