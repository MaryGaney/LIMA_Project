"""Vision support utilities for the Gigi robot perception pipeline.

This module connects camera-derived image crops and MediaPipe landmarks to face
identity, facial emotion, hand gesture, and spatial tracking information. Camera
capture and worker-thread creation are owned by callers; the helpers here process
BGR NumPy images, exchange results through queues, and maintain a bounded cache
of recently observed faces.

Components:
    * ``FaceDatabase`` persists names and face embeddings in a pickle file under
      the configured resources directory.
    * ``EmotionDetector`` delegates multi-class facial emotion classification to
      DeepFace.
    * Worker functions perform expensive inference outside the camera loop.
    * ``GestureRecognizer`` classifies simple gestures using landmark distances.
    * ``ImprovedFaceCache`` maintains stable track IDs using coarse position
      buckets and bounding-box intersection over union (IoU). Capacity eviction
      removes the least recently seen track; TTL eviction is explicitly invoked
      by the caller.
    * ``MediaPipeInitializers`` configures face mesh and hand landmark trackers.
    * ``VisionHelpers`` renders overlays and exports robot-facing perception
      records, including normalized offsets for a torso-mounted camera.

Dependencies:
    OpenCV and NumPy are required. ``face_recognition``, MediaPipe, and DeepFace
    are optional at import time, but are needed for their respective features.
    Their model downloads, runtime dependencies, and CPU/GPU selection are
    managed by those libraries and the surrounding application. No camera,
    actuator, or worker thread is opened automatically by this module.

Design notes:
    Images are BGR unless explicitly converted to RGB for a model. Bounding
    boxes use ``(x_min, y_min, x_max, y_max)`` pixel coordinates. Cache IDs are
    local tracking IDs, not persistent face identities. IoU provides spatial
    association for steadier tracking, not numeric bounding-box smoothing.

    Queue workers use a caller-provided stop event and accept ``None`` as a
    shutdown sentinel. Each dequeued item is acknowledged, including sentinels
    and empty crops. Workers do not drain queues after the stop event is set.

Security:
    Pickle databases must come from trusted sources: unpickling can execute
    arbitrary code. Database writes are best-effort and are not transactional.
    Callers must serialize concurrent database access if multiple workers share
    one database.

Example:
    >>> cache = ImprovedFaceCache()
    >>> face_id = cache.get_face_id(160, 120, (120, 80, 200, 160))
    >>> cache.update_face(face_id, "emotion", "happy")
    >>> cache.get_face_data(face_id)["emotion"]
    'happy'
"""

import cv2
import numpy as np

try:
    import face_recognition
except ImportError:
    face_recognition = None

import pickle
import os

try:
    import mediapipe as mp
except ImportError:
    mp = None

from collections import defaultdict

try:
    from deepface import DeepFace
except ImportError:
    DeepFace = None

import time
import threading
from queue import Queue, Empty
import traceback
import random
from typing import Any, Optional, Sequence

from gigi.core.config import RESOURCES_DIR


# --- Shared configuration ---

DB_PATH: str = str(RESOURCES_DIR / "emoface_2.pkl")

TOLERANCE: float = 0.6
MAX_QUEUE_SIZE: int = 2
POSITION_MARGIN: int = 80
RECOGNITION_INTERVAL: float = 5.0
OVERLAP_THRESHOLD: float = 0.6


# --- Persistent face identity and emotion inference ---

