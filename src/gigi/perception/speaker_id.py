"""
Speaker embedding extraction and persistent speaker identification for Gigi.

This module connects the robot's audio perception pipeline to a local database
of named voices. Callers supply a preprocessed, mono waveform to an encoder,
then use the resulting 256-dimensional d-vector to enroll or identify a
speaker. A d-vector represents voice characteristics rather than spoken text;
transcriptions are stored separately as optional, timestamped history.

Encoder selection is controlled by ``gigi.core.config``:

* On a robot with ``USE_NPU_SPEAKER`` enabled, ``VoiceEncoderRKNN`` attempts to
  load ``RESOURCES_DIR / "voice-encoder.rknn"`` using RKNN Lite on the Rockchip
  RK3588 NPU, such as the Orange Pi 5 Pro.
* If NPU initialization fails or is disabled, ``get_speaker_encoder`` falls
  back to Resemblyzer's PyTorch ``VoiceEncoder``.
* If Resemblyzer is not installed, the factory returns ``None`` so callers can
  disable speaker identification without preventing robot startup.

Both encoder paths require Resemblyzer: the NPU path uses its mel-spectrogram
frontend, while the fallback also uses its neural network. Waveforms must
already satisfy Resemblyzer's preprocessing requirements, including its
expected sample rate. This module does not capture, resample, or trim audio.

``SpeakerDatabase`` compares embeddings using cosine similarity and persists
profiles and transcription history in a pickle file. SciPy is used when
available; NumPy provides an equivalent matching fallback. The loader accepts
both legacy embedding-only dictionaries and the current structured format.

Important:
    Load database files only from trusted sources. Python pickle can execute
    arbitrary code during deserialization. Database writes are synchronous,
    and access is not synchronized across threads or processes.

    Explicitly call ``VoiceEncoderRKNN.release`` when an NPU encoder is no
    longer needed. Destructor cleanup is best-effort, not a substitute for
    deterministic resource management.

Example:
    >>> database = SpeakerDatabase("/tmp/speaker_db.pkl")
    >>> vector = np.ones(256, dtype=np.float32)
    >>> vector /= np.linalg.norm(vector)
    >>> database.add_speaker("Alice", vector)
    >>> name, similarity = database.identify_speaker(vector)
    >>> name
    'Alice'
"""

import os
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

import numpy as np

from gigi.core.config import RESOURCES_DIR, USE_NPU_SPEAKER, IS_ROBOT

if TYPE_CHECKING:
    from resemblyzer import VoiceEncoder

logger = logging.getLogger(__name__)


# --- Rockchip NPU Encoder ---


