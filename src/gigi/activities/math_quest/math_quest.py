"""Multiplication tutoring activity for the Gigi robot framework.

Math Quest presents five multiplication questions as a treasure hunt. Learners
choose a difficulty, receive counting hints after an incorrect answer, and earn
a key for either a correct answer or completing both attempts. Difficulty
controls the available multiplication tables; tutoring adapts encouragement and
hints to each answer rather than changing difficulty automatically.

``MathQuestActivity`` adapts the game to ``BaseActivity``. The standalone
``play_math_quest`` entry point accepts an existing robot through
``gigi_instance`` or constructs a ``GigiRobot`` configured for Math Quest.

Robot integration:
    Speech and optional gestures are dispatched through ``run_character``.
    Hearing uses the robot's backchannel listener; when hearing is unavailable,
    input falls back to the terminal. Optional vision supports face-directed
    gaze. Optional face rendering displays expressions and treasure assets.
    Capability-based ``HAS_FACE`` guards keep this activity safe when the face
    component is absent (BUG-261009-04); no display dependency is imported here.

Dependencies:
    Requires Python 3.10+, the Gigi robot framework, and its configured speech,
    movement, vision, and rendering backends when enabled. Images are resolved
    beneath the configured assets directory's ``MathQuest`` subdirectory.
    ``IS_ROBOT`` remains imported from the central configuration; hardware
    detection and backend selection are delegated to the robot framework.

Lifecycle:
    Gameplay is synchronous and blocks until the learner declines another
    round or an exception interrupts play. Nested ``finally`` blocks attempt
    to stop vision, stop the character, and release movement hardware even if
    an earlier cleanup action fails. This cleanup also applies to an injected
    robot; callers should not expect that robot to remain active afterward.

Example:
    Run this module directly to construct a robot and start the game, or use
    ``MathQuestActivity(robot=robot).start()`` within the activity framework.
"""

import os
import sys
import time
import re
import random

from gigi.core.robot import GigiRobot as Character
from gigi.core.config import IS_ROBOT, ASSETS_DIR as BASE_ASSETS_DIR
from gigi.activities.base import BaseActivity


# --- Asset paths and spoken-number vocabulary ---

MATHQUEST_ASSETS_DIR = BASE_ASSETS_DIR / "MathQuest"
LOCKED_CHEST = str(MATHQUEST_ASSETS_DIR / "locked_chest.png")
OPEN_CHEST = str(MATHQUEST_ASSETS_DIR / "open_chest.png")
KEY_EARNED = str(MATHQUEST_ASSETS_DIR / "key_earned.png")

ONES: dict[str, int] = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9
}
TEENS: dict[str, int] = {
    "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19
}
TENS: dict[str, int] = {
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
    "seventy": 70, "eighty": 80, "ninety": 90
}


# --- Response parsing ---