class FaceDatabase:
    """Store persistent face names and embeddings for identity comparison.

    The pickle payload is a pair of parallel lists: names and embeddings.
    Duplicate names are allowed in those lists; ``face_encodings_dict`` exposes
    the most recently loaded or saved embedding for each name. Persistence
    failures are suppressed to preserve the perception pipeline's best-effort
    behavior.

    Args:
        db_path: Trusted pickle database path. Defaults to the configured
            resources directory.

    Attributes:
        known_names: Names in the same order as ``known_encodings``.
        known_encodings: Embeddings consumed by ``face_recognition``.
        face_encodings_dict: Name-to-embedding lookup.
        db_path: Database location.

    Example:
        >>> database = FaceDatabase()
        >>> isinstance(database.known_names, list)
        True
    """

    def __init__(self, db_path: str = DB_PATH) -> None:
        """Initialize empty storage and attempt to load the database.

        Args:
            db_path: Trusted pickle file to read and subsequently overwrite.

        Returns:
            None.
        """
        self.db_path = db_path
        self.known_names: list[str] = []
        self.known_encodings: list[np.ndarray] = []
        self.face_encodings_dict: dict[str, np.ndarray] = {}
        self.load_db()

    def load_db(self) -> None:
        """Load names and embeddings if the configured file exists.

        Returns:
            None. Missing files and read/deserialization errors are tolerated.

        Notes:
            Only load trusted files. The payload is expected to contain two
            parallel collections; this method does not validate the schema.
        """
        if os.path.exists(self.db_path):
            try:
                with open(self.db_path, 'rb') as f:
                    self.known_names, self.known_encodings = pickle.load(f)
                self.face_encodings_dict = {
                    name: encoding
                    for name, encoding in zip(
                        self.known_names, self.known_encodings
                    )
                }
            except Exception:
                pass

    def save_face_img_to_db(self, name: str, img: str) -> None:
        """Extract and persist embeddings from faces in an image file.

        MediaPipe landmarks define a padded crop for each detected face. The
        crop is resized to half resolution before ``face_recognition`` extracts
        an embedding. Each successfully processed face is stored under ``name``.

        Args:
            name: Identity label to associate with extracted embeddings.
            img: Image path accepted by ``cv2.imread``.

        Returns:
            None. Image, model, and persistence errors are reported or suppressed
            rather than propagated.

        Notes:
            Requires MediaPipe and ``face_recognition``. The mesh is retained
            as ``self.face_mesh``; callers managing its lifecycle may close it.
        """
        try:
            frame = cv2.imread(img)
            h, w = frame.shape[:2]
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            mpi = MediaPipeInitializers()
            self.face_mesh = mpi.initialize_face_mesh()
            face_results = self.face_mesh.process(rgb)
            print(f'Face results: {face_results}')
            if face_results.multi_face_landmarks:
                for face_landmarks in face_results.multi_face_landmarks:
                    # Convert normalized landmarks to pixel coordinates, pad
                    # the crop, and keep it within the image boundaries.
                    x_coords = [lm.x * w for lm in face_landmarks.landmark]
                    y_coords = [lm.y * h for lm in face_landmarks.landmark]

                    x_min = max(int(min(x_coords)) - 30, 0)
                    x_max = min(int(max(x_coords)) + 30, w)
                    y_min = max(int(min(y_coords)) - 30, 0)
                    y_max = min(int(max(y_coords)) + 30, h)

                    if x_max <= x_min or y_max <= y_min:
                        continue

                    face_crop = frame[y_min:y_max, x_min:x_max]
                    small_face = cv2.resize(
                        face_crop, (0, 0), fx=0.5, fy=0.5
                    )
                    face_crop_rgb = cv2.cvtColor(
                        small_face, cv2.COLOR_BGR2RGB
                    )
                    face_encodings = face_recognition.face_encodings(
                        face_crop_rgb
                    )
                    if not face_encodings:
                        print(
                            "Warning in save_face_img_to_db: "
                            "No face encodings found."
                        )
                        return None
                    self.save_face_to_db(name, face_encodings[0])
        except Exception as e:
            print(f"Error in save_face_img_to_db: {e}")

    def close(self) -> None:
        """Close the retained face mesh, if present."""
        face_mesh = getattr(self, 'face_mesh', None)
        if face_mesh is not None:
            face_mesh.close()
            self.face_mesh = None

    def save_face_to_db(self, name: str, encoding: np.ndarray) -> None:
        """Append a labeled embedding and overwrite the database file.

        Args:
            name: Persistent identity label.
            encoding: Face embedding compatible with ``face_recognition``.

        Returns:
            None. Storage errors are suppressed.

        Notes:
            In-memory collections are updated before writing. A failed write
            therefore does not roll back the in-memory addition. Parent
            directories are not created automatically.
        """
        try:
            self.known_names.append(name)
            self.known_encodings.append(encoding)
            self.face_encodings_dict[name] = encoding

            with open(self.db_path, 'wb') as f:
                pickle.dump((self.known_names, self.known_encodings), f)
        except Exception:
            pass

    def recognize_face_once(
        self,
        encoding: np.ndarray,
        tolerance: float = TOLERANCE,
    ) -> tuple[str, bool, str, float]:
        """Compare one embedding against the database.

        The minimum embedding distance selects the candidate identity.
        ``compare_faces`` then decides whether that candidate meets the supplied
        tolerance. Unmatched faces receive a temporary label but are not saved.

        Args:
            encoding: Query face embedding.
            tolerance: Maximum accepted distance used by ``face_recognition``.

        Returns:
            A tuple of ``(name, is_new, closest_name, closest_distance)``.
            ``is_new`` is false only for a recognized identity. An empty
            database returns a temporary ID, true, ``"None"``, and ``1.0``.
            Comparison errors also fall back to a temporary ID.

        Notes:
            Temporary labels are random and are not guaranteed to be unique.
            This method prints diagnostics for recognition troubleshooting.
        """
        print("[Face Recognition Debug] Trying to recognize a detected face...")
        num_db_faces = len(self.known_encodings)
        print(
            f"[Face Recognition Debug] Database contains "
            f"{num_db_faces} registered face(s)."
        )

        if not self.known_encodings:
            print(
                "[Face Recognition Debug] Database is empty. "
                "Face registered as new ID."
            )
            return self.generate_face_id(), True, "None", 1.0

        best_name = "None"
        min_distance = 1.0
        matched_name = None
        is_recognized = False

        try:
            face_distances = face_recognition.face_distance(
                self.known_encodings, encoding
            )
            if len(face_distances) > 0:
                best_match_idx = np.argmin(face_distances)
                min_distance = float(face_distances[best_match_idx])
                best_name = self.known_names[best_match_idx]

                print(
                    f"[Face Recognition Debug] Closest database face: "
                    f"'{best_name}' with distance: {min_distance:.4f} "
                    f"(tolerance threshold: {tolerance})"
                )

                matches = face_recognition.compare_faces(
                    self.known_encodings, encoding, tolerance=tolerance
                )
                if matches[best_match_idx]:
                    matched_name = best_name
                    is_recognized = True
                    print(
                        f"[Face Recognition Debug] Face successfully "
                        f"recognized as '{matched_name}'!"
                    )
                else:
                    print(
                        f"[Face Recognition Debug] Distance "
                        f"{min_distance:.4f} exceeds tolerance {tolerance}. "
                        "Face not recognized."
                    )
            else:
                print(
                    "[Face Recognition Debug] Failed to compute face distances."
                )
        except Exception as e:
            print(f"[Face Recognition Debug] Error during face comparison: {e}")

        if is_recognized and matched_name:
            return matched_name, False, best_name, min_distance

        new_id = self.generate_face_id()
        print(f"[Face Recognition Debug] Assigned new temporary ID: '{new_id}'")
        return new_id, True, best_name, min_distance

    def generate_face_id(self) -> str:
        """Generate a temporary, non-persistent identity label.

        Returns:
            ``"face_"`` followed by a random integer from 1000 through 9999.
            Collisions are possible; cache tracking IDs are allocated separately.
        """
        return f"face_{random.randint(1000, 9999)}"


class EmotionDetector:
    """Classify facial emotion using DeepFace's dominant emotion output.

    DeepFace typically distinguishes angry, disgust, fear, happy, sad, surprise,
    and neutral. Labels are returned unchanged; unavailable inference or invalid
    input produces ``"Unknown"``.
    """

    @staticmethod
    def detect_emotion(face_crop: np.ndarray) -> str:
        """Infer the dominant emotion from a BGR face crop.

        Args:
            face_crop: BGR image array. Both dimensions must be at least
                20 pixels to run inference.

        Returns:
            DeepFace's dominant emotion label, or ``"Unknown"`` if the crop is
            too small, malformed, or inference fails.

        Notes:
            Detection enforcement is disabled because callers already provide
            a face crop. If DeepFace returns multiple records, only the first
            record is used.
        """
        try:
            if face_crop.shape[0] < 20 or face_crop.shape[1] < 20:
                return "Unknown"
            face_rgb = cv2.cvtColor(face_crop, cv2.COLOR_BGR2RGB)
            result = DeepFace.analyze(
                face_rgb,
                actions=['emotion'],
                enforce_detection=False,
                silent=True,
            )
            if isinstance(result, list):
                return result[0]['dominant_emotion']
            return result['dominant_emotion']
        except Exception:
            return "Unknown"


# --- Spatial association ---

