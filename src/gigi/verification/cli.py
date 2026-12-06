"""
Unified subsystem verification and diagnostic CLI for the Gigi robot.

This module provides the ``gigi-verify`` entry point for checking hardware,
expression, perception, and interaction components independently or together.
It is intended for installation diagnostics and basic initialization checks,
not comprehensive hardware qualification or end-to-end behavioral testing.

Architecture and dependencies:
    Hardware checks use the camera discovery helpers and the PCA9685 motor
    controller. Expression checks load gesture definitions, face-rendering
    support, and the speech engine. Perception checks initialize hearing and
    the face database. Interaction checks initialize the LLM client and verify
    that the faster-whisper STT dependency can be imported.

    Dependencies are imported inside individual verifiers so importing this
    CLI module does not itself initialize hardware or require every optional
    subsystem dependency. Executing a verifier may access hardware, load
    configuration or models, or allocate resources through its dependencies.
    Availability therefore depends on the host's devices, drivers, installed
    packages, and Gigi configuration.

Diagnostic scope:
    The camera check attempts to capture one frame from the first discovered
    camera. The motor check accepts simulation mode as a successful outcome.
    Other checks primarily verify imports or initialization; they do not move
    motors, render a face, play or record test audio, transcribe speech, or
    perform an LLM request.

Command-line interface:
    Supply zero or more subsystem names: ``camera``, ``motors``, ``gestures``,
    ``screen``, ``speaker``, ``mic``, ``face``, ``llm``, ``stt``, and ``tts``.
    The default target is ``all``. Including ``all`` selects every registered
    verifier in registry order. ``-h`` / ``--help`` displays argparse help;
    there are no additional diagnostic flags.

    Verification exits with status 0 when all executed checks pass and 1 when
    any check fails. Argument parsing uses argparse's standard exit behavior:
    status 0 for help and status 2 for invalid arguments.

Examples:
    gigi-verify camera
    gigi-verify motors
    gigi-verify screen
    gigi-verify speaker
    gigi-verify mic
    gigi-verify gestures
    gigi-verify face
    gigi-verify stt
    gigi-verify tts
    gigi-verify llm
    gigi-verify camera motors
    gigi-verify all
"""

import sys
import argparse
import logging
from typing import List

logger = logging.getLogger("gigi.verification")


# --- Hardware Verification ---


def test_camera() -> bool:
    """Discover cameras and attempt one capture from the first detected port.

    The capture is released after ``read()`` returns. This check does not
    validate image quality or try additional ports if the first capture fails.

    Args:
        None.

    Returns:
        bool: True if the first detected camera opens and returns a successful
        read with a non-None frame; False otherwise.

    Raises:
        Exception: Dependency import, camera discovery, device access, or frame
            inspection errors propagate to the caller. ``run_verification``
            catches these errors and records a failed check.
    """
    print("\n--- [VERIFY] Camera Subsystem ---")
    from gigi.hardware.camera import find_camera_ports, open_camera

    ports = find_camera_ports()
    print(f"Detected camera ports: {ports}")
    if ports:
        cap = open_camera(ports[0])
        if cap and cap.isOpened():
            ret, frame = cap.read()
            cap.release()
            if ret and frame is not None:
                print(f"[PASS] Successfully captured frame: shape {frame.shape}")
                return True
    print("[FAIL] Could not capture frame from any camera.")
    return False


def test_motors() -> bool:
    """Initialize the PCA9685 controller and report motor calibration.

    Hardware availability is determined by the controller. Simulation mode is
    explicitly accepted as a successful check, allowing diagnostics on hosts
    without an accessible I2C bus. No movement command is issued.

    Args:
        None.

    Returns:
        bool: True after successful initialization and calibration reporting,
        whether hardware is available or the controller uses simulation mode.

    Raises:
        Exception: Import, controller initialization, calibration loading, or
            reporting errors propagate to the caller.
    """
    print("\n--- [VERIFY] Motor / PCA9685 Subsystem ---")
    from gigi.hardware.motors import PCA9685Controller
    from gigi.hardware.calibration import load_motor_calibration

    motors = PCA9685Controller()
    calib = load_motor_calibration()
    print(f"Loaded calibration for {len(calib)} motors: {list(calib.keys())}")
    print(f"Hardware available: {motors.is_hardware_available}")
    if motors.is_hardware_available:
        print("[PASS] PCA9685 I2C communication verified.")
        return True
    else:
        print("[INFO] Running in simulation mode (I2C bus not opened).")
        return True


# --- Expression Verification ---