class VoiceEncoderRKNN:
    """Run a compiled Resemblyzer-compatible encoder on the RK3588 NPU.

    Initialization is deliberately non-fatal: missing models, unavailable
    runtime libraries, and runtime initialization failures leave
    ``is_available`` false so the encoder factory can select its fallback.

    The compiled model must accept a batched mel spectrogram produced by
    Resemblyzer and return one 256-dimensional speaker embedding. Model
    compilation and waveform preprocessing are external responsibilities.

    Args:
        model_path: Compiled RKNN model path. Defaults to
            ``RESOURCES_DIR / "voice-encoder.rknn"``.

    Attributes:
        model_path: Resolved model location as a ``Path``.
        rknn: RKNN Lite runtime instance, or ``None`` after release.
        is_available: Whether model loading and runtime initialization
            completed successfully.

    Example:
        >>> encoder = VoiceEncoderRKNN()
        >>> try:
        ...     if encoder.is_available:
        ...         pass  # Call embed_utterance with a preprocessed waveform.
        ... finally:
        ...     encoder.release()
    """

    def __init__(self, model_path: Optional[Path] = None) -> None:
        """Load the compiled model and initialize the NPU runtime.

        Args:
            model_path: Optional compiled model path.

        Returns:
            None. Inspect ``is_available`` to determine initialization success.

        Raises:
            TypeError: If ``model_path`` is not a supported path-like value.

        Note:
            Model loading and runtime failures are logged rather than raised.
        """
        if model_path is None:
            model_path = RESOURCES_DIR / "voice-encoder.rknn"
        self.model_path: Path = Path(model_path)
        self.rknn: Any = None
        self.is_available: bool = False

        if not self.model_path.exists():
            logger.warning(f"[Speaker Recognition] Model not found at {self.model_path}")
            return

        try:
            import logging as _py_logging

            # Some RKNN distributions alter Python's standard logging level
            # mappings on import. Restore standard entries even if import fails.
            _orig_nameToLevel = dict(_py_logging._nameToLevel)
            _orig_levelToName = dict(_py_logging._levelToName)
            try:
                from rknnlite.api import RKNNLite
            finally:
                _py_logging._nameToLevel.update(_orig_nameToLevel)
                _py_logging._levelToName.update(_orig_levelToName)

            self.rknn = RKNNLite()
            ret = self.rknn.load_rknn(str(self.model_path))
            if ret != 0:
                raise RuntimeError(f"Failed to load VoiceEncoder RKNN model (code {ret})")
            ret = self.rknn.init_runtime()
            if ret != 0:
                raise RuntimeError(f"Failed to init RKNN runtime (code {ret})")
            self.is_available = True
            logger.info(f"[Speaker Recognition] VoiceEncoder RKNN loaded from {self.model_path.name}")
        except Exception as e:
            # Loading can allocate native resources before initialization fails.
            self.release()
            logger.warning(f"[Speaker Recognition] Could not load NPU VoiceEncoder: {e}")

    def embed_utterance(self, wav: np.ndarray) -> np.ndarray:
        """Extract a normalized 256-dimensional d-vector from a waveform.

        Args:
            wav: Nonempty, finite, one-dimensional waveform already processed
                for Resemblyzer's expected sample rate and audio frontend.

        Returns:
            A unit-length embedding on successful inference, or a float32
            zero vector of length 256 if the runtime is unavailable, the input
            is invalid, or inference fails. A zero vector is a failure sentinel,
            not a usable speaker profile.

        Note:
            Frontend and inference exceptions are logged and suppressed.
            Unlike Resemblyzer's CPU encoder, this implementation sends one
            complete mel spectrogram to the compiled model without performing
            partial-utterance segmentation.
        """
        if not self.is_available or self.rknn is None:
            return np.zeros(256, dtype=np.float32)

        try:
            from resemblyzer.audio import wav_to_mel_spectrogram

            wav = np.asarray(wav)
            if wav.ndim != 1 or wav.size == 0 or not np.all(np.isfinite(wav)):
                return np.zeros(256, dtype=np.float32)

            # The audio frontend yields (frames, mel_channels). RKNN expects
            # a leading batch axis, giving (1, frames, mel_channels).
            mel = wav_to_mel_spectrogram(wav)
            feats = mel[np.newaxis, :, :].astype(np.float32)
            outputs = self.rknn.inference(inputs=[feats])
            if outputs is None or len(outputs) == 0:
                return np.zeros(256, dtype=np.float32)

            embedding = np.asarray(outputs[0], dtype=np.float32).flatten().copy()
            if embedding.size != 256 or not np.all(np.isfinite(embedding)):
                return np.zeros(256, dtype=np.float32)

            # Calculate the norm in float64 to avoid float32 overflow. A
            # zero/nonfinite norm cannot produce a meaningful unit d-vector.
            norm = np.linalg.norm(embedding.astype(np.float64))
            if not np.isfinite(norm) or norm <= 0:
                return np.zeros(256, dtype=np.float32)
            embedding = (embedding / norm).astype(np.float32)
            return embedding
        except Exception as e:
            logger.error(f"[Speaker Recognition] NPU inference error: {e}")
            return np.zeros(256, dtype=np.float32)

    def release(self) -> None:
        """Release native RKNN resources and mark this encoder unavailable.

        Repeated calls are safe. Runtime cleanup errors are suppressed so
        shutdown can continue; the Python reference is cleared regardless.

        Returns:
            None.
        """
        if self.rknn is not None:
            try:
                self.rknn.release()
            except Exception:
                pass
            self.rknn = None
        self.is_available = False

    def __del__(self) -> None:
        """Perform best-effort cleanup when the encoder is garbage-collected.

        Returns:
            None.

        Note:
            Destruction timing is not guaranteed. Call ``release`` explicitly
            for deterministic cleanup. Construction may fail before the
            runtime attribute has been created.
        """
        if hasattr(self, "rknn"):
            self.release()


# --- Platform-Aware Encoder Selection ---