def parse_spoken_number(text: str | None) -> int | None:
    """Extract a nonnegative integer from a typed or transcribed response.

    Digit sequences take precedence over number words. Otherwise, the first
    contiguous run of supported number words is accumulated, allowing filler
    text before the run. Punctuation, including hyphens, separates words.

    This is a small vocabulary parser for multiplication answers, not a
    general numeric parser: signs, decimals, and scales above hundreds are not
    interpreted. The word ``and`` is ignored within the selected run.

    Args:
        text: Response text, or ``None`` when no response is available.

    Returns:
        The parsed integer, or ``None`` for empty input or no recognized
        number-word run. A run containing only ``and`` evaluates to zero.

    Raises:
        TypeError: If a nonempty input is not a string.
        ValueError: If a matched digit sequence cannot be converted to an
            integer, including interpreter limits on very long integers.

    Examples:
        >>> parse_spoken_number("I think twenty-four")
        24
        >>> parse_spoken_number("one hundred and twenty")
        120
        >>> parse_spoken_number("The answer is 30")
        30
    """
    if not text:
        return None

    # Prefer explicit digits, retaining the existing first-match behavior.
    digits = re.findall(r'\d+', text)
    if digits:
        return int(digits[0])

    text_lower = text.lower().strip()
    text_clean = re.sub(r'[^\w\s]', ' ', text_lower)
    words = text_clean.split()

    all_number_words = set(
        list(ONES.keys()) + list(TEENS.keys()) + list(TENS.keys())
        + ["hundred", "and"]
    )

    # Skip leading conversational words, then stop at the first nonnumeric
    # word after a run starts so unrelated later numbers are not added.
    accumulated_words = []
    for w in words:
        if w in all_number_words:
            accumulated_words.append(w)
        else:
            if accumulated_words:
                break

    if not accumulated_words:
        return None

    i = 0
    val = 0
    while i < len(accumulated_words):
        w = accumulated_words[i]
        if w == "and":
            i += 1
            continue

        if w in ONES:
            # Consume "one hundred" as a pair before adding any remainder.
            if (
                i + 1 < len(accumulated_words)
                and accumulated_words[i + 1] == "hundred"
            ):
                val += ONES[w] * 100
                i += 2
            else:
                val += ONES[w]
                i += 1
        elif w in TEENS:
            val += TEENS[w]
            i += 1
        elif w in TENS:
            val += TENS[w]
            i += 1
        elif w == "hundred":
            # Preserve support for a standalone "hundred" and the existing
            # scaling behavior when it follows other accumulated words.
            val = max(100, val * 100)
            i += 1
        else:
            i += 1

    return val


def parse_difficulty(text: str | None) -> str:
    """Map a learner's response to a supported difficulty.

    Args:
        text: Typed or transcribed level selection, or ``None``.

    Returns:
        ``"hard"`` if the response contains "hard"; otherwise ``"medium"``
        if it contains "medium" or "explorer"; otherwise ``"easy"``.
        Matching is case-insensitive and substring-based.

    Raises:
        AttributeError: If a nonempty input does not support string methods.

    Examples:
        >>> parse_difficulty("Explorer please")
        'medium'
        >>> parse_difficulty(None)
        'easy'
    """
    if not text:
        return "easy"
    text_lower = text.lower().strip()
    if "hard" in text_lower:
        return "hard"
    elif "medium" in text_lower or "explorer" in text_lower:
        return "medium"
    return "easy"


def parse_play_again(text: str | None) -> bool:
    """Check for an affirmative replay keyword.

    Args:
        text: Typed or transcribed replay response, or ``None``.

    Returns:
        Whether any whole-word token is a supported affirmative keyword.
        Empty input returns ``False``. This keyword matcher does not interpret
        negation, so a response containing "again" also counts as affirmative.

    Raises:
        AttributeError: If a nonempty input does not support string methods.

    Examples:
        >>> parse_play_again("Yes, please!")
        True
        >>> parse_play_again("No thanks")
        False
    """
    if not text:
        return False
    text_lower = text.lower().strip()
    yes_words = ["yes", "yeah", "yep", "sure", "play", "again", "okay", "ok", "y"]
    words = re.findall(r'\b\w+\b', text_lower)
    return any(word in yes_words for word in words)


# --- Question generation and tutoring hints ---

def get_counting_hint(f1: int, f2: int) -> str:
    """Build a skip-counting sequence that stops before the answer.

    Args:
        f1: Multiplication-table factor used as the counting increment.
        f2: Target multiplier, normally between one and ten.

    Returns:
        Comma-separated multiples from ``f1`` through ``f1 * (f2 - 1)``.
        Returns an empty string when ``f2 <= 1``.

    Raises:
        TypeError: If ``f2`` cannot be used as an integer range bound or the
            factors do not support multiplication.

    Examples:
        >>> get_counting_hint(3, 4)
        '3, 6, 9'
    """
    sequence = [str(f1 * i) for i in range(1, f2)]
    return ", ".join(sequence)


