# LIMA's face and expressions

LIMA's face is meant to feel warm, welcoming and natural to talk to. It should react quickly, show the student it is listening, and match what is being said. It should also never look cheerful while a student is sharing something hard. This guide explains how the face works and how to change it.

The default "mascot" style has glowing aqua eyes, eyebrows and a mouth on a deep navy screen, in a simple flat-cartoon robot style. The eyebrows carry most of the emotion, so expressions read at a glance from across a room.

![Moods](images/lima_face_moods.png)

*Mascot style. Top row: neutral, listening, thinking, happy. Bottom row: empathy, calm, talking, blinking.*

## What the student sees

| Moment in the conversation | Face (mood) | What it looks like |
|---|---|---|
| LIMA is waiting for an answer (talking, pedal, or typing) | `listen` | Eyes a little wider with one slightly higher, like a head tilt, gently lifted eyebrows, and a small closed smile. A **microphone badge** shows in the top-right corner while the microphone is actually on. |
| The student has just answered | `think` | Eyes glance up to the side, one eyebrow raised, thought dots rising beside the head, and a small sideways mouth. This covers the time it takes to prepare the spoken reply, so there is no blank pause. |
| Good news or friendly lines ("Welcome back!", "That sounds fun") | `happy` | Smiling eye arcs and a big closed smile. |
| The student seems stressed, sad, lonely, or rates themselves 1 or 2 | `empathy` | Worried eyebrows (inner ends raised) and a small, soft frown. It reads as sympathy, not distress. |
| Crisis resources, safety, and privacy information | `calm` | Relaxed, steady eyes and a small kind mouth. **Never a grin.** Once a student says something urgent, LIMA stays calm for the rest of the session. |
| Everything else | `neutral` | The resting smile. |

The face also does a few small things that make it feel natural:

- **It blinks while talking,** about every 3 to 5 seconds, timed to the length of each sentence.
- **It blinks while waiting,** for example while a student is typing or deciding when to press the pedal, instead of freezing.
- **Blinks use the current mood's eyes,** so the empathy face doesn't snap back to neutral eyes for a moment when it blinks.
- **The closed mouth between words follows the mood,** so LIMA doesn't flash a smile between words while saying something serious.
- **The talking mouth is a soft open shape** rather than a grin, so it fits both cheerful and serious lines.

## How LIMA picks a mood

The rules are in `src/gigi/mentor/emotion.py`. Like the safety screen, they are keyword rules, not emotion recognition, so they are easy to read, test and change.

1. **The student's reply gets a label** from `read_student(text)`:
   - `distress` means the safety triage found something urgent (`mentor/safety.py`).
   - `down` means the safety follow-up list or everyday words like "stressed", "tired", "worried" or "not great".
   - `up` means words like "good", "fun", "excited" or "got an internship".
   - `neutral` covers everything else. A 1 to 5 self-rating also sets the label: 1 or 2 is `down` and 4 or 5 is `up`.
2. **Each of LIMA's lines gets a face** from `mood_for_line(line, label)`, checked in this order:
   1. `distress`: `calm`
   2. A serious line (mentions 988, crisis, CAPS, counseling, safety): `calm`
   3. `down`: `empathy`
   4. `up`, or a cheerful line ("welcome", "great", "glad", "have a great..."): `happy`
   5. Otherwise: `neutral`
3. **The check-in runner** (`mentor/checkin.py`) shows `listen` before every answer and `think` right after it. It sets the line's face just before speaking. The new face appears when the audio starts, so `think` stays on screen while the voice is being generated.

Because negative signals come from the same triage that flags Peer Mentors, the face and the escalation rules always agree. **Keep the floor rules if you ever add an AI model:** distress always means calm, and serious lines are never happy.

## Styles and color themes

```bash
python tools/generate_lima_face.py --preview            # write the frames (mascot style) and data/lima_face_preview.png
python tools/generate_lima_face.py --compare            # data/lima_face_themes.png: every style side by side
python tools/generate_lima_face.py --theme sunrise      # use the classic style in a color theme instead
```

