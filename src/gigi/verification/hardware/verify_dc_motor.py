#!/usr/bin/env python3
"""
Verify an L298N-driven DC motor using GPIO commands and software PWM.

This standalone hardware-verification utility checks motor wiring, direction,
and approximate speed control independently of the robot's higher-level motion
controllers. It drives an L298N H-bridge through three GPIO lines: IN1 and IN2
select direction, while ENA enables the bridge.

Hardware and software requirements:
    * Python 3.10+ on a Linux host exposing the configured GPIO chip.
    * The ``gpioset`` executable from libgpiod, available on PATH, with support
      for the invocation syntax ``gpioset CHIP LINE=VALUE ...``.
    * Permission to access the GPIO device configured by CHIP.
    * An appropriately powered L298N, with its ENA jumper removed when ENA is
      controlled by GPIO.
    * A common ground between the L298N, motor supply, and host board.

H-bridge logic:
    With ENA high, IN1=1/IN2=0 and IN1=0/IN2=1 drive opposite directions.
    These are called "forward" and "reverse" here; physical direction depends
    on the motor wiring. Equal IN1/IN2 levels with ENA high select braking.
    With ENA low, the bridge is disabled, normally allowing the motor to coast.
    ``stop()`` disables ENA and clears both direction inputs; it does not
    request active braking.

Design and limitations:
    GPIO writes use subprocesses rather than a Python GPIO dependency.
    Intermediate duty cycles use software PWM: ENA is enabled for
    ``period * duty / 100`` seconds and disabled for the rest of each period.
    Process startup and operating-system scheduling add overhead, so actual
    PWM frequency, duty cycle, and elapsed time are approximate.

    GPIO retention after gpioset exits depends on the installed libgpiod
    version, GPIO driver, and hardware. Confirm that this invocation returns
    promptly and that the required output levels persist on the target board.
    This script is a verification aid, not a real-time motor controller or a
    substitute for a hardware emergency stop.

    Importing this module installs its SIGINT handler. Ctrl-C requests a
    best-effort motor stop and exits successfully. Run the utility in the main
    thread, and do not let another controller drive these lines concurrently.

Usage:
    python3 verify_dc_motor.py                 # forward/reverse/ramp demo
    python3 verify_dc_motor.py forward 5       # full-speed forward for 5 s
    python3 verify_dc_motor.py reverse 2       # full-speed reverse for 2 s
    python3 verify_dc_motor.py stop            # ENA=0, IN1=0, IN2=0
    python3 verify_dc_motor.py pwm 60 10       # forward, 60% duty, 10 s
    python3 verify_dc_motor.py pwmrev 40 8     # reverse, 40% duty, 8 s
    python3 verify_dc_motor.py ramp 0 80 5     # forward ramp, 0% to 80%
    python3 verify_dc_motor.py ramprev 80 0 6  # reverse ramp, 80% to 0%

    Forward/reverse default to 3 seconds. PWM and ramp commands default to
    5 seconds when their duration argument is omitted. Aliases ``f``, ``r``,
    and ``s`` select forward, reverse, and stop respectively.
"""

import subprocess
import time
import sys
from signal import signal, SIGINT
from collections.abc import Iterable
from types import FrameType
from typing import NoReturn

# --- Hardware Configuration ---
# These offsets belong to CHIP, not to physical header pin numbers.
CHIP = "/dev/gpiochip4"   # Explicit GPIO device path; adjust for the host board.
IN1 = 10                 # Direction input IN1 (GPIO4_B2).
IN2 = 11                 # Direction input IN2 (GPIO4_B3).
ENA = 16                 # Bridge enable input ENA (GPIO4_C0).

# Nominal 20 ms period (50 Hz), before subprocess and scheduling overhead.
DEFAULT_PERIOD = 0.02


# --- GPIO Subprocess Helpers ---

def gpioset_pairs(pairs: Iterable[tuple[int, int | bool]]) -> None:
    """Write multiple GPIO line values in one gpioset invocation.

    Args:
        pairs: Iterable of ``(line_offset, value)`` pairs. Values are converted
            to 1 when truthy and 0 otherwise. Supply at least one pair.

    Returns:
        None.

    Raises:
        subprocess.CalledProcessError: If gpioset exits with a nonzero status.
        OSError: If gpioset cannot be launched.

    Example:
        >>> gpioset_pairs([(IN1, 1), (IN2, 0), (ENA, 0)])  # doctest: +SKIP
    """
    args = [CHIP] + [f"{line}={1 if val else 0}" for line, val in pairs]
    cmd = ["gpioset"] + args
    subprocess.run(cmd, check=True)


def gpioset_single(line: int, val: int | bool) -> None:
    """Write one GPIO line using gpioset.

    Args:
        line: Line offset within CHIP.
        val: Requested value, converted to 1 when truthy and 0 otherwise.

    Returns:
        None.

    Raises:
        subprocess.CalledProcessError: If gpioset exits with a nonzero status.
        OSError: If gpioset cannot be launched.
    """
    subprocess.run(["gpioset", CHIP, f"{line}={1 if val else 0}"], check=True)


# --- Motor Control API ---

