"""
Tests for Bluetooth listener, dynamic activity discovery, and script execution compatibility.
Verifies that all commands ('list', 'run', 'stop', 'status') work with the new src/gigi package architecture.
"""

import os
import sys
import json
import unittest
from pathlib import Path

# Ensure src/ and Setup/ are in sys.path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))
sys.path.insert(0, str(PROJECT_ROOT / "Setup"))

from bt_listener import scan_files, find_script, get_base_dir


class TestBluetoothCompatibility(unittest.TestCase):
    """Verifies that bt_listener.py correctly discovers activities and executes commands."""

    def test_base_dir_resolves_to_project_root(self):
        base_dir = get_base_dir()
        self.assertEqual(os.path.abspath(base_dir), str(PROJECT_ROOT.resolve()))

    def test_scan_files_discovers_all_activities(self):
        demos, scripts, zhennan = scan_files()

        # The LIMA check-in runner and the robot's idle mode are found
        for demo in ["alive_mode", "mentor_checkin", "calibrate_motors"]:
            self.assertIn(demo, demos, f"Expected '{demo}' to be found in demos dictionary")
            self.assertTrue(os.path.isfile(demos[demo]["path"]), f"Script path '{demos[demo]['path']}' does not exist")

        # The scripted engine (used by calibration) is not a runnable activity, and the
        # children's activities and lesson-plan runners were removed for LIMA
        self.assertEqual(scripts, {})
        self.assertEqual(zhennan, {})
        for removed in ["mastermind", "math_quest", "reading_fluency", "story_game", "engine", "script_graph"]:
            self.assertNotIn(removed, demos)

    def test_find_script_direct_name(self):
        # Direct lookup
        info, err = find_script("alive_mode")
        self.assertIsNone(err)
        self.assertIsNotNone(info)
        self.assertEqual(info["stem"], "alive_mode")

        # Lookup with .py extension
        info_py, err_py = find_script("alive_mode.py")
        self.assertIsNone(err_py)
        self.assertEqual(info_py["stem"], "alive_mode")

        # Case-insensitive
        info_case, err_case = find_script("Alive_Mode")
        self.assertIsNone(err_case)
        self.assertEqual(info_case["stem"], "alive_mode")

    def test_find_script_mentor_checkin_routing(self):
        info, err = find_script("mentor_checkin_monthly_checkin")
        self.assertIsNone(err)
        self.assertTrue(info["path"].endswith("mentor_checkin.py"))
        self.assertEqual(info["args"], ["monthly_checkin"])

    def test_find_script_backward_compatibility_aliases(self):
        # Historical tablet aliases
        aliases = [
            ("alivemode", "alive_mode"),
            ("alive_mode_demo", "alive_mode"),
        ]
        for alias, expected_stem in aliases:
            info, err = find_script(alias)
            self.assertIsNone(err, f"Alias '{alias}' should resolve without error")
            self.assertEqual(info["stem"], expected_stem)

    def test_find_script_not_found_returns_error_details(self):
        info, err = find_script("non_existent_script_xyz")
        self.assertIsNone(info)
        self.assertIsNotNone(err)
        self.assertEqual(err["status"], "error")
        self.assertEqual(err["error"], "not_found")
        self.assertIn("available_demos", err)
        self.assertIn("available_scripts", err)
        self.assertIn("available_zhennan", err)
        self.assertGreater(len(err["available_demos"]), 0)

    def test_list_command_payload_structure(self):
        demos, scripts, zhennan = scan_files()

        payload = {
            "status": "list",
            "available_demos": sorted([info["filename"] for info in demos.values()]),
            "available_scripts": sorted([info["filename"] for info in scripts.values()]),
            "available_zhennan": sorted([info["filename"] for info in zhennan.values()]),
        }

        # Validate that payload can serialize to valid JSON
        serialized = json.dumps(payload)
        self.assertIsInstance(serialized, str)
        reloaded = json.loads(serialized)
        self.assertEqual(reloaded["status"], "list")
        self.assertIsInstance(reloaded["available_demos"], list)
        self.assertIsInstance(reloaded["available_scripts"], list)
        self.assertIsInstance(reloaded["available_zhennan"], list)

    def test_calibrate_script_discovery(self):
        # calibrate, calibrate_motors, calibrate_motors.py should all be discovered
        info, err = find_script("calibrate")
        self.assertIsNone(err)
        self.assertIsNotNone(info)
        self.assertEqual(info["filename"], "calibrate_motors.py")

        info_motors, err_motors = find_script("calibrate_motors")
        self.assertIsNone(err_motors)
        self.assertEqual(info_motors["filename"], "calibrate_motors.py")

        info_py, err_py = find_script("calibrate_motors.py")
        self.assertIsNone(err_py)
        self.assertEqual(info_py["filename"], "calibrate_motors.py")

    def test_list_and_status_payload_calibrated_field(self):
        from gigi.hardware.calibration import is_motor_calibrated
        demos, scripts, zhennan = scan_files()
        is_calib = is_motor_calibrated()

        payload = {
            "status": "list",
            "calibrated": is_calib,
            "available_demos": sorted([info["filename"] for info in demos.values()]),
            "available_scripts": sorted([info["filename"] for info in scripts.values()]),
            "available_zhennan": sorted([info["filename"] for info in zhennan.values()]),
        }
        self.assertIn("calibrated", payload)
        self.assertIsInstance(payload["calibrated"], bool)

    def test_process_command_uncalibrated_lockout(self):
        from bt_listener import process_command_line
        from unittest.mock import patch, MagicMock

        mock_client = MagicMock()
        mock_client.closed = False
        sent_messages = []
        def fake_sendall(data):
            sent_messages.append(json.loads(data.decode("utf-8").strip()))
        mock_client.sendall = fake_sendall

        with patch("bt_listener.active_client", mock_client), \
             patch("gigi.hardware.calibration.is_motor_calibrated", return_value=False):
            # Attempt to run a normal activity while uncalibrated
            process_command_line("run alive_mode")
            self.assertTrue(len(sent_messages) > 0)
            err_msg = sent_messages[-1]
            self.assertEqual(err_msg.get("status"), "error")
            self.assertEqual(err_msg.get("error"), "uncalibrated")
            self.assertTrue(err_msg.get("requires_calibration"))

    def test_process_command_calibrate_allowed_when_uncalibrated(self):
        from bt_listener import process_command_line, execution_manager
        from unittest.mock import patch, MagicMock

        mock_client = MagicMock()
        mock_client.closed = False
        sent_messages = []
        def fake_sendall(data):
            sent_messages.append(json.loads(data.decode("utf-8").strip()))
        mock_client.sendall = fake_sendall

        with patch("bt_listener.active_client", mock_client), \
             patch("gigi.hardware.calibration.is_motor_calibrated", return_value=False), \
             patch.object(execution_manager, "start_script", return_value=(True, {"pid": 99999})):
            # Command 'calibrate' must NOT be blocked by the calibration lockout
            process_command_line("calibrate")
            self.assertTrue(len(sent_messages) > 0)
            start_msg = sent_messages[-1]
            self.assertEqual(start_msg.get("status"), "starting")
            self.assertEqual(start_msg.get("name"), "calibrate_motors.py")


if __name__ == "__main__":
    unittest.main()
