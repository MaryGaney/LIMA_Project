"""
Coordinate speech playback, mouth animation, and speech-related robot behavior.

This module provides the ``Viseme`` bridge between the robot's ``Speech`` audio
component and its ``Face`` sprite renderer. ``Speech.update_audio_objects``
loads or synthesizes audio and caches its amplitude envelope; this module does
not extract the envelope itself. Each envelope sample is mapped to a discrete
mouth sprite frame, producing amplitude-driven lip synchronization rather than
phoneme recognition.

Playback runs in a daemon thread while face rendering runs in the calling
thread. A shared, single-element ``start_time_container`` communicates the
actual audio start time from ``Speech.play_audio`` to the renderer. A shared
``threading.Event`` coordinates stopping according to the playback and rendering
components' contracts. ``sync_offset`` adjusts the renderer's time reference.

When attached to a robot character, the engine also records spoken text or
audio-file playback in ``activity_log``. Spoken text is checked against names
in ``egocentric_db`` so the robot can redirect its gaze toward a recognized
person through ``lookat_person``.

Dependencies and integration:
    Requires Python 3.10+, ``gigi.expression.face_display.Face``, and
    ``gigi.expression.speech.Speech``. Display initialization, character assets,
    audio loading/synthesis, envelope extraction, and audio output are owned by
    those components. Their configured display and audio backends must be
    available when constructing default dependencies or playing speech.
    Injecting existing ``Face`` and ``Speech`` instances allows the robot
    framework to reuse its configured resources.

Design notes:
    Mouth frames use the renderer's one-based string indices. The engine uses
    the configured ``talk`` sequence length, falling back to four frames if no
    such sequence is found. The existing ``Speech.sample_rate`` value is passed
    unchanged as the renderer's ``delay``; its interpretation belongs to the
    cooperating components.

    ``run_viseme`` is synchronous from the caller's perspective and is not
    designed for concurrent calls sharing the same face, speech, or character.
    Playback must publish a start time: the startup wait has no timeout, so a
    playback worker that exits without publishing one leaves the caller waiting.
"""

import time
import threading
import re
from typing import Optional, Dict, Any, List

from gigi.core.config import DEFAULT_FACE
from gigi.expression.face_display import Face
from gigi.expression.speech import Speech