def stop() -> None:
    """Disable the motor bridge and clear both direction inputs.

    This is a best-effort shutdown: a nonzero gpioset exit status is suppressed
    so callers can request a stop during error handling. ENA=0 disables the
    bridge rather than actively braking the motor.

    Returns:
        None.

    Raises:
        OSError: If gpioset cannot be launched.
    """
    try:
        gpioset_pairs([(ENA, 0), (IN1, 0), (IN2, 0)])
    except subprocess.CalledProcessError:
        pass


def forward(duration_s: float = 3) -> None:
    """Run at full speed with IN1 high and IN2 low, then disable ENA.

    Args:
        duration_s: Nonnegative, finite run duration in seconds.

    Returns:
        None.

    Raises:
        subprocess.CalledProcessError: If a GPIO command fails.
        OSError: If gpioset cannot be launched.
        ValueError: If the sleep duration is invalid.
        OverflowError: If the duration exceeds the platform's sleep range.
        TypeError: If duration_s is not a supported numeric value.
    """
    gpioset_pairs([(IN1, 1), (IN2, 0), (ENA, 1)])
    try:
        time.sleep(duration_s)
    finally:
        # Disable the bridge even if sleeping raises or is interrupted.
        # Direction inputs remain selected until another command changes them.
        gpioset_single(ENA, 0)


def reverse(duration_s: float = 3) -> None:
    """Run at full speed with IN1 low and IN2 high, then disable ENA.

    Args:
        duration_s: Nonnegative, finite run duration in seconds.

    Returns:
        None.

    Raises:
        subprocess.CalledProcessError: If a GPIO command fails.
        OSError: If gpioset cannot be launched.
        ValueError: If the sleep duration is invalid.
        OverflowError: If the duration exceeds the platform's sleep range.
        TypeError: If duration_s is not a supported numeric value.
    """
    gpioset_pairs([(IN1, 0), (IN2, 1), (ENA, 1)])
    try:
        time.sleep(duration_s)
    finally:
        gpioset_single(ENA, 0)


def pwm(
    direction: str,
    duty: float,
    duration_s: float,
    period: float = DEFAULT_PERIOD,
) -> None:
    """Hold a direction and approximate a duty cycle by toggling ENA.

    Duties at or below 0 disable ENA; duties at or above 100 enable it
    continuously for the requested duration. Intermediate duties alternate
    on/off sleeps. Completed calls leave ENA low and direction pins selected.

    Args:
        direction: ``"forward"`` or ``"reverse"``. For compatibility, any value
            other than ``"forward"`` selects reverse.
        duty: Finite duty percentage; values outside 0..100 select the endpoint
            behavior described above.
        duration_s: Nonnegative, finite run duration in seconds.
        period: Positive, finite nominal PWM period in seconds.

    Returns:
        None.

    Raises:
        subprocess.CalledProcessError: If a GPIO command fails.
        OSError: If gpioset cannot be launched.
        ValueError: If a sleep receives an invalid duration.
        OverflowError: If a sleep exceeds the platform's supported range.
        TypeError: If numeric arguments do not support the required operations.

    Notes:
        Inputs are not explicitly validated. Intermediate-duty timing uses
        wall-clock time and does not shorten the final cycle to meet the
        deadline. The toggling loop disables ENA in a finally block; the
        continuous-duty branch disables it after a successful sleep.
    """
    if duty <= 0:
        # No PWM is necessary when the bridge remains disabled.
        if direction == "forward":
            gpioset_pairs([(IN1, 1), (IN2, 0), (ENA, 0)])
        else:
            gpioset_pairs([(IN1, 0), (IN2, 1), (ENA, 0)])
        time.sleep(duration_s)
        return

    if duty >= 100:
        # Avoid needless subprocess toggles at continuous full power.
        if direction == "forward":
            gpioset_pairs([(IN1, 1), (IN2, 0), (ENA, 1)])
        else:
            gpioset_pairs([(IN1, 0), (IN2, 1), (ENA, 1)])
        time.sleep(duration_s)
        gpioset_single(ENA, 0)
        return

    # Split one nominal cycle according to the requested percentage.
    # Example: 60% at 20 ms gives 12 ms enabled and 8 ms disabled.
    on_time = period * (duty / 100.0)
    off_time = period - on_time
    end = time.time() + duration_s

    # Direction stays fixed while only ENA is toggled.
    if direction == "forward":
        gpioset_pairs([(IN1, 1), (IN2, 0)])
    else:
        gpioset_pairs([(IN1, 0), (IN2, 1)])

    try:
        while time.time() < end:
            if on_time > 0:
                gpioset_single(ENA, 1)
                time.sleep(on_time)
            if off_time > 0:
                gpioset_single(ENA, 0)
                time.sleep(off_time)
    finally:
        gpioset_single(ENA, 0)


