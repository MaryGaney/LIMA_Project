#!/usr/bin/env python3
"""Patch GPT headers and selected ext4 files, then emit a sector-aligned manifest.

Designed for Python 3.10+ inside WSL Ubuntu. The image must not be mounted or
modified by another process while this script runs. GPT and ext4 modifications
are in-place; failures do not roll back changes.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path
from typing import BinaryIO, Sequence

IMAGE_PATH = Path(
    "/mnt/c/Users/gorengor/Goren/IUB/Research/Gigi/emmc/gigi_golden_work.img"
)
REPO_ROOT = Path("/mnt/c/Users/gorengor/Goren/IUB/Research/Gigi/Code/gigi")
MANIFEST_OUT = REPO_ROOT / "scratch" / "disk1_ext4_patch.json"
PARTITION1_OFFSET = 31_457_280
PARTITION2_OFFSET = 1_105_199_104
EXPECTED_IMAGE_SIZE = 36_568_723_456
BACKUP_GPT_LBA = 71_423_287
BACKUP_GPT_OFFSET = BACKUP_GPT_LBA * 512

SECTOR_SIZE = 512
GPT_HEADER_SIZE = 92
STAGING_DIR = Path("/tmp/gigi_patch_staging")
DEBUGFS_COMMANDS = Path("/tmp/debugfs_cmds.txt")
DEBUGFS_TRACE = Path("/tmp/debugfs_pwrite.log")
IO_BLOCK_SIZE = 1024 * 1024

TARGET_FILES: tuple[tuple[str, str, str], ...] = (
    (
        "src/gigi/hardware/identity.py",
        "/home/orangepi/Code/gigi/src/gigi/hardware/identity.py",
        "0100644",
    ),
    (
        "src/gigi/hardware/calibration.py",
        "/home/orangepi/Code/gigi/src/gigi/hardware/calibration.py",
        "0100644",
    ),
    (
        "src/gigi/hardware/motors.py",
        "/home/orangepi/Code/gigi/src/gigi/hardware/motors.py",
        "0100644",
    ),
    (
        "src/gigi/expression/movement.py",
        "/home/orangepi/Code/gigi/src/gigi/expression/movement.py",
        "0100644",
    ),
    (
        "src/gigi/verification/hardware/calibrate_motors.py",
        "/home/orangepi/Code/gigi/src/gigi/verification/hardware/calibrate_motors.py",
        "0100644",
    ),
    (
        "motorData_calibrated.example.json",
        "/home/orangepi/Code/gigi/motorData_calibrated.example.json",
        "0100644",
    ),
    (
        "src/gigi/activities/alive_mode/alive_mode.py",
        "/home/orangepi/Code/gigi/src/gigi/activities/alive_mode/alive_mode.py",
        "0100644",
    ),
    (
        "src/gigi/core/daemon.py",
        "/home/orangepi/Code/gigi/src/gigi/core/daemon.py",
        "0100644",
    ),
    (
        "src/gigi/core/remote_access.py",
        "/home/orangepi/Code/gigi/src/gigi/core/remote_access.py",
        "0100644",
    ),
    (
        "src/gigi/expression/speech.py",
        "/home/orangepi/Code/gigi/src/gigi/expression/speech.py",
        "0100644",
    ),
    (
        "src/gigi/cli.py",
        "/home/orangepi/Code/gigi/src/gigi/cli.py",
        "0100644",
    ),
    (
        "src/gigi/activities/__init__.py",
        "/home/orangepi/Code/gigi/src/gigi/activities/__init__.py",
        "0100644",
    ),
    (
        "src/gigi/activities/werewolf_peer/__init__.py",
        "/home/orangepi/Code/gigi/src/gigi/activities/werewolf_peer/__init__.py",
        "0100644",
    ),
    (
        "src/gigi/activities/werewolf_peer/werewolf_peer.py",
        "/home/orangepi/Code/gigi/src/gigi/activities/werewolf_peer/werewolf_peer.py",
        "0100644",
    ),
    (
        "test_screen.py",
        "/home/orangepi/Code/gigi/test_screen.py",
        "0100755",
    ),
    (
        "tools/bt_ssh.py",
        "/home/orangepi/Code/gigi/tools/bt_ssh.py",
        "0100755",
    ),
    (
        "BUG_LOG.md",
        "/home/orangepi/Code/gigi/BUG_LOG.md",
        "0100644",
    ),
    (
        "Setup/start_bluetooth_hub.sh",
        "/home/orangepi/Code/gigi/Setup/start_bluetooth_hub.sh",
        "0100755",
    ),
    (
        "Setup/bt_agent.py",
        "/home/orangepi/Code/gigi/Setup/bt_agent.py",
        "0100755",
    ),
    (
        "Setup/prepare_factory_image.sh",
        "/home/orangepi/Code/gigi/Setup/prepare_factory_image.sh",
        "0100755",
    ),
    (
        "Setup/orangepi-hardware-optimization",
        "/usr/lib/orangepi/orangepi-hardware-optimization",
        "0100755",
    ),
)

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

TRACE_PREFIX_RE = re.compile(
    r"^(?:(?:\[pid\s+(?P<bracket_pid>\d+)\]|(?P<plain_pid>\d+))\s+)?"
    r"(?P<body>.*)$"
)
PWRITE_RESULT_RE = re.compile(
    r"^(?P<syscall>pread64|pwrite64)\(.*,\s*(?P<count>\d+),"
    r"\s*(?P<offset>-?\d+)\)"
    r"\s*=\s*(?P<written>-?\d+)(?:\s.*)?$"
)
DEBUGFS_BANNER_RE = re.compile(rb"^debugfs\s+\S+\s+\([^)]+\)\s*$")


def verify_image_size() -> None:
    """Reject missing, nonregular, or incorrectly sized images."""
    info = IMAGE_PATH.stat()
    if not stat.S_ISREG(info.st_mode):
        raise RuntimeError(f"Image is not a regular file: {IMAGE_PATH}")
    if info.st_size != EXPECTED_IMAGE_SIZE:
        raise RuntimeError(
            f"Unexpected image size: {info.st_size:,}; "
            f"expected {EXPECTED_IMAGE_SIZE:,} bytes"
        )


def read_exact(stream: BinaryIO, size: int) -> bytes:
    if size < 0:
        raise ValueError("Read size must be nonnegative")
    data = stream.read(size)
    if len(data) != size:
        raise RuntimeError(
            f"Short read: expected {size} bytes, received {len(data)}"
        )
    return data


def write_all(stream: BinaryIO, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = stream.write(view)
        if written is None or written <= 0:
            raise RuntimeError("File write made no progress")
        view = view[written:]


def atomic_write_bytes(path: Path, data: bytes, mode: int = 0o600) -> None:
    """Replace a file atomically without following a destination symlink."""
    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), mode)
            write_all(stream, data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, path)
    finally:
        temporary_path.unlink(missing_ok=True)


def patch_gpt_headers() -> None:
    """Set FirstUsableLBA to 34 and recompute both GPT header checksums."""
    verify_image_size()
    patches: list[tuple[int, bytes]] = []

    with IMAGE_PATH.open("r+b") as image:
        # Validate both headers before changing either one.
        for offset in (SECTOR_SIZE, BACKUP_GPT_OFFSET):
            image.seek(offset)
            header = bytearray(read_exact(image, GPT_HEADER_SIZE))
            if header[:8] != b"EFI PART":
                raise RuntimeError(f"Invalid GPT signature at byte offset {offset}")

            header_size = struct.unpack_from("<I", header, 12)[0]
            if header_size != GPT_HEADER_SIZE:
                raise RuntimeError(
                    f"Unsupported GPT header size {header_size} at {offset}; "
                    f"expected {GPT_HEADER_SIZE}"
                )

            struct.pack_into("<Q", header, 40, 34)
            struct.pack_into("<I", header, 16, 0)
            checksum = zlib.crc32(header[:GPT_HEADER_SIZE]) & 0xFFFFFFFF
            struct.pack_into("<I", header, 16, checksum)
            patches.append((offset, bytes(header)))

        for offset, header_bytes in patches:
            image.seek(offset)
            write_all(image, header_bytes)
            image.flush()
            os.fsync(image.fileno())

        for offset, expected in patches:
            image.seek(offset)
            if read_exact(image, len(expected)) != expected:
                raise RuntimeError(f"GPT header verification failed at {offset}")


def _patch_rk3588s_dtb_i2c1(dtb_bytes: bytes) -> bytes:
    """Enable i2c@fea90000 (i2c1-m4) in-place inside rk3588s-orangepi-5-pro.dtb."""
    target_node = b"\x00\x00\x00\x01i2c@fea90000\x00\x00\x00\x00"
    node_pos = dtb_bytes.find(target_node)
    if node_pos < 0:
        raise RuntimeError("Could not locate i2c@fea90000 in rk3588s-orangepi-5-pro.dtb")

    window = bytearray(dtb_bytes[node_pos : node_pos + 360])
    old_pinctrl = b"\x00\x00\x00\x03\x00\x00\x00\x04\x00\x00\x0b\xff\x00\x00\x01\x4a"
    new_pinctrl = b"\x00\x00\x00\x03\x00\x00\x00\x04\x00\x00\x0b\xff\x00\x00\x03\x33"
    if old_pinctrl in window:
        window = window.replace(old_pinctrl, new_pinctrl, 1)
    elif new_pinctrl not in window:
        raise RuntimeError("Unexpected pinctrl-0 property in i2c@fea90000 DTB node")

    old_status = (
        b"\x00\x00\x00\x03\x00\x00\x00\x09\x00\x00\x07\x73"
        b"disabled\x00\x00\x00\x00"
    )
    new_status = (
        b"\x00\x00\x00\x03\x00\x00\x00\x05\x00\x00\x07\x73"
        b"okay\x00\x00\x00\x00\x00\x00\x00\x04"
    )
    if old_status in window:
        window = window.replace(old_status, new_status, 1)
    elif new_status not in window:
        raise RuntimeError("Unexpected status property in i2c@fea90000 DTB node")

    patched = bytearray(dtb_bytes)
    patched[node_pos : node_pos + 360] = window
    return bytes(patched)


def patch_boot_env() -> list[tuple[int, int]]:
    """Patch FAT32 /boot/orangepiEnv.txt and rk3588s-orangepi-5-pro.dtb for EDID + I2C1/I2C5."""
    verify_image_size()
    patched_intervals: list[tuple[int, int]] = []

    with IMAGE_PATH.open("r+b") as image:
        image.seek(PARTITION1_OFFSET)
        bpb = read_exact(image, SECTOR_SIZE)
        if bpb[82:90] != b"FAT32   ":
            raise RuntimeError("Partition 1 does not have a valid FAT32 BPB")

        bytes_per_sector = struct.unpack_from("<H", bpb, 11)[0]
        sectors_per_cluster = bpb[13]
        reserved_sectors = struct.unpack_from("<H", bpb, 14)[0]
        fat_count = bpb[16]
        sectors_per_fat = struct.unpack_from("<I", bpb, 36)[0]
        root_cluster = struct.unpack_from("<I", bpb, 44)[0]

        cluster_size = bytes_per_sector * sectors_per_cluster
        data_offset = PARTITION1_OFFSET + (
            reserved_sectors + fat_count * sectors_per_fat
        ) * bytes_per_sector
        root_dir_offset = data_offset + (root_cluster - 2) * cluster_size

        image.seek(root_dir_offset)
        root_dir = bytearray(read_exact(image, cluster_size))

        entry_offset: int | None = None
        file_cluster: int | None = None
        file_size: int | None = None
        for idx in range(0, len(root_dir), 32):
            entry = root_dir[idx : idx + 32]
            if entry[0] in (0, 0xE5) or entry[11] == 0x0F:
                continue
            if bytes(entry[:11]) == b"ORANGE~1TXT":
                entry_offset = idx
                cluster_hi = struct.unpack_from("<H", entry, 20)[0]
                cluster_lo = struct.unpack_from("<H", entry, 26)[0]
                file_cluster = (cluster_hi << 16) | cluster_lo
                file_size = struct.unpack_from("<I", entry, 28)[0]
                break

        if entry_offset is None or file_cluster is None or file_size is None:
            raise RuntimeError(
                "Could not locate orangepiEnv.txt (ORANGE~1TXT) in Partition 1"
            )
        if file_size <= 0 or file_size > cluster_size:
            raise RuntimeError(
                f"Unexpected orangepiEnv.txt size in Partition 1: {file_size}"
            )

        file_offset = data_offset + (file_cluster - 2) * cluster_size
        image.seek(file_offset)
        raw_cluster = read_exact(image, cluster_size)
        current_content = raw_cluster[:file_size]

        updated_content = re.sub(
            rb"^extraargs=.*video=HDMI-A-1:[^\r\n]*$",
            b"extraargs=cma=128M",
            current_content,
            flags=re.MULTILINE,
        )
        updated_content = re.sub(
            rb"^overlays=[^\r\n]*$",
            b"overlays=i2c1-m4 i2c5-m3",
            updated_content,
            flags=re.MULTILINE,
        )
        if b"video=HDMI-A-1:" in updated_content:
            raise RuntimeError(
                "Failed to strip hardcoded HDMI mode from orangepiEnv.txt"
            )
        if b"overlays=i2c1-m4 i2c5-m3" not in updated_content:
            raise RuntimeError(
                "Failed to set overlays=i2c1-m4 i2c5-m3 in orangepiEnv.txt"
            )

        new_cluster = updated_content.ljust(cluster_size, b"\x00")
        struct.pack_into("<I", root_dir, entry_offset + 28, len(updated_content))
        expected_root_dir = bytes(root_dir)

        image.seek(file_offset)
        write_all(image, new_cluster)
        image.seek(root_dir_offset)
        write_all(image, expected_root_dir)

        # Patch both copies of rk3588s-orangepi-5-pro.dtb in Partition 1
        dtb_size = 245698
        dtb_span = ((dtb_size + cluster_size - 1) // cluster_size) * cluster_size
        for dtb_cluster in (127802, 127862):
            dtb_offset = data_offset + (dtb_cluster - 2) * cluster_size
            image.seek(dtb_offset)
            raw_dtb_region = bytearray(read_exact(image, dtb_span))
            patched_dtb = _patch_rk3588s_dtb_i2c1(bytes(raw_dtb_region[:dtb_size]))
            raw_dtb_region[:dtb_size] = patched_dtb
            expected_dtb_region = bytes(raw_dtb_region)
            image.seek(dtb_offset)
            write_all(image, expected_dtb_region)
            image.seek(dtb_offset)
            if read_exact(image, dtb_span) != expected_dtb_region:
                raise RuntimeError(
                    f"Verification of rk3588s-orangepi-5-pro.dtb cluster {dtb_cluster} failed"
                )
            patched_intervals.append((dtb_offset, dtb_offset + dtb_span))

        image.flush()
        os.fsync(image.fileno())

        image.seek(file_offset)
        if read_exact(image, cluster_size) != new_cluster:
            raise RuntimeError("Verification of orangepiEnv.txt cluster failed")
        image.seek(root_dir_offset)
        if read_exact(image, cluster_size) != expected_root_dir:
            raise RuntimeError(
                "Verification of Partition 1 root directory entry failed"
            )

        patched_intervals.append((root_dir_offset, root_dir_offset + cluster_size))
        patched_intervals.append((file_offset, file_offset + cluster_size))

    return patched_intervals


def prepare_staging_directory() -> None:
    STAGING_DIR.mkdir(mode=0o700, parents=False, exist_ok=True)
    info = STAGING_DIR.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
        raise RuntimeError(
            f"Staging directory must be a real directory owned by the "
            f"current user: {STAGING_DIR}"
        )
    if info.st_mode & 0o022:
        raise RuntimeError(
            f"Staging directory must not be group/world writable: {STAGING_DIR}"
        )


def run_command(command: Sequence[str]) -> subprocess.CompletedProcess[bytes]:
    result = subprocess.run(
        list(command),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if result.returncode != 0:
        details = (result.stderr + b"\n" + result.stdout).decode(
            "utf-8", errors="replace"
        )
        raise RuntimeError(
            f"Command failed with status {result.returncode}: "
            f"{' '.join(command)}\n{details.strip()}"
        )
    return result


def normalize_ext4_superblock_timestamps() -> None:
    """Normalize primary ext4 superblock timestamps and filesystem state."""
    offset = PARTITION2_OFFSET + 1024
    timestamp = 1609459200

    with IMAGE_PATH.open("r+b") as image:
        image.seek(offset)
        superblock = bytearray(read_exact(image, 1024))
        if struct.unpack_from("<H", superblock, 0x38)[0] != 0xEF53:
            raise RuntimeError(
                f"Invalid ext4 superblock magic at byte offset {offset}"
            )

        struct.pack_into("<I", superblock, 0x2C, timestamp)
        struct.pack_into("<I", superblock, 0x30, timestamp)
        struct.pack_into("<H", superblock, 0x34, 0)
        struct.pack_into("<h", superblock, 0x36, -1)
        struct.pack_into("<H", superblock, 0x3A, 1)
        struct.pack_into("<I", superblock, 0x40, timestamp)
        struct.pack_into("<I", superblock, 0x44, 0)

        expected = bytes(superblock)
        image.seek(offset)
        write_all(image, expected)
        image.flush()
        os.fsync(image.fileno())

        image.seek(offset)
        if read_exact(image, 1024) != expected:
            raise RuntimeError(
                f"Ext4 superblock verification failed at byte offset {offset}"
            )


def inject_files_with_debugfs() -> None:
    """Stage normalized files, inject them, and verify their exact contents."""
    prepare_staging_directory()
    staged_files: list[tuple[Path, str, str, bytes]] = []

    for relative_source, ext4_path, mode in TARGET_FILES:
        source = REPO_ROOT / relative_source
        if not source.is_file():
            raise RuntimeError(f"Source file is missing or not regular: {source}")

        content = source.read_bytes()
        if (
            source.suffix.lower() in {".py", ".sh", ".md", ".json"}
            or source.name == "orangepi-hardware-optimization"
        ):
            content = content.replace(b"\r\n", b"\n")

        staged_path = STAGING_DIR / relative_source.replace("/", "__")
        atomic_write_bytes(staged_path, content)
        if staged_path.read_bytes() != content:
            raise RuntimeError(f"Staged file verification failed: {staged_path}")
        staged_files.append((staged_path, ext4_path, mode, content))

    staged_service = STAGING_DIR / "gigi-bluetooth.service"
    atomic_write_bytes(staged_service, BLUETOOTH_SERVICE_CONTENT)
    if staged_service.read_bytes() != BLUETOOTH_SERVICE_CONTENT:
        raise RuntimeError(f"Staged file verification failed: {staged_service}")
    staged_files.append(
        (
            staged_service,
            BLUETOOTH_SERVICE_PATH,
            "0100644",
            BLUETOOTH_SERVICE_CONTENT,
        )
    )

    staged_e2fsck_config = STAGING_DIR / "e2fsck.conf"
    atomic_write_bytes(staged_e2fsck_config, E2FSCK_CONFIG_CONTENT)
    if staged_e2fsck_config.read_bytes() != E2FSCK_CONFIG_CONTENT:
        raise RuntimeError(
            f"Staged file verification failed: {staged_e2fsck_config}"
        )
    staged_files.append(
        (
            staged_e2fsck_config,
            E2FSCK_CONFIG_PATH,
            "0100644",
            E2FSCK_CONFIG_CONTENT,
        )
    )

    staged_venv_activate = STAGING_DIR / "venv_activate.sh"
    atomic_write_bytes(staged_venv_activate, VENV_ACTIVATE_CONTENT)
    if staged_venv_activate.read_bytes() != VENV_ACTIVATE_CONTENT:
        raise RuntimeError(
            f"Staged file verification failed: {staged_venv_activate}"
        )
    staged_files.append(
        (
            staged_venv_activate,
            VENV_ACTIVATE_PATH,
            "0100755",
            VENV_ACTIVATE_CONTENT,
        )
    )

    alive_contents = [
        content
        for _, ext4_path, _, content in staged_files
        if ext4_path.endswith("/alive_mode.py")
    ]
    required_setting = b"ANNOUNCE_BT_ID_ON_WAKEUP: bool = True"
    if len(alive_contents) != 1 or required_setting not in alive_contents[0]:
        raise RuntimeError(
            "Staged alive_mode.py does not contain "
            "'ANNOUNCE_BT_ID_ON_WAKEUP: bool = True'"
        )

    filesystem = f"{IMAGE_PATH}?offset={PARTITION2_OFFSET}"
    werewolf_peer_directory = (
        "/home/orangepi/Code/gigi/src/gigi/activities/werewolf_peer"
    )
    dir_probe = subprocess.run(
        ["debugfs", "-R", f"stat {werewolf_peer_directory}", filesystem],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    probe_output = dir_probe.stdout + b"\n" + dir_probe.stderr
    dir_missing = b"File not found by ext2_lookup" in probe_output
    if not dir_missing and (
        dir_probe.returncode != 0 or b"Inode:" not in dir_probe.stdout
    ):
        raise RuntimeError(
            f"debugfs stat probe failed for {werewolf_peer_directory}:\n"
            f"{probe_output.decode('utf-8', errors='replace').strip()}"
        )

    scrubbed_ext4_paths = (
        "/home/orangepi/Code/gigi/Resources/config/bt_first_connection_done.json",
        "/home/orangepi/Code/gigi/motorData_calibrated.json",
        "/home/orangepi/.Xauthority",
        "/root/.Xauthority",
        "/home/orangepi/.config/autostart/display-setup.desktop",
        "/home/orangepi/set_monitor_config.sh",
        "/home/orangepi/.config/xfce4/xfconf/xfce-perchannel-xml/displays.xml",
        "/home/orangepi/.config/monitors.xml",
    )
    commands = [f"rm {path}" for path in scrubbed_ext4_paths]
    if dir_missing:
        commands.append(f"mkdir {werewolf_peer_directory}")
    commands.extend(
        (
            f"set_inode_field {werewolf_peer_directory} mode 040775",
            f"set_inode_field {werewolf_peer_directory} uid 1000",
            f"set_inode_field {werewolf_peer_directory} gid 1000",
        )
    )
    for staged_path, ext4_path, mode, _ in staged_files:
        owner_id = (
            0
            if ext4_path.startswith("/usr/")
            or ext4_path in (BLUETOOTH_SERVICE_PATH, E2FSCK_CONFIG_PATH)
            else 1000
        )
        commands.extend(
            (
                f"rm {ext4_path}",
                f"write {staged_path} {ext4_path}",
                f"set_inode_field {ext4_path} mode {mode}",
                f"set_inode_field {ext4_path} uid {owner_id}",
                f"set_inode_field {ext4_path} gid {owner_id}",
            )
        )

    commands.extend(
        (
            "stat /etc/hosts",
            "stat /etc/hostname",
            "stat /etc/machine-info",
            "stat /etc/default/apport",
            "stat /etc/bluetooth/main.conf",
            "stat /etc/orangepi-release",
            "stat /var/lib/bluetooth",
            "stat /var/lib/systemd/rfkill",
            "ls -l /etc",
            "ls -l /etc/default",
            "ls -l /etc/bluetooth",
            "ls -l /etc/systemd/system",
            "ls -l /var/lib/bluetooth",
            "ls -l /var/lib/systemd/rfkill",
            "dump /etc/hosts /dev/null",
            "dump /etc/hostname /dev/null",
            "dump /etc/default/apport /dev/null",
            "dump /etc/bluetooth/main.conf /dev/null",
            "dump /etc/orangepi-release /dev/null",
        )
    )

    atomic_write_bytes(
        DEBUGFS_COMMANDS, ("\n".join(commands) + "\n").encode("utf-8")
    )
    # Replacing the trace first prevents strace from following an old symlink.
    atomic_write_bytes(DEBUGFS_TRACE, b"")

    filesystem = f"{IMAGE_PATH}?offset={PARTITION2_OFFSET}"
    result = run_command(
        (
            "strace",
            "-f",
            "-e",
            "trace=pread64,pwrite64",
            "-o",
            str(DEBUGFS_TRACE),
            "debugfs",
            "-w",
            "-f",
            str(DEBUGFS_COMMANDS),
            filesystem,
        )
    )
    if result.stdout:
        sys.stdout.write(result.stdout.decode("utf-8", errors="replace"))
    if result.stderr:
        sys.stderr.write(result.stderr.decode("utf-8", errors="replace"))

    # debugfs can report filesystem errors while still returning exit status 0.
    # Check stderr as well as the byte-for-byte cat output.
    for staged_path, ext4_path, _, expected_content in staged_files:
        result = run_command(("debugfs", "-R", f"cat {ext4_path}", filesystem))
        unexpected_stderr = [
            line
            for line in result.stderr.splitlines()
            if line.strip() and not DEBUGFS_BANNER_RE.fullmatch(line.strip())
        ]
        if unexpected_stderr:
            diagnostic = b"\n".join(unexpected_stderr).decode(
                "utf-8", errors="replace"
            )
            raise RuntimeError(
                f"debugfs could not reliably read {ext4_path}:\n{diagnostic}"
            )
        if result.stdout != expected_content:
            raise RuntimeError(
                f"Image content differs from staged file: "
                f"{ext4_path} (staged at {staged_path})"
            )

    for scrubbed_path in scrubbed_ext4_paths:
        result = subprocess.run(
            ["debugfs", "-R", f"stat {scrubbed_path}", filesystem],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        combined = result.stdout + b"\n" + result.stderr
        if b"File not found by ext2_lookup" not in combined:
            raise RuntimeError(
                f"Scrubbed path still exists in ext4 image: {scrubbed_path}"
            )

    normalize_ext4_superblock_timestamps()

    # Persist the image before reading it to construct the manifest.
    with IMAGE_PATH.open("r+b") as image:
        os.fsync(image.fileno())


def parse_pwrite_intervals() -> list[tuple[int, int]]:
    """Parse traced reads/writes and retain prior sector-aligned image intervals."""
    intervals: list[tuple[int, int]] = []
    pending: dict[str, str] = {}

    with DEBUGFS_TRACE.open("r", encoding="utf-8", errors="replace") as trace:
        for line_number, raw_line in enumerate(trace, start=1):
            prefix = TRACE_PREFIX_RE.fullmatch(raw_line.rstrip("\r\n").strip())
            if prefix is None:
                raise RuntimeError(f"Malformed strace line {line_number}")

            pid = prefix.group("bracket_pid") or prefix.group("plain_pid") or ""
            body = prefix.group("body")

            if (
                body.startswith(("pread64(", "pwrite64("))
                and "<unfinished ...>" in body
            ):
                if pid in pending:
                    raise RuntimeError(
                        f"Duplicate unfinished pread64/pwrite64 for PID {pid!r}"
                    )
                pending[pid] = body.split("<unfinished ...>", 1)[0]
                continue

            for syscall in ("pread64", "pwrite64"):
                resumed_prefix = f"<... {syscall} resumed>"
                if body.startswith(resumed_prefix):
                    if pid not in pending:
                        raise RuntimeError(
                            f"Unmatched resumed {syscall} at line {line_number}"
                        )
                    if not pending[pid].startswith(f"{syscall}("):
                        raise RuntimeError(
                            f"Mismatched resumed {syscall} at line {line_number}"
                        )
                    body = pending.pop(pid) + body[len(resumed_prefix):]
                    break

            if not body.startswith(("pread64(", "pwrite64(")):
                continue

            match = PWRITE_RESULT_RE.fullmatch(body)
            if match is None:
                # Interrupted/restarted calls have no successful byte count.
                if re.search(r"\)\s*=\s*\?", body):
                    continue
                raise RuntimeError(
                    f"Cannot parse pread64/pwrite64 at line {line_number}: {body}"
                )

            count = int(match.group("count"))
            offset = int(match.group("offset"))
            written = int(match.group("written"))
            if written <= 0:
                continue
            if count <= 0 or written > count:
                raise RuntimeError(
                    f"Invalid {match.group('syscall')} byte counts "
                    f"at line {line_number}"
                )
            if offset < PARTITION2_OFFSET:
                continue

            # Use the requested count, including short reads and writes.
            end = offset + count
            start_aligned = (offset // SECTOR_SIZE) * SECTOR_SIZE
            end_aligned = (
                (end + SECTOR_SIZE - 1) // SECTOR_SIZE
            ) * SECTOR_SIZE
            if end_aligned > EXPECTED_IMAGE_SIZE:
                raise RuntimeError(
                    f"Traced I/O extends beyond the image at line {line_number}"
                )
            intervals.append((start_aligned, end_aligned))

    if pending:
        raise RuntimeError("Trace contains unfinished pread64/pwrite64 calls")
    if not intervals:
        raise RuntimeError(
            "No successful image pread64/pwrite64 calls were found at or beyond "
            "PARTITION2_OFFSET; refusing to emit an empty manifest"
        )

    # Include metadata written via lseek+write, outside the pread64/pwrite64 trace.
    intervals.append((PARTITION2_OFFSET, PARTITION2_OFFSET + 36864))
    intervals.append(
        (
            PARTITION2_OFFSET + 557056 * 4096,
            PARTITION2_OFFSET + 557057 * 4096,
        )
    )

    # Preserve all regions synchronized by earlier debugfs runs.
    if MANIFEST_OUT.is_file():
        with MANIFEST_OUT.open("r", encoding="utf-8") as previous_manifest:
            manifest = json.load(previous_manifest)
        if not isinstance(manifest, dict) or not isinstance(
            manifest.get("chunks"), list
        ):
            raise RuntimeError(f"Invalid existing manifest: {MANIFEST_OUT}")

        for index, chunk in enumerate(manifest["chunks"]):
            if not isinstance(chunk, dict):
                raise RuntimeError(
                    f"Invalid chunk {index} in existing manifest: {MANIFEST_OUT}"
                )
            offset = chunk.get("offset")
            size = chunk.get("size")
            if (
                type(offset) is not int
                or type(size) is not int
                or offset < 0
                or size <= 0
                or offset % SECTOR_SIZE != 0
                or size % SECTOR_SIZE != 0
                or offset + size > EXPECTED_IMAGE_SIZE
            ):
                raise RuntimeError(
                    f"Invalid interval for chunk {index} in existing manifest: "
                    f"{MANIFEST_OUT}"
                )
            intervals.append((offset, offset + size))

    intervals.extend(
        (
            (33570816, 33574912),
            (556544000, 556548096),
            (557039616, 557285376),
            (557285376, 557531136),
            (7554109440, 7554113536),
            (7557689344, 7557693440),
            (7557705728, 7557709824),
            (1110663168, 1110667264),
        )
    )

    intervals.sort()
    merged: list[tuple[int, int]] = []
    for start, end in intervals:
        if merged and start <= merged[-1][1]:
            previous_start, previous_end = merged[-1]
            merged[-1] = (previous_start, max(previous_end, end))
        else:
            merged.append((start, end))
    return merged


def hash_interval(image: BinaryIO, start: int, size: int) -> str:
    image.seek(start)
    digest = hashlib.sha256()
    remaining = size
    while remaining:
        block = read_exact(image, min(remaining, IO_BLOCK_SIZE))
        digest.update(block)
        remaining -= len(block)
    return digest.hexdigest()


def build_patch_manifest() -> None:
    """Atomically emit merged ext4 I/O regions, using bounded-memory I/O."""
    verify_image_size()
    intervals = parse_pwrite_intervals()
    MANIFEST_OUT.parent.mkdir(parents=True, exist_ok=True)

    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{MANIFEST_OUT.name}.",
        suffix=".tmp",
        dir=MANIFEST_OUT.parent,
    )
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(fd, "wb") as output, IMAGE_PATH.open("rb") as image:
            write_all(output, b'{"chunks": [\n')
            for index, (start, end) in enumerate(intervals):
                size = end - start
                digest = hash_interval(image, start, size)
                if index:
                    write_all(output, b",\n")

                metadata = json.dumps(
                    {"offset": start, "size": size, "sha256": digest},
                    separators=(",", ":"),
                )
                prefix = metadata[:-1] + ',"hex_data":"'
                write_all(output, prefix.encode("ascii"))

                image.seek(start)
                remaining = size
                verification_digest = hashlib.sha256()
                while remaining:
                    block = read_exact(image, min(remaining, IO_BLOCK_SIZE))
                    verification_digest.update(block)
                    write_all(output, block.hex().encode("ascii"))
                    remaining -= len(block)

                if verification_digest.hexdigest() != digest:
                    raise RuntimeError(
                        f"Image changed while reading interval [{start}, {end})"
                    )
                write_all(output, b'"}')

            write_all(output, b"\n]}\n")
            output.flush()
            os.fsync(output.fileno())

        os.replace(temporary_path, MANIFEST_OUT)
    finally:
        temporary_path.unlink(missing_ok=True)

    total_bytes = sum(end - start for start, end in intervals)
    print(
        f"Manifest written: {MANIFEST_OUT} "
        f"({len(intervals)} chunks, {total_bytes:,} bytes)"
    )


def parse_arguments(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Patch both GPT headers, inject thirteen repository files, a "
            "Bluetooth systemd unit and e2fsck configuration into partition 2 "
            "with debugfs, normalize ext4 superblock timestamps, and "
            "build a sector-aligned JSON manifest."
        ),
        epilog=(
            "The image must be unmounted. Changes are in-place and are not "
            "rolled back on failure. The manifest covers traced ext4 reads "
            "and writes and historical ext4 writes, not the separately "
            "patched GPT headers."
        ),
    )
    parser.add_argument(
        "--max-steps",
        type=int,
        default=None,
        help="Accepted for micro-probe compatibility; ignored.",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    parse_arguments(argv)
    try:
        for executable in ("strace", "debugfs"):
            if shutil.which(executable) is None:
                raise RuntimeError(
                    f"Required executable not found on PATH: {executable}"
                )

        verify_image_size()
        # Advisory lock prevents concurrent cooperating script invocations.
        # It cannot protect against mounts or unrelated image writers.
        with IMAGE_PATH.open("r+b") as lock_file:
            try:
                fcntl.flock(
                    lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB
                )
            except BlockingIOError as exc:
                raise RuntimeError("Another process has locked the image") from exc

            print("Step 1/3: patching GPT headers and boot environment", flush=True)
            patch_gpt_headers()
            patch_boot_env()
            print("Step 2/3: injecting and verifying files", flush=True)
            inject_files_with_debugfs()
            print("Step 3/3: building patch manifest", flush=True)
            build_patch_manifest()

        return 0
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        print(
            "Any completed image modifications remain in place; "
            "no rollback was performed.",
            file=sys.stderr,
        )
        return 1
    except KeyboardInterrupt:
        print(
            "\nInterrupted. Completed image modifications remain in place.",
            file=sys.stderr,
        )
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
