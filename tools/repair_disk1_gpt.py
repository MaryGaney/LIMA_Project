#!/usr/bin/env python3
"""Safely inspect or repair the GPT on Windows PhysicalDrive1.

Dry-run:
    python tools/repair_disk1_gpt.py

Repair (run from an elevated terminal):
    python tools/repair_disk1_gpt.py --write --confirm-device PhysicalDrive1

The backup-table byte offset is calculated from its LBA. The requested decimal
offset, 62579000320, is inconsistent with LBA 122224607 and is NOT used.
"""

from __future__ import annotations

import argparse
import ctypes
import gzip
import logging
import os
import struct
import sys
import zlib
from contextlib import ExitStack
from pathlib import Path
from typing import Any, Sequence

DEVICE = r"\\.\PhysicalDrive1"
EXPECTED_DISK_NUMBER = 1
EXPECTED_DISK_SIZE = 62_579_015_680
SECTOR_SIZE = 512
PRIMARY_SIZE = 34 * SECTOR_SIZE
ENTRY_ARRAY_SIZE = 16_384
ENTRY_ARRAY_CRC = 0x17428090
LAST_LBA = 122_224_639
FIRST_USABLE_LBA = 34
LAST_USABLE_LBA = 122_224_606
BACKUP_ENTRY_LBA = 122_224_607
BACKUP_OFFSET = BACKUP_ENTRY_LBA * SECTOR_SIZE
BACKUP_SIZE = 33 * SECTOR_SIZE
INCORRECT_REQUESTED_OFFSET = 62_579_000_320
DEFAULT_IMAGE = Path(
    r"C:\Users\gorengor\Goren\IUB\Research\Gigi\emmc"
    r"\gigi_golden_20261014.img.gz"
)
DEFAULT_LOG = Path(__file__).resolve().parents[1] / "scratch" / "inspect_emmc.log"

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
OPEN_EXISTING = 3
FILE_BEGIN = 0
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

IOCTL_STORAGE_GET_DEVICE_NUMBER = 0x002D1080
IOCTL_DISK_GET_LENGTH_INFO = 0x0007405C
IOCTL_DISK_GET_DRIVE_GEOMETRY = 0x00070000
IOCTL_DISK_UPDATE_PROPERTIES = 0x00070140
IOCTL_VOLUME_GET_VOLUME_DISK_EXTENTS = 0x00560000
FSCTL_LOCK_VOLUME = 0x00090018
FSCTL_UNLOCK_VOLUME = 0x0009001C
FSCTL_DISMOUNT_VOLUME = 0x00090020

ERROR_INVALID_FUNCTION = 1
ERROR_NO_MORE_FILES = 18
ERROR_NOT_READY = 21
ERROR_NOT_SUPPORTED = 50
ERROR_INSUFFICIENT_BUFFER = 122
ERROR_MORE_DATA = 234

LOG = logging.getLogger("repair_disk1_gpt")


class RepairError(RuntimeError):
    """A validation or safety check failed."""


class DiskExtent(ctypes.Structure):
    _fields_ = [
        ("disk_number", ctypes.c_uint32),
        ("starting_offset", ctypes.c_int64),
        ("extent_length", ctypes.c_int64),
    ]


class VolumeDiskExtents(ctypes.Structure):
    _fields_ = [
        ("count", ctypes.c_uint32),
        ("extents", DiskExtent * 1),
    ]


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RepairError(message)


def crc32(data: bytes | bytearray) -> int:
    return zlib.crc32(data) & 0xFFFFFFFF


def read_source_prefix(path: Path) -> bytearray:
    require(path.is_file(), f"Source image does not exist: {path}")
    with gzip.open(path, "rb") as source:
        data = source.read(PRIMARY_SIZE)
    require(
        len(data) == PRIMARY_SIZE,
        f"Source image is truncated: read {len(data)} of {PRIMARY_SIZE} bytes.",
    )
    LOG.info("Read %d decompressed source bytes from %s", len(data), path)
    return bytearray(data)


