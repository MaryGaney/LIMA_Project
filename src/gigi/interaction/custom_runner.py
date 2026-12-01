"""
Run JSON-defined state-machine interactions through the Gigi robot framework.

This module bridges activities authored by the mobile app (or written manually)
and :class:`gigi.core.robot.Character`. Each state executes its actions in order,
then evaluates its transitions in order to select the next state. State variables
persist throughout the interaction and connect speech recognition, vision, LLM
responses, and activity-specific evaluation logic.

Architecture and dependencies
-----------------------------
``PROJECT_ROOT`` and ``ASSETS_DIR`` come from ``gigi.core.config`` and determine
log and activity locations. ``Character`` provides speech/viseme playback,
movement, face displays, hearing, vision, and conversation services. Hardware,
audio, camera, display, and model dependencies are managed by those framework
components rather than initialized directly here. Optional components are
checked before use; vision and LLM actions have explicit simulation fallbacks.
Execution is synchronous so actions and transitions retain their declared order.

JSON configuration
------------------
The configuration is a JSON object with these fields:

* ``interaction_title``: Optional title used in the startup log.
* ``variables``: Optional dictionary of initial state variables.
* ``states``: Dictionary mapping state names to state objects.

Each state contains an optional ``actions`` list and an optional ``transitions``
list. Supported action objects use the following fields:

* ``speak``: ``text`` with optional ``{variable}`` placeholders, ``movement``,
  ``expression``, and ``image``.
* ``listen``: ``variable`` for the recognized text and ``timeout`` (default 10).
* ``vision``: ``mode``, ``target``, ``variable``, and ``timeout`` (default 8).
  ``look_for_gesture`` searches for the target gesture; other modes request
  face attention. The face branch records success after the request returns.
* ``llm``: ``system_prompt``, ``user_prompt`` with variable placeholders, and
  ``variable`` for the stripped response.
* ``evaluate``: ``expression``, executed as Python statements against the state
  variable dictionary.
* ``display``: ``display_type`` (``image`` or ``expression``) and ``value``.

Each transition contains ``target`` and an optional Python ``condition``.
The first transition with a truthy evaluated condition is selected; a missing
or falsey condition makes that transition unconditional. Evaluation errors are
logged and later transitions are considered. The initial state is ``welcome``
when present, otherwise the first declared state. The reserved target ``exit``
ends execution without executing a state of that name. A missing state or no
matching transition also ends execution.

Security and lifecycle
----------------------
Configurations must be trusted: ``evaluate`` actions use ``exec`` and transition
conditions use ``eval`` with normal Python builtins available. Neither operation
is sandboxed. JSON parsing does not itself execute these expressions, but running
the loaded activity does.

Logs are written to ``PROJECT_ROOT/logs/interaction``. A timestamped log path is
created at import time. File-write failures during logging are intentionally
ignored; directory-creation errors are not. Once the state loop begins, robot
cleanup is attempted in a ``finally`` block, including on action failures. Cleanup
calls execute sequentially, so a cleanup exception can prevent later calls.

Examples
--------
Run an activity folder, an absolute folder path, or a JSON file::

    python custom_runner.py my_activity
    python custom_runner.py /path/to/my_activity/custom_interaction.json

A minimal configuration::

    {
        "interaction_title": "Greeting",
        "variables": {"name": "friend"},
        "states": {
            "welcome": {
                "actions": [
                    {"type": "speak", "text": "Hello, {name}!"}
                ],
                "transitions": [{"target": "exit"}]
            }
        }
    }
"""

import os
import re
import sys
import json
import time
import datetime
import random
from typing import Optional, Dict, Any

from gigi.core.robot import Character
from gigi.core.config import PROJECT_ROOT, ASSETS_DIR

SAFE_BUILTINS = {
    "abs": abs,
    "all": all,
    "any": any,
    "bool": bool,
    "dict": dict,
    "enumerate": enumerate,
    "float": float,
    "int": int,
    "len": len,
    "list": list,
    "max": max,
    "min": min,
    "range": range,
    "round": round,
    "set": set,
    "sorted": sorted,
    "str": str,
    "sum": sum,
    "tuple": tuple,
    "zip": zip,
    "True": True,
    "False": False,
    "None": None,
}

