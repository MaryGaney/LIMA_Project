"""
Social onboarding and local friend registration for the Gigi robot.

This activity coordinates the robot's vision, hearing, conversation, display,
and motion subsystems to meet an unfamiliar person. Registration captures a
cached face encoding and a camera-frame crop, asks for a first name, confirms
that name through speech or gestures, and attempts to persist face and speaker
profiles in local databases.

Architecture:
    ``MakeFriendsActivity`` adapts the workflow to ``BaseActivity`` so an
    existing robot instance can participate. ``play_make_friends`` provides a
    standalone entry point that creates and shuts down its own ``Character``.
    Both entry points share the same scanning and registration workflow.

Hardware and software dependencies:
    * A configured ``Character`` with a camera-backed vision subsystem and
      face cache is required for registration.
    * Hearing and microphone support provide speech transcripts and, when
      available, the recorded audio used for speaker enrollment.
    * OpenCV and NumPy support face-crop handling. Pygame is imported lazily
      when the robot display uses the Pygame backend.
    * The optional conversation subsystem improves first-name extraction and
      reconstructs names spelled aloud.
    * Face persistence uses the vision subsystem's face database. Speaker
      persistence uses ``SpeakerDatabase`` and the lazily imported
      ``VoiceEncoderRKNN``, whose runtime/model dependencies must be available
      for successful voice enrollment.

Design:
    Intensive vision processing is temporarily throttled during name capture
    and voice enrollment to reduce CPU contention with speech recognition.
    Vision remains active during confirmation so a background thread can poll
    for Thumbs Up/Down while the main thread listens for speech. Affirmative
    and negative speech phrases use regex word boundaries (BUG-261007-11) to
    avoid substring matches such as ``"yes"`` inside ``"yesterday"``.

    Registration is best-effort rather than transactional: face and speaker
    saves are attempted independently, and a persistence failure is logged
    without undoing another successful save. Unconfirmed names retain the
    existing ``"Friend"`` fallback.

Example:
    Run the standalone activity from a configured robot environment::

        python -m gigi.activities.social.make_friends

    Or use an existing robot through the activity framework::

        activity = MakeFriendsActivity(robot=robot)
        activity.start()
        activity.stop()
"""

import os
import sys
import time
import re
import threading
from typing import Optional

import cv2
import numpy as np

from gigi.core.robot import Character
from gigi.perception.speaker_id import SpeakerDatabase
from gigi.activities.base import BaseActivity


# --- Vision throttling and display helpers ---


def pause_vision(gigi: Character) -> None:
    """Disable intensive vision tasks while listening for speech.

    A short settling delay lets vision workers observe the updated processing
    flags before audio capture begins. Missing or inactive vision is a no-op.

    Args:
        gigi: Robot whose vision processing should be paused.

    Returns:
        None.

    Raises:
        Exception: Propagates failures from the vision processing-flags API.

    Note:
        This helper does not stop the camera or snapshot previous flags. Pair
        it with ``resume_vision`` to restore this activity's standard rates.
    """
    if hasattr(gigi, "vision") and gigi.vision:
        print("[MakeFriends] Pausing intensive vision processing for audio listening...")
        gigi.vision.set_processing_flags({
            'face_detection': 0,
            'face_recognition': 0,
            'emotion': 0,
            'gesture': 0
        })
        time.sleep(0.2)


def resume_vision(gigi: Character) -> None:
    """Restore the activity's standard vision processing configuration.

    Face detection, recognition, and gesture processing are set to ``8.0``;
    emotion processing remains disabled. A short delay allows workers to
    observe these settings before subsequent interaction.

    Args:
        gigi: Robot whose vision processing should resume.

    Returns:
        None.

    Raises:
        Exception: Propagates failures from the vision processing-flags API.

    Note:
        These are fixed activity settings, not a restoration of an arbitrary
        configuration that existed before ``pause_vision``.
    """
    if hasattr(gigi, "vision") and gigi.vision:
        print("[MakeFriends] Resuming vision processing...")
        gigi.vision.set_processing_flags({
            'face_detection': 8.0,
            'face_recognition': 8.0,
            'emotion': 0,
            'gesture': 8.0
        })
        time.sleep(0.2)