def validate_source(primary: bytearray) -> bytes:
    require(primary[510:512] == b"\x55\xaa", "Invalid protective MBR signature.")
    require(primary[450] == 0xEE, "MBR partition entry 1 is not protective (0xEE).")
    for index in range(1, 4):
        start = 446 + index * 16
        require(
            primary[start:start + 16] == bytes(16),
            "Hybrid/nonempty additional MBR entries are not supported.",
        )

    header = primary[512:1024]
    require(header[:8] == b"EFI PART", "Missing primary GPT signature.")
    revision, header_size, stored_crc, reserved = struct.unpack_from(
        "<IIII", header, 8
    )
    require(revision == 0x00010000, f"Unsupported GPT revision: {revision:#x}.")
    require(header_size == 92, f"Expected a 92-byte GPT header, got {header_size}.")
    require(reserved == 0, "GPT header reserved field is nonzero.")
    header_for_crc = bytearray(header[:92])
    struct.pack_into("<I", header_for_crc, 16, 0)
    require(
        crc32(header_for_crc) == stored_crc,
        "Source primary GPT header CRC is invalid.",
    )
    require(
        struct.unpack_from("<Q", header, 72)[0] == 2,
        "Source GPT partition array is not at LBA 2.",
    )
    count, entry_size, stored_array_crc = struct.unpack_from("<III", header, 80)
    require(
        count == 128 and entry_size == 128,
        f"Expected 128 entries of 128 bytes; got {count} of {entry_size}.",
    )
    entries = bytes(primary[1024:PRIMARY_SIZE])
    require(len(entries) == ENTRY_ARRAY_SIZE, "Incorrect partition-array length.")
    actual_crc = crc32(entries)
    require(
        actual_crc == ENTRY_ARRAY_CRC,
        f"Partition-array CRC is {actual_crc:#010x}, expected {ENTRY_ARRAY_CRC:#010x}.",
    )
    require(
        stored_array_crc == ENTRY_ARRAY_CRC,
        "Source GPT header does not declare the expected partition-array CRC.",
    )

    intervals: list[tuple[int, int, int]] = []
    for index in range(count):
        entry = entries[index * entry_size:(index + 1) * entry_size]
        if entry[:16] == bytes(16):
            continue
        first, last = struct.unpack_from("<QQ", entry, 32)
        require(
            FIRST_USABLE_LBA <= first <= last <= LAST_USABLE_LBA,
            f"Partition {index + 1} has out-of-range LBAs {first}..{last}.",
        )
        intervals.append((first, last, index + 1))
        LOG.info("Partition %d: LBA %d..%d", index + 1, first, last)

    intervals.sort()
    for previous, current in zip(intervals, intervals[1:]):
        require(
            previous[1] < current[0],
            f"Partitions {previous[2]} and {current[2]} overlap.",
        )
    LOG.info("Verified source GPT and partition-array CRC %08x", actual_crc)
    return entries


def patch_header(
    template: bytes | bytearray, my_lba: int, alternate_lba: int, entry_lba: int
) -> bytes:
    require(len(template) == SECTOR_SIZE, "GPT header sector must be 512 bytes.")
    header = bytearray(template)
    struct.pack_into("<Q", header, 24, my_lba)
    struct.pack_into("<Q", header, 32, alternate_lba)
    struct.pack_into("<Q", header, 40, FIRST_USABLE_LBA)
    struct.pack_into("<Q", header, 48, LAST_USABLE_LBA)
    struct.pack_into("<Q", header, 72, entry_lba)
    struct.pack_into("<I", header, 88, ENTRY_ARRAY_CRC)
    struct.pack_into("<I", header, 16, 0)
    struct.pack_into("<I", header, 16, crc32(header[:92]))
    return bytes(header)


