#!/usr/bin/env python3
"""
Verify a speaker against the robot's enrolled voice-embedding database.

This diagnostic script complements the robot's voice interaction components:
it records a microphone sample or loads an audio file, extracts a Resemblyzer
speaker embedding, and compares it with each enrolled speaker. It does not
enroll speakers or control the robot.

The database defaults to ``RESOURCES_DIR / "speaker_db.pkl"`` from the shared
Gigi configuration. It is a pickle containing a mapping from speaker names to
embeddings. Only load trusted databases: unpickling can execute arbitrary code.

Resemblyzer produces 256-dimensional d-vector embeddings and preprocesses
audio to its expected waveform format. Its VoiceEncoder selects its device
using Resemblyzer's default device detection. Live recording requires a
microphone, sounddevice, and a working PortAudio backend; file verification
does not require sounddevice. Missing optional dependencies are reported when
the corresponding operation is requested.

Speaker comparison uses cosine similarity::

    dot(e1, e2) / (norm(e1) * norm(e2))

A score at or above the threshold counts as a match. The highest-scoring
speaker is returned even when the score is below the threshold; callers must
check the returned score before treating the speaker as identified. These
scores are similarity measures, not calibrated probabilities, and voice
matching alone is not a secure authentication mechanism.

Dependencies include NumPy, SciPy, soundfile, the Gigi configuration module,
and, for embedding extraction, Resemblyzer.

Examples:
    Verify an existing recording::

        python verify_voice.py --audio sample.wav --threshold 0.75

    Record ten seconds from the default microphone::

        python verify_voice.py
"""

from __future__ import annotations

import argparse
import pickle
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf
from numpy.typing import ArrayLike, NDArray
from scipy.io.wavfile import write

from gigi.core.config import RESOURCES_DIR

# --- Optional hardware and embedding dependencies ---

# Keep file/database utilities importable without the recording or encoder
# packages. Preserve the original import error for actionable exception chains.
try:
    from resemblyzer import VoiceEncoder, preprocess_wav
except ImportError as exc:
    VoiceEncoder = None
    preprocess_wav = None
    _RESEMBLYZER_IMPORT_ERROR: ImportError | None = exc
else:
    _RESEMBLYZER_IMPORT_ERROR = None

try:
    import sounddevice as sd
except (ImportError, OSError) as exc:
    # Some platforms report a missing PortAudio library as OSError.
    sd = None
    _SOUNDDEVICE_IMPORT_ERROR: Exception | None = exc
else:
    _SOUNDDEVICE_IMPORT_ERROR = None


# --- Resource configuration ---

_DEFAULT_SPEAKER_DB_PATH = str(Path(RESOURCES_DIR) / "speaker_db.pkl")


# --- Database and audio acquisition ---

def load_speaker_db(db_path: str | Path) -> dict[str, Any]:
    """Load enrolled speaker embeddings from a trusted pickle file.

    Args:
        db_path: Path to a pickle containing a speaker-name-to-embedding
            mapping. Resemblyzer embeddings normally have 256 components.

    Returns:
        The deserialized speaker database, without modifying its contents.

    Raises:
        OSError: If the database cannot be opened or read.
        pickle.UnpicklingError: If the pickle data is invalid.
        EOFError: If the pickle file is empty or truncated.
        ImportError: If an object in the pickle requires an unavailable module.

    Warning:
        Pickle is not safe for untrusted input. Use only databases from
        trusted sources.

    Examples:
        >>> database = load_speaker_db(Path(RESOURCES_DIR) / "speaker_db.pkl")
    """
    with open(db_path, "rb") as f:
        speaker_db = pickle.load(f)
    return speaker_db


