"""Verify camera-based hand gestures using MediaPipe and OpenCV.

This hardware verification utility provides a standalone visual check of the
robot's camera input and hand-gesture recognition pipeline. It does not issue
robot motion commands. Run it directly to open camera index 0::

    python -m gigi.verification.hardware.verify_gestures

Dependencies:
    Python 3.10+, OpenCV with GUI/video-capture support, MediaPipe with the
    ``solutions.hands`` API, and NumPy. A working camera and graphical desktop
    are required for the interactive webcam loop.

Pipeline:
    The main thread mirrors camera frames, resizes them for inexpensive
    MediaPipe inference, and draws OpenCV overlays. MediaPipe supplies normalized
    landmark coordinates and handedness labels. A daemon worker classifies
    landmark snapshots using simple geometric heuristics; queues carry tasks
    and results between threads without blocking frame rendering.

Design:
    Gesture classification uses five Boolean finger states rather than a
    learned gesture classifier. This keeps the verification tool lightweight,
    but finger extension is orientation-dependent: the non-thumb fingers are
    considered extended when their tips are above their joints in image space.
    This is not an orientation-invariant or safety-critical recognizer.

    Recognition is throttled to approximately once every half-second using the
    timestamp of the latest received result. A bounded task queue limits the
    processing backlog. Left and right gesture labels retain their latest
    recognized values, so the HAPPY overlay reflects cached classifications,
    not a guarantee that both hands remain visible.

Lifecycle:
    ``run_webcam_optimized`` releases the camera, closes GUI windows, and stops
    the worker on exit. Call ``cleanup`` when using the recognizer without the
    webcam loop.
"""

from __future__ import annotations

import cv2
import mediapipe as mp
import numpy as np
import math
import threading
import time
from queue import Queue, Empty, Full
from collections import defaultdict
from typing import Any, Protocol, Sequence


# --- Landmark and Queue Contracts ---


class Landmark(Protocol):
    """Structural interface for the normalized coordinates used here.

    MediaPipe landmark objects satisfy this interface; callers may also provide
    objects with numeric ``x`` and ``y`` attributes for offline verification.
    Depth and landmark confidence fields are not used.
    """

    x: float
    y: float


GestureTask = tuple[Sequence[Landmark], str, float]
GestureResult = tuple[str, str, float]


# --- Recognizer Initialization ---


