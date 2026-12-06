"""Verify faces and estimate facial emotions from a live robot camera feed.

This interactive verification tool combines three independent vision components:

* MediaPipe FaceMesh locates faces and supplies normalized facial landmarks.
* ``face_recognition``/dlib produces 128-dimensional face embeddings and matches
  them against a local enrollment database using Euclidean distance.
* DeepFace runs CNN-based facial emotion inference on cropped face images.

OpenCV captures camera index 0, converts image color spaces, and draws bounding
boxes, identity/emotion labels, and aggregate emotion counts. Camera capture,
MediaPipe tracking, and GUI operations stay on the main thread. Bounded queues
feed separate recognition and emotion worker pools so expensive inference does
not directly block the display loop. Results return through a shared queue and
are applied to a lock-protected, position-based face cache.

The enrollment database is ``emoface.pkl`` under the robot framework's
``gigi.core.config.RESOURCES_DIR``. It contains names and dlib embeddings, not
images. Only load trusted databases: pickle can execute code during loading.
Identity matches and emotion estimates are heuristic verification outputs, not
security-grade authentication or reliable measurements of a person's feelings.

Dependencies:
    Python 3.10+, NumPy, OpenCV, and the robot framework configuration module.
    Optional inference dependencies are ``face_recognition`` (including dlib),
    DeepFace (and its deep-learning backend), and MediaPipe. Missing recognition
    or emotion dependencies produce "Unknown" results; the interactive camera
    pipeline requires MediaPipe. A camera and an OpenCV-compatible graphical
    display are required for ``main()``. DeepFace may download model weights on
    first use; accelerator selection is handled by its backend.

Usage:
    Run this module to open the camera preview. Press ``q`` to quit, ``s`` to
    save the annotated frame as ``capture.jpg``, or ``r`` to reset emotion counts.
    Enrollment is explicit: call ``add_known_face()`` and then ``save_db()``.
"""

import cv2
import numpy as np
import pickle
import os
from collections import defaultdict
import time
import threading
from queue import Queue, Empty, Full
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from gigi.core.config import RESOURCES_DIR

# Keep enrollment/cache utilities importable without every inference backend.
# Catch import failures only; unrelated backend initialization errors should
# remain visible rather than being silently mistaken for missing packages.
try:
    import face_recognition
except ImportError:
    face_recognition = None

try:
    import mediapipe as mp
except ImportError:
    mp = None

try:
    from deepface import DeepFace
except ImportError:
    DeepFace = None


# --- Configuration and Shared Types ---

DB_PATH = os.path.join(RESOURCES_DIR, "emoface.pkl")
TOLERANCE = 0.6
MAX_QUEUE_SIZE = 5
NUM_WORKER_THREADS = 3

FaceTask = tuple[int, np.ndarray, float]
FaceResult = tuple[str, int, str, float]

known_names: list[str] = []
known_encodings: list[np.ndarray] = []


# --- Face Enrollment and Identity Matching ---

def load_db() -> None:
    """Load enrolled names and embeddings from the configured pickle database.

    The on-disk contract is a tuple ``(known_names, known_encodings)`` with
    aligned entries. Each embedding is normally a 128-dimensional dlib vector.
    A missing file leaves the current in-memory database unchanged.

    Returns:
        None.

    Raises:
        OSError: If an existing database cannot be read.
        pickle.UnpicklingError: If the database cannot be unpickled.
        ValueError: If the loaded object cannot be unpacked into two values.
        EOFError: If the database is truncated or empty.

    Warning:
        Load only trusted pickle files.

    Example:
        >>> load_db()  # Uses RESOURCES_DIR/emoface.pkl.
    """
    global known_names, known_encodings
    if os.path.exists(DB_PATH):
        with open(DB_PATH, "rb") as f:
            known_names, known_encodings = pickle.load(f)
        print(f"[INFO] Loaded {len(known_names)} known faces.")
    else:
        print("[INFO] No face database found. Starting fresh.")


def save_db() -> None:
    """Persist the current enrollment database under ``RESOURCES_DIR``.

    Returns:
        None.

    Raises:
        OSError: If the resource directory cannot be created or written.
        pickle.PicklingError: If database entries cannot be serialized.

    Example:
        >>> if add_known_face("Ada", "ada.jpg"):
        ...     save_db()
    """
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    with open(DB_PATH, "wb") as f:
        pickle.dump((known_names, known_encodings), f)
    print("[INFO] Face database saved.")