def record_audio(
    duration: float = 3,
    sample_rate: int = 16000,
) -> tuple[NDArray[np.float32], int]:
    """Record mono audio synchronously from the default microphone.

    Args:
        duration: Recording length in seconds; must be finite and positive.
        sample_rate: Positive integer recording rate in samples per second.

    Returns:
        A tuple containing a one-dimensional float32 waveform and its sample
        rate. The call blocks until recording is complete.

    Raises:
        ImportError: If sounddevice or its PortAudio backend is unavailable.
        ValueError: If the duration or sample rate is invalid, or the requested
            recording contains fewer than one sample.
        sounddevice.PortAudioError: If the audio device cannot record.

    Examples:
        >>> audio, rate = record_audio(duration=3, sample_rate=16000)
    """
    if sd is None:
        raise ImportError(
            "Microphone recording requires sounddevice and a working "
            "PortAudio backend."
        ) from _SOUNDDEVICE_IMPORT_ERROR

    if (
        isinstance(duration, bool)
        or not isinstance(duration, (int, float, np.integer, np.floating))
        or not np.isfinite(duration)
        or duration <= 0
    ):
        raise ValueError("duration must be a finite, positive number.")
    if (
        isinstance(sample_rate, (bool, np.bool_))
        or not isinstance(sample_rate, (int, np.integer))
        or sample_rate <= 0
    ):
        raise ValueError("sample_rate must be a positive integer.")

    requested_samples = duration * sample_rate
    if not np.isfinite(requested_samples) or requested_samples < 1:
        raise ValueError("The requested recording must contain at least one sample.")
    sample_count = int(requested_samples)

    print(f"\n🎤 Recording for {duration} seconds... Speak now!")
    audio = sd.rec(
        sample_count,
        samplerate=sample_rate,
        channels=1,
        dtype="float32",
    )
    sd.wait()
    print("✓ Recording finished!")
    # sounddevice returns (samples, channels); preprocessing expects mono data.
    return audio.flatten(), sample_rate


# --- Embedding comparison ---

def compute_similarity(embedding1: ArrayLike, embedding2: ArrayLike) -> float:
    """Compute cosine similarity between two finite, nonzero vectors.

    Cosine similarity is ``dot(e1, e2) / (norm(e1) * norm(e2))``.
    Resemblyzer d-vectors normally contain 256 components, but this utility
    accepts any matching, nonempty, one-dimensional vector lengths.

    Args:
        embedding1: First real-valued embedding.
        embedding2: Second real-valued embedding of the same length.

    Returns:
        Cosine similarity in the interval [-1, 1]. Larger values indicate
        more closely aligned embeddings.

    Raises:
        TypeError: If an embedding does not contain real numeric values.
        ValueError: If embeddings are empty, not one-dimensional, unequal in
            length, nonfinite, or zero vectors.

    Examples:
        >>> compute_similarity([1.0, 0.0], [1.0, 0.0])
        1.0
    """
    vectors = []
    for embedding in (embedding1, embedding2):
        vector = np.asarray(embedding)
        if vector.ndim != 1 or vector.size == 0:
            raise ValueError("Embeddings must be nonempty one-dimensional vectors.")
        if vector.dtype.kind not in "iuf":
            raise TypeError("Embeddings must contain real numeric values.")

        vector = vector.astype(np.float64)
        if not np.all(np.isfinite(vector)):
            raise ValueError("Embeddings must contain only finite values.")
        vectors.append(vector)

    first, second = vectors
    if first.shape != second.shape:
        raise ValueError("Embeddings must have the same length.")

    # Positive rescaling leaves cosine similarity unchanged. Scaling by the
    # largest component prevents overflow/underflow when computing the norms.
    first_scale = np.max(np.abs(first))
    second_scale = np.max(np.abs(second))
    if first_scale == 0 or second_scale == 0:
        raise ValueError("Cosine similarity is undefined for zero vectors.")

    first = first / first_scale
    second = second / second_scale
    similarity = np.dot(first, second) / (
        np.linalg.norm(first) * np.linalg.norm(second)
    )

    # Roundoff can otherwise produce values just outside the mathematical range.
    return float(np.clip(similarity, -1.0, 1.0))


# --- Speaker verification workflow ---

