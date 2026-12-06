"""Coordinate Gigi's interactive reading-fluency tutoring activity.

This module is an activity-level orchestrator: it connects ``GigiRobot`` speech,
hearing, vision, movement, face rendering, and session logging rather than
implementing those hardware drivers itself. The robot guides a learner through
story selection, passage reading, optional pronunciation practice, and optional
comprehension questions.

The tutoring pipeline consists of:

1. Recognizing or asking for the learner's name and opening their logging session.
2. Loading a story and the learner's persistent word bank.
3. Displaying an active sentence and a preview sentence in the karaoke overlay.
4. Aligning streaming ASR hypotheses with expected words, tolerating common
   omissions, approximate matches, and unfinished syllables.
5. Reviewing selected mistakes with single-word recognition and, when available,
   Citrinet goodness-of-pronunciation (GOP) scoring.
6. Asking comprehension questions and recording responses with encouraging
   feedback. Responses are logged, not automatically graded for correctness.
7. Clearing visual guidance and stopping activity resources.

Dependencies and deployment:
    Python 3.10+, Pillow, and the Gigi framework are required. The configured
    robot supplies optional speech, microphone/ASR, camera/vision, display, and
    movement backends. Guidance images additionally use NumPy/OpenCV or Pygame,
    depending on the face renderer. Passage assets live beneath
    ``PROJECT_ROOT/Assets/ReadingFluency``; missing default assets are created.
    Word-bank and activity logs are written beneath the robot logger's user and
    session directories when logging is available.

Design:
    The activity delegates face-tracker lifecycle support to the shared
    ``BackgroundFaceTracker`` implementation. Vision remains running while
    tracking is disabled during reading, avoiding camera restart races.
    Listening callbacks rebuild alignment from the start-of-turn snapshot so
    revised ASR hypotheses do not simply append duplicate progress. Speech
    prewarming runs in a daemon thread to keep passage startup responsive.

Example:
    Run with the robot's configured hardware and choose a story by voice::

        play_reading_fluency()

    Skip the greeting, voice selection, and comprehension phase::

        play_reading_fluency(
            run_hello=False,
            run_selection=False,
            story_override="space",
            run_comprehension=False,
        )
"""

# --- Standard-library and framework dependencies ---

import os
import json
import sys
import time
import datetime
import string
import re
import random
import threading
from difflib import SequenceMatcher

from PIL import Image

# Retain the module location and shared configuration imports for compatibility
# with existing activity integrations.
current_dir = os.path.dirname(os.path.abspath(__file__))
from gigi.core.config import PROJECT_ROOT as gigi_dir, ASSETS_DIR
from gigi.core.robot import GigiRobot as Character
from gigi.activities.common import extract_name, BackgroundFaceTracker


# --- String-alignment utility ---

def levenshtein_distance(s1: str, s2: str) -> int:
    """Compute the unit-cost Levenshtein edit distance between two strings.

    Insertions, deletions, and substitutions each cost one; matching characters
    cost zero. Only the preceding dynamic-programming row is retained, giving
    O(len(s1) * len(s2)) time and O(min(len(s1), len(s2))) auxiliary space.

    Args:
        s1: First string, compared literally without normalization.
        s2: Second string, compared literally without normalization.

    Returns:
        Minimum number of character edits required to transform one string into
        the other. An empty string has distance equal to the other's length.

    Raises:
        TypeError: If an input does not support the required string operations.

    Example:
        >>> levenshtein_distance("kitten", "sitting")
        3
        >>> levenshtein_distance("", "read")
        4
    """
    # Keep the shorter string on the row axis to minimize working storage.
    if len(s1) < len(s2):
        return levenshtein_distance(s2, s1)
    if len(s2) == 0:
        return len(s1)

    previous_row = range(len(s2) + 1)
    for i, c1 in enumerate(s1):
        current_row = [i + 1]
        for j, c2 in enumerate(s2):
            # The three neighboring cells represent inserting, deleting, or
            # replacing a character; a matching pair has no substitution cost.
            insertions = previous_row[j + 1] + 1
            deletions = current_row[j] + 1
            substitutions = previous_row[j] + (c1 != c2)
            current_row.append(min(insertions, deletions, substitutions))
        previous_row = current_row
    return previous_row[-1]


# --- Public activity entry point ---

