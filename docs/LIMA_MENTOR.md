# LIMA Peer Mentor Features

LIMA is the peer-mentor version of the Gigi robot for first-year students in the Luddy Living Learning Center. This guide covers the new face, the gender-neutral voice and speed control, typed conversations, the one-on-one check-in activities, and the web app where Peer Mentors and staff review check-ins.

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

`lima` is now the default face for every activity. It has soft mint eyes on a plum screen, chosen to contrast with the purple body and keep glare low. It is robot-like rather than human, and expressive without being childlike. It blinks, talks, smiles, and looks around using the same frame names as the original face.

The December 2026 redesign makes it friendlier: big round eyes with white highlights, set low and close to a wide smile, small pink cheeks under the eyes, and a softly lit screen. (The first version's large blank eyes, distant mouth, and wide-set cheek marks read as staring, and the cheeks looked like a stretched nose.) Because the features sit lower, `lima` uses its own band split in `face_definitions.py` (Eyes 0-60%, Nose 60-64%, Mouth 64-100%); the generator refuses to write frames that draw into the Nose band.

- Change the design: edit the colors and shapes at the top of `tools/generate_lima_face.py`, then run `python tools/generate_lima_face.py --preview` and look at `data/lima_face_preview.png`.
- Switch back to the original face: set `GIGI_FACE=fuzzy`.

## The voice

| | |
| --- | --- |
| Engine | [Piper](https://github.com/OHF-Voice/piper1-gpl): neural TTS that runs in real time on CPUs like the Orange Pi's RK3588 |
| Default voice | `en_US-sam-medium`, trained on the open **Sam** non-binary voice dataset (Accenture Labs / CereProc), Apache-2.0 |
| Speed | 0.6x to 1.6x. Staff set the default; students set their own per check-in |
| Pitch | Optional shift of -4 to +4 semitones |
| Fallback | If Piper or the voice file is missing, the robot uses its previous voice (Nix TTS) |

Settings are stored in `data/settings/voice.json` on each robot. The robot rereads them before every sentence, so changes from the web app apply immediately. Staff can change them in the web app under **Robot voice**.

**Choosing a voice.** No synthetic voice is heard as gender-neutral by every listener, and pitch alone does not make a voice sound neutral. Pick by listening, ideally with LLC students:

```powershell
python tools/download_voices.py en_US-libritts_r-medium   # optional: 904-speaker voice for more candidates
python tools/voice_audition.py --pitch -1.5
# open data/voice_audition/index.html
```

The audition page plays the same three mentor lines in each candidate voice and shows its median pitch. For reference, Sam measured 151 Hz. The page also shows the exact settings to copy into **Robot voice**.

**Licenses.** The `piper-tts` package is GPL-3.0-or-later; this project is Apache-2.0. It is an optional extra (`pip install -e ".[voice]"`). Check with your instructor before redistributing a robot image that includes it. Voice models have their own licenses (listed on each voice's model card): Sam is Apache-2.0, and LibriTTS-R is CC BY 4.0, which requires attribution.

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
1. LIMA asks for the student's name, unless they gave it in the web app.
2. It explains what it keeps, who reads it, and when it will tell staff.
3. It asks for consent. If the student says no, nothing is kept.
4. It greets the student, mentioning things it remembers from earlier visits.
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

- **Urgent** (for example, self-harm or wanting to die): LIMA stops the script, gives the 988 Suicide & Crisis Lifeline and emergency information, says staff are being notified, and flags the check-in as urgent.
- **Follow-up** (for example, overwhelmed, stopped going to class, eating alone): LIMA acknowledges it, shares a relevant resource, and flags the check-in for the Peer Mentor.
- **Note** (for example, low exam confidence, a question LIMA can't answer): a low-priority flag for mentor follow-up.

This is a keyword screen, not a clinical judgement. It misses indirect language and raises false alarms. **Flags only appear in the web app. Nobody is notified automatically yet**, so an urgent flag waits until someone looks. Sessions need human supervision until a real notification and referral process exists.

## The web app: Peer Mentors and staff

Run on the robot with `gigi lima --host 0.0.0.0`. Roles:

| Role | Can |
| --- | --- |
| mentor | Review check-ins and edit profiles for their assigned students and unassigned students |
| staff | Everything mentors can, for all students; assign mentors; delete profiles; set the robot voice |
| admin | Everything staff can, plus manage accounts and read the audit log |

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

**Getting code onto the robot.** Flashing the Gigi OS image (see the Gigi website's flashing guide) gives a robot with the code as it was when the image was made. To send your changes, use `tools/sync_to_robot.py` from your laptop while the laptop and the robot are on the same network:

```powershell
python tools/sync_to_robot.py 192.168.1.42     # the robot's IP address (or set ROBOT_IP)
```

It copies `src/`, `Setup/`, `docs/`, `tools/`, the check-ins, and the LIMA face frames to `/home/orangepi/Code/gigi`. It also installs Piper, the voice, and pedal support if they are missing, restarts `gigi-bluetooth.service` (the daemon the Gigi app talks to), and prints what it found. It uses SSH with your key, or `plink`/`pscp` (PuTTY) with the robot's password. Then check that the code really arrived:

1. The output shows `Restart service: OK`, `Service status: active`, a `ROBOT READY:` line, and `Foot pedal on robot:` with the pedal's name (plug it in first).
2. The robot's screen shows the new face after the daemon restarts.
3. From the Gigi app, `list` shows `available_mentor_checkins`, and `run mentor_checkin_monthly_checkin` starts a check-in. When you press the pedal, the robot shows the listening icon. When you let go, it answers.
4. If something looks old, run `ssh orangepi@<robot-ip> "journalctl -u gigi-bluetooth -n 50"` and look for `[PushToTalk] Foot pedal ready`.

`sync_to_robot.py` copies files over the robot's copy. It does not delete files you removed locally, and it does not send `Resources/` (models) or `data/` (student data).

- `Setup/setup_orangepi.sh` installs Piper, downloads the Sam voice, installs pedal support (`evdev`), and adds the user to the `input` group.
- Check-ins appear in the daemon's `list` reply as `available_mentor_checkins`. The mobile app can start one with `run mentor_checkin_monthly_checkin`.
- The robot refuses to start any activity until its motors are calibrated. This is the existing safety lockout.
- The daemon accepts one client at a time. While the mobile app is connected, the web app cannot start a check-in.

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