def generate_questions(difficulty: str, count: int = 5) -> list[tuple[int, int]]:
    """Generate multiplication questions from the selected table group.

    Easy uses tables 1, 2, 3, 5, and 10; medium uses 4, 6, 7, and 8;
    all other difficulty values use 9, 11, and 12. Second factors range
    inclusively from one through ten.

    Args:
        difficulty: Difficulty identifier, normally ``"easy"``, ``"medium"``,
            or ``"hard"``.
        count: Requested number of questions. Nonpositive integers produce
            an empty list.

    Returns:
        A list of ordered factor pairs. Generation first tries to avoid
        duplicates, then allows duplicates after 100 sampling attempts to
        ensure requests larger than the available unique pool can complete.

    Raises:
        TypeError: If ``count`` cannot be compared with integers.

    Examples:
        >>> len(generate_questions("easy", count=5))
        5
        >>> generate_questions("medium", count=0)
        []
    """
    if difficulty == "easy":
        tables = [1, 2, 3, 5, 10]
    elif difficulty == "medium":
        tables = [4, 6, 7, 8]
    else:
        tables = [9, 11, 12]

    questions = []
    attempts = 0
    # Bound rejection sampling: repeatedly drawing duplicates must not stall
    # gameplay, especially if count exceeds the finite set of unique pairs.
    while len(questions) < count and attempts < 100:
        attempts += 1
        f1 = random.choice(tables)
        f2 = random.randint(1, 10)
        q = (f1, f2)
        if q not in questions:
            questions.append(q)

    while len(questions) < count:
        f1 = random.choice(tables)
        f2 = random.randint(1, 10)
        questions.append((f1, f2))

    return questions


# --- Robot input and game lifecycle ---

def get_user_input(gigi: Character, timeout: float = 10) -> str:
    """Collect one response from hearing or the terminal.

    Args:
        gigi: Robot exposing the optional hearing component and
            ``listen_backchannel`` API.
        timeout: Listening duration in seconds, passed to the robot listener.
            Terminal input is blocking and does not enforce this timeout.

    Returns:
        Stripped response text. Terminal EOF or interruption returns
        ``"quit"``. This sentinel is returned unchanged; callers determine
        how it is interpreted.

    Raises:
        Exception: Hearing, listener, or terminal errors other than terminal
            ``KeyboardInterrupt`` and ``EOFError`` propagate to the caller.
    """
    if getattr(gigi, "hearing", None):
        # Discard previous transcripts so each prompt consumes a fresh response.
        gigi.hearing.texts = []
        print(f"[Math Quest] Listening for {timeout} seconds...")
        gigi.listen_backchannel(timeout=timeout)
        heard = " ".join(gigi.hearing.texts).strip()
        print(f"[Math Quest] Heard: '{heard}'")
        return heard
    else:
        print("\n[Math Quest] (Hearing disabled) Please type your response in the terminal:")
        try:
            res = input("> ").strip()
            return res
        except (KeyboardInterrupt, EOFError):
            return "quit"


