"""Run Gigi's prop-based, collaborative storytelling activity.

The Story Quest game connects the robot framework's vision, hearing,
conversation, speech/viseme rendering, facial animation, and movement services.
A child presents a prop, confirms or names it, and alternates short story turns
with Gigi until they ask to finish.

Architecture:
    ``StoryGameActivity`` adapts the synchronous game to ``BaseActivity``.
    ``play_story_game`` accepts an existing robot instance for framework use,
    or constructs a standalone ``GigiRobot`` when called without one.

    The narrative progresses through initialization, prop discovery,
    confirmation or manual naming, alternating story turns, and farewell.
    These states are implemented sequentially rather than as separate state
    objects. Conversation history retains the system instruction and both
    participants' turns for the language model.

Dependencies and hardware:
    OpenCV DNN and NumPy perform YOLOv11-nano ONNX inference on frames supplied
    by the robot's vision service. The model is downloaded into the configured
    resources directory if absent, requiring network access and write access.
    Listening uses the robot's hearing service when enabled; otherwise input
    is read from the terminal. Generated dialogue is passed to the robot's
    speech/viseme renderer, optionally accompanied by movement and facial
    animation. Face sequences require both the configured ``HAS_FACE``
    capability and an available face service, allowing headless operation
    (BUG-261009-04).

Lifecycle:
    Once robot initialization completes, a nested ``finally`` chain attempts
    to stop vision, stop the character, and release movement hardware, even
    when an earlier cleanup operation fails. This cleanup also applies to
    injected robots; callers should not expect their services to remain
    running after the game. Activity ``stop`` stops vision but does not itself
    interrupt the synchronous story loop.

Example:
    Run this module directly for a standalone game, or integrate an existing
    robot with ``StoryGameActivity(robot=robot).start()``.
"""

import os
import sys
import time
import re
import random
import urllib.request
from typing import Any

import cv2
import numpy as np

from gigi.core.robot import GigiRobot as Character
from gigi.core.config import IS_ROBOT, RESOURCES_DIR
from gigi.core import config as robot_config
from gigi.activities.base import BaseActivity


# --- Model and hardware configuration ---

# Older configurations may not define HAS_FACE. In that case, the presence of
# the robot's face service remains the capability check.
HAS_FACE: bool = getattr(robot_config, "HAS_FACE", True)

# The ONNX model is shared through the framework's resource directory.
YOLO_MODEL_PATH: str = str(RESOURCES_DIR / "yolo11n.onnx")

# Selected COCO class IDs mapped to child-facing prop names. Other non-person
# detections are intentionally permitted and described with the generic "toy".
PROP_CLASSES: dict[int, str] = {
    77: "teddy bear",
    32: "ball",
    73: "book",
    39: "bottle",
    41: "cup",
    67: "phone",
    24: "bag",
    26: "handbag",
    28: "box",
    15: "toy cat",
    16: "toy dog",
    58: "plant",
    29: "frisbee",
    35: "skateboard",
    76: "scissors",
    79: "toothbrush",
}


# --- Model acquisition and object detection ---

def download_model_if_needed() -> str:
    """Ensure the YOLOv11-nano ONNX model exists locally.

    Existing files are reused without validation. If the model is absent, the
    resource directory is created and the model is downloaded synchronously.

    Returns:
        str: Filesystem path to the existing or newly downloaded model.

    Raises:
        OSError: If directory creation, filesystem access, or downloading fails.
        urllib.error.URLError: If the remote model cannot be retrieved.

    Example:
        >>> model_path = download_model_if_needed()
        >>> net = cv2.dnn.readNetFromONNX(model_path)
    """
    if not os.path.exists(YOLO_MODEL_PATH):
        print(f"[Object Detection] Model not found. Downloading YOLOv11-nano ONNX model to {YOLO_MODEL_PATH} (approx. 22MB)...")
        os.makedirs(RESOURCES_DIR, exist_ok=True)
        url = "https://huggingface.co/aaurelions/yolo11n.onnx/resolve/main/yolo11n.onnx?download=true"
        urllib.request.urlretrieve(url, YOLO_MODEL_PATH)
        print("[Object Detection] Model downloaded successfully.")
    else:
        echo_path = YOLO_MODEL_PATH
        print(f"[Object Detection] Model already exists at {YOLO_MODEL_PATH}")
    return YOLO_MODEL_PATH


