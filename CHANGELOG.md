# Changelog

Record every change under **Unreleased**: what changed, why, files touched, how it was validated (unit, virtual, or physical), and known gaps. Move entries under a dated heading when the robot image or a release is cut.

## Unreleased

### Merged: GitHub `main` into `lima-bluetooth-merge` (2026-12-22)

- Brought in Chelsey's wording edits to `Assets/mentor/mentor_config.json`: the disclosure now ends "next time we meet", the Buses answer says campus buses are free and IU Mobile shows live bus locations, and the LLC community answer says "smaller get-togethers".
- Kept the current `src/gigi/mentor/checkin.py` and `src/gigi/mentor/robot_io.py`. The earlier GitHub web merge (`1c621e7`) had switched both back to older versions. That removed natural profile mentions, `if_returning` steps, and the speech-only "hobbies" pronunciation, and it brought back the code that reset the voice speed.
- Validation: unit tests (165 passed). The merge was not tested on the robot.

### Changed: README and project policies describe LIMA as a fork of Gigi (2026-12-16)

**Why:** the README still described Gigi (children's activities, outdated paths and test counts, the upstream clone URL), and the contributing, conduct, and security files pointed to the upstream maintainers' contact.

**What:**
- `README.md`: rewritten for LIMA. It covers:
  - features, design principles, status and known gaps
  - a laptop quick start, running on the robot, and an updated architecture and layout
  - the CLI, the companion app's LIMA tab, and a documentation index
  - a "Relationship to Gigi" section
  - the demo video at the top of the page: a robot-only thumbnail (`docs/images/lima_demo_thumbnail.png`) linking to the video on Google Photos

  Still-relevant Gigi sections were kept and corrected: hardware abstraction, the virtual robot, Git LFS, the calibration lockout, and tests.
- `NOTICE` (new): Apache-2.0 attribution for the fork. `LICENSE` stays the unmodified Apache text, so GitHub still detects it.
- `CONTRIBUTING.md`: what goes to this fork and what goes upstream, the LIMA rules from `CLAUDE.md`, and current test and lint commands.
- `CODE_OF_CONDUCT.md`, `SECURITY.md`: LIMA reports go to the LIMA maintainers, and platform issues go upstream. `SECURITY.md` lists the known limitations.
- `.gitignore`: `*.mp4` and `*.mov`. The 1.8 GB demo video exceeds GitHub's 100 MB file limit, so it is hosted on Google Photos.

**Validation:** doc-only. Every path and command named in the README was checked against the repository.

**Known gaps:**
- The demo link depends on the Google Photos share staying public.
- `pyproject.toml` still describes the package as a children's robot platform.

### Added: walk-up check-ins with the pedal, wider safety triage, hotspot at boot (2026-12-14)

**Why:** robot testing showed four problems:
- Saying "to kill themselves" and low-mood words was not flagged.
- Check-ins could only be started from the laptop or a phone.
- Phones could not reach the student page without the robot's own Wi-Fi.
- Student profiles did not show up in the web app being checked. That copy ran on the laptop, which has its own database.

**What:**
- Safety (`mentor/safety.py`):
  - Urgent now covers "kill/hurt/cut/end" + myself/themselves/my self (speech-to-text spellings), "kms", "kys", "unalive", "wish I was dead", "don't want to be here anymore", "life isn't worth living", "better off without me", "take my life", and harm to others.
  - Follow-up now covers everyday low mood: "feel so down/sad/empty/numb", "worthless", "hate my life", "not doing well", "nobody cares", "struggling", "can't get out of bed", "stressed out", and "mental breakdown".
  - Common exaggerations stay unflagged ("going to die on this exam", "the exam killed me", "life is worth it", "break down the problem").
- Walk-up check-ins (`mentor/walk_up.py`, new; `mentor/checkin.py` `walk_up_flow`, `match_route`, `CheckinRunner._route`):
  - In alive mode (`activities/alive_mode/alive_mode.py`), a pedal press plus any speech starts a session.
  - LIMA asks the student's name, then "first time or monthly check-in?", and switches to that check-in. The session's `flow` is updated (`store.update_session` now accepts `flow`).
  - Names are cut at "and/I'm/here" ("I'm Sam, here for my monthly check-in"), and the route can come from the same answer.
  - Alive mode's boot greeting becomes LIMA's (`walk_up.boot_greeting`) instead of Gigi's children's greeting.
  - The check-in runner moved into `mentor/walk_up.py` (`run_checkin`). It is used by `activities/mentor/mentor_checkin.py`, which now also accepts `walk_up`.
  - The daemon and the Virtual Robot Console list `mentor_checkin_walk_up`.
  - Phone-started check-ins wait while any session is active (`MentorStore.has_active_session`, `mentor/web_service.py`).
- Hotspot at boot: `web_page.hotspot_on_boot` (default false) starts the robot's Wi-Fi before the web page (`core/daemon.py` `_lima_web_on_boot`).
- Config: `mentor_config.json` gains `walk_up` and `hotspot_on_boot`.
- Docs: `docs/LIMA_USER_GUIDE.md` and `docs/LIMA_MENTOR.md`. Profiles live on the robot, so staff use the robot's page. Both docs also cover walk-up starts, the hotspot, and the pedal check. `CLAUDE.md` is updated too.

**Validation:** 165 unit tests pass. New tests cover:
- safety phrases, including ones that must not alarm
- routing answers
- walk-up sessions: first meeting, name and route in one answer, unclear-answer fallback, nothing heard, safety during walk-up, a profile created for the web app
- the web watcher waiting for an active session
- the activity accepting `walk_up`
- the boot hotspot on and off

Not run in the virtual console or on the robot. The alive-mode pedal loop and the boot hotspot are untested on hardware.

**Known gaps:**
- A check-in started from the Gigi app still stops a walk-up in progress.
- The first word after the press can be clipped, which is why any speech counts.
- With the hotspot on, the robot is off other Wi-Fi.
- No sync between a laptop web app and the robot.
- The phrase lists need LLC review.
- Nobody is notified of urgent flags automatically.

### Added: pedal check command (2026-12-14)

**Why:** a one-off evdev snippet on the robot printed nothing. The likely causes are that the running robot software holds the pedal, or that the snippet only read the first of the pedal's input devices.

**What:** `python -m gigi.perception.push_to_talk [--match NAME] [--seconds N]` (`src/gigi/perception/push_to_talk.py`, `check_pedal`). It lists all input devices, then listens to every matching pedal device the same way the robot does and prints down/up with hold time. It also flags pedals set to a macro (instant release).

**Validation:** lint, plus a run on Windows (reports that evdev is missing, as expected). Not yet run on the robot.

### Changed: 1.3x voice, real spelling in captions, natural profile mentions, returning students (2026-12-09)

**Why:** a virtual monthly check-in still sounded off. The console showed "hobbeez" instead of "hobbies". The greeting said "Last time you told me you enjoy stuff". The script pasted whole saved sentences into questions ("Last time you mentioned I'm in intro to computers, programming, c201? ...", "Have you had any time for I like to crochet, ...?"). Returning students also heard "It's nice to meet you" in the first-meeting check-in.

**What:**
- Speed: default rate 1.3x (`core/voice_settings.py`, `tools/lima_bt_packages.py`, docs).
- Pronunciation is applied inside the speech engine just before synthesis (`expression/speech.py` `Speech.pronounce`, set by `GigiRobotIO.set_pronouncer` in `mentor/robot_io.py`). Captions, the virtual console, and transcripts show "hobbies"; only the audio uses "hobbeez". The recordings index keeps the real text. IOs without the hook (tests) still get respelled text.
- Profile mentions (`mentor/checkin.py` `mention()`, `mentor/reactions.py` `Reactor.mention`): `{profile.<field>}` becomes a short phrase ("intro to programming and calculus"). The on-robot model writes it (noun phrase, at most 12 words, checked by the same filters). Without the model, only short notes are used. Filler ("stuff") and fragments starting with "but", "also", and so on are dropped. With nothing usable, `if_profile` steps skip and the generic question runs. The greeting uses the same phrases.
- Returning students: new step condition `if_returning` (true/false), applied to any step type. `first_meeting` says "It's nice to meet you" only to new students. Returning students hear "I'd love to hear what's new with you". A returning student with no saved notes is welcomed back instead of "thanks for stopping by". `monthly_checkin` now says "Last time you told me you're taking …".
- Files: `src/gigi/expression/speech.py`, `src/gigi/mentor/{checkin,reactions,robot_io}.py`, `src/gigi/core/voice_settings.py`, `Assets/mentor/checkins/{first_meeting,monthly_checkin}.json`, `tools/lima_bt_packages.py`, `docs/LIMA_MENTOR.md`, `CLAUDE.md`, `tests/test_lima_mentor.py`.

**Validation:** unit tests (152 total). New tests cover:
- filler notes, returning and new students, and long notes skipping the profile question
- the model's short mention and its output checks
- the robot path keeping "hobbies" in the caption and transcript while the speech hook respells it

Not run in the virtual console or on the robot. The model's phrase quality is untested on the Orange Pi.

**Known gaps:**
- Profiles saved earlier are still stored as split sentence fragments. Staff can edit them on review.
- Mouth movements follow the real spelling, not the respelled audio.

### Changed: faster voice, "hobbies" pronunciation, natural welcome-back, web page on at boot, QR codes (2026-12-09)

**Why:** team feedback from testing: LIMA talked too slowly, said "hobbies" like "hobbis", and its welcome-back line pasted whole saved sentences ("Last time you told me you enjoy I like to crochet, I'm not sure where..."). Staff also need the web page and a QR code to work as soon as the robot is on, on IU Guest.

**What:**
- Speed: default rate 1.2x (`core/voice_settings.py`; `tools/lima_bt_packages.py` writes 1.2 to the robot).
- Pronunciation (`mentor_config.json`): "hobbies" -> "hobbeez", "movies" -> "moveez", "buddies" -> "buddeez" (checked against Piper's phonemes; other common "-ies" words were already right).
- Welcome-back (`mentor/checkin.py`, `mentor/reactions.py`): the on-robot model rephrases the student's reviewed hobbies and classes into one or two sentences (`Reactor.welcome_back`; no questions, same filters as replies, name added if missing). The scripted fallback only repeats short notes (up to 6 words, not a sentence about oneself) and otherwise says "Welcome back, <name>! It's good to see you again."
- Web page at boot (`core/daemon.py` `_lima_web_on_boot`, `mentor_config.json` `web_page.start_on_boot: true`, override `LIMA_WEB_ON_BOOT=0`). The Bluetooth service already started at boot.
- QR codes: new `tools/lima_qr.py` writes student and staff codes (PNG/SVG) and a printable sheet to `data/lima_qr/` for a given address, or for the robot's hotspot (fixed 10.42.0.1) with a "join Wi-Fi" code. `segno` added to the `dev` extra.
- Docs: `docs/LIMA_USER_GUIDE.md` (start-of-day steps, IU Guest testing, hotspot option), `docs/LIMA_MENTOR.md`, `CLAUDE.md`.

**Validation:** unit (144 tests; new: welcome-back with and without the model, model output checks, pronunciation, default speed, web page at boot on/off, QR URLs, Wi-Fi payload, files). Phonemes checked with Piper on Windows. Not run on the robot; the model's welcome wording and IU Guest reachability are untested.

**Known gaps:** IU Guest probably isolates devices and students' phones use eduroam, so phones may not reach the robot; this needs testing or the hotspot. On a shared network the robot's address can change, so printed codes may need reprinting. The web page now listens on the network from boot (plain HTTP, local passwords).

### Added: user guide for students, Peer Mentors, and LLC staff (2026-12-07)

**Why:** students, mentors, and staff need written instructions (and poster text) for connecting to LIMA and using it.

**What:** new `docs/LIMA_USER_GUIDE.md`: poster text, student, Peer Mentor, and staff sections (daily start-up, connecting, reviewing, flags, troubleshooting), and tech-team notes. Placeholders in brackets (location, hours, app address, Wi-Fi, contacts, crisis protocol) need filling in.

**Validation:** button and page names checked against the web app and Gigi app templates. Not reviewed by LLC staff.

**Known gaps:** the robot's spoken disclosure (`mentor_config.json`) says it "will let LLC staff know right away", but no one is notified automatically; the guide says staff see flags only when they log in. The disclosure wording needs a team/LLC decision.

### Fixed: check-ins crashed when the saved voice could not load (2026-12-07)

**Why:** on the development laptop, `data/settings/voice.json` (left over from the removed voice page) asked for the Silero engine, which needs PyTorch, and the LibriTTS voice, which had been deleted. Speech started with no engine and the check-in crashed on its first sentence (`'NoneType' object has no attribute 'apply_tts'`).

**What:**
- `core/voice_settings.py`: new `effective_voice()` uses the default voice (Amy) when the saved voice is not installed; `resolve_engine()` falls back to Piper (or Nix) when Silero is requested but PyTorch is missing.
- `expression/speech.py`: passes whether PyTorch is installed and loads the effective voice.
- `virtual/speech.py`: if real speech starts without an engine, the virtual robot uses captions instead of crashing.
- `tests/test_virtual_robot.py`: the caption-timing test no longer assumes speed 1.0.
- Laptop only: `data/settings/voice.json` set to the team's voice (Amy, 1.1x).

**Validation:** unit (116 tests, including a new fallback test), plus real Piper synthesis on Windows with the stale settings file: it loaded Amy and produced audio. Not run on the robot.

### Added: expressive LIMA face (moods, natural blinks, listening badge) (2026-12-07, by Chelsey; applied from the `chelsey-face` branch)

**Why:** students should feel LIMA is listening and reacting, without awkward pauses or a stiff, robotic face. The face should match the conversation (warm for good news, sympathetic for struggles, calm for serious topics) and look lighter and more uplifting. The listening status indicator promised in our ethical statement also needed to actually show.

**What:**
- **New look:** `tools/generate_lima_face.py` v4. The default "mascot" style has glowing aqua eyes, eyebrows and a mouth on a deep navy screen. The eyebrows carry the emotion, thought dots appear while thinking, and open mouths are rounded. The older shapes remain as the "classic" style in four color themes (`--theme sunrise|sky|lavender|plum`); `--compare` shows them all. There are 31 frames (was 15).
- **Moods:** `listen`, `think`, `happy`, `empathy` and `calm`, each with its own eyes, mouth and blink (frames 16-31). They're registered in `face_definitions.py` (`moods`). `Face.set_mood()` makes a mood the resting face. Parts an animation doesn't use, and the closed mouth between words, follow the mood.
- **Choosing a mood:** new `mentor/emotion.py` uses transparent keyword rules built on the safety triage. Distress means calm for the rest of the session, struggling means empathy, good news means happy. `checkin.py` shows `listen` while waiting, `think` right after an answer, and the line's mood when speech starts.
- **Natural motion:** `Face.speaking_eyes()` and `run_character(face_data={"natural_blinks": True})` blink every few seconds while talking, over exactly the speech length. `GigiRobotIO.idle()` blinks while waiting for typing or the pedal. Listening blinks in `robot.py` use the mood's eyes. Muted (text-only) mode shows the line's mood instead of always smiling.
- **Listening badge:** `Assets/face/listening_ear.png` is now a transparent microphone badge. The old one was an RGB image with a checkerboard painted in, which showed as a gray square.
- Robot sync: `tools/bt_fleet_updater.py` (run by `update_gigis_bt.bat`) only copied the `fuzzy` face slices. It now also copies `lima_face.*.png` and the listening badge.
- Docs: new `docs/LIMA_FACE.md` (with images), updated `docs/LIMA_MENTOR.md` and `CLAUDE.md`. Tests: new `tests/test_lima_expressions.py`, added to CI.

**Validation:** unit tests: `test_lima_expressions` (17 tests) passes. `test_local_subsystems`, `test_bluetooth_compatibility` pass. `test_lima_mentor` and `test_virtual_robot` show the same 3 errors as before these changes (see known gaps). Virtual: a full December `monthly_checkin` was run on the virtual robot under Xvfb with the real face renderer. Faces were recorded per frame: listen, then think about 0.25 s after each answer, empathy for "stressed about my CS exam" and a finals rating of 2, happy for the greeting and "trivia night was so fun", and blinks during speech. Not run on the physical robot.

**Known gaps:** keyword rules miss sarcasm and indirect language. Colors and the badge are unchecked on the 7-inch screen.

**Merge notes (applying to the current branch):** kept the pronunciation fixes and developer-only voice (no speaking-rate changes in `robot_io.py`); added `test_lima_expressions.py` to CI. After merging, all 133 unit tests pass.

### Removed: Gigi features LIMA does not use (2026-12-07)

**Why:** the team asked to clean the repo of everything LIMA does not use. The children's activity assets were already deleted, so most of this code could no longer run.

**What (tracked files):**
- Activities: Dance, Mastermind, Math Quest, Reading Fluency, social demos (intro, make friends, receptionist, face recognition), Story Game, Werewolf, and the Ferris/Lego/Halloween scripted lessons (`script_assets.py`). Kept: `mentor/`, `alive_mode/` (idle mode), `common/`, `base.py`, and `scripted/engine.py` + `script_graph.py` (used by motor calibration).
- Interaction: lesson planner, strategy catalog, interaction manager, robot interface, the `activity_plan_*` / `custom_interaction_*` runners, and the Flask planner (`gigi web`). Kept: `llm/` and `safety_filter.py` (used by verification and the virtual sandbox).
- Daemon: `save_plan` and `save_custom_interaction` commands, plan/interaction discovery and routing, their LIST fields (`available_activity_plans`, `available_custom_interactions`), and aliases for removed activities. `scan_files()` still returns three dictionaries; the runner index is now always empty. `Setup/bt_listener.py` (run by `gigi-bluetooth.service`) no longer imports the removed functions.
- CLI: `gigi web` and the Werewolf options of `gigi run` (`gigi run <activity>` still runs any remaining activity).
- Assets and models: `Assets/Demo/speech` (old cached speech), scream and laugh sounds, and the Spanish Vosk model (`Resources/vosk-model-small-es-0.42`, also dropped from `hearing.py`).
- Docs and tooling: the interactive tutorial (`docs/tutorial/`) and upstream's `.agents/` skills. README, CLAUDE.md, `docs/VIRTUAL_ROBOT.md`, `.gitignore`, and CI updated.
- Tests: removed `test_activity_logic.py`, `test_reading_fluency.py`, `test_dance_activity.py`, and the strategy, planner-web, and scripted-lesson tests; `test_bluetooth_compatibility.py` and `test_virtual_robot.py` now check LIMA targets (`mentor_checkin_*`, `alive_mode`, calibration).

**Local only (git-ignored, on the development laptop):** deleted the stale `venv/` (Python 3.12 copy; `.venv/` is the one in use), `.ruff_cache/`, the voice audition samples, the face preview, the unused Piper voices (all but Amy), and speech-cache folders for old voices.

**Validation:** unit: 115 tests pass (the drop from 145 is the removed tests). `Setup/bt_listener.py` imports and discovers `alive_mode`, `mentor_checkin`, and `calibrate_motors`; the calibration wizard imports; `bt_fleet_updater.py` builds its manifest (158 files); `gigi --help` and `gigi run` work. Not run on the robot.

**Known gaps:**
- `bt_fleet_updater.py` does not delete files on the robot, so gigi-198 keeps the old activity files and still lists them until they are removed there.
- The Gigi app's Activities, Planner, and Interaction Designer tabs now find nothing to run or save on an updated robot.
- Future merges from upstream Gigi will show modify/delete conflicts for these files; resolve them by keeping the deletion.
- Pre-existing, not changed: `core/robot.py` uses `math` without importing it (line 1437), and `verification/cli.py` uses `Callable` without importing it.

### Added: install the voice and pedal packages over Bluetooth; Amy is the default voice (2026-12-07)

**Why:** pip on gigi-198 could not reach PyPI ("from versions: none"), so Piper and `evdev` were never installed. The team picked `en_US-amy-medium` (199 Hz, 1.1x) as the voice.

**What:**
- New `tools/lima_bt_packages.py`: downloads Piper and its dependencies as Linux aarch64 / Python 3.10 wheels, the `evdev` 1.9 source (2.x needs Python 3.11; no aarch64 wheel exists), setuptools, and the voice into `data/lima_packages/` (git-ignored). Over the fleet updater's Bluetooth SSH bridge (`bt_fleet_updater.py` functions, unchanged) it probes the robot, sends only missing files in resumable chunks with SHA-256 checks, runs `pip install --no-index --find-links` in the robot's venv, and writes the team's voice settings to `data/settings/voice.json`. No service restart.
- `core/voice_settings.py`: `DEFAULT_VOICE = "en_US-amy-medium"`. `tools/sync_to_robot.py` and `tools/download_voices.py` now fetch Amy.
- Docs: `docs/LIMA_MENTOR.md` (voice, Bluetooth package install), `CLAUDE.md`.
- Tests: `tests/test_lima_bt_packages.py` runs the robot-side scripts locally (resumed upload, damaged upload rejected, probe, only-missing plan, gcc warning, voice match); voice default tests updated.

**Validation:** unit only. The bundle downloads on Windows (70 MB of wheels plus the 63 MB voice). Not yet run against gigi-198: Bluetooth throughput, the robot's pip version, and whether the robot has `gcc` and Python headers to build `evdev`.

**Known gaps:** Amy's dataset license is only given as "see mimic3-voices" on its model card; confirm before redistributing. If the robot has no `gcc`, the foot pedal stays unsupported until it can `apt install gcc python3-dev` (needs internet).

### Added: conversational replies, Gigi app LIMA tab, pronunciations; voice is developer-only (2026-12-07)

**Why:** team requests after the first robot tests: LIMA should react like a peer to what students share, students should start LIMA from the Gigi app and choose talking or typing on a phone, names and "makerspace" were mispronounced, and students should not be able to change the voice.

**What:**
- Conversational replies (`src/gigi/mentor/reactions.py`, `checkin.py`, `mentor_checkin.py`): after ask steps marked `"react": true` (classes, major, hobbies, events, breaks: 15 steps across `first_meeting`, `monthly_checkin`, `belonging`), an on-robot Ollama model (`llm_replies` in `mentor_config.json`, `qwen2.5:1.5b`) adds one comment and one follow-up question; the follow-up answer is saved as `<save_as>_followup`. Only the `ollama` provider is allowed (student words stay on the robot). Skipped after any safety triage; replies are trimmed to two sentences and dropped if blocked or triaged; any failure falls back to the scripted acknowledgement. No RAG yet.
- Pronunciation (`checkin.py`, `mentor_config.json`): `pronunciations` ("makerspace" is said "make her space") and a `peer_mentors` roster of the 15 Peer Mentors, with spoken spellings for Bhumika, Lison, and Sammi. Only speech changes; transcripts keep the real spelling.
- Name question is now "What is your name?" (robot and web page). Students can set or update pronouns on the web page's start form.
- Voice is developer-only: removed the web app's **Robot voice** page (`voice.html`, `/voice`), the students' speed slider, `set_rate` in `robot_io.py`, and the saved speech-rate preference. Default speed is now 1.1x (`core/voice_settings.py`). `tools/voice_audition.py` gained `--rate`, `--band`, `--voices`, and a "makerspace"/names test line, to choose a higher, natural, gender-neutral default (not chosen yet; still Sam).
- Student profile page: classes, major, hobbies, looking forward, and events they enjoy are large full-width text boxes; sentences are kept as written.
- Robot LIMA web page from the Gigi app (`src/gigi/mentor/web_service.py`, `core/daemon.py`, `mentor/launcher.py`, `store.next_pending_session`): daemon commands `lima_web`, `lima_web_stop`, `lima_web_status` start `gigi lima` on port 5080 and report student and staff URLs. A watcher starts check-ins begun on phones through the daemon's normal `run`, since the web app cannot connect while the app holds the daemon's single connection.
- `gigi-app` (separate repository): new **LIMA** tab (`src/components/Lima/LimaView.tsx`, `App.tsx`): "I want to talk with LIMA", check-in picker, **Talk out loud** (`RUN mentor_checkin_<id>`), **Type on my phone** (`lima_web` plus QR codes), stop, web page on/off, a missing-admin warning, and a manual robot address for phones without Bluetooth. Layout switches between phone and desktop widths.
- Docs: `docs/LIMA_MENTOR.md`, `CLAUDE.md`.

**Validation:** unit: 139 tests pass (new: replies, follow-ups, triage skip, reply cleaning, provider restriction, name prompt, pronunciation, web service start/stop/watcher, launcher hand-off, pronouns, `/voice` gone). `gigi-app`: TypeScript reports no new errors (40 before and after, all pre-existing), ESLint shows no errors in the new view, and `vite build` succeeds (with a placeholder `config.local.ts`, removed afterwards). Not tested: anything on the robot (Ollama speed on the Orange Pi, the web page over Wi-Fi, QR scanning, the app tab against a real daemon), and the reply quality of the model.

**Known gaps:** the default voice is not chosen; Ollama and the model are not installed on the robot; a spoken "I want to talk with LIMA" wake phrase is not implemented (the app button stands in for it); the web page is plain HTTP with local passwords and trusts the typed name (including pronoun updates).

### Changed: robot updates use the professor's Bluetooth fleet updater (2026-12-07)

**Why:** `sync_to_robot.py` copied `Setup/` from a Windows checkout with CRLF line endings. Bash cannot run `Setup/start_bluetooth_hub.sh` with CRLF, so `gigi-bluetooth.service` failed and gigi-198 dropped off Bluetooth (fixed on the robot with a keyboard and `sed`). Upstream's `tools/bt_fleet_updater.py` already converts line endings, verifies files by hash, and is tested, so LIMA should use it rather than its own copier.

**What:**
- New `tools/lima_bt_update.py`: runs `bt_fleet_updater.py` unchanged, adding `Assets/mentor/**`, `Assets/face/lima_face.*.png`, and `tools/download_voices.py` to its file list.
- `tools/sync_to_robot.py` now only installs Piper, the Sam voice, and `evdev` (they need internet on the robot) and reports whether the pedal is plugged in. It copies no files and never restarts `gigi-bluetooth.service`. It checks the login and the robot's internet first, and resolves `~/.ssh/config` hosts (PuTTY is only tried for plain addresses).
- `docs/LIMA_MENTOR.md`: new update procedure and the keyboard recovery steps.

**Validation:** physical: `python tools/lima_bt_update.py --name gigi-198 --once` updated and verified 108/184 files on gigi-198 over Bluetooth, with calibration preserved and no reboot. Not yet checked on the robot: the check-in itself, the face, and the new `sync_to_robot.py` (needs the robot online).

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

**Known gaps:** upstream's `tools/bt_fleet_updater.py` / `update_gigis_bt.bat` push upstream's file set and do not copy `Assets/mentor`; use `tools/lima_bt_update.py` for LIMA (see the 2026-12-07 entry). CI still runs only the named test modules (not upstream's new `test_dance_activity.py` or `test_reading_fluency.py`).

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
