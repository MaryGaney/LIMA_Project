"""
Audio preparation and transcription helpers for the robot's perception pipeline.

This module bridges microphone capture and Faster Whisper speech recognition.
The robot's audio-input layer supplies mono, signed 16-bit PCM samples at the
microphone's native sample rate. ``WhisperAudioProcessor`` accumulates those
samples, estimates speech activity from RMS energy, and prepares normalized
float32 audio at the configured transcription sample rate.

Dependencies and integration:
    * NumPy provides PCM conversion, energy measurement, and normalization.
    * SciPy provides polyphase FIR resampling and a Fourier-resampling fallback.
    * A caller-owned microphone stream, compatible with PyAudio's ``read`` API,
      is required only for ambient-noise calibration.
    * A caller-owned Faster Whisper model supplies the ``transcribe`` method.
      Faster Whisper is not imported here, and model/device selection remains
      the responsibility of the robot's speech-recognition layer.

Design:
    Buffering uses a deque so incoming samples can be appended incrementally.
    Processing readiness depends on either accumulated audio duration or elapsed
    wall-clock silence following the most recent above-threshold audio chunk.
    This lightweight energy-based detector is distinct from Faster Whisper's
    model-side VAD, which is enabled during transcription.

    Resampling prefers a rational-rate polyphase FIR filter. Reducing the
    up/down factors by their greatest common divisor avoids unnecessarily large
    filters. Floating-point input preserves FIR coefficient precision
    (BUG-261009-08); results are converted back to int16 before normalization.

    These helpers do not open or close hardware, schedule processing, or provide
    synchronization. Callers must periodically check buffer readiness, consume
    buffered audio, and serialize access when sharing a processor across threads.

Example:
    >>> processor = WhisperAudioProcessor()
    >>> processor.add_to_buffer(np.zeros(48000, dtype=np.int16))
    >>> processor.get_buffered_audio() is None
    True
"""

import math
import numpy as np
import logging
from collections import deque
import time
from typing import Any
from scipy import signal

logger = logging.getLogger(__name__)


# --- Audio resampling and transcript normalization ---


def resample_audio(audio_data: np.ndarray, orig_sr: int, target_sr: int) -> np.ndarray:
    """Resample mono PCM audio using reduced rational-rate FIR filtering.

    Polyphase resampling performs low-pass filtering while changing the sample
    rate, limiting aliasing during downsampling. If that operation fails, the
    function tries Fourier resampling and then linear interpolation.

    Args:
        audio_data: One-dimensional signed int16 PCM sample array. The primary
            resampling path converts it to float64 before filtering.
        orig_sr: Positive integer sample rate of the input, in hertz.
        target_sr: Positive integer sample rate of the output, in hertz.

    Returns:
        Resampled int16 samples. Equal sample rates return the original array
        unchanged. Empty input with differing rates returns an empty int16
        array. The polyphase path uses SciPy's output-length convention; the
        fallback paths use the truncated input-length/rate ratio.

    Raises:
        ValueError: If either sample rate is nonpositive, or the final
            interpolation fallback cannot process the supplied input.
        TypeError: If sample rates are not compatible with ``math.gcd`` or
            input values cannot be converted to numeric samples.

    Example:
        >>> samples = np.zeros(480, dtype=np.int16)
        >>> resample_audio(samples, 48000, 16000).shape
        (160,)
    """
    gcd = math.gcd(orig_sr, target_sr)
    if orig_sr <= 0 or target_sr <= 0:
        raise ValueError("Sample rates must be positive integers.")

    # Avoid filtering and preserve object identity when no conversion is needed.
    if orig_sr == target_sr:
        return audio_data

    if len(audio_data) == 0:
        return audio_data.astype(np.int16)

    # For 48 kHz -> 16 kHz, the reduced factors are up=1 and down=3.
    # Smaller equivalent factors reduce the work required by the FIR filter.
    up = target_sr // gcd
    down = orig_sr // gcd
    try:
        # BUG-261009-08: Floating-point input keeps FIR coefficients from losing
        # precision through integer conversion inside the resampling operation.
        resampled = signal.resample_poly(audio_data.astype(np.float64), up, down)
        return np.clip(np.round(resampled), -32768, 32767).astype(np.int16)
    except Exception:
        # Retain the existing fallback behavior if polyphase filtering fails.
        num_samples = int(len(audio_data) * target_sr / orig_sr)
        if num_samples == 0:
            return np.empty(0, dtype=np.int16)
        try:
            resampled = signal.resample(audio_data, num_samples)
            return np.clip(np.round(resampled), -32768, 32767).astype(np.int16)
        except Exception:
            # Last resort: interpolate sample positions without FIR filtering.
            indices = np.linspace(0, len(audio_data) - 1, num_samples)
            resampled = np.interp(
                indices, np.arange(len(audio_data)), audio_data
            )
            return np.clip(np.round(resampled), -32768, 32767).astype(np.int16)


