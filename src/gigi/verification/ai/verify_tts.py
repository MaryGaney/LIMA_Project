"""Verify Nix-TTS inference and WAV generation independently of the robot runtime.

This diagnostic exercises the robot's neural text-to-speech pipeline: split a
sample paragraph into sentences, tokenize each sentence, synthesize a mono
waveform, replicate it into stereo, and write a 22,050 Hz, 16-bit PCM WAV file.
It does not initialize robot hardware or play audio.

Resources are located through :mod:`gigi.core.config`, rather than inferred from
this file's location. The Nix Python package must be importable either from the
configured resources directory or the active Python environment. Model assets
are expected in ``RESOURCES_DIR/nix/models``.

Dependencies:
    * Python 3.10+, NumPy, and the project's configuration module.
    * Nix-TTS and its English tokenizer, plus the model runtime required by Nix.
    * soundfile and its libsndfile backend for WAV output.
    * Optional sounddevice/PortAudio for future playback experiments. Neither
      an audio device nor sounddevice is required for this file-only test.
    * Optional SoX for the commented Linux ALSA streaming example; it is not
      launched by this script.

Design notes:
    Optional audio and Nix imports are guarded so that importing this module
    does not require a working synthesis or playback installation. Model
    initialization and file output occur only when ``test_nix_tts()`` or
    ``main()`` is called.

    Each sentence overwrites ``test.wav`` in the current working directory.
    Consequently, the final file contains only the final sentence, matching
    the original verification behavior. The sample rate is fixed to the
    expected Nix model output rate; this script does not resample audio.

Example:
    Run from an environment where the gigi package is importable::

        python -m gigi.verification.ai.verify_tts

    Or invoke the diagnostic explicitly::

        from gigi.verification.ai.verify_tts import test_nix_tts
        test_nix_tts()
"""

# --- Standard-library and project configuration imports ---

import atexit
import os
import re
import subprocess
import sys

import numpy as np

from gigi.core.config import PROJECT_ROOT, RESOURCES_DIR


# --- Resource discovery and optional dependencies ---

# Preserve support for a vendored Nix package under the configured resources
# directory. PROJECT_ROOT remains available from the central configuration;
# no resource path is derived from this verification module's location.
project_root: str = os.fspath(PROJECT_ROOT)
resources_dir: str = os.fspath(RESOURCES_DIR)
if resources_dir not in sys.path:
    sys.path.insert(0, resources_dir)

_nix_import_error: Exception | None = None
try:
    from nix.models.TTS import NixTTSInference
    from nix.tokenizers.tokenizer_en import NixTokenizerEN
except (ImportError, OSError) as exc:
    # Missing Python packages or native inference libraries are reported when
    # the diagnostic is requested, rather than preventing module import.
    NixTTSInference = None
    NixTokenizerEN = None
    _nix_import_error = exc

_sounddevice_import_error: Exception | None = None
try:
    import sounddevice as sd
except (ImportError, OSError) as exc:
    # PortAudio may be unavailable on headless robots and development machines.
    # This is harmless because the active diagnostic writes files only.
    sd = None
    _sounddevice_import_error = exc

_soundfile_import_error: Exception | None = None
try:
    import soundfile as sf
except (ImportError, OSError) as exc:
    # soundfile requires both its Python package and a usable libsndfile backend.
    sf = None
    _soundfile_import_error = exc


# --- Verification inputs ---

nix_model_dir: str = os.path.join(resources_dir, "nix", "models")

text: str = (
    "Hey, Goren, how are you doing today? It is nice to see you again. "
    "How is your family? I hope they are doing well."
)

# The zero-width lookbehind keeps terminal punctuation in each sentence, while
# \s+ consumes the whitespace following ".", "?", or "!". Strip and filter
# fragments to avoid passing empty strings to the tokenizer. This lightweight
# diagnostic splitter is not a linguistic parser (e.g., abbreviations may split).
sentences: list[str] = [
    sentence.strip()
    for sentence in re.split(r"(?<=[.?!])\s+", text)
    if sentence.strip()
]


# --- Public verification entry point ---