def add_known_face(name: str, image_path: str) -> bool:
    """Enroll the first face detected in an image, without saving to disk.

    Args:
        name: Identity label to associate with the embedding.
        image_path: Image file accepted by ``face_recognition.load_image_file``.

    Returns:
        True if an embedding was added; False if the dependency is unavailable,
        no face is detected, or image loading/encoding fails.

    Raises:
        None: Enrollment failures are logged and converted to False.

    Notes:
        dlib maps a detected face to a 128-dimensional embedding. Multiple faces
        in an enrollment image are ambiguous; only the first is used.
    """
    if face_recognition is None:
        print("[ERROR] Cannot enroll faces: face_recognition is unavailable.")
        return False

    try:
        img = face_recognition.load_image_file(image_path)
        encodings = face_recognition.face_encodings(img)
        if encodings:
            known_names.append(name)
            known_encodings.append(encodings[0])
            print(f"[INFO] Added {name}")
            return True
        print(f"[WARN] No face found in {image_path}")
        return False
    except Exception as e:
        print(f"[ERROR] Failed to add {name}: {str(e)}")
        return False


def recognize_face(encoding: np.ndarray) -> str:
    """Find the closest enrolled identity within the configured tolerance.

    Args:
        encoding: One finite, 128-dimensional dlib face embedding.

    Returns:
        The closest matching identity, or "Unknown" if no acceptable match
        exists, input/database dimensions are invalid, or dlib is unavailable.

    Raises:
        None: Invalid embeddings and matching failures return "Unknown".

    Notes:
        ``compare_faces`` thresholds Euclidean embedding distance at 0.6.
        ``argmin`` selects the nearest enrollment; its threshold decision must
        also be True. This is a distance threshold, not a probability.
    """
    if face_recognition is None or len(known_encodings) == 0:
        return "Unknown"

    try:
        candidate = np.asarray(encoding, dtype=float)
        enrolled = np.asarray(known_encodings, dtype=float)
        if (
            candidate.shape != (128,)
            or enrolled.shape != (len(known_names), 128)
            or not np.isfinite(candidate).all()
            or not np.isfinite(enrolled).all()
        ):
            return "Unknown"

        matches = face_recognition.compare_faces(
            enrolled, candidate, tolerance=TOLERANCE
        )
        if True in matches:
            face_distances = face_recognition.face_distance(enrolled, candidate)
            if not np.isfinite(face_distances).all():
                return "Unknown"
            best_match_idx = int(np.argmin(face_distances))
            if matches[best_match_idx]:
                return known_names[best_match_idx]
    except Exception as e:
        print(f"[ERROR] Face matching failed: {str(e)}")
    return "Unknown"


# --- Emotion Inference ---

def detect_emotion(face_crop: np.ndarray) -> str:
    """Estimate the dominant emotion of an OpenCV BGR face crop.

    Args:
        face_crop: Nonempty BGR image containing a face.

    Returns:
        DeepFace's dominant emotion label, or "Unknown" if the backend is
        unavailable, the crop is invalid, or inference fails.

    Raises:
        None: Backend and image-processing failures return "Unknown".

    Notes:
        DeepFace accepts OpenCV-style BGR images and performs model-specific
        preprocessing internally. Its CNN estimates facial-expression classes.
        Detection is not enforced because MediaPipe already supplies the crop;
        this also means a poor crop may yield an unreliable prediction.
    """
    if DeepFace is None:
        return "Unknown"

    try:
        # Do not convert to RGB here: DeepFace's NumPy input contract is BGR.
        result = DeepFace.analyze(
            face_crop, actions=["emotion"], enforce_detection=False, silent=True
        )
        if isinstance(result, list):
            if not result:
                return "Unknown"
            result = result[0]
        emotion = result["dominant_emotion"]
        return emotion if isinstance(emotion, str) else "Unknown"
    except Exception:
        return "Unknown"


# --- Queue-Based Inference Workers ---

