#!/usr/bin/env python3
"""Bluetooth Fleet Auto-Scanner, Inspector, and Delta Updater for Gigi Robots.

Continuously scans for nearby and paired ``gigi-*`` Bluetooth devices, connects
to each robot over Bluetooth RFCOMM, inspects the exact SHA-256 hashes and
system/boot configurations already present on the robot's eMMC, and pushes a
verified delta update of all modified or missing files so every robot matches
the latest golden-image state.

Usage examples:
    # Scan and update up to 8 Gigis as they are powered on in class:
    python tools/bt_fleet_updater.py --target-count 8

    # Update a single specific Gigi by name or MAC:
    python tools/bt_fleet_updater.py --name gigi-847 --once

    # Check what is on each reachable Gigi without modifying anything:
    python tools/bt_fleet_updater.py --check-only --once

    # Re-verify and force-check even Gigis recorded as updated in state file:
    python tools/bt_fleet_updater.py --target-count 8 --recheck

    # Run hardware-independent end-to-end self-test:
    python tools/bt_fleet_updater.py --self-test
"""

from __future__ import annotations

import argparse
import base64
import ctypes
import datetime
import hashlib
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence

REPO_ROOT = Path(__file__).resolve().parent.parent
STATE_FILE = REPO_ROOT / "scratch" / "bt_fleet_update_state.json"
LOG_FILE = REPO_ROOT / "scratch" / "bt_fleet_updater.log"

REMOTE_REPO_ROOT = "/home/orangepi/Code/gigi"
ROBOT_USER = "orangepi"
ROBOT_PASSWORD = os.environ.get("ROBOT_PASSWORD", "orangepi")
BT_PIN_CODE = os.environ.get("GIGI_BT_PIN", "198420")

# Exact system files synchronized in tools/patch_golden_image.py
BLUETOOTH_SERVICE_PATH = "/etc/systemd/system/gigi-bluetooth.service"
BLUETOOTH_SERVICE_CONTENT = (
    b"[Unit]\n"
    b"Description=Gigi Robotics Bluetooth Hub\n"
    b"After=orangepi-hardware-optimize.service bluetooth.service "
    b"systemd-suspend.service\n"
    b"Wants=bluetooth.service\n"
    b"\n"
    b"[Service]\n"
    b"Type=oneshot\n"
    b"ExecStart=/home/orangepi/Code/gigi/Setup/start_bluetooth_hub.sh\n"
    b"RemainAfterExit=yes\n"
    b"User=root\n"
    b"WorkingDirectory=/home/orangepi/Code/gigi/Setup\n"
    b"\n"
    b"[Install]\n"
    b"WantedBy=multi-user.target\n"
)

E2FSCK_CONFIG_PATH = "/etc/e2fsck.conf"
E2FSCK_CONFIG_CONTENT = b"[options]\n\tbroken_system_clock = 1\n"

VENV_ACTIVATE_PATH = "/home/orangepi/Code/gigi/.venv/bin/activate"
VENV_ACTIVATE_CONTENT = (
    b"# Source this file: source .venv/bin/activate\n"
    b'export VIRTUAL_ENV="/home/orangepi/Code/gigi/.venv"\n'
    b'export PATH="$VIRTUAL_ENV/bin:$PATH"\n'
    b'export PS1="(.venv) ${PS1:-}"\n'
)

LEGACY_DISPLAY_OVERRIDES = (
    "/home/orangepi/.config/autostart/display-setup.desktop",
    "/home/orangepi/set_monitor_config.sh",
    "/home/orangepi/.config/xfce4/xfconf/xfce-perchannel-xml/displays.xml",
    "/home/orangepi/.config/monitors.xml",
)

TEXT_SUFFIXES = {
    ".py",
    ".sh",
    ".md",
    ".json",
    ".toml",
    ".txt",
    ".service",
    ".conf",
    ".yaml",
    ".yml",
}


@dataclass(frozen=True)
class ManagedFile:
    """A single file tracked by the fleet updater."""

    key: str
    remote_path: str
    content: bytes
    sha256: str
    mode: int
    owner_root: bool


@dataclass(frozen=True)
class DiscoveredGigi:
    """A discovered Bluetooth Gigi robot."""

    name: str
    mac: str
    connected: bool = False
    remembered: bool = False
    authenticated: bool = False


def log_msg(message: str) -> None:
    """Print a timestamped status line and append it to the updater log."""
    stamp = datetime.datetime.now().strftime("%H:%M:%S")
    line = f"[{stamp}] {message}"
    print(line, flush=True)
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def normalize_content(path: Path, raw: bytes) -> bytes:
    """Normalize text files to LF line endings so Windows CRLF never pollutes Linux."""
    if (
        path.suffix.lower() in TEXT_SUFFIXES
        or path.name in ("orangepi-hardware-optimization", "activate")
    ):
        return raw.replace(b"\r\n", b"\n")
    return raw


def build_local_master_manifest(repo_root: Path = REPO_ROOT) -> tuple[dict[str, ManagedFile], str]:
    """Scan local repository and build the authoritative file manifest + overall digest."""
    managed: dict[str, ManagedFile] = {}

    def add_entry(
        key: str,
        remote_path: str,
        content: bytes,
        mode: int = 0o644,
        owner_root: bool = False,
    ) -> None:
        digest = hashlib.sha256(content).hexdigest()
        managed[remote_path] = ManagedFile(
            key=key,
            remote_path=remote_path,
            content=content,
            sha256=digest,
            mode=mode,
            owner_root=owner_root,
        )

    def add_repo_file(rel_posix: str, mode: int | None = None) -> None:
        local_path = repo_root / Path(rel_posix)
        if not local_path.is_file():
            return
        content = normalize_content(local_path, local_path.read_bytes())
        if mode is None:
            if (
                local_path.suffix.lower() == ".sh"
                or rel_posix in (
                    "Setup/bt_agent.py",
                    "Setup/orangepi-hardware-optimization",
                    "tools/bt_ssh.py",
                    "test_screen.py",
                )
            ):
                mode = 0o755
            else:
                mode = 0o644
        remote_path = f"{REMOTE_REPO_ROOT}/{rel_posix}"
        add_entry(rel_posix, remote_path, content, mode=mode, owner_root=False)

    # 1. All Python modules under src/gigi/
    for py_path in sorted((repo_root / "src" / "gigi").rglob("*.py")):
        if "__pycache__" in py_path.parts:
            continue
        rel_posix = py_path.relative_to(repo_root).as_posix()
        add_repo_file(rel_posix, mode=0o644)

    # 2. All Setup scripts
    setup_dir = repo_root / "Setup"
    if setup_dir.is_dir():
        for item in sorted(setup_dir.iterdir()):
            if item.is_file() and not item.name.startswith("."):
                rel_posix = item.relative_to(repo_root).as_posix()
                is_exec = item.suffix.lower() in (".sh", ".py") or item.name == "orangepi-hardware-optimization"
                add_repo_file(rel_posix, mode=0o755 if is_exec else 0o644)

    # 3. Root / tool files from patch_golden_image.py & sync_to_robot.py
    for rel_posix, fmode in (
        ("tools/bt_ssh.py", 0o755),
        ("test_screen.py", 0o755),
        ("motorData_calibrated.example.json", 0o644),
        ("pyproject.toml", 0o644),
        ("BUG_LOG.md", 0o644),
    ):
        add_repo_file(rel_posix, mode=fmode)

    # 4. Face slice assets & restored activity plan / custom interaction JSONs
    fuzzy_dir = repo_root / "Assets" / "face" / "fuzzy"
    if fuzzy_dir.is_dir():
        for png_path in sorted(fuzzy_dir.rglob("*.png")):
            rel_posix = png_path.relative_to(repo_root).as_posix()
            add_repo_file(rel_posix, mode=0o644)
    # LIMA face frames (all moods) and the listening badge; the robot slices them at startup.
    face_dir = repo_root / "Assets" / "face"
    for png_path in sorted(face_dir.glob("lima_face.*.png")) + [face_dir / "listening_ear.png"]:
        if png_path.is_file():
            add_repo_file(png_path.relative_to(repo_root).as_posix(), mode=0o644)

    assets_dir = repo_root / "Assets"
    if assets_dir.is_dir():
        for prefix in ("activity_plan_", "custom_interaction_"):
            for plan_dir in sorted(assets_dir.glob(f"{prefix}*")):
                if plan_dir.is_dir():
                    for fpath in sorted(plan_dir.rglob("*")):
                        if fpath.is_file() and not fpath.name.startswith("."):
                            rel_posix = fpath.relative_to(repo_root).as_posix()
                            add_repo_file(rel_posix, mode=0o644)

    # 5. System & virtualenv files
    hw_opt_local = repo_root / "Setup" / "orangepi-hardware-optimization"
    if hw_opt_local.is_file():
        hw_opt_bytes = normalize_content(hw_opt_local, hw_opt_local.read_bytes())
        add_entry(
            "sys/orangepi-hardware-optimization",
            "/usr/lib/orangepi/orangepi-hardware-optimization",
            hw_opt_bytes,
            mode=0o755,
            owner_root=True,
        )

    add_entry(
        "sys/gigi-bluetooth.service",
        BLUETOOTH_SERVICE_PATH,
        BLUETOOTH_SERVICE_CONTENT,
        mode=0o644,
        owner_root=True,
    )
    add_entry(
        "sys/e2fsck.conf",
        E2FSCK_CONFIG_PATH,
        E2FSCK_CONFIG_CONTENT,
        mode=0o644,
        owner_root=True,
    )
    add_entry(
        "sys/venv_activate",
        VENV_ACTIVATE_PATH,
        VENV_ACTIVATE_CONTENT,
        mode=0o755,
        owner_root=False,
    )

    overall_hasher = hashlib.sha256()
    for rpath in sorted(managed.keys()):
        item = managed[rpath]
        overall_hasher.update(f"{rpath}:{item.sha256}:{item.mode:o}\n".encode("utf-8"))
    return managed, overall_hasher.hexdigest()[:16]