def run_object_detection(
    net: Any,
    frame: np.ndarray | None,
) -> list[dict[str, Any]]:
    """Infer object boxes and suppress overlapping detections.

    The expected YOLOv11 export contains 84 values per candidate: center
    coordinates, width, height, and 80 COCO class scores. Images are resized
    directly to 640 by 640 rather than letterboxed, so horizontal and vertical
    coordinates are independently scaled back to the source image.

    Args:
        net: OpenCV DNN network loaded from the YOLOv11-nano ONNX model.
        frame: OpenCV image array, normally in BGR order. ``None`` produces no
            detections.

    Returns:
        list[dict[str, Any]]: Detections containing an integer ``class_id``,
        float ``confidence``, and ``box`` as ``[x, y, width, height]`` in source
        image pixels. Boxes are not clipped to the image boundaries.

    Raises:
        cv2.error: If preprocessing, inference, or suppression fails.
        ValueError: If the frame or model output has an incompatible shape.
        IndexError: If model output does not follow the expected layout.
    """
    if frame is None:
        return []
    h, w = frame.shape[:2]

    # Normalize byte-valued pixels and convert BGR to RGB for model input.
    blob = cv2.dnn.blobFromImage(frame, 1/255.0, (640, 640), swapRB=True, crop=False)
    net.setInput(blob)
    outputs = net.forward()

    # Remove the batch dimension, when present, and put candidates in rows.
    output = outputs[0]
    if len(output.shape) == 3:
        output = output[0]  # shape: (84, 8400)
    output = output.T      # shape: (8400, 84)

    boxes: list[list[int]] = []
    confidences: list[float] = []
    class_ids: list[int] = []

    for row in output:
        # This export supplies class scores directly, without a separate
        # objectness score to multiply into the selected confidence.
        classes_scores = row[4:]
        class_id = np.argmax(classes_scores)
        confidence = classes_scores[class_id]

        if confidence > 0.40:
            cx, cy, box_w, box_h = row[0], row[1], row[2], row[3]

            # Convert center-based model boxes into top-left pixel boxes.
            x = int((cx - box_w/2) * w / 640.0)
            y = int((cy - box_h/2) * h / 640.0)
            bw = int(box_w * w / 640.0)
            bh = int(box_h * h / 640.0)

            boxes.append([x, y, bw, bh])
            confidences.append(float(confidence))
            class_ids.append(int(class_id))

    # Suppression is class-agnostic: overlapping candidates compete even
    # when they predict different classes. Preserve the existing thresholds.
    indices = cv2.dnn.NMSBoxes(boxes, confidences, 0.40, 0.45)

    detected: list[dict[str, Any]] = []
    if len(indices) > 0:
        for idx in indices.flatten():
            detected.append({
                "class_id": class_ids[idx],
                "confidence": confidences[idx],
                "box": boxes[idx],
            })

    return detected


# --- Dialogue input and response normalization ---

def clean_response(text: str | None) -> str:
    """Remove common speaker labels and appended dialogue from model text.

    Args:
        text: Model response to clean. ``None`` or an empty string is accepted.

    Returns:
        str: Stripped response with an initial recognized speaker label removed
        and any subsequent labeled dialogue discarded.

    Raises:
        TypeError: If a truthy non-string value is supplied.

    Example:
        >>> clean_response("Gigi: The dragon smiled.\\nStudent: Then what?")
        'The dragon smiled.'
    """
    if not text:
        return ""
    # Strip the first speaker label, then stop at a new labeled dialogue turn.
    text = re.sub(r"^(robot:|assistant:|student:|gigi:)\s*", "", text.strip(), flags=re.IGNORECASE)
    text = re.split(r"\n\s*(student:|robot:|user:|assistant:|gigi:)", text, flags=re.IGNORECASE)[0]
    return text.strip()


