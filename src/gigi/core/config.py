"""
Central configuration shared by Gigi's runtime and subsystems.

This module defines repository-relative resource paths, runtime selection,
hardware acceleration preferences, subsystem feature flags, network defaults,
gaze-tracking parameters, and servo-controller settings. Keeping these values
together gives the robot application and host-side development tools a common
configuration contract.

Runtime selection targets the physical Orange Pi 5 Pro robot and developer
machines running Linux, macOS, or Windows. By default, any Linux platform is
treated as the robot; macOS and Windows are treated as hosts. This is an OS
heuristic, not Orange Pi hardware detection, so Linux developer machines should
set GIGI_IS_ROBOT=false. GIGI_IS_ROBOT=true can explicitly select robot mode on
any platform.

Environment variables are read once when this module is imported. Boolean
overrides accept "true", "1", or "yes", case-insensitively; any other supplied
value selects False. NPU preferences can be overridden independently using
GIGI_USE_NPU_TRANSCRIPTION, GIGI_USE_NPU_SPEAKER, and
GIGI_USE_NPU_PRONUNCIATION. These flags express configuration preferences;
they do not probe for an available RK3588 NPU or installed NPU runtime.

Networking defaults can be overridden with ROBOT_IP, TCP_PORT, and
RFCOMM_CHANNEL. Port and channel overrides must be integer strings. Remaining
constants are configured directly in this module.
"""

import os
import sys
from pathlib import Path


def _env_int(name: str, default: int) -> int:
    value = os.environ.get(name)
    if not value:
        return default
    try:
        return int(value)
    except ValueError:
        return default


# ============================================================================
# Filesystem & Asset Paths
# ============================================================================

# Resolve paths from this file rather than the process's working directory.
CORE_DIR = Path(__file__).resolve().parent  # src/gigi/core/
GIGI_PKG_DIR = CORE_DIR.parent  # src/gigi/
SRC_DIR = GIGI_PKG_DIR.parent  # src/
PROJECT_ROOT = SRC_DIR.parent  # Repository root, the parent of src/.

# Repository-relative locations, represented as pathlib.Path objects.
ASSETS_DIR = PROJECT_ROOT / "Assets"  # Shared application assets.
RESOURCES_DIR = PROJECT_ROOT / "Resources"  # Supporting runtime resources.
SETUP_DIR = PROJECT_ROOT / "Setup"  # Installation and setup resources.
DATA_DIR = PROJECT_ROOT / "data"  # Application data directory.

# String paths retain trailing slashes for existing path-concatenation callers.
CHARACTER_FOLDER = str(PROJECT_ROOT / "Character") + "/"
base_assets_path = str(ASSETS_DIR) + "/"
BASE_ASSETS_PATH = base_assets_path


# ============================================================================
# Platform Runtime & Hardware Acceleration (NPU/RK3588)
# ============================================================================

# Virtual robot mode (see docs/VIRTUAL_ROBOT.md). When enabled, hearing, speech,
# vision, and servos are replaced by software stand-ins driven from the Virtual
# Robot Console, and robot hardware (I2C, NPU) is never opened.
VIRTUAL_ROBOT: bool = os.environ.get("GIGI_VIRTUAL", "false").lower() in ("true", "1", "yes")

# Virtual mode always selects host mode. Otherwise an explicit override takes
# precedence over the platform heuristic. Without an override, all Linux
# machines select robot mode, including Linux development hosts; macOS and
# Windows select host mode.
_env_is_robot = os.environ.get("GIGI_IS_ROBOT")
if VIRTUAL_ROBOT:
    IS_ROBOT = False
elif _env_is_robot is not None:
    IS_ROBOT = _env_is_robot.lower() in ("true", "1", "yes")
else:
    IS_ROBOT = sys.platform.startswith("linux")

# Orange Pi 5 Pro / RK3588 NPU preferences; these do not detect hardware.
# Transcription acceleration defaults to enabled in robot mode.
USE_NPU_TRANSCRIPTION: bool = os.environ.get(
    "GIGI_USE_NPU_TRANSCRIPTION", str(IS_ROBOT)
).lower() in ("true", "1", "yes")

# Speaker-processing acceleration defaults to disabled on every platform.
USE_NPU_SPEAKER: bool = os.environ.get(
    "GIGI_USE_NPU_SPEAKER", "false"
).lower() in ("true", "1", "yes")