def clean_transcript(text: str) -> str:
    """Remove known non-speech markers and trim transcript whitespace.

    Whitespace is first collapsed to single spaces. Marker removal is literal
    and case-sensitive; spaces created by removing markers are not collapsed
    again.

    Args:
        text: Transcript text containing speech and optional audio markers.

    Returns:
        Cleaned text, or an empty string for an empty input.

    Raises:
        AttributeError: If a truthy input does not provide string operations.

    Example:
        >>> clean_transcript("  [MUSIC]  Hello   robot!  ")
        'Hello robot!'
    """
    if not text:
        return ""

    text = ' '.join(text.split())
    artifacts = ['[BLANK_AUDIO]', '[MUSIC]', '[NOISE]', '♪', '♫']
    for artifact in artifacts:
        text = text.replace(artifact, '')

    return text.strip()


# --- Buffered audio and lightweight speech detection ---


class WhisperAudioProcessor:
    """Accumulate microphone samples and prepare audio for Faster Whisper.

    Samples are stored individually in an unbounded deque. ``buffer_duration``
    is a processing trigger, not a hard memory limit: callers must explicitly
    retrieve or clear the buffer. Energy-based speech detection updates a
    wall-clock timestamp, allowing buffered speech to be processed after a
    configured period of silence.

    Args:
        native_sample_rate: Positive microphone sample rate in hertz.
        target_sample_rate: Positive output sample rate in hertz. Use 16000 for
            the normal Faster Whisper waveform input path.
        energy_threshold: RMS speech threshold in raw int16 sample units.
        buffer_duration: Buffered duration, in seconds, that triggers processing
            regardless of silence.
        min_audio_length: Minimum buffered duration, in seconds, required for
            silence-triggered processing.
        silence_duration: Seconds since the last speech detection required for
            silence-triggered processing.
        debug: Retained debug configuration flag; these buffering methods do
            not currently emit debug output.

    Attributes:
        audio_buffer: Deque containing incoming PCM samples in arrival order.
        last_speech_time: Wall-clock timestamp of initialization or the most
            recent above-threshold chunk.

    Notes:
        Configuration is stored without validation. Callers must supply positive
        sample rates and sensible, finite thresholds and durations. Instances
        are intended for serialized access, not concurrent producer/consumer
        use without an external lock.

    Example:
        >>> processor = WhisperAudioProcessor()
        >>> processor.add_to_buffer(np.full(48000, 1000, dtype=np.int16))
        >>> waveform = processor.get_buffered_audio()
        >>> waveform.dtype == np.dtype(np.float32)
        True
    """

    def __init__(
        self,
        native_sample_rate: int = 48000,
        target_sample_rate: int = 16000,
        energy_threshold: float = 500,
        buffer_duration: float = 3.0,
        min_audio_length: float = 1.0,
        silence_duration: float = 1.0,
        debug: bool = False,
    ) -> None:
        """Initialize configuration, an empty buffer, and the silence clock.

        Args:
            native_sample_rate: Microphone sample rate in hertz.
            target_sample_rate: Transcription sample rate in hertz.
            energy_threshold: Speech-detection RMS threshold in PCM units.
            buffer_duration: Capacity-trigger duration in seconds.
            min_audio_length: Minimum silence-trigger duration in seconds.
            silence_duration: Required elapsed silence in seconds.
            debug: Debug flag retained on the processor.

        Returns:
            None.
        """
        self.native_sample_rate = native_sample_rate
        self.target_sample_rate = target_sample_rate
        self.energy_threshold = energy_threshold
        self.buffer_duration = buffer_duration
        self.min_audio_length = min_audio_length
        self.silence_duration = silence_duration
        self.debug = debug

        self.audio_buffer: deque[np.int16] = deque()
        self.last_speech_time = time.time()

    def get_audio_energy(self, audio_data: np.ndarray) -> float:
        """Calculate root-mean-square amplitude in raw PCM sample units.

        Args:
            audio_data: Numeric audio samples, normally a mono int16 array.

        Returns:
            RMS amplitude after clipping to the signed 16-bit range. Empty
            input or a NaN RMS result returns 0.0.

        Raises:
            TypeError: If input values do not support numeric operations.

        Notes:
            Samples are converted to float64 before squaring to avoid int16
            overflow. RMS is ``sqrt(mean(sample ** 2))``, so sample polarity
            does not affect the measured energy.
        """
        if len(audio_data) == 0:
            return 0.0
        audio_clipped = np.clip(audio_data, -32768, 32767)
        energy = np.sqrt(np.mean(audio_clipped.astype(np.float64) ** 2))
        return float(energy) if not np.isnan(energy) else 0.0

    def has_speech(self, audio_data: np.ndarray) -> bool:
        """Classify an audio chunk using the configured RMS threshold.

        Args:
            audio_data: Numeric PCM samples to inspect.

        Returns:
            True only when RMS energy strictly exceeds ``energy_threshold``.

        Raises:
            TypeError: If samples cannot be processed numerically.
        """
        return self.get_audio_energy(audio_data) > self.energy_threshold

    def should_process_buffer(self) -> bool:
        """Check the capacity and speech-followed-by-silence triggers.

        Args:
            None.

        Returns:
            True when the buffer reaches ``buffer_duration``, or when it
            reaches ``min_audio_length`` and the silence interval has elapsed.

        Raises:
            ZeroDivisionError: If ``native_sample_rate`` is zero.

        Notes:
            Duration is computed from the number of native-rate samples.
            Silence uses wall-clock time, not a count of silent samples, and
            this method neither consumes nor modifies the buffer.
        """
        if self.native_sample_rate <= 0:
            raise ValueError("Native sample rate must be positive.")

        current_time = time.time()
        buf_duration = len(self.audio_buffer) / self.native_sample_rate
        silence_dur = current_time - self.last_speech_time

        return (
            buf_duration >= self.buffer_duration
            or (buf_duration >= self.min_audio_length and silence_dur >= self.silence_duration)
        )

    def add_to_buffer(self, audio_chunk: np.ndarray) -> None:
        """Append samples and refresh the speech timestamp when appropriate.

        Args:
            audio_chunk: One-dimensional mono PCM chunk at the native rate.

        Returns:
            None.

        Raises:
            TypeError: If the chunk is not iterable or cannot be evaluated
                numerically.

        Notes:
            Appending does not enforce a size limit. The timestamp is refreshed
            once per above-threshold chunk, rather than once per sample.
        """
        self.audio_buffer.extend(audio_chunk)
        if self.has_speech(audio_chunk):
            self.last_speech_time = time.time()

    def get_buffered_audio(self) -> np.ndarray | None:
        """Consume sufficiently energetic audio and normalize it for Whisper.

        Args:
            None.

        Returns:
            A float32 waveform at ``target_sample_rate``, clipped to [-1, 1],
            or None if the buffer is empty or below the retrieval energy gate.
            The standard Faster Whisper target rate is 16000 Hz.

        Raises:
            ValueError: If rate conversion encounters invalid sample rates or
                buffered values cannot be converted to int16.
            TypeError: If sample rates or buffered values have incompatible
                types.

        Notes:
            Retrieval uses a lower gate of 10% of the speech threshold so that
            quieter buffered material can accompany detected speech. Both
            successful retrieval and low-energy rejection clear the buffer.
            Conversion failures occur before clearing and leave it intact.
        """
        if len(self.audio_buffer) == 0:
            return None

        audio_chunk = np.asarray(self.audio_buffer, dtype=np.int16)
        if self.get_audio_energy(audio_chunk) > self.energy_threshold * 0.1:
            if self.native_sample_rate != self.target_sample_rate:
                audio_chunk = resample_audio(
                    audio_chunk, self.native_sample_rate, self.target_sample_rate
                )

            # Signed int16 full scale maps to -1.0 through just below +1.0.
            audio_float = audio_chunk.astype(np.float32) / 32768.0
            audio_float = np.clip(audio_float, -1.0, 1.0)
            self.audio_buffer.clear()
            return audio_float

        self.audio_buffer.clear()
        return None

    def clear_buffer(self) -> None:
        """Discard accumulated samples without resetting the speech clock.

        Args:
            None.

        Returns:
            None.
        """
        self.audio_buffer.clear()