# ---------------------------------------------------------------------------
# Remote Python Scripts (Executed on the Robot)
# ---------------------------------------------------------------------------

REMOTE_PROBE_SCRIPT = r"""
import glob
import hashlib
import json
import os
import socket
import stat
import sys

req = json.loads(sys.stdin.read())
paths = req.get("paths", [])

file_info = {}
for p in paths:
    try:
        st = os.lstat(p)
        if stat.S_ISREG(st.st_mode):
            h = hashlib.sha256()
            with open(p, "rb") as f:
                while True:
                    chunk = f.read(65536)
                    if not chunk:
                        break
                    h.update(chunk)
            file_info[p] = {
                "sha256": h.hexdigest(),
                "mode": stat.S_IMODE(st.st_mode),
                "size": st.st_size,
                "uid": st.st_uid,
            }
    except OSError:
        pass

# Check /boot/orangepiEnv.txt
env_path = "/boot/orangepiEnv.txt"
orangepi_env_ok = False
orangepi_env_text = ""
if os.path.isfile(env_path):
    try:
        with open(env_path, "rb") as f:
            raw_env = f.read()
        orangepi_env_text = raw_env.decode("utf-8", errors="replace")
        has_overlays = b"overlays=i2c1-m4 i2c5-m3" in raw_env
        has_hardcoded_hdmi = b"video=HDMI-A-1:" in raw_env
        orangepi_env_ok = bool(has_overlays and not has_hardcoded_hdmi)
    except OSError:
        pass

# Check rk3588s-orangepi-5-pro.dtb for i2c@fea90000 (i2c1-m4) enablement
dtb_candidates = sorted(set(
    glob.glob("/boot/dtb*/rockchip/rk3588s-orangepi-5-pro.dtb")
    + (["/boot/dtb/rockchip/rk3588s-orangepi-5-pro.dtb"]
       if os.path.isfile("/boot/dtb/rockchip/rk3588s-orangepi-5-pro.dtb") else [])
))
target_node = b"\x00\x00\x00\x01i2c@fea90000\x00\x00\x00\x00"
new_pinctrl = b"\x00\x00\x00\x03\x00\x00\x00\x04\x00\x00\x0b\xff\x00\x00\x03\x33"
new_status = b"\x00\x00\x00\x03\x00\x00\x00\x05\x00\x00\x07\x73okay\x00\x00\x00\x00\x00\x00\x00\x04"

dtb_status = {}
dtb_all_ok = bool(dtb_candidates)
for dpath in dtb_candidates:
    try:
        real_dpath = os.path.realpath(dpath)
        with open(real_dpath, "rb") as f:
            dbytes = f.read()
        npos = dbytes.find(target_node)
        if npos >= 0:
            win = dbytes[npos : npos + 360]
            ok = (new_pinctrl in win) and (new_status in win)
        else:
            ok = False
        dtb_status[real_dpath] = ok
        if not ok:
            dtb_all_ok = False
    except OSError:
        dtb_status[dpath] = False
        dtb_all_ok = False

i2c_devs = sorted(glob.glob("/dev/i2c-*"))

# Check calibration status without modifying anything
calib_path = "/home/orangepi/Code/gigi/motorData_calibrated.json"
calib_info = {"exists": os.path.isfile(calib_path), "calibrated": False, "joints": {}}
if calib_info["exists"]:
    try:
        with open(calib_path, "r", encoding="utf-8") as f:
            cdata = json.load(f)
        if isinstance(cdata, dict):
            req_joints = ("neck", "torso", "left_shoulder", "right_shoulder")
            calib_info["calibrated"] = bool(cdata.get("system_calibrated", False)) or all(
                isinstance(cdata.get(j), dict)
                and bool(cdata[j].get("calibrated"))
                and (cdata[j].get("min") != 290 or cdata[j].get("max") != 310)
                for j in req_joints
            )
            for j in ("neck", "torso", "left_shoulder", "right_shoulder", "left_elbow", "right_elbow"):
                if isinstance(cdata.get(j), dict):
                    calib_info["joints"][j] = {
                        "channel": cdata[j].get("channel"),
                        "min": cdata[j].get("min"),
                        "center": cdata[j].get("center"),
                        "max": cdata[j].get("max"),
                        "calibrated": cdata[j].get("calibrated"),
                    }
    except Exception as e:
        calib_info["error"] = str(e)

legacy_present = [p for p in req.get("legacy_paths", []) if os.path.exists(p)]

out = {
    "status": "probe_ok",
    "posix": (os.name == "posix"),
    "hostname": socket.gethostname(),
    "files": file_info,
    "boot": {
        "orangepi_env_ok": orangepi_env_ok,
        "dtb_all_ok": dtb_all_ok,
        "dtb_files": dtb_status,
        "i2c_devices": i2c_devs,
        "i2c1_active": "/dev/i2c-1" in i2c_devs,
        "i2c5_active": "/dev/i2c-5" in i2c_devs,
    },
    "calibration": calib_info,
    "legacy_present": legacy_present,
}
print("__GIGI_PROBE_JSON_START__")
print(json.dumps(out))
print("__GIGI_PROBE_JSON_END__")
"""


REMOTE_INSTALLER_OUTER_SCRIPT = r"""
import os
import subprocess
import sys

payload = sys.stdin.buffer.read()
magic = b"\n__GIGI_TAR_PAYLOAD__\n"
idx = payload.find(magic)
if idx < 0:
    print("ERROR: Missing payload separator", file=sys.stderr)
    sys.exit(2)

inner_py = payload[:idx]
tar_bytes = payload[idx + len(magic):]

runner_path = "/tmp/_gigi_bt_root_installer.py"
bundle_path = "/tmp/_gigi_bt_delta_bundle.tar.xz"

with open(runner_path, "wb") as f:
    f.write(inner_py)
with open(bundle_path, "wb") as f:
    f.write(tar_bytes)

password = os.environ.get("ROBOT_PASSWORD", "orangepi") + "\n"
proc = subprocess.run(
    ["sudo", "-S", "-p", "", "/usr/bin/python3", runner_path, bundle_path],
    input=password.encode("utf-8"),
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE,
)
try:
    os.unlink(runner_path)
except OSError:
    pass
try:
    os.unlink(bundle_path)
except OSError:
    pass

sys.stdout.buffer.write(proc.stdout)
sys.stderr.buffer.write(proc.stderr)
sys.exit(proc.returncode)
"""