def test_gestures() -> bool:
    """List basic gestures and initialize the movement subsystem.

    This checks movement initialization, not the execution or physical
    correctness of any gesture.

    Args:
        None.

    Returns:
        bool: True if ``Movement`` initializes; False if initialization raises
        an exception, which is printed as a diagnostic.

    Raises:
        Exception: Errors importing movement or gesture definitions, or listing
            those definitions, propagate to the caller.
    """
    print("\n--- [VERIFY] Gestures Subsystem ---")
    from gigi.expression.movement import Movement
    from gigi.expression.gesture_definitions import BASIC_GESTURES

    print(f"Available gestures: {list(BASIC_GESTURES.keys())}")
    try:
        m = Movement()
        print("[PASS] Movement kinematics initialized successfully.")
        return True
    except Exception as e:
        print(f"[FAIL] Error initializing movement: {e}")
        return False


def test_screen() -> bool:
    """List configured characters and import face-rendering support.

    The ``Face`` class is imported but not instantiated. A successful result
    establishes module availability, not a functioning display or rendered
    output.

    Args:
        None.

    Returns:
        bool: True if the face-display import succeeds; False if it raises an
        exception, which is printed as a diagnostic.

    Raises:
        Exception: Errors importing or listing character definitions propagate
            to the caller.
    """
    print("\n--- [VERIFY] Screen / Display Subsystem ---")
    from gigi.expression.face_definitions import CHARACTERS

    print(f"Configured characters: {list(CHARACTERS.keys())}")
    try:
        from gigi.expression.face_display import Face

        print("[PASS] Face rendering module loaded successfully.")
        return True
    except Exception as e:
        print(f"[FAIL] Error loading face display: {e}")
        return False


def test_audio() -> bool:
    """Initialize the speech engine for the ``speaker`` CLI target.

    Reports the engine's sample rate without synthesizing or playing audio.
    Speaker connectivity and audible output are not tested.

    Args:
        None.

    Returns:
        bool: True if the speech engine initializes and its sample rate can be
        reported; False if an exception occurs.

    Raises:
        No subsystem exceptions intentionally propagate: import,
        initialization, and sample-rate reporting errors are caught and
        printed.
    """
    print("\n--- [VERIFY] Audio / Speaker Subsystem ---")
    try:
        from gigi.expression.speech import Speech

        speech = Speech()
        print(f"[PASS] Speech synthesis engine loaded (sample rate: {speech.sample_rate}).")
        return True
    except Exception as e:
        print(f"[FAIL] Speech engine failure: {e}")
        return False


# --- Perception Verification ---


def test_mic() -> bool:
    """Initialize the hearing pipeline without explicitly recording audio.

    Resource allocation and device selection are delegated to ``Hearing``.
    This check does not measure microphone input quality.

    Args:
        None.

    Returns:
        bool: True if the hearing pipeline initializes; False if importing or
        constructing it raises an exception.

    Raises:
        No subsystem exceptions intentionally propagate: import and
        initialization errors are caught and printed.
    """
    print("\n--- [VERIFY] Microphone / Hearing Subsystem ---")
    try:
        from gigi.perception.hearing import Hearing

        hearing = Hearing()
        print("[PASS] Audio capture & hearing pipeline initialized.")
        return True
    except Exception as e:
        print(f"[FAIL] Hearing initialization failure: {e}")
        return False


def test_face() -> bool:
    """Import vision helpers and load the face database.

    Reports the number of registered names. An empty database is valid.
    ``EmotionDetector`` is imported but not instantiated, and no recognition
    or emotion inference is performed.

    Args:
        None.

    Returns:
        bool: True if the helper imports, database initialization, and name
        count succeed; False if any of those steps raises an exception.

    Raises:
        No subsystem exceptions intentionally propagate: vision helper and
        database errors are caught and printed.
    """
    print("\n--- [VERIFY] Face Recognition & Vision Subsystem ---")
    try:
        from gigi.perception.vision_helper import FaceDatabase, EmotionDetector

        db = FaceDatabase()
        print(f"[PASS] Face database loaded ({len(db.known_names)} registered faces).")
        return True
    except Exception as e:
        print(f"[FAIL] Vision / Face database failure: {e}")
        return False


# --- AI and Speech Service Verification ---


def test_llm() -> bool:
    """Initialize the LLM client and report its endpoint and model.

    This is a configuration and initialization check. It does not send a
    request or independently establish server or model availability.

    Args:
        None.

    Returns:
        bool: True if client initialization and configuration reporting
        succeed; False if an exception occurs.

    Raises:
        No subsystem exceptions intentionally propagate: import,
        initialization, and configuration reporting errors are caught and
        printed.
    """
    print("\n--- [VERIFY] LLM Subsystem ---")
    try:
        from gigi.interaction.llm.client import LLMClient

        client = LLMClient()
        print(f"[PASS] LLM client initialized for: {client.base_url} (model: {client.model})")
        return True
    except Exception as e:
        print(f"[FAIL] LLM client configuration error: {e}")
        return False


