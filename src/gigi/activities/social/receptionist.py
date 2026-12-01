"""Run Gigi's autonomous receptionist showcase activity.

Receptionist Mode coordinates the robot framework's vision, face display,
speech, and movement subsystems to welcome visitors without operator input.
Background vision supplies recently observed faces and recognition results;
the activity polls those results and greets recognized visitors by name.
A per-person 45-second cooldown prevents repeated greetings while a visitor
remains in view.

The camera display shows detection status and the closest recognition
candidate's distance. During a greeting, this diagnostic overlay is temporarily
replaced with the greeting text. Between greetings, the robot blinks, performs
subtle movements, and alternates face tracking with randomized looking around
to maintain a visibly active presence.

Dependencies and hardware:
    This module requires the ``gigi.core`` configuration and robot framework.
    The framework provides camera capture and face recognition, face rendering
    (including an optional OpenCV display), speech output, and motor control.
    Hardware availability and device initialization are managed by
    ``GigiRobot`` rather than by this activity.

Configuration:
    Hearing and conversational interaction are disabled before importing the
    robot class. Receptionist speech is initiated by this activity, not by a
    conversational input loop. These configuration assignments affect the
    shared framework configuration for the importing process.

Lifecycle:
    The robot starts with its wake-up pose, enables the camera feed, and starts
    background vision. The foreground loop runs for up to 20 minutes, measured
    from shortly after robot construction, or until SIGINT/SIGTERM requests
    shutdown. A threading event communicates cancellation to face tracking.
    The cleanup path stops vision, returns motors home, and stops the robot.

Design:
    Greetings and movement commands remain serialized in the foreground loop;
    face recognition runs through the framework's background vision service.
    OpenCV-aware waits keep the display responsive during idle polling and
    short looking-around pauses. Recognition freshness checks reject stale
    observations, independently of the per-person greeting cooldown.

Example:
    Run from an environment with the Gigi framework and hardware configured::

        python -m gigi.activities.social.receptionist
"""

# --- Standard-library dependencies ---
import os
import sys
import time
import random
import signal
import threading
import re
from types import FrameType

# --- Framework configuration ---
from gigi.core import config

# Apply activity settings before importing the robot implementation, which may
# consult these shared flags when initializing its subsystems.
config.HAS_HEARING = False
config.HAS_CONVERSATION = False

from gigi.core.robot import GigiRobot as Character