def face_recognition_worker(
    face_queue: Queue[FaceTask | None],
    result_queue: Queue[FaceResult],
    stop_event: threading.Event,
) -> None:
    """Consume face crops and publish identity results until shutdown.

    Args:
        face_queue: Bounded queue of ``(face_id, BGR_crop, timestamp)`` tasks;
            None is a shutdown sentinel.
        result_queue: Shared output queue receiving recognition result tuples.
        stop_event: Event requesting termination between tasks.

    Returns:
        None.

    Raises:
        None: Task failures are logged; valid failed tasks publish "Unknown".

    Notes:
        Each successful queue get has exactly one ``task_done()`` call, including
        sentinels. A short get timeout permits shutdown without a sentinel.
        Crops are downscaled to reduce dlib processing cost, then converted to
        RGB as required by ``face_recognition``.
    """
    while not stop_event.is_set():
        try:
            task = face_queue.get(timeout=0.1)
        except Empty:
            continue

        try:
            if task is None:
                break
            face_id, face_crop, timestamp = task
            name = "Unknown"
            try:
                if face_recognition is not None:
                    # Explicit dimensions avoid rounding a tiny crop to zero.
                    height, width = face_crop.shape[:2]
                    small_face = cv2.resize(
                        face_crop, (max(1, width // 2), max(1, height // 2))
                    )
                    face_crop_rgb = cv2.cvtColor(small_face, cv2.COLOR_BGR2RGB)
                    face_encodings = face_recognition.face_encodings(face_crop_rgb)
                    if face_encodings:
                        name = recognize_face(face_encodings[0])
            except Exception as e:
                print(f"[ERROR] Face recognition failed: {str(e)}")
            result_queue.put(("recognition", face_id, name, timestamp))
        except Exception as e:
            print(f"[ERROR] Face recognition worker error: {str(e)}")
        finally:
            face_queue.task_done()


def emotion_detection_worker(
    emotion_queue: Queue[FaceTask | None],
    result_queue: Queue[FaceResult],
    stop_event: threading.Event,
) -> None:
    """Consume face crops and publish CNN emotion estimates until shutdown.

    Args:
        emotion_queue: Bounded queue of ``(face_id, BGR_crop, timestamp)`` tasks;
            None requests termination.
        result_queue: Shared queue receiving emotion result tuples.
        stop_event: Event requesting termination between tasks.

    Returns:
        None.

    Raises:
        None: Task failures are logged; valid failed tasks publish "Unknown".

    Notes:
        Resizing to 64 x 64 reduces input-processing cost. DeepFace may resize
        again for its model. Queue accounting includes failed tasks/sentinels.
    """
    while not stop_event.is_set():
        try:
            task = emotion_queue.get(timeout=0.1)
        except Empty:
            continue

        try:
            if task is None:
                break
            face_id, face_crop, timestamp = task
            emotion = "Unknown"
            try:
                emotion_face = cv2.resize(face_crop, (64, 64))
                emotion = detect_emotion(emotion_face)
            except Exception as e:
                print(f"[ERROR] Emotion detection failed: {str(e)}")
            result_queue.put(("emotion", face_id, emotion, timestamp))
        except Exception as e:
            print(f"[ERROR] Emotion detection worker error: {str(e)}")
        finally:
            emotion_queue.task_done()


# --- MediaPipe Landmark Tracker ---

mp_face_mesh = mp.solutions.face_mesh if mp is not None else None
face_mesh = (
    mp_face_mesh.FaceMesh(
        static_image_mode=False,
        max_num_faces=3,
        refine_landmarks=False,
        min_detection_confidence=0.6,
        min_tracking_confidence=0.6,
    )
    if mp_face_mesh is not None
    else None
)


# --- Thread-Safe Spatial Face Cache ---

class ThreadSafeFaceCache:
    """Associate nearby detections with short-lived identity/emotion records.

    This lightweight tracker compares axis-aligned center distances, not face
    embeddings. Nearby or crossing faces can therefore share/swap tracks.
    Monotonically increasing IDs prevent late worker results from being applied
    to a newly created face after an old record is removed.

    Attributes:
        faces: Mapping from track IDs to position, label, and timestamp fields.
        next_id: Next unused track ID.
        lock: Mutex protecting every cache read and mutation.
    """

    def __init__(self) -> None:
        """Initialize an empty cache and its mutex.

        Returns:
            None.
        """
        self.faces: dict[int, dict[str, Any]] = {}
        self.next_id: int = 0
        self.lock = threading.Lock()

    def get_face_id(
        self, x_center: int, y_center: int, threshold: int = 100
    ) -> int:
        """Refresh the first nearby track or create a new track.

        Args:
            x_center: Horizontal face center in pixels.
            y_center: Vertical face center in pixels.
            threshold: Strict maximum distance along each image axis.

        Returns:
            An existing or newly allocated integer track ID.
        """
        with self.lock:
            current_time = time.time()
            for face_id, face_data in self.faces.items():
                if (
                    abs(face_data["x"] - x_center) < threshold
                    and abs(face_data["y"] - y_center) < threshold
                ):
                    face_data["x"] = x_center
                    face_data["y"] = y_center
                    face_data["last_seen"] = current_time
                    return face_id

            face_id = self.next_id
            self.next_id += 1
            self.faces[face_id] = {
                "x": x_center,
                "y": y_center,
                "name": "Unknown",
                "emotion": "Unknown",
                "last_recognition": 0,
                "last_emotion": 0,
                "last_seen": current_time,
            }
            return face_id

    def update_face(self, face_id: int, field: str, value: Any) -> None:
        """Update a live track, ignoring results for already-expired tracks.

        Args:
            face_id: Track to update.
            field: Record field; name/emotion also refresh inference timestamps.
            value: New field value.

        Returns:
            None.
        """
        with self.lock:
            if face_id in self.faces:
                self.faces[face_id][field] = value
                if field == "name":
                    self.faces[face_id]["last_recognition"] = time.time()
                elif field == "emotion":
                    self.faces[face_id]["last_emotion"] = time.time()

    def get_face_data(self, face_id: int) -> dict[str, Any]:
        """Return a shallow snapshot so callers cannot mutate the cache.

        Args:
            face_id: Track to inspect.

        Returns:
            A copied record, or an empty dictionary for an absent track.
        """
        with self.lock:
            return self.faces.get(face_id, {}).copy()

    def cleanup_old_faces(self, timeout: float = 3.0) -> None:
        """Remove tracks that have not been observed within the timeout.

        Args:
            timeout: Maximum inactivity in seconds before removal.

        Returns:
            None.
        """
        with self.lock:
            current_time = time.time()
            to_remove = [
                face_id
                for face_id, face_data in self.faces.items()
                if current_time - face_data["last_seen"] > timeout
            ]
            for face_id in to_remove:
                del self.faces[face_id]


# --- Interactive Camera Lifecycle ---

def main() -> None:
    """Run the camera preview and queue-based multimodal verification loop.

    Returns:
        None. Exits on camera read failure, ``q``, or KeyboardInterrupt.

    Raises:
        RuntimeError: If MediaPipe is unavailable.
        OSError: If an existing enrollment database cannot be read.
        Exception: Camera, GUI, tracker, or database errors may propagate;
            resources initialized inside the camera lifecycle are cleaned up.

    Notes:
        Recognition is eligible 1.5 seconds after its last completed result;
        emotion inference is eligible after 3 seconds. These intervals throttle
        completed updates, not in-flight jobs, so duplicate pending tasks are
        possible. Bounded input queues limit backlog and full queues drop work.

        Result timestamps identify submission time but are not used to reorder
        results; parallel jobs may complete out of order. Emotion counts measure
        completed inference results, not unique people or elapsed time.

        Worker threads are daemonized and joined with a timeout. A backend call
        already running cannot be forcibly interrupted; shutdown discards queued
        tasks and requests that workers exit after their current inference.
    """
    if face_mesh is None:
        raise RuntimeError("MediaPipe is required for the camera verification loop.")

    load_db()
    face_queue: Queue[FaceTask | None] = Queue(maxsize=MAX_QUEUE_SIZE)
    emotion_queue: Queue[FaceTask | None] = Queue(maxsize=MAX_QUEUE_SIZE)
    result_queue: Queue[FaceResult] = Queue()
    stop_event = threading.Event()
    threads: list[threading.Thread] = []
    cap = None

    try:
        # Independent pools isolate slow emotion calls from identity inference.
        for _ in range(NUM_WORKER_THREADS):
            t = threading.Thread(
                target=face_recognition_worker,
                args=(face_queue, result_queue, stop_event),
                daemon=True,
            )
            t.start()
            threads.append(t)

        for _ in range(NUM_WORKER_THREADS):
            t = threading.Thread(
                target=emotion_detection_worker,
                args=(emotion_queue, result_queue, stop_event),
                daemon=True,
            )
            t.start()
            threads.append(t)

        cap = cv2.VideoCapture(0)
        # Camera drivers may ignore these requests; actual frame dimensions below
        # are authoritative for landmark scaling and crop clipping.
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
        cap.set(cv2.CAP_PROP_FPS, 15)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)

        emotion_counter: defaultdict[str, int] = defaultdict(int)
        face_cache = ThreadSafeFaceCache()
        frame_count = 0

        print("[INFO] Starting threaded face recognition...")

        while True:
            ret, frame = cap.read()
            if not ret or frame is None or frame.size == 0:
                break

            frame_count += 1
            h, w = frame.shape[:2]
            current_time = time.time()

            # Drain completed results without blocking camera capture.
            while True:
                try:
                    result_type, face_id, value, timestamp = result_queue.get_nowait()
                except Empty:
                    break
                try:
                    if result_type == "recognition":
                        face_cache.update_face(face_id, "name", value)
                    elif result_type == "emotion":
                        face_cache.update_face(face_id, "emotion", value)
                        if value != "Unknown":
                            emotion_counter[value] += 1
                finally:
                    result_queue.task_done()

            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            results = face_mesh.process(rgb)

            if results.multi_face_landmarks:
                for face_landmarks in results.multi_face_landmarks:
                    # Normalized landmark extrema form the face bounding box.
                    # Padding includes surrounding facial context; clipping keeps
                    # NumPy slices inside the image even near camera borders.
                    x_coords = [lm.x * w for lm in face_landmarks.landmark]
                    y_coords = [lm.y * h for lm in face_landmarks.landmark]
                    if (
                        not x_coords
                        or not y_coords
                        or not np.isfinite(x_coords).all()
                        or not np.isfinite(y_coords).all()
                    ):
                        continue

                    x_min = max(int(min(x_coords)) - 30, 0)
                    x_max = min(int(max(x_coords)) + 30, w)
                    y_min = max(int(min(y_coords)) - 30, 0)
                    y_max = min(int(max(y_coords)) + 30, h)
                    if x_max <= x_min or y_max <= y_min:
                        continue

                    x_center = (x_min + x_max) // 2
                    y_center = (y_min + y_max) // 2
                    face_id = face_cache.get_face_id(x_center, y_center)
                    face_data = face_cache.get_face_data(face_id)
                    face_crop = frame[y_min:y_max, x_min:x_max]

                    if face_crop.size > 0:
                        # Copy before drawing: workers must not observe mutable
                        # frame views containing overlays added by this thread.
                        if current_time - face_data.get("last_recognition", 0) > 1.5:
                            try:
                                face_queue.put_nowait(
                                    (face_id, face_crop.copy(), current_time)
                                )
                            except Full:
                                pass

                        if current_time - face_data.get("last_emotion", 0) > 3.0:
                            try:
                                emotion_queue.put_nowait(
                                    (face_id, face_crop.copy(), current_time)
                                )
                            except Full:
                                pass

                    face_data = face_cache.get_face_data(face_id)
                    cv2.rectangle(
                        frame, (x_min, y_min), (x_max, y_max), (0, 255, 255), 2
                    )
                    cv2.putText(
                        frame,
                        f"{face_data.get('name', 'Unknown')}: "
                        f"{face_data.get('emotion', 'Unknown')}",
                        (x_min, y_min - 10),
                        cv2.FONT_HERSHEY_SIMPLEX,
                        0.6,
                        (0, 0, 255),
                        2,
                    )

            if frame_count % 60 == 0:
                face_cache.cleanup_old_faces()

            if frame_count % 15 == 0:
                stats_y = 30
                cv2.putText(
                    frame, "Emotion Stats:", (w - 200, stats_y),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1,
                )
                for i, (emo, count) in enumerate(
                    sorted(emotion_counter.items(), key=lambda x: -x[1])[:5]
                ):
                    cv2.putText(
                        frame, f"{emo}: {count}",
                        (w - 200, stats_y + 25 + i * 25),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1,
                    )

            cv2.imshow("Face & Emotion Recognition (Threaded)", frame)
            key = cv2.waitKey(1) & 0xFF
            if key == ord("q"):
                break
            elif key == ord("s"):
                cv2.imwrite("capture.jpg", frame)
                print("[INFO] Saved frame as capture.jpg")
            elif key == ord("r"):
                emotion_counter.clear()
                print("[INFO] Reset emotion counters")

    except KeyboardInterrupt:
        print("\n[INFO] Stopping threads...")
    finally:
        stop_event.set()

        # Account for discarded jobs so queue unfinished-task counters stay
        # consistent. Workers account for any jobs they already retrieved.
        for work_queue in (face_queue, emotion_queue):
            while True:
                try:
                    work_queue.get_nowait()
                except Empty:
                    break
                else:
                    work_queue.task_done()

            # One sentinel per worker in this pool, not per worker in both pools.
            for _ in range(NUM_WORKER_THREADS):
                try:
                    work_queue.put(None, timeout=0.1)
                except Full:
                    break

        for thread in threads:
            thread.join(timeout=1.0)

        if cap is not None:
            cap.release()
        cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
