"""Run the spoken, robot-assisted Mastermind number game.

This activity integrates the robot framework's speech, hearing, face display,
movement, conversation, and optional vision services. ``MastermindActivity``
adapts the synchronous game loop to ``BaseActivity``; ``play_mastermind`` can
either use an injected robot or construct a ``GigiRobot`` configured for the
activity.

Game rules
----------
A secret consists of four distinct digits from zero through nine, including
possible leading zeroes. A black indicator (a bull) means a correct digit in the
correct position; a white indicator (a cow) means a correct digit in a different
position. The child can guess the robot's secret, or the robot can progressively
filter all 5,040 distinct-digit secrets using the child's feedback.

Architecture and dependencies
-----------------------------
The module depends on the ``gigi`` robot framework. Speech and animation are
coordinated through ``run_character``. When hearing is enabled,
``listen_backchannel`` supplies recognized text; otherwise, terminal input
supports testing and simulation. Optional vision identifies or registers the
player, tracks their face, and is stopped during cleanup. Optional conversation
provides game-mode classification, with a deterministic regex fallback.

Face rendering is capability-guarded: an absent or disabled face service is
treated as headless operation (BUG-261009-04). This avoids requiring a display
on every robot configuration. Turn classification uses word-boundary regexes
rather than matching pronouns inside unrelated words (BUG-261007-11).

Lifecycle and design
--------------------
The game is synchronous and uses the robot's existing service interfaces rather
than introducing additional threads. Candidate filtering is exhaustive and
small enough for this four-digit game; contradictory feedback restores the
previous candidate set and repeats the same guess.

The game runner stops the character and background vision in ``finally`` and
attempts movement release in a nested ``finally``. This cleanup also applies to
an injected robot, so callers should account for that ownership convention.

Examples:
    Run with an existing robot::

        play_mastermind(gigi_instance=robot)

    Use the activity adapter::

        activity = MastermindActivity(robot=robot)
        activity.start()
"""

import os
import sys
import time
import re
import random
from typing import Any

from gigi.core.robot import GigiRobot as Character
from gigi.core.config import IS_ROBOT
from gigi.activities.base import BaseActivity


# --- Vocabulary and spoken prompts ---

WORD_TO_DIGIT: dict[str, str] = {
    "zero": "0", "one": "1", "two": "2", "three": "3", "four": "4",
    "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9"
}

HEARING_REPROMPTS: list[str] = [
    "Sorry, I didn't quite catch that.",
    "Hmm, I didn't get that. Could you say it again?",
    "Could you repeat that? I didn't quite hear you.",
    "Sorry, my ears missed that one.",
    "I'm sorry, I couldn't quite hear you.",
    "Oops, I didn't catch that clearly.",
    "Could you say that one more time for me?",
    "Sorry, I'm having a little trouble hearing you.",
    "My robot ears missed that. What was it?",
    "Would you mind repeating that for me?",
    "Sorry, I didn't quite understand that.",
    "I missed that. Could you say it again, please?",
    "Hmm, I didn't quite get what you said.",
    "Could you say that again a bit clearer?",
    "Oops, that didn't quite register with my sensors.",
    "Sorry about that, could you repeat it?",
    "I didn't quite catch that part. Say it again?",
    "Sorry, I didn't hear you clearly.",
    "Could you repeat that last part?",
    "Ah, my listening ears were a bit distracted. Once more?",
    "Sorry, I didn't quite catch what you said."
]


# --- Spoken response parsing ---

def get_random_reprompt() -> str:
    """Choose a friendly request to repeat an unrecognized response.

    Returns:
        A randomly selected hearing reprompt.

    Raises:
        IndexError: If the module's reprompt list has been emptied.
    """
    return random.choice(HEARING_REPROMPTS)


