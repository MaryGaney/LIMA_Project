"""Verify PCA9685 servo PWM output through the robot's Linux I2C interface.

This standalone hardware diagnostic configures the PCA9685 PWM controller,
writes a raw PWM count to one channel, and reads back the configuration and
channel registers. It helps distinguish I2C communication/configuration issues
from mechanical, wiring, and servo-power issues in the robot's motor subsystem.
Register readback does not verify physical servo movement.

Hardware and software requirements:
    * A PCA9685 connected to an accessible I2C bus, with appropriate logic and
      servo power supplies and a common ground.
    * Python 3.10+ and ``smbus2`` for actual hardware access.
    * Permission to access the selected ``/dev/i2c-*`` device.
    * By default, I2C bus 5 and PCA9685 address 0x40.

The legacy ``gpiod`` and ``pwd`` dependencies are retained as optional imports,
but GPIO access and user lookup are not needed for this I2C diagnostic. Importing
this module does not open devices, configure motors, or print messages. If
``smbus2`` is unavailable, importing still succeeds; constructing ``Motors``
raises an actionable error rather than silently simulating successful hardware
access.

The controller uses a nominal 25 MHz oscillator and 12-bit PWM counters.
Each operation opens and closes its own SMBus context, keeping bus ownership
local to the operation. Initialization changes shared chip configuration; avoid
running this diagnostic concurrently with the robot's normal motor controller.

Command-line usage:
    python verify_motors.py CHANNEL ANGLE

Despite the historical argument name ``ANGLE``, the second argument is a raw
PCA9685 OFF counter value, not an angle in degrees. For example::

    python verify_motors.py 0 307

At 50 Hz, 307 counts is approximately a 1.5 ms pulse when ON is zero. Safe pulse
limits depend on the connected servo and mechanism; verify them before use.

Warning:
    The legacy ``software_reset`` method is preserved, but its addressed write
    is not the PCA9685 general-call software-reset protocol and does not
    guarantee that the controller or servo outputs are reset.
"""

# --- Dependencies ------------------------------------------------------------

import logging
import math
import os
import sys
import time

# These legacy dependencies are not required for the I2C-only diagnostic.
# In particular, pwd is unavailable on some non-POSIX development systems.
try:
    import gpiod
except ImportError:
    gpiod = None

try:
    import pwd
except ImportError:
    pwd = None

try:
    from smbus2 import SMBus
except ImportError:
    SMBus = None


# --- Hardware Defaults -------------------------------------------------------

SMBUS_INTERFACE = 5
FREQUENCY = 50

# Seven-bit I2C address; board address jumpers can change this value.
PCA9685_ADDRESS = 0x40


# --- PCA9685 Register Map -----------------------------------------------------

# MODE1 controls oscillator sleep/restart and group-address responses.
# MODE2 controls output polarity and output-driver behavior.
MODE1 = 0x00
MODE2 = 0x01

# Programmable group/subaddress registers.
SUBADR1 = 0x02
SUBADR2 = 0x03
SUBADR3 = 0x04

# Oscillator divider used to set the PWM frequency for all channels.
PRESCALE = 0xFE

# Each of the 16 channels has four consecutive registers. For channel n,
# add 4*n to these channel-zero addresses. ON and OFF contain 12-bit counter
# values; bit 4 of their high bytes selects full-on/full-off, respectively.
LED0_ON_L = 0x06
LED0_ON_H = 0x07
LED0_OFF_L = 0x08
LED0_OFF_H = 0x09

# Broadcast PWM registers apply ON/OFF settings to every channel.
ALL_LED_ON_L = 0xFA
ALL_LED_ON_H = 0xFB
ALL_LED_OFF_L = 0xFC
ALL_LED_OFF_H = 0xFD


# --- Register Bit Masks ------------------------------------------------------

RESTART = 0x80  # MODE1: restart PWM generation.
SLEEP = 0x10    # MODE1: disable the oscillator for prescaler changes.
ALLCALL = 0x01  # MODE1: respond to the configured all-call address.
INVRT = 0x10    # MODE2: invert output polarity.
OUTDRV = 0x04   # MODE2: select totem-pole instead of open-drain outputs.

logger = logging.getLogger(__name__)


# --- Low-Level Motor Controller ----------------------------------------------

