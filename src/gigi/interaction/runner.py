"""Execute educational activity plans using Gigi's robot interaction stack.

This module connects JSON activity plans to the ``Character`` hardware facade,
the conversation subsystem, and the offline ``InteractionManager`` pipeline.
Plans contain either ``steps`` or legacy ``phases``. Canned steps deliver prepared
speech and optional slides; open steps listen for student input and generate
context-aware replies until the student or model requests the next step.

Architecture and dependencies:
    * ``Character`` coordinates speech/visemes, face display, movement, hearing,
      and optional vision hardware.
    * ``StrategyCatalog`` and ``InteractionManager`` provide conversational turn
      generation using the character's conversation subsystem.
    * ``check_behavior`` screens student input before conversational generation.
    * ``ASSETS_DIR`` provides a fallback location for plans and slide assets.
    * Face registration is imported lazily when unknown faces are encountered.

Execution:
    Run this module with an optional first positional argument naming a JSON
    plan or an activity directory. Relative activity directories are resolved
    beneath ``ASSETS_DIR``. Without an argument, ``activity_plan_new.json`` is
    loaded from the current working directory. A directory uses the first JSON
    file returned by the filesystem; plans are not sorted automatically.

    Example::

        python -m gigi.interaction.runner activity_plan_new.json

Design:
    Robot speech and display operations remain on the main thread so GUI and
    viseme updates can operate normally. During open turns, a worker thread
    performs behavior screening and response generation while the main thread
    delivers a waiting phrase. The worker is joined before its result is used.

    Bracketed non-verbal cues are removed before speech synthesis, while reserved
    strategy and next-step tags are retained by ``strip_nonverbals``. Open-turn
    responses containing a next-step marker are truncated before that marker
    prior to speaking. Each session writes timestamped events beneath ``logs``
    in the current working directory.

Lifecycle:
    This module is an executable runner, not an import-safe library: importing it
    creates a log directory, initializes robot and conversation components,
    loads a plan, and runs the activity. The activity execution block releases
    motors and stops active vision and face services in ``finally``. Initialization
    and plan loading occur before that cleanup block.

    Hardware availability, device selection, speech services, and model settings
    are delegated to the existing framework components.
"""

import os
import re
import sys
import json
import time
import datetime
import random
import threading

from gigi.core.robot import GigiRobot, Character
from gigi.core.config import ASSETS_DIR, PROJECT_ROOT
from gigi.interaction.llm.client import LLMClient
from gigi.interaction.strategies import StrategyCatalog
from gigi.interaction.manager import InteractionManager
from gigi.interaction.safety_filter import check_behavior


# ------------------------------------------------------------------
# Feature flags
# ------------------------------------------------------------------
IS_STRATEGY = True  # Enable RAG-based strategy hints in conversation prompts.


# ------------------------------------------------------------------
# Session logging
# ------------------------------------------------------------------
# Paths deliberately remain relative to the working directory, matching the
# runner's existing command-line behavior.
log_dir = "logs"
timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
log_filename = os.path.join(log_dir, f"activity_{timestamp}.txt")


def log(source: str, message: str, terminal: bool = True) -> None:
    """Append a timestamped session event and optionally print it.

    Each call opens the session file in append mode and closes it immediately.
    Known sources receive readable terminal prefixes; other sources use the
    generic prefix. File entries always retain the original source label.

    Args:
        source: Event category, such as ``"ROBOT"``, ``"STUDENT"``, or ``"SYSTEM"``.
        message: Event text to record.
        terminal: Whether to echo the event to standard output.

    Returns:
        None.

    Raises:
        OSError: If the session log cannot be opened or written.

    Example:
        >>> log("SYSTEM", "Starting the next step.", terminal=False)
    """
    now = datetime.datetime.now().strftime("%H:%M:%S")
    entry = f"[{now}] [{source}] {message}"
    with open(log_filename, "a", encoding="utf-8") as f:
        f.write(entry + "\n")
    if terminal:
        prefix = {
            "ROBOT": "\n[ROBOT]",
            "STUDENT": "\n[STUDENT]",
            "SYSTEM": "\n[System]",
            "STEP": "\n",
        }.get(source, "\n")
        print(f"{prefix}: {message}")