def build_repair(source: bytearray, entries: bytes) -> tuple[bytes, bytes]:
    primary = bytearray(source)
    struct.pack_into("<I", primary, 454, 1)
    struct.pack_into("<I", primary, 458, LAST_LBA)
    template = bytes(source[512:1024])
    primary[512:1024] = patch_header(template, 1, LAST_LBA, 2)
    backup = entries + patch_header(template, LAST_LBA, 1, BACKUP_ENTRY_LBA)
    require(len(primary) == PRIMARY_SIZE, "Incorrect primary write length.")
    require(len(backup) == BACKUP_SIZE, "Incorrect backup write length.")
    require(
        (LAST_LBA + 1) * SECTOR_SIZE == EXPECTED_DISK_SIZE,
        "Internal disk-size constants are inconsistent.",
    )
    require(
        BACKUP_OFFSET + len(backup) == EXPECTED_DISK_SIZE,
        "Backup GPT does not end exactly at the disk boundary.",
    )
    verify_regions(bytes(primary), backup, bytes(primary), backup)
    return bytes(primary), backup


def verify_header(
    header: bytes, my_lba: int, alternate_lba: int, entry_lba: int
) -> None:
    require(len(header) == SECTOR_SIZE, "Read-back GPT header is incomplete.")
    require(header[:8] == b"EFI PART", "Read-back GPT signature is invalid.")
    expected_fields: tuple[tuple[int, str, int, str], ...] = (
        (8, "<I", 0x00010000, "Revision"),
        (12, "<I", 92, "HeaderSize"),
        (20, "<I", 0, "Reserved"),
        (24, "<Q", my_lba, "MyLBA"),
        (32, "<Q", alternate_lba, "AlternateLBA"),
        (40, "<Q", FIRST_USABLE_LBA, "FirstUsableLBA"),
        (48, "<Q", LAST_USABLE_LBA, "LastUsableLBA"),
        (72, "<Q", entry_lba, "PartitionEntryLBA"),
        (80, "<I", 128, "NumberOfPartitionEntries"),
        (84, "<I", 128, "SizeOfPartitionEntry"),
        (88, "<I", ENTRY_ARRAY_CRC, "PartitionEntryCRC32"),
    )
    for offset, fmt, expected, name in expected_fields:
        actual = struct.unpack_from(fmt, header, offset)[0]
        require(actual == expected, f"{name}: got {actual}, expected {expected}.")
    stored_crc = struct.unpack_from("<I", header, 16)[0]
    check = bytearray(header[:92])
    struct.pack_into("<I", check, 16, 0)
    require(crc32(check) == stored_crc, f"GPT header at LBA {my_lba} has bad CRC.")
    LOG.info("Verified GPT header at LBA %d, CRC %08x", my_lba, stored_crc)


def verify_regions(
    primary: bytes, backup: bytes, expected_primary: bytes, expected_backup: bytes
) -> None:
    require(primary == expected_primary, "Primary region differs from expected bytes.")
    require(backup == expected_backup, "Backup region differs from expected bytes.")
    require(primary[510:512] == b"\x55\xaa", "Read-back MBR signature is invalid.")
    require(primary[450] == 0xEE, "Read-back protective partition type is invalid.")
    require(struct.unpack_from("<I", primary, 454)[0] == 1, "Bad MBR start LBA.")
    require(
        struct.unpack_from("<I", primary, 458)[0] == LAST_LBA,
        "Bad MBR sector count.",
    )
    require(
        crc32(primary[1024:]) == ENTRY_ARRAY_CRC,
        "Primary partition-array CRC is invalid.",
    )
    require(
        crc32(backup[:ENTRY_ARRAY_SIZE]) == ENTRY_ARRAY_CRC,
        "Backup partition-array CRC is invalid.",
    )
    verify_header(primary[512:1024], 1, LAST_LBA, 2)
    verify_header(backup[ENTRY_ARRAY_SIZE:], LAST_LBA, 1, BACKUP_ENTRY_LBA)