REMOTE_INSTALLER_ROOT_SCRIPT = r"""
import glob
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile

bundle_path = sys.argv[1]

with tarfile.open(bundle_path, mode="r:xz") as tf:
    manifest_member = tf.extractfile("__manifest__.json")
    if manifest_member is None:
        raise RuntimeError("Missing __manifest__.json in bundle")
    manifest = json.loads(manifest_member.read().decode("utf-8"))

    entries = manifest.get("files", [])
    for entry in entries:
        key = entry["key"]
        rpath = entry["remote_path"]
        mode = int(entry["mode"])
        owner_root = bool(entry["owner_root"])
        expected_sha = entry["sha256"]

        member = tf.extractfile(key)
        if member is None:
            raise RuntimeError(f"Missing {key} in tar archive")
        data = member.read()
        if hashlib.sha256(data).hexdigest() != expected_sha:
            raise RuntimeError(f"Archive SHA-256 mismatch for {rpath}")

        parent = os.path.dirname(rpath)
        os.makedirs(parent, exist_ok=True)
        if hasattr(os, "chown") and not owner_root and parent.startswith("/home/orangepi"):
            # Ensure parent directories under /home/orangepi belong to orangepi:orangepi
            cur = parent
            while cur.startswith("/home/orangepi") and cur != "/home":
                try:
                    os.chown(cur, 1000, 1000)
                except OSError:
                    pass
                cur = os.path.dirname(cur)

        fd, tmp_path = tempfile.mkstemp(prefix=".gigi_upd_", dir=parent)
        try:
            with os.fdopen(fd, "wb") as out_f:
                if hasattr(os, "fchmod"):
                    try:
                        os.fchmod(out_f.fileno(), mode)
                    except OSError:
                        pass
                out_f.write(data)
                out_f.flush()
                os.fsync(out_f.fileno())
            if hasattr(os, "chown"):
                uid = 0 if owner_root else 1000
                gid = 0 if owner_root else 1000
                try:
                    os.chown(tmp_path, uid, gid)
                except OSError:
                    pass
            os.replace(tmp_path, rpath)
        finally:
            if os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

# 2. Patch /boot/orangepiEnv.txt if needed
boot_changed = False
env_path = "/boot/orangepiEnv.txt"
if os.path.isfile(env_path):
    with open(env_path, "rb") as f:
        orig_env = f.read()
    updated_env = re.sub(
        rb"^extraargs=.*video=HDMI-A-1:[^\r\n]*$",
        b"extraargs=cma=128M",
        orig_env,
        flags=re.MULTILINE,
    )
    if re.search(rb"^overlays=[^\r\n]*$", updated_env, flags=re.MULTILINE):
        updated_env = re.sub(
            rb"^overlays=[^\r\n]*$",
            b"overlays=i2c1-m4 i2c5-m3",
            updated_env,
            flags=re.MULTILINE,
        )
    else:
        if not updated_env.endswith(b"\n"):
            updated_env += b"\n"
        updated_env += b"overlays=i2c1-m4 i2c5-m3\n"

    if updated_env != orig_env:
        with open(env_path, "wb") as f:
            f.write(updated_env)
            f.flush()
            os.fsync(f.fileno())
        boot_changed = True

# 3. Patch rk3588s-orangepi-5-pro.dtb for i2c@fea90000 (i2c1-m4)
# Both replacements are strictly length-preserving (16B -> 16B and 24B -> 24B using
# a trailing 4-byte FDT_NOP tag 0x00000004), so FDT totalsize and offsets are unchanged.
target_node = b"\x00\x00\x00\x01i2c@fea90000\x00\x00\x00\x00"
old_pinctrl = b"\x00\x00\x00\x03\x00\x00\x00\x04\x00\x00\x0b\xff\x00\x00\x01\x4a"
new_pinctrl = b"\x00\x00\x00\x03\x00\x00\x00\x04\x00\x00\x0b\xff\x00\x00\x03\x33"
old_status = b"\x00\x00\x00\x03\x00\x00\x00\x09\x00\x00\x07\x73disabled\x00\x00\x00\x00"
new_status = b"\x00\x00\x00\x03\x00\x00\x00\x05\x00\x00\x07\x73okay\x00\x00\x00\x00\x00\x00\x00\x04"
assert len(old_pinctrl) == len(new_pinctrl) == 16
assert len(old_status) == len(new_status) == 24

dtb_candidates = sorted(set(
    glob.glob("/boot/dtb*/rockchip/rk3588s-orangepi-5-pro.dtb")
    + (["/boot/dtb/rockchip/rk3588s-orangepi-5-pro.dtb"]
       if os.path.isfile("/boot/dtb/rockchip/rk3588s-orangepi-5-pro.dtb") else [])
))
dtb_patched_files = []
for dpath in dtb_candidates:
    real_dpath = os.path.realpath(dpath)
    if not os.path.isfile(real_dpath):
        continue
    with open(real_dpath, "rb") as f:
        dbytes = f.read()
    npos = dbytes.find(target_node)
    if npos >= 0:
        win = bytearray(dbytes[npos : npos + 360])
        changed_this = False
        if old_pinctrl in win:
            win = win.replace(old_pinctrl, new_pinctrl, 1)
            changed_this = True
        if old_status in win:
            win = win.replace(old_status, new_status, 1)
            changed_this = True
        if changed_this:
            patched = bytearray(dbytes)
            patched[npos : npos + 360] = win
            with open(real_dpath, "wb") as f:
                f.write(bytes(patched))
                f.flush()
                os.fsync(f.fileno())
            dtb_patched_files.append(real_dpath)
            boot_changed = True

# 4. Remove legacy hardcoded display overrides (never touch motorData_calibrated.json!)
for leg in manifest.get("legacy_paths", []):
    if os.path.exists(leg):
        try:
            os.unlink(leg)
        except OSError:
            pass

# Copy Xauthority to root if present
if os.path.isfile("/home/orangepi/.Xauthority"):
    try:
        shutil.copy2("/home/orangepi/.Xauthority", "/root/.Xauthority")
    except OSError:
        pass

if hasattr(os, "sync"):
    os.sync()

# 5. Readback SHA-256 verification of all updated files on disk
verified_count = 0
failed_files = []
for entry in manifest.get("files", []):
    rpath = entry["remote_path"]
    expected_sha = entry["sha256"]
    try:
        h = hashlib.sha256()
        with open(rpath, "rb") as f:
            while True:
                chunk = f.read(65536)
                if not chunk:
                    break
                h.update(chunk)
        if h.hexdigest() == expected_sha:
            verified_count += 1
        else:
            failed_files.append(rpath)
    except OSError as e:
        failed_files.append(f"{rpath} ({e})")

# Reload systemd units
if not manifest.get("skip_restart", False):
    subprocess.run(["systemctl", "daemon-reload"], check=False)

i2c1_present = os.path.exists("/dev/i2c-1")
needs_reboot = bool(boot_changed or not i2c1_present)
action_taken = "none"

if not failed_files and not manifest.get("skip_restart", False):
    if needs_reboot:
        action_taken = "reboot"
        subprocess.Popen(
            ["/bin/bash", "-c", "sleep 1.5 && sync && reboot"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    else:
        action_taken = "restart_service"
        subprocess.Popen(
            ["/bin/bash", "-c", "sleep 1.5 && systemctl restart gigi-bluetooth.service"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )

result = {
    "status": "install_ok" if not failed_files else "install_failed",
    "verified_files": verified_count,
    "total_files": len(manifest.get("files", [])),
    "failed_files": failed_files,
    "boot_changed": boot_changed,
    "dtb_patched_files": dtb_patched_files,
    "action_taken": action_taken,
}
print("__GIGI_INSTALL_JSON_START__")
print(json.dumps(result))
print("__GIGI_INSTALL_JSON_END__")
"""


# ---------------------------------------------------------------------------
# Windows Bluetooth Discovery, Auto-Pairing & RFCOMM Transport
# ---------------------------------------------------------------------------

