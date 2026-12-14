# LIMA Peer Mentor Features

LIMA is the peer-mentor version of the Gigi robot for first-year students in the Luddy Living Learning Center. This guide covers the new face, the voice, typed conversations, conversational replies, starting LIMA from the Gigi app, the one-on-one check-in activities, and the web app where Peer Mentors and staff review check-ins.

Everything here is a **prototype for testing**. See [Before using with real students](#before-using-with-real-students).

## Try it on a laptop (no robot)

Open two terminals with the virtual environment active:

```powershell
# Terminal 1: the virtual robot
gigi virtual

# Terminal 2: the LIMA web app, starting check-ins on the virtual robot
gigi lima-user add yourname --role admin      # first time only; asks for a password
gigi lima --virtual
```

- Students: open http://127.0.0.1:5080/student, enter a name, pick a check-in, and choose **Talk** or **Type**.
  - In **Type** mode, chat in the web page.
  - In **Talk** mode, answer in the Virtual Robot Console, which stands in for the microphone.
- Staff: open http://127.0.0.1:5080/ and log in.

You can also run a check-in directly from the Virtual Robot Console's **LIMA check-ins** group. The robot then asks for the student's name by voice.

## The face

`lima` is the default face for every activity. Since the December 2026 redesign it has glowing aqua eyes, eyebrows and a mouth on a deep navy screen (the "mascot" style), and it changes expression during check-ins: it looks attentive while listening, thinks while it prepares an answer, smiles at good news, looks sympathetic when a student is struggling, and stays calm (never grinning) for serious topics. It blinks while talking and while waiting, and a microphone badge in the top-right corner shows whenever the microphone is on.

See **[LIMA_FACE.md](LIMA_FACE.md)** for the moods, how LIMA picks one, the color themes, and how to change or add expressions.

- Change the look: `python tools/generate_lima_face.py --theme sunrise` (or `sky`, `lavender`, or `plum` for the v2 mint-on-plum face) uses the classic style; run it without `--theme` for the mascot face. Then restart LIMA.
- Switch back to the original Gigi face: set `GIGI_FACE=fuzzy`.

## The voice

| | |
| --- | --- |
| Engine | [Piper](https://github.com/OHF-Voice/piper1-gpl): neural TTS that runs in real time on CPUs like the Orange Pi's RK3588 |
| Default voice | `en_US-amy-medium` (about 199 Hz), picked by the team in December 2026 as natural, slightly higher, semi-feminine but gender-neutral. The earlier default, `en_US-sam-medium` (open non-binary **Sam** dataset, Apache-2.0), still works |
| Speed | 1.3x by default (faster sounds more natural); 0.6x to 1.6x |
| Pitch | Optional shift of -4 to +4 semitones |
| Fallback | If Piper or the voice file is missing, the robot uses its previous voice (Nix TTS) |

**Developers only.** Students, Peer Mentors, and staff cannot change the voice: the web app has no voice page and students no longer have a speed slider. Developers set it in `data/settings/voice.json` on each robot (keys `engine`, `voice`, `rate`, `pitch_semitones`); the robot rereads it before every sentence. The team's setting is `{"engine": "piper", "voice": "en_US-amy-medium", "speaker_id": null, "rate": 1.3, "pitch_semitones": 0.0}`; `tools/lima_bt_packages.py` writes it to the robot.

**Choosing a voice.** No synthetic voice is heard as gender-neutral by every listener, and pitch alone does not make a voice sound neutral. Pick by listening, ideally with LLC students:

```powershell
python tools/download_voices.py en_US-libritts_r-medium   # optional: 904-speaker voice for more candidates
python tools/download_voices.py en_US-amy-medium en_US-hfc_female-medium en_US-lessac-medium en_US-kristin-medium en_US-ljspeech-medium
python tools/voice_audition.py            # 1.1x speed, also tries +2 semitones
# open data/voice_audition/index.html
```

The audition page plays the same mentor lines in each candidate voice (including "makerspace" and Peer Mentor names) and shows its median pitch. For reference, Sam measured 149 Hz, Amy 199 Hz, and HFC Female 204 Hz. `--band 160 200` sets the pitch range to try, `--rate` the speed. The page shows the `voice.json` settings for each sample.

**Licenses.** The `piper-tts` package is GPL-3.0-or-later; this project is Apache-2.0. It is an optional extra (`pip install -e ".[voice]"`). Check with your instructor before redistributing a robot image that includes it. Voice models have their own licenses (listed on each voice's model card): Sam is Apache-2.0, LibriTTS-R is CC BY 4.0 (requires attribution), and Amy's card only says "see https://github.com/MycroftAI/mimic3-voices", so confirm Amy's license before redistributing an image with it.

## Pronunciation and Peer Mentor names

`mentor_config.json` has a `pronunciations` table (spoken spelling only: the robot's speech engine applies it just before synthesis, so transcripts, captions, and the virtual console keep the real word), for example "makerspace" is said "make her space", and "hobbies", "movies", and "buddies" are respelled because Piper says them like "hobbis" (check a word with `PiperVoice.phonemize`). The `peer_mentors` roster lists the LLC's Peer Mentors; a `say` entry fixes how LIMA pronounces a name (Bhumika "Boom-ick-uh", Lison "Lee-zohn", Sammi "Sam-ee"). Add new words or names there.

## Conversational replies (on-robot language model)

On light questions (classes, major, hobbies, events, breaks; steps marked `"react": true`), LIMA answers like a peer instead of only "Thanks": one short comment and one follow-up question, for example "Oh nice, how are you liking INFO-I 101 so far?". The follow-up answer is kept with the check-in for review. Rules (`src/gigi/mentor/reactions.py`):

- The model runs **on the robot** with [Ollama](https://ollama.com) (`llm_replies` in `mentor_config.json`, default `qwen2.5:1.5b`), so student answers never leave the robot. Any other provider is refused.
- No reply when safety triage found anything in the answer; questions about struggles are never marked `react`. Crisis responses stay scripted.
- Replies are at most two sentences, checked by the safety triage, and dropped if they look like advice, links, or medical or counseling talk.
- If the model is missing, slow (`timeout_seconds`, 12), or odd, LIMA uses its scripted acknowledgement.
- No retrieval of LLC facts (RAG) yet. Turn replies off with `"enabled": false` or the environment variable `LIMA_LLM_REPLIES=off`.

Install once per robot (needs internet): `curl -fsSL https://ollama.com/install.sh | sh`, then `ollama pull qwen2.5:1.5b`. Not yet tested on the Orange Pi; check that a reply comes back within the timeout.

## Starting LIMA from the Gigi app

The Gigi app (`gigi-app` repository) has a **LIMA** tab:

1. Connect to the robot over Bluetooth on the Console tab (desktop Chrome or the Android app).
2. Press **I want to talk with LIMA**, choose the check-in, then **Talk out loud** (runs it on the robot with the microphone and pedal) or **Type on my phone**.
3. **Type on my phone** turns on the LIMA web page on the robot (daemon command `lima_web`) and shows a QR code for `http://<robot-ip>:5080/student`. The student scans it on the same Wi-Fi, types their name and pronouns, and LIMA starts the check-in. A second QR code opens the Peer Mentor / staff login.
4. Admin login and student management stay on the robot's web page; nothing about students is stored in the app.

The page now also starts at every boot (`"web_page": {"start_on_boot": true}` in `mentor_config.json`; `LIMA_WEB_ON_BOOT=0` overrides it), so students can use it without anyone connecting the app first. Set `"hotspot_on_boot": true` there to also start the robot's own Wi-Fi (named after the robot, at 10.42.0.1) at boot; off by default, because it takes the robot off any other Wi-Fi. **Student profiles, check-ins, and flags live in the robot's database (`data/lima/lima.db` on the robot)**, so mentors and staff must log in to the robot's page; a `gigi lima` started on a laptop shows that laptop's separate test data. Printable QR codes come from `python tools/lima_qr.py --address <robot address>` (or `--hotspot` for the robot's own Wi-Fi at 10.42.0.1); see `LIMA_USER_GUIDE.md` for the network trade-offs. The daemon commands are `lima_web`, `lima_web_stop`, and `lima_web_status`; each replies with `{"status": "lima_web", "running", "student_url", "staff_url", "has_admin", ...}`. While it runs, the daemon starts check-ins that students begin on their phones (the web page cannot send its own command while the app holds the daemon's single connection). Create the first admin on the robot with `gigi lima-user add <username> --role admin`, and mentors with `--role mentor`. Known gaps: plain HTTP on the local network, local passwords, and the student page trusts the typed name.

## Typing instead of talking

Students choose **Talk** or **Type** when they start a check-in and can switch at any time on the chat page. **Mute voice** makes LIMA reply in text only. This supports students who find eye contact or voices uncomfortable. Typed messages are accepted in either mode.

## Push-to-talk foot pedal

Some students need time to think, and a robot that keeps listening or prompts again feels like pressure. With the USB foot pedal plugged into the robot:

- The microphone is used **only while the pedal is held down**. Anything said while it is up is ignored.
- While the pedal is up, LIMA waits quietly. It does not move on or prompt again. The first time, it says how the pedal works (`push_to_talk_hint` in `mentor_config.json`).
- Letting go of the pedal ends the answer. LIMA keeps a short tail (0.4 s) so the last word is not clipped.
- If the pedal was pressed but nothing was understood, LIMA asks once more instead of skipping the question.
- Typing still works while LIMA waits. After 15 minutes with no pedal press or typed reply (the same limit as typing), LIMA ends the check-in politely.
- Other activities also ignore the microphone while the pedal is up, but keep their own time limits.
- Unplug the pedal and the robot listens the usual way: it stops after a pause in speech.

**The pedal.** It is a PCsensor / iKKEGOL USB "FootSwitch", which the computer sees as a keyboard. The robot reads it directly (`src/gigi/perception/push_to_talk.py`, using `python-evdev`) and takes exclusive control of it, so its key does not type into anything else. Any key works, but it must be set to **one ordinary key** (not a text string, macro, or mouse action), because strings and macros press and release instantly. To change it, use the Windows app (FootSwitch 7.4.4 or the newer ElfKey from ikkegol.com): plug the pedal into a Windows PC, choose a single key such as **F9**, and save it to the pedal. The setting is stored in the pedal itself.

**Settings** (environment variables, for example in the robot's service environment):

| Variable | Default | Meaning |
| --- | --- | --- |
| `GIGI_PUSH_TO_TALK` | `auto` | `auto`: use the pedal if plugged in. `on`: same, but warn if missing. `off`: never use it |
| `GIGI_PTT_DEVICE` | (matches "FootSwitch" or "PCsensor") | Part of the pedal's name, or its `/dev/input/eventN` path |
| `GIGI_PTT_RELEASE_TAIL` | `0.4` | Seconds of audio kept after letting go |
| `GIGI_PTT_MAX_HOLD` | `120` | Longest single answer, in seconds |

The pedal works with the robot's Whisper/SenseVoice hearing (the default). The virtual robot has no pedal: typed lines always count.

**Check the pedal** on the robot with the robot software stopped (it holds the pedal while running): `sudo systemctl stop gigi-bluetooth.service`, then `sudo PYTHONPATH=src .venv/bin/python -m gigi.perception.push_to_talk`. It lists input devices and prints each press and release. The PCsensor pedal appears as three devices (`FootSwitch`, `FootSwitch Keyboard`, `FootSwitch Mouse`); LIMA listens to all of them.

## Walk-up check-ins (pedal, no app)

While the robot is idle (alive mode), a student holds the pedal and says hi ("Hi LIMA"). LIMA asks their name, then "Are you here for the first time, or for your monthly check-in?", and runs that check-in (`src/gigi/mentor/walk_up.py`, `CheckinRunner` routing in `src/gigi/mentor/checkin.py`). Any speech while the pedal is held counts as the greeting, because speech recognition often mishears "LIMA". If nothing is understood, LIMA says how to start and goes back to idle.

- **Routing:** "first time", "new" -> `first_meeting`; "monthly", "not my first time", "been here before", "check-in" -> `monthly_checkin`; "exam", "test", "study" -> `exam_prep`; "I have a question" -> `resource_finder`; "meet people", "clubs" -> `belonging`. A student can answer both at once ("I'm Sam, here for my monthly check-in"). If the answer is unclear twice, returning students get the monthly check-in and new students the first meeting.
- **Settings** (`mentor_config.json` -> `walk_up`): `enabled`, `boot_greeting` (said at boot instead of Gigi's children's greeting), `hint`, `question`, `retry`, and optional `routes`.
- The app and the Virtual Robot Console can start the same flow as `mentor_checkin_walk_up`.
- While a walk-up (or any check-in) is active, check-ins started from phones wait instead of interrupting it.
- Known gaps: a check-in started from the Gigi app still stops a walk-up in progress (the daemon replaces the idle activity). The first word or two can be cut off because the recording starts just after the press is noticed, which is why any speech counts.

## One-on-one check-ins

Five sample check-ins are in `Assets/mentor/checkins/`:

| Check-in | What it covers |
| --- | --- |
| `first_meeting` | Classes, interests, hobbies, how settled in the student feels, upcoming events |
| `monthly_checkin` | The monthly one-on-one (one-on-ones are monthly). Every month: classes and upcoming tests, study help, remembered hobbies, favorite LLC event, anything the student is struggling with, and what the LLC can help with. Plus questions for the month (from the LLC's 1:1 question list): September (first month, big why, getting involved, event ideas), October (fall break, adjusting, housing, fall and Halloween), November (Thanksgiving, housing follow-up, registration and advising), December (winter break, finals, end-of-semester stress) |
| `exam_prep` | Upcoming exams, a simple study plan, tutoring |
| `belonging` | Meeting people, event preferences, connecting with groups |
| `resource_finder` | The student asks a question; LIMA points to a resource or to a person and never guesses |

Every check-in follows the same order:
1. LIMA asks "What is your name?", unless they gave it in the web app (where they can also set or update their pronouns).
2. It explains what it keeps, who reads it, and when it will tell staff.
3. It asks for consent. If the student says no, nothing is kept.
4. It greets the student, mentioning things it remembers from earlier visits. The on-robot model rephrases the saved notes into one natural sentence; without it, LIMA only repeats short notes ("crochet and movies") and otherwise just says it's good to see them again. Questions that refer back to notes (`{profile.classes}`, `{profile.hobbies}`) use a short phrase written by the on-robot model ("intro to programming and calculus") or only short notes, never the student's whole saved answer; with nothing usable, the generic version of the question runs. Steps marked `"if_returning": true/false` run only for returning or new students (for example, only new students hear "It's nice to meet you").
5. It runs the check-in script.

Students can say or type **skip** for any question and **stop** to end.

Write a new check-in by copying a JSON file. The step types are documented at the top of `src/gigi/mentor/checkin.py`. Add `"months": ["january", "february"]` to any step to ask it only in those months. This is how to add spring questions to `monthly_checkin`, which has none for January through April yet. Questions with `save_as` set to `classes`, `hobbies`, `major`, `looking_forward`, or `event_preference` become profile suggestions for staff to approve.

All resource, event, and crisis wording is in `Assets/mentor/mentor_config.json`.

- **Resources and common questions** (`resources`) were adapted from the 2026-27 Peer Mentor training and resource links (marked `"source": "pm_training_26_27"`). They cover campus resources (CAPS and TimelyCare, Luddy tutoring and career services, advising, the Crimson Cupboard, emergency funding, the Health Center, AES, Student Advocates, loaner laptops, buses) and the questions Peer Mentors are trained to answer (food, rooms, bathrooms, location, Greek life, party culture, the gender mix, LLC commitments, and politics). Where the training says "give your personal experience", LIMA gives only the facts and points to a Peer Mentor, since a robot has no experience to share. On politics it says it has no opinions. LLC staff should still check the wording, because the robot states it as fact.
- **Matching:** a resource is shared when one of its keywords starts a word in what the student said ("tutor" matches "tutoring"; "bus" does not match "business"). Resources are checked in file order, at most two are shared, and an automatically matched resource is not repeated in the same check-in.
- **Events and crisis wording are still sample text.** The crisis lines say staff are being notified, but nobody is notified automatically yet (see Safety triage).
- `docs/knowledge/luddy_major_requirements_2026-27.md` summarizes required courses for each Luddy major from the 2026-27 bulletins. It is a reference for mentors; LIMA sends degree questions to advising.

## Safety triage

LIMA checks every student reply (`src/gigi/mentor/safety.py`):

- **Urgent** (for example, self-harm or wanting to die, including about someone else, "kill themselves", "kms", "unalive", "wish I was dead"): LIMA stops the script, gives the 988 Suicide & Crisis Lifeline and emergency information, says staff are being notified, and flags the check-in as urgent.
- **Follow-up** (for example, overwhelmed, stopped going to class, eating alone, and low mood in everyday words: depressed, "feel so down", empty, worthless, "hate my life", "not doing well", "nobody cares", struggling): LIMA acknowledges it, shares a relevant resource, and flags the check-in for the Peer Mentor.
- **Note** (for example, low exam confidence, a question LIMA can't answer): a low-priority flag for mentor follow-up.

This is a keyword screen, not a clinical judgement. It misses indirect language and raises false alarms. Common exaggerations ("I'm going to die on this exam", "the exam killed me") are deliberately not urgent. The phrase lists need review with LLC staff. **Flags only appear in the web app. Nobody is notified automatically yet**, so an urgent flag waits until someone looks. Sessions need human supervision until a real notification and referral process exists.

## The web app: Peer Mentors and staff

Run on the robot with `gigi lima --host 0.0.0.0`. Roles:

| Role | Can |
| --- | --- |
| mentor | Review check-ins and edit profiles for their assigned students and unassigned students |
| staff | Everything mentors can, for all students; assign mentors; delete profiles |
| admin | Everything staff can, plus manage accounts and read the audit log |

Student profile fields (classes, major, hobbies, what they look forward to, events they enjoy) are large text boxes; whole sentences are kept as written, without parsing.

**Reviewing a check-in:**
1. Open the check-in from **Check-ins**. Urgent and follow-up check-ins are listed first.
2. Read the transcript.
3. Keep, edit, or untick the profile suggestions.
4. Optionally add a follow-up note. Don't quote the student in it.
5. Click **Save to profile & delete transcript**.

The transcript text is then deleted from the robot. The check-in's date, flag, reviewer, and follow-up note are kept.

## Data lifecycle

All data stays on the robot in `data/lima/lima.db` (git-ignored).

| Data | Kept until |
| --- | --- |
| Transcript of a check-in | Reviewed, or 14 days (`retention_days`), whichever comes first. Deleted immediately if the student declines consent |
| Profile (name, classes, hobbies, preferences, staff notes) | Staff delete the profile (for example, when a student asks LIMA to forget them) |
| Check-in metadata (date, check-in, flag level and reason, reviewer, follow-up note) | The profile is deleted |
| Audit log (who viewed or deleted what) | Not deleted automatically |

During check-ins, the robot's general interaction logger is switched off, and audio clips of personalized lines are deleted when the check-in ends.

The robot daemon still prints activity output, including recognized speech, to the system log on the Orange Pi. Limit journald retention on robots used with students.

## Running on the Orange Pi

**Getting code onto the robot.** Flashing the Gigi OS image (see the Gigi website's flashing guide) gives a robot with the code as it was when the image was made. To send your changes, use the professor's Bluetooth fleet updater through the LIMA wrapper. Pair the laptop with the robot (`gigi-<number>`, PIN `198420` if asked), then run:

```powershell
python tools/lima_bt_update.py --name gigi-198 --once              # send changed files
python tools/lima_bt_update.py --name gigi-198 --once --check-only # only report differences
```

`tools/lima_bt_update.py` runs `tools/bt_fleet_updater.py` unchanged and only adds LIMA's files to its list: `Assets/mentor/` (check-ins), `Assets/face/lima_face.*.png`, and `tools/download_voices.py`. The updater already sends `src/gigi/` and `Setup/`, converts Windows line endings, verifies every file by hash, keeps the motor calibration, and restarts `gigi-bluetooth.service` (or reboots if the boot configuration changed). It does not send `Resources/` (models) or `data/` (student data), and it does not delete files you removed locally. Do not use `update_gigis_bt.bat` or `bt_fleet_updater.py` directly for LIMA robots: they leave out the check-ins and the LIMA face.

**Voice and pedal packages, over Bluetooth (no internet on the robot).** Run once per robot, with the robot paired:

```powershell
python tools/lima_bt_packages.py --name gigi-198 --check-only   # what is missing
python tools/lima_bt_packages.py --name gigi-198                # download, send, install
```

It downloads Piper and its dependencies as prebuilt wheels for the robot (Linux aarch64, Python 3.10), the `evdev` source (no prebuilt aarch64 wheel exists, so the robot compiles it and needs `gcc`), and the Amy voice into `data/lima_packages/` (git-ignored). It then connects like the fleet updater (Bluetooth SSH through `plink`), asks the robot what it already has, sends only what is missing in 2 MB chunks that resume if the link drops (each file checked by SHA-256), runs `pip install --no-index` in the robot's venv, and writes the team's voice to `data/settings/voice.json` (`--keep-voice-settings` leaves it alone). The full install log is `/tmp/lima_install_bt.log` on the robot. Bluetooth is slow: the first run can send about 130 MB, so expect tens of minutes; run it again after an interruption and it continues. It never restarts the Bluetooth service.

**With internet on the robot** (Wi-Fi from the Gigi web app, or Ethernet shared from the laptop), `python tools/sync_to_robot.py 192.168.1.42` installs the same packages with pip on the robot and reports whether the pedal is plugged in. It copies no files and never restarts the Bluetooth service. It logs in with an SSH key without a passphrase (or PuTTY's `plink` with the robot's password for a plain address).

Then check that it all arrived:

1. The updater ends with `[SUCCESS] Updated & verified`, and `lima_bt_packages.py` (or `sync_to_robot.py`) prints `Piper voice: OK` and `Foot pedal support (evdev): OK`.
2. The robot's screen shows the LIMA face after the service restarts.
3. From the Gigi app, `list` shows `available_mentor_checkins`, and `run mentor_checkin_monthly_checkin` starts a check-in. When you press the pedal, the robot shows the listening icon. When you let go, it answers.
4. If something looks old, look at `journalctl -u gigi-bluetooth -n 50` on the robot for `[PushToTalk] Foot pedal ready`.

**If the robot drops off Bluetooth.** Plug a USB keyboard into the robot, press Ctrl+Alt+F3, log in (`orangepi` / `orangepi`), and run `sudo systemctl status gigi-bluetooth.service --no-pager`. A script copied from a Windows checkout with CRLF line endings stops the service; `cd ~/Code/gigi && sudo sed -i 's/\r$//' Setup/*.sh Setup/*.py Setup/orangepi-hardware-optimization && sudo systemctl restart gigi-bluetooth.service` fixes it. Ctrl+Alt+F1 returns to the face.

- `Setup/setup_orangepi.sh` installs Piper, downloads the default voice, installs pedal support (`evdev`), and adds the user to the `input` group.
- Check-ins appear in the daemon's `list` reply as `available_mentor_checkins`. The mobile app can start one with `run mentor_checkin_monthly_checkin`.
- The robot refuses to start any activity until its motors are calibrated. This is the existing safety lockout.
- The daemon accepts one client at a time. A web app started from the Gigi app (`lima_web`) still starts check-ins through the daemon's watcher; a web app started by hand (`gigi lima`) cannot while the mobile app is connected.

None of this has been tested on an Orange Pi yet. On the robot, check that:
1. `python -c "import piper"` works.
2. The voice speaks in real time.
3. The face looks right on the 7-inch screen.
4. The microphone transcribes students well enough for Talk mode.
5. The foot pedal is found, holding it starts listening, letting go ends the answer, and its key does not type into the face window.

## Before using with real students

- [ ] IRB approval or determination, plus consent forms that match what LIMA actually stores (see `docs/TESTING_GUIDE.md`)
- [ ] LLC staff replace all sample resources, events, and crisis wording, and review every check-in script
- [ ] A real escalation path for urgent flags (who is notified, how, and how fast), agreed with LLC leadership
- [ ] IU single sign-on (CAS/Shibboleth) instead of local passwords, and HTTPS for the web app
- [ ] FERPA review of where the robot, database, and backups live
- [ ] Student identity: the kiosk trusts the name and username typed in. Decide how students are verified
- [ ] Human supervision for every session until the above are in place
