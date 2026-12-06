"""
Calibrated motor positioning, trajectory generation, and execution for Gigi.

This module bridges the expression layer's gestures and the hardware layer's
``PCA9685Controller``. Named joints use calibration records loaded by
``load_motor_calibration``; each record supplies a controller channel, minimum
and maximum PWM counts, a neutral center, and a calibration flag. Controller
availability and device detection are delegated to the hardware layer.

Motor coordinates
-----------------
Expression commands normally use normalized coordinates in [-1.0, 1.0].
Negative and positive coordinates are mapped separately around the calibrated
center PWM, rather than assuming that the center bisects the usable range
(BUG-261007-10). This is a joint-space mapping, not Cartesian inverse kinematics.
Named normalized commands are limited to [-0.95, 0.95] for endpoint clearance.
Integers outside [-10, 10] are instead interpreted as raw PWM counts.

Trajectory design
-----------------
Trajectories contain relative timestamps and motor-command dictionaries.
``smooth_sequence`` eases from tracked positions to a target pose;
``interpolate_sequence`` densifies sparse multi-joint keyframes. Both use
half-cosine ease-in/ease-out interpolation, giving zero endpoint velocity for
each interpolated segment. Although cosine and cubic easing are often used
for minimum-jerk-like smoothing, this implementation is not the classical
quintic minimum-jerk trajectory and does not guarantee continuous acceleration
or jerk across keyframes.

Safety and lifecycle
--------------------
Physical commands are blocked unless local calibration is available or the
caller explicitly enables ``allow_uncalibrated``. Known named joints are
bounded by their calibration limits; integer channel commands bypass that
named-joint mapping and must be supplied as hardware-safe raw PWM values.

Positions are commanded values, not encoder measurements. Background execution
uses daemon threads and cooperative stop events; concurrent callers are not
serialized. Applications should coordinate access to the controller and call
``release`` when PWM signals should be disabled. Release disables PWM output;
it does not close the controller or stop an already running movement thread.

Dependencies include Python's standard library, Gigi's hardware/calibration
modules, the controller backend required on the target device, and
``BASIC_GESTURES`` from the expression layer.

Example:
    After local motor calibration, execute a predefined gesture::

        movement = Movement()
        worker = movement.movement_thread("wave")
        worker.start()
        worker.join()
        movement.release()

    An unknown gesture name produces an empty, no-op sequence.
"""

import sys
import time
import math
import logging
import threading
from copy import deepcopy
from typing import Dict, List, Union, Optional, Any

from gigi.hardware.motors import PCA9685Controller
from gigi.hardware.calibration import load_motor_calibration, is_motor_calibrated
from gigi.expression.gesture_definitions import BASIC_GESTURES

logger = logging.getLogger(__name__)


# --- Calibrated movement controller ---


