"""Verify the robot's speaker output with a short, audible test tone.

This standalone hardware diagnostic queries the audio devices exposed by
SoundDevice and plays a one-second, 440 Hz A4 tone on the first output-capable
device whose name contains ``"dp0"``. The historical ``get_usb_speaker`` name
is retained for compatibility; selection uses this name substring rather than
verifying the device's physical connection type.

Dependencies:
    * NumPy for generating the sampled sine wave.
    * SoundDevice and its native PortAudio backend for device discovery and
      playback.
    * An accessible system audio backend and an output device supporting
      playback at 48,000 Hz.

Device discovery and tone playback are kept separate so callers elsewhere in
the robot framework can reuse either operation. Playback blocks until the tone
finishes, making completion messages meaningful during manual verification.
Successful playback indicates that the audio backend accepted the operation;
a listener must confirm that the speaker actually produced sound.

Run this module directly to list output devices and test the matching speaker.
Discovery and selection errors propagate to the caller. In the command-line
playback step, exceptions are caught and printed for diagnostic purposes.
"""

import sounddevice as sd
import numpy as np
from typing import Any


# --- Audio Device Discovery ---


def list_audio_devices() -> list[dict[str, Any]]:
    """Return all devices that advertise at least one audio output channel.

    SoundDevice queries the system's PortAudio backend for device metadata.
    Devices with ``max_output_channels > 0`` are retained, excluding input-only
    devices. The result preserves discovery order and the original metadata
    dictionaries; positions in this filtered list are not PortAudio device IDs.

    Args:
        None.

    Returns:
        A list of output-capable device metadata dictionaries, or an empty
        list if no output devices are available.

    Raises:
        sd.PortAudioError: If the audio backend cannot query device information.

    Examples:
        >>> devices = list_audio_devices()
        >>> for device in devices:
        ...     print(device["name"])
    """
    devices = sd.query_devices()
    output_devices = [
        device for device in devices if device['max_output_channels'] > 0
    ]
    return output_devices


def get_usb_speaker() -> tuple[int, dict[str, Any]]:
    """Find the first output-capable device whose name contains ``"dp0"``.

    The name match is case-sensitive and retains the robot's existing hardware
    selection convention. Despite the function name, no USB-specific metadata
    is inspected. Enumeration uses the complete device list so the returned
    index can be passed directly to SoundDevice.

    Args:
        None.

    Returns:
        A tuple containing the PortAudio device index and its metadata
        dictionary.

    Raises:
        RuntimeError: If no output-capable device has ``"dp0"`` in its name.
        sd.PortAudioError: If the audio backend cannot query device information.

    Examples:
        >>> device_id, device_info = get_usb_speaker()
        >>> print(device_info["name"])
        >>> play_beep(device_id)
    """
    devices = sd.query_devices()
    for i, d in enumerate(devices):
        # Require output capability before applying the hardware name match.
        if d['max_output_channels'] > 0 and "dp0" in d["name"]:
            return i, d
    raise RuntimeError("No speaker found!")


# --- Test Tone Playback ---


def play_beep(device_id: int) -> None:
    """Play a one-second, 440 Hz sine-wave tone and wait for completion.

    The mono waveform is sampled at 48,000 Hz with a peak amplitude of 0.5.
    No device or sample-rate fallback is attempted: backend errors remain
    visible to callers diagnosing the selected hardware.

    Args:
        device_id: PortAudio output device index, such as the index returned
            by ``get_usb_speaker``.

    Returns:
        None. Returns after playback has completed.

    Raises:
        sd.PortAudioError: If the device cannot be opened, the sample rate is
            unsupported, or the audio backend reports a playback failure.
        TypeError: If SoundDevice rejects the device argument's type.
        ValueError: If SoundDevice rejects the device selection or playback
            configuration.

    Examples:
        >>> device_id, _ = get_usb_speaker()
        >>> play_beep(device_id)
    """
    duration = 1.0  # Seconds of audio.
    frequency = 440.0  # Hertz: the standard A4 musical pitch.
    sample_rate = 48000  # Samples per second.

    # Generate N = sample_rate * duration evenly spaced sample times.
    # Excluding the endpoint gives t[n] = n / sample_rate for n = 0 ... N-1,
    # avoiding an extra sample at exactly one second.
    t = np.linspace(0, duration, int(sample_rate * duration), endpoint=False)

    # A sine wave uses phase 2*pi*f*t, where f is cycles per second.
    # Scaling by 0.5 keeps the peak at half the normalized full-scale amplitude.
    beep = 0.5 * np.sin(2 * np.pi * frequency * t)

    # sd.play starts playback asynchronously; sd.wait makes this function
    # blocking so callers report success only after playback completes.
    sd.play(beep, samplerate=sample_rate, device=device_id)
    sd.wait()


# --- Standalone Hardware Verification ---


if __name__ == "__main__":
    print("Scanning for audio output devices TESTING...")
    devices = list_audio_devices()

    if not devices:
        print("No audio output devices found.")
    else:
        print("Available audio output devices:")
        for idx, device in enumerate(devices):
            # These are display positions in the filtered output list, not
            # necessarily the device indices used by PortAudio.
            print(f"{idx}: {device['name']}")

        # Select the first matching "dp0" output device, not simply the first
        # item in the filtered list. Selection failures intentionally propagate.
        first_device, device_info = get_usb_speaker()
        print(f"Using the first device: {first_device}")
        print(f"Device info: {device_info}")

        try:
            play_beep(first_device)
            print("Beep played successfully!")
        except Exception as e:
            # Keep playback failures readable during manual hardware checks.
            # Library callers of play_beep receive these exceptions directly.
            print(f"Error playing beep: {e}")
