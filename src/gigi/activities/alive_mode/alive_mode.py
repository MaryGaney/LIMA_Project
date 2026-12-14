"""Run Gigi's low-power, screen-based ambient "alive" activity.

This activity is an entry point into the robot framework rather than a hardware
driver. It creates a :class:`gigi.core.robot.GigiRobot` character, optionally
plays a spoken greeting, and then animates the face with autonomous blinks and
occasional directional eye-gaze shifts.

Hardware and software interactions:
    * The calibration service determines whether motor wakeup, the greeting
      wave, and homing are safe. When motors are uncalibrated, this activity
      disables wakeup and does not request a wave or home movement.
    * The character framework provides speech, facial animation, movement, and
      vision lifecycle management. Speech and the face display require their
      corresponding framework backends to be available.
    * Motor hold currents are released after the greeting or resume setup and
      again during cleanup. The ambient loop requests only facial animation,
      avoiding sustained motor power consumption and reducing the risk of
      battery drain and motor/servo overheating.
    * SIGINT and SIGTERM request a cooperative shutdown. Vision shutdown, motor
      release, and character shutdown are attempted when the activity leaves
      its protected execution block.

Design:
    The ambient loop uses randomized blink intervals and short, randomized gaze
    holds to avoid a rigid repeating appearance. A brief polling sleep limits
    CPU usage. Signal handling updates shared shutdown state rather than
    stopping hardware directly inside the handler; cleanup remains in the main
    execution flow.

    The robot framework remains responsible for device detection and backend
    selection. This module adds no direct hardware initialization or worker
    threads of its own.

Usage:
    Run through the package entry point::

        python -m gigi.activities.alive_mode.alive_mode

    Resume ambient animation without the initial spoken greeting::

        python -m gigi.activities.alive_mode.alive_mode --no-greeting

    Unrecognized command-line arguments are intentionally ignored so a hosting
    launcher can supply its own options.
"""

# --- Standard library dependencies ---
import os
import sys
import time
import random
import signal
import threading
from types import FrameType

# --- Robot framework dependencies ---
from gigi.core.robot import GigiRobot as Character
from gigi.core.config import IS_ROBOT
from gigi.hardware.identity import (
    get_robot_spoken_bt_id,
    is_first_bt_connection_done,
)

ANNOUNCE_BT_ID_ON_WAKEUP: bool = True