class WindowsAPI:
    def __init__(self) -> None:
        require(os.name == "nt", "This script requires Windows.")
        self.dll: Any = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = ctypes.c_void_p
        pointer = ctypes.c_void_p
        dword = ctypes.c_uint32
        boolean = ctypes.c_int
        self.create_file = self.bind(
            "CreateFileW",
            [ctypes.c_wchar_p, dword, dword, pointer, dword, dword, handle],
            handle,
        )
        self.close_handle = self.bind("CloseHandle", [handle], boolean)
        self.device_io_control = self.bind(
            "DeviceIoControl",
            [handle, dword, pointer, dword, pointer, dword,
             ctypes.POINTER(dword), pointer],
            boolean,
        )
        self.set_file_pointer = self.bind(
            "SetFilePointerEx",
            [handle, ctypes.c_int64, ctypes.POINTER(ctypes.c_int64), dword],
            boolean,
        )
        self.read_file = self.bind(
            "ReadFile", [handle, pointer, dword, ctypes.POINTER(dword), pointer],
            boolean,
        )
        self.write_file = self.bind(
            "WriteFile", [handle, pointer, dword, ctypes.POINTER(dword), pointer],
            boolean,
        )
        self.flush_file = self.bind("FlushFileBuffers", [handle], boolean)
        self.find_first_volume = self.bind(
            "FindFirstVolumeW", [ctypes.c_wchar_p, dword], handle
        )
        self.find_next_volume = self.bind(
            "FindNextVolumeW", [handle, ctypes.c_wchar_p, dword], boolean
        )
        self.find_volume_close = self.bind("FindVolumeClose", [handle], boolean)

    def bind(self, name: str, args: list[Any], result: Any) -> Any:
        function = getattr(self.dll, name)
        function.argtypes = args
        function.restype = result
        return function

    @staticmethod
    def error(operation: str) -> OSError:
        code = ctypes.get_last_error()
        return OSError(code, f"{operation}: {ctypes.FormatError(code).strip()}")

    def open(self, path: str, writable: bool) -> int:
        access = GENERIC_READ | (GENERIC_WRITE if writable else 0)
        value = self.create_file(
            path, access, FILE_SHARE_READ | FILE_SHARE_WRITE,
            None, OPEN_EXISTING, 0, None,
        )
        if value is None or value == INVALID_HANDLE_VALUE:
            raise self.error(f"CreateFileW({path})")
        return int(value)

    def close(self, handle: int) -> None:
        if not self.close_handle(handle):
            LOG.error("CloseHandle failed: %s", self.error("CloseHandle"))

    def ioctl(self, handle: int, code: int, output_size: int = 0) -> bytes:
        require(0 <= output_size <= 16 * 1024 * 1024, "Invalid IOCTL buffer size.")
        output = ctypes.create_string_buffer(output_size) if output_size else None
        returned = ctypes.c_uint32()
        if not self.device_io_control(
            handle, code, None, 0, output, output_size, ctypes.byref(returned), None
        ):
            raise self.error(f"DeviceIoControl({code:#010x})")
        require(returned.value <= output_size, "IOCTL returned an invalid byte count.")
        return b"" if output is None else output.raw[:returned.value]

    def seek(self, handle: int, offset: int) -> None:
        require(0 <= offset <= EXPECTED_DISK_SIZE, "Invalid raw disk offset.")
        position = ctypes.c_int64()
        if not self.set_file_pointer(
            handle, offset, ctypes.byref(position), FILE_BEGIN
        ):
            raise self.error(f"SetFilePointerEx({offset})")
        require(position.value == offset, "Raw disk seek reached the wrong offset.")

    def read(self, handle: int, offset: int, size: int) -> bytes:
        require(
            offset % SECTOR_SIZE == 0
            and size > 0
            and size % SECTOR_SIZE == 0
            and offset + size <= EXPECTED_DISK_SIZE,
            "Invalid raw disk read range.",
        )
        self.seek(handle, offset)
        buffer = ctypes.create_string_buffer(size)
        returned = ctypes.c_uint32()
        if not self.read_file(handle, buffer, size, ctypes.byref(returned), None):
            raise self.error(f"ReadFile(offset={offset}, size={size})")
        require(returned.value == size, f"Short disk read at byte {offset}.")
        return buffer.raw

    def write(self, handle: int, offset: int, data: bytes) -> None:
        require(
            offset % SECTOR_SIZE == 0
            and len(data) > 0
            and len(data) % SECTOR_SIZE == 0
            and offset + len(data) <= EXPECTED_DISK_SIZE,
            "Invalid raw disk write range.",
        )
        self.seek(handle, offset)
        buffer = ctypes.create_string_buffer(data, len(data))
        returned = ctypes.c_uint32()
        if not self.write_file(
            handle, buffer, len(data), ctypes.byref(returned), None
        ):
            raise self.error(f"WriteFile(offset={offset}, size={len(data)})")
        require(returned.value == len(data), f"Short disk write at byte {offset}.")
        LOG.info("Wrote %d bytes at byte offset %d", len(data), offset)

    def flush(self, handle: int) -> None:
        if not self.flush_file(handle):
            raise self.error("FlushFileBuffers")
        LOG.info("Flushed disk buffers")

    def volume_names(self) -> list[str]:
        buffer = ctypes.create_unicode_buffer(1024)
        search = self.find_first_volume(buffer, len(buffer))
        if search is None or search == INVALID_HANDLE_VALUE:
            if ctypes.get_last_error() == ERROR_NO_MORE_FILES:
                return []
            raise self.error("FindFirstVolumeW")
        names: list[str] = []
        try:
            while True:
                names.append(buffer.value)
                if not self.find_next_volume(search, buffer, len(buffer)):
                    if ctypes.get_last_error() == ERROR_NO_MORE_FILES:
                        break
                    raise self.error("FindNextVolumeW")
        finally:
            if not self.find_volume_close(search):
                LOG.error("FindVolumeClose failed: %s", self.error("FindVolumeClose"))
        return names

    def extent_disk_numbers(self, handle: int) -> set[int]:
        size = 1024
        while True:
            try:
                data = self.ioctl(handle, IOCTL_VOLUME_GET_VOLUME_DISK_EXTENTS, size)
                break
            except OSError as exc:
                if exc.errno not in (ERROR_MORE_DATA, ERROR_INSUFFICIENT_BUFFER):
                    raise
                size *= 2
                require(size <= 16 * 1024 * 1024, "Excessively large volume extent list.")
        require(len(data) >= 4, "Truncated volume extent count.")
        count = struct.unpack_from("<I", data)[0]
        require(count > 0, "Volume has no disk extents.")
        offset = VolumeDiskExtents.extents.offset
        stride = ctypes.sizeof(DiskExtent)
        require(
            offset + count * stride <= len(data),
            "Truncated volume disk extent list.",
        )
        numbers: set[int] = set()
        for index in range(count):
            start = offset + index * stride
            extent = DiskExtent.from_buffer_copy(data[start:start + stride])
            require(
                extent.starting_offset >= 0 and extent.extent_length > 0,
                "Invalid volume disk extent.",
            )
            numbers.add(int(extent.disk_number))
        return numbers