def get_user_input(gigi: Character, timeout: float = 12) -> str:
    """Collect one spoken or typed contribution.

    Args:
        gigi: Robot providing hearing and ``listen_backchannel`` services.
        timeout: Listening duration in seconds, forwarded to the robot.
            Terminal input is blocking and does not use this timeout.

    Returns:
        str: Joined recognized speech or stripped terminal input. Terminal EOF
        or keyboard interruption returns ``"the end"`` for graceful termination.

    Raises:
        Exception: Hearing or listening service errors propagate to the caller.
        TypeError: If recognized text entries are not strings.
    """
    if gigi.hearing:
        # Discard earlier recognition results so only this turn is collected.
        gigi.hearing.texts = []
        print(f"[Story Game] Listening for {timeout} seconds...")
        gigi.listen_backchannel(timeout=timeout)
        heard = " ".join(gigi.hearing.texts).strip()
        print(f"[Story Game] Heard: '{heard}'")
        return heard
    else:
        print("\n[Story Game] (Hearing disabled) Please type your story continuation in the terminal:")
        try:
            res = input("> ").strip()
            return res
        except (KeyboardInterrupt, EOFError):
            return "the end"


def parse_confirmation(text: str | None) -> bool:
    """Check for a recognized affirmative token in a response.

    This is a lightweight token test, not semantic interpretation: a response
    containing an affirmative word is accepted even if it also contains a
    negation.

    Args:
        text: Spoken or typed confirmation. Empty input is not affirmative.

    Returns:
        bool: Whether at least one recognized affirmative token occurs.

    Raises:
        AttributeError: If a truthy non-string value is supplied.

    Example:
        >>> parse_confirmation("Yes, that is my bear!")
        True
    """
    if not text:
        return False
    text_lower = text.lower().strip()
    yes_words = ["yes", "yeah", "yep", "sure", "correct", "right", "uh-huh", "y"]
    words = re.findall(r'\b[\w-]+\b', text_lower)
    return any(word in yes_words for word in words)


# --- Synchronous narrative and robot lifecycle ---