def parse_user_response(text: str | None) -> str | None:
    """Extract a child's four-digit guess or a give-up request.

    Number words are replaced using word boundaries, and the first four digit
    characters are retained. This parser intentionally does not require unique
    digits or reject additional digits; the secret generator enforces the
    distinct-digit rule.

    Args:
        text: Recognized speech or terminal input, or ``None``.

    Returns:
        A four-character digit string, ``"give_up"`` when a control phrase is
        present, or ``None`` when fewer than four digits are found.

    Raises:
        AttributeError: If a truthy non-string input lacks string methods.

    Examples:
        >>> parse_user_response("one two three four")
        '1234'
        >>> parse_user_response("I give up")
        'give_up'
    """
    if not text:
        return None

    text_lower = text.lower().strip()

    # Control phrases take precedence over any digits in the same response.
    give_up_phrases = ["give up", "quit", "reveal", "show me", "stop", "concede"]
    if any(phrase in text_lower for phrase in give_up_phrases):
        return "give_up"

    # Boundaries avoid replacing number words embedded in other words.
    processed_text = text_lower
    for word, digit in WORD_TO_DIGIT.items():
        processed_text = re.sub(r'\b' + word + r'\b', digit, processed_text)

    digits = [char for char in processed_text if char.isdigit()]

    if len(digits) >= 4:
        return "".join(digits[:4])

    return None


def parse_play_again(text: str | None) -> bool:
    """Recognize an affirmative request to play another round.

    Args:
        text: Recognized speech or terminal input, or ``None``.

    Returns:
        Whether any complete token belongs to the affirmative vocabulary.
        Empty input and responses without a recognized token return ``False``.

    Raises:
        AttributeError: If a truthy non-string input lacks string methods.

    Examples:
        >>> parse_play_again("Yes, please!")
        True
        >>> parse_play_again("no thanks")
        False
    """
    if not text:
        return False
    text_lower = text.lower().strip()
    yes_words = ["yes", "yeah", "yep", "sure", "play", "again", "okay", "ok", "y"]
    words = re.findall(r'\b\w+\b', text_lower)
    return any(word in yes_words for word in words)


def parse_game_mode(text: str | None, gigi: Any = None) -> str | None:
    """Determine whether the child or Gigi should guess the secret.

    An available conversation service is tried first. If it fails or does not
    return a recognized mode, a local heuristic counts pronouns and turn
    phrases. Word-boundary matching prevents tokens such as ``"i"`` or
    ``"me"`` from matching inside unrelated words (BUG-261007-11).

    Args:
        text: The player's response to the mode-selection question.
        gigi: Optional robot exposing a ``conversation.get_response`` service.

    Returns:
        ``"child_guesses"``, ``"gigi_guesses"``, or ``None`` when the local
        fallback cannot classify the response.

    Raises:
        AttributeError: If a truthy non-string ``text`` lacks string methods.
        Conversation-call errors are logged and fall back to local parsing.

    Examples:
        >>> parse_game_mode("I want to guess")
        'child_guesses'
        >>> parse_game_mode("your turn")
        'gigi_guesses'
    """
    if not text:
        return None
    text_lower = text.lower().strip()

    if gigi and getattr(gigi, 'conversation', None):
        system_prompt = (
            "You are a game mode classifier for a Mastermind game.\n"
            "The child is deciding whether they want to guess Gigi's secret number, "
            "or whether Gigi should guess the child's secret number.\n\n"
            "Options:\n"
            "- 'child_guesses': The child wants to guess (e.g. 'I want to guess', 'my turn', 'you pick', 'I will guess').\n"
            "- 'gigi_guesses': Gigi should guess the child's number (e.g. 'you guess', 'your turn', 'you pick the number').\n\n"
            "Analyze the user prompt and classify it. Output ONLY 'child_guesses' or 'gigi_guesses'. "
            "If it is ambiguous or unrecognized, output 'unknown'. "
            "Do not include any extra words, punctuation, or explanations."
        )
        try:
            response = gigi.conversation.get_response(system_prompt=system_prompt, user_prompt=text)
            cleaned = response.strip().lower()
            if "child_guesses" in cleaned:
                return "child_guesses"
            elif "gigi_guesses" in cleaned:
                return "gigi_guesses"
        except Exception as e:
            print(f"[Mastermind LLM] Error calling LLM: {e}")

    gigi_guess_words = ["you", "gigi", "robot", "your turn", "you guess", "you pick", "gigi guess", "gigi pick"]
    child_guess_words = ["i", "me", "my", "my turn", "i guess", "i pick", "me guess", "me pick"]

    def matches_pattern(pattern: str, text: str) -> bool:
        """Match a literal turn phrase at word boundaries.

        Args:
            pattern: Literal word or multiword phrase to match.
            text: Normalized response to search.

        Returns:
            Whether the complete phrase occurs in the response.
        """
        return bool(re.search(r'\b' + re.escape(pattern) + r'\b', text))

    gigi_count = sum(matches_pattern(word, text_lower) for word in gigi_guess_words)
    child_count = sum(matches_pattern(word, text_lower) for word in child_guess_words)

    if gigi_count > child_count:
        return "gigi_guesses"
    elif child_count > gigi_count:
        return "child_guesses"
    else:
        # Preserve the existing tie-break: robot references precede child ones.
        if matches_pattern("you", text_lower) or matches_pattern("gigi", text_lower) or matches_pattern("robot", text_lower):
            return "gigi_guesses"
        if matches_pattern("i", text_lower) or matches_pattern("me", text_lower) or matches_pattern("my", text_lower):
            return "child_guesses"
        return None


