"""
Developer utility: copy this checkout to an Orange Pi 5 Pro over SSH/SCP and restart its daemon.

    python tools/sync_to_robot.py                 # robot at $ROBOT_IP (default 10.0.0.223)
    python tools/sync_to_robot.py 192.168.1.42    # robot at this address

Find the robot's address on its screen or your router, or try its hostname
(gigi-<number>, shown as its Bluetooth name) with ".local" on networks that allow it.
ROBOT_USER, ROBOT_PASSWORD, and REMOTE_BASE can also be set in the environment.
"""

import os
import subprocess
import sys
import time
from pathlib import Path

ROBOT_IP = sys.argv[1] if len(sys.argv) > 1 else os.getenv("ROBOT_IP", "10.0.0.223")
ROBOT_USER = os.getenv("ROBOT_USER", "orangepi")
ROBOT_PASSWORD = os.getenv("ROBOT_PASSWORD", "orangepi")
REMOTE_BASE = os.getenv("REMOTE_BASE", f"/home/{ROBOT_USER}/Code/gigi")
LOCAL_ROOT = Path(__file__).resolve().parent.parent


def run_remote(cmd: str):
    # Try native OpenSSH first
    full_cmd = f'ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new {ROBOT_USER}@{ROBOT_IP} "{cmd}"'
    res = subprocess.run(full_cmd, shell=True, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if res.returncode != 0:
        # Fallback to plink if SSH key not configured
        full_cmd = f'plink -batch -pw {ROBOT_PASSWORD} {ROBOT_USER}@{ROBOT_IP} "{cmd}"'
        res = subprocess.run(full_cmd, shell=True, capture_output=True, text=True, encoding="utf-8", errors="replace")
    return res.returncode, res.stdout, res.stderr


def copy_file(local_path: Path, remote_path: str):
    cmd = f'scp -o BatchMode=yes -o StrictHostKeyChecking=accept-new "{local_path}" {ROBOT_USER}@{ROBOT_IP}:{remote_path}'
    res = subprocess.run(cmd, shell=True, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if res.returncode != 0:
        cmd = f'pscp -batch -pw {ROBOT_PASSWORD} "{local_path}" {ROBOT_USER}@{ROBOT_IP}:{remote_path}'
        res = subprocess.run(cmd, shell=True, capture_output=True, text=True, encoding="utf-8", errors="replace")
    print(f"Copy {local_path.name} -> {remote_path}: {'OK' if res.returncode == 0 else 'FAILED'}")
    return res.returncode == 0


def copy_dir(local_dir: Path, remote_dir: str):
    # Ensure remote parent directory exists
    remote_dir_norm = remote_dir.replace("\\", "/").rstrip("/")
    parent_remote = os.path.dirname(remote_dir_norm)
    run_remote(f"mkdir -p '{parent_remote}'")
    cmd = f'scp -o BatchMode=yes -o StrictHostKeyChecking=accept-new -r "{local_dir}" {ROBOT_USER}@{ROBOT_IP}:"{parent_remote}/"'
    res = subprocess.run(cmd, shell=True, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if res.returncode != 0:
        cmd = f'pscp -batch -pw {ROBOT_PASSWORD} -r "{local_dir}" {ROBOT_USER}@{ROBOT_IP}:"{parent_remote}/"'
        res = subprocess.run(cmd, shell=True, capture_output=True, text=True, encoding="utf-8", errors="replace")
    print(f"Copy dir {local_dir.name} -> {remote_dir}: {'OK' if res.returncode == 0 else 'FAILED'}")
    return res.returncode == 0


def main():
    print(f"[*] Syncing updated modules to physical robot ({ROBOT_IP})...")

    # 1. Sync full Python source tree and setup scripts
    print("[*] Syncing src/ package tree...")
    copy_dir(LOCAL_ROOT / "src", f"{REMOTE_BASE}/src")

    print("[*] Syncing Setup/ directory...")
    copy_dir(LOCAL_ROOT / "Setup", f"{REMOTE_BASE}/Setup")

    print("[*] Syncing docs/ and project configs...")
    if (LOCAL_ROOT / "docs").exists():
        copy_dir(LOCAL_ROOT / "docs", f"{REMOTE_BASE}/docs")
    copy_file(LOCAL_ROOT / "pyproject.toml", f"{REMOTE_BASE}/pyproject.toml")
    copy_file(LOCAL_ROOT / "BUG_LOG.md", f"{REMOTE_BASE}/BUG_LOG.md")
    if (LOCAL_ROOT / "tools").exists():
        copy_dir(LOCAL_ROOT / "tools", f"{REMOTE_BASE}/tools")

    # 2. Sync restored and custom activity plans into Assets
    assets_to_sync = [
        "activity_plan_mars_habitat",
        "activity_plan_waves_energy",
        "activity_plan_ai_ethics",
        "activity_plan_storytelling",
        "custom_interaction_greeter",
        "custom_interaction_guessing_game",
        "mentor",  # LIMA check-in scripts and mentor_config.json
    ]
    for asset in assets_to_sync:
        local_asset_dir = LOCAL_ROOT / "Assets" / asset
        if local_asset_dir.exists():
            remote_asset_dir = f"{REMOTE_BASE}/Assets/{asset}"
            copy_dir(local_asset_dir, remote_asset_dir)

    # 2b. LIMA face frames (sprite slices are regenerated on the robot at first start)
    for frame in sorted((LOCAL_ROOT / "Assets" / "face").glob("lima_face.*.png")):
        copy_file(frame, f"{REMOTE_BASE}/Assets/face/{frame.name}")

    # 2c. LIMA voice: install Piper and the default voice on the robot if missing (needs internet; non-fatal)
    print("[*] Ensuring Piper TTS and the LIMA voice are installed on the robot...")
    # Use the same environment as the daemon (Setup/start_bluetooth_hub.sh): venv/ first, then .venv/.
    code, out, err = run_remote(
        f"(test -x {REMOTE_BASE}/venv/bin/python && echo {REMOTE_BASE}/venv) || "
        f"(test -x {REMOTE_BASE}/.venv/bin/python && echo {REMOTE_BASE}/.venv)")
    venv = out.strip() or f"{REMOTE_BASE}/.venv"
    py = f"{venv}/bin/python"
    print(f"Robot Python: {py}")
    code, out, err = run_remote(
        f"cd {REMOTE_BASE} && ({py} -c 'import piper' 2>/dev/null || {py} -m pip install 'piper-tts>=1.3') && "
        f"(test -f Resources/piper/en_US-sam-medium.onnx || {py} tools/download_voices.py)")
    print(f"Piper voice: {'OK' if code == 0 else 'NOT INSTALLED (robot will use the legacy voice)'} {err.strip()[-200:]}")

    # 2d. Push-to-talk foot pedal support (python-evdev; non-fatal)
    code, out, err = run_remote(f"{py} -c 'import evdev' 2>/dev/null || {py} -m pip install 'evdev>=1.6'")
    print(f"Foot pedal support (evdev): {'OK' if code == 0 else 'NOT INSTALLED (pedal will be ignored)'} {err.strip()[-200:]}")
    import base64
    pedal_check = (
        "import sys; sys.path.insert(0, 'src'); "
        "from gigi.perception.push_to_talk import find_pedal_devices as f; "
        "d = f(); print('PEDAL:', ', '.join(x.path + ' ' + x.name for x in d) or 'none found')"
    )
    b64 = base64.b64encode(pedal_check.encode()).decode()
    # Run as root (like the daemon), since the login user may not be in the "input" group yet.
    code, out, err = run_remote(
        f"cd {REMOTE_BASE} && echo {b64} | base64 -d > /tmp/gigi_pedal_check.py && "
        f"echo {ROBOT_PASSWORD} | sudo -S {py} /tmp/gigi_pedal_check.py")
    for line in out.splitlines():
        if line.startswith("PEDAL:"):
            print(f"Foot pedal on robot: {line[6:].strip()}")

    # 3. Ensure permissions and X11 access for root
    print("[*] Updating X11 authorization and script permissions on robot...")
    run_remote(f"echo {ROBOT_PASSWORD} | sudo -S cp -f /home/orangepi/.Xauthority /root/.Xauthority")
    run_remote(f"chmod +x {REMOTE_BASE}/Setup/*.sh {REMOTE_BASE}/Setup/*.py")

    # 4. Restart gigi-bluetooth.service
    print("[*] Restarting gigi-bluetooth.service on robot...")
    code, out, err = run_remote(f"echo {ROBOT_PASSWORD} | sudo -S systemctl restart gigi-bluetooth.service")
    print(f"Restart service: {'OK' if code == 0 else 'FAILED'} {err.strip()}")

    time.sleep(3)
    code, out, err = run_remote(f"echo {ROBOT_PASSWORD} | sudo -S systemctl is-active gigi-bluetooth.service")
    print(f"Service status: {out.strip()}")

    # 5. Verify daemon scans activities
    print("[*] Verifying daemon activity scan on robot...")
    import base64
    scan_script = (
        "import sys; sys.path.insert(0, 'src'); "
        "from gigi.core.daemon import scan_activity_plans, scan_custom_interactions, scan_files; "
        "p=scan_activity_plans(); i=scan_custom_interactions(); d,_,_=scan_files(); "
        "print('ROBOT READY:', len(d), 'core,', len(p), 'plans,', len(i), 'custom')"
    )
    b64_code = base64.b64encode(scan_script.encode()).decode()
    test_cmd = f"cd {REMOTE_BASE} && echo {b64_code} | base64 -d | {py}"
    code, out, err = run_remote(test_cmd)
    for line in out.splitlines():
        if "ROBOT READY" in line:
            print(f"Robot scan result: {line.strip()}")


if __name__ == "__main__":
    main()