def get_speaker_encoder() -> Optional["VoiceEncoderRKNN | VoiceEncoder"]:
    """Select the configured NPU encoder or the Resemblyzer fallback.

    Returns:
        An available ``VoiceEncoderRKNN`` when robot NPU support is enabled;
        otherwise a Resemblyzer ``VoiceEncoder``. Returns ``None`` if the
        fallback cannot be imported.

    Raises:
        Exception: Non-import errors from constructing the Resemblyzer encoder
            propagate, such as failures loading its model weights.

    Note:
        The fallback uses Resemblyzer's default device selection. No device
        argument is forced here, preserving the library's existing behavior.
        Check for ``None`` before calling ``embed_utterance``.
    """
    if IS_ROBOT and USE_NPU_SPEAKER:
        encoder = VoiceEncoderRKNN()
        if encoder.is_available:
            return encoder

    try:
        from resemblyzer import VoiceEncoder

        logger.info("[Speaker Recognition] Using CPU PyTorch VoiceEncoder")
        return VoiceEncoder()
    except ImportError:
        logger.warning("[Speaker Recognition] Resemblyzer not installed, speaker identification unavailable.")
        return None


# --- Persistent Speaker Profiles and Transcription History ---


class SpeakerDatabase:
    """Maintain named embeddings and their associated transcription history.

    Profiles are matched with cosine similarity rather than Euclidean distance,
    making comparison independent of embedding magnitude. Enrollment replaces
    the existing embedding for a name; it does not average multiple samples.

    Args:
        db_path: Database file path. Defaults to
            ``RESOURCES_DIR / "speaker_db.pkl"``.

    Attributes:
        db_path: Pickle file used for loading and saving.
        speaker_data: Mapping of speaker names to embeddings.
        transcription_records: Mapping of speaker names to lists of records
            containing ``timestamp``, ``formatted_time``, and ``text``.

    Warning:
        The pickle file must be trusted. Saves are not atomic and callers must
        coordinate concurrent access themselves.
    """

    def __init__(self, db_path: Optional[str | Path] = None) -> None:
        """Initialize empty mappings and load any existing database.

        Args:
            db_path: Optional path to a trusted pickle database.

        Returns:
            None.

        Raises:
            TypeError: If ``db_path`` is not a supported path-like value.
        """
        if db_path is None:
            self.db_path: Path = RESOURCES_DIR / "speaker_db.pkl"
        else:
            self.db_path = Path(db_path)
        self.speaker_data: dict[str, np.ndarray] = {}
        self.transcription_records: dict[str, list[dict[str, Any]]] = {}
        self.load_database()

    def load_database(self) -> None:
        """Load profiles and history from a trusted pickle file.

        A legacy file contains only ``{name: embedding}``. The current format
        contains ``embeddings`` and an optional ``transcriptions`` mapping.
        Non-dictionary payloads and loading errors reset both in-memory
        mappings. A missing file leaves the current mappings unchanged.

        Returns:
            None. Deserialization and file-reading errors are logged.

        Warning:
            Pickle is not safe for untrusted or downloaded database files.
        """
        import pickle

        if self.db_path.exists():
            try:
                with open(self.db_path, "rb") as f:
                    data = pickle.load(f)
                if isinstance(data, dict):
                    if "embeddings" in data:
                        self.speaker_data = data["embeddings"]
                        self.transcription_records = data.get("transcriptions", {})
                        if not isinstance(self.speaker_data, dict) or not isinstance(
                            self.transcription_records, dict
                        ):
                            raise ValueError("Speaker database mappings must be dictionaries")
                    else:
                        self.speaker_data = data
                        self.transcription_records = {}
                else:
                    self.speaker_data = {}
                    self.transcription_records = {}
                logger.info(f"[Speaker DB] Loaded {len(self.speaker_data)} profiles from {self.db_path}")
            except Exception as e:
                logger.warning(f"Error loading speaker database: {e}")
                self.speaker_data = {}
                self.transcription_records = {}
        else:
            logger.info(f"No existing speaker database found at {self.db_path}")

    def save_database(self) -> None:
        """Persist the current embeddings and transcription history.

        Creates parent directories if necessary and writes the current
        structured pickle format. Saving does not roll back in-memory changes
        on failure.

        Returns:
            None. Serialization and filesystem errors are logged and suppressed.
        """
        import pickle

        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.db_path, "wb") as f:
                data = {
                    "embeddings": self.speaker_data,
                    "transcriptions": self.transcription_records,
                }
                pickle.dump(data, f)
            logger.info(f"[Speaker DB] Saved database to {self.db_path}")
        except Exception as e:
            logger.error(f"Error saving speaker database: {e}")

    def add_speaker(self, name: str, embedding: np.ndarray) -> None:
        """Add or replace a speaker profile and save the database.

        Args:
            name: Speaker name used as the database key.
            embedding: Speaker d-vector, normally a 256-element array. The
                supplied object is stored directly, without copying or
                normalization; callers should not subsequently mutate it.

        Returns:
            None. Save failures are logged by ``save_database``.

        Raises:
            TypeError: If ``name`` cannot be used as a dictionary key.
        """
        self.speaker_data[name] = embedding
        self.save_database()

    def add_transcription_record(self, name: str, text: str) -> None:
        """Append a timestamped transcription and save the database.

        Args:
            name: Recognized speaker name. Empty names are ignored; a profile
                need not already exist.
            text: Transcription text. Empty or whitespace-only text is ignored.
                Leading and trailing whitespace is removed before storage.

        Returns:
            None. Save failures are logged by ``save_database``.

        Raises:
            TypeError: If ``name`` cannot be used as a dictionary key.

        Note:
            ``timestamp`` is Unix time in seconds, while ``formatted_time`` is
            a human-readable string in the host's local timezone.
        """
        import time

        if not name or not isinstance(text, str) or not text.strip():
            return
        if name not in self.transcription_records:
            self.transcription_records[name] = []

        record = {
            "timestamp": time.time(),
            "formatted_time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime()),
            "text": text.strip(),
        }
        self.transcription_records[name].append(record)
        self.save_database()

    def identify_speaker(
        self, embedding: np.ndarray, threshold: float = 0.75
    ) -> tuple[Optional[str], float]:
        """Find the highest-scoring profile using cosine similarity.

        Args:
            embedding: Nonempty, finite, one-dimensional query embedding.
                Normally this is a 256-dimensional d-vector. Stored vectors
                must have the same shape as the query.
            threshold: Minimum similarity required to return a speaker name.
                The comparison is inclusive; the default is ``0.75``.

        Returns:
            A pair ``(name, similarity)``. The name is ``None`` when no positive
            match reaches the threshold. The score is the best positive
            similarity even when below threshold, or ``0.0`` if no usable
            match exists. Invalid queries return ``(None, 0.0)``; invalid stored
            vectors are skipped.

        Note:
            Cosine similarity is ``dot(a, b) / (norm(a) * norm(b))``. Zero
            vectors have no defined cosine similarity and are excluded.
            Negative scores do not replace the initial zero score. Equal
            positive scores retain the first profile in insertion order.
        """
        if not self.speaker_data:
            return None, 0

        try:
            embedding = np.asarray(embedding, dtype=np.float64)
            if embedding.ndim != 1 or embedding.size == 0:
                return None, 0.0
            if not np.all(np.isfinite(embedding)):
                return None, 0.0
            norm_a = np.linalg.norm(embedding)
            if not np.isfinite(norm_a) or norm_a <= 0:
                return None, 0.0
        except (TypeError, ValueError, OverflowError):
            return None, 0.0

        try:
            from scipy.spatial.distance import cosine

            has_scipy = True
        except ImportError:
            has_scipy = False

        best_match: Optional[str] = None
        best_similarity = 0.0

        for name, stored_embedding in self.speaker_data.items():
            # Validate before either implementation: SciPy otherwise warns on
            # zero norms, and mismatched shapes can abort the entire search.
            try:
                stored_embedding = np.asarray(stored_embedding, dtype=np.float64)
                if stored_embedding.shape != embedding.shape:
                    continue
                if not np.all(np.isfinite(stored_embedding)):
                    continue
                norm_b = np.linalg.norm(stored_embedding)
                if not np.isfinite(norm_b) or norm_b <= 0:
                    continue
            except (TypeError, ValueError, OverflowError):
                continue

            # Normalize separately to avoid overflow in norm_a * norm_b.
            normalized_query = embedding / norm_a
            normalized_stored = stored_embedding / norm_b
            if has_scipy:
                similarity = float(1.0 - cosine(normalized_query, normalized_stored))
            else:
                similarity = float(np.dot(normalized_query, normalized_stored))

            if not np.isfinite(similarity):
                continue
            # Roundoff can put an otherwise valid cosine slightly outside [-1, 1].
            similarity = float(np.clip(similarity, -1.0, 1.0))
            if similarity > best_similarity:
                best_similarity = similarity
                best_match = name

        if best_similarity >= threshold:
            return best_match, best_similarity
        return None, best_similarity
