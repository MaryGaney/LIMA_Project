#!/usr/bin/env python3
"""Read-only diagnostics for Windows PhysicalDrive1.

Run from an elevated command prompt:
    python tools/inspect_disk1.py

The default report is written to scratch/inspect_emmc.log relative to the
repository root, and to stdout. No writes are made to the physical drive.
"""

from __future__ import annotations

import argparse
import ctypes
import logging
import os
import struct
import sys
import uuid
import zlib
from ctypes import wintypes
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from types import TracebackType
from typing import Optional, Sequence


DEVICE = r"\\.\PhysicalDrive1"
SECTOR_SIZE = 512
SAMPLE_SIZE = 4096
PARTITION2_START_OFFSET = 1105199104
PARTITION2_END_SAMPLE_OFFSET = 36567670784
BACKUP_LOCATIONS = (
    (71423287, 36568722944),
    (122224639, 62579015168),
)
MAX_FILE_OFFSET = (1 << 63) - 1

GENERIC_READ = 0x80000000
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
OPEN_EXISTING = 3
FILE_BEGIN = 0
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


@dataclass(frozen=True)
class Partition:
    number: int
    type_guid: uuid.UUID
    unique_guid: uuid.UUID
    first_lba: int
    last_lba: int
    attributes: int
    name: str

    @property
    def is_used(self) -> bool:
        return self.type_guid.int != 0


@dataclass(frozen=True)
class GPTHeader:
    my_lba: int
    alternate_lba: int
    first_usable_lba: int
    last_usable_lba: int
    entry_lba: int
    entry_count: int
    entry_size: int
    entries_crc32: int