def discover_windows_gigi_devices(
    issue_inquiry: bool = True, timeout_multiplier: int = 3
) -> list[DiscoveredGigi]:
    """Enumerate nearby and remembered gigi-* Bluetooth devices on Windows."""
    if sys.platform != "win32":
        return []

    from ctypes import wintypes

    class SystemTime(ctypes.Structure):
        _fields_ = [
            ("year", wintypes.WORD),
            ("month", wintypes.WORD),
            ("day_of_week", wintypes.WORD),
            ("day", wintypes.WORD),
            ("hour", wintypes.WORD),
            ("minute", wintypes.WORD),
            ("second", wintypes.WORD),
            ("milliseconds", wintypes.WORD),
        ]

    class DeviceInfo(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("address", ctypes.c_ulonglong),
            ("device_class", wintypes.ULONG),
            ("connected", wintypes.BOOL),
            ("remembered", wintypes.BOOL),
            ("authenticated", wintypes.BOOL),
            ("last_seen", SystemTime),
            ("last_used", SystemTime),
            ("name", wintypes.WCHAR * 248),
        ]

    class SearchParams(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("return_authenticated", wintypes.BOOL),
            ("return_remembered", wintypes.BOOL),
            ("return_unknown", wintypes.BOOL),
            ("return_connected", wintypes.BOOL),
            ("issue_inquiry", wintypes.BOOL),
            ("timeout_multiplier", ctypes.c_ubyte),
            ("radio", wintypes.HANDLE),
        ]

    try:
        library: Any = ctypes.WinDLL("bthprops.cpl", use_last_error=True)
    except OSError:
        return []

    first = library.BluetoothFindFirstDevice
    first.argtypes = [ctypes.POINTER(SearchParams), ctypes.POINTER(DeviceInfo)]
    first.restype = wintypes.HANDLE
    next_dev = library.BluetoothFindNextDevice
    next_dev.argtypes = [wintypes.HANDLE, ctypes.POINTER(DeviceInfo)]
    next_dev.restype = wintypes.BOOL
    close_find = library.BluetoothFindDeviceClose
    close_find.argtypes = [wintypes.HANDLE]
    close_find.restype = wintypes.BOOL

    params = SearchParams()
    params.dwSize = ctypes.sizeof(SearchParams)
    params.return_authenticated = True
    params.return_remembered = True
    params.return_unknown = True
    params.return_connected = True
    params.issue_inquiry = bool(issue_inquiry)
    params.timeout_multiplier = max(1, min(10, int(timeout_multiplier)))
    params.radio = None

    info = DeviceInfo()
    info.dwSize = ctypes.sizeof(DeviceInfo)
    handle = first(ctypes.byref(params), ctypes.byref(info))
    if not handle and params.issue_inquiry and ctypes.get_last_error() == 1238:
        params.issue_inquiry = False
        info = DeviceInfo()
        info.dwSize = ctypes.sizeof(DeviceInfo)
        handle = first(ctypes.byref(params), ctypes.byref(info))
    if not handle:
        return []

    found: dict[str, DiscoveredGigi] = {}
    try:
        while True:
            address = int(info.address) & 0xFFFFFFFFFFFF
            mac = ":".join(
                f"{(address >> shift) & 0xFF:02X}" for shift in range(40, -1, -8)
            )
            name = str(info.name).strip()
            if name.lower().startswith("gigi"):
                found[mac] = DiscoveredGigi(
                    name=name,
                    mac=mac,
                    connected=bool(info.connected),
                    remembered=bool(info.remembered),
                    authenticated=bool(info.authenticated),
                )
            info.dwSize = ctypes.sizeof(DeviceInfo)
            if not next_dev(handle, ctypes.byref(info)):
                break
    finally:
        close_find(handle)

    return sorted(found.values(), key=lambda d: d.name.lower())


class WindowsAutoPairAgent:
    """Registers a Win32 Bluetooth authentication callback to auto-confirm pairing."""

    def __init__(self, pin: str = BT_PIN_CODE) -> None:
        self._pin = pin
        self._reg_handle: Any = None
        self._callback_ref: Any = None
        self._lib: Any = None

    def start(self) -> None:
        if sys.platform != "win32" or self._reg_handle is not None:
            return
        try:
            from ctypes import wintypes

            class SystemTime(ctypes.Structure):
                _fields_ = [
                    ("year", wintypes.WORD),
                    ("month", wintypes.WORD),
                    ("day_of_week", wintypes.WORD),
                    ("day", wintypes.WORD),
                    ("hour", wintypes.WORD),
                    ("minute", wintypes.WORD),
                    ("second", wintypes.WORD),
                    ("milliseconds", wintypes.WORD),
                ]

            class DeviceInfo(ctypes.Structure):
                _fields_ = [
                    ("dwSize", wintypes.DWORD),
                    ("address", ctypes.c_ulonglong),
                    ("device_class", wintypes.ULONG),
                    ("connected", wintypes.BOOL),
                    ("remembered", wintypes.BOOL),
                    ("authenticated", wintypes.BOOL),
                    ("last_seen", SystemTime),
                    ("last_used", SystemTime),
                    ("name", wintypes.WCHAR * 248),
                ]

            class CallbackParams(ctypes.Structure):
                _fields_ = [
                    ("deviceInfo", DeviceInfo),
                    ("authenticationMethod", ctypes.c_uint),
                    ("ioCapability", ctypes.c_uint),
                    ("authenticationRequirements", ctypes.c_uint),
                    ("Numeric_Value_Passkey", wintypes.ULONG),
                ]

            class PinInfo(ctypes.Structure):
                _fields_ = [
                    ("pin", ctypes.c_ubyte * 16),
                    ("pinLength", ctypes.c_ubyte),
                ]

            class NumericCompInfo(ctypes.Structure):
                _fields_ = [("bMITMProtected", wintypes.BOOL)]

            class ResponseUnion(ctypes.Union):
                _fields_ = [
                    ("pinInfo", PinInfo),
                    ("numericCompInfo", NumericCompInfo),
                    ("passkey", wintypes.ULONG),
                ]

            class AuthResponse(ctypes.Structure):
                _fields_ = [
                    ("bthAddressRemote", ctypes.c_ulonglong),
                    ("authMethod", ctypes.c_uint),
                    ("bthInfo", ResponseUnion),
                    ("negativeResponse", ctypes.c_ubyte),
                ]

            lib: Any = ctypes.WinDLL("bthprops.cpl", use_last_error=True)
            self._lib = lib

            CALLBACK_TYPE = ctypes.WINFUNCTYPE(
                wintypes.BOOL, ctypes.c_void_p, ctypes.POINTER(CallbackParams)
            )

            def _on_auth_request(_pv: Any, params_ptr: Any) -> bool:
                try:
                    params = params_ptr.contents
                    dev_name = str(params.deviceInfo.name).strip()
                    if not dev_name.lower().startswith("gigi"):
                        return False
                    resp = AuthResponse()
                    resp.bthAddressRemote = params.deviceInfo.address
                    resp.authMethod = params.authenticationMethod
                    resp.negativeResponse = 0
                    # Method 1 == Legacy PIN; Method 3/4 == Numeric comparison / Passkey
                    if params.authenticationMethod == 1:
                        pin_bytes = self._pin.encode("ascii")[:16]
                        for i, b in enumerate(pin_bytes):
                            resp.bthInfo.pinInfo.pin[i] = b
                        resp.bthInfo.pinInfo.pinLength = len(pin_bytes)
                    else:
                        resp.bthInfo.numericCompInfo.bMITMProtected = True
                    lib.BluetoothSendAuthenticationResponseEx(None, ctypes.byref(resp))
                    return True
                except Exception:
                    return False

            self._callback_ref = CALLBACK_TYPE(_on_auth_request)
            reg_handle = wintypes.HANDLE()
            res = lib.BluetoothRegisterForAuthenticationEx(
                None, ctypes.byref(reg_handle), self._callback_ref, None
            )
            if res == 0:
                self._reg_handle = reg_handle
        except Exception:
            pass

    def stop(self) -> None:
        if self._lib is not None and self._reg_handle is not None:
            try:
                self._lib.BluetoothUnregisterAuthentication(self._reg_handle)
            except Exception:
                pass
            self._reg_handle = None


def connect_rfcomm(mac: str, channel: int, timeout: float = 5.0) -> socket.socket:
    """Open an AF_BLUETOOTH RFCOMM socket to (mac, channel)."""
    family = getattr(socket, "AF_BLUETOOTH", None)
    proto = getattr(socket, "BTPROTO_RFCOMM", None)
    if family is None or proto is None:
        raise RuntimeError("Python build lacks AF_BLUETOOTH / BTPROTO_RFCOMM support.")
    sock = socket.socket(family, socket.SOCK_STREAM, proto)
    try:
        sock.settimeout(timeout)
        sock.connect((mac, channel))
        return sock
    except BaseException:
        try:
            sock.close()
        except OSError:
            pass
        raise


