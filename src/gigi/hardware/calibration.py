"""
Load, persist, and assess robot-local motor and gaze calibration profiles.

This module is the filesystem boundary between Gigi's hardware configuration
and the components that drive its servos or map gaze targets. It uses paths
provided by :mod:`gigi.core.config` and Python's standard-library JSON and
filesystem utilities; it does not communicate directly with servo hardware.

Motor profiles contain joint dictionaries with a hardware ``channel``, servo
command limits (``min`` and ``max``), a neutral command (``center``), and optional
calibration and direction information. These values are controller-specific
servo command units, not necessarily angles. Consumers are responsible for
interpreting direction and enforcing valid limits before commanding hardware.

Motor profiles are searched in this order:

1. ``motorData_calibrated_local.json``: robot-local override/backup.
2. ``motorData_calibrated.json``: primary robot-local calibration.
3. ``motorData_calibrated.example.json``: versioned starter template.
4. ``motorData.json``: base hardware mapping.

The primary calibration file is deliberately Git-ignored so software updates
do not overwrite an individual robot's calibration. Initialization is explicit
unless a caller requests it through ``load_motor_calibration(auto_init=True)``.

Loading a profile and verifying physical calibration are distinct operations.
The loader can use a template or built-in mapping, while the calibration check
uses local files and conservative flag/template/dummy-bound heuristics. Neither
operation performs a hardware measurement or comprehensive numeric validation.

Gaze calibration is loaded independently from ``Character/lookat_calibrated.json``
or its project-root fallback. Missing, unreadable, malformed, empty, or incorrectly
typed gaze profiles are skipped, allowing callers to operate without calibration
rather than fail during startup (BUG-261007-14).
"""

import os
import json
import shutil
import logging
from pathlib import Path
from typing import Dict, Any, Optional

from gigi.core.config import PROJECT_ROOT, DATA_DIR

logger = logging.getLogger(__name__)


# --- Built-in motor profile ---

# Servo command bounds and neutral positions are hardware-specific. This
# fallback preserves the historical mapping; its flags alone do not establish
# that the current physical robot has been calibrated.
DEFAULT_MOTOR_MAP: Dict[str, Dict[str, Any]] = {
    "system_calibrated": True,
    "neck": {
        "channel": 1,
        "min": 200,
        "max": 350,
        "center": 275,
        "calibrated": True,
        "direction": "left",
    },
    "torso": {
        "channel": 0,
        "min": 200,
        "max": 400,
        "center": 300,
        "calibrated": True,
        "direction": "left",
    },
    "left_shoulder": {
        "channel": 2,
        "min": 200,
        "max": 400,
        "center": 325,
        "calibrated": True,
        "direction": "down",
    },
    "right_shoulder": {
        "channel": 3,
        "min": 75,
        "max": 300,
        "center": 150,
        "calibrated": True,
        "direction": "up",
    },
    "left_elbow": {
        "channel": 15,
        "min": 275,
        "max": 325,
        "center": 300,
        "calibrated": True,
        "direction": "in",
    },
    "right_elbow": {
        "channel": 14,
        "min": 325,
        "max": 375,
        "center": 350,
        "calibrated": True,
        "direction": "out",
    },
}


# --- Motor profile discovery and initialization ---


def get_motor_calibration_paths() -> list[Path]:
    """Return motor profile candidates in descending search priority.

    Paths are returned whether or not their files currently exist. The local
    backup takes precedence over the primary local file; the versioned template
    and base mapping are fallbacks for loading, not evidence of local calibration.

    Returns:
        list[Path]: Project-root paths ordered as local override, local
        calibration, versioned template, and base hardware mapping.

    Examples:
        >>> paths = get_motor_calibration_paths()
        >>> paths[0].name
        'motorData_calibrated_local.json'
    """
    return [
        PROJECT_ROOT / "motorData_calibrated_local.json",
        PROJECT_ROOT / "motorData_calibrated.json",
        PROJECT_ROOT / "motorData_calibrated.example.json",
        PROJECT_ROOT / "motorData.json",
    ]