def verify_device(api: WindowsAPI, handle: int) -> None:
    require(
        DEVICE.casefold() == r"\\.\PhysicalDrive1".casefold(),
        "Refusing any device other than PhysicalDrive1.",
    )
    number_data = api.ioctl(handle, IOCTL_STORAGE_GET_DEVICE_NUMBER, 12)
    require(len(number_data) == 12, "Incomplete storage device-number response.")
    device_type, disk_number, partition_number = struct.unpack("<III", number_data)
    require(device_type == 7, f"Device is not FILE_DEVICE_DISK: {device_type}.")
    require(
        disk_number == EXPECTED_DISK_NUMBER and disk_number != 0,
        f"Refusing disk number {disk_number}; PhysicalDrive0 must never be written.",
    )
    require(
        partition_number in (0, 0xFFFFFFFF),
        "Handle does not identify an entire physical disk.",
    )

    length_data = api.ioctl(handle, IOCTL_DISK_GET_LENGTH_INFO, 8)
    require(len(length_data) == 8, "Incomplete disk-length response.")
    disk_size = struct.unpack("<q", length_data)[0]
    require(
        disk_size == EXPECTED_DISK_SIZE,
        f"Disk size is {disk_size}; expected exactly {EXPECTED_DISK_SIZE} bytes.",
    )
    geometry = api.ioctl(handle, IOCTL_DISK_GET_DRIVE_GEOMETRY, 24)
    require(len(geometry) >= 24, "Incomplete disk-geometry response.")
    sector_size = struct.unpack_from("<I", geometry, 20)[0]
    require(
        sector_size == SECTOR_SIZE,
        f"Unsupported logical sector size: {sector_size}; expected 512.",
    )
    LOG.info(
        "Verified %s: disk number=%d, partition number=%d, bytes=%d, logical sector=%d",
        DEVICE, disk_number, partition_number, disk_size, sector_size,
    )