def display_captured_face(gigi: Character, face_crop: np.ndarray, name: str) -> None:
    """Display a captured face with its proposed name as an overlay.

    OpenCV camera images use BGR channel order. For the Pygame backend, this
    helper converts the crop to RGB and builds a surface from its pixel bytes.
    Other display backends receive the original crop.

    Args:
        gigi: Robot providing the optional face-display subsystem.
        face_crop: Nonempty BGR face image with shape ``(height, width, 3)``.
        name: Text to place in the display's name overlay.

    Returns:
        None. A missing display subsystem is a no-op.

    Raises:
        Exception: Propagates overlay assignment or non-Pygame display errors.
            Pygame import, conversion, and display errors are logged instead.

    Note:
        The overlay remains set until the registration workflow clears it.
    """
    if not hasattr(gigi, "face") or not gigi.face:
        return

    gigi.face.overlay_text = name

    if getattr(gigi.face, "IMAGE_OPTION", "pygame") == "pygame":
        try:
            import pygame
            rgb_crop = cv2.cvtColor(face_crop, cv2.COLOR_BGR2RGB)
            h, w = rgb_crop.shape[:2]
            pg_surface = pygame.image.fromstring(rgb_crop.tobytes(), (w, h), "RGB")
            gigi.face.display_face(pg_surface)
        except Exception as e:
            print(f"[MakeFriends] Error displaying face via Pygame: {e}")
    else:
        gigi.face.display_face(face_crop)
    print(f"[MakeFriends] Displaying face crop for '{name}' on screen.")


# --- Multimodal name confirmation and extraction ---


def verify_name_step(gigi: Character, timeout: float = 10.0) -> Optional[str]:
    """Listen for spoken confirmation while polling for confirming gestures.

    The background thread examines cached faces every 0.2 seconds for
    ``Thumbs Up`` or ``Thumbs Down``. The main thread clears prior transcripts
    and invokes the robot's speech-listening API. Speech phrases are matched
    with regex word boundaries rather than substring membership.

    Args:
        gigi: Robot providing optional vision and hearing subsystems.
        timeout: Listening and gesture-polling timeout in seconds. A
            nonnegative value is expected.

    Returns:
        ``"yes"`` for an affirmation, ``"no"`` for a rejection, or ``None``
        when neither modality yields a recognized response. A captured
        gesture takes precedence over speech. If speech contains both
        affirmative and negative matches, the affirmative check wins.

    Raises:
        Exception: Propagates hearing or listening errors after signaling the
            polling thread to stop.

    Note:
        Gestures are accepted from any cached face, not just the face being
        registered. A gesture does not interrupt the blocking speech listener;
        it is considered after that listener returns.
    """
    gesture_result: list[Optional[str]] = [None]
    stop_gesture_thread = threading.Event()

    def gesture_poller() -> None:
        """Poll cached gestures until a result, stop request, or timeout.

        Args:
            None. Robot, timeout, and result state come from the enclosing
            verification call.

        Returns:
            None. Stores a recognized result in ``gesture_result``.

        Raises:
            Exception: Unhandled vision/cache errors terminate this worker.
        """
        start_t = time.time()
        while not stop_gesture_thread.is_set() and (time.time() - start_t < timeout):
            if hasattr(gigi, "vision") and gigi.vision:
                all_faces = gigi.vision.face_cache.get_all_faces()
                if all_faces:
                    for face_id, face_info in all_faces.items():
                        gest = face_info.get('gesture', 'Unknown')
                        if gest == 'Thumbs Up':
                            gesture_result[0] = "yes"
                            stop_gesture_thread.set()
                            return
                        elif gest == 'Thumbs Down':
                            gesture_result[0] = "no"
                            stop_gesture_thread.set()
                            return
            time.sleep(0.2)

    # Only this worker writes the gesture result. The event requests shutdown;
    # joining normally lets it finish before the main thread reads the result.
    t = threading.Thread(target=gesture_poller, daemon=True)
    t.start()

    verbal_result: Optional[str] = None
    try:
        if hasattr(gigi, "hearing") and gigi.hearing:
            gigi.hearing.texts = []
            gigi.listen_backchannel(timeout=timeout)
            heard = " ".join(gigi.hearing.texts).lower().strip()
            print(f"[MakeFriends] Heard verification response: '{heard}'")

            yes_patterns = ["yes", "yeah", "yep", "correct", "right", "that's me", "uh-huh"]
            no_patterns = ["no", "nope", "incorrect", "wrong", "that's not me", "uh-uh"]

            def matches_word(pattern: str, text: str) -> bool:
                """Match a literal confirmation phrase at word boundaries.

                Args:
                    pattern: Literal word or phrase to recognize.
                    text: Lowercase transcript to search.

                Returns:
                    Whether the phrase occurs with word boundaries at both
                    ends. Escaping treats punctuation as literal text.

                Raises:
                    TypeError: If either argument is not a string.
                """
                # BUG-261007-11: boundaries prevent "correct" matching
                # "incorrect", "no" matching "know", and similar substrings.
                return bool(re.search(r'\b' + re.escape(pattern) + r'\b', text))

            if any(matches_word(w, heard) for w in yes_patterns):
                verbal_result = "yes"
            elif any(matches_word(w, heard) for w in no_patterns):
                verbal_result = "no"
    finally:
        # Also stop polling if the hearing subsystem raises during listening.
        stop_gesture_thread.set()
        t.join(timeout=1.0)

    if gesture_result[0] is not None:
        return gesture_result[0]
    return verbal_result


