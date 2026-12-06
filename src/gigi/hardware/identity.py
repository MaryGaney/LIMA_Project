"""Deterministic Bluetooth identity and first-connection state."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import tempfile
import time
from typing import Sequence
import uuid
import zlib

from gigi.core.config import PROJECT_ROOT


FIRST_BT_STATE_FILE = PROJECT_ROOT / "Resources" / "config" / "bt_first_connection_done.json"
ALIVE_MODE_FILE = PROJECT_ROOT / "src" / "gigi" / "activities" / "alive_mode" / "alive_mode.py"

_SERIAL_PATTERN = re.compile(r"^Serial\s*:\s*(\S+)", re.IGNORECASE)
_WAKEUP_FLAG_PATTERN = re.compile(
    r"^ANNOUNCE_BT_ID_ON_WAKEUP\s*(?::\s*bool\s*)?=\s*(?:True|False)\b",
    re.MULTILINE,
)


def get_hardware_serial() -> str:
    """Return a lowercase serial using hardware, machine-ID, then MAC fallbacks."""
    try:
        with Path("/proc/cpuinfo").open(encoding="utf-8") as handle:
            for line in handle:
                match = _SERIAL_PATTERN.match(line)
                if match is not None:
                    serial = match.group(1).strip().lower()
                    if serial:
                        return serial
    except (OSError, UnicodeError):
        serial = ""

    try:
        serial = (
            Path("/sys/firmware/devicetree/base/serial-number")
            .read_text(encoding="utf-8")
            .replace("\x00", "")
            .strip()
            .lower()
        )
        if serial:
            return serial
    except (OSError, UnicodeError):
        serial = ""

    try:
        serial = Path("/etc/machine-id").read_text(encoding="utf-8").strip().lower()
        if serial:
            return serial
    except (OSError, UnicodeError):
        serial = ""

    return f"{uuid.getnode():012x}"


def _validate_serial(serial: str | None) -> str:
    """Resolve the hardware fallback without normalizing supplied serials."""
    serial = get_hardware_serial() if serial is None else serial
    if not isinstance(serial, str): raise TypeError("serial must be a string or None")
    if not serial.strip(): raise ValueError("serial must not be empty or whitespace-only")
    return serial


def get_robot_bt_id(serial: str | None = None) -> str:
    resolved_serial = _validate_serial(serial)
    number = (zlib.crc32(resolved_serial.encode("utf-8")) & 0xFFFFFFFF) % 900 + 100
    return f"{number:03d}"


def get_robot_bt_mac(serial: str | None = None) -> str:
    """Return an environment override or deterministic Bluetooth MAC."""
    override = os.environ.get("GIGI_BT_MAC")
    if override and re.fullmatch(r"[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}", override):
        return override.upper()

    resolved_serial = _validate_serial(serial)
    digest = hashlib.sha256(resolved_serial.strip().lower().encode("utf-8")).digest()
    b0, b1, b2 = digest[0], digest[1], digest[2]
    if (b0, b1, b2) in ((0, 0, 0), (0xFF, 0xFF, 0xFF)):
        b2 ^= 0x01
    return f"43:45:C5:{b0:02X}:{b1:02X}:{b2:02X}"


def get_robot_spoken_bt_id(serial: str | None = None) -> str:
    return " ".join(get_robot_bt_id(serial))


def get_robot_bt_name(serial: str | None = None) -> str:
    """Return an environment override or deterministic Bluetooth name."""
    override = os.environ.get("GIGI_BT_NAME")
    if override:
        return override
    return f"gigi-{get_robot_bt_id(serial)}"


def _atomic_write_text(path: Path, content: str) -> None:
    """Atomically replace a file, preserving mode (default 0o644); parent must exist."""
    try:
        permissions = stat.S_IMODE(path.stat().st_mode)
    except FileNotFoundError:
        permissions = 0o644

    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="",
            prefix=f".{path.name}.", suffix=".tmp", dir=path.parent, delete=False,
        ) as handle:
            temporary_path = Path(handle.name)
            os.chmod(temporary_path, permissions)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())

        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None:
            with contextlib.suppress(OSError):
                temporary_path.unlink(missing_ok=True)


def is_first_bt_connection_done() -> bool:
    try:
        with FIRST_BT_STATE_FILE.open(encoding="utf-8") as handle:
            state = json.load(handle)
        return isinstance(state, dict) and state.get("completed") is True
    except Exception:
        return False


def update_alive_mode_wakeup_flag(announce: bool) -> bool:
    if not isinstance(announce, bool):
        return False

    try:
        with ALIVE_MODE_FILE.open(encoding="utf-8", newline="") as handle:
            original = handle.read()

        replacement = f"ANNOUNCE_BT_ID_ON_WAKEUP: bool = {announce}"
        updated, match_count = _WAKEUP_FLAG_PATTERN.subn(replacement, original)
        if match_count == 0:
            return False
        if updated == original:
            return True

        _atomic_write_text(ALIVE_MODE_FILE, updated)
        return True
    except Exception:
        return False


def set_led_heartbeat() -> bool:
    """Enable heartbeat on available LED triggers, ignoring filesystem errors."""
    updated = False
    with contextlib.suppress(OSError):
        for led_dir in Path("/sys/class/leds").glob("*"):
            with contextlib.suppress(OSError):
                trigger = led_dir / "trigger"
                if led_dir.is_dir() and trigger.exists():
                    trigger.write_text("heartbeat\n", encoding="utf-8")
                    updated = True
    return updated


def mark_first_bt_connection_done() -> bool:
    """Persist completion and disable announcements, preserving state for retries."""
    try:
        if not is_first_bt_connection_done():
            timestamp = time.time()
            if not math.isfinite(timestamp):
                return False

            state = {
                "completed": True,
                "bt_name": get_robot_bt_name(),
                "timestamp": timestamp,
            }
            content = json.dumps(
                state, ensure_ascii=False, allow_nan=False, indent=2,
            ) + "\n"

            FIRST_BT_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
            _atomic_write_text(FIRST_BT_STATE_FILE, content)

        successful = update_alive_mode_wakeup_flag(False)
        set_led_heartbeat()
        return successful
    except Exception:
        return False


def reset_first_bt_connection_state() -> bool:
    """Remove completion state and enable wakeup announcements."""
    try:
        FIRST_BT_STATE_FILE.unlink(missing_ok=True)
        return update_alive_mode_wakeup_flag(True)
    except Exception:
        return False


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Inspect robot Bluetooth identity and manage first-connection state."
    )
    parser.add_argument("--bt-name", action="store_true", help="Print Bluetooth name.")
    parser.add_argument("--bt-id", action="store_true", help="Print three-digit ID.")
    parser.add_argument("--bt-mac", action="store_true", help="Print Bluetooth MAC.")
    parser.add_argument("--spoken-id", action="store_true", help="Print spaced ID digits.")
    parser.add_argument("--mark-connected", action="store_true", help="Mark first connection done.")
    parser.add_argument("--reset-first-bt", action="store_true", help="Reset state and enable announcements.")
    parser.add_argument("--max-steps", type=int, default=None, help="Ignored; micro-probe compatibility.")
    arguments = parser.parse_args(argv)

    if arguments.mark_connected and arguments.reset_first_bt:
        parser.error("--mark-connected and --reset-first-bt cannot be combined")

    successful = True
    if arguments.mark_connected:
        successful = mark_first_bt_connection_done()
    elif arguments.reset_first_bt:
        successful = reset_first_bt_connection_state()

    if arguments.bt_name:
        print(get_robot_bt_name())
    if arguments.bt_id:
        print(get_robot_bt_id())
    if arguments.bt_mac:
        print(get_robot_bt_mac())
    if arguments.spoken_id:
        print(get_robot_spoken_bt_id())

    has_action = any((
        arguments.bt_name,
        arguments.bt_id,
        arguments.bt_mac,
        arguments.spoken_id,
        arguments.mark_connected,
        arguments.reset_first_bt,
    ))
    if not has_action:
        serial = get_hardware_serial()
        summary = {
            "serial": serial,
            "bt_id": get_robot_bt_id(serial),
            "bt_mac": get_robot_bt_mac(serial),
            "spoken_id": get_robot_spoken_bt_id(serial),
            "bt_name": get_robot_bt_name(serial),
            "first_bt_connection_done": is_first_bt_connection_done(),
        }
        print(json.dumps(summary, ensure_ascii=False, allow_nan=False, sort_keys=True))

    return 0 if successful else 1


if __name__ == "__main__":
    raise SystemExit(main())