def ramp(
    direction: str,
    start_duty: float,
    end_duty: float,
    duration_s: float,
    steps: int = 20,
    period: float = DEFAULT_PERIOD,
) -> None:
    """Approximate a linear duty ramp using successive PWM bursts.

    Args:
        direction: Direction passed unchanged to pwm.
        start_duty: Starting percentage, converted to float and clamped to
            0..100. Supply a finite value.
        end_duty: Ending percentage, converted to float and clamped to 0..100.
            Supply a finite value.
        duration_s: Nominal ramp duration in seconds. A nonpositive value
            selects a single 0.5-second burst at end_duty.
        steps: Number of interpolation intervals. Values at or below 1 select
            the same single-burst fallback.
        period: Nominal PWM period passed unchanged to pwm.

    Returns:
        None.

    Raises:
        ValueError: If a duty cannot be converted to float, steps cannot be
            converted to int, or a sleep duration is invalid.
        TypeError: If arguments do not support conversion or arithmetic.
        OverflowError: If a conversion or sleep exceeds its supported range.
        subprocess.CalledProcessError: If a GPIO command fails.
        OSError: If gpioset cannot be launched.

    Notes:
        The existing timing contract includes both interpolation endpoints:
        ``int(steps) + 1`` bursts each request ``duration_s / int(steps)``
        seconds. Thus the nominal total exceeds duration_s by one burst,
        before GPIO and PWM timing overhead.

    Example:
        >>> ramp("forward", 0, 80, 5, steps=25)  # doctest: +SKIP
    """
    start_duty = max(0, min(100, float(start_duty)))
    end_duty = max(0, min(100, float(end_duty)))
    if duration_s <= 0 or steps <= 1:
        # Preserve the short endpoint burst when interpolation is not requested.
        pwm(direction, end_duty, 0.5, period)
        return

    total_steps = int(steps)
    step_duration = duration_s / total_steps
    for i in range(total_steps + 1):
        # t traverses [0, 1], including both endpoints. Linear interpolation
        # works for increasing and decreasing duty without separate branches.
        t = i / total_steps
        duty = start_duty + (end_duty - start_duty) * t
        pwm(direction, duty, step_duration, period)


# --- Signal Handling and Safety Lifecycle ---

def _sigint_handler(sig: int, frame: FrameType | None) -> NoReturn:
    """Request a best-effort stop when Ctrl-C delivers SIGINT, then exit.

    Args:
        sig: Signal number supplied by Python; unused.
        frame: Interrupted stack frame supplied by Python; unused.

    Returns:
        Never returns normally.

    Raises:
        SystemExit: With status 0 after the stop request.
        OSError: If the stop command cannot launch gpioset.
    """
    print("\nInterrupted. Stopping motor...")
    stop()
    sys.exit(0)


# Preserve import-time registration; Python requires this in the main thread.
signal(SIGINT, _sigint_handler)


# --- Demonstration and Command-Line Interface ---

def demo() -> None:
    """Run forward, reverse, and a forward PWM ramp, then stop.

    The sequence uses three seconds in each direction, one-second pauses
    between stages, and a nominal five-second ramp from 0% to 80%.

    Returns:
        None.

    Raises:
        subprocess.CalledProcessError: If a motor-control GPIO command fails.
        OSError: If gpioset cannot be launched.
    """
    print("Demo: forward 3s, reverse 3s, PWM ramp 0->80%, stop")
    forward(3)
    time.sleep(1)
    reverse(3)
    time.sleep(1)
    print("PWM ramp forward 0->80% over 5s")
    ramp("forward", 0, 80, 5, steps=25)
    stop()
    print("Demo done")


def usage() -> None:
    """Print the module documentation, including command-line examples.

    Returns:
        None.
    """
    print(__doc__)


if __name__ == "__main__":
    # With no command, preserve the standalone verification demonstration.
    if len(sys.argv) == 1:
        demo()
        sys.exit(0)

    cmd = sys.argv[1].lower()

    try:
        if cmd in ("f", "forward"):
            dur = float(sys.argv[2]) if len(sys.argv) > 2 else 3.0
            forward(dur)
        elif cmd in ("r", "reverse"):
            dur = float(sys.argv[2]) if len(sys.argv) > 2 else 3.0
            reverse(dur)
        elif cmd in ("s", "stop"):
            stop()
        elif cmd in ("pwm",):
            duty = float(sys.argv[2])
            dur = float(sys.argv[3]) if len(sys.argv) > 3 else 5.0
            pwm("forward", duty, dur)
        elif cmd in ("pwmrev",):
            duty = float(sys.argv[2])
            dur = float(sys.argv[3]) if len(sys.argv) > 3 else 5.0
            pwm("reverse", duty, dur)
        elif cmd in ("ramp",):
            start = float(sys.argv[2])
            end = float(sys.argv[3])
            dur = float(sys.argv[4]) if len(sys.argv) > 4 else 5.0
            ramp("forward", start, end, dur)
        elif cmd in ("ramprev",):
            start = float(sys.argv[2])
            end = float(sys.argv[3])
            dur = float(sys.argv[4]) if len(sys.argv) > 4 else 5.0
            ramp("reverse", start, end, dur)
        else:
            usage()
    except IndexError:
        print("Missing arguments")
        usage()
    except subprocess.CalledProcessError as e:
        print("gpioset failed:", e)
        stop()
    except KeyboardInterrupt:
        # Fallback for an interrupt raised independently of the SIGINT handler.
        stop()