The **mascot** style is the default. Its colors and sizes are in `MASCOT` near the middle of the generator, and the expression of each frame is in `_M_BASE`. The older **classic** style (round eyes, no eyebrows) is still available in four color themes:

| Classic theme | Screen | Eyes | Mouth |
|---|---|---|---|
| `sunrise` | warm cream to peach | deep plum | coral |
| `sky` | pale sky blue | navy | coral |
| `lavender` | light lavender (matches the purple body) | plum | rose |
| `plum` | dark plum (the v2 face) | glowing mint | mint |

![Themes](images/lima_face_themes.png)

The robot cuts the frames into eye, nose and mouth strips every time it starts, so **restart LIMA after regenerating**. On the robot, `update_gigis_bt.bat` copies the frames over.

## Where things live

| File | What it does |
|---|---|
| `tools/generate_lima_face.py` | Draws all 31 frames and the microphone badge. Colors are in `THEMES`; shapes are in `GEOMETRY`, `EYES`, `MOUTH` and `MOOD_FRAMES`. |
| `Assets/face/lima_face.001-031.png` | The generated frames (1-15 as before; 16-31 are the mood faces and their blinks). |
| `Assets/face/listening_ear.png` | The microphone badge. It keeps its old file name because every face loads it from there. The old image had a checkerboard painted into it, which showed as a gray square. |
| `src/gigi/expression/face_definitions.py` | Frame numbers for each sequence, plus the `moods` table. |
| `src/gigi/expression/face_display.py` | `Face.set_mood()`, `blink_sequence()` and `speaking_eyes()`. Mood-aware `set_face()`. |
| `src/gigi/core/robot.py` | `run_character(face_data={"natural_blinks": True})` adds a blink track that matches the speech length. Listening blinks use the mood. |
| `src/gigi/mentor/robot_io.py` | `set_mood()`, `idle()` (blinking while waiting), and natural blinks when LIMA speaks. |
| `src/gigi/mentor/emotion.py` | The rules above. |
| `tests/test_lima_expressions.py` | Tests for the rules, the face engine's mood handling, blinks, the frames, and the faces shown during real check-in flows. |

## Adding or changing an expression

1. **Draw it.** In `tools/generate_lima_face.py`, add an entry to `MOOD_FRAMES`: `"name": (first_frame, eye_spec, mouth_spec)`. Use the next free frame number (32) and leave room for 3 blink frames after it. If you need new shapes, add an eye `style` to `draw_eye` or a mouth `kind` to `draw_mouth`. Raise `FRAME_COUNT`.
2. **Register it.** In `face_definitions.py`, add `("name", [n])` and `("blink_name", [n, n+1, n+2, n+3, n+2, n+1, n])` to Eyes, `("name", [n])` to Mouth, and a line to `moods`.
3. **Use it.** Return it from `mood_for_line` in `emotion.py`, or call `runner._mood("name")` at the right moment in `checkin.py`.
4. **Check it.** Run `python tools/generate_lima_face.py --preview` and `python -m unittest tests/test_lima_expressions.py`. The generator refuses to save frames that draw into the nose strip (rows 432-460), because those wouldn't line up when eyes and mouth come from different frames.

## Testing

```bash
python -m unittest tests/test_lima_expressions.py -v
gigi virtual     # then start a check-in in the Virtual Robot Console and watch the face
```

In the virtual robot, speech is instant, so the `think` face only flickers. On the robot, it stays up while Piper generates the voice.

## Known limits

- **Keywords miss things,** such as sarcasm, indirect language and typos, just like the safety screen. A miss shows the neutral face, never a wrong cheerful one during a crisis.
- **The `up` and `down` labels last until the student's next answer.** For example, after "it was so fun", LIMA's next question also gets a smile.
- **Not checked on the robot yet:** the colors and the microphone badge on the 7-inch screen, and how long `think` shows while Piper runs.
