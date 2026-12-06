"""Manually verify camera-based face tracking and torso centering on Gigi.

This verification script exercises the robot framework through
``GigiRobot.follow_face`` rather than implementing tracking or motor control
itself. It initializes the ``fuzzy`` character with motor wake-up enabled,
checks that vision and movement modules are available, and runs face tracking
for a requested timeout of 30 seconds.

Dependencies and hardware:
    The ``gigi`` package must be installed or available on the Python import
    path. The robot configuration must provide working vision and movement
    modules, including their camera, motor hardware, and software dependencies.
    Hardware discovery, image processing, and actuator control remain the
    responsibility of the robot framework.

Usage:
    Run this module directly on a configured robot. Look at the camera and
    move left and right while observing torso centering and terminal metrics.
    Ensure that the robot has sufficient clearance to move safely.

Lifecycle:
    This is an interactive hardware verification, not an automated assertion
    test. Ctrl+C ends tracking gracefully. Once character initialization
    succeeds, cleanup is attempted even if a required module is unavailable
    or tracking fails. The framework's ``stop_character`` method owns thread
    shutdown and associated resource cleanup.
"""

# --- Imports ---

import os
import sys
import time

from gigi.core.robot import GigiRobot as Character


# --- Interactive Verification ---

def test_follow_face() -> None:
    """Verify face tracking and torso centering with the fuzzy character.

    Initialize the character with ``wakeup=True`` and the
    ``FollowFaceTest`` activity, then require both vision and movement
    modules before starting tracking. Delegate the tracking loop and its
    30-second timeout handling to ``follow_face``.

    A keyboard interrupt is reported as a graceful user exit. Other
    exceptions during prerequisite checks or tracking are printed for
    diagnosis. After successful construction, ``stop_character`` is always
    attempted, including when a prerequisite check returns early.

    Args:
        None.

    Returns:
        None.

    Raises:
        Exception: If character construction or ``stop_character`` fails.
            Exceptions from prerequisite checks and tracking are reported
            rather than propagated.

    Example:
        On a configured robot with camera and motor hardware connected::

            test_follow_face()

        Move left and right in front of the camera to inspect torso
        centering, or press Ctrl+C to stop before the timeout.
    """
    print("==================================================")
    print("        Gigi Face-Tracking (Follow Face) Test     ")
    print("==================================================")
    print("Initializing Gigi Character...")

    # Construction selects the character and wakes its motors. If it fails,
    # no fully initialized character is available to clean up here.
    gigi: Character = Character(
        character_name="fuzzy",
        wakeup=True,
        activity="FollowFaceTest",
    )

    try:
        # Keep prerequisite checks inside the cleanup scope: initialization
        # may have started resources even when one module is unavailable.
        if not gigi.vision:
            print("[Error] Vision module is not enabled or failed to initialize.")
            return
        if not gigi.movement:
            print("[Error] Movement module is not enabled or failed to initialize.")
            return

        print("\nStarting Face-Tracking loop for 30 seconds.")
        print("Look at the camera and move left/right to test torso centering.")
        print("Watch the terminal for detailed debug metrics.\n")

        # The framework owns detection, torso control, and timeout enforcement.
        gigi.follow_face(timeout=30)
    except KeyboardInterrupt:
        print("\nFace-tracking test interrupted by user.")
    except Exception as e:
        print(f"\nError occurred during face tracking: {e}")
    finally:
        # Delegate thread shutdown and window/resource cleanup to the robot.
        # Only report clean completion if shutdown actually succeeds.
        print("Cleaning up character and stopping threads...")
        gigi.stop_character()
        print("Test finished cleanly.")


# --- Script Entry Point ---

if __name__ == "__main__":
    test_follow_face()