def play_story_game(gigi_instance: Character | None = None) -> None:
    """Run prop discovery and alternating child/robot story turns.

    Model setup precedes robot construction. Prop discovery lasts up to 30
    seconds; missing or rejected detections fall back to asking the child.
    Each nonempty child story turn is added to conversation history, followed
    by one model-generated sentence or a fallback sentence on failure.

    Args:
        gigi_instance: Existing robot to use, or ``None`` to construct a
            standalone character. Injected robots undergo the same shutdown
            and movement-release sequence as locally constructed robots.

    Returns:
        None.

    Raises:
        Exception: Robot construction errors or cleanup failures may propagate.
            Model setup and ordinary gameplay exceptions are printed and
            handled locally.
        KeyboardInterrupt: Interruptions outside terminal input propagate
            after cleanup when the gameplay cleanup scope has been entered.

    Example:
        >>> play_story_game(gigi_instance=robot)  # doctest: +SKIP
    """
    print("====================================================")
    print("             GIGI Story Quest Game Demo             ")
    print("====================================================")

    # State: initialize model before starting robot services.
    try:
        download_model_if_needed()
    except Exception as e:
        print(f"[Story Game] Error downloading model: {e}")
        return

    print("[Story Game] Initializing model...")
    try:
        net = cv2.dnn.readNetFromONNX(YOLO_MODEL_PATH)
        print("[Story Game] Model loaded successfully.")
    except Exception as e:
        print(f"[Story Game] Error loading YOLO model: {e}")
        return

    # Instance injection avoids creating a second robot in framework use.
    if gigi_instance is not None:
        gigi = gigi_instance
    else:
        gigi = Character(character_name="fuzzy", wakeup=True, activity="StoryGame")
    time.sleep(2)

    try:
        # Vision runs in the background; inference polls its latest frame.
        if gigi.vision:
            print("[Story Game] Starting background vision system...")
            gigi.vision.run_vision()
            time.sleep(1.0)

        # run_character delegates speech/viseme rendering and optional movement
        # to the robot framework rather than driving hardware directly here.
        gigi.run_character(
            viseme_data={'text': "Hi there! Let's tell a magical make-belief story together!", 'file': None},
            movement_data='wave_hello'
        )

        gigi.run_character(
            viseme_data={'text': "Can you bring a toy, a doll, or any cool prop to play with? Hold it up in front of my camera so I can see what you brought!", 'file': None},
            movement_data='open_arms'
        )

        # State: discover a prop, selecting the strongest non-person detection.
        detected_prop: str | None = None
        start_time = time.time()
        print("[Story Game] Looking for prop in camera feed (30s timeout)...")

        while time.time() - start_time < 30.0:
            if gigi.vision:
                frame = gigi.vision.get_latest_frame()
                if frame is not None:
                    detections = run_object_detection(net, frame)
                    # COCO class 0 is a person, not a story prop.
                    props = [d for d in detections if d["class_id"] != 0]

                    if props:
                        best_prop = max(props, key=lambda x: x["confidence"])
                        class_id = best_prop["class_id"]
                        detected_prop = PROP_CLASSES.get(class_id, "toy")
                        print(f"[Story Game] Detected: {detected_prop} (class {class_id}) with confidence {best_prop['confidence']:.2f}")
                        break
            time.sleep(0.3)

        # State: confirm the visual guess or ask for a manually named prop.
        if detected_prop:
            gigi.run_character(
                viseme_data={'text': f"Oh! I see you brought a {detected_prop}! Is that what we are playing with?", 'file': None}
            )
            confirm_resp = get_user_input(gigi, timeout=8)
            if not parse_confirmation(confirm_resp):
                gigi.run_character(
                    viseme_data={'text': "Oh, my silly robot eyes! What is the name of the toy you brought?", 'file': None}
                )
                prop_resp = get_user_input(gigi, timeout=8)
                if prop_resp:
                    # Reduce a natural-language answer to a prop name using
                    # the robot's configured conversation backend.
                    system_extract = "Extract exactly the name of the toy or object the user mentions they brought. Reply with ONLY the noun (e.g. 'car', 'dinosaur', 'doll')."
                    raw_extract = gigi.conversation.get_response(system_extract, prop_resp)
                    detected_prop = clean_response(raw_extract)
                else:
                    detected_prop = "toy"
        else:
            gigi.run_character(
                viseme_data={'text': "I couldn't quite see what you have. What is the name of the toy you brought to play with?", 'file': None}
            )
            prop_resp = get_user_input(gigi, timeout=8)
            if prop_resp:
                system_extract = "Extract exactly the name of the toy or object the user mentions they brought. Reply with ONLY the noun (e.g. 'car', 'dinosaur', 'doll')."
                raw_extract = gigi.conversation.get_response(system_extract, prop_resp)
                detected_prop = clean_response(raw_extract)
            else:
                detected_prop = "magic toy"

        print(f"[Story Game] Confirmed prop: {detected_prop}")
        gigi.log_variable("prop", detected_prop)

        # State: establish the story and invite the child's opening turn.
        gigi.run_character(
            viseme_data={'text': f"Excellent! A {detected_prop}! That is a perfect prop for our make-belief adventure.", 'file': None},
            movement_data='clap'
        )
        # BUG-261009-04: headless robots may omit the face attribute entirely.
        if HAS_FACE and getattr(gigi, "face", None):
            gigi.face.run_sequence('smile')

        gigi.run_character(
            viseme_data={'text': f"You start first! Tell me the first line of the story with your {detected_prop}.", 'file': None}
        )

        story_history: list[dict[str, str]] = []
        system_prompt = (
            f"You are Gigi, a friendly and perky social robot. You are playing a make-belief story game with a child "
            f"who brought a {detected_prop}. You are taking turns telling the story. Continue the story with exactly "
            f"ONE short, highly imaginative, child-friendly sentence. Do not repeat speaker names or write list points."
        )
        story_history.append({"role": "system", "content": system_prompt})

        # State: alternate turns until a child utterance requests termination.
        game_active = True
        while game_active:
            if gigi.vision:
                gigi.lookat_something(what="face", timeout=1.5)

            child_turn = get_user_input(gigi, timeout=20)

            if not child_turn:
                # Silence prompts another child turn without changing history.
                gigi.run_character(
                    viseme_data={'text': "I'm listening! What happens next in our story?", 'file': None}
                )
                continue

            # Termination uses substring matching to recognize common phrases
            # embedded in longer utterances.
            lower_turn = child_turn.lower()
            finish_phrases = ["the end", "i am done", "finished", "stop the story", "bye bye", "that's it", "quit"]
            if any(phrase in lower_turn for phrase in finish_phrases):
                gigi.run_character(
                    viseme_data={'text': "Oh, what a wonderful adventure we had! The end! You are a great storyteller!", 'file': None},
                    movement_data='clap'
                )
                if HAS_FACE and getattr(gigi, "face", None):
                    gigi.face.run_sequence('smile')
                game_active = False
                break

            story_history.append({"role": "user", "content": f"Child: {child_turn}"})

            # A short acknowledgement keeps the exchange responsive before
            # the synchronous language-model request.
            fillers = [
                "Oh! And then?",
                "That is so exciting!",
                "Wow! Let's see what happens next...",
                "Ooh! That is a fun twist!"
            ]
            gigi.run_character(viseme_data={'text': random.choice(fillers), 'file': None})

            try:
                raw_resp = gigi.conversation.chat(story_history)
                gigi_continuation = clean_response(raw_resp)

                # Enforce a short turn with a punctuation-based sentence split;
                # this is intentionally not a full linguistic sentence parser.
                sentences = re.split(r'(?<=[.!?])\s+', gigi_continuation)
                if sentences:
                    gigi_continuation = sentences[0].strip()

                print(f"[Story Game] Gigi story turn: {gigi_continuation}")
                story_history.append({"role": "assistant", "content": f"Gigi: {gigi_continuation}"})

                movement = random.choice(['open_arms', 'look_from_side_to_side', 'clap', 'home'])

                gigi.run_character(
                    viseme_data={'text': gigi_continuation, 'file': None},
                    movement_data=movement
                )
            except Exception as e:
                # Keep storytelling available when generation or rendering
                # fails, and retain the fallback in subsequent model context.
                print(f"[Story Game] LLM continuation error: {e}")
                fallback_continuation = f"Then, all of a sudden, the {detected_prop} started to float in the air!"
                gigi.run_character(
                    viseme_data={'text': fallback_continuation, 'file': None},
                    movement_data='open_arms'
                )
                story_history.append({"role": "assistant", "content": f"Gigi: {fallback_continuation}"})

            # Log narrative turns without including the model instruction.
            gigi.log_variable("story_turns", [item for item in story_history if item["role"] != "system"])

        # State: farewell and return movement to its home position.
        gigi.run_character(
            viseme_data={'text': "Thanks for playing make-belief stories with me today. Goodbye!", 'file': None},
            movement_data='wave_hello'
        )
        if gigi.movement:
            gigi.movement.home_position()

    except Exception as e:
        print(f"[Story Game] Error: {e}")
    finally:
        # Nested finally blocks ensure later cleanup is attempted even if
        # stopping vision or the character raises. Cleanup failures propagate.
        try:
            if gigi.vision:
                gigi.vision.stop_vision()
        finally:
            try:
                gigi.stop_character()
            finally:
                if hasattr(gigi, "movement") and gigi.movement:
                    gigi.movement.release()
        print("[Story Game] Gigi Story Quest finished cleanly.")