def test_stt() -> bool:
    """Verify that the faster-whisper model class can be imported.

    No model is instantiated or downloaded, and no transcription is attempted.
    This checks dependency availability rather than STT inference readiness.

    Args:
        None.

    Returns:
        bool: True if ``WhisperModel`` imports successfully; False if the
        import raises an exception.

    Raises:
        No dependency exceptions intentionally propagate: import errors are
        caught and printed.
    """
    print("\n--- [VERIFY] Speech-to-Text (STT) Subsystem ---")
    try:
        from faster_whisper import WhisperModel

        print("[PASS] faster_whisper module available.")
        return True
    except Exception as e:
        print(f"[FAIL] Speech-to-Text dependency error: {e}")
        return False


def test_tts() -> bool:
    """Initialize the text-to-speech engine and report its sample rate.

    Like the ``speaker`` check, this constructs ``Speech`` without synthesizing
    or playing audio. The two CLI targets retain separate diagnostic labels.

    Args:
        None.

    Returns:
        bool: True if engine initialization and sample-rate reporting succeed;
        False if an exception occurs.

    Raises:
        No subsystem exceptions intentionally propagate: import,
        initialization, and sample-rate reporting errors are caught and
        printed.
    """
    print("\n--- [VERIFY] Text-to-Speech (TTS) Subsystem ---")
    try:
        from gigi.expression.speech import Speech

        speech = Speech()
        print(f"[PASS] Text-to-Speech engine initialized (sample rate: {speech.sample_rate}).")
        return True
    except Exception as e:
        print(f"[FAIL] Text-to-Speech engine error: {e}")
        return False


# --- Verifier Registry and Orchestration ---


# Registry insertion order determines execution and summary order for "all".
# Keep "speaker" mapped to test_audio for compatibility with the public CLI.
VERIFIERS: dict[str, "Callable[[], bool]"] = {
    "camera": test_camera,
    "motors": test_motors,
    "gestures": test_gestures,
    "screen": test_screen,
    "speaker": test_audio,
    "mic": test_mic,
    "face": test_face,
    "llm": test_llm,
    "stt": test_stt,
    "tts": test_tts,
}


def run_verification(targets: List[str]) -> bool:
    """Run selected subsystem checks and print an aggregate summary.

    Checks execute sequentially. An exception from one verifier is recorded as
    a failure without preventing subsequent checks from running.

    Args:
        targets: Subsystem names to execute. Including ``"all"`` selects every
            registered verifier once, in registry order. Otherwise, recognized
            names run in input order and unrecognized names are ignored.
            Repeated names execute repeatedly but share one summary entry,
            whose value is the most recent result.

    Returns:
        bool: True if every recorded result is successful. An empty list, or
        a list containing only unrecognized names, produces an empty summary
        and returns True.

    Raises:
        TypeError: If ``targets`` does not support the membership and iteration
            operations required of the documented list input. Exceptions
            raised by individual verifiers are caught and reported.

    Examples:
        >>> success = run_verification(["camera", "motors"])
        >>> success = run_verification(["all"])
    """
    results: dict[str, bool] = {}
    if "all" in targets:
        to_run = list(VERIFIERS.keys())
    else:
        to_run = [t for t in targets if t in VERIFIERS]

    for name in to_run:
        try:
            results[name] = VERIFIERS[name]()
        except Exception as e:
            print(f"[ERROR] Subsystem '{name}' threw an uncaught exception: {e}")
            results[name] = False

    print("\n==========================================")
    print("       GIGI VERIFICATION SUMMARY          ")
    print("==========================================")
    all_passed = True
    for name, success in results.items():
        status = "PASSED" if success else "FAILED"
        print(f"  {name.upper():<12} : {status}")
        if not success:
            all_passed = False
    print("==========================================")
    return all_passed


# --- Command-Line Entry Point ---


def main() -> None:
    """Parse command-line targets, run diagnostics, and exit with a status.

    Arguments are read from ``sys.argv``. The positional ``subsystem`` argument
    accepts zero or more of the documented choices and defaults to ``all``.
    Argparse provides the standard ``-h`` / ``--help`` option.

    Args:
        None.

    Returns:
        None: This entry point terminates through ``sys.exit`` rather than
        returning normally.

    Raises:
        SystemExit: Status 0 if verification succeeds, status 1 if any executed
            check fails, or argparse's status 0 for help and 2 for argument
            errors.

    Examples:
        Run from a shell with ``gigi-verify all`` or
        ``gigi-verify camera motors``.
    """
    parser = argparse.ArgumentParser(description="Gigi Robot Hardware & AI Subsystem Verification")
    parser.add_argument(
        "subsystem",
        nargs="*",
        default=["all"],
        choices=["all", "camera", "motors", "gestures", "screen", "speaker", "mic", "face", "llm", "stt", "tts"],
        help="Subsystem(s) to verify (default: all)",
    )
    args = parser.parse_args()
    success = run_verification(args.subsystem)
    sys.exit(0 if success else 1)


if __name__ == "__main__":
    main()