def extract_name(text: str, conversation: Optional[object] = None) -> str:
    """Extract a capitalized first name from a spoken introduction.

    An available conversation backend is asked for a single name token. If
    that request fails or returns multiple tokens, a deterministic heuristic
    removes common introduction words and selects the final remaining word.

    Args:
        text: Spoken introduction, such as ``"my name is Goren"``.
        conversation: Optional backend exposing ``get_response(user_prompt=...)``.

    Returns:
        A capitalized candidate name, or ``"Friend"`` for empty input or an
        introduction containing no usable words.

    Raises:
        AttributeError: If a nonempty ``text`` is not string-like.
            Conversation-backend errors are caught and logged.

    Example:
        >>> extract_name("my name is Goren")
        'Goren'

    Note:
        This is lightweight extraction, not identity validation.
        ``str.capitalize`` also lowercases the rest of the selected token.
    """
    if not text:
        return "Friend"

    clean_text = text.strip().replace(".", "").replace("!", "")
    if conversation and hasattr(conversation, "get_response"):
        try:
            prompt = (
                f"Extract only the person's first name from this statement: '{clean_text}'. "
                f"Return ONLY the capitalized name, nothing else."
            )
            extracted = conversation.get_response(user_prompt=prompt).strip().replace(".", "").replace("!", "")
            if extracted and len(extracted.split()) == 1:
                return extracted.capitalize()
        except Exception as e:
            print(f"[MakeFriends] LLM extraction fallback: {e}")

    # Remove introductory words, then use the final remaining token. This
    # preserves a deterministic fallback when no language model is available.
    words = [w for w in clean_text.split() if w.lower() not in ["my", "name", "is", "i", "am", "call", "me"]]
    if words:
        return words[-1].capitalize()
    return "Friend"


# --- Friend registration and persistence ---