def test_speaker(
    audio_path: str | Path | None = None,
    speaker_db_path: str | Path = _DEFAULT_SPEAKER_DB_PATH,
    threshold: float = 0.75,
) -> tuple[str | None, float]:
    """Compare recorded or file-based speech with all enrolled speakers.

    Args:
        audio_path: Audio file to preprocess. If None, record ten seconds from
            the default microphone.
        speaker_db_path: Trusted speaker database pickle. Defaults to
            ``RESOURCES_DIR / "speaker_db.pkl"``.
        threshold: Finite similarity cutoff in [0, 1]. Scores equal to the
            cutoff are matches.

    Returns:
        The highest-scoring speaker name and cosine similarity, even if the
        score is below the threshold. An empty database returns ``(None, -1)``.
        Ties retain the first speaker encountered in the database.

    Raises:
        ImportError: If Resemblyzer is unavailable, or microphone recording is
            requested without sounddevice.
        OSError: If the database, audio, temporary file, or device is inaccessible.
        pickle.UnpicklingError: If the database pickle is invalid.
        TypeError: If an embedding contains nonnumeric or complex values.
        ValueError: If the threshold, preprocessed audio, or an embedding is
            invalid.
        RuntimeError: If the voice encoder cannot process the audio.

    Examples:
        >>> name, score = test_speaker(audio_path="sample.wav", threshold=0.75)
        >>> identified = name is not None and score >= 0.75
    """
    if (
        isinstance(threshold, (bool, np.bool_))
        or not isinstance(threshold, (int, float, np.integer, np.floating))
        or not np.isfinite(threshold)
        or not 0 <= threshold <= 1
    ):
        raise ValueError("threshold must be a finite number between 0 and 1.")

    print("Loading speaker database...")
    speaker_db = load_speaker_db(speaker_db_path)

    print(f"Found {len(speaker_db)} speaker(s) in database:")
    for speaker_name in speaker_db.keys():
        print(f"  - {speaker_name}")

    if VoiceEncoder is None or preprocess_wav is None:
        raise ImportError(
            "Speaker verification requires resemblyzer and its dependencies."
        ) from _RESEMBLYZER_IMPORT_ERROR

    print("\nInitializing voice encoder...")
    # Leave device selection to Resemblyzer rather than forcing CPU or CUDA.
    encoder = VoiceEncoder()

    if audio_path is None:
        audio, sample_rate = record_audio(duration=10)

        # Close the temporary handle before opening its path again: Windows
        # does not generally permit reopening an open NamedTemporaryFile.
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp_file:
            tmp_path = Path(tmp_file.name)
        try:
            write(str(tmp_path), sample_rate, audio)
            wav = preprocess_wav(tmp_path)
        finally:
            tmp_path.unlink(missing_ok=True)
    else:
        print(f"\nLoading audio from {audio_path}...")
        wav = preprocess_wav(audio_path)

    # Silence trimming can leave no samples; reject it before embedding.
    if np.size(wav) == 0 or not np.all(np.isfinite(wav)):
        raise ValueError("Preprocessed audio must be nonempty and finite.")

    print("Extracting voice embedding...")
    test_embedding = encoder.embed_utterance(wav)

    print(f"\n{'=' * 50}")
    print("RESULTS:")
    print(f"{'=' * 50}")

    best_match = None
    best_similarity = -1

    for speaker_name, stored_embedding in speaker_db.items():
        similarity = compute_similarity(test_embedding, stored_embedding)

        match_status = "✓ MATCH" if similarity >= threshold else "✗ No match"
        print(f"\n{speaker_name}:")
        print(f"  Similarity: {similarity:.4f} ({similarity * 100:.2f}%)")
        print(f"  Status: {match_status}")

        # Select the first candidate even when its cosine similarity is -1.
        if best_match is None or similarity > best_similarity:
            best_similarity = similarity
            best_match = speaker_name

    print(f"\n{'=' * 50}")
    if best_match is not None and best_similarity >= threshold:
        print(f"✓ IDENTIFIED AS: {best_match}")
        # Preserve the existing CLI label; this is not a calibrated probability.
        print(f"  Confidence: {best_similarity * 100:.2f}%")
    else:
        print("✗ UNKNOWN SPEAKER")
        print(f"  Best match: {best_match} ({best_similarity * 100:.2f}%)")
        print(f"  Below threshold: {threshold * 100:.2f}%")
    print(f"{'=' * 50}\n")

    return best_match, best_similarity


# --- Command-line entry point ---

def main() -> None:
    """Parse CLI arguments and run speaker verification.

    Args:
        None. Arguments are read from the process command line.

    Returns:
        None. Verification results are printed to standard output.

    Raises:
        SystemExit: If argparse displays help or rejects invalid arguments.
        Exception: Errors from ``test_speaker`` propagate with their traceback.

    Examples:
        Run ``python verify_voice.py --audio sample.wav --db speaker_db.pkl``
        to compare an existing recording with a specific trusted database.
    """
    parser = argparse.ArgumentParser(description="Test speaker recognition")
    parser.add_argument(
        "--audio", "-a", type=str, default=None,
        help="Path to audio file (if not provided, will record from mic)",
    )
    parser.add_argument(
        "--db", "-d", type=str, default=_DEFAULT_SPEAKER_DB_PATH,
        help="Path to speaker database file",
    )
    parser.add_argument(
        "--threshold", "-t", type=float, default=0.75,
        help="Similarity threshold for matching (default: 0.75)",
    )
    args = parser.parse_args()

    print("=" * 50)
    print("SPEAKER RECOGNITION TEST")
    print("=" * 50)

    test_speaker(
        audio_path=args.audio,
        speaker_db_path=args.db,
        threshold=args.threshold,
    )


if __name__ == "__main__":
    main()