# ------------------------------------------------------------------
# Logging configuration and output
# ------------------------------------------------------------------
# Retain import-time initialization so all calls share this module's log file.
log_dir = str(PROJECT_ROOT / "logs" / "interaction")
os.makedirs(log_dir, exist_ok=True)
timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
log_filename = os.path.join(log_dir, f"custom_interaction_{timestamp}.txt")


def log(source: str, message: str, terminal: bool = True) -> None:
    """Append a timestamped event to the log and optionally print it.

    File-write exceptions are suppressed so a logging failure does not interrupt
    an activity. Terminal output uses a readable prefix for known event sources.

    Args:
        source: Event category, conventionally ROBOT, USER, SYSTEM, or STATE.
        message: Message to record.
        terminal: Whether to also print the message to standard output.

    Returns:
        None.

    Raises:
        OSError: If terminal output fails; file-write errors are suppressed.

    Examples:
        >>> log("SYSTEM", "Activity started", terminal=False)
    """
    now = datetime.datetime.now().strftime("%H:%M:%S")
    entry = f"[{now}] [{source}] {message}"
    try:
        with open(log_filename, "a", encoding="utf-8") as f:
            f.write(entry + "\n")
    except Exception:
        pass
    if terminal:
        prefix = {
            "ROBOT": "\n[ROBOT]",
            "USER": "\n[USER]",
            "SYSTEM": "\n[System]",
            "STATE": "\n>>>"
        }.get(source, "\n")
        print(f"{prefix}: {message}")


# ------------------------------------------------------------------
# Text preparation and media lookup
# ------------------------------------------------------------------
def strip_nonverbals(text: str) -> str:
    """Remove bracketed non-verbal cues from text intended for speech.

    Nonempty square-bracketed spans, such as ``[smile]``, are removed. Runs of
    literal spaces are collapsed, and surrounding whitespace is stripped.
    Other internal whitespace, such as newlines, is preserved.

    Args:
        text: Speech text that may contain non-verbal cues.

    Returns:
        Text without nonempty bracketed cues or redundant literal spaces.

    Raises:
        TypeError: If text is not a string accepted by the regular expression.

    Examples:
        >>> strip_nonverbals("Hello [smile]  there!")
        'Hello there!'
    """
    clean = re.sub(r"\[([^\]]+)\]", "", text).strip()
    return re.sub(r" {2,}", " ", clean).strip()


def find_file_in_dir(
    directory: str,
    filename: str,
    extensions: Optional[list[str]] = None
) -> Optional[str]:
    """Find the first recursive media match by case-insensitive filename stem.

    The requested filename's directory and extension are ignored. Matches use
    the basename without its final extension. If provided and nonempty,
    ``extensions`` restricts matches using lowercase file extensions. Traversal
    order is the order supplied by ``os.walk``; duplicate stems are not ranked.

    Args:
        directory: Root directory to search recursively.
        filename: Filename or path whose basename stem identifies the media.
        extensions: Allowed lowercase extensions including the leading dot,
            such as ``[".png", ".jpg"]``. None or an empty list allows all types.

    Returns:
        The first matching path, with backslashes replaced by forward slashes,
        or None if the directory is absent or no match is found.

    Raises:
        TypeError: If directory or filename is not a supported path value.

    Examples:
        >>> find_file_in_dir("assets", "greeting.png", [".png", ".jpg"])
        # Returns a matching media path, or None.
    """
    if not os.path.isdir(directory):
        return None
    base_name = os.path.splitext(os.path.basename(filename))[0].lower()
    for root, _, files in os.walk(directory):
        for file in files:
            file_base, file_ext = os.path.splitext(file)
            if file_base.lower() == base_name:
                if not extensions or file_ext.lower() in extensions:
                    return os.path.join(root, file).replace("\\", "/")
    return None