def probe_rfcomm_and_enable_bt_ssh(
    mac: str, timeout: float = 6.0
) -> tuple[bool, dict[str, Any]]:
    """Connect to RFCOMM channel 1, read greeting, and enable bt_ssh on channel 2.

    Returns (reachable, info_dict).
    """
    try:
        sock = connect_rfcomm(mac, 1, timeout=timeout)
    except OSError as exc:
        return False, {"error": str(exc)}

    info: dict[str, Any] = {
        "bt_ssh_enabled": False,
        "bt_ssh_channel": 2,
        "has_bt_shell": False,
    }
    try:
        deadline = time.monotonic() + timeout
        greeting_wait = time.monotonic() + 1.2
        cmd_sent = False
        buf = bytearray()
        decoder = json.JSONDecoder()

        def send_enable() -> None:
            nonlocal cmd_sent
            sock.settimeout(max(1.0, deadline - time.monotonic()))
            sock.sendall(b'{"command":"bt_ssh","enabled":true}\n')
            cmd_sent = True

        while time.monotonic() < deadline:
            if b"\n" in buf:
                line, _, rest = buf.partition(b"\n")
                buf = bytearray(rest)
                text = line.decode("utf-8", errors="replace")
                pos = 0
                while True:
                    pos = text.find("{", pos)
                    if pos < 0:
                        break
                    try:
                        obj, end = decoder.raw_decode(text, pos)
                        pos = end
                    except ValueError:
                        pos += 1
                        continue
                    if not isinstance(obj, dict):
                        continue
                    st = obj.get("status")
                    if st == "ready":
                        info["ready"] = obj
                        info["bt_name"] = obj.get("bt_name")
                        info["calibrated"] = obj.get("calibrated")
                        if isinstance(obj.get("bt_ssh"), dict):
                            if "shell_cwd" in obj["bt_ssh"]:
                                info["has_bt_shell"] = True
                        if not cmd_sent:
                            send_enable()
                    elif st == "bt_ssh_result":
                        info["bt_ssh_result"] = obj
                        info["bt_ssh_enabled"] = bool(obj.get("enabled") or obj.get("success"))
                        info["bt_ssh_channel"] = int(obj.get("channel", 2))
                        if "shell_cwd" in obj:
                            info["has_bt_shell"] = True
                        return True, info
                    elif st == "busy":
                        info["busy"] = True
                        return True, info
                    elif st == "error" and cmd_sent:
                        info["daemon_error"] = obj.get("message", "")
                        return True, info
                continue

            if not cmd_sent and time.monotonic() >= greeting_wait:
                send_enable()

            wait_left = deadline - time.monotonic()
            if not cmd_sent:
                wait_left = min(wait_left, max(0.1, greeting_wait - time.monotonic()))
            if wait_left <= 0:
                break
            sock.settimeout(wait_left)
            try:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                buf.extend(chunk)
            except socket.timeout:
                if not cmd_sent:
                    send_enable()
                continue
        return True, info
    except OSError as exc:
        info["error"] = str(exc)
        return True, info
    finally:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            sock.close()
        except OSError:
            pass


class LocalRFCOMMBridge:
    """In-process local TCP listener that bridges connections to RFCOMM (mac, channel)."""

    def __init__(self, mac: str, channel: int = 2, connect_timeout: float = 10.0) -> None:
        self.mac = mac
        self.channel = channel
        self.connect_timeout = connect_timeout
        self._stop = threading.Event()
        self._listener: socket.socket | None = None
        self.port: int = 0
        self._thread: threading.Thread | None = None

    def __enter__(self) -> LocalRFCOMMBridge:
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", 0))
        listener.listen(8)
        listener.settimeout(0.25)
        self._listener = listener
        self.port = int(listener.getsockname()[1])
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_: Any) -> None:
        self._stop.set()
        if self._listener is not None:
            try:
                self._listener.close()
            except OSError:
                pass
        if self._thread is not None:
            self._thread.join(timeout=1.0)

    def _handle_client(self, client: socket.socket) -> None:
        bt_sock: socket.socket | None = None
        try:
            bt_sock = connect_rfcomm(self.mac, self.channel, timeout=self.connect_timeout)
            bt_sock.settimeout(None)
            client.settimeout(None)

            def pump(src: socket.socket, dst: socket.socket) -> None:
                try:
                    while not self._stop.is_set():
                        data = src.recv(65536)
                        if not data:
                            try:
                                dst.shutdown(socket.SHUT_WR)
                            except OSError:
                                pass
                            break
                        dst.sendall(data)
                except OSError:
                    pass

            t1 = threading.Thread(target=pump, args=(client, bt_sock), daemon=True)
            t2 = threading.Thread(target=pump, args=(bt_sock, client), daemon=True)
            t1.start()
            t2.start()
            t1.join()
            t2.join()
        except OSError:
            pass
        finally:
            for s in (client, bt_sock):
                if s is not None:
                    try:
                        s.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                    try:
                        s.close()
                    except OSError:
                        pass

    def _serve(self) -> None:
        assert self._listener is not None
        while not self._stop.is_set():
            try:
                client, _ = self._listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle_client, args=(client,), daemon=True).start()


# ---------------------------------------------------------------------------
# Remote Command Execution over Bluetooth (SSH via plink OR bt_shell)
# ---------------------------------------------------------------------------

_HOSTKEY_RE = re.compile(
    r"(SHA256:[A-Za-z0-9+/=]{32,}|(?:[0-9a-fA-F]{2}:){15}[0-9a-fA-F]{2})"
)


def resolve_plink_hostkey(port: int, timeout: float = 12.0) -> str | None:
    """Probe the local SSH bridge with plink to discover the robot's SSH host key."""
    plink_bin = shutil.which("plink")
    if not plink_bin:
        return None
    cmd = [
        plink_bin,
        "-batch",
        "-ssh",
        "-T",
        "-P",
        str(port),
        "-pw",
        ROBOT_PASSWORD,
        f"{ROBOT_USER}@127.0.0.1",
        "echo __SSH_OK__",
    ]
    try:
        res = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
        )
        if b"__SSH_OK__" in res.stdout:
            return ""
        stderr_text = res.stderr.decode("utf-8", errors="replace")
        m = _HOSTKEY_RE.search(stderr_text)
        if m:
            return m.group(1)
    except subprocess.SubprocessError:
        pass
    return None


def run_ssh_python_Over_bridge(
    port: int,
    hostkey: str | None,
    python_code: str,
    stdin_payload: bytes,
    timeout: float = 90.0,
) -> tuple[int, bytes, bytes]:
    """Execute a Python script on the robot over the Bluetooth SSH bridge."""
    plink_bin = shutil.which("plink")
    if not plink_bin:
        raise RuntimeError("plink.exe not found in PATH.")

    b64_script = base64.b64encode(python_code.encode("utf-8")).decode("ascii")
    remote_cmd = (
        f"ROBOT_PASSWORD={ROBOT_PASSWORD} /usr/bin/python3 -c "
        f"\"import base64; exec(base64.b64decode('{b64_script}').decode('utf-8'))\""
    )

    cmd = [
        plink_bin,
        "-batch",
        "-ssh",
        "-T",
        "-C",
    ]
    if hostkey:
        cmd.extend(["-hostkey", hostkey])
    cmd.extend([
        "-P",
        str(port),
        "-pw",
        ROBOT_PASSWORD,
        f"{ROBOT_USER}@127.0.0.1",
        remote_cmd,
    ])
    res = subprocess.run(
        cmd,
        input=stdin_payload,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        check=False,
    )
    return res.returncode, res.stdout, res.stderr


def run_bt_shell_command_over_rfcomm(
    mac: str, shell_cmd: str, timeout: float = 60.0
) -> tuple[bool, str]:
    """Execute a shell command directly over RFCOMM channel 1 using bt_shell."""
    sock = connect_rfcomm(mac, 1, timeout=8.0)
    try:
        deadline = time.monotonic() + timeout
        sock.settimeout(5.0)
        sock.sendall(b'{"command":"bt_ssh","enabled":true}\n')
        time.sleep(0.25)
        payload = json.dumps({"command": "bt_shell", "cmd": shell_cmd}) + "\n"
        sock.sendall(payload.encode("utf-8"))

        buf = bytearray()
        decoder = json.JSONDecoder()
        while time.monotonic() < deadline:
            if b"\n" in buf:
                line, _, rest = buf.partition(b"\n")
                buf = bytearray(rest)
                text = line.decode("utf-8", errors="replace")
                pos = 0
                while True:
                    pos = text.find("{", pos)
                    if pos < 0:
                        break
                    try:
                        obj, end = decoder.raw_decode(text, pos)
                        pos = end
                    except ValueError:
                        pos += 1
                        continue
                    if isinstance(obj, dict) and obj.get("status") == "bt_shell_result":
                        return bool(obj.get("success")), str(obj.get("output", ""))
                continue

            sock.settimeout(max(0.5, deadline - time.monotonic()))
            chunk = sock.recv(8192)
            if not chunk:
                break
            buf.extend(chunk)
        return False, "Timed out waiting for bt_shell_result"
    finally:
        try:
            sock.close()
        except OSError:
            pass