def register_new_friend(gigi: Character, face_id: object) -> bool:
    """Capture, confirm, and attempt to persist a new friend's profiles.

    The workflow captures a face crop and cached encoding, asks for a name,
    shows the crop, and makes up to two multimodal confirmation attempts.
    A rejection prompts the person to spell the name aloud. An available
    conversation backend reconstructs that spelling. If confirmation fails,
    registration continues under the fallback name ``"Friend"``.

    After name confirmation, the robot requests a short spoken phrase and
    independently attempts to save the face encoding and a voice embedding.

    Args:
        gigi: Configured robot with vision, hearing, and interaction APIs.
        face_id: Face-cache key identifying the person to register.

    Returns:
        ``False`` when a camera frame or usable face bounding box is
        unavailable. ``True`` when the interaction completes, even if an
        encoding is missing or a database write/enrollment attempt fails.

    Raises:
        Exception: Propagates interaction, display, cache, and conversation
            errors outside the guarded persistence steps. Vision is resumed
            after each paused listening operation, including on errors.

    Note:
        Face and speaker saves are not an atomic transaction. Voice enrollment
        requires at least 16,000 audio samples; this sample-count threshold
        assumes the hearing/encoder pipeline supplies compatible audio.
    """
    print(f"\n[MakeFriends] Starting registration process for face_id: {face_id}")

    # 1. Capture before throttling vision so the cache and camera are available.
    frame = gigi.vision.get_latest_frame() if (hasattr(gigi, "vision") and gigi.vision) else None
    if not isinstance(frame, np.ndarray) or frame.ndim < 2 or frame.size == 0:
        print("[MakeFriends] Warning: Camera frame not available.")
        return False

    face_data = gigi.vision.face_cache.get_face_data(face_id)
    if not face_data or 'box' not in face_data:
        print(f"[MakeFriends] Warning: Face data not found for ID: {face_id}")
        return False

    # Cached boxes are normalized [x1, y1, x2, y2]. Reject malformed or
    # nonfinite coordinates before conversion to integer pixel indices.
    try:
        box = np.asarray(face_data['box'], dtype=float)
    except (TypeError, ValueError):
        print(f"[MakeFriends] Warning: Invalid face box for ID: {face_id}")
        return False
    if box.shape != (4,) or not np.all(np.isfinite(box)):
        print(f"[MakeFriends] Warning: Invalid face box for ID: {face_id}")
        return False

    h, w = frame.shape[:2]
    box = np.clip(box, 0.0, 1.0)
    ymin = int(box[1] * h)
    ymax = int(box[3] * h)
    xmin = int(box[0] * w)
    xmax = int(box[2] * w)
    if ymin >= ymax or xmin >= xmax:
        print(f"[MakeFriends] Warning: Empty face crop for ID: {face_id}")
        return False

    # Copy the crop so later camera-buffer updates cannot alter the display.
    face_crop = frame[ymin:ymax, xmin:xmax].copy()
    face_encoding = face_data.get('encoding')

    # 2. Ask for a name while reducing competition for speech-recognition CPU.
    gigi.run_character(
        viseme_data={'text': "Hello! I don't think we have met yet. What is your name?", 'file': None},
        movement_data='wave_hello'
    )

    pause_vision(gigi)
    try:
        gigi.hearing.texts = []
        gigi.listen_backchannel(timeout=8)
        spoken_name = " ".join(gigi.hearing.texts).strip()
    finally:
        resume_vision(gigi)

    name = extract_name(spoken_name, conversation=getattr(gigi, "conversation", None))
    print(f"[MakeFriends] Extracted name: '{name}' (from '{spoken_name}')")

    # 3. Provide visual feedback before asking for multimodal confirmation.
    display_captured_face(gigi, face_crop, name)

    # 4. Keep vision active here: the confirmation worker needs gesture updates.
    verified = False
    verification_attempts = 0
    while not verified and verification_attempts < 2:
        gigi.run_character(
            viseme_data={'text': f"Did I get your name right, {name}? Give me a thumbs up or say yes!", 'file': None},
            movement_data='nod'
        )

        res = verify_name_step(gigi, timeout=8.0)
        if res == "yes":
            verified = True
            break
        elif res == "no":
            gigi.run_character(
                viseme_data={'text': "Oops! Let's try spelling it out loud, letter by letter.", 'file': None}
            )
            pause_vision(gigi)
            try:
                gigi.hearing.texts = []
                gigi.listen_backchannel(timeout=8)
                spelled_text = " ".join(gigi.hearing.texts).strip()
            finally:
                resume_vision(gigi)

            if spelled_text and hasattr(gigi, "conversation") and gigi.conversation:
                system_prompt = (
                    "You are a name extraction assistant. The user is spelling out their name. "
                    "Convert the spelled-out input into a single clean name (e.g. 'Goren'). "
                    "Output ONLY the extracted name."
                )
                reconstructed = gigi.conversation.get_response(system_prompt=system_prompt, user_prompt=spelled_text)
                name = reconstructed.strip().replace(".", "").replace("!", "").capitalize()
            verification_attempts += 1
        else:
            verification_attempts += 1

    if not verified:
        print("[MakeFriends] Name verification timed out or unconfirmed. Using 'Friend'.")
        name = "Friend"

    # 5. Collect the enrollment phrase; audio retrieval is delegated to hearing.
    gigi.run_character(
        viseme_data={'text': f"Great, {name}! Now, let's register your voice. Please repeat after me: Hello Gigi!", 'file': None},
        movement_data='home'
    )

    pause_vision(gigi)
    try:
        gigi.hearing.texts = []
        gigi.listen_backchannel(timeout=6)
    finally:
        resume_vision(gigi)

    # 6. Persist each modality independently. A speaker failure must not prevent
    # saving an available face encoding, and neither failure aborts the greeting.
    try:
        if face_encoding is not None and hasattr(gigi, "vision") and hasattr(gigi.vision, "face_db"):
            gigi.vision.face_db.save_face_to_db(name, face_encoding)
            print(f"[MakeFriends] Saved face encoding for {name}.")
    except Exception as e:
        print(f"[MakeFriends] Error saving face encoding: {e}")

    try:
        speaker_db = SpeakerDatabase()
        if hasattr(gigi.hearing, "get_full_audio"):
            raw_audio = gigi.hearing.get_full_audio()
            if raw_audio is not None and len(raw_audio) >= 16000:
                # Load the encoder only when there is sufficient enrollment
                # audio, avoiding its runtime cost during ordinary scanning.
                from gigi.perception.speaker_id import VoiceEncoderRKNN
                encoder = VoiceEncoderRKNN()
                embedding = encoder.embed_utterance(raw_audio)
                speaker_db.add_speaker(name, embedding)
                print(f"[MakeFriends] Enrolled voice profile for {name}.")
    except Exception as e:
        print(f"[MakeFriends] Voice enrollment note: {e}")

    if hasattr(gigi, "face") and gigi.face:
        gigi.face.overlay_text = None
        gigi.face.run_sequence('idle')

    gigi.run_character(
        viseme_data={'text': f"Awesome! It's so nice to meet you, {name}!", 'file': None},
        movement_data='nod'
    )
    return True