class OptimizedHandGestureRecognizer:
    """Detect and display a small vocabulary of hand gestures.

    The calling thread owns MediaPipe inference and the OpenCV interface.
    A single worker consumes gesture tasks and publishes classification results.
    Hand labels and display state are updated by the calling thread through
    ``process_results``.

    Gesture IDs:
        0: Unknown.
        1: Thumbs Up.
        2: Thumbs Down.
        5: Rock/Fist.
        6: Open Hand.
        7: Pointing.

    Examples:
        Interactive verification::

            recognizer = OptimizedHandGestureRecognizer()
            recognizer.run_webcam_optimized()

        Processing externally supplied BGR frames::

            recognizer = OptimizedHandGestureRecognizer()
            try:
                annotated_frame = recognizer.process_frame_optimized(frame)
            finally:
                recognizer.cleanup()
    """

    def __init__(self) -> None:
        """Initialize MediaPipe, classification state, and the worker thread.

        Args:
            None.

        Returns:
            None.

        Raises:
            AttributeError: If the installed MediaPipe lacks ``solutions``.
            Exception: If MediaPipe cannot initialize its hand detector.
        """
        self.mp_drawing = mp.solutions.drawing_utils
        self.mp_drawing_styles = mp.solutions.drawing_styles
        self.mp_hands = mp.solutions.hands

        # The lightweight model and small processing frames favor responsiveness
        # over maximum detection accuracy. Two hands enable the HAPPY overlay.
        self.hands = self.mp_hands.Hands(
            static_image_mode=False,
            model_complexity=0,
            min_detection_confidence=0.7,
            min_tracking_confidence=0.5,
            max_num_hands=2,
        )

        self.gesture_names: dict[int, str] = {
            0: "Unknown",
            1: "Thumbs Up",
            2: "Thumbs Down",
            5: "Rock/Fist",
            6: "Open Hand",
            7: "Pointing",
        }

        # MediaPipe's 21-landmark layout, ordered thumb through little finger.
        # The thumb's corresponding intermediate joint is its IP, not a PIP.
        self.finger_tip_ids: list[int] = [4, 8, 12, 16, 20]
        self.finger_pip_ids: list[int] = [3, 6, 10, 14, 18]
        self.finger_mcp_ids: list[int] = [2, 5, 9, 13, 17]

        self.MAX_QUEUE_SIZE: int = 3
        self.gesture_queue: Queue[GestureTask | None] = Queue(
            maxsize=self.MAX_QUEUE_SIZE
        )
        self.result_queue: Queue[GestureResult] = Queue()
        self.stop_event = threading.Event()
        self.current_gesture: str = "Unknown"
        self.current_hand_type: str = ""

        self.left_hand_gesture: str = "Unknown"
        self.right_hand_gesture: str = "Unknown"

        self.gesture_counter: defaultdict[str, int] = defaultdict(int)
        self.last_recognition_time: float = 0.0
        self.recognition_interval: float = 0.5

        self.worker_thread = threading.Thread(
            target=self.gesture_worker,
            daemon=True,
        )
        self.worker_thread.start()

    # --- Worker Thread and Result Transfer ---

    def gesture_worker(self) -> None:
        """Classify queued landmark snapshots until shutdown is requested.

        Each task contains landmarks, a handedness label, and its capture
        timestamp. The bounded input queue decouples recognition from rendering.
        A ``None`` sentinel or ``stop_event`` requests shutdown. Every dequeued
        item, including the sentinel, receives a matching ``task_done`` call.

        Args:
            None.

        Returns:
            None.

        Notes:
            Recognition exceptions are logged and converted into an Unknown
            result so one malformed task does not terminate the worker.
        """
        while not self.stop_event.is_set():
            try:
                task = self.gesture_queue.get(timeout=0.1)
            except Empty:
                continue

            try:
                if task is None:
                    break

                landmarks, hand_type, timestamp = task
                try:
                    gesture_id = self.recognize_gesture_fast(landmarks)
                    gesture_name = self.gesture_names[gesture_id]

                    if gesture_name != "Unknown":
                        self.gesture_counter[gesture_name] += 1

                    self.result_queue.put((gesture_name, hand_type, timestamp))
                except Exception as e:
                    print(f"[ERROR] Gesture recognition failed: {str(e)}")
                    self.result_queue.put(("Unknown", hand_type, timestamp))
            except Exception as e:
                print(f"[ERROR] Gesture worker error: {str(e)}")
            finally:
                self.gesture_queue.task_done()

    def process_results(self) -> None:
        """Drain available worker results without blocking the calling thread.

        Left/right labels and the most recent recognition timestamp are updated
        in queue order. Call this from the frame-processing thread, not from a
        second concurrent consumer.

        Args:
            None.

        Returns:
            None.
        """
        while True:
            try:
                gesture_name, hand_type, timestamp = (
                    self.result_queue.get_nowait()
                )
            except Empty:
                break

            try:
                if hand_type == "Left":
                    self.left_hand_gesture = gesture_name
                elif hand_type == "Right":
                    self.right_hand_gesture = gesture_name

                self.current_gesture = gesture_name
                self.current_hand_type = hand_type
                self.last_recognition_time = timestamp
            finally:
                self.result_queue.task_done()

    # --- Geometric Gesture Classification ---

    def get_finger_states_fast(
        self, landmarks: Sequence[Landmark]
    ) -> tuple[bool, bool, bool, bool, bool]:
        """Estimate extension of the thumb, index, middle, ring, and little finger.

        The thumb is extended when its tip is farther from landmark 9 (middle
        finger MCP, used as a palm reference) than its IP joint is. Distances
        are Euclidean in normalized image coordinates::

            distance = sqrt((x - palm_x)**2 + (y - palm_y)**2)

        For each other finger, extension requires ``y_tip < y_pip`` and
        ``y_tip < y_mcp``. Image y increases downward, so smaller y means higher
        in the frame. These comparisons assume a generally upright hand.
        Distances are normalized-coordinate distances, not physical lengths.

        Args:
            landmarks: At least 21 objects with finite numeric ``x`` and ``y``
                coordinates in MediaPipe landmark order.

        Returns:
            Five Boolean extension states in thumb-to-little-finger order.

        Raises:
            ValueError: If landmarks are missing, malformed, or non-finite.
        """
        try:
            if len(landmarks) < 21:
                raise ValueError("At least 21 hand landmarks are required.")
            if not all(
                math.isfinite(lm.x) and math.isfinite(lm.y)
                for lm in landmarks[:21]
            ):
                raise ValueError("Landmark coordinates must be finite.")
        except (TypeError, AttributeError, IndexError) as e:
            raise ValueError(
                "Landmarks must contain numeric x and y coordinates."
            ) from e

        thumb_tip = landmarks[4]
        thumb_ip = landmarks[3]
        palm_center = landmarks[9]

        # hypot computes sqrt(dx**2 + dy**2) without an explicit division and
        # avoids unnecessary overflow in the intermediate squared components.
        thumb_tip_distance = math.hypot(
            thumb_tip.x - palm_center.x,
            thumb_tip.y - palm_center.y,
        )
        thumb_ip_distance = math.hypot(
            thumb_ip.x - palm_center.x,
            thumb_ip.y - palm_center.y,
        )

        fingers = [thumb_tip_distance > thumb_ip_distance]
        for i in range(1, 5):
            tip_y = landmarks[self.finger_tip_ids[i]].y
            pip_y = landmarks[self.finger_pip_ids[i]].y
            mcp_y = landmarks[self.finger_mcp_ids[i]].y
            fingers.append(tip_y < pip_y and tip_y < mcp_y)

        return (
            fingers[0],
            fingers[1],
            fingers[2],
            fingers[3],
            fingers[4],
        )

    def recognize_gesture_fast(self, landmarks: Sequence[Landmark]) -> int:
        """Map the five-finger extension pattern to a gesture ID.

        The Boolean tuple acts as a readable five-bit mask ordered thumb,
        index, middle, ring, little finger. All unlisted patterns are Unknown.
        A thumb-only pattern needs an additional direction check.

        Args:
            landmarks: MediaPipe-ordered normalized hand landmarks.

        Returns:
            A gesture ID from ``gesture_names``. Invalid or non-finite landmark
            input returns 0 (Unknown) rather than producing a false gesture.
        """
        try:
            finger_pattern = self.get_finger_states_fast(landmarks)
        except ValueError:
            return 0

        if finger_pattern == (True, False, False, False, False):
            return self._check_thumb_direction(landmarks)

        gesture_patterns = {
            (False, False, False, False, False): 5,  # No extended fingers.
            (True, True, True, True, True): 6,       # All fingers extended.
            (False, True, False, False, False): 7,  # Index finger only.
        }
        return gesture_patterns.get(finger_pattern, 0)

    def _check_thumb_direction(self, landmarks: Sequence[Landmark]) -> int:
        """Distinguish thumbs up from thumbs down using tip/wrist height.

        Args:
            landmarks: Valid normalized hand landmarks; indices 0 and 4 must
                contain the wrist and thumb tip respectively.

        Returns:
            1 if the thumb tip is above the wrist, otherwise 2. Equal heights
            retain the existing thumbs-down classification.

        Raises:
            IndexError: If required landmarks are absent.
            AttributeError: If a landmark lacks a ``y`` coordinate.
            TypeError: If the coordinates cannot be compared.
        """
        thumb_tip_y = landmarks[4].y
        wrist_y = landmarks[0].y
        return 1 if thumb_tip_y < wrist_y else 2

    def check_happy_gesture(self) -> bool:
        """Check whether both cached hand labels are open hands or fists.

        Args:
            None.

        Returns:
            True if each hand's latest gesture is Open Hand or Rock/Fist.
            The two hands may show different gestures from that pair.
        """
        happy_gestures = ["Open Hand", "Rock/Fist"]
        left_is_happy = self.left_hand_gesture in happy_gestures
        right_is_happy = self.right_hand_gesture in happy_gestures
        return left_is_happy and right_is_happy

    # --- OpenCV Visualization ---

    def draw_optimized_landmarks(
        self, image: np.ndarray, hand_landmarks: Any
    ) -> None:
        """Draw fingertips and wrist directly onto a BGR image.

        Args:
            image: Writable OpenCV image with shape ``(height, width, 3)``.
            hand_landmarks: MediaPipe-style object with a ``landmark`` sequence
                containing normalized coordinates.

        Returns:
            None. The supplied image is modified in place.

        Raises:
            ValueError: If the image shape or coordinate values are invalid.
            AttributeError: If the landmark container has the wrong structure.
            IndexError: If required landmarks are absent.
            cv2.error: If OpenCV cannot draw onto the supplied image.
        """
        h, w, _ = image.shape
        key_points = [4, 8, 12, 16, 20, 0]

        # MediaPipe coordinates are already normalized to the image dimensions.
        # Convert to display pixels only here, not before classification.
        for idx in key_points:
            landmark = hand_landmarks.landmark[idx]
            cx, cy = int(landmark.x * w), int(landmark.y * h)
            cv2.circle(image, (cx, cy), 5, (0, 255, 0), -1)

    def draw_gesture_info_fast(
        self,
        image: np.ndarray,
        hand_landmarks: Any,
        hand_type: str,
        gesture: str,
    ) -> None:
        """Draw a measured, padded gesture label near the top of the frame.

        Args:
            image: Writable BGR image.
            hand_landmarks: Landmark container; a false-valued container skips
                drawing. Coordinates are not otherwise needed for this panel.
            hand_type: Handedness label; Right aligns the panel to the right.
            gesture: Human-readable gesture name.

        Returns:
            None. The supplied image is modified in place.

        Raises:
            ValueError: If the image does not have three dimensions.
            cv2.error: If OpenCV text measurement or drawing fails.
        """
        if not hand_landmarks:
            return

        h, w, _ = image.shape
        display_text = f"{hand_type}: {gesture}"
        font = cv2.FONT_HERSHEY_SIMPLEX
        font_scale = 0.6
        font_thickness = 2

        (text_width, text_height), baseline = cv2.getTextSize(
            display_text, font, font_scale, font_thickness
        )

        # Include the text baseline so descenders fit inside the background.
        padding = 10
        box_width = text_width + padding * 2
        box_height = text_height + baseline + padding * 2
        x_pos = w - box_width - 10 if hand_type == "Right" else 10
        y_pos = 50

        cv2.rectangle(
            image,
            (x_pos, y_pos - box_height),
            (x_pos + box_width, y_pos),
            (0, 0, 0),
            -1,
        )
        cv2.rectangle(
            image,
            (x_pos, y_pos - box_height),
            (x_pos + box_width, y_pos),
            (255, 255, 255),
            2,
        )
        cv2.putText(
            image,
            display_text,
            (x_pos + padding, y_pos - padding - baseline),
            font,
            font_scale,
            (255, 255, 255),
            font_thickness,
        )

    def draw_happy_message(self, image: np.ndarray) -> None:
        """Draw a centered HAPPY message on a green background.

        Args:
            image: Writable BGR image.

        Returns:
            None. The supplied image is modified in place.

        Raises:
            ValueError: If the image does not have three dimensions.
            cv2.error: If OpenCV text measurement or drawing fails.
        """
        h, w, _ = image.shape
        happy_text = "HAPPY! :)"
        font = cv2.FONT_HERSHEY_SIMPLEX
        font_scale = 1.5
        font_thickness = 3

        (text_width, text_height), baseline = cv2.getTextSize(
            happy_text, font, font_scale, font_thickness
        )
        x_center = (w - text_width) // 2
        y_center = h // 2
        padding = 20

        # OpenCV text positions specify the baseline, not the top-left corner.
        top_left = (
            x_center - padding,
            y_center - text_height - padding,
        )
        bottom_right = (
            x_center + text_width + padding,
            y_center + baseline + padding,
        )
        cv2.rectangle(image, top_left, bottom_right, (0, 255, 0), -1)
        cv2.rectangle(image, top_left, bottom_right, (255, 255, 255), 3)
        cv2.putText(
            image,
            happy_text,
            (x_center, y_center),
            font,
            font_scale,
            (0, 0, 0),
            font_thickness,
        )

    def draw_gesture_stats(self, image: np.ndarray) -> None:
        """Draw the latest left/right gesture labels in the lower-left corner.

        Args:
            image: Writable BGR image.

        Returns:
            None. The supplied image is modified in place.

        Raises:
            ValueError: If the image does not have three dimensions.
            cv2.error: If OpenCV drawing fails.

        Notes:
            The panel displays cached labels, not the accumulated recognition
            counts in ``gesture_counter``.
        """
        h, w, _ = image.shape
        start_y = h - 120
        x_pos = 10

        cv2.rectangle(
            image,
            (x_pos, start_y - 10),
            (x_pos + 200, h - 10),
            (50, 50, 50),
            -1,
        )
        cv2.rectangle(
            image,
            (x_pos, start_y - 10),
            (x_pos + 200, h - 10),
            (255, 255, 255),
            2,
        )

        y_offset = 30
        cv2.putText(
            image,
            f"Left: {self.left_hand_gesture}",
            (x_pos + 5, start_y + y_offset),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.4,
            (0, 255, 255),
            1,
        )
        y_offset += 20
        cv2.putText(
            image,
            f"Right: {self.right_hand_gesture}",
            (x_pos + 5, start_y + y_offset),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.4,
            (0, 255, 255),
            1,
        )

    # --- Frame Processing ---

    def process_frame_optimized(self, image: np.ndarray) -> np.ndarray:
        """Mirror, recognize, and annotate one camera frame.

        MediaPipe's handedness convention assumes mirrored/selfie input.
        Inference uses a 320-by-240 RGB image, while overlays use the mirrored
        image at its original resolution. Landmark coordinates remain
        normalized throughout: resizing does not require rescaling them.

        Args:
            image: Nonempty uint8 BGR image with shape ``(height, width, 3)``.

        Returns:
            A mirrored BGR image with landmarks and gesture overlays.

        Raises:
            ValueError: If the image is empty or has an unsupported shape/type.
            cv2.error: If image conversion, resizing, or drawing fails.
            Exception: If MediaPipe inference fails.

        Notes:
            Call from a single thread. Classification is asynchronous, so the
            displayed gesture may belong to an earlier frame.
        """
        if (
            not isinstance(image, np.ndarray)
            or image.ndim != 3
            or image.shape[2] != 3
            or image.size == 0
            or image.dtype != np.uint8
        ):
            raise ValueError("Expected a nonempty uint8 BGR image.")

        current_time = time.time()
        image = cv2.flip(image, 1)
        processing_image = cv2.resize(image, (320, 240))
        rgb_image = cv2.cvtColor(processing_image, cv2.COLOR_BGR2RGB)

        # MediaPipe consumes this buffer read-only; drawing uses another image.
        rgb_image.flags.writeable = False
        results = self.hands.process(rgb_image)
        self.process_results()

        if results.multi_hand_landmarks and results.multi_handedness:
            for hand_landmarks, handedness in zip(
                results.multi_hand_landmarks, results.multi_handedness
            ):
                hand_type = handedness.classification[0].label

                # Normalized x/y coordinates apply to both the resized input
                # and full-size display. Dividing them by 320/240 again would
                # incorrectly place all overlay points near the top-left.
                self.draw_optimized_landmarks(image, hand_landmarks)

                if (
                    current_time - self.last_recognition_time
                    > self.recognition_interval
                ):
                    try:
                        self.gesture_queue.put_nowait(
                            (hand_landmarks.landmark, hand_type, current_time)
                        )
                    except Full:
                        # Drop this snapshot rather than block the camera loop.
                        pass

                current_hand_gesture = (
                    self.left_hand_gesture
                    if hand_type == "Left"
                    else self.right_hand_gesture
                )
                self.draw_gesture_info_fast(
                    image, hand_landmarks, hand_type, current_hand_gesture
                )

        if self.check_happy_gesture():
            self.draw_happy_message(image)
        self.draw_gesture_stats(image)
        return image

    # --- Camera Loop and Resource Lifecycle ---

    def cleanup(self) -> None:
        """Stop the recognition worker and release the MediaPipe detector.

        This method is safe to call repeatedly. It does not release external
        camera objects or close OpenCV windows; the webcam loop owns those
        resources. Once cleaned up, the recognizer cannot process more frames.

        Args:
            None.

        Returns:
            None.

        Raises:
            Exception: If MediaPipe fails while closing its detector.
        """
        self.stop_event.set()
        try:
            self.gesture_queue.put_nowait(None)
        except Full:
            # The worker also checks stop_event, so a full queue cannot prevent
            # shutdown. Joining ensures it finishes any current classification.
            pass

        if threading.current_thread() is not self.worker_thread:
            self.worker_thread.join()

        if self.hands is not None:
            try:
                self.hands.close()
            finally:
                self.hands = None

    def run_webcam_optimized(self) -> None:
        """Run the interactive verification loop using camera index 0.

        Camera properties request 640-by-480 capture at 30 FPS with a small
        buffer; actual support depends on the camera and OpenCV backend.
        Press ``q`` to quit or ``r`` to reset counts and cached hand labels.

        Args:
            None.

        Returns:
            None. Resources are released when the loop exits.

        Raises:
            cv2.error: If capture configuration or GUI operations fail.
            Exception: If frame processing or cleanup fails.

        Notes:
            KeyboardInterrupt is handled as a normal stop request. Failed
            capture reads terminate the loop instead of spinning indefinitely.
            The FPS heuristic measures successful reads; it is not a benchmark
            of gesture-worker throughput.
        """
        cap = None
        try:
            cap = cv2.VideoCapture(0)
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
            cap.set(cv2.CAP_PROP_FPS, 30)
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)

            fps_count = 0
            fps_start = time.time()
            frame_skip = 0

            print("[INFO] Starting optimized hand gesture recognition...")
            print("[INFO] Controls: 'q' to quit, 'r' to reset stats")
            print(
                "[INFO] Show both hands with open palms or fists "
                "for HAPPY message!"
            )

            while cap.isOpened():
                ret, frame = cap.read()
                if not ret:
                    print("[ERROR] Unable to read a frame from the camera.")
                    break

                fps_count += 1
                if frame_skip > 0:
                    frame_skip -= 1
                    continue

                processed_frame = self.process_frame_optimized(frame)

                if fps_count >= 30:
                    now = time.time()
                    elapsed = now - fps_start
                    # Wall-clock adjustments or coarse resolution can produce
                    # a nonpositive interval. Do not divide by it.
                    if elapsed > 0 and math.isfinite(elapsed):
                        fps = fps_count / elapsed
                        if fps < 15:
                            frame_skip = 1
                        elif fps > 25:
                            frame_skip = 0
                    fps_count = 0
                    fps_start = now

                cv2.imshow("Hand Gesture Recognition", processed_frame)
                key = cv2.waitKey(1) & 0xFF
                if key == ord("q"):
                    break
                elif key == ord("r"):
                    self.gesture_counter.clear()
                    self.left_hand_gesture = "Unknown"
                    self.right_hand_gesture = "Unknown"
                    print("[INFO] Reset gesture counters")

        except KeyboardInterrupt:
            print("\n[INFO] Stopping...")
        finally:
            # Nested finally blocks ensure every owned resource receives a
            # cleanup attempt even if another cleanup operation raises.
            try:
                self.cleanup()
            finally:
                try:
                    if cap is not None:
                        cap.release()
                finally:
                    cv2.destroyAllWindows()


# --- Command-Line Entry Point ---


def main() -> None:
    """Start webcam verification and report application-level failures.

    Args:
        None.

    Returns:
        None.

    Notes:
        Ordinary exceptions are printed rather than propagated. The webcam
        loop owns resource cleanup, including when processing fails.
    """
    try:
        recognizer = OptimizedHandGestureRecognizer()
        recognizer.run_webcam_optimized()
    except Exception as e:
        print(f"[ERROR] Application error: {str(e)}")


if __name__ == "__main__":
    main()