# --- Faster Whisper model integration ---


def transcribe_optimized(
    model: Any,
    audio_chunk: np.ndarray,
    language: str = "en",
    debug: bool = False,
) -> str:
    """Transcribe a prepared waveform with Faster Whisper and clean segments.

    Args:
        model: Initialized Faster Whisper-compatible model exposing
            ``transcribe``. Model loading and device selection belong to the
            caller.
        audio_chunk: Mono normalized waveform, normally float32 at 16000 Hz.
        language: Language code supplied to the model.
        debug: Whether to log transcription failures.

    Returns:
        Nonempty cleaned segment texts joined with spaces. Returns an empty
        string for fewer than 8000 samples, no usable text, or an exception
        during model transcription or segment iteration.

    Raises:
        TypeError: If ``audio_chunk`` has no length; this check occurs before
            the transcription exception handler.

    Notes:
        The 8000-sample minimum represents half a second at 16000 Hz.
        Model-side VAD filters nonspeech independently of the processor's RMS
        gate. Disabling previous-text conditioning keeps calls independent.
        Segment iteration stays inside the exception handler because Faster
        Whisper may defer inference until its segment generator is consumed.
    """
    if len(audio_chunk) < 8000:
        return ""

    try:
        segments, info = model.transcribe(
            audio_chunk,
            beam_size=5,
            language=language,
            condition_on_previous_text=False,
            word_timestamps=False,
            vad_filter=True,
            no_speech_threshold=0.6,
            compression_ratio_threshold=2.4,
            log_prob_threshold=-1.0,
            temperature=0.0,
        )

        transcript_parts: list[str] = []
        for segment in segments:
            text = clean_transcript(segment.text)
            if text:
                transcript_parts.append(text)

        return " ".join(transcript_parts) if transcript_parts else ""
    except Exception as e:
        if debug:
            logger.error(f"Transcription error: {e}")
        return ""