def parse_feedback_response(text: str | None) -> tuple[int, int] | None:
    """Extract black and white indicator counts from spoken feedback.

    Recognizes success phrases, no-match phrases, number words, selected
    recognition variants of ``black`` and ``white``, and a fallback consisting
    of two digit characters. A single labeled count can imply zero for the
    other indicator. Counts are parsed rather than validated here; the solver
    detects contradictions when filtering candidates.

    Args:
        text: The child's feedback on Gigi's latest guess.

    Returns:
        A ``(black, white)`` pair, or ``None`` for unrecognized input.

    Raises:
        AttributeError: If a truthy non-string input lacks string methods.

    Examples:
        >>> parse_feedback_response("two black and one white")
        (2, 1)
        >>> parse_feedback_response("you got it")
        (4, 0)
    """
    if not text:
        return None
    text_lower = text.lower().strip()

    if "you got it" in text_lower or "correct" in text_lower or "all black" in text_lower or "four black" in text_lower or "4 black" in text_lower:
        return (4, 0)

    if ("none" in text_lower or "nothing" in text_lower or "zero" in text_lower or text_lower == "0") and "black" not in text_lower and "white" not in text_lower:
        return (0, 0)

    word_to_num = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "none": 0}
    for word, val in word_to_num.items():
        text_lower = re.sub(r'\b' + word + r'\b', str(val), text_lower)

    black_match = re.search(r'(\d)\s*(?:black|blak|blk|place)', text_lower)
    white_match = re.search(r'(\d)\s*(?:white|wite|wht|included)', text_lower)

    black = None
    white = None

    if black_match:
        black = int(black_match.group(1))
    if white_match:
        white = int(white_match.group(1))

    if black is not None and white is not None:
        return (black, white)

    if black is not None and "white" not in text_lower:
        return (black, 0)
    if white is not None and "black" not in text_lower:
        return (0, white)

    nums = re.findall(r'\d', text_lower)
    if len(nums) == 2:
        return (int(nums[0]), int(nums[1]))

    return None


# --- Mastermind scoring and candidate search ---

def check_guess(secret: str, guess: str) -> tuple[int, int]:
    """Score the first four positions of a secret and a guess.

    Exact matches are reserved first. Each remaining guess digit can consume
    at most one unmatched secret position, preventing double-counting even
    when a guess contains repeated digits.

    Args:
        secret: Secret digit string with at least four positions.
        guess: Guess digit string with at least four positions.

    Returns:
        A ``(bulls, cows)`` pair: exact-position and wrong-position matches.

    Raises:
        IndexError: If either string has fewer than four positions.
        TypeError: If either argument cannot be indexed.

    Examples:
        >>> check_guess("0123", "0214")
        (1, 2)
        >>> check_guess("0123", "0000")
        (1, 0)
    """
    bulls = 0
    cows = 0

    secret_matched = [False] * 4
    guess_matched = [False] * 4

    # Reserve exact matches before partial matching so a bull cannot also cow.
    for i in range(4):
        if guess[i] == secret[i]:
            bulls += 1
            secret_matched[i] = True
            guess_matched[i] = True

    # Consume unmatched secret positions once. Breaking the inner loop gives
    # each unmatched guess position at most one cow.
    for i in range(4):
        if not guess_matched[i]:
            for j in range(4):
                if not secret_matched[j] and guess[i] == secret[j]:
                    cows += 1
                    secret_matched[j] = True
                    break

    return bulls, cows