# ------------------------------------------------------------------
# Speech-text and asset helpers
# ------------------------------------------------------------------
def strip_nonverbals(text: str) -> str:
    """Remove bracketed non-verbal cues before text-to-speech playback.

    Bracket contents whose uppercase form begins with ``STRATEGY`` or
    ``NEXT_STEP`` are preserved as reserved system tags. Other nonempty
    bracketed spans, such as ``[smile]`` or ``[wave hands]``, are removed.
    Repeated ordinary spaces and leading/trailing whitespace are collapsed;
    this is not a general-purpose whitespace or markup parser.

    Args:
        text: Speech text that may contain bracketed cues.

    Returns:
        Text with non-verbal cues removed and reserved tags retained.

    Raises:
        TypeError: If ``text`` is not a string.

    Example:
        >>> strip_nonverbals("[smile] Hello! [wave hands]")
        'Hello!'
        >>> strip_nonverbals("Hello! [NEXT_STEP]")
        'Hello! [NEXT_STEP]'
    """
    system_tags = {"STRATEGY", "NEXT_STEP"}

    def _rep(m: re.Match[str]) -> str:
        """Retain a reserved tag or remove a matched non-verbal cue.

        Args:
            m: Regex match whose first group contains the bracket contents.

        Returns:
            The original bracketed span for reserved tags, otherwise ``""``.
        """
        return (
            m.group(0)
            if any(m.group(1).upper().startswith(t) for t in system_tags)
            else ""
        )

    clean = re.sub(r"\[([^\]]+)\]", _rep, text).strip()
    return re.sub(r" {2,}", " ", clean).strip()


def find_file_in_dir(
    directory: str, filename: str, extensions: list | None = None
) -> str | None:
    """Recursively find the first file matching a requested filename stem.

    The basename and extension are removed from ``filename`` before matching,
    allowing a plan reference to resolve to an asset with a supported extension.
    Stem matching is case-sensitive. Candidate extensions are lowercased before
    comparison, so extension filters should contain lowercase dotted strings.
    An omitted or empty filter permits any extension.

    Args:
        directory: Directory tree to search.
        filename: Asset filename or path whose basename stem is requested.
        extensions: Optional allowed extensions, such as ``[".png", ".jpg"]``.

    Returns:
        The first matching path with forward slashes, or ``None`` if no file
        matches. Selection follows ``os.walk`` order rather than sorted order.

    Raises:
        TypeError: If path arguments are not compatible with filesystem helpers.

    Example:
        >>> image = find_file_in_dir("assets", "slide.jpg", [".png", ".jpg"])
    """
    base_name = os.path.splitext(os.path.basename(filename))[0]
    for root, _, files in os.walk(directory):
        for file in files:
            file_base, file_ext = os.path.splitext(file)
            if file_base == base_name:
                if not extensions or file_ext.lower() in extensions:
                    return os.path.join(root, file).replace("\\", "/")
    return None


# ------------------------------------------------------------------
# Hardware initialization and speech/listening adapters
# ------------------------------------------------------------------
gigi = None


def get_robot() -> Character:
    global gigi
    if gigi is None:
        gigi = Character()
        gigi.show_camera_feed = False
        gigi.set_activity(activity_name="educational_activity")
        gigi.conversation.use_rag = IS_STRATEGY
    return gigi


movement_options = [
    "look_from_side_to_side",
    "look_left",
    "look_right",
]


