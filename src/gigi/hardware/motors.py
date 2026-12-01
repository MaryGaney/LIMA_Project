"""
Low-level PCA9685 PWM driver for the robot's servo motor subsystem.

The PCA9685 provides 16 independently programmable PWM channels over I2C.
Higher-level robot components use this driver to control neck, torso, shoulder,
and elbow servos. This module operates on raw PWM counts; it does not translate
joint angles into pulse widths, enforce mechanical limits, or perform
kinematics.

Hardware and dependencies:
    Hardware access is enabled by ``gigi.core.config.IS_ROBOT``. On robot hosts,
    the driver imports ``smbus2.SMBus`` at runtime and opens the configured I2C
    interface. The host must have I2C support enabled, appropriate device
    permissions, and a connected PCA9685 at the configured address. The default
    configuration supports the Orange Pi 5 Pro.

    On non-robot hosts, or when hardware initialization fails, PWM operations
    become no-ops. This simulation fallback allows callers to use the same API
    during development without installing ``smbus2``. It does not emulate
    registers, retain commanded positions, or simulate servo motion.

Register architecture:
    ``MODE1`` controls sleep, restart, and all-call addressing; ``MODE2``
    configures the output driver. ``PRESCALE`` sets the shared PWM frequency.
    Each channel has four registers beginning at ``LED0_ON_L``: low and high
    bytes for its ON count, followed by low and high bytes for its OFF count.
    Successive channels occupy successive four-register blocks. The
    ``ALL_LED_*`` registers apply the same counts to all channels.

    Normal PWM edges use 12-bit counts from 0 through 4095. Bit 4 of an ON or
    OFF high-byte register is a separate full-on or full-off control bit.
    Consequently, passing 4096 as the OFF count disables an output rather than
    specifying an ordinary edge.

Timing and design:
    All channels share a frequency derived from the nominal 25 MHz internal
    oscillator: ``frequency = 25_000_000 / (4096 * (prescale + 1))``. At a
    requested 50 Hz servo refresh rate, the nearest prescaler is 121, yielding
    approximately 50.03 Hz. Oscillator tolerance affects actual timing.

    Initialization and I2C command failures are logged rather than propagated
    to preserve the robot framework's best-effort hardware contract. Callers
    are responsible for valid channel/count values, servo calibration, and
    serialization of concurrent access. The driver does not provide locking.

Example:
    Create a controller and command a raw servo pulse, then explicitly disable
    outputs before releasing the bus::

        controller = PCA9685Controller(freq_hz=50)
        try:
            controller.set_pwm(channel=0, on=0, off=307)
        finally:
            controller.reset_all_motors()
            controller.close()

    At approximately 50 Hz, 307 counts is roughly a 1.5 ms pulse. This is an
    illustrative value, not a guaranteed safe position for every servo.
"""

import math
import time
import logging
import threading
from typing import Any, Optional

from gigi.core.config import (
    IS_ROBOT,
    SMBUS_INTERFACE,
    PCA9685_ADDRESS,
    PWM_FREQUENCY,
)

logger = logging.getLogger(__name__)

# --- PCA9685 register map ---

# Global mode and optional sub-address registers.
MODE1 = 0x00
MODE2 = 0x01
SUBADR1 = 0x02
SUBADR2 = 0x03
SUBADR3 = 0x04
PRESCALE = 0xFE

# Channel 0 edge registers; channel n uses these addresses plus 4 * n.
LED0_ON_L = 0x06
LED0_ON_H = 0x07
LED0_OFF_L = 0x08
LED0_OFF_H = 0x09

# Shared registers for programming all 16 channels.
ALL_LED_ON_L = 0xFA
ALL_LED_ON_H = 0xFB
ALL_LED_OFF_L = 0xFC
ALL_LED_OFF_H = 0xFD

# --- Register control bits ---

# MODE1 bits.
RESTART = 0x80
SLEEP = 0x10
ALLCALL = 0x01

# MODE2 bits: output inversion and totem-pole output driver selection.
INVRT = 0x10
OUTDRV = 0x04