def init_local_motor_calibration(force: bool = False) -> Path:
    """Create the primary robot-local motor profile when needed.

    Copy the versioned template if it exists; otherwise write the built-in
    profile. An existing target is left untouched unless ``force`` is true.
    Copying a template does not itself establish physical calibration.

    Args:
        force: Whether to overwrite an existing primary local profile.

    Returns:
        Path: The primary ``motorData_calibrated.json`` path.

    Raises:
        OSError: If the template cannot be copied or the target cannot be written.
        TypeError: If the built-in profile cannot be JSON-serialized.

    Examples:
        >>> local_path = init_local_motor_calibration()
        >>> local_path.name
        'motorData_calibrated.json'
    """
    target = PROJECT_ROOT / "motorData_calibrated.json"
    if target.exists() and not force:
        return target

    example = PROJECT_ROOT / "motorData_calibrated.example.json"
    if example.exists():
        shutil.copyfile(example, target)
        logger.info(f"Initialized local robot calibration file at {target} from template.")
    else:
        save_motor_calibration(DEFAULT_MOTOR_MAP, custom_path=target)
    return target


# --- Local calibration assessment ---


def is_motor_calibrated(custom_path: Optional[Path] = None) -> bool:
    """Assess whether a local profile indicates physical motor calibration.

    Without a custom path, prefer the local backup if it exists, otherwise use
    the primary local file. An unreadable backup does not trigger a retry of the
    primary file. Templates and base mappings are not selected as fallbacks.

    The assessment rejects a missing, unreadable, or non-object JSON profile,
    an explicitly false ``system_calibrated`` flag, and a profile whose joint
    records match the corresponding records in the versioned template.
    Template comparison includes neck, torso, both shoulders, and both elbows
    when those records are present in the template.

    Neck, torso, and both shoulders must each be dictionaries with truthy
    ``calibrated`` flags. At least one of those required joints must have bounds
    different from the dummy interval ``290..310``. Elbows are considered during
    template comparison but are not required by the individual-joint check.

    These are historical calibration heuristics, not schema validation: channel
    assignments, numeric finiteness, bound ordering, and whether ``center`` lies
    between ``min`` and ``max`` are not checked here.

    Args:
        custom_path: Optional profile path to assess instead of the local files.

    Returns:
        bool: Whether the selected profile passes the calibration heuristics.
        Profile read errors are logged and return false. An unreadable example
        template is ignored so local joint checks can still proceed.

    Examples:
        >>> calibrated = is_motor_calibrated()
        >>> isinstance(calibrated, bool)
        True
    """
    if custom_path is not None:
        active_path = Path(custom_path)
    else:
        local_file = PROJECT_ROOT / "motorData_calibrated.json"
        local_backup = PROJECT_ROOT / "motorData_calibrated_local.json"
        active_path = local_backup if local_backup.exists() else local_file

    if not active_path.exists():
        return False

    try:
        with open(active_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        logger.warning(f"Error reading motor calibration file {active_path}: {e}")
        return False

    # Valid JSON can still contain a list, scalar, or null instead of a profile.
    if not isinstance(data, dict):
        logger.warning(f"Motor calibration file {active_path} must contain a JSON object.")
        return False

    # Only an explicitly false system flag vetoes calibration at this stage.
    if data.get("system_calibrated") is False:
        return False

    # Ignore metadata differences: changing a timestamp or system flag should
    # not make otherwise unchanged template joint records count as calibrated.
    example_file = PROJECT_ROOT / "motorData_calibrated.example.json"
    if example_file.exists() and active_path != example_file:
        try:
            with open(example_file, "r", encoding="utf-8") as ef:
                example_data = json.load(ef)
            joints = ["neck", "torso", "left_shoulder", "right_shoulder", "left_elbow", "right_elbow"]
            if isinstance(example_data, dict):
                template_joints = [j for j in joints if j in example_data]
                # An empty or metadata-only template provides no joint evidence.
                if template_joints and all(
                    data.get(j) == example_data.get(j) for j in template_joints
                ):
                    return False
        except Exception:
            # An unavailable comparison template must not prevent assessment
            # of an otherwise readable robot-local profile.
            pass

    required_joints = ["neck", "torso", "left_shoulder", "right_shoulder"]
    has_custom_values = False
    for joint in required_joints:
        joint_data = data.get(joint)
        if not isinstance(joint_data, dict):
            return False
        if not joint_data.get("calibrated", False):
            return False
        # Require at least one non-dummy interval, not a changed center alone.
        if joint_data.get("min") != 290 or joint_data.get("max") != 310:
            has_custom_values = True

    return has_custom_values


def get_calibration_status(custom_path: Optional[Path] = None) -> Dict[str, Any]:
    """Describe the selected local profile and its calibration assessment.

    Uses the same local-file priority as :func:`is_motor_calibrated`. The profile
    is read again to obtain optional ``calibrated_at`` metadata and a diagnostic
    reason; this is not an atomic snapshot if another process modifies the file.

    Args:
        custom_path: Optional profile path to inspect instead of the local files.

    Returns:
        Dict[str, Any]: Status containing:

            * ``calibrated``: Result of the calibration heuristics.
            * ``reason``: ``ok``, ``uncalibrated``, ``system_flag_false``,
              ``uncalibrated_joints``, ``read_error``, or ``file_not_found``.
            * ``local_file_exists``: Whether the selected path currently exists.
            * ``active_path``: Selected path as a string, or ``None`` when no
              default local file exists.
            * ``calibrated_at``: Unmodified profile metadata, or ``None``.

        Read and profile-type errors are represented by ``read_error`` rather
        than propagated.

    Examples:
        >>> status = get_calibration_status()
        >>> "calibrated" in status and "reason" in status
        True
    """
    calibrated = is_motor_calibrated(custom_path=custom_path)
    if custom_path is not None:
        active_path = Path(custom_path)
    else:
        local_file = PROJECT_ROOT / "motorData_calibrated.json"
        local_backup = PROJECT_ROOT / "motorData_calibrated_local.json"
        active_path = local_backup if local_backup.exists() else (local_file if local_file.exists() else None)

    calibrated_at = None
    reason = "ok" if calibrated else "uncalibrated"
    if active_path and active_path.exists():
        try:
            with open(active_path, "r", encoding="utf-8") as f:
                d = json.load(f)
            if not isinstance(d, dict):
                raise ValueError("Motor calibration profile must contain a JSON object.")
            calibrated_at = d.get("calibrated_at")
            if d.get("system_calibrated") is False:
                reason = "system_flag_false"
            elif not calibrated:
                reason = "uncalibrated_joints"
        except Exception:
            reason = "read_error"
    else:
        reason = "file_not_found"

    return {
        "calibrated": calibrated,
        "reason": reason,
        "local_file_exists": active_path is not None and active_path.exists(),
        "active_path": str(active_path) if active_path else None,
        "calibrated_at": calibrated_at,
    }


# --- Motor profile loading and persistence ---


def load_motor_calibration(auto_init: bool = False) -> Dict[str, Dict[str, Any]]:
    """Load motor records from the first readable candidate profile.

    Search the local override, primary local file, versioned template, and base
    mapping in that order. Missing files are skipped; read, JSON, and top-level
    type errors are logged before trying the next candidate. If none succeeds,
    return motor records from the built-in profile.

    Only dictionary entries containing ``channel`` are returned. Top-level
    metadata such as ``system_calibrated`` and ``calibrated_at`` is excluded.
    A readable object with no motor records returns an empty dictionary; it
    does not trigger another fallback. Servo limits and channels are not
    numerically validated, and loading does not imply physical calibration.

    Args:
        auto_init: Whether to initialize the primary local profile when neither
            local file exists. Initialization failures are logged, after which
            the normal search continues.

    Returns:
        Dict[str, Dict[str, Any]]: Joint names mapped to motor records, including
        controller-specific ``min``, ``center``, and ``max`` where supplied.
        Built-in fallback records are not deep-copied.

    Examples:
        >>> motors = load_motor_calibration()
        >>> all(isinstance(record, dict) for record in motors.values())
        True
    """
    local_file = PROJECT_ROOT / "motorData_calibrated.json"
    local_backup = PROJECT_ROOT / "motorData_calibrated_local.json"

    # Avoid creating or overwriting robot-local files during ordinary loading.
    if auto_init and not local_file.exists() and not local_backup.exists():
        try:
            init_local_motor_calibration()
        except Exception as e:
            logger.warning(f"Could not auto-initialize local calibration: {e}")

    for path in get_motor_calibration_paths():
        if path.exists():
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                logger.info(f"Loaded motor calibration from {path}")
                # Keep motor dictionaries, not profile-level metadata.
                return {k: v for k, v in data.items() if isinstance(v, dict) and "channel" in v}
            except Exception as e:
                logger.warning(f"Failed to read {path}: {e}")

    logger.info("Using built-in default motor calibration profile.")
    return {k: v for k, v in DEFAULT_MOTOR_MAP.items() if isinstance(v, dict) and "channel" in v}


def save_motor_calibration(data: Dict[str, Any], custom_path: Optional[Path] = None) -> Path:
    """Write a motor profile and optionally synchronize the local backup.

    By default, write the Git-ignored primary local calibration file. If a local
    backup already exists, update it after the primary write succeeds. A custom
    target disables backup synchronization. Parent directories are not created.

    Writes use indented JSON and are not atomic. Callers should avoid concurrent
    readers/writers when updating calibration and retain any required backups.

    Args:
        data: JSON-serializable profile, including motor records and optional
            metadata. No schema or servo-limit validation is performed.
        custom_path: Optional output path instead of the primary local file.

    Returns:
        Path: The selected output path. Backup synchronization failures are
        logged but do not invalidate a successful primary write.

    Raises:
        OSError: If the primary target cannot be opened or written.
        TypeError: If the profile contains values unsupported by JSON.
        ValueError: If JSON serialization detects a circular reference.

    Examples:
        >>> output_path = save_motor_calibration(
        ...     DEFAULT_MOTOR_MAP, custom_path=Path("motor-profile.json")
        ... )
        >>> output_path.name
        'motor-profile.json'
    """
    target_path = custom_path or (PROJECT_ROOT / "motorData_calibrated.json")
    with open(target_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4)
        f.flush()
        os.fsync(f.fileno())
    logger.info(f"Saved motor calibration to {target_path}")

    # The backup has higher loading priority, so synchronize an existing backup
    # during default saves to keep it from shadowing the newly saved profile.
    local_backup = PROJECT_ROOT / "motorData_calibrated_local.json"
    if custom_path is None and local_backup.exists() and local_backup != target_path:
        try:
            with open(local_backup, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=4)
                f.flush()
                os.fsync(f.fileno())
            logger.info(f"Synced motor calibration to {local_backup}")
        except Exception as e:
            logger.warning(f"Could not sync to {local_backup}: {e}")

    return target_path


# --- Gaze / lookat calibration ---


def load_lookat_calibration() -> Dict[str, Any]:
    """Load optional gaze interpolation data with graceful error recovery.

    Prefer ``Character/lookat_calibrated.json`` over the project-root
    ``lookat_calibrated.json``. Return the first nonempty JSON object. Missing
    files, empty objects, and other JSON root types are skipped. Read and parse
    failures are logged, then the next candidate is attempted (BUG-261007-14).

    The mapping is returned unchanged: interpretation of interpolation points,
    numeric validation, and gaze-to-servo conversion belong to its consumers.
    This function never creates or modifies calibration files.

    Returns:
        Dict[str, Any]: The first usable gaze mapping, or an empty dictionary
        when no candidate can be loaded.

    Examples:
        >>> gaze_profile = load_lookat_calibration()
        >>> isinstance(gaze_profile, dict)
        True
    """
    candidate_paths = [
        PROJECT_ROOT / "Character" / "lookat_calibrated.json",
        PROJECT_ROOT / "lookat_calibrated.json",
    ]
    for path in candidate_paths:
        if path.exists():
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    # Syntactically valid JSON may still be null, a scalar, or
                    # a list. Only nonempty mappings are usable gaze profiles.
                    if isinstance(data, dict) and data:
                        return data
            except Exception as e:
                logger.warning(f"Failed to read {path}: {e}")
    return {}