# --- Shared workflow and standalone lifecycle ---


def _run_make_friends(gigi: Character) -> None:
    """Run the face scan using an already constructed robot.

    Known faces are greeted until the first unknown face is found. The
    workflow attempts to register that face and then stops scanning.

    Args:
        gigi: Robot instance owned by the caller.

    Returns:
        None. Workflow exceptions are logged.

    Raises:
        Exception: Propagates vision shutdown errors from final cleanup.

    Note:
        Vision is started and stopped here, but the robot itself is not shut
        down. This separates standalone ownership from framework ownership.
    """
    try:
        if hasattr(gigi, "vision") and gigi.vision:
            gigi.vision.run_vision()
            time.sleep(1.0)

        gigi.run_character(
            viseme_data={'text': "Hi there! I want to meet some new friends. Let me look around!", 'file': None},
            movement_data='look_from_side_to_side'
        )
        gigi.run_character(movement_data='home')

        # Scan one cache snapshot. Placeholder names such as "face_0001" are
        # treated as unknown identities alongside the explicit "Unknown" label.
        all_faces = gigi.vision.face_cache.get_all_faces() if (hasattr(gigi, "vision") and gigi.vision) else {}
        for face_id, face_info in all_faces.items():
            name = face_info.get('name', 'Unknown')
            if name == 'Unknown' or re.match(r'^face_\d{4}$', name):
                register_new_friend(gigi, face_id)
                break
            else:
                gigi.run_character(
                    viseme_data={'text': f"Hello {name}! It is wonderful to see you again!", 'file': None},
                    face_data={'sequence': 'smile'}
                )
    except Exception as e:
        print(f"[MakeFriends] Activity error: {e}")
    finally:
        if hasattr(gigi, "vision") and gigi.vision:
            gigi.vision.stop_vision()