def interpolate_vars(text: str, state_vars: Dict[str, Any]) -> str:
    """Substitute ``{variable}`` placeholders using the current state variables.

    Placeholder names match the regular expression ``\\w+``. Values are converted
    to strings, unknown placeholders remain unchanged, and substitutions are
    performed once rather than recursively. The input text is also converted
    to a string before matching.

    Args:
        text: Template text containing optional variable placeholders.
        state_vars: Mapping from variable names to their current values.

    Returns:
        The template with known placeholders replaced by stringified values.

    Raises:
        AttributeError: If state_vars does not provide a ``get`` method.
        Exception: If converting the template or a substituted value to a
            string raises an exception.

    Examples:
        >>> interpolate_vars("Hello, {name}! Score: {score}", {"name": "Ada"})
        'Hello, Ada! Score: {score}'
    """
    def _rep(m: re.Match[str]) -> str:
        """Return a variable value or preserve the unmatched placeholder.

        Args:
            m: Regular-expression match containing the variable name in group 1.

        Returns:
            The stringified value, or the original placeholder if absent.

        Raises:
            Exception: If dictionary lookup or value string conversion fails.
        """
        var_name = m.group(1)
        return str(state_vars.get(var_name, m.group(0)))
    return re.sub(r"\{(\w+)\}", _rep, str(text))