class GeometryUtils:
    """Provide bounding-box geometry for associating consecutive detections."""

    @staticmethod
    def calculate_iou(
        box1: Sequence[float],
        box2: Sequence[float],
    ) -> float:
        """Calculate bounding-box intersection over union.

        Args:
            box1: First ``(x_min, y_min, x_max, y_max)`` bounding box.
            box2: Second bounding box in the same coordinate system.

        Returns:
            Intersection area divided by union area, or zero when the union
            is not positive. Valid, finite, ordered boxes yield values in
            ``[0, 1]``.

        Raises:
            ValueError: A box cannot be unpacked into four coordinates.
            TypeError: Coordinates do not support the required arithmetic.

        Notes:
            Coordinates are expected to be finite and ordered. Intersection
            widths and heights are clamped at zero for disjoint boxes. This
            overlap score supports track association; it does not average or
            smooth the box coordinates.

        Example:
            >>> GeometryUtils.calculate_iou((0, 0, 10, 10), (0, 0, 10, 10))
            1.0
        """
        x1_min, y1_min, x1_max, y1_max = box1
        x2_min, y2_min, x2_max, y2_max = box2

        inter_x_min = max(x1_min, x2_min)
        inter_y_min = max(y1_min, y2_min)
        inter_x_max = min(x1_max, x2_max)
        inter_y_max = min(y1_max, y2_max)

        inter_width = max(0, inter_x_max - inter_x_min)
        inter_height = max(0, inter_y_max - inter_y_min)
        intersection = inter_width * inter_height

        area1 = (x1_max - x1_min) * (y1_max - y1_min)
        area2 = (x2_max - x2_min) * (y2_max - y2_min)
        union = area1 + area2 - intersection

        # Guard degenerate boxes against a zero or negative divisor.
        return intersection / union if union > 0 else 0


# --- Background inference workers ---

def face_recognition_worker(
    face_queue: Queue[Any],
    result_queue: Queue[Any],
    stop_event: threading.Event,
    face_db: FaceDatabase,
) -> None:
    """Consume face crops and publish identity results until stopped.

    Args:
        face_queue: Tasks of ``(face_id, face_crop, position_key, timestamp)``;
            ``None`` requests shutdown.
        result_queue: Receives ``('recognition', face_id, name, is_new,
            position_key, timestamp, closest_name, closest_dist)`` tuples.
        stop_event: Shared event checked before each dequeue attempt.
        face_db: Database used to compare extracted embeddings.

    Returns:
        None when a sentinel is received or the stop event is set.

    Notes:
        Empty crops are skipped. Failed encoding or comparison produces an
        ``"Unknown"`` result. The crop's full extent is supplied as a known
        face location to bypass the additional HOG detection step.
    """
    while not stop_event.is_set():
        try:
            task = face_queue.get(timeout=0.5)
        except Empty:
            continue
        except Exception:
            continue

        try:
            if task is None:
                break

            face_id, face_crop, position_key, timestamp = task

            try:
                if face_crop.size == 0:
                    continue

                face_crop_rgb = cv2.cvtColor(face_crop, cv2.COLOR_BGR2RGB)
                h_crop, w_crop = face_crop_rgb.shape[:2]

                # face_recognition locations use (top, right, bottom, left),
                # unlike the (x_min, y_min, x_max, y_max) cache box format.
                face_location = [(0, w_crop, h_crop, 0)]
                face_encodings = face_recognition.face_encodings(
                    face_crop_rgb, face_location
                )

                if face_encodings:
                    encoding = face_encodings[0]
                    name, is_new, closest_name, closest_dist = (
                        face_db.recognize_face_once(encoding)
                    )

                    # Temporary identities are intentionally not auto-enrolled.
                    result_queue.put((
                        'recognition', face_id, name, is_new, position_key,
                        timestamp, closest_name, closest_dist,
                    ))
                else:
                    result_queue.put((
                        'recognition', face_id, "Unknown", False,
                        position_key, timestamp, "None", 1.0,
                    ))
            except Exception as e:
                print(f"[Face Recognition Worker Error] {e}")
                result_queue.put((
                    'recognition', face_id, "Unknown", False,
                    position_key, timestamp, "None", 1.0,
                ))
        except Exception:
            pass
        finally:
            # Acknowledge every successful get, even for skipped crops or
            # sentinels, so callers using Queue.join() do not wait forever.
            face_queue.task_done()


def emotion_detection_worker(
    emotion_queue: Queue[Any],
    result_queue: Queue[Any],
    stop_event: threading.Event,
    emotion_detector: EmotionDetector,
) -> None:
    """Consume face crops and publish facial emotion labels.

    Args:
        emotion_queue: Tasks of ``(face_id, face_crop, timestamp)``;
            ``None`` requests shutdown.
        result_queue: Receives ``('emotion', face_id, emotion, timestamp)``.
        stop_event: Shared shutdown event.
        emotion_detector: Object exposing ``detect_emotion(face_crop)``.

    Returns:
        None when stopped.

    Notes:
        Nonempty crops are resized to 64 by 64 pixels for bounded inference
        input size. Empty crops are skipped; processing failures publish
        ``"Unknown"``.
    """
    while not stop_event.is_set():
        try:
            task = emotion_queue.get(timeout=0.5)
        except Empty:
            continue
        except Exception:
            continue

        try:
            if task is None:
                break

            face_id, face_crop, timestamp = task

            try:
                if face_crop.size == 0:
                    continue

                emotion_face = cv2.resize(face_crop, (64, 64))
                emotion = emotion_detector.detect_emotion(emotion_face)
                result_queue.put(('emotion', face_id, emotion, timestamp))
            except Exception:
                result_queue.put(('emotion', face_id, "Unknown", timestamp))
        except Exception:
            pass
        finally:
            emotion_queue.task_done()


def gesture_recognition_worker(
    gesture_queue: Queue[Any],
    result_queue: Queue[Any],
    stop_event: threading.Event,
    gesture_names: Sequence[str],
) -> None:
    """Consume hand landmarks and publish configured gesture names.

    Args:
        gesture_queue: Tasks of ``(landmarks, hand_type, timestamp)``;
            ``None`` requests shutdown.
        result_queue: Receives ``('gesture', hand_type, gesture_name,
            timestamp)``.
        stop_event: Shared shutdown event.
        gesture_names: Indexable mapping from recognizer IDs to display names.
            A sequence should provide entries for IDs 0 through 7.

    Returns:
        None when stopped.

    Notes:
        Classification or name-lookup failures publish ``"Unknown"``.
        ``hand_type`` is passed through unchanged for downstream association.
    """
    while not stop_event.is_set():
        try:
            task = gesture_queue.get(timeout=0.5)
        except Empty:
            continue
        except Exception:
            continue

        try:
            if task is None:
                break

            landmarks, hand_type, timestamp = task

            try:
                gesture_id = GestureRecognizer.recognize_gesture_fast(
                    landmarks
                )
                gesture_name = gesture_names[gesture_id]
                result_queue.put((
                    'gesture', hand_type, gesture_name, timestamp
                ))
            except Exception:
                result_queue.put((
                    'gesture', hand_type, "Unknown", timestamp
                ))
        except Exception:
            pass
        finally:
            gesture_queue.task_done()