# Pronunciation-processing acceleration defaults to enabled in robot mode.
USE_NPU_PRONUNCIATION: bool = os.environ.get(
    "GIGI_USE_NPU_PRONUNCIATION", str(IS_ROBOT)
).lower() in ("true", "1", "yes")


# ============================================================================
# Subsystem Feature Flags
# ============================================================================

# Boolean switches controlling which application subsystems are enabled.
HAS_FACE: bool = True  # Facial presentation.
# Face character drawn on the robot screen (see expression/face_definitions.py).
# "lima" is the LIMA peer-mentor face; "fuzzy" is the original Gigi face.
DEFAULT_FACE: str = os.environ.get("GIGI_FACE", "lima")
HAS_SPEECH: bool = True  # Spoken output.
HAS_VISEME: bool = True  # Speech-synchronized mouth shapes.
HAS_HEARING: bool = True  # Audio input and listening.
# Push-to-talk foot pedal (perception/push_to_talk.py): auto = use it when plugged in, on, or off.
PUSH_TO_TALK: str = os.environ.get("GIGI_PUSH_TO_TALK", "auto").lower()
PUSH_TO_TALK_DEVICE: str = os.environ.get("GIGI_PTT_DEVICE", "")
# Audio kept after the pedal is released, so the last word is not clipped (seconds).
PUSH_TO_TALK_RELEASE_TAIL: float = float(os.environ.get("GIGI_PTT_RELEASE_TAIL", "0.4"))
# Longest single hold before the robot stops recording on its own (seconds).
PUSH_TO_TALK_MAX_HOLD: float = float(os.environ.get("GIGI_PTT_MAX_HOLD", "120"))
HAS_VISION: bool = True  # Visual perception.
# Physical movement in robot mode; virtual mode uses a software joint model, never servos.
HAS_MOVEMENT: bool = IS_ROBOT or VIRTUAL_ROBOT
HAS_CONVERSATION: bool = True  # Conversational interaction.


# ============================================================================
# Networking & Telemetry (TCP/Bluetooth RFCOMM)
# ============================================================================

# Robot endpoint address; defaults to IPv4 loopback for local communication.
DEFAULT_ROBOT_IP = os.environ.get("ROBOT_IP", "127.0.0.1")

# TCP port number used by the daemon/network connection; defaults to 5005.
DEFAULT_TCP_PORT = _env_int("TCP_PORT", 5005)

# Bluetooth RFCOMM channel number, not a TCP port; defaults to channel 1.
DEFAULT_RFCOMM_CHANNEL = _env_int("RFCOMM_CHANNEL", 1)


# ============================================================================
# Kinematic & Gaze Tracking Parameters
# ============================================================================

# Dimensionless follow-offset thresholds in the tracking coordinate system.
# These are not angles in degrees or physical distances.
FOLLOW_TORSO_OFFSET: float = 0.5  # Torso-follow offset threshold.
FOLLOW_NECK_OFFSET: float = 0.25  # Neck-follow offset threshold.
FOLLOW_EYES_OFFSET: float = 0.1  # Eye-follow offset threshold.

# Dimensionless proportional ratios applied to torso and neck offsets.
OFFSET_TORSO_RATIO: float = 0.3  # Torso offset scaling factor.
OFFSET_NECK_RATIO: float = 0.2  # Neck offset scaling factor.

# Follow durations/intervals in seconds for torso and neck tracking.
TORSO_FOLLOW_DURATION: float = 1.0
NECK_FOLLOW_DURATION: float = 1.0


# ============================================================================
# Servo Bus Hardware (I2C/PCA9685)
# ============================================================================

# Linux SMBus/I2C bus index for the Orange Pi 5 Pro servo-controller connection.
# Physical Pins 3 & 5 (SDA.1 / SCL.1, Assm_CIRCUIT.jpg) map to I2C bus 1 (i2c1-m4);
# Physical Pins 7 & 15 map to I2C bus 5 (i2c5-m3).
SMBUS_INTERFACE: int = _env_int("GIGI_I2C_BUS", 1)
SMBUS_FALLBACK_INTERFACES: tuple[int, ...] = (1, 5)

# PCA9685 controller's 7-bit I2C address, expressed in hexadecimal.
PCA9685_ADDRESS: int = 0x40

# Servo PWM output frequency in hertz (50 Hz corresponds to a 20 ms period).
PWM_FREQUENCY: int = 50