def robot_speak(text: str, image: str = None) -> None:
    """Log and deliver speech, optionally accompanied by a slide.

    Non-verbal cues are stripped before text is split into sentences using
    terminal punctuation followed by whitespace. Each sentence is passed to
    ``Character.run_character`` as text-driven viseme data.

    With an image, the first sentence requests a six-second slide display,
    movement stays at ``"home"``, and face restoration is requested only for
    the final sentence. Without an image, each sentence has a 50 percent chance
    of a random look movement and requests face restoration immediately.

    Args:
        text: Robot utterance, including any bracketed cues.
        image: Optional image path understood by the character display system.

    Returns:
        None. Empty text after cue removal produces no hardware action.

    Raises:
        OSError: If session logging fails.
        TypeError: If speech text is not a string.
        Exception: Errors from the character's speech, movement, or display
            services propagate to the caller.

    Note:
        Call this function on the main thread for GUI/viseme compatibility.
        Guidance is cleared after normal completion; hardware errors propagate
        rather than being suppressed.
    """
    log("ROBOT", text)
    clean = strip_nonverbals(text)
    if not clean:
        return
    gigi = get_robot()
    if gigi.face:
        gigi.face.guidance = "listen"

    sentences = re.split(r"(?<=[.!?])\s+", clean)
    for idx, sentence in enumerate(sentences):
        viseme_data = {"text": sentence, "file": None}
        if image:
            # Issue the slide request once, then retain the slide across the
            # remaining sentence calls until final face restoration.
            image_data = {"filename": image, "duration": 6.0} if idx == 0 else None
            movement_data = "home"
            restore_face = idx == len(sentences) - 1
        else:
            image_data = None
            movement_data = (
                random.choice(movement_options) if random.random() < 0.5 else None
            )
            restore_face = True

        gigi.run_character(
            viseme_data=viseme_data,
            movement_data=movement_data,
            image_data=image_data,
            restore_face=restore_face,
        )

    if gigi.face:
        gigi.face.guidance = None


def robot_listen() -> str:
    """Capture a student utterance, falling back to terminal input.

    Previous hearing results are cleared before listening so a stale utterance
    cannot be reused. The robot returns to its home pose and listens with
    backchannel support and no camera preview. If recognition yields multiple
    results, the last result is logged and returned.

    Args:
        None.

    Returns:
        The last recognized utterance, stripped typed input, or the sentinel
        ``"[no response]"`` when typed input is empty.

    Raises:
        EOFError: If terminal fallback input reaches end-of-file.
        OSError: If logging or terminal input fails.
        Exception: Errors from movement or hearing services propagate.

    Note:
        This call blocks until the hearing service or terminal input completes.
    """
    gigi = get_robot()
    print("\n[Listening...]")
    if gigi.face:
        gigi.face.guidance = "speak"
    gigi.hearing.texts = []
    gigi.run_character(movement_data="home")
    gigi.listen_backchannel(show_camera_feed=False)

    if gigi.face:
        gigi.face.guidance = None

    if gigi.hearing.texts:
        heard = gigi.hearing.texts[-1]
        log("STUDENT", heard)
        return heard

    print("[STT failed – type or press Enter to skip]")
    typed = input("[STUDENT (typed)]: ").strip()
    if typed:
        log("STUDENT (typed)", typed)
    return typed or "[no response]"


