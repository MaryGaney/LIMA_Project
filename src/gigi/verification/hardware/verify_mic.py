"""Verify microphone capture and offline speech recognition on the robot.

This standalone hardware diagnostic enumerates audio input devices, selects the
first device whose reported name contains ``"USB"``, and transcribes one spoken
utterance. It helps verify the robot's audio input path independently of its
higher-level conversation and control components.

Dependencies:
    * ``speech_recognition`` provides device enumeration, microphone capture,
      ambient-noise calibration, and the recognition interface.
    * PyAudio and its PortAudio system dependency provide access to the host's
      audio devices. A microphone must be connected and accessible to the user.
    * PocketSphinx and its language/acoustic model resources provide offline
      speech decoding through ``Recognizer.recognize_sphinx``.

The microphone is opened with a context manager so its audio stream is released
even if capture or recognition fails. Before listening, a short ambient-noise
sample calibrates the recognizer's energy threshold. Remain quiet during that
sample and speak after the listening prompt.

USB selection deliberately uses the existing case-sensitive device-name match;
this script does not fall back to another input device when no USB microphone
is found. Recognition failures are reported to the console, while device
enumeration, stream initialization, and calibration failures propagate to the
caller so hardware or installation problems remain visible.

Run this file directly to enumerate devices and perform a single recognition
attempt. Importing it exposes the helper functions without accessing hardware.
"""

import speech_recognition as sr


# --- Microphone discovery and selection ---


def list_microphones() -> list[str]:
    """Return the audio device names reported by the microphone backend.

    The position of each name is its device index for ``sr.Microphone``.
    Enumeration reflects the backend's device list; a reported device is not
    necessarily a usable input device.

    Returns:
        list[str]: Device names in backend order, or an empty list if the backend
        reports no devices.

    Raises:
        AttributeError: If SpeechRecognition cannot load its PyAudio dependency.
        OSError: If the underlying audio backend fails during enumeration.

    Examples:
        >>> microphones = list_microphones()  # Requires an audio backend.
        >>> for index, name in enumerate(microphones):
        ...     print(index, name)
    """
    mic_list = sr.Microphone.list_microphone_names()
    return mic_list


def get_usb_microphone(mic_list: list[str]) -> tuple[int, str] | None:
    """Find the first device whose name contains the literal substring ``USB``.

    Matching is case-sensitive and uses only the reported name; it does not
    probe device capabilities. The returned index corresponds to the supplied
    list, so callers should pass the unmodified result of ``list_microphones``.

    Args:
        mic_list: Audio device names in backend enumeration order.

    Returns:
        tuple[int, str] | None: The first matching device's index and name.
        Returns ``None`` and prints a diagnostic if no name matches, including
        when the supplied list is empty.

    Raises:
        TypeError: If the supplied value is not iterable or its entries do not
            support string-substring membership testing.

    Examples:
        >>> get_usb_microphone(["Built-in microphone", "USB Audio"])
        (1, 'USB Audio')
        >>> get_usb_microphone([])
        No USB microphone found.
    """
    try:
        usb_device = [(i, m) for i, m in enumerate(mic_list) if "USB" in m][0]
        return usb_device
    except IndexError:
        print("No USB microphone found.")
        return None


# --- Audio capture and offline transcription ---


def recognize_speech_from_microphone(mic_index: int) -> None:
    """Capture one utterance from a microphone and print its transcription.

    The stream context manager opens the selected device and closes it on exit,
    including when an exception occurs. One second of ambient audio is sampled
    to calibrate the energy threshold used to distinguish speech from background
    noise. Users should remain quiet during calibration.

    Listening waits up to ten seconds for speech to begin. This timeout does not
    limit the total utterance length: capture continues until the recognizer
    detects the end of the phrase. PocketSphinx then decodes the captured audio
    locally, without requiring a remote recognition service.

    Args:
        mic_index: Backend device index, typically obtained from
            ``get_usb_microphone(list_microphones())``.

    Returns:
        None: The transcription or a recognition diagnostic is printed.

    Raises:
        AttributeError: If the required PyAudio dependency cannot be loaded.
        AssertionError: If SpeechRecognition rejects the device index.
        OSError: If microphone initialization, calibration, or capture fails.
        ValueError: If the audio backend rejects a device configuration.

    Notes:
        ``sr.WaitTimeoutError`` is handled when no speech starts within the
        listening timeout. ``sr.UnknownValueError`` is handled when captured
        speech cannot be decoded. ``sr.RequestError`` is handled when the
        recognition backend fails, including missing PocketSphinx components
        or model resources. These handled errors produce messages rather than
        propagating; stream and calibration errors are not suppressed.

    Examples:
        >>> selected = get_usb_microphone(list_microphones())
        >>> if selected is not None:
        ...     recognize_speech_from_microphone(selected[0])
    """
    recognizer = sr.Recognizer()

    # The context manager owns the audio stream and releases it on every exit.
    with sr.Microphone(device_index=mic_index) as source:
        print("Adjusting for ambient noise... Please wait.")
        # Calibrate the speech energy threshold against the current noise floor.
        recognizer.adjust_for_ambient_noise(source, duration=1)
        print("Listening for speech...")

        try:
            # timeout bounds the wait for speech onset, not the phrase duration.
            audio = recognizer.listen(source, timeout=10)
            print("Processing speech...")
            text = recognizer.recognize_sphinx(audio)
            print(f"Recognized speech: {text}")
        except sr.WaitTimeoutError:
            print("No speech detected within the timeout period.")
        except sr.UnknownValueError:
            print("Speech was unclear or not recognized.")
        except sr.RequestError as e:
            print(f"Error with the speech recognition engine: {e}")


# --- Standalone hardware verification ---


if __name__ == "__main__":
    print("Scanning for available microphones...")
    microphones = list_microphones()

    if not microphones:
        print("No microphones detected. Please connect one and try again.")
    else:
        print("Available microphones:")
        for idx, mic in enumerate(microphones):
            print(f"{idx}: {mic}")

        # Select the first USB-named device, preserving backend device indices.
        selected_mic = get_usb_microphone(microphones)

        # No match is a normal discovery outcome, not a tuple to dereference.
        if selected_mic is not None:
            selected_mic_index = selected_mic[0]
            print(f"Using microphone: {microphones[selected_mic_index]}")

            recognize_speech_from_microphone(selected_mic_index)