class Motors(object):
    """Provide low-level PCA9685 initialization and PWM register writes.

    All channels share one PWM frequency. This class deliberately accepts raw
    counter values rather than converting servo angles or enforcing a
    mechanism-specific motion range.

    Args:
        freq_hz (float): Requested shared PWM frequency in Hz. The resulting
            prescaler must fit the hardware-supported range of 3 through 255
            (approximately 24 through 1526 Hz).
        interface (int): Linux I2C bus number. Defaults to 5.
        address (int): Seven-bit PCA9685 I2C address. Defaults to 0x40.

    Attributes:
        interface (int): I2C bus number used for each transaction.
        address (int): PCA9685 address used for each transaction.

    Raises:
        RuntimeError: If the optional ``smbus2`` dependency is unavailable.
        TypeError: If ``freq_hz`` cannot be converted to a float.
        ValueError: If the frequency is non-finite, non-positive, or cannot be
            represented by a supported prescaler.
        OSError: If opening or communicating with the I2C device fails.

    Example:
        With a connected controller and a suitably calibrated servo::

            motors = Motors(freq_hz=50, interface=5, address=0x40)
            motors.set_pwm(channel=0, on=0, off=307)
    """

    def __init__(
        self,
        freq_hz: float = FREQUENCY,
        interface: int = SMBUS_INTERFACE,
        address: int = PCA9685_ADDRESS,
    ) -> None:
        """Initialize output mode and program the shared PWM frequency.

        The frequency is validated before any hardware writes. The oscillator
        must be asleep while PRESCALE is changed; after waking, a short delay
        allows it to stabilize before the restart bit is written.

        Args:
            freq_hz (float): Desired PWM frequency in Hz.
            interface (int): I2C bus number.
            address (int): Seven-bit controller address.

        Returns:
            None.

        Raises:
            RuntimeError: If ``smbus2`` is not installed.
            TypeError: If the frequency cannot be converted to a float.
            ValueError: If the frequency is invalid or outside the representable
                prescaler range.
            OSError: If I2C access fails.
        """
        self.interface = interface
        self.address = address

        if SMBus is None:
            raise RuntimeError(
                "PCA9685 hardware access requires smbus2. "
                "Install it with 'python -m pip install smbus2' and ensure "
                "the selected I2C device is accessible."
            )

        frequency = float(freq_hz)
        if not math.isfinite(frequency) or frequency <= 0:
            raise ValueError("freq_hz must be a finite, positive frequency.")

        # f_pwm = 25 MHz / (4096 * (prescale + 1)).
        # Rearranging gives the divider below. Round to the nearest integer
        # because PRESCALE is an integer register, not a continuous setting.
        prescaleval = 25000000.0 / 4096.0 / frequency - 1.0
        if not math.isfinite(prescaleval):
            raise ValueError("freq_hz is outside the supported prescaler range.")
        prescale = int(math.floor(prescaleval + 0.5))
        if not 3 <= prescale <= 255:
            raise ValueError(
                "freq_hz must produce a PCA9685 prescaler from 3 through 255 "
                "(approximately 24 through 1526 Hz)."
            )

        logger.debug("Setting PWM frequency to %s Hz", freq_hz)
        logger.debug("Estimated pre-scale: %s", prescaleval)
        logger.debug("Final pre-scale: %s", prescale)

        with SMBus(self.interface) as bus:
            bus.write_byte_data(self.address, MODE2, OUTDRV)
            bus.write_byte_data(self.address, MODE1, ALLCALL)
            time.sleep(0.005)  # Allow the oscillator to stabilize.
            mode1 = bus.read_byte_data(self.address, MODE1)
            mode1 = mode1 & ~SLEEP
            bus.write_byte_data(self.address, MODE1, mode1)
            time.sleep(0.005)

        with SMBus(self.interface) as bus:
            oldmode = bus.read_byte_data(self.address, MODE1)
            newmode = (oldmode & ~RESTART) | SLEEP
            bus.write_byte_data(self.address, MODE1, newmode)
            bus.write_byte_data(self.address, PRESCALE, prescale)
            bus.write_byte_data(self.address, MODE1, oldmode)
            time.sleep(0.005)
            bus.write_byte_data(self.address, MODE1, oldmode | RESTART)

    def set_pwm(self, channel: int, on: int, off: int) -> None:
        """Write the raw ON and OFF counter registers for one channel.

        Normal counter values are 0 through 4095. A value of 4096 sets the
        corresponding full-on or full-off bit. Values are written directly;
        callers must supply a valid channel and hardware-safe pulse settings.

        For ordinary counter values, pulse width is
        ``((off - on) % 4096) / (4096 * PWM_frequency)`` seconds. No conversion
        from degrees or microseconds is performed.

        Args:
            channel (int): PCA9685 channel number, 0 through 15.
            on (int): ON counter value, or 4096 for full-on.
            off (int): OFF counter value, or 4096 for full-off.

        Returns:
            None.

        Raises:
            TypeError: If arguments do not support the required integer
                arithmetic or bit operations.
            ValueError: If the SMBus implementation rejects a register or byte
                value.
            OSError: If opening or writing to the I2C device fails.

        Example:
            ``motors.set_pwm(0, 0, 307)`` writes an approximately 1.5 ms pulse
            at a configured frequency of 50 Hz.
        """
        # Split each counter into its low byte and high byte, preserving the
        # full-on/full-off flag in bit 4 of the high byte.
        with SMBus(self.interface) as bus:
            bus.write_byte_data(self.address, LED0_ON_L + 4 * channel, on & 0xFF)
            bus.write_byte_data(self.address, LED0_ON_H + 4 * channel, on >> 8)
            bus.write_byte_data(self.address, LED0_OFF_L + 4 * channel, off & 0xFF)
            bus.write_byte_data(self.address, LED0_OFF_H + 4 * channel, off >> 8)

    def set_all_pwm(self, on: int, off: int) -> None:
        """Write common raw ON and OFF settings to all PWM channels.

        This operation affects every output, including channels not otherwise
        used by this diagnostic. Counter values and full-on/full-off flags have
        the same meaning as in ``set_pwm``.

        Args:
            on (int): ON counter value, 0 through 4095, or 4096 for full-on.
            off (int): OFF counter value, 0 through 4095, or 4096 for full-off.

        Returns:
            None.

        Raises:
            TypeError: If arguments do not support integer bit operations.
            ValueError: If the SMBus implementation rejects a byte value.
            OSError: If opening or writing to the I2C device fails.

        Example:
            ``motors.set_all_pwm(0, 4096)`` requests full-off for every channel.
        """
        with SMBus(self.interface) as bus:
            bus.write_byte_data(self.address, ALL_LED_ON_L, on & 0xFF)
            bus.write_byte_data(self.address, ALL_LED_ON_H, on >> 8)
            bus.write_byte_data(self.address, ALL_LED_OFF_L, off & 0xFF)
            bus.write_byte_data(self.address, ALL_LED_OFF_H, off >> 8)

    def software_reset(self) -> None:
        """Perform the legacy addressed write retained for compatibility.

        Despite this method's name, ``write_byte_data(address, 0x06, 0x00)``
        writes zero to LED0_ON_L at the configured device address. The PCA9685
        software-reset protocol instead requires a general-call transaction
        containing the reset command 0x06. This method does not implement that
        protocol, reset all drivers, or reliably disable servo pulses.

        The existing transaction is intentionally preserved to avoid changing
        behavior for callers. Use ``set_all_pwm(0, 4096)`` when an explicit
        all-channel full-off request is appropriate.

        Returns:
            None.

        Raises:
            OSError: If opening or writing to the I2C device fails.
        """
        with SMBus(self.interface) as bus:
            bus.write_byte_data(self.address, 0x06, 0x00)


