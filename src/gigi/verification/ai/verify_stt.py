#!/usr/bin/env python3
"""Verify microphone-to-text processing with Faster Whisper.

This standalone verification tool exercises the robot's speech-input path without
requiring the rest of the robot framework. PyAudio captures mono, 16-bit PCM from
the default microphone at 16 kHz. A non-blocking PortAudio callback buffers audio,
optionally screens it with WebRTC voice activity detection (VAD), and enqueues
normalized samples for a background Faster Whisper decoding worker.

The default CPU model uses int8 quantization to reduce model memory consumption
and inference cost on resource-constrained hardware such as Orange Pi. Actual
performance depends on the model size, CPU, and available CTranslate2 backend
support. The constructor also accepts a CUDA device; int8 support must be
available on that backend.

Dependencies:
    Python 3.10+, numpy, faster-whisper, pyaudio, and optionally webrtcvad.
    PyAudio requires PortAudio and an accessible input device. On Debian-based
    systems, building it may require ``portaudio19-dev`` and ``python3-dev``.
    Faster Whisper may download model weights on first use. If webrtcvad is
    unavailable, all nonempty chunks are passed to the decoder instead.

Design:
    Capture and inference are separated by a thread-safe queue so model decoding
    does not run inside the audio callback. The callback still performs buffer
    conversion and VAD, so this is a verification utility rather than a hard
    real-time audio implementation. The queue is unbounded: decoding slower than
    capture can increase latency and memory usage.

    Audio windows overlap to reduce word-boundary loss. Textual suffix/prefix
    matching removes exact repeated words from successive transcriptions. This
    heuristic is case- and punctuation-sensitive, not timestamp alignment.

    Ctrl+C stops capture, requests worker shutdown, and releases PortAudio
    resources. Pending queued chunks are not drained on shutdown.

Example:
    Run ``python verify_stt.py`` with a working default microphone. For programmatic
    use, construct ``RealTimeSTT(model_size="tiny", device="cpu")`` and call
    ``start_recording()``.
"""

# --- Dependencies ---

import os
import queue
import threading
import time
import wave  # Retained for compatibility with the verification module's imports.
from typing import Any

import numpy as np
from numpy.typing import NDArray

# Keep the module importable without microphone support so main() can provide
# installation guidance rather than failing before its error handler runs.
try:
    import pyaudio
except ImportError:
    pyaudio = None

try:
    from faster_whisper import WhisperModel
except ImportError:
    WhisperModel = None

# VAD is optional. Without it, the decoder receives every nonempty audio window.
try:
    import webrtcvad
except ImportError:
    webrtcvad = None


# --- Real-time Speech Recognition ---