# --- Microphone noise calibration ---


def calibrate_energy_threshold(
    stream: Any,
    native_sample_rate: int,
    chunk_size: int,
    duration: float = 3.0,
    debug: bool = False,
) -> float:
    """Suggest a speech-energy threshold from ambient microphone samples.

    Args:
        stream: Open, caller-owned input stream whose
            ``read(chunk_size, exception_on_overflow=False)`` returns mono
            signed int16 PCM bytes.
        native_sample_rate: Positive microphone sample rate in hertz.
        chunk_size: Positive number of samples requested per stream read.
        duration: Desired calibration duration in seconds. The chunk count is
            truncated to an integer.
        debug: Whether to print per-chunk energy and the final maximum.

    Returns:
        Suggested RMS threshold in raw PCM units. For maximum energy below
        100, returns the larger of 50.0 and 80% of the maximum; otherwise,
        returns 30% of the maximum. No valid measured energy yields 50.0.

    Raises:
        ZeroDivisionError: If ``chunk_size`` is zero.
        ValueError: If the chunk count cannot be converted to an integer or
            returned bytes do not form complete int16 samples.
        TypeError: If configuration values have incompatible types.
        Exception: Stream read errors propagate to the caller.

    Notes:
        Calibration blocks while reading and does not close the stream.
        Keep the environment representative of ambient noise. This heuristic
        uses the largest chunk RMS, not a statistical noise percentile.
        NaN energy results are ignored.
    """
    logger.info(f"Calibrating audio input for {duration} seconds...")
    max_energy = 0.0
    num_chunks = int(duration * native_sample_rate / chunk_size)

    for _ in range(num_chunks):
        data = stream.read(chunk_size, exception_on_overflow=False)
        audio_data = np.frombuffer(data, dtype=np.int16)
        # Convert before squaring to prevent overflow in integer PCM arithmetic.
        energy = np.sqrt(np.mean(audio_data.astype(np.float64) ** 2))
        if not np.isnan(energy):
            max_energy = max(max_energy, float(energy))
            if debug:
                print(
                    f"Audio energy: {energy:.2f} (max: {max_energy:.2f})",
                    end='\r',
                )

    if debug:
        print(f"\nMax energy detected: {max_energy:.2f}")

    # Preserve the existing two-regime heuristic and quiet-room minimum.
    if max_energy < 100:
        suggested_threshold = max(50.0, max_energy * 0.8)
    else:
        suggested_threshold = max_energy * 0.3

    logger.info(f"Suggested energy threshold: {suggested_threshold:.2f}")
    return suggested_threshold