def get_all_candidates() -> list[str]:
    """Generate every legal four-digit secret without repeated digits.

    Permutations preserve digit order and include leading zeroes. The search
    space contains ``10 * 9 * 8 * 7 = 5,040`` strings.

    Returns:
        A newly allocated list of legal secrets in permutation order.

    Examples:
        >>> len(get_all_candidates())
        5040
    """
    from itertools import permutations
    perms = permutations(range(10), 4)
    return ["".join(str(d) for d in p) for p in perms]


def filter_candidates(
    candidates: list[str], guess: str, black: int, white: int
) -> list[str]:
    """Retain secrets consistent with feedback on a particular guess.

    Every candidate is scored independently. Neither the input list nor its
    order is modified, allowing the caller to retain a snapshot for backtracking.
    An empty input or contradictory feedback produces an empty result.

    Args:
        candidates: Remaining possible four-digit secrets.
        guess: The four-digit guess that received feedback.
        black: Required number of exact-position matches.
        white: Required number of wrong-position matches.

    Returns:
        A new list containing only candidates with the requested score.

    Raises:
        IndexError: If a candidate or guess is too short for ``check_guess``.
        TypeError: If the inputs cannot be iterated or scored.

    Examples:
        >>> filter_candidates(["0123", "0132"], "0123", 4, 0)
        ['0123']
    """
    filtered = []
    for cand in candidates:
        b, w = check_guess(cand, guess)
        if b == black and w == white:
            filtered.append(cand)
    return filtered


# --- Robot input and game lifecycle ---

def get_user_input(gigi: Any, timeout: float = 10) -> str:
    """Collect one response from robot hearing or a terminal fallback.

    Hearing transcripts are cleared before listening and then joined in their
    recorded order. Terminal input is blocking; ``timeout`` applies only to
    robot listening. Terminal interruption or end-of-file becomes ``"quit"``.

    Args:
        gigi: Robot exposing ``hearing`` and ``listen_backchannel``.
        timeout: Listening duration in seconds when hearing is enabled.

    Returns:
        Stripped recognized or typed text, possibly empty, or ``"quit"`` after
        terminal interruption.

    Raises:
        AttributeError: If required robot/hearing interfaces are missing.
        TypeError: If hearing transcripts contain non-string entries.
        Exception: Robot listening failures propagate to the caller.
    """
    if gigi.hearing:
        gigi.hearing.texts = []
        print(f"[Mastermind] Listening for {timeout} seconds...")
        gigi.listen_backchannel(timeout=timeout)
        heard = " ".join(gigi.hearing.texts).strip()
        print(f"[Mastermind] Heard: '{heard}'")
        return heard
    else:
        # Simulation fallback does not require a microphone or speech recognizer.
        print("\n[Mastermind] (Hearing disabled) Please type your response in the terminal:")
        try:
            res = input("> ").strip()
            return res
        except (KeyboardInterrupt, EOFError):
            return "quit"