# ------------------------------------------------------------------
# Greeting, face recognition, and friend registration
# ------------------------------------------------------------------
def greet_and_register() -> None:
    """Scan attendees, register unknown faces, and deliver a group greeting.

    If vision is available, start it when necessary and inspect its face cache
    for approximately five seconds, refreshing egocentric locations every
    half-second. Names equal to ``"Unknown"`` or matching ``face_XXXX`` identify
    unregistered faces. ``"Recognizing..."`` becomes a registration candidate
    only after recognition has been attempted.

    Unknown face IDs are registered through the existing social activity.
    A final cache snapshot determines the spoken greeting, including a generic
    reference to friends if some attendees remain unrecognized. Without vision,
    a generic greeting is used. The robot finishes with a wave and home pose.

    Args:
        None.

    Returns:
        None.

    Raises:
        ImportError: If the friend-registration activity is needed but unavailable.
        OSError: If session logging fails.
        Exception: Errors from vision, registration, speech, or movement propagate.

    Note:
        Face-cache field formats and registration behavior are supplied by the
        vision and social subsystems; this function does not replace their
        recognition or identity-management policies.
    """
    gigi = get_robot()
    log("SYSTEM", "Looking around the room for familiar faces...")
    if gigi.vision and not gigi.vision.running:
        gigi.vision.run_vision(show_window=False)

    gigi.run_character(
        viseme_data={
            "text": "Hello! Let me look around the room to see who is here today.",
            "file": None,
        },
        movement_data="look_from_side_to_side",
    )

    recognized_names = []
    unknown_ids = []

    if gigi.vision:
        start_time = time.time()
        # Cache entries evolve while vision runs. Track IDs across snapshots
        # so each observed registration candidate is queued at most once.
        while time.time() - start_time < 5.0:
            gigi.update_egocentric_locations()

            all_faces = gigi.vision.face_cache.get_all_faces()
            for face_id, face_info in all_faces.items():
                name = face_info.get("name", "Unknown")
                is_face_pattern = re.match(r"^face_\d{4}$", name) is not None
                is_unknown = (
                    name == "Unknown"
                    or is_face_pattern
                    or (
                        name == "Recognizing..."
                        and face_info.get("recognition_attempted", False)
                    )
                )
                if is_unknown:
                    if face_id not in unknown_ids:
                        unknown_ids.append(face_id)
                else:
                    if name not in recognized_names and name != "Recognizing...":
                        recognized_names.append(name)
            time.sleep(0.5)

        if unknown_ids:
            from gigi.activities.social.make_friends import register_new_friend

            for face_id in unknown_ids:
                log("SYSTEM", f"Registering unknown face ID: {face_id}")
                success = register_new_friend(gigi, face_id)
                if success:
                    updated_face = gigi.vision.face_cache.get_face_data(face_id)
                    name = updated_face.get("name", "Friend")
                    if name not in recognized_names:
                        recognized_names.append(name)

    # Re-read identities after registration rather than constructing the
    # greeting from potentially outdated observations during the scan.
    has_unrecognized = False
    final_recognized = []
    if gigi.vision:
        all_faces = gigi.vision.face_cache.get_all_faces()
        for face_id, face_info in all_faces.items():
            name = face_info.get("name", "Unknown")
            is_face_pattern = re.match(r"^face_\d{4}$", name) is not None
            is_unknown = (
                name == "Unknown" or is_face_pattern or name == "Recognizing..."
            )
            if is_unknown:
                has_unrecognized = True
            else:
                if name not in final_recognized:
                    final_recognized.append(name)

    if final_recognized:
        if has_unrecognized:
            names_str = ", ".join(final_recognized) + " and Friends"
        else:
            if len(final_recognized) == 1:
                names_str = final_recognized[0]
            elif len(final_recognized) == 2:
                names_str = f"{final_recognized[0]} and {final_recognized[1]}"
            else:
                names_str = (
                    ", ".join(final_recognized[:-1])
                    + ", and "
                    + final_recognized[-1]
                )

        greeting_text = (
            f"Ah, hello {names_str}! I am so happy to see you today! "
            "Let's begin our activity."
        )
    else:
        if has_unrecognized:
            greeting_text = (
                "Hello everyone! I see some wonderful new faces. "
                "Welcome to our activity!"
            )
        else:
            greeting_text = "Hello everyone! Let's begin our activity."

    gigi.run_character(
        viseme_data={"text": greeting_text, "file": None},
        movement_data="wave_hello",
    )
    gigi.run_character(movement_data="home")


