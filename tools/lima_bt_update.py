#!/usr/bin/env python3
"""Update LIMA robots over Bluetooth with the professor's fleet updater.

This runs ``tools/bt_fleet_updater.py`` unchanged (same scanning, pairing,
hash check, delta transfer, line-ending conversion, and service restart). The
only difference is the file list: the upstream list does not include LIMA's
content, so this adds

- ``Assets/mentor/**``      (check-in scripts and mentor_config.json)
- ``Assets/face/lima_face.*.png``  (the LIMA face frames)
- ``tools/download_voices.py``     (installs the Piper voice when the robot is online)

Every option of the fleet updater works here, for example:

    python tools/lima_bt_update.py --name gigi-198 --once
    python tools/lima_bt_update.py --name gigi-198 --once --check-only

Python code (``src/gigi``) and ``Setup/`` are already in the upstream list.
Installing Piper or the pedal library (evdev) needs internet on the robot, which
Bluetooth does not provide; see docs/LIMA_MENTOR.md.
"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bt_fleet_updater as fleet  # noqa: E402  (the professor's updater, unmodified)

_upstream_manifest = fleet.build_local_master_manifest


def lima_files(repo_root: Path) -> list[Path]:
    """LIMA content the upstream manifest does not carry."""
    files = [p for p in sorted((repo_root / "Assets" / "mentor").rglob("*"))
             if p.is_file() and not p.name.startswith(".")]
    files += sorted((repo_root / "Assets" / "face").glob("lima_face.*.png"))
    voices = repo_root / "tools" / "download_voices.py"
    if voices.is_file():
        files.append(voices)
    return files


def build_lima_manifest(repo_root: Path = fleet.REPO_ROOT):
    """Upstream manifest plus LIMA files, with the digest computed the upstream way."""
    managed, _ = _upstream_manifest(repo_root)
    for path in lima_files(repo_root):
        rel = path.relative_to(repo_root).as_posix()
        remote = f"{fleet.REMOTE_REPO_ROOT}/{rel}"
        if remote in managed:
            continue
        content = fleet.normalize_content(path, path.read_bytes())
        managed[remote] = fleet.ManagedFile(
            key=rel, remote_path=remote, content=content,
            sha256=hashlib.sha256(content).hexdigest(), mode=0o644, owner_root=False)
    overall = hashlib.sha256()
    for rpath in sorted(managed):
        item = managed[rpath]
        overall.update(f"{rpath}:{item.sha256}:{item.mode:o}\n".encode("utf-8"))
    return managed, overall.hexdigest()[:16]


fleet.build_local_master_manifest = build_lima_manifest

if __name__ == "__main__":
    sys.exit(fleet.main())