def play_mastermind(gigi_instance: Any = None) -> None:
    """Run the interactive Mastermind session and release robot resources.

    Startup optionally identifies the player through vision. Each round asks
    who should guess, runs that mode's turn loop, and offers another game.
    Child guesses receive scored hints; robot guesses reduce an exhaustive
    candidate set and retry the same guess after contradictory feedback.

    Face access is guarded with ``getattr`` so both disabled face services and
    headless robot objects without a ``face`` attribute are supported
    (BUG-261009-04). Audio, vision, movement, and logging use the existing
    framework interfaces.

    Args:
        gigi_instance: Optional existing robot. If ``None``, construct a
            ``Character`` with the Mastermind configuration and wakeup enabled.
            Injected robots also undergo this function's shutdown and release.

    Returns:
        None. Gameplay progress and errors are printed and spoken.

    Raises:
        Exception: Robot construction failures occur before the managed game
            block and propagate. Gameplay exceptions are logged; cleanup
            failures can propagate, with movement release still attempted.

    Examples:
        With an initialized framework robot::

            play_mastermind(gigi_instance=robot)
    """
    print("====================================================")
    print("             GIGI Mastermind Game Demo              ")
    print("====================================================")

    # Injection preserves the caller's configured device services. Standalone
    # startup enables the character's normal wakeup look and positioning.
    if gigi_instance is not None:
        gigi = gigi_instance
    else:
        gigi = Character(character_name="fuzzy", wakeup=True, activity="Mastermind")

    try:
        # Guard the service itself rather than assuming a display is installed.
        if getattr(gigi, "face", None):
            gigi.face.overlay_text = None
        time.sleep(2)  # Allow motors and modules to initialize.

        # --- Startup: optional face identification and greeting ---
        child_name = "Friend"
        if gigi.vision:
            print("[Mastermind] Starting background vision system...")
            gigi.vision.run_vision()
            time.sleep(1.0)

            gigi.run_character(
                viseme_data={'text': "Hi there! Let's play a fun game of Mastermind with numbers! Look at me so I can see who is playing.", 'file': None},
                movement_data='wave_hello'
            )

            print("[Mastermind] Scanning for face (3 seconds)...")
            time.sleep(3.0)

            # Ignore stale cache entries; only faces seen during the recent
            # scan are eligible for greeting or registration.
            all_faces = gigi.vision.face_cache.get_all_faces() if gigi.vision else {}
            current_faces = {fid: info for fid, info in all_faces.items() if time.time() - info.get('last_seen', 0) < 3.0}

            if current_faces:
                fid = list(current_faces.keys())[0]
                face_info = current_faces[fid]
                name = face_info.get('name', 'Unknown')
                is_face_pattern = re.match(r'^face_\d{4}$', name) is not None
                is_unknown = (name == 'Unknown' or is_face_pattern or name == 'Recognizing...')

                if not is_unknown:
                    child_name = name
                    gigi.run_character(
                        viseme_data={'text': f"Welcome back, {child_name}! It's so nice to play with you again!", 'file': None}
                    )
                else:
                    # Import only when registration is needed to avoid circular
                    # activity dependencies during module initialization.
                    from gigi.activities.social.make_friends import register_new_friend
                    print(f"[Mastermind] Detected unknown face (ID: {fid}). Registering new friend...")
                    success = register_new_friend(gigi, fid)
                    if success:
                        updated_face = gigi.vision.face_cache.get_face_data(fid)
                        child_name = updated_face.get('name', 'Friend')
                        gigi.run_character(
                            viseme_data={'text': f"It is great to be friends with you, {child_name}!", 'file': None}
                        )
            else:
                print("[Mastermind] No face detected during startup scan.")
        else:
            gigi.run_character(
                viseme_data={'text': "Hi there! Let's play a fun game of Mastermind with numbers!", 'file': None},
                movement_data='wave_hello'
            )

        # --- Session state: choose a mode, play a round, optionally repeat ---
        playing = True
        while playing:
            gigi.run_character(
                viseme_data={'text': f"Would you like to guess my secret number, or do you want me to guess your secret number, {child_name}?", 'file': None}
            )

            if gigi.vision:
                gigi.lookat_something(what="face", timeout=2.0)

            mode_response = get_user_input(gigi, timeout=8)
            mode = parse_game_mode(mode_response, gigi=gigi)

            if mode is None:
                gigi.run_character(
                    viseme_data={'text': f"{get_random_reprompt()} Should you guess, or should I guess?", 'file': None}
                )
                mode_response2 = get_user_input(gigi, timeout=8)
                mode = parse_game_mode(mode_response2, gigi=gigi)
                if mode is None:
                    # Two unrecognized replies retain the child-guess default.
                    mode = "child_guesses"

            if mode == "child_guesses":
                # --- Child guesses: score each guess against a fixed secret ---
                gigi.run_character(
                    viseme_data={'text': "I will pick four secret numbers from zero to nine without repeats. Try to guess them!", 'file': None}
                )

                # Sampling without replacement guarantees distinct digits.
                # A string preserves a possible leading zero.
                secret = "".join(str(d) for d in random.sample(range(10), 4))
                print(f"[DEBUG] Secret code generated: {secret}")
                local_guesses: list[dict[str, Any]] = []
                gigi.log_variable("secret_code", secret)
                gigi.log_variable("guesses", local_guesses)

                gigi.run_character(
                    viseme_data={'text': f"Okay, {child_name}! I have chosen my secret numbers. Tell me your first guess of four digits!", 'file': None}
                )

                attempts = 0
                game_over = False

                while not game_over:
                    if gigi.vision:
                        gigi.lookat_something(what="face", timeout=1.5)

                    if getattr(gigi, "face", None):
                        gigi.face.overlay_text = None

                    # Restrict Vosk recognition during guesses to spoken digit
                    # sequences plus controls. All 10,000 combinations remain
                    # allowed, including repeated-digit guesses.
                    if gigi.hearing:
                        import itertools
                        digits_list = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"]
                        grammar_combinations = [" ".join(combo) for combo in itertools.product(digits_list, repeat=4)]
                        grammar_combinations.extend(["give up", "quit", "reveal", "show me", "stop", "concede"])

                        gigi.hearing.pronunciation_mode = True
                        gigi.hearing.pronunciation_grammar = grammar_combinations

                    response = get_user_input(gigi, timeout=10)

                    if gigi.hearing:
                        gigi.hearing.pronunciation_mode = False

                    parsed = parse_user_response(response)

                    if parsed == "give_up":
                        code_display = " ".join(secret)
                        print(f"[Mastermind] Child gave up. Displaying secret code: {code_display}")

                        gigi.run_character(
                            viseme_data={'text': "No worries! Mastermind is a tricky game. Let me show you the secret code on my screen!", 'file': None}
                        )

                        # Speech remains available even when no face exists.
                        if getattr(gigi, "face", None):
                            gigi.face.display_text(f"Secret Code:\n\n{code_display}")

                        gigi.run_character(
                            viseme_data={'text': f"The numbers were {', '.join(secret)}. You did a wonderful job trying!", 'file': None}
                        )

                        gigi._cv_wait(4.0)

                        if getattr(gigi, "face", None):
                            gigi.face.display_text(None)

                        gigi.run_character(
                            viseme_data={'text': "Would you like to try again and play a new game?", 'file': None}
                        )

                        play_again_resp = get_user_input(gigi, timeout=8)
                        if parse_play_again(play_again_resp):
                            game_over = True
                        else:
                            playing = False
                            game_over = True

                    elif parsed is not None:
                        if getattr(gigi, "face", None):
                            gigi.face.overlay_text = " ".join(parsed)
                            # Clear full-screen text to render the face overlay.
                            gigi.face.display_text(None)

                        # Only parsed guesses count as attempts; hearing retries
                        # and control requests do not affect the score.
                        attempts += 1
                        bulls, cows = check_guess(secret, parsed)
                        print(f"[Mastermind] Attempt {attempts}: Guess '{parsed}' -> Bulls: {bulls}, Cows: {cows}")
                        local_guesses.append({
                            "attempt": attempts,
                            "guess": parsed,
                            "raw_heard": response,
                            "bulls": bulls,
                            "cows": cows
                        })
                        gigi.log_variable("guesses", local_guesses)

                        if bulls == 4:
                            gigi.run_character(
                                viseme_data={'text': f"Yay! You got it, {child_name}! The secret code was indeed {', '.join(secret)}!", 'file': None},
                                movement_data='clap'
                            )
                            if getattr(gigi, "face", None):
                                gigi.face.run_sequence('smile')
                            gigi.run_character(
                                viseme_data={'text': f"You guessed it in {attempts} tries, {child_name}! You are a mastermind champion!", 'file': None}
                            )
                            gigi.run_character(
                                viseme_data={'text': f"Would you like to play another game, {child_name}?", 'file': None}
                            )

                            play_again_resp = get_user_input(gigi, timeout=8)
                            if parse_play_again(play_again_resp):
                                game_over = True
                            else:
                                playing = False
                                game_over = True
                        else:
                            feedback_parts = []
                            if bulls > 0:
                                feedback_parts.append(f"{bulls} number{'s' if bulls != 1 else ''} in the correct place")
                            if cows > 0:
                                feedback_parts.append(f"{cows} number{'s' if cows != 1 else ''} correct but in the wrong place")

                            if not feedback_parts:
                                feedback_text = "None of those numbers are in my secret code, but that is very helpful clues! Try some different numbers!"
                                movement = 'look_from_side_to_side'
                            else:
                                feedback_text = f"You have " + " and ".join(feedback_parts) + ". Good try, keep going!"
                                movement = None

                            gigi.run_character(
                                viseme_data={'text': feedback_text, 'file': None},
                                movement_data=movement
                            )
                    else:
                        gigi.run_character(
                            viseme_data={'text': f"{get_random_reprompt()} Remember to say four different digits between zero and nine!", 'file': None}
                        )
            else:
                # --- Gigi guesses: eliminate secrets using child feedback ---
                gigi.run_character(
                    viseme_data={'text': f"Hooray! I love guessing games, {child_name}! Please think of a four digit number from zero to nine with no repeating digits.", 'file': None}
                )
                gigi.run_character(
                    viseme_data={'text': f"Write it down on a piece of paper so you don't forget, {child_name}! When I guess, tell me how many correct digits are in the correct place, which we'll call black. And how many are correct but in the wrong place, which we'll call white.", 'file': None}
                )
                gigi.run_character(
                    viseme_data={'text': f"Let me know when you are ready to start, {child_name}!", 'file': None}
                )

                # Any response completes the existing readiness interaction.
                get_user_input(gigi, timeout=8)

                candidates = get_all_candidates()
                attempts = 0
                game_over = False
                candidates_history: list[tuple[list[str], str]] = []
                reprompt_last_guess = False
                guess: str | None = None

                while not game_over:
                    # A contradictory clue reuses the current guess without
                    # increasing attempts or choosing a new candidate.
                    if not reprompt_last_guess:
                        if len(candidates) == 0:
                            gigi.run_character(
                                viseme_data={'text': "Oh dear! It seems some of the clues might have been a bit mixed up, because no numbers can fit that feedback! Let's restart our game.", 'file': None},
                                movement_data='look_from_side_to_side'
                            )
                            game_over = True
                            break

                        if attempts == 0:
                            guess = "0123"  # Fixed distinct-digit opening guess.
                        else:
                            guess = random.choice(candidates)

                        attempts += 1

                    reprompt_last_guess = False
                    print(f"[Mastermind Solver] Attempt {attempts}: Gigi guesses '{guess}' (Candidates left: {len(candidates)})")

                    if getattr(gigi, "face", None):
                        gigi.face.overlay_text = f"My Guess:\n{' '.join(guess)}"
                        gigi.face.display_text(None)

                    if attempts == 1:
                        guess_text = f"My first guess is {', '.join(guess)}."
                    else:
                        guess_text = f"My guess number {attempts} is {', '.join(guess)}."

                    gigi.run_character(
                        viseme_data={'text': f"{guess_text} How many black and white indicators do I have?", 'file': None}
                    )

                    # Unrecognized speech retries feedback collection rather
                    # than consuming a guess or changing the candidate set.
                    feedback_received = False
                    while not feedback_received:
                        if gigi.vision:
                            gigi.lookat_something(what="face", timeout=1.5)

                        response = get_user_input(gigi, timeout=12)

                        if "quit" in response.lower() or "give up" in response.lower():
                            game_over = True
                            playing = False
                            feedback_received = True
                            break

                        fb = parse_feedback_response(response)
                        if fb is not None:
                            black, white = fb
                            feedback_received = True
                        else:
                            gigi.run_character(
                                viseme_data={'text': f"{get_random_reprompt()} Please tell me the number of black and white indicators, like two black and one white.", 'file': None}
                            )

                    # Quit bypasses scoring, since no feedback pair was read.
                    if not playing:
                        break

                    print(f"[Mastermind Solver] Feedback: {black} Black, {white} White")

                    if black == 4:
                        if getattr(gigi, "face", None):
                            gigi.face.overlay_text = f"Victory!\n{' '.join(guess)}"
                            gigi.face.display_text(None)

                        gigi.run_character(
                            viseme_data={'text': f"Yay! I got it! Your secret number was indeed {', '.join(guess)}, {child_name}!", 'file': None},
                            movement_data='clap'
                        )
                        if getattr(gigi, "face", None):
                            gigi.face.run_sequence('smile')
                        gigi.run_character(
                            viseme_data={'text': f"I guessed it in {attempts} tries, {child_name}! That was so much fun!", 'file': None}
                        )

                        gigi.run_character(
                            viseme_data={'text': f"Would you like to play another game, {child_name}?", 'file': None}
                        )
                        play_again_resp = get_user_input(gigi, timeout=8)
                        if parse_play_again(play_again_resp):
                            game_over = True
                        else:
                            playing = False
                            game_over = True
                    else:
                        # Snapshot before filtering so an impossible latest
                        # clue can be rolled back without losing prior clues.
                        candidates_history.append((list(candidates), guess))
                        new_candidates = filter_candidates(candidates, guess, black, white)

                        if len(new_candidates) == 0:
                            gigi.run_character(
                                viseme_data={'text': f"Oh, wait a second, {child_name}! If my guess was {', '.join(guess)} and you said {black} black and {white} white, no numbers can fit that feedback. Could you please check your last answer?", 'file': None},
                                movement_data='look_from_side_to_side'
                            )
                            candidates, guess = candidates_history.pop()
                            reprompt_last_guess = True
                        else:
                            candidates = new_candidates

        # --- Normal session outro ---
        gigi.run_character(
            viseme_data={'text': f"Thanks for playing Mastermind with me today, {child_name}! You are awesome. Bye bye!", 'file': None},
            movement_data='wave_hello'
        )
        if gigi.movement:
            gigi.movement.home_position()

    except Exception as e:
        print(f"[Mastermind] Error during game: {e}")
    finally:
        # Preserve cleanup for both internally created and injected robots.
        # The nested finally attempts actuator release even if stopping vision,
        # clearing the display, or stopping the character raises an exception.
        try:
            if gigi.vision:
                gigi.vision.stop_vision()
            if getattr(gigi, "face", None):
                gigi.face.overlay_text = None
            gigi.stop_character()
        finally:
            if hasattr(gigi, 'movement') and gigi.movement:
                gigi.movement.release()
        print("[Mastermind] Gigi Mastermind game demo finished cleanly.")


