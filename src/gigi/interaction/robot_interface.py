"""
Adapt the activity pipeline to the robot's speech, hearing, and vision systems.

``RobotInterface`` provides a small, synchronous API for text-to-speech (TTS),
speech-to-text (STT), and camera-based student context. Activity code can use
these capabilities without managing the individual perception and expression
components directly.

Dependencies and hardware
------------------------
The adapter depends on ``gigi.expression.speech.Speech``,
``gigi.perception.hearing.Hearing``, and ``gigi.perception.vision.Vision``.
Their implementations manage the underlying TTS/STT services, audio devices,
camera, and perception models. Those components must be configured for the
deployment environment; this module does not select devices, install models,
or configure credentials. Python 3.10 or newer is required.

Design and integration
----------------------
An optional character supplies existing capability instances, allowing this
adapter to share the robot framework's configured components rather than
always constructing replacements (BUG-261007-23). Missing or false-valued
capabilities fall back to newly constructed components.

Vision startup includes a bounded wait for the first camera frame. Speaking
can temporarily disable selected vision processing tasks to reduce concurrent
work. Listening delegates to the hearing component's blocking operation.
Vision context is a best-effort snapshot of cached face information, suitable
for inclusion in an LLM prompt.

Square-bracketed nonverbal cues are removed from speech text, except for
recognized system-tag prefixes. This adapter does not execute gestures or
other nonverbal actions. It also does not provide additional synchronization
around shared components; callers must coordinate concurrent access.

Example:
    >>> robot = RobotInterface()  # Requires configured robot dependencies.
    >>> robot.start()
    >>> try:
    ...     robot.speak("Hello! [smile]")
    ...     answer = robot.listen()
    ...     context = robot.get_vision_context()
    ... finally:
    ...     robot.stop()
"""

import os
import re
import time
from typing import Any

from gigi.core.config import VIRTUAL_ROBOT

if VIRTUAL_ROBOT:
    from gigi.virtual.vision import VirtualVision as Vision
    from gigi.virtual.hearing import VirtualHearing as Hearing
    from gigi.virtual.speech import make_speech as Speech
else:
    from gigi.perception.vision import Vision
    from gigi.perception.hearing import Hearing
    from gigi.expression.speech import Speech


# ----------------------------------------------------------------------
# Unified physical capability adapter
# ----------------------------------------------------------------------