def play_make_friends() -> None:
    """Create a robot and run the standalone Make Friends demonstration.

    This zero-argument entry point owns the ``Character`` it constructs and
    shuts it down after the shared workflow finishes.

    Args:
        None.

    Returns:
        None.

    Raises:
        Exception: Propagates robot construction or lifecycle cleanup errors.
            Interaction errors are logged by the shared workflow.

    Example:
        >>> # Requires configured robot hardware and runtime services.
        >>> play_make_friends()  # doctest: +SKIP
    """
    print("====================================================")
    print("             GIGI Make Friends Demo                 ")
    print("====================================================")

    gigi = Character(wakeup=True, activity="MakeFriends")
    try:
        time.sleep(1.0)
        _run_make_friends(gigi)
    finally:
        gigi.stop_character()
        print("[MakeFriends] Demo finished.")


# --- Activity-framework adapter ---


class MakeFriendsActivity(BaseActivity):
    """Expose social onboarding through the robot activity framework.

    The adapter preserves ``BaseActivity`` lifecycle bookkeeping and runs the
    shared workflow on a supplied robot. Without a supplied robot, it falls
    back to the standalone entry point.

    Args:
        robot: Optional existing robot instance. Its lifetime remains owned by
            the caller when supplied.

    Attributes:
        robot: Robot reference maintained by ``BaseActivity``.

    Example:
        >>> activity = MakeFriendsActivity(robot=robot)  # doctest: +SKIP
        >>> activity.start()  # doctest: +SKIP
        >>> activity.stop()  # doctest: +SKIP

    Note:
        ``start`` runs the interaction synchronously. ``stop`` updates base
        lifecycle state and stops vision; it does not cancel an in-progress
        speech-listening call.
    """

    def __init__(self, robot: Optional[Character] = None) -> None:
        """Initialize the adapter under the ``make_friends`` activity name.

        Args:
            robot: Optional caller-owned robot used for the interaction.

        Returns:
            None.

        Raises:
            Exception: Propagates ``BaseActivity`` initialization errors.
        """
        super().__init__(name="make_friends", robot=robot)

    def start(self) -> None:
        """Mark the activity started and execute social onboarding.

        Args:
            None.

        Returns:
            None after the synchronous workflow finishes.

        Raises:
            Exception: Propagates base lifecycle or workflow cleanup errors.

        Note:
            The standalone function retains its zero-argument public contract.
            A supplied robot is passed to the internal shared workflow instead
            of incorrectly passing it to ``play_make_friends``.
        """
        super().start()
        if self.robot is not None:
            _run_make_friends(self.robot)
        else:
            play_make_friends()

    def stop(self) -> None:
        """Mark the activity stopped and stop a supplied robot's vision.

        Args:
            None.

        Returns:
            None.

        Raises:
            Exception: Propagates base lifecycle or vision shutdown errors.

        Note:
            This method does not shut down the caller-owned ``Character``.
        """
        super().stop()
        if self.robot and getattr(self.robot, "vision", None):
            self.robot.vision.stop_vision()


if __name__ == "__main__":
    play_make_friends()
