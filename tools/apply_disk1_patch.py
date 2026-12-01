#!/usr/bin/env python3
"""Validate and optionally apply the Disk 1 patch manifest on Windows.

Default: dry-run, including read-only hardware identity checks.
Write:   python tools/apply_disk1_patch.py --write --confirm-device PhysicalDrive1
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import logging
import os
import re
import struct
import sys
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Iterator, NoReturn, Sequence


DEVICE_PATH = r"\\.\PhysicalDrive1"
CONFIRM_DEVICE = "PhysicalDrive1"
EXPECTED_DISK_NUMBER = 1
EXPECTED_DEVICE_TYPE = 7
EXPECTED_DISK_LENGTH = 62_579_015_680
EXPECTED_SECTOR_SIZE = 512
PARTITION1_START = 31_457_280
PARTITION_START = 1_105_199_104
PARTITION_END = 36_567_674_880  # Exclusive.

IOCTL_STORAGE_GET_DEVICE_NUMBER = 0x002D1080
IOCTL_DISK_GET_LENGTH_INFO = 0x0007405C
IOCTL_DISK_GET_DRIVE_GEOMETRY = 0x00070000

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
OPEN_EXISTING = 3
FILE_ATTRIBUTE_NORMAL = 0x00000080
FILE_FLAG_WRITE_THROUGH = 0x80000000
FILE_BEGIN = 0
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
TRANSFER_SIZE = 8 * 1024 * 1024

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
MANIFEST_PATH = REPOSITORY_ROOT / "scratch" / "disk1_ext4_patch.json"
LOG_PATH = REPOSITORY_ROOT / "scratch" / "patch_disk1.log"
GOLDEN_IMAGE_PATH = Path(
    r"C:\Users\gorengor\Goren\IUB\Research\Gigi\emmc\gigi_golden_work.img"
)

EXT4_BLOCK_SIZE = 4096
EXT4_BLOCK_COUNT = 8_657_831
EXT4_GROUP_COUNT = 265
EXT4_DESC_SIZE = 32
EXT4_INODES_PER_GROUP = 8080
EXT4_INODE_SIZE = 256
EXT4_BLOCKS_PER_GROUP = 32768
EXT4_INODE_TABLE_BLOCKS = 505


class PatchError(RuntimeError):
    """A validation, safety, or verification failure."""


class STORAGE_DEVICE_NUMBER(ctypes.Structure):
    _fields_ = [
        ("DeviceType", ctypes.c_uint32),
        ("DeviceNumber", ctypes.c_uint32),
        ("PartitionNumber", ctypes.c_uint32),
    ]


class GET_LENGTH_INFORMATION(ctypes.Structure):
    _fields_ = [("Length", ctypes.c_int64)]


class DISK_GEOMETRY(ctypes.Structure):
    _fields_ = [
        ("Cylinders", ctypes.c_int64),
        ("MediaType", ctypes.c_uint32),
        ("TracksPerCylinder", ctypes.c_uint32),
        ("SectorsPerTrack", ctypes.c_uint32),
        ("BytesPerSector", ctypes.c_uint32),
    ]


@dataclass(frozen=True)
class Chunk:
    manifest_index: int
    offset: int
    data: bytes
    sha256: str

    @property
    def size(self) -> int:
        return len(self.data)


def reject_json_constant(value: str) -> NoReturn:
    raise PatchError(f"Non-finite JSON numeric constant is forbidden: {value}")


def unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise PatchError(f"Duplicate JSON object key: {key!r}")
        result[key] = value
    return result


def load_manifest(path: Path, logger: logging.Logger) -> tuple[Chunk, ...]:
    logger.info("Loading manifest: %s", path)
    with path.open("r", encoding="utf-8") as stream:
        document: object = json.load(
            stream,
            object_pairs_hook=unique_json_object,
            parse_constant=reject_json_constant,
        )

    if not isinstance(document, dict):
        raise PatchError("Manifest must be a JSON object.")
    entries = document.get("chunks")
    if not isinstance(entries, list) or not entries:
        raise PatchError("Manifest 'chunks' must be a nonempty array.")

    chunks: list[Chunk] = []
    for index, entry in enumerate(entries):
        label = f"Chunk {index + 1}/{len(entries)}"
        if not isinstance(entry, dict):
            raise PatchError(f"{label}: expected an object.")

        offset = entry.get("offset")
        size = entry.get("size")
        digest = entry.get("sha256")
        hex_data = entry.get("hex_data")

        # bool is an int subclass, but must not be accepted as an offset/size.
        if type(offset) is not int or type(size) is not int:
            raise PatchError(f"{label}: offset and size must be JSON integers.")
        if offset < PARTITION1_START or offset % EXPECTED_SECTOR_SIZE:
            raise PatchError(f"{label}: invalid or unaligned offset {offset}.")
        if size <= 0 or size % EXPECTED_SECTOR_SIZE:
            raise PatchError(f"{label}: invalid or unaligned size {size}.")
        if offset + size > PARTITION_END:
            raise PatchError(f"{label}: extends beyond Partition 2.")
        if not isinstance(digest, str) or re.fullmatch(
            r"[0-9a-fA-F]{64}", digest
        ) is None:
            raise PatchError(f"{label}: sha256 must contain exactly 64 hex digits.")
        if not isinstance(hex_data, str):
            raise PatchError(f"{label}: hex_data must be a string.")

        try:
            data = bytes.fromhex(hex_data)
        except ValueError as exc:
            raise PatchError(f"{label}: invalid hex_data.") from exc

        if len(data) != size:
            raise PatchError(
                f"{label}: decoded length {len(data)} differs from size {size}."
            )
        actual_digest = hashlib.sha256(data).hexdigest()
        if actual_digest != digest.lower():
            raise PatchError(f"{label}: manifest SHA-256 mismatch.")

        chunks.append(Chunk(index, offset, data, actual_digest))
        logger.info(
            "%s validated: offset=%d size=%d sha256=%s",
            label,
            offset,
            size,
            actual_digest,
        )

    # Reject overlaps rather than allow a later write to invalidate an earlier
    # chunk's required read-back verification.
    ordered = sorted(chunks, key=lambda chunk: chunk.offset)
    for previous, current in zip(ordered, ordered[1:]):
        if current.offset < previous.offset + previous.size:
            raise PatchError(
                f"Chunks {previous.manifest_index + 1} and "
                f"{current.manifest_index + 1} overlap."
            )

    logger.info(
        "Manifest validated: %d chunks, %d bytes total.",
        len(chunks),
        sum(chunk.size for chunk in chunks),
    )
    return tuple(chunks)


def transfer_ranges(size: int) -> Iterator[tuple[int, int]]:
    for start in range(0, size, TRANSFER_SIZE):
        yield start, min(TRANSFER_SIZE, size - start)


class PhysicalDisk:
    """Win32 disk access with a fixed device path and mandatory safety checks."""

    def __init__(self, writable: bool, logger: logging.Logger) -> None:
        if os.name != "nt":
            raise PatchError("This tool requires Windows.")
        self.writable = writable
        self.logger = logger
        self.handle: int | None = None
        self.api = ctypes.WinDLL("kernel32", use_last_error=True)

        self.api.CreateFileW.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
        ]
        self.api.CreateFileW.restype = ctypes.c_void_p

        self.api.DeviceIoControl.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.c_void_p,
        ]
        self.api.DeviceIoControl.restype = ctypes.c_int32

        self.api.SetFilePointerEx.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int64,
            ctypes.POINTER(ctypes.c_int64),
            ctypes.c_uint32,
        ]
        self.api.SetFilePointerEx.restype = ctypes.c_int32

        for name in ("ReadFile", "WriteFile"):
            function = getattr(self.api, name)
            function.argtypes = [
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_uint32,
                ctypes.POINTER(ctypes.c_uint32),
                ctypes.c_void_p,
            ]
            function.restype = ctypes.c_int32

        for name in ("FlushFileBuffers", "CloseHandle"):
            function = getattr(self.api, name)
            function.argtypes = [ctypes.c_void_p]
            function.restype = ctypes.c_int32

    def _raise_windows_error(self, operation: str) -> NoReturn:
        error = ctypes.get_last_error()
        raise OSError(
            error,
            f"{operation} on {DEVICE_PATH}: {ctypes.FormatError(error).strip()}",
        )

    def _handle(self) -> int:
        if self.handle is None:
            raise PatchError("Disk handle is not open.")
        return self.handle

    def __enter__(self) -> PhysicalDisk:
        access = GENERIC_READ | (GENERIC_WRITE if self.writable else 0)
        # Windows partmgr holds a shared handle, so both modes must allow sharing.
        sharing = FILE_SHARE_READ | FILE_SHARE_WRITE
        flags = FILE_ATTRIBUTE_NORMAL
        if self.writable:
            flags |= FILE_FLAG_WRITE_THROUGH

        self.logger.info(
            "Opening %s (%s).",
            DEVICE_PATH,
            "read/write" if self.writable else "read-only",
        )
        handle = self.api.CreateFileW(
            DEVICE_PATH, access, sharing, None, OPEN_EXISTING, flags, None
        )
        if handle is None or handle == INVALID_HANDLE_VALUE:
            self._raise_windows_error(
                "CreateFileW (administrator privileges may be required)"
            )
        self.handle = handle
        try:
            self.verify_hardware()
        except BaseException:
            self.close(suppress_errors=True)
            raise
        return self

    def __exit__(
        self,
        exception_type: type[BaseException] | None,
        exception: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool:
        self.close(suppress_errors=exception_type is not None)
        return False

    def close(self, suppress_errors: bool = False) -> None:
        if self.handle is None:
            return
        handle = self.handle
        self.handle = None
        if not self.api.CloseHandle(handle):
            error = ctypes.get_last_error()
            message = (
                f"CloseHandle failed: {ctypes.FormatError(error).strip()} "
                f"(Windows error {error})"
            )
            if suppress_errors:
                self.logger.error("%s", message)
            else:
                raise OSError(error, message)

    def _ioctl(self, code: int, output: ctypes.Structure) -> None:
        returned = ctypes.c_uint32()
        expected = ctypes.sizeof(output)
        if not self.api.DeviceIoControl(
            self._handle(),
            code,
            None,
            0,
            ctypes.byref(output),
            expected,
            ctypes.byref(returned),
            None,
        ):
            self._raise_windows_error(f"DeviceIoControl 0x{code:08X}")
        if returned.value != expected:
            raise PatchError(
                f"IOCTL 0x{code:08X} returned {returned.value} bytes; "
                f"expected {expected}."
            )

    def verify_hardware(self) -> None:
        number = STORAGE_DEVICE_NUMBER()
        self._ioctl(IOCTL_STORAGE_GET_DEVICE_NUMBER, number)
        if (
            number.DeviceType != EXPECTED_DEVICE_TYPE
            or number.DeviceNumber != EXPECTED_DISK_NUMBER
            or number.DeviceNumber == 0
            or number.PartitionNumber not in (0, 0xFFFFFFFF)
        ):
            raise PatchError(
                "Hardware identity check failed: "
                f"device_type={number.DeviceType}, "
                f"disk_number={number.DeviceNumber}, "
                f"partition_number={number.PartitionNumber}."
            )

        length = GET_LENGTH_INFORMATION()
        self._ioctl(IOCTL_DISK_GET_LENGTH_INFO, length)
        if length.Length != EXPECTED_DISK_LENGTH:
            raise PatchError(
                f"Disk length {length.Length} does not match "
                f"{EXPECTED_DISK_LENGTH}."
            )

        geometry = DISK_GEOMETRY()
        self._ioctl(IOCTL_DISK_GET_DRIVE_GEOMETRY, geometry)
        if geometry.BytesPerSector != EXPECTED_SECTOR_SIZE:
            raise PatchError(
                f"Sector size {geometry.BytesPerSector} does not match "
                f"{EXPECTED_SECTOR_SIZE}."
            )

        self.logger.info(
            "Hardware checks passed: device_type=%d disk_number=%d "
            "partition_number=%d length=%d sector_size=%d.",
            number.DeviceType,
            number.DeviceNumber,
            number.PartitionNumber,
            length.Length,
            geometry.BytesPerSector,
        )

    def seek(self, offset: int) -> None:
        if (
            type(offset) is not int
            or offset < PARTITION_START
            or offset >= PARTITION_END
            or offset % EXPECTED_SECTOR_SIZE
        ):
            raise PatchError(f"Unsafe seek offset: {offset!r}.")
        position = ctypes.c_int64()
        if not self.api.SetFilePointerEx(
            self._handle(), offset, ctypes.byref(position), FILE_BEGIN
        ):
            self._raise_windows_error(f"SetFilePointerEx offset={offset}")
        if position.value != offset:
            raise PatchError(
                f"SetFilePointerEx positioned at {position.value}, not {offset}."
            )

    def read_bytes(self, offset: int, size: int) -> bytes:
        if (
            type(offset) is not int
            or type(size) is not int
            or offset < PARTITION_START
            or offset > PARTITION_END
            or offset % EXPECTED_SECTOR_SIZE
            or size < 0
            or size % EXPECTED_SECTOR_SIZE
            or offset + size > PARTITION_END
        ):
            raise PatchError(f"Unsafe read range: offset={offset!r}, size={size!r}.")
        self._handle()
        result = bytearray()
        for start, count in transfer_ranges(size):
            self.seek(offset + start)
            buffer = ctypes.create_string_buffer(count)
            received = ctypes.c_uint32()
            if not self.api.ReadFile(
                self._handle(), buffer, count, ctypes.byref(received), None
            ):
                self._raise_windows_error(
                    f"ReadFile offset={offset + start} size={count}"
                )
            if received.value != count:
                raise PatchError(
                    f"Short read at offset {offset + start}: "
                    f"{received.value}/{count} bytes."
                )
            result.extend(buffer.raw)
        return bytes(result)

    def write_chunk(self, chunk: Chunk) -> None:
        if not self.writable:
            raise PatchError("Writing is forbidden on a dry-run handle.")
        for start, count in transfer_ranges(chunk.size):
            self.seek(chunk.offset + start)
            payload = chunk.data[start : start + count]
            buffer = ctypes.create_string_buffer(payload, count)
            written = ctypes.c_uint32()
            if not self.api.WriteFile(
                self._handle(), buffer, count, ctypes.byref(written), None
            ):
                self._raise_windows_error(
                    f"WriteFile offset={chunk.offset + start} size={count}"
                )
            if written.value != count:
                raise PatchError(
                    f"Short write at offset {chunk.offset + start}: "
                    f"{written.value}/{count} bytes. Automatic retry refused."
                )

    def flush(self) -> None:
        if not self.writable:
            raise PatchError("Flushing is forbidden on a dry-run handle.")
        if not self.api.FlushFileBuffers(self._handle()):
            self._raise_windows_error("FlushFileBuffers")
        self.logger.info("FlushFileBuffers completed successfully.")

    def verify_chunk(self, chunk: Chunk) -> None:
        digest = hashlib.sha256()
        for start, count in transfer_ranges(chunk.size):
            self.seek(chunk.offset + start)
            buffer = ctypes.create_string_buffer(count)
            received = ctypes.c_uint32()
            if not self.api.ReadFile(
                self._handle(), buffer, count, ctypes.byref(received), None
            ):
                self._raise_windows_error(
                    f"ReadFile offset={chunk.offset + start} size={count}"
                )
            if received.value != count:
                raise PatchError(
                    f"Short read at offset {chunk.offset + start}: "
                    f"{received.value}/{count} bytes."
                )

            actual = buffer.raw
            expected = chunk.data[start : start + count]
            if actual != expected:
                difference = next(
                    index
                    for index, (left, right) in enumerate(zip(actual, expected))
                    if left != right
                )
                raise PatchError(
                    "Read-back byte mismatch at absolute offset "
                    f"{chunk.offset + start + difference}."
                )
            digest.update(actual)

        if digest.hexdigest() != chunk.sha256:
            raise PatchError(
                f"Read-back SHA-256 mismatch for chunk "
                f"{chunk.manifest_index + 1}."
            )


def synchronize_ext4_metadata(
    disk: PhysicalDisk,
    patched_chunks: Sequence[Chunk],
    logger: logging.Logger,
) -> None:
    if not disk.writable:
        raise PatchError("Metadata synchronization requires a writable handle.")

    def merge_intervals(
        intervals: Sequence[tuple[int, int]],
    ) -> list[tuple[int, int]]:
        merged: list[tuple[int, int]] = []
        for start, end in sorted(intervals):
            if not 0 <= start < end <= EXT4_BLOCK_COUNT:
                raise PatchError(f"Invalid ext4 block interval: ({start}, {end}).")
            if merged and start <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], end))
            else:
                merged.append((start, end))
        return merged

    logger.info("Synchronizing ext4 metadata from %s.", GOLDEN_IMAGE_PATH)
    with GOLDEN_IMAGE_PATH.open("rb") as golden:
        def read_golden(offset: int, size: int) -> bytes:
            if (
                offset < PARTITION_START
                or size < 0
                or offset + size > PARTITION_END
            ):
                raise PatchError(
                    f"Unsafe golden image range: offset={offset}, size={size}."
                )
            golden.seek(offset)
            data = golden.read(size)
            if len(data) != size:
                raise PatchError(
                    f"Short golden image read at offset {offset}: "
                    f"{len(data)}/{size} bytes."
                )
            return data

        superblock = read_golden(PARTITION_START + 1024, 1024)
        if struct.unpack_from("<H", superblock, 0x38)[0] != 0xEF53:
            raise PatchError("Golden image primary superblock has invalid ext4 magic.")

        # These fixed layouts must match before interpreting metadata addresses.
        if (
            struct.unpack_from("<I", superblock, 0x18)[0] != 2
            or struct.unpack_from("<I", superblock, 0x20)[0]
            != EXT4_BLOCKS_PER_GROUP
            or struct.unpack_from("<I", superblock, 0x28)[0]
            != EXT4_INODES_PER_GROUP
            or struct.unpack_from("<H", superblock, 0x58)[0] != EXT4_INODE_SIZE
            or struct.unpack_from("<I", superblock, 0x04)[0] != EXT4_BLOCK_COUNT
            or struct.unpack_from("<H", superblock, 0xFE)[0]
            not in (0, EXT4_DESC_SIZE)
            or struct.unpack_from("<I", superblock, 0x60)[0] & 0x80
        ):
            raise PatchError("Golden image ext4 geometry does not match the fixed layout.")

        descriptors = read_golden(
            PARTITION_START + EXT4_BLOCK_SIZE,
            EXT4_GROUP_COUNT * EXT4_DESC_SIZE,
        )
        intervals = [(0, 9), (557056, 557064)]
        inode_table_intervals: list[tuple[int, int]] = []
        for group in range(EXT4_GROUP_COUNT):
            bb, ib, it = struct.unpack_from(
                "<III", descriptors, group * EXT4_DESC_SIZE
            )
            table = (it, it + EXT4_INODE_TABLE_BLOCKS)
            intervals.extend([(bb, bb + 1), (ib, ib + 1), table])
            inode_table_intervals.append(table)
            group_start = group * EXT4_BLOCKS_PER_GROUP
            if bb > group_start:
                intervals.append((group_start, min(bb, group_start + 9)))

        regions = merge_intervals(intervals)
        inode_table_blocks = {
            block
            for start, end in inode_table_intervals
            for block in range(start, end)
        }
        patched_inode_blocks: set[int] = set()
        for chunk in patched_chunks:
            if (
                type(chunk.offset) is not int
                or chunk.offset < PARTITION_START
                or chunk.size <= 0
                or chunk.offset + chunk.size > PARTITION_END
            ):
                raise PatchError("Unsafe patched chunk in metadata synchronization.")
            first = (chunk.offset - PARTITION_START) // EXT4_BLOCK_SIZE
            end = (
                chunk.offset - PARTITION_START + chunk.size + EXT4_BLOCK_SIZE - 1
            ) // EXT4_BLOCK_SIZE
            for table_start, table_end in inode_table_intervals:
                patched_inode_blocks.update(
                    range(max(first, table_start), min(end, table_end))
                )

        dirty_blocks: set[int] = set()
        extra_blocks: set[int] = set()

        def walk_extents(
            node: bytes,
            include_data: bool,
            expected_depth: int | None = None,
            ancestors: frozenset[int] = frozenset(),
        ) -> None:
            if len(node) < 12:
                raise PatchError("Truncated golden extent header.")
            magic, entries, maximum, depth = struct.unpack_from("<HHHH", node)
            capacity = (len(node) - 12) // 12
            if (
                magic != 0xF30A
                or depth > 5
                or (expected_depth is not None and depth != expected_depth)
                or entries > maximum
                or maximum > capacity
            ):
                raise PatchError("Invalid golden inode extent tree.")

            for index in range(entries):
                position = 12 + index * 12
                if depth:
                    leaf_lo = struct.unpack_from("<I", node, position + 4)[0]
                    leaf_hi = struct.unpack_from("<H", node, position + 8)[0]
                    leaf = (leaf_hi << 32) | leaf_lo
                    if not 0 <= leaf < EXT4_BLOCK_COUNT:
                        raise PatchError(f"Extent index block out of range: {leaf}.")
                    if leaf in ancestors:
                        raise PatchError("Cycle in golden inode extent tree.")
                    extra_blocks.add(leaf)
                    child = read_golden(
                        PARTITION_START + leaf * EXT4_BLOCK_SIZE, EXT4_BLOCK_SIZE
                    )
                    walk_extents(
                        child, include_data, depth - 1, ancestors | {leaf}
                    )
                elif include_data:
                    length, start_hi, start_lo = struct.unpack_from(
                        "<HHI", node, position + 4
                    )
                    start = (start_hi << 32) | start_lo
                    length &= 0x7FFF
                    # Only valid filesystem blocks may be synchronized.
                    extra_blocks.update(
                        range(max(0, start), min(EXT4_BLOCK_COUNT, start + length))
                    )

        logger.info(
            "Scanning %d merged metadata regions (%d bytes); "
            "%d patched inode-table blocks.",
            len(regions),
            sum(end - start for start, end in regions) * EXT4_BLOCK_SIZE,
            len(patched_inode_blocks),
        )
        for start, end in regions:
            offset = PARTITION_START + start * EXT4_BLOCK_SIZE
            size = (end - start) * EXT4_BLOCK_SIZE
            expected = read_golden(offset, size)
            actual = disk.read_bytes(offset, size)
            if len(actual) != size:
                raise PatchError(f"Short metadata region read at offset {offset}.")

            for block in range(start, end):
                relative = (block - start) * EXT4_BLOCK_SIZE
                golden_block = expected[relative : relative + EXT4_BLOCK_SIZE]
                disk_block = actual[relative : relative + EXT4_BLOCK_SIZE]
                if golden_block != disk_block:
                    dirty_blocks.add(block)
                if block not in inode_table_blocks or (
                    block not in dirty_blocks and block not in patched_inode_blocks
                ):
                    continue

                for inode_offset in range(0, EXT4_BLOCK_SIZE, EXT4_INODE_SIZE):
                    inode = golden_block[
                        inode_offset : inode_offset + EXT4_INODE_SIZE
                    ]
                    disk_inode = disk_block[
                        inode_offset : inode_offset + EXT4_INODE_SIZE
                    ]
                    mode = struct.unpack_from("<H", inode, 0)[0]
                    kind = mode & 0xF000
                    if mode == 0 or not (
                        inode != disk_inode
                        or block in patched_inode_blocks
                        or kind == 0x4000
                    ):
                        continue
                    flags = struct.unpack_from("<I", inode, 0x20)[0]
                    if not flags & 0x80000 or (
                        struct.unpack_from("<H", inode, 0x28)[0] != 0xF30A
                    ):
                        continue
                    inode_size = struct.unpack_from("<I", inode, 0x04)[0]
                    inode_size |= struct.unpack_from("<I", inode, 0x6C)[0] << 32
                    include_data = kind in (0x4000, 0xA000) or (
                        kind == 0x8000 and inode_size <= 2_097_152
                    )
                    walk_extents(inode[0x28:0x64], include_data)

        blocks = sorted(
            block
            for block in dirty_blocks | extra_blocks
            if 0 <= block < EXT4_BLOCK_COUNT
        )
        write_intervals = merge_intervals([(block, block + 1) for block in blocks])
        total_bytes = len(blocks) * EXT4_BLOCK_SIZE
        logger.info(
            "Metadata synchronization plan: %d dirty metadata blocks, "
            "%d extra extent/directory blocks, %d intervals, %d bytes.",
            len(dirty_blocks),
            len(extra_blocks),
            len(write_intervals),
            total_bytes,
        )

        # Store the digests from the actual writes, not from a later image read.
        written_intervals: list[tuple[int, int, str]] = []
        for index, (start, end) in enumerate(write_intervals):
            offset = PARTITION_START + start * EXT4_BLOCK_SIZE
            size = (end - start) * EXT4_BLOCK_SIZE
            data = read_golden(offset, size)
            digest = hashlib.sha256(data).hexdigest()
            logger.info(
                "Synchronizing metadata interval %d/%d: offset=%d size=%d.",
                index + 1,
                len(write_intervals),
                offset,
                size,
            )
            disk.write_chunk(Chunk(index, offset, data, digest))
            written_intervals.append((offset, size, digest))

        disk.flush()

        for index, (offset, size, digest) in enumerate(written_intervals):
            data = read_golden(offset, size)
            if hashlib.sha256(data).hexdigest() != digest:
                raise PatchError("Golden image changed during metadata synchronization.")
            disk.verify_chunk(Chunk(index, offset, data, digest))
            logger.info(
                "Metadata interval %d/%d verified: offset=%d size=%d sha256=%s.",
                index + 1,
                len(written_intervals),
                offset,
                size,
                digest,
            )

        logger.info(
            "Ext4 synchronization completed: %d dirty metadata blocks, "
            "%d extra extent/directory blocks, %d bytes synchronized and verified.",
            len(dirty_blocks),
            len(extra_blocks),
            total_bytes,
        )


def nonnegative_integer(value: str) -> int:
    try:
        result = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Expected an integer.") from exc
    if result < 0:
        raise argparse.ArgumentTypeError("Expected a nonnegative integer.")
    return result


def parse_arguments(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--write",
        action="store_true",
        help="Apply patches; otherwise perform validation without writing.",
    )
    parser.add_argument(
        "--confirm-device",
        choices=[CONFIRM_DEVICE],
        help="Required with --write; must be exactly PhysicalDrive1.",
    )
    parser.add_argument(
        "--max-steps",
        type=nonnegative_integer,
        default=None,
        help="Accepted but ignored; never limits validation or patch application.",
    )
    arguments = parser.parse_args(argv)
    if arguments.write and arguments.confirm_device != CONFIRM_DEVICE:
        parser.error("--write requires --confirm-device PhysicalDrive1")
    return arguments


def configure_logging() -> logging.Logger:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("apply_disk1_patch")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    for handler in tuple(logger.handlers):
        logger.removeHandler(handler)
        handler.close()

    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
    )
    file_handler = logging.FileHandler(LOG_PATH, mode="a", encoding="utf-8")
    stderr_handler = logging.StreamHandler(sys.stderr)
    for handler in (file_handler, stderr_handler):
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    return logger


def main(argv: Sequence[str] | None = None) -> int:
    arguments = parse_arguments(argv)
    try:
        logger = configure_logging()
    except (OSError, ValueError) as exc:
        print(f"Cannot initialize required logging: {exc}", file=sys.stderr)
        return 1

    write_started = False
    try:
        logger.info(
            "Starting %s; fixed target=%s.",
            "WRITE operation" if arguments.write else "DRY RUN",
            DEVICE_PATH,
        )
        if arguments.max_steps is not None:
            logger.info(
                "--max-steps=%d ignored; all chunks will be processed.",
                arguments.max_steps,
            )
        if os.name != "nt":
            raise PatchError("This tool requires Windows; no disk was opened.")

        chunks = load_manifest(MANIFEST_PATH, logger)
        with PhysicalDisk(bool(arguments.write), logger) as disk:
            if not arguments.write:
                logger.info(
                    "DRY RUN successful: manifest and hardware validated. "
                    "No writes or flushes performed."
                )
                return 0

            logger.warning(
                "Applying patches. This is not transactional; interruption or "
                "failure can leave a partially patched disk."
            )
            disk.verify_hardware()
            for index, chunk in enumerate(chunks, start=1):
                logger.info(
                    "Writing chunk %d/%d: offset=%d size=%d.",
                    index,
                    len(chunks),
                    chunk.offset,
                    chunk.size,
                )
                write_started = True
                disk.write_chunk(chunk)
                logger.info("Chunk %d/%d write completed.", index, len(chunks))

            disk.flush()

            for index, chunk in enumerate(chunks, start=1):
                logger.info(
                    "Reading back chunk %d/%d: offset=%d size=%d.",
                    index,
                    len(chunks),
                    chunk.offset,
                    chunk.size,
                )
                disk.verify_chunk(chunk)
                logger.info(
                    "Chunk %d/%d verified: exact bytes and SHA-256 %s.",
                    index,
                    len(chunks),
                    chunk.sha256,
                )

            synchronize_ext4_metadata(disk, chunks, logger)

        logger.info("SUCCESS: all patches and ext4 metadata flushed and verified 100%%.")
        return 0
    except KeyboardInterrupt:
        logger.error("Interrupted by user.")
        if write_started:
            logger.critical(
                "Writes had started: disk may be partially patched. "
                "Do not assume success."
            )
        return 130
    except Exception:
        logger.exception("Patch operation failed.")
        if write_started:
            logger.critical(
                "Writes had started: disk may be partially patched. "
                "No automatic retries or rollback were attempted."
            )
        return 1
    finally:
        for handler in logger.handlers:
            handler.flush()


if __name__ == "__main__":
    sys.exit(main())