class Viseme:
    """Coordinate amplitude-driven mouth sprites with speech audio playback.

    The engine can generate a mouth sequence without playback or synchronously
    render it while a worker thread plays the corresponding audio.

    Attributes:
        face (Face): Renderer and source of character mouth sprite sequences.
        speech (Speech): Audio loader/synthesizer, envelope cache, and player.
        sync_offset (float): Time offset subtracted from the audio start time
            before passing it to the renderer. Defaults to zero.
        character (Optional[Any]): Optional robot character attached by the
            surrounding framework. Used for activity logging and gaze control.

    Example:
        Reuse a robot's existing display and speech components::

            viseme = Viseme(face=robot.face, speech=robot.speech)
            viseme.character = robot
            viseme.run_viseme(text="Hello!")

    Notes:
        Dependencies are created only when the corresponding argument is
        ``None``. This preserves explicitly supplied component instances.
    """

    # --- Initialization ---

    def __init__(self, face: Optional[Face] = None, speech: Optional[Speech] = None, character_name: str = DEFAULT_FACE):
        """Initialize the engine with injected or default components.

        Args:
            face: Existing face renderer. If ``None``, create a full-screen
                ``Face`` using ``character_name``.
            speech: Existing speech component. If ``None``, create ``Speech``.
            character_name: Character asset name for the default face renderer.
                Ignored when ``face`` is supplied.

        Returns:
            None.

        Raises:
            Exception: Initialization errors from ``Face`` or ``Speech``
                propagate unchanged, including backend or asset failures.
        """
        self.face: Face = face if face is not None else Face(character=character_name, full_screen=True)
        self.speech: Speech = speech if speech is not None else Speech()
        self.sync_offset: float = 0.0
        self.character: Optional[Any] = None

    # --- Envelope-to-Sprite Mapping ---

    def set_viseme(self, envelope_: List[float]) -> Dict[str, Any]:
        """Map audio amplitude samples to one-based mouth sprite indices.

        The first ``talk`` sequence in the face's mouth configuration determines
        the frame count. If no ``talk`` sequence exists, four frames are assumed.
        For frame count ``N``, each sample ``env`` maps to
        ``str(min(N, int(env * N) + 1))``. For normalized amplitudes, zero selects
        the first frame and one selects the final frame.

        This method preserves envelope timing by producing exactly one frame
        index per input sample. It neither normalizes nor smooths the envelope;
        extraction and preprocessing are the speech component's responsibility.

        Args:
            envelope_: Audio amplitude samples, expected to be finite and
                normalized to the range ``[0, 1]``. An empty list produces an
                empty mouth frame sequence.

        Returns:
            Renderer selection dictionary of the form
            ``{"Mouth": ("talk", ["1", "2", ...])}``.

        Raises:
            KeyError: Required face configuration keys are missing.
            IndexError: A configured mouth sequence lacks its expected entries.
            TypeError: The configuration or envelope samples have incompatible
                types.
            ValueError: An amplitude cannot be converted to an integer, for
                example because it is NaN.
            OverflowError: An amplitude is infinite.

        Example:
            With a four-frame ``talk`` sequence,
            ``set_viseme([0.0, 0.5, 1.0])`` returns
            ``{"Mouth": ("talk", ["1", "3", "4"])}``.

        Notes:
            Only the upper frame index is capped. Inputs outside the expected
            range are not validated, and negative samples can produce invalid
            frame indices. The configured ``talk`` sequence is expected to
            contain at least one frame.
        """
        mouth_sequences = self.face.character["part_sequence"]["Mouth"]
        talk_length = 4
        for seq in mouth_sequences:
            if seq[0] == "talk":
                talk_length = len(seq[1])
                break

        # Sprite indices are one-based strings. Cap the upper endpoint so an
        # amplitude of 1.0 selects N rather than the nonexistent frame N + 1.
        frames = []
        for env in envelope_:
            clamped_env = min(1.0, max(0.0, env))
            frames.append(str(min(talk_length, max(1, int(clamped_env * talk_length) + 1))))
        talk_sequence = {
            "Mouth": ("talk", frames)
        }
        return talk_sequence

    # --- Sequence Generation Without Playback ---

    def generate_viseme_sequence(self, text: Optional[str] = None, file: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Load or synthesize audio and return its mouth animation sequence.

        Both source arguments are forwarded unchanged to the speech component,
        which determines source selection and cache behavior. No audio is played
        and no activity logging or gaze redirection occurs.

        Args:
            text: Text to synthesize, if supported by the speech component.
            file: Audio file to load, if supported by the speech component.

        Returns:
            Mouth sequence from ``set_viseme`` when the resolved audio file is
            present in the speech cache; otherwise ``None``.

        Raises:
            Exception: Errors from ``Speech.update_audio_objects`` propagate
                unchanged.
            KeyError: A cached audio object has no ``envelope`` entry.
            TypeError: Cached data or envelope values have incompatible types.
            IndexError: Mouth sequence configuration is malformed.
            ValueError: An envelope sample cannot be converted to an integer.
            OverflowError: An envelope sample is infinite.

        Example:
            Generate frames for later rendering::

                sequence = viseme.generate_viseme_sequence(file="greeting.wav")
                if sequence is not None:
                    print(sequence["Mouth"])
        """
        actual_file = self.speech.update_audio_objects(file=file, text=text)
        if actual_file and actual_file in self.speech.audio_objects:
            envelope = self.speech.audio_objects[actual_file]["envelope"]
            return self.set_viseme(envelope)
        return None

    # --- Coordinated Playback and Character Behavior ---

    def run_viseme(self, text: Optional[str] = None, file: Optional[str] = None) -> None:
        """Play speech and synchronously render its amplitude-driven mouth frames.

        Before preparing audio, record the requested activity on an attached
        character. Text is logged unless the last entry already contains the
        same text; file-only requests are logged on every call. For text
        requests, the first recognized name matching a case-insensitive regex
        word boundary triggers ``lookat_person`` when that method is available.

        Audio playback runs in a daemon thread. The caller polls the shared
        start-time slot at one-millisecond intervals, then renders using the
        published time minus ``sync_offset``. After rendering returns, it joins
        the playback thread.

        Args:
            text: Text to synthesize and optionally log or inspect for names.
            file: Audio file to load and play. When text is truthy, text takes
                precedence for logging and gaze checks; audio source selection
                remains the speech component's responsibility.

        Returns:
            None. If audio preparation does not yield a cached file, prints an
            error message and returns without starting playback or rendering.

        Raises:
            Exception: Errors from character behavior, audio preparation, or
                face rendering in the calling thread propagate unchanged.
            KeyError: Required cached envelope or face configuration is missing.
            IndexError: Mouth sequence configuration is malformed.
            TypeError: Character state, recognized names, or envelope values
                have incompatible types.
            ValueError: An envelope sample cannot be converted to an integer.
            OverflowError: An envelope sample is infinite.

        Notes:
            Character logging and gaze changes occur before audio preparation,
            even if preparation subsequently fails. Playback-thread exceptions
            are not propagated to the caller. The playback implementation must
            populate ``start_time_container[0]`` to complete the startup wait.
            The shared stop event is passed to both cooperating components;
            this method does not set it itself.
        """
        # Character integration is optional: standalone playback requires only
        # the face and speech components.
        if hasattr(self, "character") and self.character:
            if text:
                if not hasattr(self.character, "activity_log"):
                    self.character.activity_log = []
                # Suppress only consecutive duplicate text entries, not all
                # repetitions of a phrase across the character's history.
                if not self.character.activity_log or self.character.activity_log[-1].get("text") != text:
                    self.character.activity_log.append({
                        "speaker": "Gigi",
                        "text": text,
                        "timestamp": time.time(),
                    })
            elif file:
                if not hasattr(self.character, "activity_log"):
                    self.character.activity_log = []
                self.character.activity_log.append({
                    "speaker": "Gigi",
                    "text": f"[Plays audio file: {file}]",
                    "timestamp": time.time(),
                })

            # Escape names so regex metacharacters are treated literally.
            # Database iteration order determines which name wins if several
            # people are mentioned; boundaries avoid matching within words.
            if text and hasattr(self.character, "egocentric_db"):
                matched_name = None
                for name in self.character.egocentric_db.keys():
                    if re.search(r"\b" + re.escape(name) + r"\b", text, re.IGNORECASE):
                        matched_name = name
                        break
                if matched_name and hasattr(self.character, "lookat_person"):
                    print(f"[Viseme Gaze] Matched '{matched_name}' in viseme text: redirecting gaze.")
                    self.character.lookat_person(matched_name)

        # Resolve audio through Speech so synthesis, loading, caching, and
        # amplitude envelope extraction remain centralized in that component.
        actual_file = self.speech.update_audio_objects(file=file, text=text)
        if not actual_file or actual_file not in self.speech.audio_objects:
            print("ERROR: Could not load or generate speech audio.")
            return

        envelope = self.speech.audio_objects[actual_file]["envelope"]
        talk_sequence = self.set_viseme(envelope)

        # A mutable single-element list lets the worker publish its actual
        # playback start time using Speech.play_audio's existing interface.
        # Thread creation time is not a reliable substitute because the audio
        # backend may need time to prepare output before playback begins.
        start_time_container: List[Optional[float]] = [None]
        stop_event = threading.Event()

        speech_thread = threading.Thread(
            target=self.speech.play_audio,
            args=(actual_file, stop_event, start_time_container, "audio"),
            daemon=True,
        )
        speech_thread.start()

        # Wait for the playback component to publish its synchronization anchor.
        wait_start = time.time()
        while (
            start_time_container[0] is None
            and speech_thread.is_alive()
            and time.time() - wait_start < 3.0
        ):
            time.sleep(0.001)

        start_time = start_time_container[0]
        if start_time is None:
            start_time = time.time()
        self.face.generate_face(
            parts_selected=talk_sequence,
            stop_event=stop_event,
            stop_condition=None,
            delay=self.speech.sample_rate,
            start_time=start_time - self.sync_offset,
        )

        # Keep this API synchronous even if face rendering finishes first.
        speech_thread.join()