# ------------------------------------------------------------------
# Command-line driver and robot lifecycle
# ------------------------------------------------------------------
def main() -> None:
    """Load an activity, execute its state machine, and clean up the robot.

    Reads the activity target from ``sys.argv[1]``. Relative folders are first
    resolved under ``ASSETS_DIR``, then under ``PROJECT_ROOT/Assets`` if the
    initial path does not exist. The preferred configuration filename is
    ``custom_interaction.json``; otherwise the first directory entry ending in
    ``.json`` is used. A target that is itself a file is also supported.

    Actions execute sequentially and can update the shared variable dictionary.
    Transitions execute afterward and the first matching target wins. There is
    no loop limit: an activity must eventually transition to ``exit`` or reach
    another termination condition.

    Args:
        None. The activity target is supplied through the command line.

    Returns:
        None.

    Raises:
        SystemExit: With status 1 when the target argument or configuration
            location is missing.
        OSError: If reading the configuration fails.
        json.JSONDecodeError: If the configuration is not valid JSON.
        Exception: If configuration structure, robot initialization, an
            unhandled action, or cleanup fails. Evaluation and transition
            expression errors are caught and logged locally.

    Examples:
        From a shell::

            python custom_runner.py my_activity
    """
    if len(sys.argv) < 2:
        print("Usage: python custom_runner.py <folder_name_or_path>")
        sys.exit(1)

    # Resolve packaged activities while retaining direct-file invocation.
    target = sys.argv[1]
    gigi_dir = str(PROJECT_ROOT)
    activity_dir = os.path.join(str(ASSETS_DIR), target) if not os.path.isabs(target) else target

    if not os.path.exists(activity_dir):
        # Fallback to the legacy Assets folder.
        activity_dir = os.path.join(gigi_dir, "Assets", target)

    json_path = os.path.join(activity_dir, "custom_interaction.json")
    if not os.path.exists(json_path):
        # Preserve directory listing order when selecting an alternate JSON file.
        if os.path.isdir(activity_dir):
            json_files = [f for f in os.listdir(activity_dir) if f.endswith('.json')]
            if json_files:
                json_path = os.path.join(activity_dir, json_files[0])
            else:
                print(f"Error: No .json configuration file found in '{activity_dir}'.")
                sys.exit(1)
        elif os.path.isfile(target):
            json_path = target
            activity_dir = os.path.dirname(target)
        else:
            print(f"Error: Interaction folder '{activity_dir}' does not exist.")
            sys.exit(1)

    with open(json_path, "r", encoding="utf-8") as f:
        config = json.load(f)

    log("SYSTEM", f"Loaded custom interaction: {config.get('interaction_title', '?')}")

    # Character owns subsystem initialization and device detection.
    gigi = Character(activity="custom_interaction")
    gigi.show_camera_feed = False

    # --------------------------------------------------------------
    # Robot action adapters
    # --------------------------------------------------------------
    def robot_speak(
        text: str,
        image: Optional[str] = None,
        movement: Optional[str] = None,
        expression: Optional[str] = None
    ) -> None:
        """Speak text with optional coordinated face, image, and movement output.

        Non-verbal tags are logged but removed before speech. Text is split at
        sentence-ending punctuation followed by whitespace. With an image, only
        the first sentence supplies image data, movement is set to ``home``,
        and face restoration is deferred until the final sentence. Without an
        image, the requested movement is used, or ``home`` on the final sentence.

        Args:
            text: Text to log and speak.
            image: Optional resolved image path.
            movement: Optional movement identifier used when no image is set.
            expression: Optional face sequence to run before speaking.

        Returns:
            None.

        Raises:
            Exception: If text preparation or a robot subsystem call fails.
        """
        log("ROBOT", text)
        clean = strip_nonverbals(text)
        if not clean:
            return

        if expression and hasattr(gigi, "face") and gigi.face:
            gigi.face.run_sequence(expression)

        sentences = re.split(r'(?<=[.!?])\s+', clean)
        for idx, sentence in enumerate(sentences):
            if not sentence.strip():
                continue
            viseme_data = {'text': sentence, 'file': None}
            if image:
                image_data = {'filename': image, 'duration': 6.0} if idx == 0 else None
                move_data = "home"
                restore = (idx == len(sentences) - 1)
            else:
                image_data = None
                move_data = movement or ("home" if idx == len(sentences) - 1 else None)
                restore = True

            gigi.run_character(
                viseme_data=viseme_data,
                movement_data=move_data,
                image_data=image_data,
                restore_face=restore
            )

    def robot_listen(timeout: float = 10.0) -> str:
        """Collect the latest recognized utterance during a listening window.

        Existing hearing texts are cleared before listening. Face guidance marks
        the listening phase and is cleared after normal completion. If hearing
        is unavailable or records no text, a sentinel string is returned.

        Args:
            timeout: Listening timeout passed to Character, in seconds.

        Returns:
            The latest recognized text, or ``"[no response]"`` if none exists.

        Raises:
            Exception: If a robot subsystem call fails. Face guidance is not
                reset locally when such a call raises.
        """
        print("\n[Listening...]")
        try:
            if hasattr(gigi, "face") and gigi.face:
                gigi.face.guidance = "speak"
            if hasattr(gigi, "hearing") and gigi.hearing:
                gigi.hearing.texts = []
                gigi.run_character(movement_data="home")
                gigi.listen_backchannel(timeout=timeout, show_camera_feed=False)
        finally:
            if hasattr(gigi, "face") and gigi.face:
                gigi.face.guidance = None

        if hasattr(gigi, "hearing") and gigi.hearing and gigi.hearing.texts:
            heard = gigi.hearing.texts[-1]
            log("USER", heard)
            return heard

        print("[STT complete - No voice heard or timeout]")
        return "[no response]"

    # --------------------------------------------------------------
    # State-machine execution
    # --------------------------------------------------------------
    state_vars = config.get("variables", {})
    states = config.get("states", {})

    # JSON object insertion order determines the fallback initial state.
    current_state_name = "welcome" if "welcome" in states else next(iter(states.keys()), "exit")

    try:
        while current_state_name != "exit":
            log("STATE", f"--- Entering State: {current_state_name} ---")
            state = states.get(current_state_name)
            if not state:
                log("SYSTEM", f"Error: State '{current_state_name}' not defined. Exiting.")
                break

            # Complete all actions before evaluating any outgoing transition.
            actions = state.get("actions", [])
            for action in actions:
                action_type = action.get("type")

                if action_type == "speak":
                    raw_text = action.get("text", "")
                    text = interpolate_vars(raw_text, state_vars)
                    movement = action.get("movement")
                    expression = action.get("expression")
                    image_ref = action.get("image")
                    image = None
                    if image_ref:
                        image = find_file_in_dir(activity_dir, image_ref, extensions=['.png', '.jpg', '.jpeg'])
                    robot_speak(text, image, movement, expression)
                    time.sleep(0.5)

                elif action_type == "listen":
                    var_name = action.get("variable")
                    timeout = action.get("timeout", 10)
                    user_input = robot_listen(timeout)
                    if var_name:
                        state_vars[var_name] = user_input

                elif action_type == "vision":
                    mode = action.get("mode")
                    target = action.get("target")
                    var_name = action.get("variable")
                    timeout = action.get("timeout", 8)

                    found = False
                    if hasattr(gigi, "vision") and gigi.vision:
                        gigi.vision.run_vision(show_window=False)
                        if mode == "look_for_gesture":
                            print(f"[Vision] Scanning for gesture: {target}...")
                            res = gigi.vision.look_for(what={"gesture": target}, timeout=float(timeout))
                            found = bool(res and res.get("found"))
                        else:
                            print(f"[Vision] Scanning for face...")
                            gigi.lookat_something(what="face", timeout=float(timeout))
                            # This branch records request completion, not a
                            # separately inspected face-detection result.
                            found = True
                        gigi.vision.stop_vision()
                    else:
                        print(f"[Vision Simulation] Simulating success for mode: {mode}")
                        found = True
                        time.sleep(1.0)

                    if var_name:
                        state_vars[var_name] = found

                elif action_type == "llm":
                    sys_prompt = action.get("system_prompt", "You are an educational robot assistant.")
                    raw_user_prompt = action.get("user_prompt", "")
                    user_prompt = interpolate_vars(raw_user_prompt, state_vars)
                    var_name = action.get("variable")

                    log("SYSTEM", f"Calling LLM...")
                    if hasattr(gigi, "conversation") and gigi.conversation:
                        response = gigi.conversation.get_response(system_prompt=sys_prompt, user_prompt=user_prompt)
                    else:
                        response = "That is very interesting!"
                    log("SYSTEM", f"LLM reply: '{response.strip()}'")
                    if var_name:
                        state_vars[var_name] = response.strip()

                elif action_type == "evaluate":
                    expression = action.get("expression", "")
                    try:
                        # Trusted activity statements may update shared locals.
                        # Empty globals do not disable Python builtins.
                        exec(expression, {'__builtins__': SAFE_BUILTINS, 'random': random}, state_vars)
                        print(f"[Evaluate] Executed '{expression}'. Vars: {state_vars}")
                    except Exception as eval_err:
                        log("SYSTEM", f"Evaluation error for '{expression}': {eval_err}")

                elif action_type == "display":
                    disp_type = action.get("display_type")
                    val = action.get("value")
                    if disp_type == "image":
                        image_path = find_file_in_dir(activity_dir, val, extensions=['.png', '.jpg', '.jpeg']) if val else None
                        if hasattr(gigi, "face") and gigi.face and image_path:
                            gigi.face.display_image_file(image_path)
                    elif disp_type == "expression":
                        if hasattr(gigi, "face") and gigi.face and val:
                            gigi.face.run_sequence(val)

            # Transitions are priority-ordered: the first match wins. Place an
            # unconditional fallback last to avoid masking later conditions.
            transitions = state.get("transitions", [])
            next_state_name = None
            for trans in transitions:
                condition = trans.get("condition")
                target = trans.get("target")

                if not condition:
                    next_state_name = target
                    break
                else:
                    try:
                        # Conditions read the same locals updated by actions.
                        # This is unrestricted Python evaluation, not a sandbox.
                        cond_val = eval(condition, {'__builtins__': SAFE_BUILTINS, 'random': random}, state_vars)
                        if cond_val:
                            next_state_name = target
                            break
                    except Exception as cond_err:
                        log("SYSTEM", f"Condition eval error for '{condition}': {cond_err}")

            if not next_state_name:
                log("SYSTEM", "Warning: No transition matched. Exiting interaction loop.")
                break

            current_state_name = next_state_name
            time.sleep(0.5)

    finally:
        # Preserve the framework's shutdown order on normal exit or failure.
        log("STATE", "--- Custom Interaction Finished ---")
        print("Cleaning up resources...")
        try:
            if hasattr(gigi, "movement") and gigi.movement:
                gigi.movement.release()
        except Exception as cleanup_err:
            log("SYSTEM", f"Movement cleanup error: {cleanup_err}", terminal=False)
        try:
            if hasattr(gigi, "vision") and gigi.vision and gigi.vision.running:
                gigi.vision.stop_vision()
        except Exception as cleanup_err:
            log("SYSTEM", f"Vision cleanup error: {cleanup_err}", terminal=False)
        try:
            if hasattr(gigi, "face") and gigi.face:
                gigi.face.stop_face()
        except Exception as cleanup_err:
            log("SYSTEM", f"Face cleanup error: {cleanup_err}", terminal=False)
        try:
            gigi.stop_character()
        except Exception as cleanup_err:
            log("SYSTEM", f"Character cleanup error: {cleanup_err}", terminal=False)
        print("Cleanup done!")


# ------------------------------------------------------------------
# Script entry point
# ------------------------------------------------------------------
if __name__ == "__main__":
    main()
