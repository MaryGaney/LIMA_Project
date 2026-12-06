"""Run Gigi's live face-recognition demonstration with CSV telemetry.

This activity coordinates the robot framework's face display, background vision
service, and movement controller. The vision service owns camera acquisition,
face tracking, and recognition; this script reads its latest tracking data,
shows a camera-feed overlay, and records recognition results for inspection.

For every recently observed face, the CSV log contains a wall-clock timestamp,
elapsed seconds, tracking ID, center coordinates, bounding box, assigned name,
new-face status, closest database match, and closest-match distance. Logs are
written beneath ``config.PROJECT_ROOT / "logs"``. Distance values are supplied
by the vision service; this activity does not compute recognition scores.

Hearing, speech, viseme animation, and conversation are disabled before the
robot class is imported so that framework initialization uses the activity's
configuration. These settings modify shared configuration for the process.

Dependencies and hardware:
    Requires Python 3.10+, the installed ``gigi`` framework, and its configured
    camera, recognition models, display backend, and movement hardware. When
    the face display uses OpenCV, ``Character._cv_wait`` keeps its GUI event
    processing active between polling iterations. Other display backends use
    a normal sleep.

Lifecycle:
    The robot starts with its wake-up positioning enabled. SIGINT and SIGTERM
    request a graceful exit from the polling loop. Cleanup stops vision,
    returns available motors to their home position, and stops the character.
    Signal registration requires execution on Python's main thread.

Example:
    Run the activity from an environment configured for the robot::

        python -m gigi.activities.social.face_recognition_demo

    Press Ctrl+C, or send SIGTERM, to stop the demonstration.
"""

# --- Standard-library dependencies ---
# Retain the activity's existing imports for compatibility.
import os
import sys
import time
import random
import signal
import threading
import re
import csv
from types import FrameType
from typing import Any

# --- Activity configuration ---
from gigi.core import config

# Set these before importing the robot implementation: startup code may consult
# shared configuration while constructing its modules.
config.HAS_HEARING = False
config.HAS_SPEECH = False
config.HAS_VISEME = False
config.HAS_CONVERSATION = False

from gigi.core.robot import GigiRobot as Character