def unlock_and_close(api: WindowsAPI, handle: int, name: str) -> None:
    try:
        api.ioctl(handle, FSCTL_UNLOCK_VOLUME)
        LOG.info("Unlocked volume %s", name)
    except OSError:
        LOG.exception("Failed to unlock volume %s", name)
    finally:
        api.close(handle)


def lock_target_volumes(api: WindowsAPI, stack: ExitStack) -> None:
    targets: list[str] = []
    for name in api.volume_names():
        path = name.rstrip("\\")
        try:
            handle = api.open(path, writable=False)
        except OSError as exc:
            LOG.warning("Skipping unopenable volume %s: %s", name, exc)
            continue
        try:
            try:
                numbers = api.extent_disk_numbers(handle)
            except OSError as exc:
                if exc.errno in (
                    ERROR_INVALID_FUNCTION, ERROR_NOT_SUPPORTED, ERROR_NOT_READY
                ):
                    LOG.warning("Skipping non-queryable volume %s: %s", name, exc)
                    continue
                raise
            if EXPECTED_DISK_NUMBER in numbers:
                require(
                    numbers == {EXPECTED_DISK_NUMBER},
                    f"Refusing multi-disk volume {name}: disks {sorted(numbers)}.",
                )
                targets.append(name)
        finally:
            api.close(handle)

    for name in targets:
        handle = api.open(name.rstrip("\\"), writable=True)
        try:
            require(
                api.extent_disk_numbers(handle) == {EXPECTED_DISK_NUMBER},
                f"Volume mapping changed before locking: {name}.",
            )
            try:
                api.ioctl(handle, FSCTL_LOCK_VOLUME)
            except OSError as exc:
                if exc.errno in (
                    ERROR_INVALID_FUNCTION, ERROR_NOT_SUPPORTED, ERROR_NOT_READY
                ):
                    LOG.warning(
                        "Skipping unsupported volume lock for %s: %s", name, exc
                    )
                    api.close(handle)
                    continue
                raise
        except BaseException:
            api.close(handle)
            raise
        stack.callback(unlock_and_close, api, handle, name)
        LOG.info("Locked volume %s", name)
        try:
            api.ioctl(handle, FSCTL_DISMOUNT_VOLUME)
        except OSError as exc:
            if exc.errno in (
                ERROR_INVALID_FUNCTION, ERROR_NOT_SUPPORTED, ERROR_NOT_READY
            ):
                LOG.warning(
                    "Skipping unsupported volume dismount for %s: %s", name, exc
                )
                continue
            raise
        LOG.info("Dismounted volume %s", name)

    LOG.info("Processed %d target volumes", len(targets))


def save_original_regions(
    log_path: Path, primary: bytes, backup: bytes
) -> None:
    """Create exclusive pre-repair backups; never overwrite an earlier backup."""
    base = log_path.parent
    prefix = f"disk1_pre_repair_{os.getpid()}_{os.urandom(8).hex()}"
    for suffix, data in (("primary.bin", primary), ("backup.bin", backup)):
        path = base / f"{prefix}_{suffix}"
        with path.open("xb") as output:
            written = output.write(data)
            require(written == len(data), f"Short backup-file write: {path}.")
            output.flush()
            os.fsync(output.fileno())
        LOG.info("Saved %d original bytes to %s", len(data), path)