class RealTimeSTT:
    """Capture microphone audio and display continuously accumulated text.

    A PortAudio callback produces audio windows, and a background thread consumes
    them using Faster Whisper. The recording loop itself runs on the calling
    thread and blocks until interrupted or stopped.

    Args:
        model_size: Faster Whisper model name, such as ``"tiny"``, ``"base"``,
            ``"small"``, ``"medium"``, or ``"large-v2"``.
        device: Inference device, normally ``"cpu"`` or ``"cuda"``. CPU is the
            default for Orange Pi deployments.

    Attributes:
        model: Faster Whisper model configured for int8 inference.
        vad: WebRTC VAD instance, or None when the optional dependency is absent.
        audio_queue: Thread-safe queue of mono float32 inference windows.
        audio_buffer: Captured int16 samples awaiting window construction.
        overlap_buffer: Snapshot of the preceding processed window's new samples.
        is_recording: Whether the foreground recording loop should continue.
        is_processing: Whether the decoding worker should request another chunk.

    Raises:
        ImportError: If PyAudio or Faster Whisper is unavailable.
        Exception: If model loading or inference-backend initialization fails.

    Example:
        >>> stt = RealTimeSTT(model_size="tiny", device="cpu")  # doctest: +SKIP
        >>> stt.start_recording()  # Blocks until stopped; doctest: +SKIP
    """

    # --- Initialization and Configuration ---

    def __init__(self, model_size: str = "base", device: str = "cpu") -> None:
        """Load the model and initialize capture, buffering, and worker state.

        Args:
            model_size: Model identifier accepted by Faster Whisper.
            device: Device identifier passed unchanged to Faster Whisper.

        Returns:
            None.

        Raises:
            ImportError: If a required capture or inference dependency is absent.
            Exception: If Faster Whisper cannot load the selected model.
        """
        if pyaudio is None:
            raise ImportError("pyaudio is required for microphone capture")
        if WhisperModel is None:
            raise ImportError("faster-whisper is required for transcription")

        print(f"Initializing Faster Whisper model: {model_size}")

        # Quantized inference reduces model memory and compute requirements.
        # Backend/device support is validated by Faster Whisper itself.
        self.model = WhisperModel(model_size, device=device, compute_type="int8")
        print("Model loaded successfully!")

        self.CHUNK: int = 1024
        self.FORMAT: int = pyaudio.paInt16
        self.CHANNELS: int = 1
        self.RATE: int = 16000
        self.RECORD_SECONDS: int = 5
        self.OVERLAP_SECONDS: int = 1

        # WebRTC VAD accepts only 10, 20, or 30 ms frames at supported rates.
        # At 16 kHz, a 30 ms frame contains 480 samples, or 960 PCM bytes.
        self.vad: Any = webrtcvad.Vad(1) if webrtcvad is not None else None
        self.vad_frame_duration: int = 30
        self.vad_frame_size: int = int(
            self.RATE * self.vad_frame_duration / 1000
        )
        self.speech_threshold: float = 0.15

        self.overlap_buffer: list[int] = []
        self.audio_buffer: list[int] = []
        self.audio_queue: queue.Queue[NDArray[np.float32]] = queue.Queue()

        self.is_recording: bool = False
        self.is_processing: bool = False
        self.processing_thread: threading.Thread | None = None
        self.audio: Any = None
        self.stream: Any = None

        print(f"Audio settings: {self.RATE}Hz, {self.CHANNELS} channel(s)")
        print(
            f"Processing: {self.RECORD_SECONDS}s chunks with "
            f"{self.OVERLAP_SECONDS}s overlap"
        )
        if self.vad is None:
            print("WebRTC VAD unavailable; decoding all nonempty audio chunks.")
        else:
            print(
                f"VAD settings: Aggressiveness=1, "
                f"Frame={self.vad_frame_duration}ms, "
                f"Threshold={self.speech_threshold}"
            )

    # --- Audio Capture and Voice Activity Detection ---

    def contains_speech(self, audio_data: NDArray[np.int16]) -> bool:
        """Determine whether enough complete VAD frames contain speech.

        Samples are converted to signed 16-bit PCM bytes. Incomplete trailing
        frames and frames rejected by VAD are excluded from the denominator.
        Speech is accepted when ``speech_frames / total_frames >= 0.15``.
        No valid complete frames means False, avoiding division by zero.

        With no WebRTC VAD dependency, any nonempty input is accepted so optional
        VAD failure does not disable transcription.

        Args:
            audio_data: One-dimensional mono PCM sample array, normally int16.

        Returns:
            True if the speech-frame ratio passes the configured threshold, or
            if VAD is unavailable and the input is nonempty; otherwise False.

        Raises:
            TypeError: If the input cannot be converted to a numeric sample array.
            ValueError: If conversion to int16 fails.
        """
        samples = np.asarray(audio_data)
        if samples.size == 0:
            return False

        if self.vad is None:
            return True

        audio_bytes = samples.astype(np.int16).tobytes()
        speech_frames = 0
        total_frames = 0
        frame_bytes = self.vad_frame_size * 2  # Two bytes per int16 sample.

        for i in range(0, len(audio_bytes), frame_bytes):
            frame = audio_bytes[i:i + frame_bytes]
            if len(frame) < frame_bytes:
                continue

            try:
                if self.vad.is_speech(frame, self.RATE):
                    speech_frames += 1
                total_frames += 1
            except Exception:
                # Rejected frames provide no usable evidence either way.
                continue

        if total_frames == 0:
            return False

        speech_ratio = speech_frames / total_frames
        return speech_ratio >= self.speech_threshold

    def audio_callback(
        self,
        in_data: bytes,
        frame_count: int,
        time_info: dict[str, float],
        status: int,
    ) -> tuple[bytes, int]:
        """Buffer input and enqueue speech windows from PortAudio's callback.

        PortAudio invokes this method on its capture thread, not the foreground
        recording thread. Model inference is deliberately deferred to the worker.

        The existing windowing behavior is preserved: a five-second window
        advances by four seconds, retaining one second in ``audio_buffer``.
        Additionally, the preceding window's final ``overlap_size`` samples are
        prepended when available, where
        ``overlap_size = RATE * OVERLAP_SECONDS``. Thus subsequent decoder inputs
        can contain six seconds of samples, including repeated boundary audio.
        Exact repeated text is handled separately by the decoding worker.

        Args:
            in_data: Raw mono int16 PCM bytes supplied by PyAudio.
            frame_count: Number of frames reported by PortAudio; unused.
            time_info: PortAudio timing metadata; unused.
            status: PortAudio status flags; intentionally ignored.

        Returns:
            The original input bytes and ``pyaudio.paContinue`` to keep capturing.

        Raises:
            ValueError: If input bytes do not form complete int16 samples.
        """
        # Status flags can report overflow; the verification script continues
        # capturing rather than treating them as fatal.
        audio_data = np.frombuffer(in_data, dtype=np.int16)
        self.audio_buffer.extend(audio_data)

        window_size = self.RATE * self.RECORD_SECONDS
        if len(self.audio_buffer) >= window_size:
            overlap_size = int(self.RATE * self.OVERLAP_SECONDS)

            # Guard zero overlap: Python's [-0:] means the entire list, not an
            # empty suffix.
            if overlap_size > 0 and len(self.overlap_buffer) >= overlap_size:
                audio_chunk = np.array(
                    self.overlap_buffer[-overlap_size:]
                    + self.audio_buffer[:window_size],
                    dtype=np.int16,
                )
            else:
                audio_chunk = np.array(
                    self.audio_buffer[:window_size], dtype=np.int16
                )

            self.overlap_buffer = list(self.audio_buffer[:window_size])
            advance_size = self.RATE * (
                self.RECORD_SECONDS - self.OVERLAP_SECONDS
            )
            self.audio_buffer = self.audio_buffer[advance_size:]

            if self.contains_speech(audio_chunk):
                # Signed PCM spans [-32768, 32767]; Whisper expects floating
                # samples approximately in [-1, 1].
                audio_float = audio_chunk.astype(np.float32) / 32768.0
                if not self.audio_queue.full():
                    self.audio_queue.put(audio_float)

        return (in_data, pyaudio.paContinue)

    # --- Background Decoding ---

    def process_audio(self) -> None:
        """Decode queued audio and display text with exact overlap suppression.

        Queue reads use a timeout so an idle worker periodically checks the
        shutdown flag. Faster Whisper returns a lazy segment iterator; decoding
        errors can therefore occur both during transcribe() and iteration.

        For each chunk, the longest exact suffix of the previous chunk matching
        the new chunk's prefix is removed. Only the previous chunk's final ten
        words are retained for comparison. This is a lightweight display
        heuristic and can also suppress legitimate repeated phrases.

        Args:
            None.

        Returns:
            None.

        Raises:
            No ordinary processing exceptions are propagated. Errors are printed
            and the worker continues; every dequeued item is acknowledged even
            when transcription fails.
        """
        continuous_text = ""
        last_segment_words: list[str] = []

        while self.is_processing:
            try:
                audio_chunk = self.audio_queue.get(timeout=1.0)
            except queue.Empty:
                continue

            try:
                segments, info = self.model.transcribe(
                    audio_chunk,
                    beam_size=2,
                    best_of=2,
                    language="en",
                    condition_on_previous_text=False,
                    word_timestamps=True,
                    vad_filter=False,
                    no_speech_threshold=0.4,
                    compression_ratio_threshold=2.4,
                )

                current_words: list[str] = []
                for segment in segments:
                    current_words.extend(segment.text.strip().split())

                if current_words:
                    overlap_length = 0
                    if last_segment_words:
                        # Search in ascending order; the final match is the
                        # longest matching suffix/prefix.
                        for i in range(
                            1,
                            min(len(last_segment_words), len(current_words)) + 1,
                        ):
                            if last_segment_words[-i:] == current_words[:i]:
                                overlap_length = i

                    unique_words = current_words[overlap_length:]
                    last_segment_words = current_words[-10:]

                    if unique_words:
                        continuous_text += " ".join(unique_words) + " "
                        os.system("clear" if os.name == "posix" else "cls")
                        print("=== Continuous Transcription ===")
                        print(continuous_text)
                        print("\n[Press Ctrl+C to stop]")

            except Exception as e:
                print(f"Error: {e}")
            finally:
                # Balance every successful get(), including failed decodes.
                self.audio_queue.task_done()

    # --- Recording Lifecycle ---

    def start_recording(self) -> None:
        """Open the default microphone and run until stopped or interrupted.

        The stream is opened inactive so capture cannot begin before the worker
        and control flags are initialized. Startup and runtime failures are
        reported, and cleanup runs even after partial initialization.

        Args:
            None.

        Returns:
            None when recording ends.

        Raises:
            No ordinary startup or recording exceptions are propagated; they
            are printed. KeyboardInterrupt requests normal shutdown.
        """
        try:
            self.audio = pyaudio.PyAudio()
            self.stream = self.audio.open(
                format=self.FORMAT,
                channels=self.CHANNELS,
                rate=self.RATE,
                input=True,
                frames_per_buffer=self.CHUNK,
                stream_callback=self.audio_callback,
                start=False,
            )

            print("\nStarting real-time transcription...")
            print("Speak into your microphone...")
            time.sleep(2)
            os.system("clear" if os.name == "posix" else "cls")

            self.is_recording = True
            self.is_processing = True
            self.processing_thread = threading.Thread(
                target=self.process_audio, daemon=True
            )
            self.processing_thread.start()
            self.stream.start_stream()

            while self.is_recording:
                time.sleep(0.1)

        except KeyboardInterrupt:
            print("\nStopping transcription...")
        except Exception as e:
            print(f"Error: {e}")
        finally:
            self.stop_recording()

    def stop_recording(self) -> None:
        """Request worker shutdown and release stream and PortAudio resources.

        Capture is stopped before closing the stream. Each resource cleanup is
        attempted independently so one failure cannot prevent the remaining
        cleanup. The worker is joined for up to two seconds; an in-flight model
        decode cannot be forcibly cancelled and may finish later.

        This method also tolerates partially initialized or already closed
        resources. Queued audio is not drained.

        Args:
            None.

        Returns:
            None.

        Raises:
            No ordinary cleanup exceptions are propagated; failures are printed.
        """
        self.is_recording = False
        self.is_processing = False

        stream = self.stream
        self.stream = None
        if stream is not None:
            try:
                stream.stop_stream()
            except Exception as e:
                print(f"Error stopping audio stream: {e}")
            finally:
                try:
                    stream.close()
                except Exception as e:
                    print(f"Error closing audio stream: {e}")

        audio = self.audio
        self.audio = None
        if audio is not None:
            try:
                audio.terminate()
            except Exception as e:
                print(f"Error terminating PyAudio: {e}")

        worker = self.processing_thread
        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout=2.0)
            if not worker.is_alive():
                self.processing_thread = None

        print("Recording stopped.")


# --- Command-line Entry Point ---


def main() -> None:
    """Print environment information and run the tiny CPU verification model.

    Architecture information helps diagnose ARM/Orange Pi deployment issues.
    Missing required dependencies produce installation guidance; missing optional
    WebRTC VAD is handled by RealTimeSTT's pass-through fallback.

    Args:
        None.

    Returns:
        None.

    Raises:
        No ordinary initialization exceptions are propagated; they are reported.

    Example:
        ``python verify_stt.py``
    """
    import platform

    print("=== Real-time Speech-to-Text with Faster Whisper ===")
    print(f"Python version: {os.sys.version}")
    print(f"Platform: {platform.machine()}")

    try:
        stt = RealTimeSTT(model_size="tiny", device="cpu")
        stt.start_recording()
    except ImportError as e:
        print(f"Missing dependency: {e}")
        print("\nTo install required packages:")
        print("pip install faster-whisper pyaudio numpy webrtcvad")
        print("\nFor Orange Pi, you might also need:")
        print("sudo apt-get install portaudio19-dev python3-dev")
    except Exception as e:
        print(f"Unexpected error: {e}")


if __name__ == "__main__":
    main()