# --- Demonstration lifecycle ---
def main() -> None:
    """Start the robot and display and log live face-recognition results.

    Poll the background vision service approximately every 0.1 seconds. Only
    faces whose ``last_seen`` timestamp is less than 1.5 seconds old are
    displayed and logged. The display is limited to six text lines, while the
    CSV records every qualifying face on each polling iteration.

    SIGINT and SIGTERM set a shutdown flag rather than performing hardware
    operations inside the signal handler. Exceptions within the vision startup
    and polling block are reported to the console before cleanup is attempted.

    Args:
        None.

    Returns:
        None.

    Raises:
        Exception: Robot initialization, log setup, signal registration, or
            hardware cleanup failures propagate to the caller. Exceptions in
            the main polling block are caught and printed.
        ValueError: Signal registration is attempted outside the main thread.

    Example:
        Invoke from the main thread of a configured robot process::

            main()
    """
    print("====================================================")
    print("           GIGI: Face Recognition Demo               ")
    print("====================================================")

    # --- Robot initialization and display configuration ---
    # wakeup=True enables the framework's startup look and motor positioning.
    gigi: Character = Character(
        character_name="fuzzy",
        wakeup=True,
        activity="Face Recognition Demo",
    )
    if gigi.face:
        gigi.face.overlay_text = None
    time.sleep(2)  # Allow motors and other robot modules to initialize.

    # The robot-level flag enables the feed; the face-level flag configures the
    # display module itself when that optional module is available.
    gigi.show_camera_feed = True
    if gigi.face:
        gigi.face.show_camera_feed = True
        gigi.face.overlay_text = "Starting Face Recognition..."

    # --- Run state and telemetry setup ---
    running: bool = True
    stop_event: threading.Event = threading.Event()
    start_time: float = time.time()

    log_dir: str = os.path.abspath(
        os.path.join(str(config.PROJECT_ROOT), "logs")
    )
    os.makedirs(log_dir, exist_ok=True)
    timestamp_str: str = time.strftime("%Y%m%d_%H%M%S")
    log_file_path: str = os.path.join(
        log_dir, f"face_rec_log_{timestamp_str}.csv"
    )

    print(f"[Face Rec Demo] Logging details to: {log_file_path}")

    # newline="" lets csv.writer manage line endings correctly on Windows as
    # well as Unix. UTF-8 preserves recognition names in the telemetry file.
    with open(log_file_path, "w", newline="", encoding="utf-8") as csvfile:
        writer = csv.writer(csvfile)
        writer.writerow(
            [
                "Timestamp",
                "ElapsedSeconds",
                "FaceID",
                "X_Center",
                "Y_Center",
                "Box",
                "AssignedName",
                "IsNew",
                "ClosestMatchName",
                "ClosestDistance",
            ]
        )

    # --- Signal-driven shutdown ---
    def handle_signal(signum: int, frame: FrameType | None) -> None:
        """Request shutdown without running hardware cleanup in the handler.

        Args:
            signum: Received signal number, normally SIGINT or SIGTERM.
            frame: Interrupted Python stack frame, supplied by ``signal``.
                Unused by this handler.

        Returns:
            None.

        Raises:
            OSError: Console output fails.

        Notes:
            The polling loop observes ``running``. The event also records the
            stop request, but this activity does not wait on it.
        """
        nonlocal running
        print(
            f"[Face Rec Demo] Received stop signal {signum}. Exiting cleanly..."
        )
        running = False
        stop_event.set()

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    try:
        # --- Background vision startup ---
        # Camera processing runs in the vision service rather than this loop.
        if gigi.vision:
            print("[Face Rec Demo] Starting background vision system...")
            gigi.vision.run_vision()
            time.sleep(1.0)

        print(
            "[Face Rec Demo] Entering face recognition loop. "
            "Press Ctrl+C or send STOP to exit."
        )

        last_log_print_time: float = 0.0
        last_debug_print_time: float = 0.0

        # --- Face polling, logging, and overlay updates ---
        while running:
            # Throttle diagnostics independently of recognition-result output.
            if time.time() - last_debug_print_time > 2.0:
                is_running: bool = (
                    gigi.vision.running if gigi.vision else False
                )
                has_frame: bool = (
                    gigi.vision.get_latest_frame() is not None
                    if gigi.vision
                    else False
                )
                print(
                    f"[Debug] vision.running={is_running}, "
                    f"latest_frame={'Not None' if has_frame else 'None'}, "
                    f"show_camera_feed={gigi.show_camera_feed}"
                )
                last_debug_print_time = time.time()

            # Tracking IDs and metadata originate in the vision implementation.
            # Use its last_seen wall-clock timestamp to exclude stale tracks.
            faces_detected: list[tuple[Any, dict[str, Any]]] = []
            if gigi.vision and gigi.vision.running:
                last_data = gigi.vision.get_last_data()
                current_time: float = time.time()

                for fid, face_info in last_data.items():
                    last_seen_age: float = current_time - face_info.get(
                        "last_seen", 0
                    )
                    if last_seen_age < 1.5:
                        faces_detected.append((fid, face_info))

            if faces_detected:
                log_entries: list[str] = []
                overlay_lines: list[str] = [
                    f"Detecting: Yes ({len(faces_detected)} face(s))"
                ]

                # Log every polling observation, not just new identities.
                # A context manager closes the file after each append batch.
                with open(
                    log_file_path, "a", newline="", encoding="utf-8"
                ) as csvfile:
                    writer = csv.writer(csvfile)
                    current_time_str: str = time.strftime(
                        "%Y-%m-%d %H:%M:%S"
                    )
                    elapsed_time: float = time.time() - start_time

                    for fid, info in faces_detected:
                        name: str = info.get("name", "Unknown")
                        is_new: bool = info.get("is_new", True)
                        closest_name: str = info.get("closest_name", "None")
                        closest_dist: float = info.get("closest_dist", 1.0)
                        x = info.get("x", 0)
                        y = info.get("y", 0)
                        box = info.get("box", (0, 0, 0, 0))

                        # Keep coordinates and bounding boxes in the vision
                        # service's native representation; do not rescale them.
                        writer.writerow(
                            [
                                current_time_str,
                                f"{elapsed_time:.2f}",
                                fid,
                                x,
                                y,
                                str(box),
                                name,
                                is_new,
                                closest_name,
                                f"{closest_dist:.4f}",
                            ]
                        )

                        # Restrict display/console names to ASCII for display
                        # compatibility; the CSV retains the original names.
                        safe_name: str = name.encode(
                            "ascii", errors="ignore"
                        ).decode()
                        safe_closest: str = closest_name.encode(
                            "ascii", errors="ignore"
                        ).decode()

                        overlay_lines.append(f"ID {fid}: {safe_name}")
                        overlay_lines.append(
                            f"  Closest: {safe_closest} ({closest_dist:.2f})"
                        )
                        log_entries.append(
                            f"FaceID {fid} -> Assigned: '{safe_name}' | "
                            f"Closest DB Match: '{safe_closest}' "
                            f"(dist: {closest_dist:.4f})"
                        )

                # Console throttling does not reduce CSV sampling frequency.
                if time.time() - last_log_print_time > 1.0:
                    print(
                        f"\n[Face Rec Demo] --- Timestamp: "
                        f"{time.strftime('%H:%M:%S')} ---"
                    )
                    for entry in log_entries:
                        print(f"  {entry}")
                    last_log_print_time = time.time()

                if gigi.face:
                    # Bound text height so the overlay fits the robot screen.
                    gigi.face.overlay_text = "\n".join(overlay_lines[:6])
            else:
                if gigi.face:
                    gigi.face.overlay_text = "Detecting: No\nNo faces in view."
                if time.time() - last_log_print_time > 2.0:
                    print("[Face Rec Demo] Scanning... No faces in view.")
                    last_log_print_time = time.time()

            # OpenCV requires GUI event processing during the polling delay.
            # Delegate to the framework helper instead of blocking its window.
            if gigi.face and gigi.face.IMAGE_OPTION == "cv":
                gigi._cv_wait(0.1)
            else:
                time.sleep(0.1)

    except Exception as e:
        print(f"[Face Rec Demo] Error in main loop: {e}")

    finally:
        # --- Hardware and service cleanup ---
        # Stop camera processing before returning motors home and shutting down
        # the character. Optional modules may be absent in a configuration.
        print("[Face Rec Demo] Performing clean up...")
        if gigi.vision:
            gigi.vision.stop_vision()
        if gigi.movement:
            print("[Face Rec Demo] Moving motors back to home position...")
            gigi.movement.home_position()
        gigi.stop_character()
        print(f"[Face Rec Demo] Finished. Saved run log to: {log_file_path}")


# --- Script entry point ---
if __name__ == "__main__":
    main()
