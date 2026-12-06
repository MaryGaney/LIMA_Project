"""Public entry points for Gigi's subsystem verification suite.

The verification package exposes diagnostic routines for checking the robot's
camera, motors, gestures, screen, audio output, microphone input, face
functionality, language model (LLM), speech-to-text (STT), and text-to-speech
(TTS). ``run_verification`` provides the suite's orchestration entry point.

This module is a public API facade: it re-exports the implementations from
``gigi.verification.cli`` without wrapping them or changing their signatures,
return values, configuration options, or device-detection behavior. Diagnostic
logic and command-line handling remain in that implementation module.

Dependencies and hardware interactions:
    Importing this package imports ``gigi.verification.cli`` and its dependencies.
    Individual diagnostics may require connected robot hardware, configured
    device drivers, audio or display facilities, or configured speech and
    language-model services. Requirements, side effects, and failure handling
    are defined by each verifier. Hardware diagnostics should be run in a safe
    environment, particularly when testing motor movement or audio playback.

Design rationale:
    Centralized exports give callers a stable package-level import path while
    keeping diagnostic implementations in one place. ``__all__`` explicitly
    identifies the supported public entry points, including the separate STT
    and TTS checks.

Example:
    Import the suite runner or individual diagnostics through the package::

        from gigi.verification import run_verification, test_stt, test_tts

    Refer to each imported callable's documentation for its arguments, return
    value, exceptions, and execution requirements.
"""

# --- Public Diagnostic Entry Points ---

from gigi.verification.cli import (
    run_verification,
    test_camera,
    test_motors,
    test_gestures,
    test_screen,
    test_audio,
    test_mic,
    test_face,
    test_llm,
    test_stt,
    test_tts,
)

# --- Supported Package Exports ---

__all__ = [
    "run_verification",
    "test_camera",
    "test_motors",
    "test_gestures",
    "test_screen",
    "test_audio",
    "test_mic",
    "test_face",
    "test_llm",
    "test_stt",
    "test_tts",
]