def main() -> None:
    global timestamp, log_filename
    os.makedirs(log_dir, exist_ok=True)
    timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    log_filename = os.path.join(log_dir, f"activity_{timestamp}.txt")
    gigi = get_robot()

    # ------------------------------------------------------------------
    # LLM and offline interaction pipeline initialization
    # ------------------------------------------------------------------
    # Keep the explicit client initialization alongside the manager/catalog setup.
    # Turn generation itself is delegated to the manager, using gigi.conversation.
    llm_client = LLMClient()
    catalog = StrategyCatalog()
    manager = InteractionManager(gigi.conversation, catalog)

    # ------------------------------------------------------------------
    # Plan selection and JSON loading
    # ------------------------------------------------------------------
    plan_file = "activity_plan_new.json"
    if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        target = sys.argv[1]
        activity_dir = (
            os.path.join(str(ASSETS_DIR), target)
            if not os.path.isabs(target)
            else target
        )
        if os.path.isdir(activity_dir):
            json_files = [f for f in os.listdir(activity_dir) if f.endswith(".json")]
            if json_files:
                plan_file = os.path.join(activity_dir, json_files[0])
            else:
                print(f"No .json plan file found in '{activity_dir}'.")
                sys.exit(1)
        elif os.path.isfile(target):
            plan_file = target
        else:
            # A relative filename may refer directly to an asset rather than to
            # a file in the current working directory.
            assets_file = os.path.join(str(ASSETS_DIR), target)
            if os.path.isfile(assets_file):
                plan_file = assets_file
            else:
                print(f"Plan file or folder '{target}' not found.")
                sys.exit(1)

    if not os.path.exists(plan_file):
        print(f"'{plan_file}' not found.")
        sys.exit(1)

    # JSON is parsed as data, never evaluated as Python. Plans are expected to
    # contain an object with the step schema consumed below; parse errors propagate.
    with open(plan_file, "r", encoding="utf-8") as f:
        plan = json.load(f)

    log("SYSTEM", f"Loaded: {plan.get('activity_title', '?')}")

    # ------------------------------------------------------------------
    # Activity execution: shared history and sequential plan steps
    # ------------------------------------------------------------------
    try:
        history = []
        steps = plan.get("steps", plan.get("phases", []))

        greet_and_register()

        log("STEP", "--- Activity Started ---")

        for i, step in enumerate(steps):
            step_type = step.get("step_type", step.get("phase_type", "unknown"))
            log("STEP", f"[Step {i + 1}: {step_type.upper()}]")

            # ----------------------------------------------------------
            # Canned steps: prepared speech and optional slide assets
            # ----------------------------------------------------------
            if step_type in ("canned", "introduction", "core_content", "conclusion"):
                sub_steps = step.get("sub_steps", [])
                if sub_steps:
                    for s in sub_steps:
                        text = s.get("text", "")
                        facial = s.get("facial", "")
                        image = None
                        if facial:
                            # Generated sub-steps encode slides in the facial field
                            # as [image:reference]. Search local plan assets first.
                            image_match = re.match(r"\[image:(.+)\]", facial)
                            if image_match:
                                image_ref = image_match.group(1)
                                plan_dir = os.path.dirname(os.path.abspath(plan_file))
                                image = find_file_in_dir(
                                    plan_dir,
                                    image_ref,
                                    extensions=[".png", ".jpg", ".jpeg"],
                                )
                                if not image:
                                    image = find_file_in_dir(
                                        str(ASSETS_DIR),
                                        image_ref,
                                        extensions=[".png", ".jpg", ".jpeg"],
                                    )
                        if text:
                            robot_speak(text, image)
                            history.append({"role": "assistant", "content": text})
                else:
                    script = step.get("robot_script", "")
                    # Preserve supported field aliases used by generated and
                    # legacy plans, in their existing precedence order.
                    image_ref = step.get(
                        "image_filename", step.get("image_path", step.get("image", None))
                    )
                    image = None
                    if image_ref:
                        plan_dir = os.path.dirname(os.path.abspath(plan_file))
                        image = find_file_in_dir(
                            plan_dir, image_ref, extensions=[".png", ".jpg", ".jpeg"]
                        )
                        if not image:
                            image = find_file_in_dir(
                                str(ASSETS_DIR),
                                image_ref,
                                extensions=[".png", ".jpg", ".jpeg"],
                            )
                    if script:
                        robot_speak(script, image)
                        history.append({"role": "assistant", "content": script})
                if i < len(steps) - 1:
                    time.sleep(2)

            # ----------------------------------------------------------
            # Open steps: listen, screen behavior, and generate turns
            # ----------------------------------------------------------
            elif step_type in ("open", "open_conversation"):
                log("SYSTEM", "(Interaction phase. Say or type '/next' to advance.)")
                script = step.get("robot_script", "")
                image_ref = step.get(
                    "image_filename", step.get("image_path", step.get("image", None))
                )
                image = None
                if image_ref:
                    plan_dir = os.path.dirname(os.path.abspath(plan_file))
                    image = find_file_in_dir(
                        plan_dir, image_ref, extensions=[".png", ".jpg", ".jpeg"]
                    )
                    if not image:
                        image = find_file_in_dir(
                            str(ASSETS_DIR),
                            image_ref,
                            extensions=[".png", ".jpg", ".jpeg"],
                        )
                if script:
                    robot_speak(script, image)
                    history.append({"role": "assistant", "content": script})

                while True:
                    user_input = robot_listen()

                    # The worker writes a small action state; the main thread reads
                    # it only after join(), so no hardware calls run in the worker.
                    action = {"type": None, "response": None}

                    def process_input() -> None:
                        """Screen one utterance and select the main-thread action.

                        Uses the current turn's enclosing ``user_input``, ``step``,
                        ``history``, and ``action`` state. Manual advancement bypasses
                        behavior screening and generation. A behavior response also
                        bypasses history insertion and model generation. Otherwise,
                        the user turn is recorded before requesting a manager reply.

                        Args:
                            None.

                        Returns:
                            None. Updates ``action`` to ``"break"``, ``"continue"``,
                            or ``"speak"`` and optionally supplies a response.

                        Raises:
                            Exception: Screening, logging, and generation failures
                                are not caught in this worker. Python reports an
                                uncaught worker exception through its threading
                                exception hook; ``join`` does not re-raise it.

                        Note:
                            Called in a background thread. It must not invoke robot
                            speech or other main-thread GUI operations.
                        """
                        if user_input.strip().lower() == "/next":
                            action["type"] = "break"
                            return

                        bad_behavior_response = check_behavior(user_input)
                        if bad_behavior_response:
                            log("SYSTEM", "Behavior issue detected — canned response.")
                            action["type"] = "continue"
                            action["response"] = bad_behavior_response
                            return

                        history.append({"role": "user", "content": user_input})

                        # The manager consumes conversation history and the active
                        # plan step to produce a context-aware robot turn.
                        robot_response = manager.generate_turn(history, step)

                        if not robot_response:
                            log("SYSTEM", "No response generated.")
                            action["type"] = "continue"
                            return

                        action["type"] = "speak"
                        action["response"] = robot_response

                    log("SYSTEM", "Waiting for LLM response...")
                    _loop_start_time = time.time()
                    t_process = threading.Thread(target=process_input)
                    t_process.start()

                    # Filler speech overlaps generation but stays on the main
                    # thread for face/viseme compatibility. It is not added to
                    # conversational history.
                    robot_speak(random.choice(gigi.conversation.waiting_options))

                    t_process.join()
                    _loop_end_time = time.time()
                    log(
                        "SYSTEM",
                        "Concurrent processing & filler speech duration: "
                        f"{_loop_end_time - _loop_start_time:.2f} seconds",
                    )

                    if action["type"] == "break":
                        break
                    elif action["type"] == "continue":
                        if action["response"]:
                            robot_speak(action["response"])
                        continue
                    elif action["type"] == "speak":
                        robot_response = action["response"]

                        # Accept either a space or underscore separator and any
                        # letter case. Everything after the marker is control
                        # output rather than student-facing speech.
                        next_step_match = re.search(
                            r"\[NEXT[ _]STEP\]", robot_response, re.IGNORECASE
                        )

                        if next_step_match:
                            log("SYSTEM", "Robot decided to move to next step.")
                            clean_text = robot_response[:next_step_match.start()].strip()
                            if clean_text:
                                robot_speak(clean_text)
                                history.append(
                                    {"role": "assistant", "content": clean_text}
                                )
                            break
                        else:
                            robot_speak(robot_response)
                            history.append(
                                {"role": "assistant", "content": robot_response}
                            )

    # ------------------------------------------------------------------
    # Activity lifecycle cleanup
    # ------------------------------------------------------------------
    finally:
        # Run on normal completion or an exception within activity execution.
        # Presence/running checks accommodate optional hardware components.
        log("STEP", "--- Activity Finished ---")
        print("Cleaning up resources and releasing motors...")
        try:
            if hasattr(gigi, "movement") and gigi.movement:
                gigi.movement.release()
        except Exception as exc:
            print(f"Movement cleanup failed: {exc}")
        try:
            if hasattr(gigi, "vision") and gigi.vision and gigi.vision.running:
                gigi.vision.stop_vision()
        except Exception as exc:
            print(f"Vision cleanup failed: {exc}")
        try:
            if hasattr(gigi, "face") and gigi.face:
                gigi.face.stop_face()
        except Exception as exc:
            print(f"Face cleanup failed: {exc}")
        try:
            gigi.stop_character()
        except Exception as exc:
            print(f"Character cleanup failed: {exc}")
        print("Cleanup done!")


if __name__ == "__main__":
    main()