# --- Lightweight landmark gesture classification ---

class GestureRecognizer:
    """Classify simple hand poses without an additional learned model.

    MediaPipe's 21-landmark order is assumed. Finger extension is estimated
    using two-dimensional distances from the wrist, making the heuristic less
    dependent on image orientation than a vertical tip-versus-joint test.
    Gesture IDs retain the application's existing mapping: 0 is unclassified,
    1/2 are thumb up/down, 5 is fist, 6 is open hand, and 7 is pointing.
    """

    @staticmethod
    def recognize_gesture_fast(landmarks: Sequence[Any]) -> int:
        """Map a hand's finger-extension pattern to a gesture ID.

        Args:
            landmarks: MediaPipe-ordered landmarks exposing ``x`` and ``y``.

        Returns:
            Gesture ID 0, 1, 2, 5, 6, or 7. Malformed inputs return 0.

        Notes:
            Three or more extended fingers are treated as an open hand.
            Thumb-plus-index extension also maps to open hand for compatibility
            with the existing lenient gesture policy.
        """
        try:
            finger_pattern = GestureRecognizer.get_finger_states_fast(
                landmarks
            )
            extended_count = sum(finger_pattern)

            # Apply specific patterns before broad, lenient finger counts.
            if finger_pattern == (True, False, False, False, False):
                return GestureRecognizer.check_thumb_direction(landmarks)
            elif finger_pattern == (False, False, False, False, False):
                return 5  # Fist.
            elif extended_count == 5:
                return 6  # Open hand.
            elif finger_pattern == (False, True, False, False, False):
                return 7  # Pointing.
            elif finger_pattern == (True, True, False, False, False):
                return 6  # Legacy peace/victory mapping: treat as open hand.
            elif extended_count >= 3:
                return 6  # Open hand, lenient classification.
            elif extended_count == 0:
                return 5  # Fist, lenient classification.
            else:
                return 0
        except Exception:
            return 0

    @staticmethod
    def get_finger_states_fast(
        landmarks: Sequence[Any],
    ) -> tuple[bool, bool, bool, bool, bool]:
        """Estimate extension of thumb, index, middle, ring, and little fingers.

        Args:
            landmarks: Sequence of 21 hand landmarks with numeric ``x`` and
                ``y`` coordinates in a shared coordinate system.

        Returns:
            Five extension flags in thumb-to-little-finger order.

        Raises:
            IndexError: Required landmarks are absent.
            AttributeError: A landmark lacks ``x`` or ``y``.
            TypeError: Coordinates do not support arithmetic.

        Notes:
            A thumb tip must be 1.3 times farther from the wrist than its MCP
            joint; other tips must be 1.1 times farther than their PIP joints.
            These ratios are heuristics, not anatomical angle measurements.
            Depth is intentionally ignored.
        """
        fingers: list[bool] = []

        thumb_tip = landmarks[4]
        thumb_ip = landmarks[3]
        thumb_mcp = landmarks[2]
        wrist = landmarks[0]

        # Radial distance ratios avoid dividing by a possibly coincident joint
        # and are invariant to uniform image scale and in-plane rotation.
        thumb_dist = (
            (thumb_tip.x - wrist.x)**2 + (thumb_tip.y - wrist.y)**2
        )**0.5
        mcp_dist = (
            (thumb_mcp.x - wrist.x)**2 + (thumb_mcp.y - wrist.y)**2
        )**0.5
        fingers.append(thumb_dist > mcp_dist * 1.3)

        finger_tip_ids = [8, 12, 16, 20]
        finger_pip_ids = [6, 10, 14, 18]

        for i in range(4):
            tip = landmarks[finger_tip_ids[i]]
            pip = landmarks[finger_pip_ids[i]]
            wrist = landmarks[0]

            tip_dist = (
                (tip.x - wrist.x)**2 + (tip.y - wrist.y)**2
            )**0.5
            pip_dist = (
                (pip.x - wrist.x)**2 + (pip.y - wrist.y)**2
            )**0.5

            fingers.append(tip_dist > pip_dist * 1.1)

        return tuple(fingers)

    @staticmethod
    def check_thumb_direction(landmarks: Sequence[Any]) -> int:
        """Distinguish upward and downward thumb poses in image coordinates.

        Args:
            landmarks: Hand landmarks containing wrist index 0 and thumb tip
                index 4, each exposing ``y``.

        Returns:
            1 if the thumb tip is above the wrist, otherwise 2. Image y
            coordinates increase downward; equal heights also return 2.

        Raises:
            IndexError: Required landmarks are absent.
            AttributeError: A landmark lacks ``y``.
            TypeError: Coordinates cannot be compared.
        """
        thumb_tip_y = landmarks[4].y
        wrist_y = landmarks[0].y
        return 1 if thumb_tip_y < wrist_y else 2


# --- Bounded, time-aware face tracking cache ---

