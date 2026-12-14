# Claude Working Guide

## Project at a glance

Gigi is a Python social-robot platform targeting an Orange Pi 5 Pro. The package uses a `src/` layout and requires Python 3.10 or newer. Physical-robot setup is Linux-specific. Workstation development uses the **virtual robot** (`gigi virtual`, see `docs/VIRTUAL_ROBOT.md`).

### Project direction: LIMA, the peer-mentor robot

This repository is being adapted from Gigi, an educational robot for children, into **LIMA**, a robot peer mentor for first-year students in the Luddy Living Learning Center (LLC) at Indiana University (INFO-I 440 design research, fall 2026). Findings from the interviews with Peer Mentors and LLC staff that should shape every change:

- **Scope.** The robot handles low-risk, information-type support: study strategies, campus resources (for example "where can I get mental health services?"), Luddy and LLC events, and routine scheduling or admin that burns out Peer Mentors. Demand peaks during welcome week, NSO, and the first week of classes.
- **Hand-off to humans.** Emotional support and questions without easy answers belong to human Peer Mentors. For serious distress (for example "overwhelmed for weeks, stopped going to class") the robot gives resources (tutoring, CAPS) and the protocol flags the student's Peer Mentor or LLC staff. Short-term stress (exam prep) gets study strategies and a low-priority note for mentor follow-up.
- **Transparency first.** Before a student shares anything, the robot says what it records, when it will notify a person, and exactly what it passes on. FERPA applies. The robot never over-promises and never gives medical or definitive emotional advice.
- **Access to notes.** Only Peer Mentors and LLC staff, authenticated with IU credentials, may see logged notes.
- **Embodiment.** Robot-like, not humanlike (avoid the uncanny valley). Approachable for introverted students. Offer typing as well as talking (some students find eye contact and loud voices uncomfortable).
- **Human in the loop** for review of anything the robot logs or decides.

**What exists (prototype, see `docs/LIMA_MENTOR.md`):**
- the `lima` face (default; "mascot" style: aqua features and eyebrows on navy) with moods (`listen`, `think`, `happy`, `empathy`, `calm`) picked by `mentor/emotion.py`, natural blinks, and a microphone badge while listening (see `docs/LIMA_FACE.md`), and the Piper voice `en_US-amy-medium` at 1.3x speed (developer-only settings)
- typed input and mute
- push-to-talk USB foot pedal (`perception/push_to_talk.py`): the microphone is used only while it is held, and the robot waits without re-prompting
- walk-up check-ins (`mentor/walk_up.py`): while the robot is idle, a student holds the pedal and says hi; LIMA asks their name and "first time or monthly check-in?" and runs that check-in (`walk_up` in `mentor_config.json`; also `mentor_checkin_walk_up`)
- five scripted check-ins in `Assets/mentor/checkins/`, with consent, skip/stop, and memory of reviewed profile facts. One-on-ones are **monthly**: `monthly_checkin` asks every-month questions plus month-specific ones (steps with `"months"`; September to December so far)
- keyword safety triage (`mentor/safety.py`), including third-person and slang phrasings ("kill themselves", "kms") and everyday low-mood words
- the LIMA web app (`gigi lima`): kiosk + mentor/staff review that deletes transcripts after review or retention
- conversational replies on light check-in questions (`mentor/reactions.py`, steps marked `"react": true`) from an on-robot Ollama model only, skipped after any safety triage; pronunciations and the Peer Mentor roster in `mentor_config.json`
- the Gigi app's LIMA tab (`gigi-app` repo) starts check-ins over Bluetooth and turns on the robot's LIMA web page (daemon `lima_web`, `mentor/web_service.py`) with QR codes for phones and staff login
- voice settings are developer-only (`data/settings/voice.json`); students and staff cannot change them