def play_math_quest(gigi_instance: Character | None = None) -> None:
    """Run the complete treasure-hunt multiplication game.

    Each round offers five questions and up to two attempts per question.
    Correct answers earn a key immediately. An incorrect first attempt receives
    a skip-counting hint; the second attempt earns a key for effort even if
    incorrect. Consequently, a completed round always unlocks the chest.

    Optional vision provides gaze tracking, and optional face rendering shows
    the chest, keys, and smiles. All face calls, including display waits, are
    protected by the headless ``HAS_FACE`` capability guard.

    Args:
        gigi_instance: Existing robot to use, or ``None`` to construct a fuzzy
            character with wakeup enabled and the MathQuest configuration.
            Injected robots undergo the same shutdown and hardware release as
            robots constructed here.

    Returns:
        None.

    Raises:
        Exception: Robot construction errors and cleanup errors may propagate.
            Ordinary gameplay exceptions are logged before cleanup.
        KeyboardInterrupt: Interruptions outside terminal input propagate
            after cleanup has been attempted.

    Examples:
        >>> # With an initialized robot:
        >>> # play_math_quest(gigi_instance=robot)
    """
    print("====================================================")
    print("             GIGI Math Quest Game Demo              ")
    print("====================================================")

    if gigi_instance is not None:
        gigi = gigi_instance
    else:
        gigi = Character(character_name="fuzzy", wakeup=True, activity="MathQuest")

    try:
        # BUG-261009-04: an absent or disabled face must never trigger rendering
        # or GUI waits. Check the injected/configured robot, not the platform:
        # robot hardware and desktop simulations can both run without a face.
        HAS_FACE = bool(getattr(gigi, "face", None))

        time.sleep(2)

        if getattr(gigi, "vision", None):
            print("[Math Quest] Starting background vision system...")
            gigi.vision.run_vision()
            time.sleep(1.0)

        gigi.run_character(
            viseme_data={'text': "Hello adventurer! Welcome to Gigi's Math Quest!", 'file': None},
            movement_data='wave_hello'
        )

        # Text-only viseme requests let the robot's speech pipeline synthesize
        # audio and coordinate mouth animation when those backends are enabled.
        gigi.run_character(
            viseme_data={'text': "I found a mysterious locked treasure chest, but we need five golden keys to open it! We can earn them by solving multiplication questions together.", 'file': None}
        )

        print("[Math Quest] Displaying locked chest image.")
        if HAS_FACE:
            gigi.face.display_image_file(LOCKED_CHEST)
            gigi._cv_wait(3.0)
            gigi.face.display_image_file(None)  # Restore normal face rendering.

        # Round state: choose level -> answer five questions -> reveal treasure
        # -> request replay. Only an affirmative replay starts another round.
        playing = True
        while playing:
            gigi.run_character(
                viseme_data={'text': "What level would you like to play? Easy, Medium, or Hard?", 'file': None},
                movement_data='open_arms'
            )

            if getattr(gigi, "vision", None):
                gigi.lookat_something(what="face", timeout=1.5)

            level_resp = get_user_input(gigi, timeout=8)
            difficulty = parse_difficulty(level_resp)
            print(f"[Math Quest] Selected difficulty: {difficulty}")

            gigi.run_character(
                viseme_data={'text': f"Great choice! Let's search for our first golden key in {difficulty} level!", 'file': None}
            )

            questions = generate_questions(difficulty, count=5)
            keys_collected = 0

            for idx, (f1, f2) in enumerate(questions):
                correct_ans = f1 * f2
                print(f"[Math Quest] Q{idx+1}: {f1} * {f2} = {correct_ans}")

                gigi.run_character(
                    viseme_data={'text': f"Question {idx+1}. What is {f1} times {f2}?", 'file': None}
                )

                answered_correctly = False
                attempts = 0
                max_attempts = 2

                # The attempt bound guarantees progress even for silence or an
                # unparseable response. Each question awards exactly one key.
                while attempts < max_attempts and not answered_correctly:
                    attempts += 1

                    if getattr(gigi, "vision", None):
                        gigi.lookat_something(what="face", timeout=1.5)

                    response = get_user_input(gigi, timeout=10)
                    parsed_val = parse_spoken_number(response)
                    print(f"[Math Quest] Attempt {attempts}: Spoken '{response}' -> parsed '{parsed_val}'")

                    if parsed_val == correct_ans:
                        answered_correctly = True
                        keys_collected += 1

                        congrats = [
                            f"Awesome job! {f1} times {f2} is indeed {correct_ans}!",
                            f"Spot on! That's exactly {correct_ans}!",
                            f"You got it! You are so good at this!",
                            f"Fantastic! You've earned a golden key!"
                        ]
                        gigi.run_character(
                            viseme_data={'text': random.choice(congrats), 'file': None},
                            movement_data='clap'
                        )
                        if HAS_FACE:
                            gigi.face.run_sequence('smile')
                            gigi.face.display_image_file(KEY_EARNED)
                            gigi._cv_wait(2.5)
                            gigi.face.display_image_file(None)
                    else:
                        if attempts < max_attempts:
                            hint = get_counting_hint(f1, f2)
                            gigi.run_character(
                                viseme_data={'text': f"That was a super try! You are thinking so hard. Let's count by {f1}s: {hint}. What comes next? What is {f1} times {f2}?", 'file': None},
                                movement_data='open_arms'
                            )
                        else:
                            # Reward persistence while explicitly teaching the
                            # correct product; this is not a scored assessment.
                            keys_collected += 1
                            gigi.run_character(
                                viseme_data={'text': f"You worked so hard on that question! {f1} times {f2} is {correct_ans}. Since you tried your best, you absolutely deserve a key! Here is your golden key!", 'file': None},
                                movement_data='clap'
                            )
                            if HAS_FACE:
                                gigi.face.run_sequence('smile')
                                gigi.face.display_image_file(KEY_EARNED)
                                gigi._cv_wait(2.5)
                                gigi.face.display_image_file(None)

            print(f"[Math Quest] Quest complete. Keys collected: {keys_collected}")

            gigi.run_character(
                viseme_data={'text': "Hooray! We collected all five golden keys! Let's unlock the treasure chest!", 'file': None},
                movement_data='clap'
            )
            if HAS_FACE:
                gigi.face.run_sequence('smile')
                gigi.face.display_image_file(OPEN_CHEST)

            gigi.run_character(
                viseme_data={'text': "Wow, look at all the gold and gems! You solved all the math mysteries and unlocked the treasure! You are a multiplication master!", 'file': None}
            )
            if HAS_FACE:
                gigi._cv_wait(5.0)
                gigi.face.display_image_file(None)

            gigi.run_character(
                viseme_data={'text': "Would you like to play again and search for another treasure?", 'file': None}
            )

            play_again_resp = get_user_input(gigi, timeout=8)
            if not parse_play_again(play_again_resp):
                playing = False

        gigi.run_character(
            viseme_data={'text': "Thank you for playing Math Quest with me! See you next time, bye bye!", 'file': None},
            movement_data='wave_hello'
        )
        if getattr(gigi, "movement", None):
            gigi.movement.home_position()

    except Exception as e:
        print(f"[Math Quest] Error: {e}")
    finally:
        # Each nested finally preserves the next cleanup attempt if a preceding
        # subsystem fails to stop. Hardware release must not depend on vision
        # or character shutdown succeeding.
        try:
            if getattr(gigi, "vision", None):
                gigi.vision.stop_vision()
        finally:
            try:
                gigi.stop_character()
            finally:
                if hasattr(gigi, 'movement') and gigi.movement:
                    gigi.movement.release()
        print("[Math Quest] Game finished cleanly.")