class Movement:
    """Manage joint-space motor commands, trajectories, and gesture execution.

    Calibration is checked once during construction. Unless explicitly
    overridden, an uncalibrated instance refuses motion while still allowing
    PWM release. An enabled instance immediately moves calibrated joints home.

    Args:
        verbose: Enable debug logging for named commands in ``move_motors``.
        allow_uncalibrated: Explicitly bypass the global calibration lockout.
            This does not calibrate the robot or make raw channel commands safe.

    Attributes:
        verbose: Whether named multi-motor commands emit debug logs.
        allow_uncalibrated: Whether the calibration lockout is bypassed.
        is_calibrated: Calibration status captured during initialization.
        motors: Hardware controller used to send PWM commands.
        motor_map: Loaded joint calibration records.
        current_positions: Last commanded PWM counts. Initially contains
            centers for calibrated named joints; integer-channel commands are
            tracked under their stringified channel numbers.

    Raises:
        Exception: Calibration loading or hardware initialization/execution
            errors propagate from their respective dependencies.

    Example:
        Construct only after installing the required hardware backend::

            movement = Movement(verbose=True)
            movement.home_position()
            movement.release()
    """

    # --- Initialization and safety state ---

    def __init__(
        self,
        verbose: bool = False,
        allow_uncalibrated: bool = False,
        auto_home: bool = True,
    ):
        """Load calibration, initialize hardware, and home enabled joints.

        Args:
            verbose: Enable named-command debug logging.
            allow_uncalibrated: Bypass the calibration lockout when True.

        Returns:
            None.

        Raises:
            Exception: Errors from calibration loading, controller
                initialization, or the initial home movement are propagated.

        Notes:
            Construction can move hardware and block while homing. Even when
            movement is locked out, the controller is initialized so that
            ``release`` remains available.
        """
        self.verbose = verbose
        self.allow_uncalibrated = allow_uncalibrated
        self.is_calibrated = is_motor_calibrated()
        self.motors = PCA9685Controller()
        self.motor_map = load_motor_calibration()
        self.current_positions: Dict[str, int] = {
            m: self.motor_map[m]["center"]
            for m in self.motor_map
            if self.motor_map[m].get("calibrated", False)
        }

        if not self.is_calibrated and not self.allow_uncalibrated:
            logger.warning(
                "[Movement Lockout] Motors are UNCALIBRATED! Physical movement is LOCKED to protect hardware. "
                "Please run motor calibration via Bluetooth or 'gigi calibrate' before commanding movement."
            )
        elif auto_home:
            self.home_position()

    # --- Motor coordinates and direct commands ---

    def move_single_motor(self, motor: str, angle: Union[int, float]) -> bool:
        """Command one named joint using its calibrated PWM bounds.

        Args:
            motor: Joint name in ``motor_map``.
            angle: Normalized coordinate, or a raw PWM integer outside
                [-10, 10]. See ``get_angle`` for conversion details.

        Returns:
            True if a known joint's command was sent; False if movement is
            locked out or the joint name is unknown.

        Raises:
            TypeError: The angle cannot be converted to a numeric value.
            ValueError: Numeric conversion fails, including a normalized NaN.
            Exception: Calibration-record or controller errors propagate.

        Notes:
            The tracked position is updated before the hardware write. A
            successful return means the command was sent, not that physical
            position was measured or verified.
        """
        if not self.is_calibrated and not self.allow_uncalibrated:
            logger.warning(f"[Movement Lockout] Blocked move_single_motor('{motor}') - robot is uncalibrated.")
            return False

        if motor in self.motor_map:
            channel = self.motor_map[motor]["channel"]
            raw_angle = self.get_angle(angle, motor)
            clip_angle = max(min(raw_angle, self.motor_map[motor]["max"]), self.motor_map[motor]["min"])
            self.current_positions[motor] = clip_angle
            self.motors.set_pwm(channel, 0, clip_angle)
            return True
        return False

    def get_angle(self, angle: Union[int, float], motor: str) -> int:
        """Convert a joint command to bounded raw PWM counts.

        For a known joint, normalized negative values scale the distance from
        center to minimum; positive values scale the distance from center to
        maximum. This preserves an asymmetric calibrated neutral position
        (BUG-261007-10). Conversion truncates toward zero before final clipping.

        Args:
            angle: Normalized coordinate or raw PWM integer. Only integers
                greater than 10 or less than -10 select the raw-PWM path;
                floats, including large ones, select the normalized path.
            motor: Joint name used to look up calibration.

        Returns:
            Bounded raw PWM counts for known joints. For an unknown name,
            returns ``int(angle)`` without calibration or clipping.

        Raises:
            TypeError: The value or calibration bounds have incompatible types.
            ValueError: The value cannot be converted, including NaN.
            OverflowError: An unknown joint's infinite value cannot be
                converted to an integer.
            KeyError: A known joint's required calibration fields are missing.

        Example:
            For a known joint, ``get_angle(0.0, joint_name)`` returns its
            calibrated center. ``get_angle(300, joint_name)`` clips raw count
            300 to that joint's minimum and maximum.
        """
        if motor not in self.motor_map:
            return int(angle)
        m_min = self.motor_map[motor]["min"]
        m_max = self.motor_map[motor]["max"]
        m_center = self.motor_map[motor].get("center", (m_min + m_max) / 2.0)

        if isinstance(angle, int) and (angle > 10 or angle < -10):
            # Raw PWM commands use the full calibrated interval.
            return max(min(angle, m_max), m_min)
        else:
            # Leave a five-percent margin at normalized endpoints. Mapping each
            # side independently keeps zero at the actual calibrated center.
            clamped = max(min(float(angle), 0.95), -0.95)
            if clamped <= 0.0:
                raw = int(m_center + clamped * (m_center - m_min))
            else:
                raw = int(m_center + clamped * (m_max - m_center))
            return max(min(raw, m_max), m_min)

    def calc_normalized_angle(self, motor: str) -> float:
        """Express a tracked joint position in normalized coordinates.

        This is the piecewise inverse of the center-relative PWM mapping,
        subject to rounding and clipping. It uses commanded state rather than
        hardware feedback.

        Args:
            motor: Joint name whose tracked position should be converted.

        Returns:
            A value in [-1.0, 1.0] for valid calibration data. Returns 0.0 for
            unknown joints, zero-width ranges, or a degenerate relevant
            half-range. Missing tracked positions default to the center.

        Raises:
            KeyError: Required calibration bounds are missing.
            TypeError: Calibration or tracked-position values are nonnumeric.
        """
        if motor not in self.motor_map:
            return 0.0
        m_min = self.motor_map[motor]["min"]
        m_max = self.motor_map[motor]["max"]
        m_center = self.motor_map[motor].get("center", (m_min + m_max) / 2.0)
        angle = self.current_positions.get(motor, m_center)
        if m_max == m_min:
            return 0.0
        if angle <= m_center:
            # Guard each denominator separately: an endpoint center can leave
            # one half-range empty even when the overall range is nonzero.
            if m_center > m_min:
                return float(max(-1.0, min(0.0, (angle - m_center) / (m_center - m_min))))
            return 0.0
        else:
            if m_max > m_center:
                return float(max(0.0, min(1.0, (angle - m_center) / (m_max - m_center))))
            return 0.0

    def move_motors(self, motors_: Dict[Union[str, int], Union[float, int]]) -> None:
        """Send the commands for one multi-joint frame.

        Writes are issued sequentially to the controller; this is not an
        atomic hardware update.

        Args:
            motors_: Mapping of known joint names to normalized/raw commands,
                or integer controller channels to raw PWM counts. An empty
                mapping is a no-op. Other key types are ignored.

        Returns:
            None.

        Raises:
            KeyError: A string key is not a known joint or lacks calibration.
            TypeError: A command cannot be converted to the required number.
            ValueError: Numeric conversion fails, including NaN.
            OverflowError: A raw-channel infinite value cannot become an int.
            Exception: Controller errors propagate.

        Notes:
            Integer channels bypass named-joint bounds and normalization.
            Callers must validate their raw values. A frame can be partially
            applied if a later command fails.
        """
        if not self.is_calibrated and not self.allow_uncalibrated:
            logger.warning("[Movement Lockout] Blocked move_motors() - robot is uncalibrated.")
            return

        for motor, angle in motors_.items():
            if isinstance(motor, int):
                self.current_positions[str(motor)] = int(angle)
                self.motors.set_pwm(motor, 0, int(angle))
            elif isinstance(motor, str):
                raw_angle = self.get_angle(angle, motor)
                self.current_positions[motor] = raw_angle
                if self.verbose:
                    logger.debug(f"Moving {motor} (ch {self.motor_map[motor]['channel']}) to {raw_angle}")
                self.motors.set_pwm(self.motor_map[motor]["channel"], 0, raw_angle)

    # --- Trajectory generation and sparse-keyframe interpolation ---

    def smooth_sequence(
        self, motors_: Dict[str, float], duration: float = 2.0, number_steps: int = 60
    ) -> List[Dict[str, Any]]:
        """Generate a cosine-eased trajectory from tracked state to a pose.

        For fractional progress ``r``, the easing weight is
        ``(1 - cos(pi * r)) / 2``. Each joint's raw PWM is blended with this
        shared weight, coordinating joint-space progress without solving for
        a Cartesian end-effector path. Generation does not command hardware.

        Args:
            motors_: Target named-joint commands interpreted by ``get_angle``.
                The optional ``"duration"`` entry is ignored here; timing comes
                from the explicit ``duration`` argument.
            duration: Total relative time in seconds; callers should supply
                a finite, nonnegative value.
            number_steps: Number of output frames. Values at or below zero
                produce an empty list; one produces the target at time zero.

        Returns:
            Frames containing ``"time"`` in seconds and ``"motors"`` mapped to
            rounded raw PWM integers. With at least two frames, the first is
            the starting pose and the last is the target at ``duration``.

        Raises:
            TypeError: Parameters or motor values have incompatible types.
            ValueError: Motor values cannot be converted, including NaN.
            OverflowError: A nonfinite interpolated value cannot be rounded.
            KeyError: Required calibration fields are missing.

        Notes:
            Missing tracked positions use the joint's center, or zero if the
            joint is unknown. Generated named-joint frames contain raw integer
            counts; normal servo counts exceed the raw-PWM detection threshold.
        """
        current_motors = self.current_positions
        seq = []
        # Avoid division by zero for the single-frame case.
        delta_t = duration / max(number_steps - 1, 1)

        for t in range(number_steps):
            ratio = t / (number_steps - 1) if number_steps > 1 else 1.0
            mu2 = (1.0 - math.cos(ratio * math.pi)) / 2.0
            seq_step = {"time": delta_t * t, "motors": {}}

            for motor, angle in motors_.items():
                if motor == "duration":
                    continue
                target_raw = self.get_angle(angle, motor)
                start_raw = current_motors.get(
                    motor,
                    self.motor_map.get(motor, {}).get("center", 0),
                )
                val = start_raw * (1.0 - mu2) + target_raw * mu2
                seq_step["motors"][motor] = int(round(val))
            # Keep frames independent so later edits cannot share motor maps.
            seq.append(deepcopy(seq_step))

        return seq

    def is_sparse_sequence(self, motor_seq: List[Dict[str, Any]]) -> bool:
        """Determine whether a sequence needs densification.

        Args:
            motor_seq: Ordered frames with numeric ``"time"`` entries.

        Returns:
            False for non-list or empty input. True for a single frame or
            any consecutive timestamp gap greater than 0.15 seconds; otherwise
            False.

        Raises:
            KeyError: A frame in a multi-frame list lacks ``"time"``.
            TypeError: Frames or timestamps do not support indexing/subtraction.

        Notes:
            This is a spacing heuristic, not sequence validation. It does not
            sort frames or check timestamp finiteness.
        """
        if not isinstance(motor_seq, list) or len(motor_seq) == 0:
            return False
        if len(motor_seq) == 1:
            return True
        for i in range(len(motor_seq) - 1):
            if motor_seq[i + 1]["time"] - motor_seq[i]["time"] > 0.15:
                return True
        return False

    def interpolate_sequence(
        self, motor_seq: List[Dict[str, Any]], steps_per_second: int = 30
    ) -> List[Dict[str, Any]]:
        """Densify multi-joint keyframes with piecewise cosine easing.

        Each animated joint gets an implicit starting control point at time
        zero from tracked state or its calibration center. Joint-specific
        keyframes are converted to raw PWM, sorted, and deduplicated before
        all joints are sampled on a shared time grid.

        Args:
            motor_seq: Frames with finite, nonnegative ``"time"`` values and
                ``"motors"`` dictionaries. Named joints must exist in
                ``motor_map``; integer channels carry raw PWM values.
            steps_per_second: Desired sampling density, normally positive.
                The implementation always generates at least two frames when
                interpolation is performed.

        Returns:
            Dense frames with times rounded to four decimal places and motor
            values rounded to integers. Returns the input unchanged for
            non-list/empty input, no recognized motors, no timestamps, or a
            nonpositive end time.

        Raises:
            KeyError: A motor-bearing keyframe lacks a required timestamp or
                calibration field.
            TypeError: Frames, timestamps, motor maps, or values are malformed.
            ValueError: Numeric conversion fails, including NaN in calculations.
            OverflowError: A nonfinite step count or value cannot become an int.

        Notes:
            This method is not a general-purpose input validator. For ordinary
            segment interpolation, each animated joint should have a final
            keyframe at the sequence end. If a joint ends earlier, the existing
            algorithm uses its first-to-last interval beyond that endpoint,
            rather than explicitly holding the final value.

            Integer-channel initial positions are looked up with integer keys,
            whereas ``move_motors`` tracks those channels with string keys.
            Such channels therefore normally start at the zero fallback.
        """
        if not isinstance(motor_seq, list) or not motor_seq:
            return motor_seq

        animated_motors = set()
        for kf in motor_seq:
            if isinstance(kf, dict) and "motors" in kf:
                for m in kf["motors"].keys():
                    if isinstance(m, str) and m in self.motor_map:
                        animated_motors.add(m)
                    elif isinstance(m, int):
                        animated_motors.add(m)

        if not animated_motors:
            return motor_seq

        times = [kf["time"] for kf in motor_seq if isinstance(kf, dict) and "time" in kf]
        if not times:
            return motor_seq
        end_time = max(times)
        if end_time <= 0:
            return motor_seq

        control_points = {}
        for motor in animated_motors:
            curr_val = self.current_positions.get(
                str(motor) if isinstance(motor, int) else motor,
                self.motor_map.get(motor, {}).get("center", 0),
            )
            pts = [(0.0, curr_val)]

            for kf in motor_seq:
                if isinstance(kf, dict) and "motors" in kf and motor in kf["motors"]:
                    target_val = kf["motors"][motor]
                    raw_target = self.get_angle(target_val, motor) if isinstance(motor, str) else target_val
                    pts.append((kf["time"], raw_target))

            pts.sort(key=lambda x: x[0])
            cleaned_pts = []
            for t, val in pts:
                # A later point replaces a near-identical timestamp, including
                # an explicit time-zero target replacing the implicit start.
                if cleaned_pts and abs(cleaned_pts[-1][0] - t) < 1e-5:
                    cleaned_pts[-1] = (t, val)
                else:
                    cleaned_pts.append((t, val))
            control_points[motor] = cleaned_pts

        # Include both endpoints; use at least two frames to keep the sample
        # grid's denominator nonzero.
        total_steps = max(int(end_time * steps_per_second) + 1, 2)
        dense_seq = []
        for i in range(total_steps):
            t = (i / (total_steps - 1)) * end_time
            step = {"time": round(t, 4), "motors": {}}
            for motor, pts in control_points.items():
                if t <= pts[0][0]:
                    val = pts[0][1]
                elif t >= pts[-1][0]:
                    val = pts[-1][1]
                else:
                    t_prev, val_prev = pts[0]
                    t_next, val_next = pts[-1]
                    for j in range(len(pts) - 1):
                        if pts[j][0] <= t <= pts[j + 1][0]:
                            t_prev, val_prev = pts[j]
                            t_next, val_next = pts[j + 1]
                            break

                    if t_next > t_prev:
                        ratio = (t - t_prev) / (t_next - t_prev)
                        mu2 = (1.0 - math.cos(ratio * math.pi)) / 2.0
                        val = val_prev * (1.0 - mu2) + val_next * mu2
                    else:
                        # A single control point or zero-length interval needs no
                        # division and resolves directly to its target value.
                        val = val_next
                step["motors"][motor] = int(round(val))
            dense_seq.append(step)

        return dense_seq

    # --- Timed execution and background workers ---

    def move_sequence(self, motor_seq: List[Dict[str, Any]], stop_event: Optional[threading.Event] = None) -> None:
        """Execute relative-time motor frames on the calling thread.

        Sparse sequences are automatically interpolated. Each frame is timed
        against a shared start time so controller-write overhead does not add
        a full extra delay to every step. Late frames are sent immediately.

        Args:
            motor_seq: Ordered frames containing ``"time"`` in seconds and
                a ``"motors"`` command mapping. Empty input is a no-op.
            stop_event: Optional cooperative cancellation event, checked
                before each frame.

        Returns:
            None.

        Raises:
            KeyError: A required frame or calibration field is missing.
            TypeError: Sequence data has incompatible types.
            ValueError: A numeric command or sleep delay is invalid.
            Exception: Interpolation and controller errors propagate.

        Notes:
            Scheduling uses ``time.time`` and is not hard real-time. The event
            does not interrupt ``time.sleep`` and is not rechecked immediately
            after sleeping, so an in-flight frame can still execute after a
            stop request. Cancellation does not release PWM signals.
        """
        if not self.is_calibrated and not self.allow_uncalibrated:
            logger.warning("[Movement Lockout] Blocked move_sequence() - robot is uncalibrated.")
            return

        if self.is_sparse_sequence(motor_seq):
            motor_seq = self.interpolate_sequence(motor_seq)
        start_time = time.time()
        for seq in motor_seq:
            if stop_event and stop_event.is_set():
                break
            current_time = time.time() - start_time
            delay = seq["time"] - current_time
            if delay > 0:
                time.sleep(delay)
            self.move_motors(seq["motors"])

    def generate_movement(
        self,
        motor_seq: List[Dict[str, Any]],
        stop_event: threading.Event,
        stop_condition: Optional[Any] = None,
    ) -> None:
        """Run a sequence and optionally signal movement completion.

        Args:
            motor_seq: Timed motor frames passed to ``move_sequence``.
            stop_event: Event used for cancellation and optional completion
                signaling.
            stop_condition: When this is a list containing ``"movement"``,
                set ``stop_event`` after execution returns. Other values are
                ignored.

        Returns:
            None.

        Raises:
            Exception: Errors from ``move_sequence`` propagate. Completion
                signaling is not performed if execution raises.

        Notes:
            The completion event is also set when execution returns early
            because of cancellation or calibration lockout.
        """
        self.move_sequence(motor_seq, stop_event=stop_event)
        if isinstance(stop_condition, list) and "movement" in stop_condition:
            stop_event.set()

    def movement_thread(
        self,
        motor_data: Union[str, List[Dict[str, Any]], Dict[str, Any]],
        stop_condition: Optional[Any] = None,
    ) -> threading.Thread:
        """Build an unstarted daemon thread for a gesture or target pose.

        Args:
            motor_data: A timed frame list, a name in ``BASIC_GESTURES``, or a
                target-pose dictionary. Pose dictionaries may include
                ``"duration"`` in seconds, defaulting to 2.0.
            stop_condition: Completion-signaling option forwarded to
                ``generate_movement``.

        Returns:
            An unstarted daemon thread. Locked-out movement returns a no-op
            thread; unknown gesture names or unsupported input types produce
            an empty sequence.

        Raises:
            TypeError: Target-pose data is incompatible with smoothing.
            ValueError: Target-pose numeric conversion fails.
            Exception: Other sequence-generation errors propagate immediately.
                Execution errors occur later inside the started thread.

        Example:
            Start and wait for a predefined gesture::

                worker = movement.movement_thread("wave")
                worker.start()
                worker.join()

        Notes:
            The cancellation event is created internally and is not exposed
            by the returned thread. Call ``generate_movement`` or
            ``move_sequence`` with an externally owned event when explicit
            cancellation is needed. Threads do not serialize controller access.
        """
        if not self.is_calibrated and not self.allow_uncalibrated:
            logger.warning("[Movement Lockout] Blocked movement_thread() - robot is uncalibrated.")
            # Preserve the thread-returning interface without enabling motion.
            return threading.Thread(target=lambda: None, daemon=True)

        if isinstance(motor_data, list):
            motor_seq = motor_data
        elif isinstance(motor_data, str):
            motor_seq = BASIC_GESTURES.get(motor_data, [])
        elif isinstance(motor_data, dict):
            duration = motor_data.get("duration", 2.0)
            motor_seq = self.smooth_sequence(motors_=motor_data, duration=duration)
        else:
            motor_seq = []

        stop_event = threading.Event()
        t = threading.Thread(
            target=self.generate_movement,
            args=(motor_seq, stop_event, stop_condition),
            daemon=True,
        )
        return t

    # --- Neutral positioning and PWM release ---

    def home_position(self, duration: float = 1.5) -> None:
        """Move calibrated named joints gently to their neutral centers.

        Args:
            duration: Requested homing duration in seconds, normally finite
                and nonnegative.

        Returns:
            None. Returns immediately if locked out or no joints have their
            individual ``"calibrated"`` flag set.

        Raises:
            Exception: Trajectory-generation or hardware-execution errors
                propagate.

        Notes:
            This call blocks during execution. Even with the global lockout
            bypassed, joints without an individual calibration flag are not
            included in the home pose.
        """
        if not self.is_calibrated and not self.allow_uncalibrated:
            logger.warning("[Movement Lockout] Blocked home_position() - robot is uncalibrated.")
            return

        home = {m: 0.0 for m in self.motor_map if self.motor_map[m].get("calibrated", False)}
        if not home:
            return
        home_seq = self.smooth_sequence(motors_=home, duration=duration)
        self.move_sequence(home_seq)

    def release(self) -> None:
        """Disable PWM output on every channel listed in the motor map.

        Args:
            None.

        Returns:
            None.

        Raises:
            KeyError: A calibration record lacks its controller channel.
            Exception: Controller errors propagate and can leave later
                channels unreleased.

        Notes:
            The PCA9685 full-off value, 4096, disables each channel's PWM signal
            without requesting a new joint position. This is permitted while
            calibration-locked, and can reduce motor heating; it can also
            remove holding torque. It neither closes the controller nor
            cancels movement workers, which must be stopped separately to
            prevent subsequent commands from re-enabling PWM.
        """
        for v in self.motor_map.values():
            self.motors.set_pwm(v["channel"], 0, 4096)


# --- Command-line entry point ---

if __name__ == "__main__":
    # Construction preserves normal initialization behavior: the release
    # override may home individually calibrated joints before disabling PWM.
    if len(sys.argv) > 1 and sys.argv[1].lower() in ["release", "stop"]:
        m = Movement(allow_uncalibrated=True, auto_home=False)
        m.release()
        print("[Movement CLI] Motors released.")
    elif len(sys.argv) > 1 and sys.argv[1].lower() in ["home"]:
        m = Movement(auto_home=False)
        m.home_position()
        print("[Movement CLI] Motors returned home.")
    else:
        print("Usage: python -m gigi.expression.movement [home|release]")