def run(args: argparse.Namespace) -> None:
    require(os.name == "nt", "This script can only run on Windows.")
    require(
        not args.write or args.confirm_device == "PhysicalDrive1",
        "Writing requires --confirm-device PhysicalDrive1.",
    )
    LOG.info("Mode: %s; fixed target: %s", "WRITE" if args.write else "DRY RUN", DEVICE)
    LOG.warning(
        "Using calculated backup offset %d = %d * %d. "
        "Requested decimal offset %d is incorrect by %d bytes.",
        BACKUP_OFFSET, BACKUP_ENTRY_LBA, SECTOR_SIZE,
        INCORRECT_REQUESTED_OFFSET, INCORRECT_REQUESTED_OFFSET - BACKUP_OFFSET,
    )

    source = read_source_prefix(args.image)
    entries = validate_source(source)
    primary, backup = build_repair(source, entries)
    api = WindowsAPI()

    with ExitStack() as stack:
        disk = api.open(DEVICE, writable=args.write)
        stack.callback(api.close, disk)
        verify_device(api, disk)

        if not args.write:
            old_primary = api.read(disk, 0, PRIMARY_SIZE)
            old_backup = api.read(disk, BACKUP_OFFSET, BACKUP_SIZE)
            LOG.info("Primary region already matches: %s", old_primary == primary)
            LOG.info("Backup region already matches: %s", old_backup == backup)
            LOG.info(
                "Dry run complete. No writes, volume locks, or dismounts performed."
            )
            return

        LOG.warning(
            "Repair will dismount target volumes and overwrite both GPT regions. "
            "Ensure the image is correct and important data is backed up."
        )
        lock_target_volumes(api, stack)
        verify_device(api, disk)
        old_primary = api.read(disk, 0, PRIMARY_SIZE)
        old_backup = api.read(disk, BACKUP_OFFSET, BACKUP_SIZE)
        save_original_regions(args.log, old_primary, old_backup)

        write_started = False
        try:
            write_started = True
            api.write(disk, 0, primary)
            api.write(disk, BACKUP_OFFSET, backup)
            api.flush(disk)
            read_primary = api.read(disk, 0, PRIMARY_SIZE)
            read_backup = api.read(disk, BACKUP_OFFSET, BACKUP_SIZE)
            verify_regions(read_primary, read_backup, primary, backup)
            LOG.info("Both complete GPT regions match; all header fields and CRCs verified.")
        except BaseException:
            if write_started:
                LOG.critical(
                    "A write was attempted but repair did not finish successfully. "
                    "The disk may contain a partially repaired GPT. "
                    "Original region backups were saved; no automatic rollback attempted."
                )
                try:
                    api.flush(disk)
                except OSError:
                    LOG.exception("Additional flush after repair failure failed")
            raise

        try:
            api.ioctl(disk, IOCTL_DISK_UPDATE_PROPERTIES)
            LOG.info("IOCTL_DISK_UPDATE_PROPERTIES succeeded")
        except OSError:
            LOG.exception(
                "GPT repair is verified, but Windows could not refresh disk properties. "
                "Rescan disks or reconnect the device after this script exits."
            )

    LOG.info("Repair completed successfully; target volume locks released.")


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Verify and optionally repair GPT metadata on PhysicalDrive1 only. "
            "Defaults to a non-writing dry run."
        )
    )
    parser.add_argument("--image", type=Path, default=DEFAULT_IMAGE)
    parser.add_argument("--log", type=Path, default=DEFAULT_LOG)
    parser.add_argument(
        "--write", action="store_true",
        help="Enable destructive GPT writes; requires elevation and confirmation.",
    )
    parser.add_argument(
        "--confirm-device", choices=["PhysicalDrive1"],
        help="Required with --write: --confirm-device PhysicalDrive1.",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        args.log.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(args.log, mode="a", encoding="utf-8")
        console_handler = logging.StreamHandler(sys.stderr)
        formatter = logging.Formatter(
            "%(asctime)s %(levelname)s [%(process)d] %(message)s"
        )
        for handler in (file_handler, console_handler):
            handler.setFormatter(formatter)
        LOG.setLevel(logging.INFO)
        LOG.propagate = False
        LOG.handlers.clear()
        LOG.addHandler(file_handler)
        LOG.addHandler(console_handler)
    except (OSError, ValueError) as exc:
        print(f"Cannot initialize required log: {exc}", file=sys.stderr)
        return 1

    try:
        LOG.info("========== GPT repair session started ==========")
        run(args)
        return 0
    except KeyboardInterrupt:
        LOG.exception("Interrupted; review the log before any further disk operations.")
        return 130
    except Exception:
        LOG.exception("Repair aborted.")
        return 1
    finally:
        LOG.info("========== GPT repair session ended ==========")
        logging.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
