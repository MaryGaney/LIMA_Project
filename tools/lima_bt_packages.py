#!/usr/bin/env python3
"""
Install LIMA's robot packages over Bluetooth, without internet on the robot.

    python tools/lima_bt_packages.py --name gigi-198               # download, send, install
    python tools/lima_bt_packages.py --name gigi-198 --check-only  # only report what is missing
    python tools/lima_bt_packages.py --download-only               # only fill data/lima_packages/

What it does:
1. On this laptop, downloads into ``data/lima_packages/`` (git-ignored): Piper and its
   dependencies as prebuilt wheels for the robot (Linux aarch64, Python 3.10), the
   ``evdev`` source for the foot pedal (no prebuilt aarch64 wheel exists, so the robot
   compiles it, which needs ``gcc``), and setuptools for that build. The voice model
   comes from ``Resources/piper/`` (fetched with tools/download_voices.py if missing).
2. Connects the same way as the professor's ``bt_fleet_updater.py`` (RFCOMM channel 1
   switches on Bluetooth SSH, then SSH runs over channel 2 through a local bridge) and
   asks the robot what it already has.
3. Sends only what is missing, in chunks that resume if the link drops, and checks
   each file's SHA-256.
4. Runs ``pip install --no-index --find-links`` in the robot's venv, checks that
   ``import piper`` and ``import evdev`` work, and sets the robot voice in
   ``data/settings/voice.json`` (``--keep-voice-settings`` leaves it alone).

It never restarts ``gigi-bluetooth.service`` and copies no code; send code with
tools/lima_bt_update.py. Needs PuTTY's ``plink`` on PATH, like the fleet updater.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Iterator

ROOT = Path(__file__).resolve().parent.parent
BUNDLE_DIR = ROOT / "data" / "lima_packages"
WHEELS_DIR = BUNDLE_DIR / "wheels"
REMOTE_BASE = "/home/orangepi/Code/gigi"
REMOTE_WHEELS = "/home/orangepi/lima_packages/wheels"

DEFAULT_VOICE = "en_US-amy-medium"
# The voice the team picked: Amy (199 Hz), 1.3x speed (raised from 1.1 to 1.2, then 1.3, on 2026-12-09), no pitch shift.
VOICE_SETTINGS = {"engine": "piper", "voice": DEFAULT_VOICE, "speaker_id": None, "rate": 1.3, "pitch_semitones": 0.0}

PIPER_REQ = "piper-tts>=1.3"
EVDEV_REQ = "evdev>=1.6,<2"  # evdev 2.x needs Python 3.11; the robot runs 3.10
ROBOT_PIP_TARGET = ["--platform", "manylinux2014_aarch64", "--platform", "manylinux_2_17_aarch64",
                    "--platform", "manylinux_2_27_aarch64", "--platform", "manylinux_2_28_aarch64",
                    "--python-version", "3.10", "--implementation", "cp",
                    "--abi", "cp310", "--abi", "abi3", "--abi", "none"]

ExecFn = Callable[[str, bytes, float], "tuple[int, bytes, bytes]"]
START, END = "__LIMA_JSON_START__", "__LIMA_JSON_END__"


# ---------------------------------------------------------------------------
# Scripts run on the robot with /usr/bin/python3 (the fleet updater's transport)
# ---------------------------------------------------------------------------
REMOTE_PROBE = r'''
import hashlib, json, os, shutil, subprocess, sys
req = json.loads(sys.stdin.read())
base = req["base"]
out = {"python": None, "installed": {}, "imports": {}, "files": {}, "gcc": bool(shutil.which("gcc")),
       "input_h": os.path.exists("/usr/include/linux/input.h"), "voice_json": None}
for venv in ("venv", ".venv"):
    p = os.path.join(base, venv, "bin", "python")
    if os.access(p, os.X_OK):
        out["python"] = p
        break
py = out["python"]
if py:
    code = ("import json, sys, sysconfig, os, importlib.metadata as m; print(json.dumps({'dists': "
            "{(d.metadata['Name'] or '').lower().replace('_', '-'): d.version for d in m.distributions()}, "
            "'version': '%d.%d' % sys.version_info[:2], "
            "'python_h': os.path.exists(os.path.join(sysconfig.get_paths()['include'], 'Python.h'))}))")
    r = subprocess.run([py, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=120)
    try:
        info = json.loads(r.stdout)
        out["installed"], out["py_version"], out["python_h"] = info["dists"], info["version"], info["python_h"]
    except Exception:
        out["probe_error"] = r.stderr[-400:]
    for mod in ("piper", "evdev"):
        out["imports"][mod] = subprocess.run([py, "-c", "import " + mod], stdout=subprocess.DEVNULL,
                                             stderr=subprocess.DEVNULL, timeout=120).returncode == 0
for path in req["paths"]:
    info = {}
    if os.path.isfile(path):
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        info["sha256"], info["size"] = h.hexdigest(), os.path.getsize(path)
    if os.path.isfile(path + ".part"):
        info["part"] = os.path.getsize(path + ".part")
    out["files"][path] = info
vj = os.path.join(base, "data", "settings", "voice.json")
if os.path.isfile(vj):
    with open(vj) as f:
        out["voice_json"] = f.read()
print("__LIMA_JSON_START__" + json.dumps(out) + "__LIMA_JSON_END__")
'''

REMOTE_APPEND = r'''
import os, sys
part = %(path)r + ".part"
os.makedirs(os.path.dirname(part), exist_ok=True)
data = sys.stdin.buffer.read()
with open(part, "r+b" if os.path.exists(part) else "wb") as f:
    f.seek(%(offset)d)
    f.truncate()
    f.write(data)
print("__LIMA_JSON_START__{\"size\": %%d}__LIMA_JSON_END__" %% os.path.getsize(part))
'''

REMOTE_FINISH = r'''
import hashlib, os
path = %(path)r
part = path + ".part"
h = hashlib.sha256()
with open(part, "rb") as f:
    for chunk in iter(lambda: f.read(1 << 20), b""):
        h.update(chunk)
ok = h.hexdigest() == %(sha256)r
if ok:
    os.replace(part, path)
else:
    os.remove(part)
print("__LIMA_JSON_START__{\"ok\": %%s}__LIMA_JSON_END__" %% ("true" if ok else "false"))
'''

REMOTE_INSTALL = r'''
import json, os, subprocess, sys
req = json.loads(sys.stdin.read())
py, log = req["python"], "/tmp/lima_install_bt.log"
out = {"steps": [], "imports": {}, "log": log}
with open(log, "a") as logf:
    for name, spec in req["installs"]:
        cmd = [py, "-m", "pip", "install", "--no-index", "--find-links", req["wheels"], spec]
        logf.write("\n$ " + " ".join(cmd) + "\n")
        logf.flush()
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=1500)
        logf.write(r.stdout)
        out["steps"].append({"name": name, "rc": r.returncode, "tail": r.stdout[-900:]})
for mod in ("piper", "evdev"):
    out["imports"][mod] = subprocess.run([py, "-c", "import " + mod], stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL, timeout=120).returncode == 0
if req.get("voice_settings"):
    path = os.path.join(req["base"], "data", "settings", "voice.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(req["voice_settings"], f, indent=2)
    out["voice_written"] = path
print("__LIMA_JSON_START__" + json.dumps(out) + "__LIMA_JSON_END__")
'''


def parse_json(stdout: bytes) -> dict:
    text = stdout.decode("utf-8", errors="replace")
    s, e = text.find(START), text.find(END)
    if s < 0 or e <= s:
        raise RuntimeError(f"No reply from the robot script:\n{text[-600:]}")
    return json.loads(text[s + len(START):e])


def run_remote(exec_fn: ExecFn, code: str, payload: bytes, timeout: float) -> dict:
    rc, out, err = exec_fn(code, payload, timeout)
    if rc != 0:
        raise RuntimeError(f"Robot script failed (rc={rc}): {err.decode('utf-8', 'replace')[-600:]}")
    return parse_json(out)


# ---------------------------------------------------------------------------
# Laptop side
# ---------------------------------------------------------------------------
def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def dist_name(filename: str) -> str:
    """'piper_tts-1.9.0-cp39-abi3-....whl' -> 'piper-tts'; 'evdev-1.9.3.tar.gz' -> 'evdev'."""
    stem = filename[:-len(".tar.gz")] if filename.endswith(".tar.gz") else filename
    return stem.split("-")[0].lower().replace("_", "-").replace(".", "-")


def download_bundle(voice: str) -> None:
    WHEELS_DIR.mkdir(parents=True, exist_ok=True)
    pip = [sys.executable, "-m", "pip", "download", "--disable-pip-version-check", "-d", str(WHEELS_DIR)]
    steps = [
        ("Piper and dependencies (robot wheels)", pip + ["--only-binary=:all:", *ROBOT_PIP_TARGET, PIPER_REQ]),
        ("evdev source (built on the robot)", pip + ["--no-deps", "--no-binary=:all:", EVDEV_REQ]),
        ("setuptools for the evdev build", pip + ["--only-binary=:all:", "--python-version", "3.10",
                                                  "--platform", "any", "setuptools>=77", "wheel"]),
    ]
    for label, cmd in steps:
        print(f"[*] Downloading {label}...")
        if subprocess.call(cmd) != 0:
            raise SystemExit(f"[!] Download failed: {label}")
    onnx = ROOT / "Resources" / "piper" / f"{voice}.onnx"
    if not onnx.exists() or not Path(str(onnx) + ".json").exists():
        print(f"[*] Downloading voice {voice}...")
        if subprocess.call([sys.executable, str(ROOT / "tools" / "download_voices.py"), voice]) != 0:
            raise SystemExit(f"[!] Could not download voice {voice}")


def bundle_files(voice: str) -> dict[str, Path]:
    """Remote path -> local file for everything the robot may need."""
    files = {f"{REMOTE_WHEELS}/{p.name}": p for p in sorted(WHEELS_DIR.glob("*")) if p.is_file()}
    piper_dir = ROOT / "Resources" / "piper"
    for name in (f"{voice}.onnx", f"{voice}.onnx.json"):
        files[f"{REMOTE_BASE}/Resources/piper/{name}"] = piper_dir / name
    return files


def plan(probe: dict, files: dict[str, Path], voice: str, all_wheels: bool = False) -> dict:
    """Decide which files to send and which packages to install."""
    installed = set(probe.get("installed") or {})
    imports = probe.get("imports") or {}
    need_piper = all_wheels or not imports.get("piper")
    need_evdev = all_wheels or not imports.get("evdev")
    evdev_build = {"evdev", "setuptools", "wheel"}
    send = []
    for remote, local in files.items():
        if remote.startswith(REMOTE_WHEELS + "/"):
            name = dist_name(local.name)
            wanted = ((name in evdev_build and need_evdev)
                      or (name not in evdev_build and need_piper and (all_wheels or name not in installed)))
            if not wanted:
                continue
        remote_info = (probe.get("files") or {}).get(remote) or {}
        if remote_info.get("sha256") == sha256_file(local):
            continue
        send.append(remote)
    installs = ([["piper", PIPER_REQ]] if need_piper else []) + ([["evdev", EVDEV_REQ]] if need_evdev else [])
    warnings = []
    if need_evdev and not probe.get("gcc"):
        warnings.append("gcc is missing on the robot, so evdev (foot pedal) cannot be built. "
                        "Once the robot has internet: sudo apt install gcc python3-dev")
    elif need_evdev and probe.get("python_h") is False:
        warnings.append("Python headers are missing on the robot (python3-dev), so the evdev build may fail.")
    if probe.get("py_version") and probe["py_version"] != "3.10":
        warnings.append(f"The robot's venv runs Python {probe['py_version']}; these wheels are for 3.10. "
                        "Change ROBOT_PIP_TARGET and download again.")
    current = None
    try:
        current = json.loads(probe["voice_json"]) if probe.get("voice_json") else None
    except ValueError:
        pass
    return {"send": send, "installs": installs, "warnings": warnings, "current_voice": current,
            "voice_ok": current == VOICE_SETTINGS if voice == DEFAULT_VOICE else (current or {}).get("voice") == voice}


def upload(exec_fn: ExecFn, remote: str, local: Path, start: int, chunk: int) -> None:
    size, sha = local.stat().st_size, sha256_file(local)
    offset = start if 0 < start <= size else 0
    t0, sent = time.time(), 0
    with local.open("rb") as f:
        while offset < size:
            f.seek(offset)
            data = f.read(chunk)
            for attempt in range(3):
                try:
                    reply = run_remote(exec_fn, REMOTE_APPEND % {"path": remote, "offset": offset}, data, 300.0)
                    break
                except Exception as e:  # the Bluetooth link can drop; retry this chunk
                    if attempt == 2:
                        raise
                    print(f"\n    retrying chunk at {offset // 1024} KB ({e})")
                    time.sleep(3)
            offset, sent = reply["size"], sent + len(data)
            rate = sent / max(time.time() - t0, 0.1) / 1024
            print(f"\r    {local.name}: {offset * 100 // size}% ({rate:.0f} KB/s)   ", end="", flush=True)
    print()
    if not run_remote(exec_fn, REMOTE_FINISH % {"path": remote, "sha256": sha}, b"", 120.0).get("ok"):
        raise RuntimeError(f"{local.name} arrived damaged (SHA-256 mismatch); run the tool again.")


@contextlib.contextmanager
def bluetooth_exec(name: str | None, mac: str | None) -> Iterator[ExecFn]:
    """SSH over Bluetooth, set up exactly as bt_fleet_updater.py does."""
    sys.path.insert(0, str(ROOT / "tools"))
    import bt_fleet_updater as fleet

    agent = fleet.WindowsAutoPairAgent()
    agent.start()
    try:
        if mac:
            device = fleet.DiscoveredGigi(name=name or mac, mac=mac.replace("-", ":").upper())
        else:
            print(f"[*] Looking for {name} over Bluetooth...")
            found = [d for d in fleet.discover_windows_gigi_devices(issue_inquiry=True, timeout_multiplier=3)
                     if d.name.lower() == (name or "").lower()]
            if not found:
                raise SystemExit(f"[!] {name} not found. Is it on and paired? (PIN 198420 if asked)")
            device = found[0]
        reachable, info = fleet.probe_rfcomm_and_enable_bt_ssh(device.mac, timeout=7.0)
        if not reachable:
            raise SystemExit(f"[!] {device.name} is not answering on Bluetooth.")
        time.sleep(0.6)
        with fleet.LocalRFCOMMBridge(device.mac, channel=int(info.get("bt_ssh_channel", 2)), connect_timeout=10.0) as bridge:
            hostkey = fleet.resolve_plink_hostkey(bridge.port, timeout=14.0)
            if hostkey is None:
                raise SystemExit("[!] SSH over Bluetooth did not answer (is plink on PATH?). Try again.")
            print(f"[OK] Connected to {device.name} over Bluetooth SSH.")
            yield lambda code, payload, timeout: fleet.run_ssh_python_Over_bridge(
                bridge.port, hostkey, code, payload, timeout=timeout)
    finally:
        agent.stop()


def run(exec_fn: ExecFn, files: dict[str, Path], voice: str, *, check_only: bool, all_wheels: bool,
        keep_voice: bool, chunk: int) -> int:
    probe = run_remote(exec_fn, REMOTE_PROBE, json.dumps({"base": REMOTE_BASE, "paths": sorted(files)}).encode(), 600.0)
    if not probe.get("python"):
        print(f"[!] No venv found in {REMOTE_BASE} (venv/ or .venv/).")
        return 1
    p = plan(probe, files, voice, all_wheels)
    imports = probe.get("imports", {})
    print(f"    Robot venv: {probe['python']} (Python {probe.get('py_version', '?')})")
    print(f"    Piper installed: {'yes' if imports.get('piper') else 'no'}; evdev installed: {'yes' if imports.get('evdev') else 'no'}; gcc: {'yes' if probe.get('gcc') else 'no'}")
    print(f"    Voice settings now: {json.dumps(p['current_voice']) if p['current_voice'] else '(none, uses the code default)'}")
    total = sum(files[r].stat().st_size for r in p["send"])
    print(f"    To send: {len(p['send'])} file(s), {total / 1e6:.1f} MB; to install: {[n for n, _ in p['installs']] or 'nothing'}")
    for w in p["warnings"]:
        print(f"[!] {w}")
    if check_only:
        return 0

    for i, remote in enumerate(p["send"], 1):
        print(f"[*] Sending {i}/{len(p['send'])}: {files[remote].name}")
        upload(exec_fn, remote, files[remote], ((probe.get("files") or {}).get(remote) or {}).get("part", 0), chunk)

    voice_settings = None if keep_voice or p["voice_ok"] else (
        VOICE_SETTINGS if voice == DEFAULT_VOICE else {**VOICE_SETTINGS, "voice": voice})
    if not p["installs"] and not voice_settings:
        print("[OK] Nothing to install.")
        return 0
    print("[*] Installing on the robot (building evdev can take a few minutes)...")
    result = run_remote(exec_fn, REMOTE_INSTALL, json.dumps({
        "python": probe["python"], "wheels": REMOTE_WHEELS, "installs": p["installs"],
        "base": REMOTE_BASE, "voice_settings": voice_settings}).encode(), 1800.0)
    for step in result["steps"]:
        print(f"    {step['name']}: {'OK' if step['rc'] == 0 else 'FAILED'}")
        if step["rc"] != 0:
            print("      " + step["tail"].strip().replace("\n", "\n      "))
    print(f"    Piper voice: {'OK' if result['imports'].get('piper') else 'NOT installed'}")
    print(f"    Foot pedal support (evdev): {'OK' if result['imports'].get('evdev') else 'NOT installed'}")
    if result.get("voice_written"):
        print(f"    Voice set to {voice} in {result['voice_written']}")
    print(f"    Full log on the robot: {result['log']}")
    return 0 if all(result["imports"].values()) else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--name", help="Robot Bluetooth name, for example gigi-198")
    ap.add_argument("--mac", help="Robot Bluetooth address (skips the scan)")
    ap.add_argument("--voice", default=DEFAULT_VOICE)
    ap.add_argument("--check-only", action="store_true", help="Only report what the robot is missing")
    ap.add_argument("--download-only", action="store_true", help="Only download into data/lima_packages/")
    ap.add_argument("--no-download", action="store_true", help="Use data/lima_packages/ as it is")
    ap.add_argument("--all-wheels", action="store_true", help="Send and reinstall every wheel, even if installed")
    ap.add_argument("--keep-voice-settings", action="store_true", help="Do not change data/settings/voice.json")
    ap.add_argument("--chunk-kb", type=int, default=2048, help="Bytes per transfer round, in KB")
    args = ap.parse_args(argv)

    if not args.no_download:
        download_bundle(args.voice)
    if args.download_only:
        print(f"[OK] Bundle ready in {BUNDLE_DIR}")
        return 0
    if not (args.name or args.mac):
        ap.error("give --name (for example gigi-198) or --mac")
    files = bundle_files(args.voice)
    missing = [str(p) for p in files.values() if not p.exists()]
    if missing:
        raise SystemExit(f"[!] Missing local files: {missing}")
    with bluetooth_exec(args.name, args.mac) as exec_fn:
        return run(exec_fn, files, args.voice, check_only=args.check_only, all_wheels=args.all_wheels,
                   keep_voice=args.keep_voice_settings, chunk=args.chunk_kb * 1024)


if __name__ == "__main__":
    sys.exit(main())