class PCA9685Controller:
    """Provide best-effort I2C control of a PCA9685's 16 PWM outputs.

    The controller opens and configures hardware during construction when
    ``IS_ROBOT`` is true. Otherwise, it exposes the same public methods as
    no-ops for host development. PWM setters accept raw counts and do not
    validate or clamp inputs.

    Args:
        interface: Linux SMBus/I2C interface number.
        address: PCA9685 I2C device address.
        freq_hz: Requested shared PWM refresh frequency in hertz. It must yield
            a valid device prescaler; typical servo applications use 50 Hz.

    Attributes:
        interface (int): Configured I2C interface number.
        address (int): Configured device address.
        freq_hz (int): Requested frequency, not a measured hardware frequency.
        bus: Open SMBus handle, or ``None`` if no handle exists.
        is_hardware_available (bool): Whether initial hardware configuration
            succeeded. This flag is not a live connection-health check and is
            not cleared by ``close()``; operations also check ``bus``.

    Raises:
        No hardware initialization exceptions are propagated. Failures are
        logged and leave PWM commands operating as no-ops.

    Example:
        >>> controller = PCA9685Controller(freq_hz=50)
        >>> controller.set_pwm(channel=0, on=0, off=307)
        >>> controller.reset_motor(channel=0)
        >>> controller.close()
    """

    # --- Initialization and device configuration ---

    def __init__(
        self,
        interface: int = SMBUS_INTERFACE,
        address: int = PCA9685_ADDRESS,
        freq_hz: int = PWM_FREQUENCY,
    ) -> None:
        """Store configuration and initialize hardware when running on a robot.

        Args:
            interface: I2C bus number passed to ``smbus2.SMBus``.
            address: I2C address used for all device register accesses.
            freq_hz: Requested common PWM frequency in hertz.

        Returns:
            None.

        Raises:
            No hardware initialization exceptions are propagated. Import,
            bus-opening, configuration, and prescaler calculation failures
            are caught and logged.
        """
        self.interface = interface
        self.address = address
        self.freq_hz = freq_hz
        # Keep the optional hardware dependency lazy so host imports work
        # without smbus2. Any describes its externally supplied bus interface.
        self.bus: Optional[Any] = None
        self.is_hardware_available: bool = False
        self._lock = threading.Lock()

        if IS_ROBOT:
            try:
                from smbus2 import SMBus

                candidate_buses: list[int] = [self.interface]
                for fallback_bus in (1, 5):
                    if fallback_bus not in candidate_buses:
                        candidate_buses.append(fallback_bus)

                last_error: Optional[Exception] = None
                for candidate_bus in candidate_buses:
                    bus_handle = None
                    try:
                        bus_handle = SMBus(candidate_bus)
                        self.interface = candidate_bus
                        self.bus = bus_handle
                        self._init_hardware()
                        self.is_hardware_available = True
                        logger.info(
                            f"PCA9685 initialized on I2C bus {self.interface}, addr 0x{self.address:02X} @ {self.freq_hz}Hz"
                        )
                        break
                    except Exception as bus_exc:
                        last_error = bus_exc
                        self.bus = None
                        if bus_handle is not None:
                            try:
                                bus_handle.close()
                            except Exception:
                                pass

                if not self.is_hardware_available:
                    logger.warning(
                        f"Could not open PCA9685 on I2C buses {candidate_buses} at 0x{self.address:02X}: {last_error}. Running in simulation mode."
                    )
            except Exception as e:
                logger.warning(
                    f"Could not open I2C bus {self.interface} at 0x{self.address:02X}: {e}. Running in simulation mode."
                )
        else:
            logger.info("Running PCA9685 in software simulation mode (non-robot environment).")

    def _init_hardware(self) -> None:
        """Configure output mode, wake the oscillator, and set PWM frequency.

        Requires an open ``bus`` handle. The device must be put to sleep before
        changing ``PRESCALE`` and allowed to stabilize before restarting.

        Returns:
            None.

        Raises:
            AttributeError: If called without an open bus handle.
            TypeError: If the requested frequency cannot be converted to float.
            ValueError: If frequency conversion or prescaler rounding fails.
            ZeroDivisionError: If the requested frequency is zero.
            OverflowError: If a non-finite prescaler cannot be converted.
            OSError: If an I2C operation fails. The bus backend may also raise
                other exceptions for invalid register values.

        Note:
            Construction catches these failures and enables the simulation
            fallback. This private method does not independently validate
            frequency values or catch bus errors.
        """
        frequency = float(self.freq_hz)
        if not math.isfinite(frequency) or frequency <= 0:
            raise ValueError("PWM frequency must be finite and greater than zero")

        # Use non-inverted totem-pole outputs and enable all-call addressing.
        self.bus.write_byte_data(self.address, MODE2, OUTDRV)
        self.bus.write_byte_data(self.address, MODE1, ALLCALL)
        time.sleep(0.005)

        # Clear SLEEP and allow the internal oscillator to stabilize.
        mode1 = self.bus.read_byte_data(self.address, MODE1)
        mode1 = mode1 & ~SLEEP
        self.bus.write_byte_data(self.address, MODE1, mode1)
        time.sleep(0.005)

        # Each PWM cycle contains 4096 ticks. Solve the oscillator divider
        # equation for PRESCALE, then round to the nearest integer using
        # floor(x + 0.5). For 50 Hz: 121.0703... rounds to 121.
        prescaleval = 25000000.0 / (4096.0 * frequency) - 1.0
        prescale = int(math.floor(prescaleval + 0.5))
        if not 3 <= prescale <= 255:
            raise ValueError("PWM frequency must yield a prescaler from 3 through 255")

        # Preserve the previous mode, clear RESTART, and enter SLEEP while
        # updating the divider. Restore the mode, wait, then request restart.
        oldmode = self.bus.read_byte_data(self.address, MODE1)
        newmode = (oldmode & (~RESTART & 0xFF)) | SLEEP
        self.bus.write_byte_data(self.address, MODE1, newmode)
        self.bus.write_byte_data(self.address, PRESCALE, prescale)
        self.bus.write_byte_data(self.address, MODE1, oldmode)
        time.sleep(0.005)
        self.bus.write_byte_data(self.address, MODE1, oldmode | RESTART)

    # --- Raw PWM output API ---

    def set_pwm(self, channel: int, on: int, off: int) -> None:
        """Write the ON and OFF counts for one PWM channel.

        Args:
            channel: Channel index, expected to be in the range 0 through 15.
            on: Rising-edge count, normally 0 through 4095. A value of 4096
                sets the dedicated full-on bit.
            off: Falling-edge count, normally 0 through 4095. A value of 4096
                sets the dedicated full-off bit.

        Returns:
            None. Does nothing when hardware is unavailable or the bus is
            closed.

        Raises:
            No command exceptions are propagated; failures are logged.

        Note:
            Values are not validated. Writes are sequential rather than
            atomic, so a failed operation can leave a partially updated
            channel. Do not set full-on and full-off simultaneously.
        """
        try:
            channel = int(channel)
            if not 0 <= channel <= 15:
                logger.error(f"Invalid PWM channel {channel}: expected 0 through 15")
                return
            on = max(0, min(4096, int(on)))
            off = max(0, min(4096, int(off)))

            with self._lock:
                if not self.is_hardware_available or self.bus is None:
                    return

                # Split each count into low/high bytes. Keeping bit 4 of the high
                # byte permits the special 4096 full-on/full-off control value.
                self.bus.write_byte_data(self.address, LED0_ON_L + 4 * channel, on & 0xFF)
                self.bus.write_byte_data(self.address, LED0_ON_H + 4 * channel, (on >> 8) & 0xFF)
                self.bus.write_byte_data(self.address, LED0_OFF_L + 4 * channel, off & 0xFF)
                self.bus.write_byte_data(self.address, LED0_OFF_H + 4 * channel, (off >> 8) & 0xFF)
        except Exception as e:
            logger.error(f"Error setting PWM for channel {channel}: {e}")

    def set_all_pwm(self, on: int, off: int) -> None:
        """Apply common ON and OFF counts to all 16 channels.

        Args:
            on: Rising-edge count, normally 0 through 4095; 4096 requests
                full-on output.
            off: Falling-edge count, normally 0 through 4095; 4096 requests
                full-off output.

        Returns:
            None. Does nothing when hardware is unavailable or the bus is
            closed.

        Raises:
            No command exceptions are propagated; failures are logged.

        Note:
            Uses the device's shared ``ALL_LED_*`` registers. Values are not
            validated, and the four register writes are not atomic.
        """
        try:
            on = max(0, min(4096, int(on)))
            off = max(0, min(4096, int(off)))

            with self._lock:
                if not self.is_hardware_available or self.bus is None:
                    return

                self.bus.write_byte_data(self.address, ALL_LED_ON_L, on & 0xFF)
                self.bus.write_byte_data(self.address, ALL_LED_ON_H, (on >> 8) & 0xFF)
                self.bus.write_byte_data(self.address, ALL_LED_OFF_L, off & 0xFF)
                self.bus.write_byte_data(self.address, ALL_LED_OFF_H, (off >> 8) & 0xFF)
        except Exception as e:
            logger.error(f"Error setting all PWM: {e}")

    # --- Output disabling and legacy reset API ---

    def reset_motor(self, channel: int) -> None:
        """Disable PWM output on one channel using the full-off bit.

        Args:
            channel: Channel index, expected to be 0 through 15.

        Returns:
            None.

        Raises:
            No command exceptions are propagated; failures are logged by
            ``set_pwm()``.

        Note:
            This stops pulses; it does not move the servo to a home position
            or disconnect servo power.
        """
        self.set_pwm(channel, 0, 4096)

    def reset_all_motors(self) -> None:
        """Disable PWM output on every channel using the full-off bit.

        Returns:
            None.

        Raises:
            No command exceptions are propagated; failures are logged by
            ``set_all_pwm()``.

        Note:
            Servo power remains connected. Whether a servo releases its
            holding torque without pulses depends on the servo hardware.
        """
        self.set_all_pwm(0, 4096)

    def software_reset(self) -> None:
        """Perform the legacy reset-named register write.

        This compatibility method writes zero to register ``0x06`` at the
        configured device address. On a PCA9685, that register is
        ``LED0_ON_L``; this is NOT an I2C General Call Software Reset and does
        not restore the device's default configuration. The existing write
        behavior is retained for compatibility with callers.

        Returns:
            None. Does nothing when hardware is unavailable or the bus is
            closed.

        Raises:
            No command exceptions are propagated; failures are logged.
        """
        with self._lock:
            if self.is_hardware_available and self.bus is not None:
                try:
                    self.bus.write_byte_data(self.address, 0x06, 0x00)
                except Exception as e:
                    logger.error(f"Error issuing software reset: {e}")

    # --- Resource lifecycle ---

    def close(self) -> None:
        """Release the I2C bus handle, if present.

        Repeated calls are safe. Closing the bus does not disable PWM outputs:
        the PCA9685 can continue generating its previously configured signals.
        Call ``reset_all_motors()`` before closing if outputs should be disabled.

        Returns:
            None.

        Raises:
            No bus-close exceptions are propagated; they are suppressed and
            the stored bus handle is cleared.
        """
        with self._lock:
            self.is_hardware_available = False
            if self.bus is not None:
                try:
                    self.bus.close()
                except Exception:
                    pass
                self.bus = None

    def __del__(self) -> None:
        """Attempt to release the bus when the controller is garbage-collected.

        Returns:
            None.

        Raises:
            AttributeError: If destruction occurs before ``bus`` was assigned
                during a partially completed construction. Normal bus-close
                errors are suppressed by ``close()``.

        Note:
            Finalizer timing is not guaranteed. Prefer explicit ``close()``
            calls for deterministic resource cleanup and disable outputs
            explicitly when required.
        """
        self.close()


# --- Backwards-compatible public name ---

# Preserve the historical import without introducing a wrapper or subclass.
Motors = PCA9685Controller