**Still open:**
- urgent flags notify nobody automatically
- local passwords instead of IU SSO, and no HTTPS
- the kiosk trusts typed identity
- event and crisis text is sample text awaiting LLC staff; resources and FAQ answers come from the 2026-27 Peer Mentor training but still need staff review. Major requirements reference: `docs/knowledge/luddy_major_requirements_2026-27.md`
- the on-robot LLM replies and welcome-back lines and the Amy voice are untested on the Orange Pi
- phones may not reach the robot on IU Guest (device isolation; students use eduroam); test it or use the robot hotspot (`tools/lima_qr.py --hotspot`; `web_page.hotspot_on_boot` starts it at boot, off by default)
- student profiles and flags live in the robot's database; a laptop `gigi lima` is a separate copy (no sync)
- older LLM prompts are still child-oriented: `interaction/manager.py`, `core/conversation.py`, `core/robot.py`, and `interaction/safety_filter.py`

Do not ship child-oriented behavior as mentor behavior. Escalation, identity, and data-handling changes need explicit team and LLC decisions. Keep crisis responses scripted (never LLM-generated) and keep a human reviewing everything the robot logs.

## Repository map

- `src/gigi/core/`: configuration (`config.py`), robot lifecycle (`robot.py`, the `GigiRobot`/`Character` class), daemon (Bluetooth/TCP/WebSocket command server that launches activities as subprocesses), conversation and LLM calls, and session logging.
- `src/gigi/hardware/`: PCA9685 motor controller, calibration, camera, and NPU integration.
- `src/gigi/perception/`: vision, hearing, speech recognition, speaker ID, and pronunciation.
- `src/gigi/expression/`: animated face, speech output, visemes, and motor movement/gestures.
- `src/gigi/interaction/`: LLM providers (`llm/`) and the behavior safety filter. The children's lesson planner, strategies, runners, and Flask planner were removed (December 2026).
- `src/gigi/activities/`: `mentor/mentor_checkin.py` (LIMA check-ins), `alive_mode/` (idle behavior), and `scripted/` (the graph engine used by motor calibration). Each activity is a standalone script that builds its own `GigiRobot`. The children's activities were removed (December 2026); upstream merges will show modify/delete conflicts for them, which are resolved by keeping them deleted.
- `src/gigi/mentor/`: LIMA peer-mentor features. `store.py` (SQLite at `data/lima/lima.db`: profiles, transcripts, inbox, flags, staff, audit); `checkin.py` (engine for `Assets/mentor/checkins/*.json`); `safety.py` (triage); `launcher.py` (starts check-ins via the daemon or the virtual console); `robot_io.py`; `portal/` (the `gigi lima` web app). The runner is `activities/mentor/mentor_checkin.py`; the daemon routes `mentor_checkin_<id>` to it.
- `src/gigi/core/voice_settings.py`: robot voice (engine, voice, speed, pitch) in `data/settings/voice.json`, read by `expression/speech.py` before every sentence.
- `src/gigi/virtual/`: virtual robot (stand-in hearing, speech, vision, servos, LLM routing, face mirror), the Virtual Robot Console (`console/`), and the conversation sandbox.
- `src/gigi/verification/`: hardware and AI diagnostics; some commands access real devices.
- `Assets/`: `mentor/` (check-ins and `mentor_config.json`), `face/` (face sprites, including `lima_face.*`), `Motor_Calibration/` (calibration wizard), `Demo/` and `audio/` (used by `gigi demo` and speech).
- `Resources/`: speech and ML models (Git LFS). Avoid changing or replacing model files unless requested.
- `tests/`: `unittest` tests for logic, local subsystems, Flask routes, and the virtual robot.
- `Setup/` and `tools/`: Orange Pi provisioning, backup, synchronization, and deployment.
- `tools/`: also `generate_lima_face.py` (face frames), `download_voices.py` and `voice_audition.py` (Piper voices).
- `docs/`: `LIMA_MENTOR.md`, `LIMA_USER_GUIDE.md` (student/mentor/staff instructions and poster text), `LIMA_FACE.md`, `VIRTUAL_ROBOT.md`, `TESTING_GUIDE.md`, `BLUETOOTH_SSH_GUIDE.md`, `images/`, and `knowledge/`.

## Development and validation