class PhysicalDrive:
    """Synchronous, read-only access through Windows kernel32."""

    def __init__(self, path: str) -> None:
        if os.name != "nt":
            raise OSError("This script requires Windows.")
        self.path = path
        self._handle: Optional[int] = None
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        self._create_file = self._kernel32.CreateFileW
        self._create_file.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        ]
        self._create_file.restype = wintypes.HANDLE

        self._seek = self._kernel32.SetFilePointerEx
        self._seek.argtypes = [
            wintypes.HANDLE,
            ctypes.c_longlong,
            ctypes.POINTER(ctypes.c_longlong),
            wintypes.DWORD,
        ]
        self._seek.restype = wintypes.BOOL

        self._read_file = self._kernel32.ReadFile
        self._read_file.argtypes = [
            wintypes.HANDLE,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
            ctypes.c_void_p,
        ]
        self._read_file.restype = wintypes.BOOL

        self._close_handle = self._kernel32.CloseHandle
        self._close_handle.argtypes = [wintypes.HANDLE]
        self._close_handle.restype = wintypes.BOOL

    def __enter__(self) -> PhysicalDrive:
        handle = self._create_file(
            self.path,
            GENERIC_READ,
            FILE_SHARE_READ | FILE_SHARE_WRITE,
            None,
            OPEN_EXISTING,
            0,
            None,
        )
        if handle is None or handle == INVALID_HANDLE_VALUE:
            raise ctypes.WinError(ctypes.get_last_error())
        self._handle = int(handle)
        return self

    def __exit__(
        self,
        exc_type: Optional[type[BaseException]],
        exc_value: Optional[BaseException],
        traceback: Optional[TracebackType],
    ) -> None:
        handle = self._handle
        self._handle = None
        if handle is not None and not self._close_handle(handle):
            error = ctypes.WinError(ctypes.get_last_error())
            if exc_type is None:
                raise error
            logging.getLogger("inspect_disk1").error(
                "CloseHandle failed during error cleanup: %s", error
            )

    def read_at(self, offset: int, length: int) -> bytes:
        if isinstance(offset, bool) or not isinstance(offset, int):
            raise TypeError("Offset must be an integer.")
        if isinstance(length, bool) or not isinstance(length, int):
            raise TypeError("Length must be an integer.")
        if offset < 0 or offset > MAX_FILE_OFFSET:
            raise ValueError("Offset is outside the signed 64-bit seek range.")
        if length <= 0 or length > 0xFFFFFFFF:
            raise ValueError("Read length must be between 1 and 2**32 - 1.")
        if offset + length - 1 > MAX_FILE_OFFSET:
            raise ValueError("Read extends beyond the signed 64-bit seek range.")
        if self._handle is None:
            raise RuntimeError("Physical drive is not open.")

        position = ctypes.c_longlong()
        if not self._seek(
            self._handle, ctypes.c_longlong(offset), ctypes.byref(position), FILE_BEGIN
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        if position.value != offset:
            raise OSError(f"Seek requested {offset}, returned {position.value}.")

        buffer = ctypes.create_string_buffer(length)
        received = wintypes.DWORD()
        if not self._read_file(
            self._handle, buffer, length, ctypes.byref(received), None
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        if received.value > length:
            raise OSError("ReadFile returned an impossible byte count.")
        return buffer.raw[: received.value]


class Inspector:
    def __init__(self, drive: PhysicalDrive, logger: logging.Logger) -> None:
        self.drive = drive
        self.log = logger
        self.read_failures = 0

    def read(self, label: str, offset: int, length: int) -> Optional[bytes]:
        self.log.info(
            "%s: SetFilePointerEx offset=%d (0x%X), ReadFile length=%d",
            label, offset, offset, length,
        )
        try:
            data = self.drive.read_at(offset, length)
        except (OSError, ValueError) as error:
            self.read_failures += 1
            self.log.error("%s: read failed: %s", label, error)
            return None
        if len(data) != length:
            self.read_failures += 1
            self.log.error(
                "%s: short read: requested=%d, received=%d",
                label, length, len(data),
            )
        else:
            self.log.info("%s: received %d bytes", label, len(data))
        return data

    def report_mbr(self, data: bytes) -> None:
        self.log.info("\n=== Protective MBR ===")
        if len(data) < SECTOR_SIZE:
            self.log.error("Sector 0 is incomplete; cannot parse MBR.")
            return
        signature = data[510:512]
        self.log.info(
            "MBR signature=%s; valid=%s", signature.hex(" "), signature == b"\x55\xaa"
        )
        protective = False
        for index in range(4):
            entry = data[446 + index * 16:462 + index * 16]
            status, first_chs, kind, last_chs, start, count = struct.unpack(
                "<B3sB3sII", entry
            )
            protective |= kind == 0xEE
            self.log.info(
                "MBR entry %d: status=0x%02X type=0x%02X start_LBA=%d "
                "sector_count=%d end_LBA=%s first_CHS=%s last_CHS=%s",
                index + 1, status, kind, start, count,
                str(start + count - 1) if count else "N/A (empty)",
                first_chs.hex(), last_chs.hex(),
            )
        self.log.info("Protective partition (type 0xEE) present=%s", protective)

    def report_gpt(
        self, sector: bytes, label: str, expected_lba: int
    ) -> Optional[GPTHeader]:
        self.log.info("\n=== %s ===", label)
        if len(sector) < 8:
            self.log.error("Not enough bytes to inspect GPT signature.")
            return None
        self.log.info("Signature=%r; EFI PART present=%s", sector[:8], sector[:8] == b"EFI PART")
        if sector[:8] != b"EFI PART":
            self.log.info("First 64 bytes: %s", sector[:64].hex(" "))
            return None
        if len(sector) < 92:
            self.log.error("GPT header is truncated.")
            return None

        (
            signature, revision, header_size, stored_crc, reserved,
            my_lba, alternate_lba, first_usable, last_usable, disk_guid,
            entry_lba, entry_count, entry_size, entries_crc,
        ) = struct.unpack_from("<8sIIIIQQQQ16sQIII", sector)

        self.log.info(
            "Revision=0x%08X HeaderSize=%d Reserved=0x%08X",
            revision, header_size, reserved,
        )
        self.log.info(
            "MyLBA=%d AlternateLBA=%d FirstUsableLBA=%d LastUsableLBA=%d",
            my_lba, alternate_lba, first_usable, last_usable,
        )
        self.log.info("MyLBA matches inspected location=%s", my_lba == expected_lba)
        self.log.info("Disk GUID=%s", uuid.UUID(bytes_le=disk_guid))
        self.log.info(
            "PartitionEntryLBA=%d NumberOfPartitionEntries=%d "
            "SizeOfPartitionEntry=%d PartitionEntryArrayCRC32=0x%08X",
            entry_lba, entry_count, entry_size, entries_crc,
        )

        if not 92 <= header_size <= min(len(sector), SECTOR_SIZE):
            self.log.error("Invalid GPT header size; header CRC cannot be verified.")
            return None
        crc_data = bytearray(sector[:header_size])
        crc_data[16:20] = b"\x00" * 4
        calculated_crc = zlib.crc32(crc_data) & 0xFFFFFFFF
        self.log.info(
            "Header CRC32: stored=0x%08X calculated=0x%08X valid=%s",
            stored_crc, calculated_crc, stored_crc == calculated_crc,
        )
        if first_usable > last_usable:
            self.log.warning("GPT usable-LBA range is reversed.")
        if entry_count == 0 or entry_size < 128 or entry_size % 128 != 0:
            self.log.error("Invalid GPT partition-entry count or size.")
            return None
        return GPTHeader(
            my_lba, alternate_lba, first_usable, last_usable,
            entry_lba, entry_count, entry_size, entries_crc,
        )

    def report_partitions(
        self, initial: bytes, header: GPTHeader
    ) -> dict[int, Partition]:
        self.log.info("\n=== Primary GPT partition entries ===")
        start = header.entry_lba * SECTOR_SIZE
        array_length = header.entry_count * header.entry_size
        if start <= len(initial) and array_length <= len(initial) - start:
            calculated = zlib.crc32(initial[start:start + array_length]) & 0xFFFFFFFF
            self.log.info(
                "Entry-array CRC32: stored=0x%08X calculated=0x%08X valid=%s",
                header.entries_crc32, calculated, header.entries_crc32 == calculated,
            )
        else:
            self.log.warning("Complete GPT entry array is not contained in sectors 0..64.")

        result: dict[int, Partition] = {}
        for number in (1, 2):
            if number > header.entry_count:
                self.log.warning("Partition %d has no entry in this GPT.", number)
                continue
            offset = start + (number - 1) * header.entry_size
            if offset > len(initial) or 128 > len(initial) - offset:
                self.log.warning(
                    "Partition %d entry is outside the successfully read sectors.", number
                )
                continue
            type_bytes, unique_bytes, first, last, attributes, name_bytes = (
                struct.unpack_from("<16s16sQQQ72s", initial, offset)
            )
            partition = Partition(
                number,
                uuid.UUID(bytes_le=type_bytes),
                uuid.UUID(bytes_le=unique_bytes),
                first, last, attributes,
                name_bytes.decode("utf-16-le", errors="replace").split("\x00", 1)[0],
            )
            result[number] = partition
            self.log.info(
                "Partition %d: used=%s start_LBA=%d end_LBA=%d "
                "type_GUID=%s unique_GUID=%s attributes=0x%016X name=%r",
                number, partition.is_used, first, last,
                partition.type_guid, partition.unique_guid,
                attributes, partition.name,
            )
            if partition.is_used and last >= first:
                self.log.info(
                    "Partition %d: start_byte=%d end_byte_exclusive=%d size_bytes=%d",
                    number, first * SECTOR_SIZE, (last + 1) * SECTOR_SIZE,
                    (last - first + 1) * SECTOR_SIZE,
                )
                if first < header.first_usable_lba or last > header.last_usable_lba:
                    self.log.warning("Partition %d extends outside GPT usable LBAs.", number)
            elif partition.is_used:
                self.log.warning("Partition %d has a reversed LBA range.", number)
        return result

    def report_superblock(self) -> None:
        self.log.info("\n=== Partition 2 ext4 superblock ===")
        self.log.info(
            "Requested superblock byte=%d; read aligned byte=%d and slice [1024:2048]",
            PARTITION2_START_OFFSET + 1024, PARTITION2_START_OFFSET,
        )
        data = self.read("ext4 aligned block", PARTITION2_START_OFFSET, SAMPLE_SIZE)
        if data is None or len(data) < 2048:
            self.log.error("Insufficient data for the 1024-byte ext4 superblock.")
            return
        sb = data[1024:2048]
        fields = (
            ("s_inodes_count", 0x00, "I"),
            ("s_blocks_count_lo", 0x04, "I"),
            ("s_free_blocks_count_lo", 0x0C, "I"),
            ("s_mtime", 0x2C, "I"),
            ("s_wtime", 0x30, "I"),
            ("s_mnt_count", 0x34, "H"),
            ("s_magic", 0x38, "H"),
            ("s_state", 0x3A, "H"),
            ("s_errors", 0x3C, "H"),
            ("s_lastcheck", 0x40, "I"),
            ("s_error_count", 0x194, "I"),
            ("s_first_error_time", 0x198, "I"),
            ("s_last_error_time", 0x1CC, "I"),
        )
        timestamp_fields = {
            "s_mtime", "s_wtime", "s_lastcheck",
            "s_first_error_time", "s_last_error_time",
        }
        values: dict[str, int] = {}
        for name, offset, fmt in fields:
            value = int(struct.unpack_from("<" + fmt, sb, offset)[0])
            values[name] = value
            suffix = ""
            if name in timestamp_fields:
                try:
                    formatted = datetime.fromtimestamp(value).isoformat(sep=" ")
                    suffix = f"; local time={formatted}"
                    if value == 0:
                        suffix += "; zero/unset timestamp"
                except (OverflowError, OSError, ValueError) as error:
                    suffix = f"; timestamp conversion failed: {error}"
            self.log.info("%s [0x%03X]=%d (0x%X)%s", name, offset, value, value, suffix)

        self.log.info("ext4 magic valid=%s (expected 0xEF53)", values["s_magic"] == 0xEF53)
        self.log.info(
            "s_state flags: clean=%s errors=%s orphan_recovery=%s",
            bool(values["s_state"] & 1),
            bool(values["s_state"] & 2),
            bool(values["s_state"] & 4),
        )
        error_modes = {1: "continue", 2: "remount read-only", 3: "panic"}
        self.log.info("s_errors meaning=%s", error_modes.get(values["s_errors"], "unknown"))
        self.log.info("s_uuid [0x068]=%s", uuid.UUID(bytes=sb[0x68:0x78]))
        for name, offset, size in (
            ("s_volume_name", 0x78, 16),
            ("s_last_mounted", 0x88, 64),
            ("s_first_error_func", 0x1A8, 32),
            ("s_last_error_func", 0x1DC, 32),
        ):
            raw = sb[offset:offset + size]
            text = raw.split(b"\x00", 1)[0].decode("utf-8", errors="replace")
            self.log.info("%s [0x%03X]=%r; raw=%s", name, offset, text, raw.hex())
        self.log.info(
            "Block counts above are low 32-bit fields only; "
            "they are not necessarily complete 64-bit filesystem counts."
        )

    def sample(self, label: str, offset: int) -> None:
        data = self.read(label, offset, SAMPLE_SIZE)
        if not data:
            self.log.error("%s: no data available for non-zero check.", label)
            return
        nonzero = sum(byte != 0 for byte in data)
        first_nonzero = next((i for i, byte in enumerate(data) if byte != 0), None)
        self.log.info(
            "%s: nonzero_bytes=%d/%d all_zero=%s first_nonzero_relative=%s "
            "CRC32=0x%08X first_64_bytes=%s",
            label, nonzero, len(data), nonzero == 0, first_nonzero,
            zlib.crc32(data) & 0xFFFFFFFF, data[:64].hex(" "),
        )

    def run(self, sample_count: int) -> int:
        self.log.info("Device=%s; access=GENERIC_READ; sharing=READ | WRITE", DEVICE)
        self.log.info("Sector/LBA size assumed=%d bytes", SECTOR_SIZE)
        self.log.info("Report started at %s", datetime.now().astimezone().isoformat())
        partitions: dict[int, Partition] = {}

        initial = self.read("Sectors 0..64 inclusive", 0, 65 * SECTOR_SIZE)
        if initial is not None:
            self.report_mbr(initial)
            primary = self.report_gpt(
                initial[SECTOR_SIZE:2 * SECTOR_SIZE], "Primary GPT header", 1
            )
            if primary is not None:
                partitions = self.report_partitions(initial, primary)

        for lba, offset in BACKUP_LOCATIONS:
            if lba * SECTOR_SIZE != offset:
                raise ValueError("Backup GPT LBA and byte offset disagree.")
            data = self.read(f"Backup GPT candidate LBA {lba}", offset, SECTOR_SIZE)
            if data is not None:
                self.report_gpt(data, f"Backup GPT candidate at LBA {lba}", lba)

        self.report_superblock()
        self.log.info("\n=== Fixed end-of-Partition-2 sample ===")
        self.sample("Partition 2 fixed end sample", PARTITION2_END_SAMPLE_OFFSET)

        self.log.info("\n=== Distributed Partition 2 samples ===")
        start = PARTITION2_START_OFFSET
        end_exclusive = PARTITION2_END_SAMPLE_OFFSET + SAMPLE_SIZE
        partition = partitions.get(2)
        if (
            partition is not None
            and partition.is_used
            and partition.last_lba >= partition.first_lba
            and (partition.last_lba + 1) * SECTOR_SIZE <= MAX_FILE_OFFSET
            and (partition.last_lba - partition.first_lba + 1) * SECTOR_SIZE >= SAMPLE_SIZE
        ):
            start = partition.first_lba * SECTOR_SIZE
            end_exclusive = (partition.last_lba + 1) * SECTOR_SIZE
            self.log.info(
                "Distributed sampling uses primary GPT Partition 2 bounds "
                "(header/entry CRC results are reported above, not assumed valid)."
            )
            if start != PARTITION2_START_OFFSET:
                self.log.warning(
                    "GPT Partition 2 starts at %d; fixed superblock probe used %d.",
                    start, PARTITION2_START_OFFSET,
                )
        else:
            self.log.warning(
                "No usable GPT Partition 2 bounds; sampling the supplied byte range."
            )
        last_start = ((end_exclusive - SAMPLE_SIZE) // SECTOR_SIZE) * SECTOR_SIZE
        self.log.info(
            "Sampling range=[%d, %d), sample_size=%d, samples=%d",
            start, end_exclusive, SAMPLE_SIZE, sample_count,
        )
        for index in range(sample_count):
            # Default ten probes include both ends; a micro-probe uses the first.
            offset = start
            if sample_count > 1:
                sector_span = (last_start - start) // SECTOR_SIZE
                offset += (sector_span * index // (sample_count - 1)) * SECTOR_SIZE
            self.sample(f"Partition 2 spot {index + 1}/{sample_count}", offset)

        self.log.info(
            "\nFinished: read failures/short reads=%d. "
            "Non-zero samples do not establish filesystem integrity.",
            self.read_failures,
        )
        return 1 if self.read_failures else 0


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--log",
        type=Path,
        default=root / "scratch" / "inspect_emmc.log",
        help="Report path; overwritten on each invocation.",
    )
    parser.add_argument(
        "--max-steps",
        type=int,
        default=10,
        choices=range(0, 11),
        metavar="0..10",
        help="Number of distributed probes (default: 10); fixed diagnostics still run.",
    )
    return parser.parse_args(argv)


def configure_logger(path: Path) -> logging.Logger:
    path.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("inspect_disk1")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    for old_handler in list(logger.handlers):
        logger.removeHandler(old_handler)
        old_handler.close()
    formatter = logging.Formatter("%(levelname)s: %(message)s")
    file_handler = logging.FileHandler(path, mode="w", encoding="utf-8")
    file_handler.setFormatter(formatter)
    stdout_handler = logging.StreamHandler(sys.stdout)
    stdout_handler.setFormatter(formatter)
    logger.addHandler(file_handler)
    logger.addHandler(stdout_handler)
    return logger


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    try:
        logger = configure_logger(args.log)
    except (OSError, ValueError) as error:
        print(f"Cannot create diagnostic log: {error}", file=sys.stderr)
        return 1

    try:
        logger.info("Report file=%s", args.log.resolve())
        if os.name != "nt":
            logger.error("This script requires Windows.")
            return 1
        with PhysicalDrive(DEVICE) as drive:
            return Inspector(drive, logger).run(args.max_steps)
    except OSError as error:
        logger.error(
            "Windows device operation failed: %s. "
            "If access was denied, run from an elevated command prompt.",
            error,
        )
        return 1
    except KeyboardInterrupt:
        logger.warning("Inspection interrupted by user.")
        return 130
    except Exception:
        logger.exception("Unexpected inspection failure.")
        return 1
    finally:
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            handler.close()


if __name__ == "__main__":
    raise SystemExit(main())