def run_bt_shell_python_over_rfcomm(
    mac: str,
    python_code: str,
    stdin_payload: bytes,
    timeout: float = 120.0,
) -> tuple[int, bytes, bytes]:
    """Fallback executor that runs a Python script + binary stdin over Channel 1 bt_shell."""
    remote_stdin = "/tmp/_gigi_bt_shell_stdin.bin"
    ok_init, out_init = run_bt_shell_command_over_rfcomm(
        mac, f"rm -f {remote_stdin} && : > {remote_stdin}", timeout=15.0
    )
    if not ok_init:
        return 1, b"", out_init.encode("utf-8", errors="replace")

    # Upload stdin_payload in 18 KB raw chunks (24 KB base64)
    chunk_size = 18432
    for offset in range(0, len(stdin_payload), chunk_size):
        chunk = stdin_payload[offset : offset + chunk_size]
        b64_chunk = base64.b64encode(chunk).decode("ascii")
        append_cmd = f"printf '%s' '{b64_chunk}' | base64 -d >> {remote_stdin}"
        ok_c, out_c = run_bt_shell_command_over_rfcomm(mac, append_cmd, timeout=25.0)
        if not ok_c:
            return 1, b"", out_c.encode("utf-8", errors="replace")

    b64_script = base64.b64encode(python_code.encode("utf-8")).decode("ascii")
    exec_cmd = (
        f"ROBOT_PASSWORD={ROBOT_PASSWORD} /usr/bin/python3 -c "
        f"\"import base64; exec(base64.b64decode('{b64_script}').decode('utf-8'))\" "
        f"< {remote_stdin}; rc=$?; rm -f {remote_stdin}; exit $rc"
    )
    ok_run, out_run = run_bt_shell_command_over_rfcomm(mac, exec_cmd, timeout=timeout)
    out_bytes = out_run.encode("utf-8", errors="replace")
    return (0 if ok_run else 1), out_bytes, (b"" if ok_run else out_bytes)


# ---------------------------------------------------------------------------
# Probe & Delta Update Pipeline for a Single Robot
# ---------------------------------------------------------------------------

def extract_json_between_markers(
    raw_stdout: bytes, start_marker: str, end_marker: str
) -> dict[str, Any]:
    text = raw_stdout.decode("utf-8", errors="replace")
    s_idx = text.find(start_marker)
    e_idx = text.find(end_marker)
    if s_idx < 0 or e_idx < 0 or e_idx <= s_idx:
        raise RuntimeError(
            f"Missing JSON markers ({start_marker}) in output:\n{text[:600]}"
        )
    json_str = text[s_idx + len(start_marker) : e_idx].strip()
    return json.loads(json_str)


def build_delta_tar_xz(
    files_to_send: Sequence[ManagedFile],
    skip_restart: bool = False,
) -> bytes:
    """Build an in-memory .tar.xz archive containing only changed/missing files."""
    manifest_data = {
        "files": [
            {
                "key": f.key,
                "remote_path": f.remote_path,
                "sha256": f.sha256,
                "mode": f.mode,
                "owner_root": f.owner_root,
            }
            for f in files_to_send
        ],
        "legacy_paths": list(LEGACY_DISPLAY_OVERRIDES),
        "skip_restart": skip_restart,
    }
    manifest_bytes = json.dumps(manifest_data, indent=2).encode("utf-8")

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:xz") as tf:
        m_info = tarfile.TarInfo(name="__manifest__.json")
        m_info.size = len(manifest_bytes)
        m_info.mode = 0o644
        tf.addfile(m_info, io.BytesIO(manifest_bytes))

        for item in files_to_send:
            t_info = tarfile.TarInfo(name=item.key)
            t_info.size = len(item.content)
            t_info.mode = item.mode
            tf.addfile(t_info, io.BytesIO(item.content))

    return buf.getvalue()


def inspect_and_update_robot(
    device: DiscoveredGigi,
    master_manifest: dict[str, ManagedFile],
    master_digest: str,
    *,
    check_only: bool = False,
    execute_fn: Callable[[str, bytes, float], tuple[int, bytes, bytes]] | None = None,
) -> tuple[bool, dict[str, Any]]:
    """Connect to a single Gigi over Bluetooth, inspect its state, and update it."""
    log_msg(f"----------------------------------------------------------------------")
    log_msg(f"[{device.name}] ({device.mac}) Connecting over Bluetooth...")

    if execute_fn is None:
        reachable, hs_info = probe_rfcomm_and_enable_bt_ssh(device.mac, timeout=7.0)
        if not reachable:
            log_msg(f"[{device.name}] Not reachable yet (powered off or out of range).")
            return False, {"reason": "unreachable"}

        if hs_info.get("busy"):
            log_msg(
                f"[{device.name}] Channel 1 reports busy; attempting Channel 2 SSH bridge directly..."
            )
        elif not hs_info.get("bt_ssh_enabled"):
            err_detail = hs_info.get("daemon_error") or hs_info.get("error") or "unknown"
            log_msg(
                f"[{device.name}] Could not enable bt_ssh on Channel 1 ({err_detail}); "
                "trying Channel 2 directly..."
            )

        ssh_channel = int(hs_info.get("bt_ssh_channel", 2))
        time.sleep(0.6)

        with LocalRFCOMMBridge(device.mac, channel=ssh_channel, connect_timeout=10.0) as bridge:
            hostkey = resolve_plink_hostkey(bridge.port, timeout=14.0)
            if hostkey is not None:
                def _ssh_exec(code: str, payload: bytes, timeout: float) -> tuple[int, bytes, bytes]:
                    return run_ssh_python_Over_bridge(
                        bridge.port, hostkey, code, payload, timeout=timeout
                    )

                return _run_inspection_and_install(
                    device, master_manifest, master_digest, check_only, _ssh_exec
                )

        if hs_info.get("has_bt_shell"):
            log_msg(
                f"[{device.name}] Channel {ssh_channel} SSH bridge unavailable; "
                "falling back to Channel 1 bt_shell transport..."
            )

            def _shell_exec(code: str, payload: bytes, timeout: float) -> tuple[int, bytes, bytes]:
                return run_bt_shell_python_over_rfcomm(
                    device.mac, code, payload, timeout=timeout
                )

            return _run_inspection_and_install(
                device, master_manifest, master_digest, check_only, _shell_exec
            )

        log_msg(
            f"[{device.name}] SSH handshake over Bluetooth channel {ssh_channel} timed out. Will retry."
        )
        return False, {"reason": "ssh_handshake_failed"}
    else:
        return _run_inspection_and_install(
            device, master_manifest, master_digest, check_only, execute_fn
        )