# --- Command-Line Diagnostic -------------------------------------------------

def main() -> None:
    """Write one PWM channel and print configuration/register readback.

    Reads ``CHANNEL`` and ``ANGLE`` from ``sys.argv[1:3]`` as integers. The
    historical ``ANGLE`` argument is a raw OFF counter value. The diagnostic
    writes ON=0, reports MODE1 sleep and MODE2 output-driver flags, reconstructs
    the stored ON/OFF values, waits three seconds, and performs the legacy
    ``software_reset`` transaction.

    Hardware initialization and diagnostic failures are reported with a
    traceback and an error message. They are not re-raised, preserving the
    diagnostic's existing error-reporting behavior. Argument parsing errors
    propagate to the caller.

    Returns:
        None.

    Raises:
        IndexError: If either positional command-line argument is missing.
        ValueError: If either positional argument is not an integer.

    Example:
        ``python verify_motors.py 0 307``

    Warning:
        The final legacy reset does not guarantee stopped outputs. Provide
        appropriate physical safeguards when testing powered servos.
    """
    channel = int(sys.argv[1])
    angle = int(sys.argv[2])

    try:
        print("Setting motors ...")
        motors = Motors()
        print(f"Writing channel={channel} angle={angle}")
        motors.set_pwm(channel, 0, angle)

        with SMBus(motors.interface) as bus:
            # Configuration readback confirms register state, not actual
            # waveform timing or physical servo motion.
            mode1 = bus.read_byte_data(motors.address, MODE1)
            mode2 = bus.read_byte_data(motors.address, MODE2)
            print(
                f"MODE1=0x{mode1:02X} "
                f"(SLEEP bit={'SET - chip asleep!' if mode1 & SLEEP else 'clear, OK'})"
            )
            print(
                f"MODE2=0x{mode2:02X} "
                f"(OUTDRV={'totem-pole OK' if mode2 & OUTDRV else 'open-drain'})"
            )

            reg_base = LED0_ON_L + 4 * channel
            on_l = bus.read_byte_data(motors.address, reg_base)
            on_h = bus.read_byte_data(motors.address, reg_base + 1)
            off_l = bus.read_byte_data(motors.address, reg_base + 2)
            off_h = bus.read_byte_data(motors.address, reg_base + 3)

        # Retain the high-byte flag bits so full-on/full-off settings remain
        # visible in the diagnostic rather than appearing as zero counts.
        on_val = (on_h << 8) | on_l
        off_val = (off_h << 8) | off_l
        print(f"Readback → ON={on_val}, OFF={off_val} (expected OFF={angle})")

        time.sleep(3)
        motors.software_reset()
        print("------")
    except Exception as e:
        import traceback

        traceback.print_exc()
        print(f"Error: {e}")


if __name__ == "__main__":
    main()