# --- Framework activity adapter ---

class MastermindActivity(BaseActivity):
    """Expose the synchronous Mastermind game through ``BaseActivity``.

    ``start`` updates the base activity lifecycle and runs the game using the
    supplied robot. ``stop`` updates the base lifecycle and stops available
    background vision; it does not independently interrupt the synchronous
    input loop. Full character and movement cleanup belongs to
    ``play_mastermind``.

    Args:
        robot: Optional framework robot forwarded to ``BaseActivity``. If the
            stored robot is ``None`` at startup, the game creates one.

    Examples:
        With an existing robot::

            activity = MastermindActivity(robot=robot)
            activity.start()
    """

    def __init__(self, robot: Any = None) -> None:
        """Initialize the named activity and its optional robot reference.

        Args:
            robot: Robot instance to use for gameplay, or ``None``.

        Returns:
            None.

        Raises:
            Exception: Initialization errors from ``BaseActivity`` propagate.
        """
        super().__init__(name="mastermind", robot=robot)

    def start(self) -> None:
        """Start the base lifecycle and run Mastermind synchronously.

        Returns:
            None. Returns after the session and its cleanup complete.

        Raises:
            Exception: Base lifecycle errors, robot construction errors, or
                unhandled game cleanup errors propagate.
        """
        super().start()
        play_mastermind(self.robot)

    def stop(self) -> None:
        """Stop the base lifecycle and any available background vision.

        This hook does not join a worker thread or forcibly cancel the game's
        blocking input operations. The game runner remains responsible for
        character shutdown and hardware release.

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
    play_mastermind()