class RobotInterface:
    """Connect activity code to speech, hearing, and camera perception.

    The adapter either reuses capabilities from an injected character or
    constructs its own. In standalone mode, vision is marked as robot vision
    and configured with default processing values, and speech is assigned the
    ``educational_activity`` activity. Injected-character mode leaves those
    settings unchanged, including for any fallback components it constructs.

    Attributes:
        pause_vision_during_speech (bool): Whether speaking temporarily disables
            face detection, face recognition, emotion, and gesture processing.
        character (Any | None): Character supplied by the caller, if any.
        vision (Vision): Camera and perception capability, or an injected
            object implementing the same methods and face-cache interface.
        speech (Speech): TTS capability, or a compatible injected object.
        hearing (Hearing): STT capability, or a compatible injected object.

    Note:
        Capability instances may be shared with a character. Calling ``stop``
        shuts down the selected vision instance even when it was injected.
        Speech restores the adapter's default vision processing values on
        normal completion, not the settings that preceded the call.

    Example:
        >>> robot = RobotInterface(character=character)
        >>> robot.speak("Let's begin. [wave hands]")
    """

    # ------------------------------------------------------------------
    # Initialization
    # ------------------------------------------------------------------

    def __init__(
        self,
        pause_vision_during_speech: bool = True,
        child_voice: bool = True,
        character: Any | None = None,
    ) -> None:
        """Select or construct the robot's physical capability components.

        Args:
            pause_vision_during_speech: Disable selected vision processing
                tasks while speech is running when True.
            child_voice: Select the child-voice option for newly constructed
                speech components. Existing injected speech is not modified.
            character: Optional object exposing ``vision``, ``speech``, and
                ``hearing`` attributes. Each absent or false-valued attribute
                independently falls back to a new component.

        Returns:
            None.

        Raises:
            Exception: Component construction or standalone configuration
                errors propagate from the underlying implementations.
        """
        self.pause_vision_during_speech = pause_vision_during_speech
        self.character = character

        if character is not None:
            # Reuse character capabilities independently (BUG-261007-23).
            # Preserve the existing truth-value-based fallback behavior.
            self.vision = getattr(character, "vision", None) or Vision(None, auto_start=False)
            self.speech = getattr(character, "speech", None) or Speech(languages="en", child=child_voice)
            self.hearing = getattr(character, "hearing", None) or Hearing(verbose=False)
        else:
            # Standalone vision is constructed without starting the camera.
            self.vision = Vision(None, auto_start=False)
            self.vision.is_robot = True
            self.vision.set_processing_flags({
                "face_detection":   2.0,
                "face_recognition": 2.0,
                "emotion":          2.0,
                "gesture":          5.0,
            })

            # Apply standalone activity defaults only to newly owned speech.
            self.speech = Speech(languages="en", child=child_voice)
            self.speech.set_activity("educational_activity")

            self.hearing = Hearing(verbose=False)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self) -> None:
        """Start vision and briefly wait for a camera frame.

        After requesting vision startup, poll up to 15 times with a 0.2-second
        delay between unsuccessful checks. The approximately three-second
        polling budget does not include time spent in backend calls.

        Returns:
            None. Exhausting the polling budget is not treated as an error;
            the readiness message is printed even if no frame was obtained.

        Raises:
            Exception: Errors from vision startup or frame retrieval propagate.
        """
        print("[RobotInterface] Starting vision system…")
        self.vision.run_vision()

        # Bound the first-frame wait so unavailable camera frames do not
        # cause an indefinite polling loop.
        for _ in range(15):
            if self.vision.get_latest_frame() is not None:
                break
            time.sleep(0.2)

        print("[RobotInterface] Ready.")

    def stop(self) -> None:
        """Stop vision and release its resources.

        Speech and hearing are not explicitly stopped by this method.
        The selected vision instance is stopped whether owned or injected.

        Returns:
            None.

        Raises:
            Exception: Errors from vision shutdown or cleanup propagate.
                Cleanup is reached only if ``stop_vision`` succeeds.
        """
        print("[RobotInterface] Shutting down…")
        self.vision.stop_vision()
        self.vision.cleanup()

    # ------------------------------------------------------------------
    # Speaking
    # ------------------------------------------------------------------

    def speak(self, text: str) -> None:
        """Speak text after removing bracketed nonverbal cues.

        Cues such as ``[smile]`` and ``[wave hands]`` are removed, not executed.
        Bracketed content whose case-insensitive prefix is ``STRATEGY`` or
        ``NEXT_STEP`` is retained and may therefore reach the TTS backend.

        Args:
            text: Text to process and speak. An empty or cue-only result
                skips the TTS call.

        Returns:
            None.

        Raises:
            TypeError: If text cannot be processed as a string by the regular
                expression helper.
            Exception: Vision configuration or TTS backend errors propagate.

        Note:
            When enabled, vision pausing occurs even for empty speech text.
            Vision resumes on normal completion only; an exception interrupts
            that sequence. Resuming restores fixed defaults rather than a
            snapshot of earlier processing settings.

        Example:
            >>> robot.speak("Well done! [smile]")
        """
        if self.pause_vision_during_speech:
            self._pause_vision()

        clean_text = self._strip_nonverbals(text)
        if clean_text:
            self.speech.run_speech(text=clean_text)

        if self.pause_vision_during_speech:
            self._resume_vision()

    # ------------------------------------------------------------------
    # Listening
    # ------------------------------------------------------------------

    def listen(self) -> str | None:
        """Block on hearing and return the last available transcription.

        The hearing component's stored texts are cleared before each call so
        an earlier transcription is not returned as the current response.

        Returns:
            The last transcription produced by the hearing component, or
            None if its text collection remains empty. An empty string stored
            by the backend is returned unchanged.

        Raises:
            Exception: Hearing backend errors propagate.

        Example:
            >>> answer = robot.listen()
            >>> if answer:
            ...     robot.speak(f"You said: {answer}")
        """
        self.hearing.texts = []
        self.hearing.run_hearing()

        if self.hearing.texts:
            return self.hearing.texts[-1]

        return None

    # ------------------------------------------------------------------
    # Vision snapshots for activity logic and LLM prompts
    # ------------------------------------------------------------------

    def get_vision_context(self) -> str:
        """Describe the current face cache in a single prompt-ready line.

        This reads cached results rather than requesting a new frame or
        running perception. Each entry contributes its name and any available
        emotion and gesture. Entries retain the cache's iteration order.

        Returns:
            A string prefixed with ``"Vision: "``. An empty cache produces
            ``"Vision: no students detected."``. Any ordinary exception while
            reading or formatting the cache produces an unavailable message
            containing the exception text.

        Raises:
            No ordinary backend or formatting exceptions are intentionally
            propagated; they are converted to the unavailable message.

        Note:
            Existing unknown-value checks are case-sensitive: ``"unknown"``
            is omitted for emotions, and ``"Unknown"`` for gestures.

        Example:
            >>> robot.get_vision_context()
            'Vision: Alice (happy); Bob (neutral, gesturing: Thumbs Up)'
        """
        try:
            all_faces = self.vision.face_cache.get_all_faces()
            if not all_faces:
                return "Vision: no students detected."

            parts = []
            for info in all_faces.values():
                name = info.get("name", "Unknown")
                emotion = info.get("emotion", "")
                gesture = info.get("gesture", "Unknown")

                desc = name
                details = []
                if emotion and emotion not in ("unknown", ""):
                    details.append(emotion)
                if gesture and gesture not in ("Unknown", ""):
                    details.append(f"gesturing: {gesture}")
                if details:
                    desc += f" ({', '.join(details)})"
                parts.append(desc)

            return "Vision: " + "; ".join(parts)

        except Exception as exc:
            # Context is optional: perception failures should not prevent
            # activity code from constructing an LLM prompt.
            return f"Vision: unavailable ({exc})"

    def get_present_students(self) -> list[str]:
        """Return recognized student names from the current face cache.

        Returns:
            Names in cache iteration order, excluding the exact placeholders
            ``"Unknown"``, ``"Recognizing..."``, and ``""``. Names are not
            deduplicated. Returns an empty list if cache access or extraction
            raises an ordinary exception.

        Raises:
            No ordinary cache or extraction exceptions are intentionally
            propagated.

        Note:
            This method relies on the face cache's name-value contract; it
            does not normalize names or independently validate their types.
        """
        try:
            all_faces = self.vision.face_cache.get_all_faces()
            return [
                info["name"]
                for info in all_faces.values()
                if info.get("name") not in ("Unknown", "Recognizing...", "")
            ]
        except Exception:
            return []

    # ------------------------------------------------------------------
    # Internal text processing
    # ------------------------------------------------------------------

    def _strip_nonverbals(self, text: str) -> str:
        """Remove bracketed cues while retaining recognized system prefixes.

        The regular expression matches nonempty square-bracketed spans.
        Contents beginning with ``STRATEGY`` or ``NEXT_STEP`` are retained,
        case-insensitively. Other matching spans are removed. Leading and
        trailing whitespace is stripped, and repeated literal spaces are
        collapsed; internal tabs and newlines are not normalized.

        Args:
            text: Speech text containing optional bracketed annotations.

        Returns:
            Filtered text. Empty brackets and unmatched brackets remain
            unchanged because they do not match the cue pattern.

        Raises:
            TypeError: If text is not a string compatible with the pattern.

        Example:
            >>> robot._strip_nonverbals("Hello [smile] there.")
            'Hello there.'
            >>> robot._strip_nonverbals("[STRATEGY: encourage] Try again.")
            '[STRATEGY: encourage] Try again.'
        """
        system_tags = {"STRATEGY", "NEXT_STEP"}

        def _replacer(m: re.Match[str]) -> str:
            """Choose whether to retain a matched bracketed span.

            Args:
                m: Match with the bracket contents in capture group one.

            Returns:
                The original bracketed span for a recognized system prefix,
                or an empty string for a nonverbal cue.

            Raises:
                No exceptions are expected for matches from the cue pattern.
            """
            content = m.group(1).strip()
            # Prefix matching intentionally preserves the existing tag
            # contract, rather than requiring an exact tag or delimiter.
            if any(content.upper().startswith(tag) for tag in system_tags):
                return m.group(0)
            return ""

        clean = re.sub(r"\[([^\]]+)\]", _replacer, text).strip()
        return re.sub(r" {2,}", " ", clean).strip()

    # ------------------------------------------------------------------
    # Internal vision processing controls
    # ------------------------------------------------------------------

    def _pause_vision(self) -> None:
        """Disable selected vision processing tasks before speaking.

        This changes processing flags, not camera capture or the lifecycle of
        the vision component. A short delay follows the configuration request;
        it is not an explicit acknowledgement from processing workers.

        Returns:
            None.

        Raises:
            Exception: Errors from setting vision processing flags propagate.
        """
        self.vision.set_processing_flags({
            "face_detection": 0, "face_recognition": 0,
            "emotion": 0,        "gesture": 0,
        })
        time.sleep(0.1)

    def _resume_vision(self) -> None:
        """Restore the adapter's default vision processing values.

        Previously configured values are not saved or restored. The numeric
        values are passed to ``Vision.set_processing_flags`` unchanged; their
        scheduling interpretation belongs to the vision implementation.

        Returns:
            None.

        Raises:
            Exception: Errors from setting vision processing flags propagate.
        """
        self.vision.set_processing_flags({
            "face_detection":   2.0,
            "face_recognition": 2.0,
            "emotion":          2.0,
            "gesture":          5.0,
        })
        time.sleep(0.1)