# --- Activity lifecycle ---
def main() -> None:
    """Initialize the robot and run the autonomous receptionist activity.

    Start background face recognition, deliver an initial welcome, and poll
    fresh face observations for visitors eligible for a personalized greeting.
    Eligibility excludes framework placeholder names and requires more than
    45 seconds since that person's previous greeting. Idle behavior alternates
    tracking and panning while scheduling blinks and subtle body movements.

    SIGINT and SIGTERM request a cooperative exit: the handler clears the loop
    flag and sets the event passed to ``follow_face``. In-flight framework
    commands and ordinary sleeps may finish before shutdown proceeds.

    Args:
        None.

    Returns:
        None.

    Raises:
        Exception: Robot construction, startup configuration, signal handler
            registration, or cleanup may propagate framework or hardware
            errors. Exceptions within the protected activity loop are logged
            before cleanup rather than re-raised.
        ValueError: Signal handler registration fails if called outside the
            main thread.

    Example:
        Invoke from the main thread of a configured robot process::

            main()

    Notes:
        This function changes shared framework configuration through the
        module-level settings, registers process signal handlers, and controls
        physical hardware. The registered handlers are not restored on exit.
    """
    print("====================================================")
    print("           GIGI Showcase: Receptionist Mode          ")
    print("====================================================")

    # --- Robot initialization ---
    # wakeup=True enables the framework's startup look and positioning.
    gigi = Character(
        character_name="fuzzy",
        wakeup=True,
        activity="Showcase Receptionist",
    )
    gigi.show_camera_feed = True
    if gigi.face:
        gigi.face.show_camera_feed = True
        gigi.face.overlay_text = None
    time.sleep(2)  # Allow motors and modules to initialize.

    # --- Activity state and cooperative cancellation ---
    running: bool = True
    stop_event = threading.Event()
    allow_track: bool = True
    start_time: float = time.time()

    # Names are the recognition system's person identifiers. Timestamps are
    # recorded when a greeting begins, not when its speech/movement completes.
    last_greeted: dict[str, float] = {}

    def handle_signal(signum: int, frame: FrameType | None) -> None:
        """Request cooperative shutdown after a process termination signal.

        Args:
            signum: Received signal number, normally SIGINT or SIGTERM.
            frame: Interrupted Python stack frame, supplied by ``signal``;
                unused by this handler and potentially ``None``.

        Returns:
            None.

        Raises:
            No exceptions are intentionally raised.

        Notes:
            The loop flag stops foreground polling, while the event requests
            cancellation of an active framework face-tracking operation.
            Hardware cleanup is left to ``main``'s ``finally`` block.
        """
        nonlocal running
        print(f"[Receptionist Mode] Received signal {signum}. Exiting cleanly...")
        running = False
        stop_event.set()

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    try:
        # --- Background perception and initial welcome ---
        if gigi.vision:
            print("[Receptionist Mode] Starting background vision system...")
            gigi.vision.run_vision()
            time.sleep(1.0)

        print("[Receptionist Mode] Playing initial welcome...")
        gigi.run_character(
            viseme_data={
                'text': "Hello everyone! I am Gigi, and I will be your receptionist today.",
                'file': None,
            },
            movement_data='wave_hello',
        )

        print("[Receptionist Mode] Lowering arms...")
        gigi.run_character(movement_data='arms_down')

        last_shift_time = time.time()
        last_look_around_time = time.time()
        next_blink_time = time.time() + random.uniform(3.0, 6.0)

        print(
            "[Receptionist Mode] Entering main loop. "
            "Greet loop will run up to 20 minutes or until STOP signal."
        )

        # --- Foreground receptionist loop ---
        while running:
            # 1. Bound the activity duration. Timing intentionally uses the same
            # wall-clock source as vision observations and greeting timestamps.
            elapsed = time.time() - start_time
            if elapsed > 1200:
                print(
                    "[Receptionist Mode] 20 minutes elapsed. "
                    "Shutting down receptionist..."
                )
                running = False
                break

            # 2. Scan recent observations for diagnostics and greeting
            # eligibility. Detection, nearest-candidate reporting, and an
            # accepted identity are separate pieces of recognition state.
            face_detected_now = False
            closest_name_debug = "None"
            closest_dist_debug = 1.0
            recognized_name = None

            if gigi.vision and gigi.vision.running:
                last_data = gigi.vision.get_last_data()
                for fid, face_info in last_data.items():
                    # Ignore stale tracks even if the vision service still
                    # retains them in its most recent data snapshot.
                    if time.time() - face_info.get('last_seen', 0) < 1.5:
                        face_detected_now = True
                        c_name = face_info.get('closest_name', 'None')
                        c_dist = face_info.get('closest_dist', 1.0)

                        # Lower recognition distance indicates a closer match.
                        # A nearest candidate need not be an accepted identity.
                        if c_name != 'None':
                            if (
                                closest_name_debug == "None"
                                or c_dist < closest_dist_debug
                            ):
                                closest_name_debug = c_name
                                closest_dist_debug = c_dist

                        name = face_info.get('name', 'Unknown')
                        # Generated face IDs and in-progress recognition labels
                        # are not visitor names and must not trigger greetings.
                        is_face_pattern = (
                            re.match(r'^face_\d{4}$', name) is not None
                        )
                        is_unknown = (
                            name == 'Unknown'
                            or is_face_pattern
                            or name == 'Recognizing...'
                        )

                        if not is_unknown:
                            # Keep cooldowns independent for each person so one
                            # greeting does not suppress greetings to others.
                            if time.time() - last_greeted.get(name, 0) > 45.0:
                                recognized_name = name
                                # Continue scanning for diagnostic accuracy.
                                # If several people qualify, the last eligible
                                # name in this snapshot is greeted this cycle.

            # The camera diagnostic overlay is refreshed on each polling pass.
            if gigi.face:
                gigi.face.overlay_text = (
                    f"Face Detected: {'Yes' if face_detected_now else 'No'}\n"
                    f"Closest: {closest_name_debug} "
                    f"(dist: {closest_dist_debug:.3f})"
                )

            # 3. Give personalized greetings priority over idle behavior.
            if recognized_name:
                print(
                    f"[Receptionist Mode] Recognized: {recognized_name}. "
                    "Greeting..."
                )
                last_greeted[recognized_name] = time.time()

                # run_character can redirect gaze by looking up names in the
                # egocentric database. Supply a neutral entry only if absent,
                # preserving any existing person-specific spatial estimate.
                if recognized_name not in gigi.egocentric_db:
                    gigi.egocentric_db[recognized_name] = {
                        "angle": 0.0,
                        "timestamp": time.time(),
                    }

                greeting_text = (
                    f"Hi {recognized_name}. It's great to see you"
                )
                gigi.face.overlay_text = greeting_text

                # The framework coordinates speech/visemes, the wave motion,
                # and automatic gaze redirection toward the named visitor.
                gigi.run_character(
                    viseme_data={'text': greeting_text, 'file': None},
                    movement_data='wave_hello',
                )
                gigi.run_character(movement_data='arms_down')

                # Briefly retain the greeting before resuming diagnostics.
                time.sleep(3.0)
                gigi.face.overlay_text = None

                # Reset idle timers so a completed greeting is not immediately
                # followed by another body movement or gaze shift.
                last_shift_time = time.time()
                last_look_around_time = time.time()
                next_blink_time = time.time() + random.uniform(4.0, 7.0)
                allow_track = False  # Pan before tracking another face.
                continue

            # --- Idle animation and gaze behavior ---
            # 4. Blink deadlines are sampled once after each blink.
            if time.time() >= next_blink_time:
                gigi.face.run_sequence("blink")
                next_blink_time = time.time() + random.uniform(3.0, 6.0)

            # 5. Subtle movement thresholds are sampled on each polling pass,
            # preserving the activity's randomized 15-to-25-second cadence.
            if time.time() - last_shift_time > random.uniform(15.0, 25.0):
                shift_seq = random.choice(
                    [
                        "alive_shift",
                        "alive_look_around",
                        "alive_gently_look_left",
                        "alive_gently_look_right",
                    ]
                )
                print(
                    "[Receptionist Mode] Executing subtle movement: "
                    f"{shift_seq}"
                )
                gigi.run_character(movement_data=shift_seq)
                last_shift_time = time.time()
                last_look_around_time = time.time()
                next_blink_time = time.time() + random.uniform(4.0, 7.0)

            # 6. Alternate tracking with panning rather than remaining locked
            # onto one face. This threshold is also resampled each loop pass.
            if time.time() - last_look_around_time > random.uniform(8.0, 15.0):
                face_seen = False
                if gigi.vision and gigi.vision.running:
                    last_data = gigi.vision.get_last_data()
                    # The idle tracking decision uses the first available
                    # observation and a slightly wider freshness window.
                    # Short-circuiting prevents iteration on an empty mapping.
                    face_seen = len(last_data) > 0 and (
                        time.time()
                        - next(iter(last_data.values())).get('last_seen', 0)
                        < 2.0
                    )

                if face_seen and allow_track:
                    print(
                        "[Receptionist Mode] Face detected. "
                        "Following face smoothly..."
                    )
                    gigi.follow_face(timeout=5.0, stop_event=stop_event)
                    allow_track = False  # Force panning on the next cycle.
                else:
                    print("[Receptionist Mode] Smoothly looking around...")
                    # Targets use the movement subsystem's coordinate
                    # convention; calibration and motor limits remain there.
                    target_torso = random.uniform(-0.25, 0.25)
                    target_neck = random.uniform(-0.15, 0.15)
                    if gigi.movement:
                        gigi.run_character(
                            movement_data={
                                "torso": target_torso,
                                "neck": target_neck,
                                "duration": 2.0,
                            }
                        )

                    eye_seq = random.choice(
                        ["look_left", "look_right", "look_up", "look_down"]
                    )
                    gigi.face.run_sequence(eye_seq)

                    # Keep OpenCV event processing alive during the gaze hold.
                    # Check running between short waits for signal-driven exit.
                    look_start = time.time()
                    while running and (time.time() - look_start < 1.5):
                        if gigi.face and gigi.face.IMAGE_OPTION == "cv":
                            gigi._cv_wait(0.1)
                        else:
                            time.sleep(0.1)

                    gigi.face.run_sequence("idle")
                    allow_track = True

                last_look_around_time = time.time()

            # Pace polling without starving the OpenCV window's render loop.
            if gigi.face and gigi.face.IMAGE_OPTION == "cv":
                gigi._cv_wait(0.1)
            else:
                time.sleep(0.1)

    except Exception as e:
        print(f"[Receptionist Mode] Error in main loop: {e}")

    finally:
        # --- Hardware and subsystem cleanup ---
        # Stop perception before returning motors home and stopping the robot.
        # Cleanup also runs when the protected activity raises an exception.
        print("[Receptionist Mode] Performing clean up...")
        if gigi.vision:
            gigi.vision.stop_vision()
        if gigi.movement:
            print("[Receptionist Mode] Moving motors back to home position...")
            gigi.movement.home_position()
        gigi.stop_character()
        print("[Receptionist Mode] Receptionist demo finished cleanly.")


# --- Command-line entry point ---
if __name__ == "__main__":
    main()