Create and activate a virtual environment, then install the project and development tools:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip setuptools wheel
python -m pip install -e ".[dev]"
```

Run the test suite:

```powershell
python -m unittest discover -s tests -p "test_*.py" -v
```

Run lint when Ruff is installed. The existing code is not clean against the full rule set, so for new or changed code check real errors at minimum and do not add new findings:

```powershell
ruff check --select F,E9,B src/ tests/
```

CI (`.github/workflows/ci.yml`) runs the named test modules on Ubuntu with Python 3.10 and 3.11. Use focused `python -m unittest tests/test_....py` runs while iterating, followed by discovery when practical.

To check behavior end to end without hardware, run `gigi virtual`, start the activity, and drive it from the console. The console has a JSON API (`/api/run`, `/api/events`, `/api/input`, `/api/llm/reply`, `/api/scene`) that scripts can use for repeatable end-to-end checks. Tests and the virtual robot are not a substitute for checking physical sensors, actuators, audio devices, or NPU behavior.

## Runtime and hardware safety

- `gigi` is the CLI entry point (`gigi --help`); `gigi-verify` is the diagnostic entry point.
- `gigi lima` starts the LIMA web app on `127.0.0.1:5080`, and `gigi virtual` starts the Virtual Robot Console on `127.0.0.1:5050`. Keep both bound to localhost for local development (only the robot serves `gigi lima --host 0.0.0.0`).
- `gigi demo`, `python tools/interactive_session.py`, `gigi verify all`, and several verification commands can open the display, camera, microphone, speakers, or other devices. Read the selected command before running it.
- `GIGI_IS_ROBOT` overrides runtime detection. If running on a Linux workstation for software-only testing, set `GIGI_IS_ROBOT=false` (or use `GIGI_VIRTUAL=1`, which forces it) before starting Python; Linux otherwise defaults to robot mode and may try to open I2C hardware.
- On a non-Linux workstation without virtual mode, `HAS_MOVEMENT` is disabled and the PCA9685 controller's PWM calls are no-ops. In virtual mode, `VirtualMovement` runs the real trajectory code against a recording controller and shows **commanded** joint positions. Neither is a servo or physics simulation. Do not claim a movement was physically validated unless it was observed on hardware.
- Never bypass the calibration lockout or use another robot's calibration. `VIRTUAL_MOTOR_MAP` in `virtual/movement.py` is not a calibration and must never be written to `motorData_calibrated.json`. Do not run calibration or deployment commands without an explicit request and confirmed target robot.
- Keep secrets, participant data, face/voice embeddings, recordings, logs (`logs/`, `data/`), and per-robot calibration out of version control. Do not use real student identities or recordings in development tests; use fictional names in tests, presets, and examples.
- The face renderer only regenerates sprite slices when they are missing or older than their source frame. If `Assets/face/fuzzy/*.png` still show as modified, the pixels are identical; restore them with `git checkout -- Assets/face` rather than committing.
- LIMA data (`data/lima/`, `data/settings/`, `data/speech_cache/`) and Piper models (`Resources/piper/`) are git-ignored. Never commit them. Tests must use a temporary `MentorStore(path)` and fictional names.

## Making and documenting changes

- Follow existing Python style, module boundaries, and activity patterns. Put tests in `tests/` and prefer deterministic unit tests with mocked robot I/O (or the virtual bridge in terminal mode: `VirtualBridge(use_console=False)` plus `set_bridge`) over tests requiring devices or network services.
- A new hardware-facing method used by activities must also exist on the matching `gigi.virtual` stand-in, or virtual runs break.
- For behavior changes, check all affected layers: activity/interaction logic, robot-facing interfaces, the virtual robot, web or mobile/daemon integration as applicable, tests, and user-facing docs.
- For LIMA mentor features, check the change against the direction above (scope, hand-off, transparency, privacy) and say in the summary which of those it touches.
- Explain whether validation is unit, integration, virtual (simulated), or physical. Never describe no-op hardware calls or the virtual joint model as physical validation.
- Update the relevant README or docs when setup, CLI, student-facing behavior, test procedure, data handling, or hardware safety changes.
- Record every change in `CHANGELOG.md` under **Unreleased**: what changed, why, files touched, how it was validated, and known gaps.
- Preserve unrelated working-tree edits. Do not overwrite model binaries, calibration, credentials, or user-generated data.
