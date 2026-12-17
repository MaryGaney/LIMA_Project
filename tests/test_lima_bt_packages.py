"""Tests for tools/lima_bt_packages.py: the robot-side scripts run locally in a temp folder."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import lima_bt_packages as pk  # noqa: E402


def local_exec(code: str, payload: bytes, timeout: float):
    r = subprocess.run([sys.executable, "-c", code], input=payload, capture_output=True, timeout=timeout)
    return r.returncode, r.stdout, r.stderr


class TestPackageBundle(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.local = self.tmp / "laptop"
        self.local.mkdir()
        self.remote = self.tmp / "robot"
        (self.remote / "venv" / "bin").mkdir(parents=True)

    def test_dist_names(self):
        self.assertEqual(pk.dist_name("piper_tts-1.9.0-cp39-abi3-manylinux_2_17_aarch64.whl"), "piper-tts")
        self.assertEqual(pk.dist_name("evdev-1.9.3.tar.gz"), "evdev")
        self.assertEqual(pk.dist_name("onnxruntime-1.23.2-cp310-cp310-manylinux_2_28_aarch64.whl"), "onnxruntime")

    def test_upload_resumes_and_verifies(self):
        src = self.local / "voice.onnx"
        src.write_bytes(bytes(range(256)) * 400)  # 100 KB
        dest = str(self.remote / "Resources" / "piper" / "voice.onnx")
        # an earlier, interrupted transfer left 30 KB behind
        Path(dest + ".part").parent.mkdir(parents=True)
        Path(dest + ".part").write_bytes(src.read_bytes()[:30_000])
        pk.upload(local_exec, dest, src, 30_000, chunk=16_384)
        self.assertEqual(Path(dest).read_bytes(), src.read_bytes())
        self.assertFalse(Path(dest + ".part").exists())

    def test_damaged_upload_is_rejected(self):
        src = self.local / "a.whl"
        src.write_bytes(b"x" * 5000)
        dest = str(self.remote / "wheels" / "a.whl")
        Path(dest + ".part").parent.mkdir(parents=True)
        Path(dest + ".part").write_bytes(b"y" * 4000)  # wrong bytes, resumed from 4000
        with self.assertRaises(RuntimeError):
            pk.upload(local_exec, dest, src, 4000, chunk=4096)
        self.assertFalse(Path(dest).exists())

    def test_probe_and_plan_send_only_missing(self):
        wheels = self.local / "wheels"
        wheels.mkdir()
        for name in ("piper_tts-1.9.0-cp39-abi3-x.whl", "numpy-2.2.6-cp310-x.whl",
                     "evdev-1.9.3.tar.gz", "setuptools-84.0-py3-none-any.whl"):
            (wheels / name).write_bytes(name.encode())
        voice = self.local / "v.onnx"
        voice.write_bytes(b"voice")
        rw = str(self.remote / "wheels")
        files = {f"{rw}/{p.name}": p for p in wheels.iterdir()}
        files[str(self.remote / "v.onnx")] = voice
        (self.remote / "v.onnx").write_bytes(b"voice")  # already on the robot

        probe = pk.run_remote(local_exec, pk.REMOTE_PROBE,
                              json.dumps({"base": str(self.remote), "paths": sorted(files)}).encode(), 60)
        self.assertIsNone(probe["python"])  # the temp venv has no real interpreter
        self.assertTrue(probe["files"][str(self.remote / "v.onnx")]["sha256"])

        probe.update(installed={"numpy": "1.26.4"}, imports={"piper": False, "evdev": True}, gcc=True)
        with mock.patch.object(pk, "REMOTE_WHEELS", rw):
            p = pk.plan(probe, files, pk.DEFAULT_VOICE)
        sent = sorted(Path(r).name for r in p["send"])
        self.assertEqual(sent, ["piper_tts-1.9.0-cp39-abi3-x.whl"], "numpy installed, evdev works, voice same")
        self.assertEqual(p["installs"], [["piper", pk.PIPER_REQ]])
        self.assertFalse(p["voice_ok"])

    def test_plan_warns_without_gcc_and_keeps_matching_voice(self):
        probe = {"installed": {}, "imports": {"piper": True, "evdev": False}, "gcc": False, "files": {},
                 "voice_json": json.dumps(pk.VOICE_SETTINGS)}
        p = pk.plan(probe, {}, pk.DEFAULT_VOICE)
        self.assertEqual(p["installs"], [["evdev", pk.EVDEV_REQ]])
        self.assertTrue(any("gcc" in w for w in p["warnings"]))
        self.assertTrue(p["voice_ok"])

    def test_voice_matches_code_default(self):
        from gigi.core.voice_settings import DEFAULT_RATE, DEFAULT_VOICE

        self.assertEqual(pk.DEFAULT_VOICE, DEFAULT_VOICE)
        self.assertEqual(pk.VOICE_SETTINGS["rate"], DEFAULT_RATE)


if __name__ == "__main__":
    unittest.main()