class ImprovedFaceCache:
    """Maintain face tracks with capacity bounding and explicit TTL cleanup.

    A recent face is associated first by a coarse pixel position bucket, then
    by IoU with existing boxes. The association window is two seconds and is
    independent of the retention TTL. Cache reads do not refresh recency:
    capacity eviction is LRU-like based on the last observed detection time.

    Capacity bounding and configurable TTL retention preserve BUG-261009-11:
    adding a new track at capacity evicts the least recently seen track and
    its position mappings. Expired tracks are removed only when
    ``cleanup_old_faces`` is called.

    Args:
        ttl_seconds: Default retention timeout in seconds; defaults to 30.0.
        max_faces: Positive integer capacity; defaults to 50. NumPy integers
            are accepted, but booleans are rejected.

    Raises:
        TypeError: ``max_faces`` is not an integer or is a boolean.
        ValueError: ``max_faces`` is not positive.

    Attributes:
        faces: Track-ID-to-record mapping.
        position_to_face: Quantized position-key-to-track-ID mapping.
        next_id: Next monotonically increasing local tracking ID.
        lock: Mutex protecting normal public cache operations.

    Notes:
        Record copies are shallow. ``find_existing_face`` is an internal-style
        lookup exposed for compatibility and requires caller synchronization
        when used directly alongside mutations.
    """

    def __init__(
        self,
        ttl_seconds: float = 30.0,
        max_faces: int = 50,
    ) -> None:
        """Validate capacity and initialize empty tracking state.

        Args:
            ttl_seconds: Default timeout used by explicit TTL cleanup.
            max_faces: Maximum number of retained face records.

        Returns:
            None.

        Raises:
            TypeError: Capacity is a boolean or not an integer.
            ValueError: Capacity is zero or negative.
        """
        if isinstance(max_faces, bool) or not isinstance(
            max_faces, (int, np.integer)
        ):
            raise TypeError("max_faces must be a positive integer")
        if max_faces <= 0:
            raise ValueError("max_faces must be a positive integer")
        self.ttl_seconds = ttl_seconds
        self.max_faces = max_faces
        self.faces: dict[int, dict[str, Any]] = {}
        self.position_to_face: dict[str, int] = {}
        self.next_id = 1
        self.lock = threading.Lock()

    def get_position_key(self, x_center: float, y_center: float) -> str:
        """Quantize a face center into a coarse spatial lookup key.

        Args:
            x_center: Horizontal center coordinate in pixels.
            y_center: Vertical center coordinate in pixels.

        Returns:
            String ``"<x_bucket>_<y_bucket>"`` using ``POSITION_MARGIN``-wide
            buckets. Input numeric formatting is retained.

        Raises:
            TypeError: Coordinates do not support floor division.

        Notes:
            Floor division also defines buckets for negative coordinates.
            Keys are formatted consistently when callers use consistent
            coordinate types.
        """
        x_key = (x_center // POSITION_MARGIN) * POSITION_MARGIN
        y_key = (y_center // POSITION_MARGIN) * POSITION_MARGIN
        return f"{x_key}_{y_key}"

    def find_existing_face(
        self,
        x_center: float,
        y_center: float,
        box: Sequence[float],
    ) -> Optional[int]:
        """Find a recently seen track by position bucket or bounding-box IoU.

        Args:
            x_center: Detection center x in pixels.
            y_center: Detection center y in pixels.
            box: Detection box as ``(x_min, y_min, x_max, y_max)``.

        Returns:
            Matching tracking ID, or None. Only tracks seen less than two
            seconds ago are considered. Bucket matches take precedence;
            otherwise the first track exceeding ``OVERLAP_THRESHOLD`` wins.

        Raises:
            TypeError: Coordinates or boxes do not support the required
                arithmetic.
            ValueError: A compared box does not have four coordinates.

        Notes:
            This method does not acquire the cache lock. ``get_face_id`` calls
            it while already holding that lock.
        """
        current_time = time.time()
        position_key = self.get_position_key(x_center, y_center)

        if position_key in self.position_to_face:
            face_id = self.position_to_face[position_key]
            if face_id in self.faces:
                face_data = self.faces[face_id]
                if current_time - face_data['last_seen'] < 2.0:
                    return face_id

        for face_id, face_data in self.faces.items():
            if current_time - face_data['last_seen'] < 2.0:
                existing_box = face_data['box']
                iou = GeometryUtils.calculate_iou(box, existing_box)
                if iou > OVERLAP_THRESHOLD:
                    return face_id

        return None

    def get_face_id(
        self,
        x_center: float,
        y_center: float,
        box: Sequence[float],
    ) -> int:
        """Refresh an associated track or create one within the capacity limit.

        Args:
            x_center: Detection center x in pixels.
            y_center: Detection center y in pixels.
            box: Detection bounding box.

        Returns:
            Existing or newly allocated integer tracking ID.

        Raises:
            TypeError: Coordinates or boxes are invalid for association.
            ValueError: A compared box cannot be unpacked into four values.

        Notes:
            New tracks start with recognition pending and unknown emotion and
            gesture. Updating an existing track replaces its box directly;
            no coordinate interpolation is applied.
        """
        with self.lock:
            current_time = time.time()

            existing_face_id = self.find_existing_face(
                x_center, y_center, box
            )
            if existing_face_id is not None:
                self.faces[existing_face_id]['x'] = x_center
                self.faces[existing_face_id]['y'] = y_center
                self.faces[existing_face_id]['box'] = box
                self.faces[existing_face_id]['last_seen'] = current_time

                position_key = self.get_position_key(x_center, y_center)
                old_position = self.faces[existing_face_id].get('position_key')
                if old_position in self.position_to_face:
                    del self.position_to_face[old_position]
                self.position_to_face[position_key] = existing_face_id
                self.faces[existing_face_id]['position_key'] = position_key

                return existing_face_id

            # Bound memory before inserting a new track. Recency is measured
            # by last observation, not by dictionary access or identity updates.
            if len(self.faces) >= self.max_faces:
                oldest_face_id = min(
                    self.faces,
                    key=lambda fid: self.faces[fid]['last_seen'],
                )
                # Remove every alias for the evicted ID, not just its recorded
                # position key, so stale secondary mappings cannot accumulate.
                for position_key in [
                    key for key, fid in self.position_to_face.items()
                    if fid == oldest_face_id
                ]:
                    del self.position_to_face[position_key]
                del self.faces[oldest_face_id]

            face_id = self.next_id
            self.next_id += 1

            position_key = self.get_position_key(x_center, y_center)

            self.faces[face_id] = {
                'x': x_center,
                'y': y_center,
                'position_key': position_key,
                'box': box,
                'name': "Recognizing...",
                'emotion': "Unknown",
                'gesture': "Unknown",
                'last_recognition': 0,
                'last_emotion': 0,
                'last_seen': current_time,
                'recognition_attempted': False,
                'is_new': True,
            }

            self.position_to_face[position_key] = face_id

            return face_id

    def _normalize_id(self, face_id: Any) -> Any:
        """Convert digit-only string IDs back to integer tracking IDs.

        Args:
            face_id: Tracking ID, potentially a zero-padded exported string.

        Returns:
            Integer for a digit-only string; otherwise the original value.

        Raises:
            ValueError: A string passes ``isdigit`` but cannot be parsed by
                ``int``.
        """
        if isinstance(face_id, str) and face_id.isdigit():
            return int(face_id)
        return face_id

    def update_face_name(
        self,
        face_id: Any,
        name: str,
        position_key: str,
    ) -> None:
        """Record a completed recognition result for a retained track.

        Args:
            face_id: Integer or digit-string tracking ID.
            name: Recognition label to store.
            position_key: Position key supplied with the recognition result.

        Returns:
            None. Missing tracks are ignored, including tracks evicted while
            recognition was in flight.

        Notes:
            Completion updates recognition timing, sets ``recognition_attempted``
            true and ``is_new`` false, and relocates the position mapping.
        """
        face_id = self._normalize_id(face_id)
        with self.lock:
            if face_id in self.faces:
                old_position = self.faces[face_id].get('position_key')
                self.faces[face_id]['name'] = name
                self.faces[face_id]['last_recognition'] = time.time()
                self.faces[face_id]['recognition_attempted'] = True
                self.faces[face_id]['is_new'] = False

                if old_position in self.position_to_face:
                    del self.position_to_face[old_position]
                self.position_to_face[position_key] = face_id
                self.faces[face_id]['position_key'] = position_key

    def update_face(self, face_id: Any, field: str, value: Any) -> None:
        """Set a record field on a retained track.

        Args:
            face_id: Integer or digit-string tracking ID.
            field: Record key to update.
            value: New field value.

        Returns:
            None. Missing tracks are ignored.

        Notes:
            Updating ``emotion`` also refreshes ``last_emotion``. Other fields
            are assigned without additional bookkeeping or validation.
        """
        face_id = self._normalize_id(face_id)
        with self.lock:
            if face_id in self.faces:
                self.faces[face_id][field] = value
                if field == 'emotion':
                    self.faces[face_id]['last_emotion'] = time.time()

    def update_face_box(self, face_id: Any, box: Sequence[float]) -> None:
        """Replace a track's bounding box without refreshing its recency.

        Args:
            face_id: Integer or digit-string tracking ID.
            box: Replacement ``(x_min, y_min, x_max, y_max)`` box.

        Returns:
            None. Missing tracks are ignored.

        Notes:
            Center coordinates and position mappings are not changed.
        """
        face_id = self._normalize_id(face_id)
        with self.lock:
            if face_id in self.faces:
                self.faces[face_id]['box'] = box

    def get_face_data(self, face_id: Any) -> dict[str, Any]:
        """Return a shallow snapshot of one track.

        Args:
            face_id: Integer or digit-string tracking ID.

        Returns:
            Copied record, or an empty dictionary if the track is absent.
            Nested mutable values remain shared with the stored record.
        """
        face_id = self._normalize_id(face_id)
        with self.lock:
            return self.faces.get(face_id, {}).copy()

    def get_all_faces(self) -> dict[int, dict[str, Any]]:
        """Return a shallow snapshot of all retained tracks.

        Returns:
            Tracking IDs mapped to copied record dictionaries. Records may
            include faces no longer visible but not yet evicted.
        """
        with self.lock:
            return {fid: data.copy() for fid, data in self.faces.items()}

    def needs_recognition(self, face_id: Any) -> bool:
        """Determine whether a track should be scheduled for recognition.

        Args:
            face_id: Integer or digit-string tracking ID.

        Returns:
            False for absent tracks. Otherwise true for new tracks, tracks
            without a completed attempt, or tracks whose last recognition is
            older than ``RECOGNITION_INTERVAL``.

        Notes:
            This is a scheduling check, not an in-flight task reservation.
            Callers must prevent duplicate queued requests if needed.
        """
        face_id = self._normalize_id(face_id)
        with self.lock:
            if face_id not in self.faces:
                return False

            face_data = self.faces[face_id]
            current_time = time.time()

            # Prioritize new tracks so an initial identity can appear promptly.
            if face_data.get('is_new', False):
                return True

            return (
                not face_data.get('recognition_attempted', False)
                or current_time - face_data.get('last_recognition', 0)
                > RECOGNITION_INTERVAL
            )

    def cleanup_old_faces(self, timeout: Optional[float] = None) -> None:
        """Evict tracks whose last observation exceeds the retention timeout.

        Args:
            timeout: Timeout in seconds, or None to use ``ttl_seconds``.

        Returns:
            None.

        Raises:
            TypeError: Timeout cannot be compared with elapsed time.

        Notes:
            Expiration uses a strict ``age > timeout`` comparison. Cleanup is
            caller-driven, not a background timer. Recognition and emotion
            updates do not extend a track's observation lifetime.
        """
        if timeout is None:
            timeout = self.ttl_seconds
        with self.lock:
            current_time = time.time()
            to_remove: list[int] = []

            for face_id, face_data in self.faces.items():
                if current_time - face_data['last_seen'] > timeout:
                    to_remove.append(face_id)

            # Collect IDs first to avoid mutating the dictionary during its
            # iteration.
            for face_id in to_remove:
                position_key = self.faces[face_id].get('position_key')
                if position_key in self.position_to_face:
                    del self.position_to_face[position_key]
                del self.faces[face_id]


# --- MediaPipe tracker construction ---

class MediaPipeInitializers:
    """Construct MediaPipe trackers configured for the live camera pipeline.

    Both trackers use video mode, allowing temporal tracking between calls.
    Callers provide RGB frames through ``process`` and are responsible for
    closing returned tracker instances when no longer needed.
    """

    @staticmethod
    def initialize_face_mesh() -> Any:
        """Create a video-mode face mesh tracker for up to two faces.

        Returns:
            MediaPipe ``FaceMesh`` instance with landmark refinement disabled
            and detection/tracking confidence thresholds of 0.4.

        Raises:
            Exception: MediaPipe is unavailable or tracker construction fails.

        Notes:
            Disabling landmark refinement reduces computation. The caller can
            derive face crop boxes from the normalized mesh coordinates.
        """
        try:
            mp_face_mesh = mp.solutions.face_mesh
            face_mesh = mp_face_mesh.FaceMesh(
                static_image_mode=False,
                max_num_faces=2,
                refine_landmarks=False,
                min_detection_confidence=0.4,
                min_tracking_confidence=0.4,
            )
            return face_mesh
        except Exception as e:
            raise Exception(f"Failed to initialize face mesh: {e}") from e

    @staticmethod
    def initialize_hands() -> Any:
        """Create a lightweight video-mode tracker for one hand.

        Returns:
            MediaPipe ``Hands`` instance with model complexity 0 and
            detection/tracking confidence thresholds of 0.5.

        Raises:
            Exception: MediaPipe is unavailable or tracker construction fails.

        Notes:
            The one-hand limit and lightweight model bound work in the live
            perception loop. Output landmarks use MediaPipe's 21-point order.
        """
        try:
            mp_hands = mp.solutions.hands
            hands = mp_hands.Hands(
                static_image_mode=False,
                model_complexity=0,
                min_detection_confidence=0.5,
                min_tracking_confidence=0.5,
                max_num_hands=1,
            )
            return hands
        except Exception as e:
            raise Exception(f"Failed to initialize hands: {e}") from e


# --- Rendering, robot-facing data export, and search ---

class VisionHelpers:
    """Provide overlays and robot-facing adapters for tracked perception data.

    These helpers do not command motors. Normalized offsets describe where a
    face lies relative to the torso-mounted camera center, leaving actuator
    calibration and motion decisions to the robot controller.
    """

    @staticmethod
    def draw_face_info(
        frame: np.ndarray,
        x_min: int,
        y_min: int,
        x_max: int,
        y_max: int,
        face_data: dict[str, Any],
    ) -> None:
        """Draw a face box, center crosshair, labels, and coordinates in place.

        Args:
            frame: Mutable BGR image receiving the overlay.
            x_min: Left bounding-box pixel coordinate.
            y_min: Top bounding-box pixel coordinate.
            x_max: Right bounding-box pixel coordinate.
            y_max: Bottom bounding-box pixel coordinate.
            face_data: Record containing optional ``x``, ``y``, ``name``,
                ``emotion``, and ``gesture`` fields.

        Returns:
            None. Drawing failures are suppressed; previous drawing operations
            may already have modified the frame.

        Notes:
            Unknown emotion and gesture labels are omitted. Coordinates passed
            to OpenCV should be integers.
        """
        try:
            cv2.rectangle(
                frame, (x_min, y_min), (x_max, y_max), (0, 255, 255), 2
            )

            x_center = face_data.get('x', 0)
            y_center = face_data.get('y', 0)

            crosshair_size = 10
            cv2.line(
                frame,
                (x_center - crosshair_size, y_center),
                (x_center + crosshair_size, y_center),
                (0, 255, 255),
                2,
            )
            cv2.line(
                frame,
                (x_center, y_center - crosshair_size),
                (x_center, y_center + crosshair_size),
                (0, 255, 255),
                2,
            )
            cv2.circle(frame, (x_center, y_center), 3, (0, 255, 255), -1)

            name = face_data.get('name', 'Recognizing...')
            emotion = face_data.get('emotion', 'Unknown')
            gesture = face_data.get('gesture', 'Unknown')

            label = f"{name}"
            if emotion != 'Unknown':
                label += f" | {emotion}"
            if gesture != 'Unknown':
                label += f" | {gesture}"

            coord_label = f"({x_center}, {y_center})"

            font = cv2.FONT_HERSHEY_SIMPLEX
            font_scale = 0.5
            thickness = 1

            (text_width, text_height), baseline = cv2.getTextSize(
                label, font, font_scale, thickness
            )

            cv2.rectangle(
                frame,
                (x_min, y_min - text_height - 10),
                (x_min + text_width, y_min),
                (0, 255, 255),
                -1,
            )
            cv2.putText(
                frame, label, (x_min, y_min - 5),
                font, font_scale, (0, 0, 0), thickness,
            )

            (coord_width, coord_height), coord_baseline = cv2.getTextSize(
                coord_label, font, font_scale, thickness
            )
            cv2.rectangle(
                frame,
                (x_min, y_max),
                (x_min + coord_width, y_max + coord_height + 10),
                (0, 255, 255),
                -1,
            )
            cv2.putText(
                frame, coord_label, (x_min, y_max + coord_height + 5),
                font, font_scale, (0, 0, 0), thickness,
            )
        except Exception:
            pass

    @staticmethod
    def associate_gesture_to_face(
        hand_x: float,
        hand_y: float,
        w: int,
        h: int,
        all_faces: dict[Any, dict[str, Any]],
    ) -> Optional[Any]:
        """Find the nearest face to a hand in normalized image coordinates.

        Args:
            hand_x: Normalized horizontal hand position.
            hand_y: Normalized vertical hand position.
            w: Frame width in pixels; expected to be positive.
            h: Frame height in pixels; expected to be positive.
            all_faces: Tracking IDs mapped to records with pixel ``x`` and
                ``y`` centers.

        Returns:
            Closest tracking ID at normalized Euclidean distance strictly
            below 0.3, or None if no face qualifies or processing fails.

        Notes:
            Width and height normalize their respective axes independently.
            This is image-plane proximity, not a depth or ownership estimate.
        """
        try:
            min_distance = float('inf')
            closest_face_id = None

            for face_id, face_data in all_faces.items():
                face_x = face_data['x'] / w
                face_y = face_data['y'] / h

                distance = (
                    (hand_x - face_x)**2 + (hand_y - face_y)**2
                )**0.5

                if distance < min_distance and distance < 0.3:
                    min_distance = distance
                    closest_face_id = face_id

            return closest_face_id
        except Exception:
            return None

    @staticmethod
    def update_data_structure(
        face_cache: ImprovedFaceCache,
        last_data: dict[str, dict[str, Any]],
        timestamped_data: dict[str, dict[str, dict[str, Any]]],
        w: int = 640,
        h: int = 480,
    ) -> None:
        """Merge cached faces into last-known and timestamped export records.

        Args:
            face_cache: Source of shallow tracking snapshots.
            last_data: Mutable per-face history keyed by zero-padded ID strings.
            timestamped_data: Mutable snapshots keyed by local ``HH:MM:SS``.
            w: Positive frame width used for horizontal offset normalization.
            h: Positive frame height used for vertical offset normalization.

        Returns:
            None. Both supplied mappings are updated in place. A timestamped
            snapshot is written only when at least one cached face exists.

        Raises:
            ZeroDivisionError: A frame dimension is zero for a nonempty cache.
            TypeError: Dimensions, records, or mappings have incompatible types.

        Notes:
            Known name, emotion, and gesture values persist through temporary
            unknown observations. Export includes diagnostic fields used by
            receptionist and troubleshooting scripts. Old history entries are
            not pruned here, and snapshots within one second share a key and
            overwrite one another. Offsets are not clamped.
        """
        timestamp = time.strftime("%H:%M:%S")
        current_data: dict[str, dict[str, Any]] = {}
        all_faces = face_cache.get_all_faces()

        active_face_ids = {str(face_id).zfill(4) for face_id in all_faces}
        for face_id_str in list(last_data):
            if face_id_str not in active_face_ids:
                del last_data[face_id_str]

        for face_id, face_data in all_faces.items():
            face_id_str = str(face_id).zfill(4)

            if face_id_str not in last_data:
                last_data[face_id_str] = {}

            current_face_data: dict[str, Any] = {}

            # Carry forward meaningful semantic labels rather than flickering
            # to unknown whenever an asynchronous inference result is absent.
            name = face_data.get('name', 'Unknown')
            if name not in ['Recognizing...', 'Unknown']:
                current_face_data['name'] = name
                last_data[face_id_str]['name'] = name
            elif 'name' in last_data[face_id_str]:
                current_face_data['name'] = last_data[face_id_str]['name']
            else:
                current_face_data['name'] = name

            emotion = face_data.get('emotion', 'Unknown')
            if emotion != 'Unknown':
                current_face_data['emotion'] = emotion
                last_data[face_id_str]['emotion'] = emotion
            elif 'emotion' in last_data[face_id_str]:
                current_face_data['emotion'] = last_data[face_id_str]['emotion']
            else:
                current_face_data['emotion'] = emotion

            gesture = face_data.get('gesture', 'Unknown')
            if gesture != 'Unknown':
                current_face_data['gesture'] = gesture
                last_data[face_id_str]['gesture'] = gesture
            elif 'gesture' in last_data[face_id_str]:
                current_face_data['gesture'] = last_data[face_id_str]['gesture']
            else:
                current_face_data['gesture'] = gesture

            current_face_data['center_x'] = face_data.get('x', 0)
            current_face_data['center_y'] = face_data.get('y', 0)
            last_data[face_id_str]['center_x'] = current_face_data['center_x']
            last_data[face_id_str]['center_y'] = current_face_data['center_y']

            # Torso-mounted camera convention: positive x offset means the
            # face is left of image center and requires positive motor motion.
            # Division by the full dimension gives approximately [-0.5, 0.5]
            # for in-frame centers; these are unitless offsets, not angles.
            offset_x = (w / 2.0 - face_data.get('x', 0)) / float(w)
            offset_y = (h / 2.0 - face_data.get('y', 0)) / float(h)
            current_face_data['offset'] = [offset_x, offset_y]
            last_data[face_id_str]['offset'] = current_face_data['offset']

            # Preserve diagnostic fields alongside semantic labels so callers
            # can inspect recognition confidence and track observation age.
            last_data[face_id_str]['last_seen'] = face_data.get('last_seen', 0.0)
            last_data[face_id_str]['closest_name'] = face_data.get(
                'closest_name', 'None'
            )
            last_data[face_id_str]['closest_dist'] = face_data.get(
                'closest_dist', 1.0
            )
            last_data[face_id_str]['is_new'] = face_data.get('is_new', False)
            last_data[face_id_str]['box'] = face_data.get('box', (0, 0, 0, 0))
            last_data[face_id_str]['x'] = face_data.get('x', 0)
            last_data[face_id_str]['y'] = face_data.get('y', 0)

            current_face_data['last_seen'] = last_data[face_id_str]['last_seen']
            current_face_data['closest_name'] = (
                last_data[face_id_str]['closest_name']
            )
            current_face_data['closest_dist'] = (
                last_data[face_id_str]['closest_dist']
            )
            current_face_data['is_new'] = last_data[face_id_str]['is_new']
            current_face_data['box'] = last_data[face_id_str]['box']
            current_face_data['x'] = last_data[face_id_str]['x']
            current_face_data['y'] = last_data[face_id_str]['y']

            current_data[face_id_str] = current_face_data

        if current_data:
            timestamped_data.pop(timestamp, None)
            timestamped_data[timestamp] = current_data

        if len(timestamped_data) > 300:
            for old_timestamp in list(timestamped_data)[:-300]:
                del timestamped_data[old_timestamp]

    @staticmethod
    def look_for_worker(
        what: dict[str, Any],
        timeout: float,
        result_container: dict[str, Any],
        stop_event: threading.Event,
        get_data_func: Any,
    ) -> None:
        """Poll perception data until a requested face description is found.

        Args:
            what: Exact-match criteria for optional ``name``, ``emotion``, and
                ``gesture`` fields. Other keys are ignored; no supported keys
                means any face can match.
            timeout: Maximum polling duration in seconds.
            result_container: Shared mutable output mapping populated with
                ``found``, ``data``, and ``done``.
            stop_event: Event requesting early cancellation.
            get_data_func: Zero-argument callable returning face-ID-to-record
                data, usually a perception snapshot provider.

        Returns:
            None. A match sets ``found`` true and ``data`` to a one-face
            mapping. Timeout or cancellation sets ``found`` false and ``data``
            to None. Both paths set ``done`` true.

        Raises:
            Exception: Exceptions from ``get_data_func`` or incompatible
                returned records propagate.

        Notes:
            All supplied supported criteria must match one face. The first
            matching record wins. Polling sleeps 0.1 seconds between attempts
            and uses wall-clock time; provider latency contributes to timeout.
            Callers coordinate access to the shared result mapping.
        """
        start_time = time.time()
        while not stop_event.is_set():
            if time.time() - start_time > timeout:
                result_container['found'] = False
                result_container['data'] = None
                result_container['done'] = True
                return

            data = get_data_func()

            for face_id, face_info in data.items():
                match = True

                if (
                    'name' in what
                    and face_info.get('name', 'Unknown') != what['name']
                ):
                    match = False
                if (
                    'emotion' in what
                    and face_info.get('emotion', 'Unknown') != what['emotion']
                ):
                    match = False
                if (
                    'gesture' in what
                    and face_info.get('gesture', 'Unknown') != what['gesture']
                ):
                    match = False

                if match:
                    result_container['found'] = True
                    result_container['data'] = {face_id: face_info}
                    result_container['done'] = True
                    return

            time.sleep(0.1)

        result_container['found'] = False
        result_container['data'] = None
        result_container['done'] = True


# --- Manual database inspection ---

if __name__ == "__main__":
    fd = FaceDatabase()
    # Example enrollment (requires the optional vision dependencies):
    # fd.save_face_img_to_db("Goren", "../temp/Gordon.jpg")
    print(f"Faces in database: {fd.known_names}")