def play_reading_fluency(
    show_karaoke: bool = True,
    run_hello: bool = True,
    run_selection: bool = True,
    story_override: str | None = None,
    run_comprehension: bool = True,
    force_reread: bool = False,
) -> None:
    """Run a complete robot-led reading-fluency session.

    A sentence-level state machine tracks the learner's position, word states,
    silence turns, and correction attempts. Streaming ASR updates drive the
    karaoke overlay. Selected errors are reviewed after a listening turn; the
    activity favors continued reading over repeated interruption.

    Args:
        show_karaoke: Enable reading-overlay updates when a face is available.
            Guidance images and reading-status updates may still be used
            independently of this flag.
        run_hello: Run the introduction and resolve a name through vision or
            speech. When false, retain the existing default name, ``"Goren"``.
        run_selection: Ask the learner to choose a story by voice. When false,
            use ``story_override`` or the first available story.
        story_override: Story filename prefix used only when voice selection is
            disabled, for example ``"space"`` for ``space_passage.txt``.
        run_comprehension: Ask and log the story's comprehension questions.
        force_reread: Make every eligible mistake pass the reread-probability
            gate. Existing correction limits and auto-pass rules still apply.

    Returns:
        None. Progress is communicated through robot output and session logs.

    Raises:
        Exception: Robot construction or setup before the protected session may
            propagate dependency or I/O failures. Errors during the protected
            session are reported and followed by cleanup; cleanup failures may
            also propagate.

    Example:
        >>> # Requires a configured robot runtime and story assets.
        >>> # play_reading_fluency(run_selection=False, story_override="space")
    """
    print("====================================================")
    print("             GIGI Reading Fluency Demo              ")
    print("====================================================")

    # Wakeup initializes the face and brings available movement hardware home.
    gigi = Character(character_name="fuzzy", wakeup=True, activity="ReadingFluency")

    # --- Per-user persistence ---

    word_bank: dict[str, str] = {}
    word_bank_file: str | None = None

    def save_word_bank() -> None:
        """Persist the current learner's word-status mapping when configured.

        Args:
            None. Uses the enclosing session's word bank and file path.

        Returns:
            None. Does nothing until a word-bank path has been resolved.

        Raises:
            No ordinary exception is propagated; serialization and file errors
            are printed so persistence failures do not stop tutoring.
        """
        nonlocal word_bank_file, word_bank
        if word_bank_file:
            try:
                with open(word_bank_file, 'w', encoding='utf-8') as f:
                    json.dump(word_bank, f, indent=4)
            except Exception as e:
                print(f"[Word Bank] Error saving word bank: {e}")

    # Allow robot subsystems time to initialize before issuing activity output.
    time.sleep(2)

    # --- Asset setup and shared tracking lifecycle ---

    assets_dir = os.path.join(gigi_dir, 'Assets', 'ReadingFluency')
    if not os.path.exists(assets_dir):
        os.makedirs(assets_dir)

    passage_file = os.path.join(assets_dir, 'passage.txt')
    if not os.path.exists(passage_file):
        with open(passage_file, 'w') as f:
            f.write("The quick brown fox jumps over the lazy dog. It was a sunny day and everyone was happy.")

    questions_file = os.path.join(assets_dir, 'questions.txt')
    if not os.path.exists(questions_file):
        with open(questions_file, 'w') as f:
            f.write("What animal jumped over the dog?\nHow was the weather that day?\n")

    # Use the shared tracker implementation; do not duplicate its threading or
    # lifecycle logic in this activity (BUG-261007-18).
    tracker = BackgroundFaceTracker(gigi)

    # --- Session diagnostics and renderer instrumentation ---

    session_log_file: str | None = None
    start_session_time = time.time()
    last_event_time = start_session_time

    def log_reading_event(msg: str) -> None:
        """Print and optionally persist a timestamped activity event.

        Each line includes wall-clock time, elapsed session time, and the
        interval since the preceding event. The session path is resolved lazily
        because user logging is initialized after the greeting.

        Args:
            msg: Event description to record.

        Returns:
            None.

        Raises:
            No file-write exception is propagated; failures are printed.
            Errors accessing an incompatible logger may propagate to the
            enclosing session handler.
        """
        nonlocal last_event_time, session_log_file
        now = time.time()
        elapsed = now - start_session_time
        dt = now - last_event_time
        last_event_time = now

        timestamp = datetime.datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        log_line = f"[{timestamp}] (+{elapsed:6.3f}s, dt={dt:6.3f}s) {msg}"
        print(log_line)
        if not session_log_file and getattr(gigi, 'logger', None) and gigi.logger.session_dir:
            session_log_file = os.path.join(gigi.logger.session_dir, "reading_fluency_session.log")
        if session_log_file:
            try:
                with open(session_log_file, 'a', encoding='utf-8') as f:
                    f.write(log_line + "\n")
            except Exception as e:
                print(f"[Logger Error] Could not write to session log: {e}")

    def on_ui_state_update(
        active: bool,
        passage_words: list[str],
        current_word_idx: int | None,
        word_states: list[str],
        last_wrong_heard: dict[str, str] | None,
        reading_status: str | None,
        render_engine: str = "cv",
        frame_number: int = 0,
    ) -> None:
        """Log the karaoke state reported by the actual face renderer.

        OpenCV ``cv2.imshow`` and Pygame ``display.flip`` callbacks report
        rendered frames rather than merely requested UI changes. Newline tokens
        separate active and preview sentences; correct, wrong, and unread states
        correspond to green, red, and white/gray text.

        Args:
            active: Whether the reading overlay is visible.
            passage_words: Display tokens, including optional newline tokens.
            current_word_idx: Highlighted token index, or None when finished.
            word_states: Parallel state labels; missing labels display as unread.
            last_wrong_heard: Renderer-provided error context. Accepted for
                callback compatibility but not included in this log.
            reading_status: Optional status label, such as ``"listening"``.
            render_engine: ``"cv"`` for OpenCV; otherwise labeled as Pygame.
            frame_number: Renderer-supplied frame counter.

        Returns:
            None.

        Raises:
            TypeError: If callback values do not support the expected indexing
                or comparisons.
        """
        engine_label = "OpenCV cv2.imshow" if render_engine == "cv" else "Pygame display.flip"
        if not active:
            log_reading_event(f"[ACTUAL SCREEN RENDERED ({engine_label}), frame=#{frame_number}] active=False (Overlay Hidden)")
            return
        words_summary = []
        if passage_words:
            for idx, w in enumerate(passage_words):
                if w == "\n":
                    words_summary.append("[NEWLINE]")
                    continue
                st = word_states[idx] if (word_states and idx < len(word_states)) else 'unread'
                color_label = "GREEN" if st == 'correct' else ("RED" if st == 'wrong' else "WHITE/GRAY")
                box_label = " [YELLOW HIGHLIGHT BOX]" if (current_word_idx is not None and idx == current_word_idx) else ""
                words_summary.append(f"{idx}:'{w}'({color_label}{box_label})")
        highlight_word = passage_words[current_word_idx] if (passage_words and current_word_idx is not None and 0 <= current_word_idx < len(passage_words)) else "None"
        status_str = f", status='{reading_status}'" if reading_status else ""
        log_reading_event(f"[ACTUAL SCREEN RENDERED ({engine_label}), frame=#{frame_number}{status_str}] HighlightedWord: '{highlight_word}' (idx={current_word_idx}) | Words: [{', '.join(words_summary)}]")

    if gigi.face:
        gigi.face.ui_logger = on_ui_state_update

    def speak_and_log(
        text: str,
        sequence: str | None = None,
        movement: str | None = None,
    ) -> None:
        """Issue robot speech with optional expression/movement and timing logs.

        Args:
            text: Text supplied to the robot's speech/viseme subsystem.
            sequence: Optional face-animation sequence name.
            movement: Optional movement command accepted by ``run_character``.

        Returns:
            None.

        Raises:
            Exception: Robot speech, rendering, or movement failures propagate
                to the enclosing session handler.
        """
        t_start = time.time()
        log_reading_event(f"[Robot Speech START] text='{text}' | sequence={sequence} | movement={movement}")
        kwargs = {'viseme_data': {'text': text, 'file': None}}
        if sequence:
            kwargs['face_data'] = {'sequence': sequence}
        if movement:
            kwargs['movement_data'] = movement
        gigi.run_character(**kwargs)
        t_end = time.time()
        duration = t_end - t_start
        log_reading_event(f"[Robot Speech END] duration={duration:.3f}s for text='{text}'")

    # --- Greeting, identity resolution, and story selection ---

    try:
        log_reading_event("Starting Reading Fluency session...")
        log_reading_event(f"Parameters: show_karaoke={show_karaoke}, run_hello={run_hello}, run_selection={run_selection}, story_override={story_override}, run_comprehension={run_comprehension}")
        name = "Goren"

        if run_hello:
            if gigi.vision:
                print("[Reading Fluency] Starting background vision system...")
                gigi.vision.run_vision()
                time.sleep(1.0)

            speak_and_log('Hello! My name is Gigi. I am your reading assistant today.', movement='wave_hello')

            # Ignore temporary cache identifiers and unresolved recognition
            # entries; only a recognized registered name is used for greeting.
            name = None
            if gigi.vision:
                print("[Reading Fluency] Checking recognized faces in the face cache...")
                all_faces = gigi.vision.face_cache.get_all_faces()
                print(f"[Reading Fluency] Face cache contains {len(all_faces)} active face(s).")
                for face_id, face_info in all_faces.items():
                    face_name = face_info.get('name', 'Unknown')
                    print(f"[Reading Fluency] Face ID {face_id} detected in cache: name='{face_name}', recognition_attempted={face_info.get('recognition_attempted', False)}")
                    is_face_pattern = re.match(r'^face_\d{4}$', face_name) is not None
                    is_unknown = (face_name == 'Unknown' or is_face_pattern or (face_name == 'Recognizing...' and face_info.get('recognition_attempted', False)))

                    if not is_unknown and face_name != 'Recognizing...':
                        name = face_name
                        print(f"[Reading Fluency] Selected recognized user: '{name}' (from Face ID {face_id})")
                        break
                if not name:
                    print("[Reading Fluency] No recognized registered user found in face cache.")

            if name:
                speak_and_log(f'Hello {name}, it is great to see you again!', sequence='smile')
            else:
                # The shared extractor handles natural-language name responses.
                speak_and_log("What is your name? Tell me clearly!")
                if gigi.hearing:
                    gigi.hearing.texts = []
                    t_name_start = time.time()
                    gigi.listen_backchannel(timeout=8)
                    t_name_end = time.time()
                    heard_text = " ".join(gigi.hearing.texts).strip()
                    log_reading_event(f"[Name Recognition] Heard '{heard_text}' in {t_name_end - t_name_start:.3f}s")
                    if heard_text:
                        name = extract_name(heard_text, gigi=gigi)
                    else:
                        name = "Friend"
                else:
                    name = "Friend"

                speak_and_log(f"It is wonderful to meet you, {name}!", sequence='smile')

        gigi.log_user_name(name)
        log_reading_event(f"Resolved user name: {name}")

        # A user's word bank lives one directory above their current session.
        if getattr(gigi, 'logger', None) and gigi.logger.session_dir:
            user_dir = os.path.dirname(gigi.logger.session_dir)
            word_bank_file = os.path.join(user_dir, "word_bank.json")
            log_reading_event(f"Word bank file path: '{word_bank_file}'")
            if os.path.exists(word_bank_file):
                try:
                    with open(word_bank_file, 'r', encoding='utf-8') as f:
                        word_bank = json.load(f)
                    log_reading_event(f"[Word Bank] Loaded word bank for '{name}' with {len(word_bank)} words.")
                except Exception as e:
                    log_reading_event(f"[Word Bank] Error loading word bank: {e}")
            else:
                log_reading_event("[Word Bank] Word bank file does not exist yet. Will create on save.")

        # Story prefixes pair *_passage.txt with optional *_questions.txt.
        passage_files = [f for f in os.listdir(assets_dir) if f.endswith('_passage.txt')]
        options = [f[:-12] for f in passage_files]
        options.sort()
        log_reading_event(f"Available stories found: {options}")

        if not options:
            default_passage = os.path.join(assets_dir, 'space_passage.txt')
            with open(default_passage, 'w') as f:
                f.write("The quick brown fox jumps over the lazy dog. It was a sunny day and everyone was happy.")
            default_questions = os.path.join(assets_dir, 'space_questions.txt')
            with open(default_questions, 'w') as f:
                f.write("What animal jumped over the dog?\nHow was the weather that day?\n")
            options = ['space']

        if len(options) > 1:
            options_text = ", ".join(options[:-1]) + ", and " + options[-1]
        else:
            options_text = options[0]

        selected_option = None
        if run_selection:
            speak_and_log(f"I have some stories for you to read. We can read about {options_text}. Which one would you like to choose?")

            if gigi.hearing:
                for attempt in range(3):
                    gigi.hearing.texts = []
                    t_sel_start = time.time()
                    gigi.listen_backchannel(timeout=8)
                    t_sel_end = time.time()
                    heard_text = " ".join(gigi.hearing.texts).strip().lower()
                    log_reading_event(f"[Story Selection] Attempt {attempt + 1}: Heard '{heard_text}' in {t_sel_end - t_sel_start:.3f}s")

                    for opt in options:
                        # Retain the existing plural-tolerant substring policy
                        # and the common ASR confusion between "test" and "text".
                        base_opt = opt.rstrip('s')
                        if opt == "test" and ("text" in heard_text or "test" in heard_text):
                            selected_option = "test"
                            break
                        elif base_opt in heard_text:
                            selected_option = opt
                            break

                    if selected_option:
                        log_reading_event(f"[Story Selection] Match found! Selected story: '{selected_option}'")
                        break

                    if attempt < 2:
                        speak_and_log(f"Sorry, I didn't catch that. Which story would you like: {options_text}?")

                if not selected_option:
                    selected_option = options[0]
                    log_reading_event(f"[Story Selection] No valid response after 3 attempts. Defaulting to: '{selected_option}'")
            else:
                selected_option = options[0]
                log_reading_event(f"[Story Selection] Hearing module disabled. Defaulting to: '{selected_option}'")
        else:
            selected_option = story_override if story_override else options[0]
            log_reading_event(f"[Story Selection] Selection phase skipped. Using override/default: '{selected_option}'")

        # --- Theme images and passage preparation ---

        face_assets_dir = os.path.join(assets_dir, 'face')
        if gigi.face and os.path.exists(face_assets_dir):
            for file in os.listdir(face_assets_dir):
                if file.startswith(selected_option) and file.endswith(('.png', '.jpg', '.jpeg')):
                    img_name = file.split('.')[0]
                    img_path = os.path.join(face_assets_dir, file)
                    try:
                        img = Image.open(img_path)
                        if gigi.face.IMAGE_OPTION == "cv":
                            import numpy as np
                            import cv2
                            # Pillow supplies RGB; OpenCV expects BGR arrays.
                            img_array = np.array(img.convert("RGB"))
                            img_array = cv2.cvtColor(img_array, cv2.COLOR_RGB2BGR)
                        elif gigi.face.IMAGE_OPTION == "pygame":
                            import pygame
                            img_array = pygame.image.fromstring(img.tobytes(), img.size, img.mode)
                        gigi.face.guidance_images[img_name] = img_array
                        print(f"[Reading Fluency] Dynamically loaded guidance image '{img_name}'")
                    except Exception as e:
                        print(f"[Reading Fluency] Error loading guidance image {file}: {e}")

        theme_img = None
        if gigi.face:
            theme_img = f"{selected_option}1"
            if theme_img in gigi.face.guidance_images:
                gigi.face.guidance = theme_img
            else:
                theme_img = None

        speak_and_log(f"Great selection! Let's read the {selected_option} story. Please read the passage in front of you slowly and clearly.")

        # Suppress tracking movement without stopping vision: restarting the
        # camera here can race with other framework camera consumers.
        gigi.disable_face_tracking = True

        passage_file = os.path.join(assets_dir, f"{selected_option}_passage.txt")
        questions_file = os.path.join(assets_dir, f"{selected_option}_questions.txt")

        with open(passage_file, 'r', encoding='utf-8') as f:
            passage_text = f.read().strip()
            print(f"\n--- Selected Theme: {selected_option} ---")
            print(f"--- Please read the following passage ---\n{passage_text}\n-----------------------------------------\n")

        gigi.log_variable("selected_story", selected_option)
        gigi.log_variable("passage_text", passage_text)

        # Sentence boundaries require punctuation followed by whitespace; this
        # deliberately simple segmentation keeps original display punctuation.
        sentences = [s.strip() for s in re.split(r'(?<=[.!?])\s+', passage_text) if s.strip()]
        log_reading_event(f"Passage text loaded: '{passage_text}'")
        log_reading_event(f"Parsed {len(sentences)} sentences: {sentences}")

        def prewarm_passage_speech() -> None:
            """Prepare word-modeling speech audio asynchronously.

            Unique alphabetic passage tokens are used to warm the speech
            subsystem's audio objects. Cache ownership and synchronization
            remain the speech subsystem's responsibility.

            Args:
                None. Uses the enclosing robot and passage text.

            Returns:
                None. Does nothing if speech is unavailable.

            Raises:
                No ordinary per-word synthesis exception is propagated;
                prewarming is best effort and must not interrupt the session.
            """
            if getattr(gigi, 'speech', None):
                words = set(re.findall(r'\b[a-zA-Z]+\b', passage_text))
                for w in words:
                    txt = f"The word is {w}. Let's keep reading!"
                    try:
                        gigi.speech.update_audio_objects(text=txt)
                    except Exception:
                        pass

        # A daemon worker does not delay process exit; the activity does not
        # wait for all cache entries before starting microphone verification.
        threading.Thread(target=prewarm_passage_speech, daemon=True).start()

        reading_mistakes: list[dict[str, str]] = []
        gigi.log_variable("reading_mistakes", reading_mistakes)

        # --- Reading verification helpers ---

        if gigi.hearing:
            # Short buffers reduce feedback latency for streaming recognition.
            if hasattr(gigi.hearing, 'audio_processor'):
                gigi.hearing.audio_processor.buffer_duration = 0.8
                log_reading_event("Set audio_processor buffer_duration to 0.8s")
            if hasattr(gigi.hearing, '_raw_buf_duration'):
                gigi.hearing._raw_buf_duration = 0.8
                log_reading_event("Set hearing _raw_buf_duration to 0.8s")

            NUMBER_MAP = {
                '0': 'zero', '1': 'one', '2': 'two', '3': 'three', '4': 'four', '5': 'five',
                '6': 'six', '7': 'seven', '8': 'eight', '9': 'nine', '10': 'ten',
                '11': 'eleven', '12': 'twelve', '13': 'thirteen', '14': 'fourteen', '15': 'fifteen',
                '16': 'sixteen', '17': 'seventeen', '18': 'eighteen', '19': 'nineteen', '20': 'twenty'
            }

            def normalize_word_str(w: str) -> str:
                """Normalize a token for spoken-word comparisons.

                Args:
                    w: Token to lowercase, trim, and strip of ASCII punctuation.
                        Curly apostrophes are converted before punctuation
                        removal. Digit tokens from 0 through 20 become words.

                Returns:
                    Normalized text, possibly empty.

                Raises:
                    AttributeError: If ``w`` does not support string methods.
                """
                clean = w.lower().strip().replace("’", "'").translate(str.maketrans('', '', string.punctuation))
                return NUMBER_MAP.get(clean, clean)

            def is_match(w1: str, w2: str) -> bool:
                """Accept exact normalized matches or similar ASR spellings.

                Args:
                    w1: First token, typically recognized speech.
                    w2: Second token, typically the expected passage word.

                Returns:
                    Whether normalized tokens are equal or their
                    ``SequenceMatcher`` similarity is strictly above 0.75.
                    This is a spelling heuristic, not a phonetic assessment.

                Raises:
                    AttributeError: If a token is not string-like.
                """
                n1 = normalize_word_str(w1)
                n2 = normalize_word_str(w2)
                return n1 == n2 or SequenceMatcher(None, n1, n2).ratio() > 0.75

            fillers = {"um", "uh", "ah", "like", "so", "well", "and", "i", "mean"}

            def count_syllables(word: str) -> int:
                """Estimate syllable count using contiguous vowel groups.

                Args:
                    word: Word to lowercase and strip of ASCII punctuation.

                Returns:
                    Zero for an empty cleaned token; otherwise at least one.
                    A trailing ``e`` discounts one vowel group. This heuristic
                    controls review frequency, not pronunciation correctness.

                Raises:
                    AttributeError: If ``word`` is not string-like.
                """
                word = word.lower().strip()
                word = word.translate(str.maketrans('', '', string.punctuation))
                if not word:
                    return 0
                vowels = "aeiouy"
                count = 0
                if word[0] in vowels:
                    count += 1
                for index in range(1, len(word)):
                    if word[index] in vowels and word[index - 1] not in vowels:
                        count += 1
                if word.endswith("e"):
                    count -= 1
                if count == 0:
                    count += 1
                return count

            def is_prefix_or_syllable(heard: str, expected: str) -> bool:
                """Detect a possible unfinished sounding-out fragment.

                The policy accepts exact prefixes, internal fragments of at
                least two characters, or an approximate prefix of at least
                three characters with Levenshtein distance at most one. It is a
                permissive text heuristic, not linguistic syllable segmentation.

                Args:
                    heard: Recognized token or partial-word hypothesis.
                    expected: Full passage word currently being read.

                Returns:
                    Whether both normalized tokens are nonempty and the heard
                    token satisfies one of the fragment heuristics.

                Raises:
                    AttributeError: If a token is not string-like.
                """
                h = normalize_word_str(heard)
                e = normalize_word_str(expected)
                if not h or not e:
                    return False
                if e.startswith(h):
                    return True
                if len(h) >= 2 and h in e:
                    return True
                pref = e[:len(h)]
                if len(pref) >= 3 and levenshtein_distance(h, pref) <= 1:
                    return True
                return False

            def get_reread_probability(word: str) -> float:
                """Choose the probability of reviewing an eligible mistake.

                Args:
                    word: Passage word used for length and syllable heuristics.

                Returns:
                    1.0 when ``force_reread`` is enabled; otherwise 0.20 for
                    short/monosyllabic words, 0.55 for intermediate words, or
                    0.85 for longer words. Easier words are reviewed less often
                    to preserve reading momentum.

                Raises:
                    AttributeError: If ``word`` is not string-like and forced
                        rereading is disabled.
                """
                if force_reread:
                    return 1.0
                clean = word.lower().translate(str.maketrans('', '', string.punctuation)).strip()
                length = len(clean)
                syllables = count_syllables(clean)
                if length <= 3 or syllables <= 1:
                    return 0.20
                elif length <= 5 or syllables == 2:
                    return 0.55
                else:
                    return 0.85

            # --- Sentence-level reading state machine ---

            if gigi.face:
                gigi.face.guidance = None

            current_sentence_idx = 0
            while current_sentence_idx < len(sentences):
                active_sentence = sentences[current_sentence_idx]
                log_reading_event(f"--- Starting sentence {current_sentence_idx + 1}/{len(sentences)} ---")
                log_reading_event(f"Active sentence: '{active_sentence}'")
                preview_sentence = sentences[current_sentence_idx + 1] if current_sentence_idx + 1 < len(sentences) else ""

                active_words = active_sentence.split()
                preview_words = preview_sentence.split()

                # Only active words participate in verification. The newline
                # and preview words are display-only and remain unread.
                display_words = active_words + ["\n"] + preview_words if preview_words else active_words
                active_states = ['unread'] * len(active_words)
                display_states = active_states + ['unread'] + ['unread'] * len(preview_words) if preview_words else active_states

                passage_words = active_words
                word_states = active_states
                current_word_idx = 0
                sentence_corrections_count = 0
                consecutive_silence_count = 0
                no_more_corrections_for_sentence = False

                while current_word_idx < len(active_words):
                    sentence_mistakes = []
                    listen_start_word_idx = current_word_idx
                    listen_start_word_states = list(word_states)

                    # Restrict Vosk to the active sentence, including original
                    # and normalized spellings for punctuation/number variants.
                    gigi.hearing.pronunciation_mode = True
                    gigi.hearing.pronunciation_engine = 'vosk'
                    grammar_words = []
                    for w in active_words:
                        grammar_words.append(w)
                        norm = normalize_word_str(w)
                        if norm != w:
                            grammar_words.append(norm)
                    gigi.hearing.pronunciation_grammar = grammar_words

                    if show_karaoke and gigi.face:
                        local_display_states = word_states + ['unread'] + ['unread'] * len(preview_words) if preview_words else word_states
                        gigi.face.update_reading_fluency(
                            active=True,
                            passage_words=display_words,
                            current_word_idx=current_word_idx,
                            word_states=local_display_states,
                            last_wrong_heard=None,
                        )

                    # --- Streaming ASR alignment and karaoke progress ---

                    def check_fluency(text: str) -> bool:
                        """Align an ASR hypothesis and update active reading state.

                        Each callback reconstructs alignment from the
                        start-of-turn word index and state snapshot. A four-word
                        lookahead tolerates omissions; common function words,
                        previously mastered words, and the initial sentence word
                        have special auto-pass rules. Unfinished fragments may
                        hold progress instead of producing an immediate error.

                        Mistakes and word-bank changes are recorded during
                        alignment. A match-count heuristic suppresses UI updates
                        and stop requests for apparently off-topic hypotheses;
                        it does not roll back those alignment side effects.

                        Args:
                            text: Current text hypothesis supplied by
                                ``listen_fluid``; special bracketed ASR tokens
                                are removed before tokenization.

                        Returns:
                            True only when an on-topic hypothesis reaches the
                            end of the active sentence. False requests continued
                            listening, including empty and off-topic hypotheses.

                        Raises:
                            TypeError: If ``text`` is not valid regex input.
                            Exception: Renderer or framework errors propagate to
                                the listening/session error handlers.
                        """
                        nonlocal current_word_idx, word_states, sentence_mistakes
                        log_reading_event(f"[Fluid ASR Callback] Heard text snippet: '{text}'")
                        cleaned_text = re.sub(r'\[.*?\]|<.*?>', ' ', text)
                        words_heard = [w.lower().replace("’", "'").translate(str.maketrans('', '', string.punctuation)) for w in cleaned_text.split()]
                        words_heard = [w for w in words_heard if w and w not in ("[unk]", "unk")]
                        if not words_heard:
                            return False

                        # A revised hypothesis replaces this turn's tentative
                        # alignment rather than starting at its previous end.
                        local_word_states = list(listen_start_word_states)
                        local_sentence_mistakes = []
                        p_idx = listen_start_word_idx

                        matched_count = 0
                        unmatched_count = 0
                        last_wrong = None

                        AUTO_PASS_WORDS = {
                            "a", "an", "the", "and", "in", "on", "at", "to", "of", "for", "by",
                            "is", "it", "its", "it's", "as", "or", "if", "up", "so", "but", "with"
                        }

                        h_idx = 0
                        while h_idx < len(words_heard):
                            h_word = words_heard[h_idx]
                            if h_word in fillers:
                                h_idx += 1
                                continue

                            # Search forward rather than requiring strict
                            # one-to-one correspondence between ASR and passage.
                            window_size = 4
                            window = passage_words[p_idx:p_idx + window_size]
                            found_match = False
                            for offset, exp_word in enumerate(window):
                                expected_clean = exp_word.lower().replace("’", "'").translate(str.maketrans('', '', string.punctuation))
                                if is_match(h_word, expected_clean):
                                    for j in range(p_idx, p_idx + offset):
                                        expected_skip = passage_words[j].lower().replace("’", "'").translate(str.maketrans('', '', string.punctuation))
                                        if (p_idx == 0 and j == 0) or expected_skip in AUTO_PASS_WORDS or word_bank.get(expected_skip) == "correct":
                                            local_word_states[j] = 'correct'
                                            word_bank[expected_skip] = "correct"
                                            save_word_bank()
                                        else:
                                            local_word_states[j] = 'wrong'
                                            local_sentence_mistakes.append({
                                                "expected": passage_words[j],
                                                "heard": "[skipped]",
                                                "index": j,
                                            })
                                            word_bank[expected_skip] = "incorrect"
                                            save_word_bank()
                                            unmatched_count += 1

                                    local_word_states[p_idx + offset] = 'correct'
                                    word_bank[expected_clean] = "correct"
                                    save_word_bank()
                                    p_idx = p_idx + offset + 1
                                    matched_count += 1
                                    found_match = True
                                    break

                            if found_match:
                                h_idx += 1
                            else:
                                if p_idx < len(passage_words):
                                    expected_clean = passage_words[p_idx].lower().replace("’", "'").translate(str.maketrans('', '', string.punctuation))

                                    # Retain the explicit second-word startup
                                    # accommodation alongside lookahead matching.
                                    if p_idx == 0 and len(passage_words) > 1 and is_match(h_word, passage_words[1].lower().replace("’", "'").translate(str.maketrans('', '', string.punctuation))):
                                        local_word_states[0] = 'correct'
                                        word_bank[expected_clean] = "correct"
                                        save_word_bank()
                                        local_word_states[1] = 'correct'
                                        p_clean_1 = passage_words[1].lower().replace("’", "'").translate(str.maketrans('', '', string.punctuation))
                                        word_bank[p_clean_1] = "correct"
                                        save_word_bank()
                                        p_idx = 2
                                        matched_count += 1
                                        h_idx += 1
                                        continue

                                    # A fragment followed by a complete word
                                    # consumes both heard tokens as one word.
                                    # A trailing fragment holds the highlight.
                                    if is_prefix_or_syllable(h_word, expected_clean):
                                        if h_idx + 1 < len(words_heard) and is_match(words_heard[h_idx + 1], expected_clean):
                                            local_word_states[p_idx] = 'correct'
                                            word_bank[expected_clean] = "correct"
                                            save_word_bank()
                                            p_idx += 1
                                            matched_count += 1
                                            h_idx += 2
                                            continue
                                        elif h_idx == len(words_heard) - 1:
                                            log_reading_event(f"[Fluid ASR] In-progress syllable sounding out detected: '{h_word}' for expected '{expected_clean}'")
                                            h_idx += 1
                                            continue

                                    if expected_clean in AUTO_PASS_WORDS or word_bank.get(expected_clean) == "correct":
                                        # If speech belongs to a later word,
                                        # advance past the auto-pass token but
                                        # preserve the heard token for rematching.
                                        matches_subsequent = False
                                        for sub_word in window[1:]:
                                            sub_clean = sub_word.lower().replace("’", "'").translate(str.maketrans('', '', string.punctuation))
                                            if is_match(h_word, sub_clean):
                                                matches_subsequent = True
                                                break

                                        if matches_subsequent:
                                            local_word_states[p_idx] = 'correct'
                                            p_idx += 1
                                            continue
                                        else:
                                            local_word_states[p_idx] = 'correct'
                                            p_idx += 1
                                            h_idx += 1
                                            continue
                                    else:
                                        local_word_states[p_idx] = 'wrong'
                                        local_sentence_mistakes.append({
                                            "expected": passage_words[p_idx],
                                            "heard": h_word,
                                            "index": p_idx,
                                        })
                                        last_wrong = {"heard": h_word, "expected": passage_words[p_idx]}
                                        word_bank[expected_clean] = "incorrect"
                                        save_word_bank()
                                        p_idx += 1
                                        unmatched_count += 1
                                else:
                                    # Extra speech after the sentence contributes
                                    # to the off-topic heuristic, not word states.
                                    unmatched_count += 1
                                h_idx += 1

                        word_states = local_word_states
                        sentence_mistakes = local_sentence_mistakes
                        current_word_idx = p_idx

                        is_talking = (matched_count == 0) or (unmatched_count >= 3 and matched_count < unmatched_count)

                        log_reading_event(f"[Fluid Match Result] matched={matched_count}, unmatched={unmatched_count}, is_talking_offtopic={is_talking}")
                        log_reading_event(f"[Fluid Match Result] Word states: {word_states}")
                        if sentence_mistakes:
                            log_reading_event(f"[Fluid Match Result] Mistakes tracked: {sentence_mistakes}")

                        if not is_talking:
                            if show_karaoke and gigi.face:
                                local_display_states = word_states + ['unread'] + ['unread'] * len(preview_words) if preview_words else word_states
                                highlight_idx = p_idx if p_idx < len(passage_words) else None
                                gigi.face.update_reading_fluency(
                                    active=True,
                                    passage_words=display_words,
                                    current_word_idx=highlight_idx,
                                    word_states=local_display_states,
                                    last_wrong_heard=None,
                                )
                            # Errors are reviewed after the turn; do not stop
                            # continuous reading at the first mismatched word.
                            should_stop = (p_idx >= len(passage_words))
                            log_reading_event(f"[Fluid Match Result] Sentence completed? {should_stop} (p_idx={p_idx}/{len(passage_words)})")
                            return should_stop
                        return False

                    t_listen_start = time.time()
                    log_reading_event(f"[Listening Turn START] Starting at word index {current_word_idx} ('{active_words[current_word_idx]}')")
                    if gigi.face:
                        gigi.face.set_reading_status("listening")

                    gigi.listen_fluid(
                        timeout=30,
                        n_transcripts=1,
                        check_callback=check_fluency,
                        run_speaker_recognition=False,
                        show_camera_feed=False,
                        silence_duration=5.0,
                    )

                    t_listen_end = time.time()
                    listen_duration = t_listen_end - t_listen_start
                    if gigi.face:
                        gigi.face.set_reading_status("idle")

                    words_read_this_turn = current_word_idx - listen_start_word_idx
                    log_reading_event(f"[Listening Turn FINISHED] duration={listen_duration:.3f}s | words_read_this_turn={words_read_this_turn} | mistakes={sentence_mistakes}")

                    # --- Silence handling and correction budget ---

                    # "Pure silence" here means no alignment progress and no
                    # tracked mistakes; it is not a separate acoustic classifier.
                    if words_read_this_turn == 0 and len(sentence_mistakes) == 0:
                        consecutive_silence_count += 1
                        log_reading_event(f"[Silence Manager] Pure silence detected. consecutive_silence_count={consecutive_silence_count}")
                        if consecutive_silence_count == 1:
                            coax_prompts = [
                                "Take your time! You can keep reading the words on the screen.",
                                "You're doing great! Try reading the next word out loud whenever you're ready.",
                                "Whenever you're ready, keep reading the sentence out loud!"
                            ]
                            coax_text = random.choice(coax_prompts)
                            log_reading_event(f"[Silence Manager] 1st silence. Coaxing user: '{coax_text}'")
                            speak_and_log(coax_text, sequence='smile')
                            continue
                        else:
                            advance_text = "OK, let's continue to the next sentence."
                            log_reading_event(f"[Silence Manager] 2nd consecutive silence. Advancing to next sentence: '{advance_text}'")
                            speak_and_log(advance_text, sequence='smile')
                            consecutive_silence_count = 0
                            current_sentence_idx += 1
                            break
                    else:
                        if words_read_this_turn > 0:
                            consecutive_silence_count = 0

                    if sentence_mistakes:
                        if no_more_corrections_for_sentence:
                            log_reading_event("[Reading Fluency] Ignoring mistakes on final fluency run for this sentence. Advancing past sentence.")
                            current_word_idx = len(active_words)
                            sentence_mistakes = []
                            continue

                        # Count mistake-bearing turns before applying the
                        # probability gate; a skipped review uses this budget.
                        sentence_corrections_count += 1
                        log_reading_event(f"[Reading Fluency] Sentence corrections count incremented to {sentence_corrections_count} (max 2 allowed)")
                        if sentence_corrections_count > 2:
                            log_reading_event(f"[Reading Fluency] Maximum 2 corrections reached for this sentence. Auto-passing remaining words and advancing.")
                            word_states = ['correct'] * len(active_words)
                            current_word_idx = len(active_words)
                            sentence_mistakes = []
                            break

                        first_mistake = sentence_mistakes[0]
                        selected_word = first_mistake["expected"]
                        selected_idx = first_mistake["index"]
                        expected_clean = selected_word.lower().replace("’", "'").translate(str.maketrans('', '', string.punctuation))

                        reread_prob = get_reread_probability(selected_word)
                        if random.random() >= reread_prob:
                            log_reading_event(f"[Fluency Decision] Skipping re-read for '{selected_word}' (len={len(expected_clean)}, syllables={count_syllables(expected_clean)}, prob={reread_prob:.2f}). Auto-passing to maintain fluency.")
                            word_states[selected_idx] = 'correct'
                            current_word_idx = selected_idx + 1
                            sentence_mistakes = []
                            continue

                        # --- Targeted pronunciation review ---

                        log_reading_event(f"[Word Correct] Immediate correction triggered for: '{selected_word}' at index {selected_idx}")
                        reading_mistakes.append({
                            "sentence": active_sentence,
                            "expected": selected_word,
                            "heard": first_mistake["heard"],
                        })
                        gigi.log_variable("reading_mistakes", reading_mistakes)

                        temp_states = list(word_states)
                        temp_states[selected_idx] = 'wrong'
                        temp_display_states = temp_states + ['unread'] + ['unread'] * len(preview_words) if preview_words else temp_states

                        if show_karaoke and gigi.face:
                            gigi.face.update_reading_fluency(
                                active=True,
                                passage_words=display_words,
                                current_word_idx=selected_idx,
                                word_states=temp_display_states,
                                last_wrong_heard=None,
                            )

                        gigi.hearing.pronunciation_mode = True
                        gigi.hearing.pronunciation_engine = 'vosk'
                        gigi.hearing.pronunciation_grammar = [selected_word, normalize_word_str(selected_word)]

                        review_prompts = [
                            "Can you try saying the highlighted word one more time?",
                            "Let's try that highlighted word again! Can you read it for me?",
                            "How do we say this highlighted word? Can you read it again?",
                            "I want to make sure I heard you correctly. Could you say that word again?",
                            "Let's practice this highlighted one. Can you say it one more time?",
                            "How does the highlighted word sound? Can you read it again?",
                            "Let's take another look at the highlighted word. Can you say it?",
                            "Can you give the highlighted word another try?",
                            "I missed the highlighted word. Could you read it again?",
                            "Let's try to fix the highlighted word. Can you say it one more time?",
                            "Could you say the highlighted word again for me?",
                            "Let's give the highlighted word another go. Can you read it?",
                            "Let's try pronouncing the highlighted word again. What does it say?",
                            "Can we try the highlighted word one more time? Say it.",
                            "I'd love to hear you say the highlighted word again. Can you try?",
                            "Let's double-check the highlighted word. Can you read it one more time?",
                            "Let's practice saying the highlighted word. Can you try it?",
                            "Can you try reading the highlighted word again for me?",
                            "Let's give the highlighted word another shot. Can you say it?",
                            "Could you try to read the highlighted word one more time?"
                        ]
                        if word_bank.get(expected_clean) == "incorrect":
                            reinforcement_prompts = [
                                "I know this highlighted word can be tricky, but you are doing great! Let's try saying it one more time.",
                                "You have practiced this highlighted word before, and you are getting so close! Let's try it again.",
                                "This is one of our special challenge words. I believe in you! Can you read it for me?",
                                "Don't worry, we can do hard things! Let's try pronouncing the highlighted word together one more time."
                            ]
                            prompt = random.choice(reinforcement_prompts)
                            log_reading_event(f"[Pronunciation Review] Word '{expected_clean}' already marked incorrect in word bank. Selecting positive reinforcement prompt: '{prompt}'")
                        else:
                            prompt = random.choice(review_prompts)
                            log_reading_event(f"[Pronunciation Review] Selecting review prompt: '{prompt}'")

                        speak_and_log(prompt, movement='open_close_arms')

                        success = False
                        if gigi.hearing:
                            gigi.hearing.texts = []
                            # Single-word turns need a shorter endpoint delay
                            # than continuous sentence reading.
                            old_silence = gigi.hearing.silence_duration
                            gigi.hearing.silence_duration = 0.5
                            log_reading_event("Pronunciation check: temporarily reduced silence_duration to 0.5s")

                            t_pron_start = time.time()
                            if gigi.face:
                                gigi.face.set_reading_status("listening")

                            gigi.listen_backchannel(timeout=8, show_camera_feed=False)

                            t_pron_end = time.time()
                            pron_duration = t_pron_end - t_pron_start
                            if gigi.face:
                                gigi.face.set_reading_status("idle")

                            gigi.hearing.silence_duration = old_silence
                            log_reading_event(f"Pronunciation check listening completed in {pron_duration:.3f}s. Restored original silence_duration.")

                            corrected_text = " ".join(gigi.hearing.texts).strip()
                            log_reading_event(f"[Pronunciation ASR] Heard text: '{corrected_text}'")
                            corrected_words = [w.lower().replace("’", "'").translate(str.maketrans('', '', string.punctuation)) for w in corrected_text.split()]
                            corrected_words = [w for w in corrected_words if w]

                            expected_clean = selected_word.lower().replace("’", "'").translate(str.maketrans('', '', string.punctuation))
                            for cw in corrected_words:
                                match_check = is_match(cw, expected_clean)
                                log_reading_event(f"[Pronunciation Check] Comparing word '{cw}' against expected '{expected_clean}': match={match_check}")
                                if match_check:
                                    success = True
                                    break

                            # Optional acoustic scoring supplements lexical ASR:
                            # either a text match or GOP >= 50 establishes success.
                            # Audio format and inference device are owned by the
                            # hearing/GOP backend, not changed by this activity.
                            raw_audio = gigi.hearing.get_full_audio()
                            if raw_audio is not None and getattr(gigi.hearing, 'citrinet_gop', None) is not None:
                                gop_score = gigi.hearing.citrinet_gop.calculate_gop(raw_audio, expected_clean, transcription=corrected_text)
                                log_reading_event(f"[Citrinet GOP] Calculated score: {gop_score:.2f} for word '{expected_clean}' (Success threshold >= 50.0)")
                                if gop_score >= 50.0:
                                    success = True

                        log_reading_event(f"[Pronunciation Outcome] Correction succeeded? {success}")
                        # Green means the word is resolved for this reading
                        # pass, even when the robot must model it for the learner.
                        word_states[selected_idx] = 'correct'

                        if success:
                            log_reading_event(f"[Pronunciation Outcome] Updating word bank mapping '{expected_clean}' -> 'correct'")
                            word_bank[expected_clean] = "correct"
                            save_word_bank()

                            affirmations = [
                                "You got it! Great job!",
                                "Perfect! You solved it!",
                                "Awesome job! That is correct!",
                                "Yes, that's it! Wonderful!"
                            ]
                            affirmation = random.choice(affirmations)

                            if all(st == 'correct' for st in word_states):
                                log_reading_event("[Pronunciation Outcome] All words in sentence are green! Advancing past sentence.")
                                current_word_idx = len(active_words)
                                speak_and_log(f"{affirmation} You finished the sentence! Great job!", sequence='smile')
                                time.sleep(0.5)
                            else:
                                current_word_idx = selected_idx + 1
                                log_reading_event(f"[Pronunciation Outcome] Continuing sentence from word index {current_word_idx} ('{active_words[current_word_idx] if current_word_idx < len(active_words) else ''}')")
                                speak_and_log(f"{affirmation} Let's keep reading the rest of the sentence!", sequence='smile')
                                time.sleep(0.5)
                        else:
                            log_reading_event(f"[Pronunciation Outcome] Correction failed. Modeling word '{selected_word}'.")
                            if word_bank.get(expected_clean) != "correct":
                                word_bank[expected_clean] = "incorrect"
                                save_word_bank()

                            if all(st == 'correct' for st in word_states):
                                log_reading_event("[Pronunciation Outcome] Sentence complete after modeling. Advancing.")
                                current_word_idx = len(active_words)
                                speak_and_log(f"The word is {selected_word}. Awesome, let's keep going!", sequence='smile')
                                time.sleep(0.5)
                            else:
                                current_word_idx = selected_idx + 1
                                speak_and_log(f"The word is {selected_word}. Let's keep reading the rest of the sentence!", sequence='smile')
                                time.sleep(0.5)

                        gigi.hearing.pronunciation_mode = False
                        gigi.hearing.pronunciation_engine = 'vosk'
                    else:
                        if current_word_idx < len(active_words) and not all(s == 'correct' for s in word_states):
                            log_reading_event(f"[Sentence Loop] Partial reading detected ({current_word_idx}/{len(active_words)} words). Prompting to continue.")
                            speak_and_log("You're doing great! Let's keep reading the rest of the sentence.", sequence='smile')
                            time.sleep(0.5)
                            continue
                        else:
                            log_reading_event("[Sentence Loop] Finished reading sentence with all words matched.")
                            current_word_idx = len(active_words)

                # --- Sentence transition and immediate preview ---

                # Final display resolution does not imply that every word was
                # independently verified or mastered in the persistent word bank.
                for j in range(len(word_states)):
                    word_states[j] = 'correct'

                if show_karaoke and gigi.face:
                    local_display_states = word_states + ['unread'] + ['unread'] * len(preview_words) if preview_words else word_states
                    gigi.face.update_reading_fluency(
                        active=True,
                        passage_words=display_words,
                        current_word_idx=None,
                        word_states=local_display_states,
                        last_wrong_heard=None,
                    )

                current_sentence_idx += 1

                if current_sentence_idx < len(sentences):
                    next_sentence_text = sentences[current_sentence_idx]
                    next_active_words = [w for w in next_sentence_text.split() if w]
                    next_preview_words = [w for w in sentences[current_sentence_idx + 1].split() if w] if current_sentence_idx + 1 < len(sentences) else []
                    next_display_words = next_active_words + ["\n"] + next_preview_words if next_preview_words else next_active_words
                    next_display_states = ['unread'] * len(next_active_words) + ['unread'] + ['unread'] * len(next_preview_words) if next_preview_words else ['unread'] * len(next_active_words)

                    if show_karaoke and gigi.face:
                        gigi.face.update_reading_fluency(
                            active=True,
                            passage_words=next_display_words,
                            current_word_idx=0,
                            word_states=next_display_states,
                            last_wrong_heard=None,
                        )

                    speak_and_log("Great!", sequence='smile')
                    time.sleep(0.5)

            if show_karaoke and gigi.face:
                gigi.face.update_reading_fluency(active=False)
                theme_img = f"{selected_option}2"
                if theme_img in gigi.face.guidance_images:
                    gigi.face.guidance = theme_img
                else:
                    gigi.face.guidance = None

            gigi.hearing.pronunciation_mode = False
            gigi.hearing.pronunciation_engine = 'vosk'
        else:
            # Retain a short visual demonstration path when no microphone/ASR
            # subsystem is enabled; no reading verification occurs in this path.
            print("Hearing module is not enabled. Simulating reading time...")
            if show_karaoke and gigi.face:
                theme_img = f"{selected_option}2"
                if theme_img in gigi.face.guidance_images:
                    gigi.face.guidance = theme_img
            time.sleep(5)

        # --- Comprehension Q&A and response logging ---

        # This stage captures answers for later review. Encouraging feedback is
        # deliberately not a semantic correctness grade or a comprehension score.
        if run_comprehension:
            log_reading_event("Initiating comprehension check...")
            speak_and_log('Great job reading the story! Now, let us answer some questions.')

            discussion_responses: list[dict[str, str | None]] = []
            if os.path.exists(questions_file):
                with open(questions_file, 'r', encoding='utf-8') as f:
                    questions = [line.strip() for line in f.readlines() if line.strip()]
            else:
                questions = ["Did you enjoy reading the story?"]

            positive_feedbacks = [
                "I see! Great.",
                "Got it! Awesome.",
                "Perfect, thank you for sharing!",
                "Alright, good job!",
                "Excellent response!",
                "Thanks! That makes sense."
            ]

            for q in questions:
                log_reading_event(f"Gigi asks question: '{q}'")
                speak_and_log(q)

                if gigi.hearing:
                    log_reading_event("Listening for answer...")
                    if gigi.face:
                        gigi.face.set_reading_status("listening")

                    t_ans_start = time.time()
                    gigi.hearing.texts = []
                    gigi.listen_backchannel(timeout=10, show_camera_feed=False)
                    t_ans_end = time.time()
                    ans_duration = t_ans_end - t_ans_start

                    if gigi.face:
                        gigi.face.set_reading_status("idle")

                    answer = " ".join(gigi.hearing.texts).strip()
                    log_reading_event(f"Student answered in {ans_duration:.3f}s: '{answer}'")
                    discussion_responses.append({"question": q, "answer": answer})
                    gigi.log_variable("discussion", discussion_responses)

                    feedback = random.choice(positive_feedbacks)
                    speak_and_log(feedback, sequence='smile')
                else:
                    # None distinguishes unavailable hearing from an empty
                    # recognized response when hearing is enabled.
                    discussion_responses.append({"question": q, "answer": None})
                    gigi.log_variable("discussion", discussion_responses)
                    time.sleep(3)

            log_reading_event("Concluding session. Gigi waves goodbye.")
            speak_and_log('We are all done for today. You did wonderful with the reading and questions! Goodbye for now!', movement='wave_hello')

        # --- Normal completion and protected-session cleanup ---

        if gigi.movement:
            gigi.movement.home_position()
            log_reading_event("Returned robot movement to home position.")

    except Exception as e:
        import traceback
        traceback.print_exc()
        print(f"[Reading Fluency] Error: {e}")
    finally:
        # Restore tracking eligibility, remove theme guidance, and delegate
        # thread/resource shutdown to the shared tracker and robot owners.
        gigi.disable_face_tracking = False
        if gigi.face:
            gigi.face.guidance = None
        tracker.stop()
        gigi.stop_character()
        print("Reading Fluency Demo finished.")


# --- Compatibility and script entry points ---

def readingFluencyDemo() -> None:
    """Launch reading fluency using its default activity options.

    This legacy camel-case entry point is retained for framework call sites.

    Args:
        None.

    Returns:
        None.

    Raises:
        Exception: Setup or cleanup failures may propagate from
            ``play_reading_fluency``.

    Example:
        >>> # Requires the configured Gigi runtime.
        >>> # readingFluencyDemo()
    """
    play_reading_fluency()


if __name__ == "__main__":
    play_reading_fluency()
