"""
Install the LIMA voice (Piper) and foot-pedal support (evdev) on a robot.

Code is sent with the professor's Bluetooth updater, not with this script:

    python tools/lima_bt_update.py --name gigi-<number> --once

This script only installs the Python packages and voice model that the updater
cannot: they are downloaded on the robot, so the robot needs internet (Wi-Fi from
the Gigi web app, or Ethernet shared from a laptop). Run it once per robot, and
again only if the voice or pedal reports NOT INSTALLED:

    python tools/sync_to_robot.py 192.168.1.42    # the robot's address (or set ROBOT_IP)
    python tools/sync_to_robot.py gigi-bt         # an ~/.ssh/config host

It copies no files and never restarts gigi-bluetooth.service, so it cannot cut the
robot's Bluetooth. Each activity starts as a new process, so the next check-in
picks up the voice and pedal without a restart.

Login uses an SSH key without a passphrase; for a plain address PuTTY's plink with
ROBOT_PASSWORD is tried as a fallback. ROBOT_USER, ROBOT_PASSWORD, and REMOTE_BASE
can be set in the environment.
"""

import base64
import os
import shutil
import subprocess
import sys

ROBOT_IP = sys.argv[1] if len(sys.argv) > 1 else os.getenv("ROBOT_IP", "10.0.0.223")
ROBOT_USER = os.getenv("ROBOT_USER", "orangepi")
ROBOT_PASSWORD = os.getenv("ROBOT_PASSWORD", "orangepi")
REMOTE_BASE = os.getenv("REMOTE_BASE", f"/home/{ROBOT_USER}/Code/gigi")

SSH_OPTS = "-o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=30"
TIMEOUT = 1800  # seconds; pip installs on the Orange Pi can be slow
# PuTTY does not read ~/.ssh/config, so it can only stand in for a plain address.
PUTTY_OK = shutil.which("plink") is not None and all(c.isdigit() or c == "." for c in ROBOT_IP)


def _run(cmd):
    try:
        res = subprocess.run(cmd, shell=True, capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=TIMEOUT)
        return res.returncode, res.stdout, res.stderr
    except subprocess.TimeoutExpired:
        return 124, "", f"timed out after {TIMEOUT}s"


def run_remote(cmd: str):
    """Run a shell command on the robot."""
    code, out, err = _run(f'ssh {SSH_OPTS} {ROBOT_USER}@{ROBOT_IP} "{cmd}"')
    if code == 255 and PUTTY_OK:
        code2, out2, err2 = _run(f'plink -batch -pw {ROBOT_PASSWORD} {ROBOT_USER}@{ROBOT_IP} "{cmd}"')
        if code2 == 0:
            return code2, out2, err2
    return code, out, err


def _tail(err: str) -> str:
    return f"  ({err.strip()[-200:]})" if err.strip() else ""


def main():
    print(f"[*] Installing the LIMA voice and pedal support on {ROBOT_IP} (no files copied, no restarts)")
    code, _, err = run_remote("echo connected")
    if code != 0:
        print(f"[!] Cannot log in to the robot: {err.strip()}")
        print("    This needs an SSH key without a passphrase; test it with:")
        print(f"    ssh -o BatchMode=yes {ROBOT_USER}@{ROBOT_IP} \"echo ok\"")
        sys.exit(1)

    # The same environment as the daemon (Setup/start_bluetooth_hub.sh): venv/ first, then .venv/
    _, out, _ = run_remote(
        f"(test -x {REMOTE_BASE}/venv/bin/python && echo {REMOTE_BASE}/venv) || "
        f"(test -x {REMOTE_BASE}/.venv/bin/python && echo {REMOTE_BASE}/.venv)")
    py = f"{(out.strip() or f'{REMOTE_BASE}/.venv')}/bin/python"
    print(f"Robot Python: {py}")

    code, _, _ = run_remote(f"{py} -c 'import urllib.request as u; u.urlopen(\\\"https://pypi.org\\\", timeout=8)'")
    online = code == 0
    if not online:
        print("[!] The robot has no internet, so nothing can be installed. Connect it to Wi-Fi from the")
        print("    Gigi web app (or share your laptop's internet over Ethernet) and run this again.")

    # Piper voice (falls back to the legacy voice when missing)
    code, _, err = run_remote(
        f"cd {REMOTE_BASE} && {py} -c 'import piper' 2>/dev/null && test -f Resources/piper/en_US-amy-medium.onnx")
    if code != 0 and online:
        print("[*] Installing Piper and the en_US-amy-medium voice...")
        code, _, err = run_remote(
            f"cd {REMOTE_BASE} && ({py} -c 'import piper' 2>/dev/null || {py} -m pip install 'piper-tts>=1.3') && "
            f"(test -f Resources/piper/en_US-amy-medium.onnx || {py} tools/download_voices.py)")
    print(f"Piper voice: {'OK' if code == 0 else 'NOT INSTALLED (robot uses the legacy voice)'}"
          + (_tail(err) if code != 0 and online else ""))

    # Foot pedal library (the pedal is ignored when missing)
    code, _, err = run_remote(f"{py} -c 'import evdev'")
    if code != 0 and online:
        print("[*] Installing evdev...")
        code, _, err = run_remote(f"{py} -m pip install 'evdev>=1.6'")
    print(f"Foot pedal support (evdev): {'OK' if code == 0 else 'NOT INSTALLED (pedal is ignored)'}"
          + (_tail(err) if code != 0 and online else ""))

    # Is the pedal plugged in? Runs as root, like the daemon.
    pedal_check = (
        "import sys; sys.path.insert(0, 'src'); "
        "from gigi.perception.push_to_talk import find_pedal_devices as f; "
        "d = f(); print('PEDAL:', ', '.join(x.path + ' ' + x.name for x in d) or 'none found')"
    )
    b64 = base64.b64encode(pedal_check.encode()).decode()
    _, out, _ = run_remote(
        f"cd {REMOTE_BASE} && echo {b64} | base64 -d > /tmp/gigi_pedal_check.py && "
        f"echo {ROBOT_PASSWORD} | sudo -S {py} /tmp/gigi_pedal_check.py")
    pedal = [line[6:].strip() for line in out.splitlines() if line.startswith("PEDAL:")]
    print(f"Foot pedal on robot: {pedal[0] if pedal else 'could not check'}")


if __name__ == "__main__":
    main()
