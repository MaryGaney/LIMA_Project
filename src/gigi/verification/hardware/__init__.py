"""
Hardware verification and diagnostic package for Gigi.

This package groups component-level checks used to validate the robot's physical
hardware before exercising the complete application. Its scripts help isolate
assembly, wiring, configuration, and device-access problems from failures in
higher-level robot behavior.

Verification tools
------------------
The hardware verification scripts cover the following diagnostic areas:

* ``verify_motors``: Check motor operation during assembly and investigate
  actuator behavior independently of higher-level motion control.
* ``calibrate_motors``: Support motor calibration so assembled hardware can be
  configured for the intended motion behavior.
* ``verify_camera``: Check camera access and image acquisition before testing
  vision-dependent robot features.
* ``verify_dc_motor``: Check the DC motor subsystem separately from other
  actuators.
* ``verify_gestures``: Check gesture execution and coordinated motion after
  individual actuators have been verified and calibrated.
* ``verify_mic``: Check microphone access and audio capture before testing
  speech-input features.
* ``verify_screen``: Check display output before testing the robot's visual
  interface.
* ``verify_speaker``: Check audio output before testing speech and other
  playback features.

Each script owns its diagnostic procedure, device configuration, and execution
interface. Consult the script's documentation before running it; this package
initializer does not define command-line options or a shared diagnostic API.

Role in the robot lifecycle
--------------------------
During manufacturing, these tools can support component acceptance checks and
help identify defective or inaccessible devices. During assembly, individual
checks help localize wiring and configuration problems; calibration and
coordinated gesture checks can then support integration of the motion system.
For hardware regression testing, repeat the relevant checks after changes to
hardware, drivers, configuration, or robot-control software. Record the hardware
configuration and observed results so repeated checks can be compared
meaningfully. Physical-device diagnostics complement, rather than replace,
automated software tests.

Dependencies and operating conditions
-------------------------------------
Running a diagnostic requires the corresponding hardware, its operating-system
drivers, appropriate device permissions, and any software dependencies used by
that script. Camera, microphone, speaker, and screen checks depend on the
configured media or display environment; motor checks depend on the applicable
actuator-control interface and power supply. Exact requirements are
script-specific and are not loaded or validated here.

Motor and gesture diagnostics may move physical parts. Follow the robot's safety
procedures, secure the assembly, and keep the motion area clear before running
them. Media checks may capture images or audio, or produce visible and audible
output; use a suitable test environment.

Design
------
This initializer is deliberately documentation-only. Importing
``gigi.verification.hardware`` does not import diagnostic scripts, open devices,
perform calibration, or start verification. Keeping hardware access in the
individual scripts allows the package to be imported without initiating physical
actions or loading script-specific dependencies.

Example:
    Import the package without starting a hardware check::

        import gigi.verification.hardware

    To perform a check, follow the execution instructions in the relevant
    diagnostic script.
"""
