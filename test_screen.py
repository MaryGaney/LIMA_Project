#!/usr/bin/env python3
"""Simple standalone screen-only verification script for Gigi.

Run directly from /home/orangepi/Code/gigi over Bluetooth/SSH:
    python3 test_screen.py
or:
    .venv/bin/python test_screen.py

Assumes ONLY the screen is connected (does not import or touch any motors).
"""

from __future__ import annotations

import os
import socket
import sys
import time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
VENV_PYTHON = os.path.join(BASE_DIR, ".venv", "bin", "python")

# Auto-switch into .venv/bin/python if launched with system python3 on the robot
if (
    os.path.exists(VENV_PYTHON)
    and os.path.abspath(sys.executable) != os.path.abspath(VENV_PYTHON)
    and os.environ.get("GIGI_VENV_REEXEC") != "1"
):
    os.environ["GIGI_VENV_REEXEC"] = "1"
    os.execv(VENV_PYTHON, [VENV_PYTHON, os.path.abspath(__file__), *sys.argv[1:]])

# Ensure X11 display environment variables are set when running from SSH / BT shell
os.environ.setdefault("DISPLAY", ":0")
if os.path.exists("/home/orangepi/.Xauthority"):
    os.environ.setdefault("XAUTHORITY", "/home/orangepi/.Xauthority")

SRC_DIR = os.path.join(BASE_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)


def main() -> int:
    os.chdir(BASE_DIR)
    hostname = socket.gethostname()
    print("==================================================")
    print(f"  GIGI SCREEN-ONLY TEST  (Host: {hostname})")
    print(f"  Python : {sys.executable}")
    print(f"  DISPLAY: {os.environ.get('DISPLAY')}")
    print("  Motors : SKIPPED (screen-only mode)")
    print("==================================================")

    try:
        from gigi.expression.face_display import Face
    except Exception as exc:
        print(f"[ERROR] Failed to import Gigi Face display: {exc}")
        return 1

    print("[1/3] Initializing Gigi Face window on screen...")
    face = Face()

    steps = [
        ("smile", "GIGI IS WORKING! (1/5: SMILE)"),
        ("blink", f"HOST: {hostname} (2/5: BLINK)"),
        ("look_left", "SCREEN OK - NO MOTORS (3/5: LOOK LEFT)"),
        ("look_right", "SCREEN OK - NO MOTORS (4/5: LOOK RIGHT)"),
        ("talk", "ALL GOOD! TEST COMPLETE (5/5: TALK)"),
    ]

    try:
        print("[2/3] Running face animations on the robot screen...")
        for idx, (seq_name, banner) in enumerate(steps, start=1):
            print(f"  -> Step {idx}/{len(steps)}: {seq_name} | Banner: '{banner}'")
            face.overlay_text = banner
            face.feedback_state = "listening" if idx % 2 == 1 else None
            face.run_sequence(seq_name)
            time.sleep(0.6)

        face.feedback_state = None
        face.overlay_text = f"{hostname}: SCREEN TEST PASSED!"
        face.run_sequence("smile")
        time.sleep(1.5)
    except KeyboardInterrupt:
        print("\n[INFO] Interrupted by user.")
        return 130
    finally:
        print("[3/3] Closing test window...")
        face.stop_face()

    print("[PASS] Gigi screen test finished successfully!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