def _run_inspection_and_install(
    device: DiscoveredGigi,
    master_manifest: dict[str, ManagedFile],
    master_digest: str,
    check_only: bool,
    exec_fn: Callable[[str, bytes, float], tuple[int, bytes, bytes]],
) -> tuple[bool, dict[str, Any]]:
    # Step 1: Probe what is currently on the robot
    log_msg(f"[{device.name}] Inspecting files, boot config, DTB, and calibration on eMMC...")
    probe_req = json.dumps({
        "paths": sorted(master_manifest.keys()),
        "legacy_paths": list(LEGACY_DISPLAY_OVERRIDES),
    }).encode("utf-8")

    rc, out, err = exec_fn(REMOTE_PROBE_SCRIPT, probe_req, 35.0)
    if rc != 0:
        err_str = err.decode("utf-8", errors="replace").strip()
        log_msg(f"[{device.name}] Probe failed (rc={rc}): {err_str[:200]}")
        return False, {"reason": "probe_failed", "stderr": err_str}

    try:
        probe_data = extract_json_between_markers(
            out, "__GIGI_PROBE_JSON_START__", "__GIGI_PROBE_JSON_END__"
        )
    except Exception as exc:
        log_msg(f"[{device.name}] Failed to parse probe response: {exc}")
        return False, {"reason": "probe_parse_error"}

    remote_files: dict[str, Any] = probe_data.get("files", {})
    boot_info: dict[str, Any] = probe_data.get("boot", {})
    calib_info: dict[str, Any] = probe_data.get("calibration", {})
    legacy_present: list[str] = probe_data.get("legacy_present", [])

    up_to_date: list[str] = []
    modified: list[ManagedFile] = []
    missing: list[ManagedFile] = []

    is_posix_target = bool(probe_data.get("posix", True))
    for rpath, expected in sorted(master_manifest.items()):
        actual = remote_files.get(rpath)
        if actual is None:
            missing.append(expected)
        else:
            actual_mode = int(actual.get("mode", 0))
            needs_exec_bit = (
                is_posix_target
                and bool(expected.mode & 0o111)
                and (actual_mode & 0o100) == 0
            )
            if actual.get("sha256") != expected.sha256 or needs_exec_bit:
                modified.append(expected)
            else:
                up_to_date.append(rpath)

    env_ok = bool(boot_info.get("orangepi_env_ok", False))
    dtb_ok = bool(boot_info.get("dtb_all_ok", False))
    i2c1_active = bool(boot_info.get("i2c1_active", False))
    i2c5_active = bool(boot_info.get("i2c5_active", False))
    is_calibrated = bool(calib_info.get("calibrated", False))

    log_msg(
        f"[{device.name}] Inspection Result (hostname={probe_data.get('hostname')}):"
    )
    log_msg(
        f"  - Managed files    : {len(up_to_date)}/{len(master_manifest)} up-to-date, "
        f"{len(modified)} outdated, {len(missing)} missing"
    )
    if modified:
        sample_mod = ", ".join(Path(f.remote_path).name for f in modified[:8])
        if len(modified) > 8:
            sample_mod += f", ... (+{len(modified) - 8} more)"
        log_msg(f"  - Outdated files   : {sample_mod}")
    if missing:
        sample_mis = ", ".join(Path(f.remote_path).name for f in missing[:8])
        if len(missing) > 8:
            sample_mis += f", ... (+{len(missing) - 8} more)"
        log_msg(f"  - Missing files    : {sample_mis}")
    log_msg(
        f"  - Boot & I2C DTB   : orangepiEnv={'OK' if env_ok else 'NEEDS PATCH'}, "
        f"DTB_i2c1={'OK' if dtb_ok else 'NEEDS PATCH'}, "
        f"kernel_i2c=({', '.join(boot_info.get('i2c_devices', [])) or 'none'})"
    )
    log_msg(
        f"  - Motor Calibration: {'CALIBRATED (preserved)' if is_calibrated else 'UNCALIBRATED'} "
        f"(file_exists={calib_info.get('exists', False)})"
    )

    files_to_send = modified + missing
    needs_system_fix = (not env_ok) or (not dtb_ok) or bool(legacy_present)

    summary = {
        "name": device.name,
        "mac": device.mac,
        "hostname": probe_data.get("hostname"),
        "master_digest": master_digest,
        "up_to_date_count": len(up_to_date),
        "modified_count": len(modified),
        "missing_count": len(missing),
        "orangepi_env_ok": env_ok,
        "dtb_all_ok": dtb_ok,
        "i2c1_active": i2c1_active,
        "i2c5_active": i2c5_active,
        "calibrated": is_calibrated,
        "timestamp": datetime.datetime.now().isoformat(),
    }

    if not files_to_send and not needs_system_fix:
        log_msg(
            f"[{device.name}] [ALREADY UP-TO-DATE] All {len(master_manifest)} files, "
            "boot env, and DTB match the latest version 100%!"
        )
        summary["action"] = "already_up_to_date"
        return True, summary

    if check_only:
        log_msg(
            f"[{device.name}] [CHECK-ONLY] Needs update: {len(files_to_send)} files, "
            f"boot_fix={needs_system_fix}."
        )
        summary["action"] = "needs_update"
        return True, summary

    # Step 2: Build compact .tar.xz delta bundle & stream to robot
    tar_xz_bytes = build_delta_tar_xz(files_to_send)
    log_msg(
        f"[{device.name}] Pushing delta bundle ({len(files_to_send)} files, "
        f"{len(tar_xz_bytes):,} bytes compressed)..."
    )

    combined_stdin = (
        REMOTE_INSTALLER_ROOT_SCRIPT.encode("utf-8")
        + b"\n__GIGI_TAR_PAYLOAD__\n"
        + tar_xz_bytes
    )
    rc2, out2, err2 = exec_fn(REMOTE_INSTALLER_OUTER_SCRIPT, combined_stdin, 120.0)
    if rc2 != 0:
        err_str = err2.decode("utf-8", errors="replace").strip()
        log_msg(f"[{device.name}] Installer failed (rc={rc2}): {err_str[:300]}")
        return False, {"reason": "install_failed", "stderr": err_str}

    try:
        install_res = extract_json_between_markers(
            out2, "__GIGI_INSTALL_JSON_START__", "__GIGI_INSTALL_JSON_END__"
        )
    except Exception as exc:
        log_msg(f"[{device.name}] Failed to parse installer output: {exc}")
        return False, {"reason": "install_parse_error"}

    if install_res.get("status") != "install_ok":
        log_msg(
            f"[{device.name}] Verification failed for files: {install_res.get('failed_files')}"
        )
        return False, {"reason": "verification_failed", "details": install_res}

    action_taken = install_res.get("action_taken", "none")
    log_msg(
        f"[{device.name}] [SUCCESS] Updated & verified {install_res.get('verified_files')}/"
        f"{install_res.get('total_files')} delta files on disk! "
        f"(boot_changed={install_res.get('boot_changed')}, post_action={action_taken})"
    )
    summary["action"] = "updated"
    summary["install_result"] = install_res
    return True, summary


# ---------------------------------------------------------------------------
# Persistent Fleet State Tracking
# ---------------------------------------------------------------------------

def load_fleet_state() -> dict[str, Any]:
    if STATE_FILE.is_file():
        try:
            data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("robots"), dict):
                return data
        except Exception:
            pass
    return {"robots": {}}


def save_fleet_state(state: dict[str, Any]) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")


# ---------------------------------------------------------------------------
# Hardware-Independent Self-Test
# ---------------------------------------------------------------------------