# --- Activity entry point and lifecycle ---
def main() -> None:
    """Initialize the character and run the low-power ambient face loop.

    Command-line options are read from ``sys.argv``. ``--no-greeting`` skips
    speech and the greeting wave, but retains calibrated homing and motor
    release before entering ambient mode. Unknown arguments are accepted and
    ignored.

    Calibration gates all explicit physical movement requested by this
    activity: an uncalibrated robot is initialized without motor wakeup and
    receives a voice-only greeting. Once initialization is complete, the loop
    animates only the face.

    SIGINT and SIGTERM set the shutdown state. The loop and gaze-hold polling
    observe that state; framework calls already in progress must return before
    normal cleanup can proceed. Errors during the greeting or ambient loop are
    reported and followed by cleanup.

    Args:
        None.

    Returns:
        None.

    Raises:
        SystemExit: If argument parsing requests help or reports a CLI error.
        ValueError: If signal handlers are registered outside the main thread.
        Exception: If calibration, character initialization, signal setup, or
            cleanup fails. Greeting and ambient-loop exceptions are caught and
            printed rather than propagated.

    Example:
        From a launcher running on the main thread::

            from gigi.activities.alive_mode.alive_mode import main

            main()
    """
    # --- Command-line configuration ---
    import argparse

    parser = argparse.ArgumentParser(description="Gigi Alive Mode")
    parser.add_argument(
        "--no-greeting",
        action="store_true",
        help="Skip initial greeting speech and wave",
    )
    parser.add_argument(
        "--identify",
        action="store_true",
        help="Wave and speak short identification",
    )
    args, _ = parser.parse_known_args()

    print("====================================================")
    print("            GIGI Showcase: Alive Mode               ")
    print("====================================================")

    # --- Calibration-aware character initialization ---
    from gigi.hardware.calibration import is_motor_calibrated

    calibrated = is_motor_calibrated()

    # Disable framework wakeup for uncalibrated motors so initialization does
    # not request homing before a safe reference position has been established.
    gigi = Character(
        wakeup=calibrated,
        activity="Showcase Alive",
    )
    gigi.face.overlay_text = None
    time.sleep(1)  # Allow character modules to initialize.

    # --- Cooperative shutdown state ---
    running: bool = True
    stop_event: threading.Event = threading.Event()
    allow_track: bool = True

    def handle_signal(signum: int, frame: FrameType | None) -> None:
        """Request shutdown without performing hardware cleanup in the handler.

        The running flag controls the main loop and gaze-hold polling. The
        event also records the stop request; this activity does not currently
        wait on it.

        Args:
            signum: Received signal number, normally SIGINT or SIGTERM.
            frame: Interrupted Python stack frame, or None when unavailable.
                Accepted for compatibility with ``signal.signal`` callbacks.

        Returns:
            None.

        Raises:
            OSError: If writing the shutdown message to standard output fails.
        """
        nonlocal running
        print(f"[Alive Mode] Received signal {signum}. Exiting cleanly...")
        running = False
        stop_event.set()

    # Python requires signal registration on the main interpreter thread.
    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    # --- LIMA walk-up check-ins (foot pedal while idle, see mentor/walk_up.py) ---
    walk_up = None
    try:
        from gigi.mentor.walk_up import walk_up_settings

        walk_up = walk_up_settings()
    except Exception as e:
        print(f"[Alive Mode] LIMA walk-up check-ins unavailable: {e}")

    try:
        # --- Optional greeting and transition to released motors ---
        if args.identify:
            greeting_text = "Hi there! Here I am!"
        elif walk_up is not None:
            greeting_text = walk_up.get(
                "boot_greeting",
                "Hi! I'm LIMA. To talk with me, hold down the foot pedal and say hi.")
            if ANNOUNCE_BT_ID_ON_WAKEUP and not is_first_bt_connection_done():
                greeting_text = f"{greeting_text} My Bluetooth name is Gigi {get_robot_spoken_bt_id()}."
        elif ANNOUNCE_BT_ID_ON_WAKEUP and not is_first_bt_connection_done():
            spoken_id = get_robot_spoken_bt_id()
            greeting_text = (
                f"Hello everyone! I am Gigi {spoken_id}, "
                "it is wonderful to meet you today!"
            )
        else:
            greeting_text = (
                "Hello everyone! I am Gigi. "
                "It is wonderful to meet you today!"
            )

        if not args.no_greeting or args.identify:
            if calibrated:
                print(
                    "[Alive Mode] Robot is calibrated. "
                    "Playing initial greeting with wave..."
                )
                gigi.run_character(
                    viseme_data={
                        "text": greeting_text,
                        "file": None,
                    },
                    movement_data="wave_hello",
                )
                print(
                    "[Alive Mode] Homing motors and releasing hold currents "
                    "to save battery..."
                )
                if gigi.movement:
                    gigi.movement.home_position()
                    gigi.movement.release()
            else:
                # Never request a wave or home movement without calibration.
                print(
                    "[Alive Mode] Robot is UNCALIBRATED! "
                    "Greeting vocally without moving motors..."
                )
                gigi.run_character(
                    viseme_data={
                        "text": greeting_text,
                        "file": None,
                    }
                )
                if gigi.movement:
                    gigi.movement.release()
        else:
            print("[Alive Mode] Resuming ambient alive mode (skipping greeting).")
            if gigi.movement:
                if calibrated:
                    gigi.movement.home_position()
                gigi.movement.release()

        # --- Screen-only ambient animation ---
        last_look_around_time: float = time.time()
        next_blink_time: float = time.time() + random.uniform(3.0, 6.0)

        print(
            "[Alive Mode] Entering low-power facial ambient loop "
            "(screen-only, zero motor power). "
            "Press Ctrl+C or send stop signal to exit."
        )
        pedal = getattr(gigi.hearing, "push_to_talk", None) if (walk_up is not None and gigi.hearing) else None
        if pedal is not None:
            print("[Alive Mode] LIMA walk-up: press the foot pedal and say hi to start a check-in.")
        while running:
            # A student pressed the pedal: greet them and run a walk-up check-in.
            if pedal is not None and pedal.available and pedal.pressed:
                try:
                    from gigi.mentor.walk_up import handle_pedal_press

                    handle_pedal_press(gigi)
                except Exception as e:
                    print(f"[Alive Mode] Walk-up check-in failed: {e}")
                pedal.wait_for(False, timeout=30.0)  # a pedal still held must not start a new session
                gigi.face.run_sequence("idle")
                last_look_around_time = time.time()
                next_blink_time = time.time() + random.uniform(3.0, 6.0)
                continue

            # Blinks use a scheduled deadline, resampled after each blink.
            # These face sequences do not request physical motor movement.
            if time.time() >= next_blink_time:
                gigi.face.run_sequence("blink")
                next_blink_time = time.time() + random.uniform(4.0, 8.0)

            # Preserve the existing gaze timing policy: sample a fresh elapsed
            # threshold on each poll rather than scheduling a fixed deadline.
            if time.time() - last_look_around_time > random.uniform(7.0, 14.0):
                eye_seq: str = random.choice(
                    ["look_left", "look_right", "look_up", "look_down"]
                )
                gigi.face.run_sequence(eye_seq)

                # Hold the gaze briefly. Polling the shutdown flag makes this
                # wait cooperative instead of one uninterrupted long sleep.
                look_start: float = time.time()
                look_duration: float = random.uniform(1.2, 2.2)
                while running and (time.time() - look_start < look_duration):
                    time.sleep(0.1)

                # Restore centered eyes and allow a short pause before the
                # next blink. This also occurs if shutdown interrupted a hold.
                gigi.face.run_sequence("idle")
                last_look_around_time = time.time()
                next_blink_time = time.time() + random.uniform(2.5, 5.0)

            # Limit polling CPU usage while remaining responsive to shutdown.
            time.sleep(0.1)

    except Exception as e:
        print(f"[Alive Mode] Error in main loop: {e}")

    finally:
        # --- Framework and hardware cleanup ---
        # Retain the framework's shutdown order: stop vision, release motor
        # hold currents, then stop the character and its remaining modules.
        print("[Alive Mode] Performing clean up...")
        if gigi.vision:
            gigi.vision.stop_vision()
        if gigi.movement:
            print("[Alive Mode] Ensuring all motor hold currents are released...")
            gigi.movement.release()
        gigi.stop_character()
        print("[Alive Mode] Gigi has finished cleanly.")


# --- Direct module execution ---
if __name__ == "__main__":
    main()