def test_nix_tts() -> None:
    """Synthesize the sample sentences and write each one to ``test.wav``.

    A fresh Nix model is loaded for each invocation. Its configured English
    tokenizer, ``NixTokenizerEN``, is accessed through ``nix.tokenizer`` so the
    tokenizer settings remain consistent with the loaded inference model.

    The tokenizer receives a one-element sentence batch and returns token
    values, token lengths, and auxiliary data. ``NixTTSInference.vocalize``
    converts those tokens into audio; indexing ``[0, 0]`` selects the first
    batch item and its mono channel. That channel is copied into left and
    right channels before WAV encoding.

    Args:
        None.

    Returns:
        None. Writes ``test.wav`` in the current working directory and prints
        each sentence as it is processed. An empty ``sentences`` list produces
        no output file.

    Raises:
        RuntimeError: If Nix-TTS, its tokenizer, or soundfile cannot be imported.
        OSError: If model resources or the output file cannot be accessed.
        Exception: Model initialization, tokenization, inference, or WAV backend
            errors propagate unchanged for diagnostic visibility.

    Example:
        >>> test_nix_tts()  # doctest: +SKIP
        Speaking: Hey, Goren, how are you doing today?
        Speaking: It is nice to see you again.
        Speaking: How is your family?
        Speaking: I hope they are doing well.
    """
    if NixTTSInference is None or NixTokenizerEN is None:
        raise RuntimeError(
            "Nix-TTS and its English tokenizer are required for verification. "
            f"Check the installation and resources directory: {resources_dir}"
        ) from _nix_import_error

    if sf is None:
        raise RuntimeError(
            "WAV output requires soundfile and its libsndfile backend."
        ) from _soundfile_import_error

    # Initialize only on explicit invocation, avoiding model loading during
    # module discovery or import by other robot components.
    nix = NixTTSInference(model_dir=nix_model_dir)

    # Optional Linux playback example, deliberately disabled. A single SoX
    # process can consume all sentences as raw interleaved stereo PCM. The
    # device identifier is machine-specific and must be configured locally.
    #
    # sox_cmd = [
    #     "sox",
    #     "-t", "raw",
    #     "-r", "22050",
    #     "-c", "2",
    #     "-e", "signed-integer",
    #     "-b", "16",
    #     "-",                    # Read raw PCM from stdin.
    #     "-t", "alsa", "hw:2,0",  # Write to the selected ALSA device.
    # ]
    # proc = subprocess.Popen(sox_cmd, stdin=subprocess.PIPE)
    # atexit.register(lambda: proc.stdin.close() or proc.wait())

    for sentence in sentences:
        print(f"Speaking: {sentence}")

        # Tokenize a batch of one English sentence. The auxiliary tokenizer
        # result is not needed by the waveform synthesis interface.
        c, c_length, _ = nix.tokenizer([sentence])

        # Vocalization returns batched, channel-first audio. Extract the first
        # mono waveform and retain float32 samples for soundfile's WAV encoder.
        xw: np.ndarray = nix.vocalize(c, c_length)[0, 0].astype(np.float32)

        # Replicate mono samples into shape (sample_count, 2), the frame/channel
        # layout expected by soundfile and interleaved raw stereo PCM.
        stereo: np.ndarray = np.stack([xw, xw], axis=-1)

        # Scale normalized samples to the positive signed 16-bit maximum,
        # quantize, and serialize in native byte order for the disabled SoX
        # example. This assumes the model emits finite samples in [-1, 1].
        # The WAV path below uses the floating waveform directly: soundfile
        # performs its own PCM_16 conversion and writes the WAV header.
        pcm: bytes = (stereo * 32767).astype(np.int16).tobytes()
        sf.write("test.wav", stereo, 22050, subtype="PCM_16")

        # Optional streaming into the same SoX process (no new process per
        # sentence). The registered exit handler would close stdin and wait.
        # proc.stdin.write(pcm)
        # proc.stdin.flush()


# --- Script lifecycle ---

def main() -> None:
    """Run the standalone Nix-TTS verification diagnostic.

    Args:
        None.

    Returns:
        None.

    Raises:
        RuntimeError: If required synthesis or WAV dependencies are unavailable.
        Exception: Errors from ``test_nix_tts()`` propagate to the caller.

    Example:
        >>> main()  # doctest: +SKIP
    """
    test_nix_tts()


if __name__ == "__main__":
    main()