# --- Activity framework adapter ---

class MathQuestActivity(BaseActivity):
    """Expose synchronous Math Quest gameplay through ``BaseActivity``.

    The base class manages activity state and the robot reference; this adapter
    delegates gameplay to ``play_math_quest``. ``stop`` updates base activity
    state and stops optional vision, but does not interrupt the synchronous
    question loop.

    Args:
        robot: Existing robot passed to the base activity, or ``None``.
    """

    def __init__(self, robot: Character | None = None) -> None:
        """Initialize the adapter with the framework's activity identifier.

        Args:
            robot: Robot instance to reuse, or ``None`` for the base class's
                default robot behavior.

        Returns:
            None.

        Raises:
            Exception: Initialization errors from ``BaseActivity`` propagate.
        """
        super().__init__(name="math_quest", robot=robot)

    def start(self) -> None:
        """Mark the activity started and run the game synchronously.

        Args:
            None.

        Returns:
            None.

        Raises:
            Exception: Errors from the base lifecycle method, robot
                construction, or game cleanup may propagate.
        """
        super().start()
        play_math_quest(self.robot)

    def stop(self) -> None:
        """Mark the activity stopped and stop its optional vision component.

        This hook does not cancel an in-progress input request or game loop.
        Full character shutdown and movement release remain the responsibility
        of ``play_math_quest`` and its cleanup blocks.

        Args:
            None.

        Returns:
            None.

        Raises:
            Exception: Base lifecycle or vision shutdown errors propagate.
        """
        super().stop()
        if self.robot and getattr(self.robot, "vision", None):
            self.robot.vision.stop_vision()


# --- Standalone entry point ---

if __name__ == "__main__":
    play_math_quest()