def run_self_test() -> int:
    """Verify manifest generation, probe, delta packaging, DTB patching, and readback."""
    log_msg("Running hardware-independent self-test...")
    manifest, digest = build_local_master_manifest()
    if len(manifest) < 100:
        raise RuntimeError(f"Expected >= 100 managed files, found {len(manifest)}")
    log_msg(
        f"Master manifest built: {len(manifest)} files, digest={digest}"
    )

    with tempfile.TemporaryDirectory(prefix="gigi_bt_selftest_") as tmpdir:
        tmp_root = Path(tmpdir)
        # Create a mock remote filesystem mapping a subset of files
        sub_manifest: dict[str, ManagedFile] = {}
        sample_keys = [
            f"{REMOTE_REPO_ROOT}/src/gigi/core/daemon.py",
            f"{REMOTE_REPO_ROOT}/src/gigi/hardware/calibration.py",
            f"{REMOTE_REPO_ROOT}/Setup/start_bluetooth_hub.sh",
            BLUETOOTH_SERVICE_PATH,
        ]
        for orig_rpath in sample_keys:
            mf = manifest[orig_rpath]
            mock_rpath = (tmp_root / orig_rpath.lstrip("/")).as_posix()
            sub_manifest[mock_rpath] = ManagedFile(
                key=mf.key,
                remote_path=mock_rpath,
                content=mf.content,
                sha256=mf.sha256,
                mode=mf.mode,
                owner_root=False,
            )

        # Pre-populate 1 up-to-date file and 1 outdated file; leave 2 missing
        daemon_mock_path = Path(list(sub_manifest.keys())[0])
        daemon_mock_path.parent.mkdir(parents=True, exist_ok=True)
        daemon_mock_path.write_bytes(sub_manifest[daemon_mock_path.as_posix()].content)

        calib_mock_path = Path(list(sub_manifest.keys())[1])
        calib_mock_path.parent.mkdir(parents=True, exist_ok=True)
        calib_mock_path.write_bytes(b"# outdated content\n")

        # Create mock /boot/orangepiEnv.txt and mock /boot/dtb/rockchip/rk3588s-orangepi-5-pro.dtb
        mock_boot_dir = tmp_root / "boot"
        mock_dtb_dir = mock_boot_dir / "dtb" / "rockchip"
        mock_dtb_dir.mkdir(parents=True, exist_ok=True)
        mock_env_path = mock_boot_dir / "orangepiEnv.txt"
        mock_env_path.write_bytes(
            b"verbosity=1\nextraargs=cma=128M video=HDMI-A-1:480x1920M@60\noverlays=i2c5-m3\n"
        )
        mock_dtb_path = mock_dtb_dir / "rk3588s-orangepi-5-pro.dtb"
        mock_dtb_path.write_bytes(
            b"HEADER"
            + b"\x00\x00\x00\x01i2c@fea90000\x00\x00\x00\x00"
            + b"\x00\x00\x00\x03\x00\x00\x00\x04\x00\x00\x0b\xff\x00\x00\x01\x4a"
            + b"\x00\x00\x00\x03\x00\x00\x00\x09\x00\x00\x07\x73disabled\x00\x00\x00\x00"
            + b"FOOTER" * 80
        )

        def _rewrite_boot_paths(script_text: str) -> str:
            return (
                script_text.replace('"/boot/orangepiEnv.txt"', f'"{mock_env_path.as_posix()}"')
                .replace('"/boot/dtb*/rockchip/rk3588s-orangepi-5-pro.dtb"', f'"{mock_dtb_path.as_posix()}"')
                .replace('"/boot/dtb/rockchip/rk3588s-orangepi-5-pro.dtb"', f'"{mock_dtb_path.as_posix()}"')
            )

        def _local_mock_exec(
            code: str, stdin_payload: bytes, _timeout: float
        ) -> tuple[int, bytes, bytes]:
            if "__GIGI_TAR_PAYLOAD__" in code:
                magic = b"\n__GIGI_TAR_PAYLOAD__\n"
                idx = stdin_payload.find(magic)
                inner_py = _rewrite_boot_paths(stdin_payload[:idx].decode("utf-8"))
                tar_bytes = stdin_payload[idx + len(magic) :]
                bpath = tmp_root / "bundle.tar.xz"
                # Set skip_restart in manifest for self-test
                with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:xz") as tf_in:
                    m_bytes = tf_in.extractfile("__manifest__.json").read()
                    m_obj = json.loads(m_bytes.decode("utf-8"))
                    m_obj["skip_restart"] = True
                    files_map = {
                        m.name: tf_in.extractfile(m.name).read()
                        for m in tf_in.getmembers()
                        if m.name != "__manifest__.json"
                    }
                out_buf = io.BytesIO()
                with tarfile.open(fileobj=out_buf, mode="w:xz") as tf_out:
                    new_m = json.dumps(m_obj).encode("utf-8")
                    ti = tarfile.TarInfo("__manifest__.json")
                    ti.size = len(new_m)
                    tf_out.addfile(ti, io.BytesIO(new_m))
                    for k, v in files_map.items():
                        ti = tarfile.TarInfo(k)
                        ti.size = len(v)
                        tf_out.addfile(ti, io.BytesIO(v))
                bpath.write_bytes(out_buf.getvalue())
                res = subprocess.run(
                    [sys.executable, "-c", inner_py, str(bpath)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    check=False,
                )
                return res.returncode, res.stdout, res.stderr
            else:
                res = subprocess.run(
                    [sys.executable, "-c", _rewrite_boot_paths(code)],
                    input=stdin_payload,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    check=False,
                )
                return res.returncode, res.stdout, res.stderr

        mock_dev = DiscoveredGigi(name="gigi-selftest", mac="43:45:C5:00:00:01")
        ok, summary = inspect_and_update_robot(
            mock_dev, sub_manifest, digest, execute_fn=_local_mock_exec
        )
        if not ok or summary.get("action") != "updated":
            raise RuntimeError(f"First self-test pass failed: {summary}")
        if (
            summary["up_to_date_count"] != 1
            or summary["modified_count"] != 1
            or summary["missing_count"] != 2
        ):
            raise RuntimeError(f"Unexpected diff counts in self-test: {summary}")

        # Verify all 4 files now match SHA-256 on disk
        for rpath, mf in sub_manifest.items():
            actual_bytes = Path(rpath).read_bytes()
            if hashlib.sha256(actual_bytes).hexdigest() != mf.sha256:
                raise RuntimeError(f"Self-test readback mismatch for {rpath}")

        # Pass 2: Verify re-running inspection reports 100% up-to-date
        ok2, summary2 = inspect_and_update_robot(
            mock_dev, sub_manifest, digest, execute_fn=_local_mock_exec
        )
        if not ok2 or summary2.get("action") != "already_up_to_date":
            raise RuntimeError(f"Second self-test pass did not report already_up_to_date: {summary2}")

    log_msg("Self-test passed 100%!")
    return 0


# ---------------------------------------------------------------------------
# CLI & Continuous Classroom Scan Loop
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Scan Bluetooth for Gigi robots, inspect their eMMC state, and update them to the latest version.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--target-count",
        type=int,
        default=8,
        help="Number of distinct Gigi robots to update before exiting (0 = run indefinitely).",
    )
    parser.add_argument(
        "--name",
        help="Only target a specific robot name (e.g., gigi-847).",
    )
    parser.add_argument(
        "--mac",
        help="Only target a specific Bluetooth MAC address (e.g., 43:45:C5:1D:7B:D0).",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Perform a single scan pass over currently reachable Gigis and exit.",
    )
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="Only inspect and report what is on each Gigi without modifying files.",
    )
    parser.add_argument(
        "--recheck",
        action="store_true",
        help="Re-inspect and verify Gigis even if they were already marked updated in state file.",
    )
    parser.add_argument(
        "--scan-interval",
        type=float,
        default=4.0,
        help="Seconds between Bluetooth scan passes while waiting for Gigis to turn on.",
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="Run the hardware-independent end-to-end self-test and exit.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.self_test:
        return run_self_test()

    master_manifest, master_digest = build_local_master_manifest()
    state = load_fleet_state()
    if args.recheck:
        state["robots"] = {}

    # Count robots already verified at the current master_digest
    completed_macs: set[str] = {
        mac.upper()
        for mac, info in state.get("robots", {}).items()
        if isinstance(info, dict)
        and info.get("master_digest") == master_digest
        and info.get("action") in ("updated", "already_up_to_date")
    }

    log_msg("======================================================================")
    log_msg("   GIGI CLASSROOM BLUETOOTH FLEET INSPECTOR & AUTO-UPDATER")
    log_msg("======================================================================")
    log_msg(f"Master Version Digest : {master_digest} ({len(master_manifest)} managed files)")
    log_msg(f"Target Fleet Size     : {args.target_count if args.target_count > 0 else 'Unlimited (continuous)'}")
    log_msg(f"Already Updated       : {len(completed_macs)} robot(s) {[state['robots'][m].get('name', m) for m in sorted(completed_macs)]}")
    log_msg("Waiting for Gigi robots to be powered on... (Press Ctrl+C to stop)")

    pair_agent = WindowsAutoPairAgent()
    pair_agent.start()

    try:
        pass_num = 0
        while True:
            pass_num += 1
            # Refresh local manifest in case any file was edited while waiting
            new_manifest, new_digest = build_local_master_manifest()
            if new_digest != master_digest:
                log_msg(
                    f"Local repository changed ({master_digest} -> {new_digest}); "
                    "re-queuing previously updated robots for delta sync."
                )
                master_manifest, master_digest = new_manifest, new_digest
                completed_macs = {
                    mac.upper()
                    for mac, info in state.get("robots", {}).items()
                    if isinstance(info, dict)
                    and info.get("master_digest") == master_digest
                    and info.get("action") in ("updated", "already_up_to_date")
                }
            else:
                master_manifest = new_manifest

            if args.mac and args.name:
                devices = [DiscoveredGigi(name=args.name, mac=args.mac.upper())]
            else:
                devices = discover_windows_gigi_devices(
                    issue_inquiry=True, timeout_multiplier=3
                )
                if args.name:
                    devices = [
                        d for d in devices if d.name.lower() == args.name.strip().lower()
                    ]
                if args.mac:
                    target_mac = args.mac.strip().replace("-", ":").upper()
                    devices = [d for d in devices if d.mac.upper() == target_mac]
                    if not devices:
                        devices = [DiscoveredGigi(name=args.name or f"gigi-{target_mac[-5:]}", mac=target_mac)]

            pending_devices = [
                d for d in devices if d.mac.upper() not in completed_macs
            ]

            if pending_devices:
                names_str = ", ".join(f"{d.name} ({d.mac})" for d in pending_devices)
                log_msg(f"[Scan #{pass_num}] Checking candidate Gigi(s): {names_str}")

            for dev in pending_devices:
                ok, summary = inspect_and_update_robot(
                    dev,
                    master_manifest,
                    master_digest,
                    check_only=args.check_only,
                )
                if ok:
                    completed_macs.add(dev.mac.upper())
                    if not args.check_only:
                        state.setdefault("robots", {})[dev.mac.upper()] = summary
                        save_fleet_state(state)
                    log_msg(
                        f"Fleet Progress: {len(completed_macs)} / "
                        f"{args.target_count if args.target_count > 0 else '?'} Gigi(s) completed: "
                        f"{[state.get('robots', {}).get(m, {}).get('name', m) for m in sorted(completed_macs)]}"
                    )

            if args.once:
                break
            if args.target_count > 0 and len(completed_macs) >= args.target_count:
                log_msg("======================================================================")
                log_msg(
                    f" [ALL {len(completed_macs)} GIGI ROBOTS UPDATED & VERIFIED TO {master_digest}!]"
                )
                for m in sorted(completed_macs):
                    rinfo = state.get("robots", {}).get(m, {})
                    log_msg(
                        f"   - {rinfo.get('name', m)} ({m}): {rinfo.get('action')} "
                        f"(calibrated={rinfo.get('calibrated')})"
                    )
                log_msg("======================================================================")
                break

            time.sleep(max(1.0, args.scan_interval))
        return 0
    except KeyboardInterrupt:
        log_msg(
            f"\nStopped by user. {len(completed_macs)} Gigi(s) updated so far."
        )
        return 130
    finally:
        pair_agent.stop()


if __name__ == "__main__":
    raise SystemExit(main())