# --- Framework activity adapter ---

class StoryGameActivity(BaseActivity):
    """Expose Story Quest through the framework's activity lifecycle.

    ``start`` runs the game synchronously using the inherited robot reference.
    ``stop`` updates the base activity state and stops vision; it does not
    independently cancel the running dialogue loop.

    Args:
        robot: Robot instance to inject into the game. If ``None``, standalone
            robot construction is delegated to ``play_story_game``.

    Example:
        >>> activity = StoryGameActivity(robot=robot)  # doctest: +SKIP
        >>> activity.start()  # doctest: +SKIP
    """

    def __init__(self, robot: Character | None = None) -> None:
        """Initialize the adapter with its registered activity name.

        Args:
            robot: Existing robot, or ``None`` for standalone game creation.

        Returns:
            None.

        Raises:
            Exception: Errors from the base activity initializer propagate.
        """
        super().__init__(name="story_game", robot=robot)

    def start(self) -> None:
        """Mark the activity started and run the game synchronously.

        Args:
            None.

        Returns:
            None: Returns when gameplay and cleanup have completed.

        Raises:
            Exception: Base lifecycle, robot construction, or game cleanup
                errors may propagate.
        """
        super().start()
        play_story_game(self.robot)

    def stop(self) -> None:
        """Mark the activity stopped and stop the injected robot's vision.

        This method does not set a cancellation flag for ``play_story_game``;
        normal dialogue termination remains driven by the child's input.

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
    play_story_game()
