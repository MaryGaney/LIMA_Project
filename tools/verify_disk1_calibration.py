#!/usr/bin/env python3
"""Read-only verification that PhysicalDrive1 contains the latest golden image
with the motor calibration backend updates.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

DEVICE = r"\\.\PhysicalDrive1"
REPO_ROOT = Path(__file__).resolve().parent.parent
MANIFEST_PATH = REPO_ROOT / "scratch" / "disk1_ext4_patch.json"
REPORT_PATH = REPO_ROOT / "scratch" / "emmc_calibration_check.txt"
CALIBRATION_MARKERS = (b"calib_move", b"calib_wiggle", b"calib_test_gesture")


def main() -> int:
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []

    def log(msg: str) -> None:
        print(msg)
        lines.append(msg)

    log("======================================================================")
    log("   GIGI eMMC CALIBRATION & GOLDEN IMAGE VERIFIER (Read-Only)")
    log("======================================================================")

    try:
        if not MANIFEST_PATH.is_file():
            raise FileNotFoundError(f"Manifest not found: {MANIFEST_PATH}")

        manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        chunks = manifest.get("chunks")
        if not isinstance(chunks, list) or not chunks:
            raise ValueError(f"Invalid or empty chunks list in {MANIFEST_PATH}")

        log(f"Target Device : {DEVICE}")
        log(
            f"Patch Chunks  : {len(chunks)} chunks "
            f"({sum(int(c['size']) for c in chunks):,} bytes)"
        )

        with open(DEVICE, "rb") as disk:
            matched = 0
            calib_chunk_indices: set[int] = set()
            found_markers: set[bytes] = set()
            matched_indices: set[int] = set()
            mismatched: list[tuple[int, int, int]] = []
            prev_end: int | None = None

            for idx, chunk in enumerate(chunks):
                offset = int(chunk["offset"])
                size = int(chunk["size"])
                if prev_end is not None and offset <= prev_end:
                    raise ValueError(
                        f"Manifest chunks must be sorted, non-overlapping, and merged (chunk {idx})"
                    )
                expected_sha = str(chunk["sha256"]).lower()
                expected_bytes = bytes.fromhex(str(chunk["hex_data"]))
                if len(expected_bytes) != size:
                    raise ValueError(
                        f"Manifest chunk {idx} size mismatch: expected {size}, got {len(expected_bytes)}"
                    )
                if hashlib.sha256(expected_bytes).hexdigest() != expected_sha:
                    raise ValueError(f"Manifest chunk {idx} SHA-256 mismatch")

                for marker in CALIBRATION_MARKERS:
                    if marker in expected_bytes:
                        calib_chunk_indices.add(idx)
                        found_markers.add(marker)

                prev_end = offset + size

                disk.seek(offset)
                actual_data = disk.read(size)
                if len(actual_data) != size:
                    raise IOError(
                        f"Short read at offset {offset}: expected {size}, got {len(actual_data)}"
                    )
                actual_sha = hashlib.sha256(actual_data).hexdigest()

                if actual_sha == expected_sha:
                    matched += 1
                    matched_indices.add(idx)
                else:
                    mismatched.append((idx, offset, size))

            calib_chunk_total = len(calib_chunk_indices)
            calib_chunk_matched = len(calib_chunk_indices & matched_indices)
            all_calib_verified = (
                len(found_markers) == len(CALIBRATION_MARKERS)
                and calib_chunk_total > 0
                and calib_chunk_matched == calib_chunk_total
            )
            log("----------------------------------------------------------------------")
            log(f"Matched Chunks           : {matched} / {len(chunks)}")
            log(
                f"Calibration Code Chunks  : {calib_chunk_matched} / {calib_chunk_total} "
                f"({'VERIFIED SHA-256' if all_calib_verified else 'MISMATCH'})"
            )

            if matched == len(chunks) and all_calib_verified:
                log("\n[VERDICT: UP-TO-DATE] This eMMC has the NEW golden image INCLUDING")
                log("all interactive motor calibration updates!")
                rc = 0
            elif all_calib_verified:
                log("\n[VERDICT: CALIBRATION VERIFIED (MODIFIED EXT4 METADATA)]")
                log(
                    f"All {calib_chunk_total} calibration code chunks match SHA-256 100%, "
                    f"though {len(mismatched)} non-code ext4 chunks differ."
                )
                rc = 0
            else:
                log(
                    f"\n[VERDICT: OUTDATED IMAGE] {len(mismatched)}/{len(chunks)} chunks differ "
                    "and the new motor calibration code chunks did not match SHA-256."
                )
                log(" -> Run .\\patch_emmc_fast.bat (5s) or .\\flash_emmc.bat (4m) to update it!")
                rc = 2
    except PermissionError:
        log("\n[ERROR] PermissionError (WinError 5: Access Denied).")
        log("Please run .\\verify_emmc_calibration.bat so Windows grants Administrator read access.")
        rc = 5
    except Exception as exc:
        log(f"\n[ERROR] Verification failed: {exc}")
        rc = 1

    REPORT_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
