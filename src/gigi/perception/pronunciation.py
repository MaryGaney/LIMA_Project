"""Assess spoken pronunciation using an offline Citrinet acoustic model.

This module belongs to Gigi's perception layer. It converts mono audio into
log-mel acoustic features, runs a Citrinet-256 model through Rockchip's RKNN
runtime, aligns the output with a requested text, and returns a scalar
Goodness of Pronunciation (GOP) score in the range 0--100.

The scoring pipeline consists of:

1. Vocabulary-based greedy tokenization of the target text.
2. Pre-emphasis, a Hann-window STFT, Slaney-scale mel filtering, logarithmic
   compression, and per-mel-channel mean-variance normalization.
3. Acoustic inference on the RK3588 NPU, using the exported model's fixed input
   shape of ``(1, 64, 298)``.
4. CTC Viterbi forced alignment with blank token ID 0.
5. Averaging aligned token-frame log-posterior differences against each frame's
   most likely symbol, then exponentiating to obtain a percentage-like score.

The alignment operates on vocabulary tokens, not explicit phonemes. The returned
value is an aggregate score for the supplied target word or phrase; this module
does not return separate phone or word scores. It is a relative acoustic score,
not a calibrated probability that a pronunciation is correct.

Dependencies:
    NumPy is required. Librosa is imported lazily for feature extraction.
    ``rknnlite.api.RKNNLite`` is needed only for hardware inference. Default model
    and vocabulary locations come from ``gigi.core.config.RESOURCES_DIR``.

Hardware and model assumptions:
    The deployed RKNN model is expected to provide a first output with shape
    ``(1, T, V)``, where T is the acoustic output length and V is the vocabulary
    size. Its token ordering must match the JSON vocabulary, with CTC blank at
    index 0. Audio must already be mono and sampled at 16 kHz; no recording,
    mixing, or resampling is performed here.

Fallback behavior:
    If the model is missing or its runtime cannot initialize, assessment uses
    optional transcription text similarity instead of acoustic inference. This
    mock mode supports development without NPU hardware and is not a measure
    of acoustic pronunciation quality.
"""

import os
import json
import logging
from typing import Any

import numpy as np
from numpy.typing import ArrayLike, NDArray


# --- Target Text Tokenization ---


class SimpleBPETokenizer:
    """Greedily tokenize text using an exported SentencePiece-style vocabulary.

    Vocabulary IDs are the positions of strings in the JSON vocabulary list.
    Text is lowercased and split on whitespace; each word is then matched using
    the longest available substring at each position.

    This is a lightweight approximation, not a full SentencePiece implementation:
    it uses a literal space as the word-start prefix, does not apply learned BPE
    merge ranks, and does not implement SentencePiece's Unicode normalization.
    The exported vocabulary must therefore use the same prefix representation
    for tokenization to agree with the acoustic model.

    Args:
        vocab_path: Path to a UTF-8 JSON vocabulary list. A missing file produces
            an empty vocabulary rather than an initialization failure.

    Attributes:
        vocab: Loaded vocabulary in token-ID order.
        token_to_id: Mapping from vocabulary strings to integer IDs.

    Raises:
        OSError: If an existing vocabulary file cannot be read.
        json.JSONDecodeError: If the file contains invalid JSON.
        TypeError: If vocabulary entries cannot be used as dictionary keys.

    Example:
        >>> tokenizer = SimpleBPETokenizer("citrinet_vocab.json")
        >>> token_ids = tokenizer.tokenize("hello robot")
    """

    def __init__(self, vocab_path: str | os.PathLike[str]) -> None:
        """Load the vocabulary and build the token lookup table.

        Args:
            vocab_path: Path to a JSON list of token strings.

        Returns:
            None.

        Raises:
            OSError: If an existing file cannot be read.
            json.JSONDecodeError: If the file contains invalid JSON.
            TypeError: If vocabulary entries are unhashable.
        """
        self.vocab: list[str]
        if os.path.exists(vocab_path):
            with open(vocab_path, "r", encoding="utf-8") as f:
                self.vocab = json.load(f)
        else:
            self.vocab = []

        self.token_to_id: dict[str, int] = {
            tok: idx for idx, tok in enumerate(self.vocab)
        }

    def tokenize(self, text: str) -> list[int]:
        """Convert text into greedy longest-match vocabulary IDs.

        Unknown characters each emit the ``"[unk]"`` ID, or ID 0 if that token
        is absent. Because the scorer also assumes ID 0 is CTC blank, production
        vocabularies should provide a distinct unknown token.

        Args:
            text: Target word or phrase. Case and surrounding whitespace are
                discarded.

        Returns:
            Token IDs in text order. Empty text or an empty vocabulary returns
            an empty list.

        Raises:
            AttributeError: If a non-string input does not support ``lower``.
        """
        if not self.vocab:
            return []

        text = text.lower().strip()
        words = text.split()
        tokens: list[int] = []

        for word in words:
            # SentencePiece commonly represents word starts with U+2581 ("▁").
            # This implementation preserves its literal-space convention; the
            # exported vocabulary must use matching token strings.
            word_str = " " + word
            curr_idx = 0

            while curr_idx < len(word_str):
                matched = False
                # Try the longest remaining substring first. This is greedy
                # vocabulary matching, not application of BPE merge priorities.
                for length in range(len(word_str) - curr_idx, 0, -1):
                    sub = word_str[curr_idx:curr_idx + length]
                    if sub in self.token_to_id:
                        tokens.append(self.token_to_id[sub])
                        curr_idx += length
                        matched = True
                        break

                if not matched:
                    # Consume one character to guarantee forward progress even
                    # when the vocabulary cannot represent the input.
                    tokens.append(self.token_to_id.get("[unk]", 0))
                    curr_idx += 1

        return tokens


# --- Acoustic Feature Extraction ---


class MelPreprocessor:
    """Extract normalized log-mel features for the exported Citrinet model.

    The default configuration uses 16 kHz audio, 64 mel channels, a 512-point
    FFT, a 400-sample analysis window, and a 160-sample hop. These correspond
    to a 25 ms window and a 10 ms hop at the default sample rate.

    Slaney mel filters and channel-wise normalization approximate the deployed
    NeMo preprocessing configuration. Exact compatibility depends on the
    preprocessing settings used when exporting the acoustic model.

    Args:
        sample_rate: Sampling rate of the incoming audio, in Hz.
        n_mels: Number of mel-frequency channels.
        n_fft: FFT size in samples.
        win_length: Hann analysis-window length in samples.
        hop_length: Distance between successive frames in samples.

    Notes:
        The mel upper frequency is fixed at 8 kHz, as in the existing deployed
        configuration. Changing ``sample_rate`` does not resample input audio
        or automatically change that upper frequency.
    """

    def __init__(
        self,
        sample_rate: int = 16000,
        n_mels: int = 64,
        n_fft: int = 512,
        win_length: int = 400,
        hop_length: int = 160,
    ) -> None:
        """Store the acoustic feature configuration.

        Args:
            sample_rate: Input sampling rate in Hz.
            n_mels: Number of mel filters.
            n_fft: FFT size.
            win_length: Analysis-window length.
            hop_length: Frame stride.

        Returns:
            None.

        Raises:
            No exceptions are intentionally raised during initialization.
            Configuration validation is delegated to Librosa at preprocessing.
        """
        self.sample_rate = sample_rate
        self.n_mels = n_mels
        self.n_fft = n_fft
        self.win_length = win_length
        self.hop_length = hop_length

    def preprocess(self, audio: ArrayLike) -> NDArray[np.floating]:
        """Compute a mel-channel-by-time normalized feature matrix.

        Args:
            audio: Nonempty, finite, one-dimensional real audio samples at
                ``self.sample_rate``. Floating-point waveform samples are
                expected; amplitude scaling is not performed.

        Returns:
            A floating-point array with shape ``(n_mels, frames)``. Frame count
            is determined by Librosa's centered STFT.

        Raises:
            ImportError: If Librosa is unavailable.
            TypeError: If samples are not real numeric values.
            ValueError: If audio is empty, non-mono, or non-finite, or if
                Librosa rejects the feature configuration.

        Example:
            >>> features = MelPreprocessor().preprocess(
            ...     np.zeros(16000, dtype=np.float32)
            ... )
            >>> features.shape[0]
            64
        """
        import librosa

        audio = np.asarray(audio)
        if audio.ndim != 1 or audio.size == 0:
            raise ValueError("Audio must be a nonempty one-dimensional waveform.")
        if not np.issubdtype(audio.dtype, np.number) or np.iscomplexobj(audio):
            raise TypeError("Audio samples must be real numeric values.")
        if not np.all(np.isfinite(audio)):
            raise ValueError("Audio samples must be finite.")

        # Pre-emphasis boosts high-frequency content. The first sample is
        # retained because it has no predecessor for the first-order filter.
        audio = np.append(audio[0], audio[1:] - 0.97 * audio[:-1])

        # Centered STFT pads the waveform so each frame is centered on its
        # corresponding sample position, including near the signal boundaries.
        stft = librosa.stft(
            audio,
            n_fft=self.n_fft,
            hop_length=self.hop_length,
            win_length=self.win_length,
            window="hann",
            center=True,
        )

        power = np.abs(stft) ** 2

        # Slaney-scale filters (htk=False) aggregate FFT-bin power into mel
        # bands. Librosa supplies its default Slaney filter normalization.
        mel = librosa.feature.melspectrogram(
            S=power,
            sr=self.sample_rate,
            n_mels=self.n_mels,
            n_fft=self.n_fft,
            hop_length=self.hop_length,
            htk=False,
            fmin=0.0,
            fmax=8000.0,
        )

        # The additive floor keeps silent bands away from log(0).
        log_mel = np.log(mel + 1e-5)

        # Normalize each channel over time. Epsilon prevents division by zero
        # for constant channels, including silence and single-frame inputs.
        mean = log_mel.mean(axis=1, keepdims=True)
        std = log_mel.std(axis=1, keepdims=True)
        log_mel = (log_mel - mean) / (std + 1e-5)

        return log_mel


# --- NPU Inference and Pronunciation Assessment ---


class CitrinetGOP:
    """Provide offline, aggregate pronunciation assessment on a Rockchip NPU.

    The acoustic path uses Citrinet-256 CTC outputs and forced alignment to
    compare the requested token sequence against the observed speech. Missing
    hardware or model resources activate a transcription-based mock fallback.

    Args:
        model_path: RKNN model path. Defaults to
            ``RESOURCES_DIR / "citrinet_256.rknn"``.
        vocab_path: JSON vocabulary path. Defaults to
            ``RESOURCES_DIR / "citrinet_vocab.json"``.

    Attributes:
        tokenizer: Greedy vocabulary tokenizer for target text.
        preprocessor: Log-mel feature extractor.
        rknn: RKNN runtime instance, or None if it was not created.
        use_mock: Whether to score transcription similarity instead of audio.

    Raises:
        ImportError: If Gigi's resource configuration cannot be imported.
        OSError: If an existing vocabulary file cannot be read.
        json.JSONDecodeError: If the vocabulary contains invalid JSON.

    Example:
        >>> engine = CitrinetGOP()
        >>> try:
        ...     score = engine.calculate_gop(
        ...         np.zeros(16000, dtype=np.float32),
        ...         "hello",
        ...         transcription="hello",
        ...     )
        ... finally:
        ...     engine.close()
    """

    def __init__(
        self,
        model_path: str | os.PathLike[str] | None = None,
        vocab_path: str | os.PathLike[str] | None = None,
    ) -> None:
        """Initialize resources and attempt to start the RKNN runtime.

        Args:
            model_path: Optional path to the exported RKNN acoustic model.
            vocab_path: Optional path to its ordered JSON vocabulary.

        Returns:
            None.

        Raises:
            ImportError: If Gigi's resource configuration is unavailable.
            OSError: If an existing vocabulary cannot be read.
            json.JSONDecodeError: If vocabulary JSON is malformed.

        Notes:
            RKNN loading and runtime initialization failures are reported and
            switch the instance to mock mode rather than propagating.
        """
        from gigi.core.config import RESOURCES_DIR

        if model_path is None:
            model_path = str(RESOURCES_DIR / "citrinet_256.rknn")
        if vocab_path is None:
            vocab_path = str(RESOURCES_DIR / "citrinet_vocab.json")

        self.tokenizer = SimpleBPETokenizer(vocab_path)
        self.preprocessor = MelPreprocessor()
        self.rknn: Any = None
        self.use_mock: bool = False

        if not os.path.exists(model_path):
            print(
                f"[Citrinet GOP] RKNN model file not found at {model_path}. "
                "Running in MOCK mode."
            )
            self.use_mock = True
        else:
            try:
                name_to_level = logging._nameToLevel.copy()
                level_to_name = logging._levelToName.copy()
                root_level = logging.getLogger().level
                try:
                    from rknnlite.api import RKNNLite
                finally:
                    logging._nameToLevel.clear()
                    logging._nameToLevel.update(name_to_level)
                    logging._levelToName.clear()
                    logging._levelToName.update(level_to_name)
                    logging.getLogger().setLevel(root_level)

                self.rknn = RKNNLite()
                ret = self.rknn.load_rknn(model_path)
                if ret != 0:
                    try:
                        self.rknn.release()
                    except Exception:
                        pass
                    finally:
                        self.rknn = None
                    raise RuntimeError(f"load_rknn failed with code {ret}")
                ret = self.rknn.init_runtime()
                if ret != 0:
                    try:
                        self.rknn.release()
                    except Exception:
                        pass
                    finally:
                        self.rknn = None
                    raise RuntimeError(f"init_runtime failed with code {ret}")
                print(
                    "[Citrinet GOP] Citrinet-256 RKNN model loaded successfully "
                    f"from {model_path}."
                )
            except Exception as e:
                print(
                    f"[Citrinet GOP] Failed to initialize RKNN runtime: {e}. "
                    "Running in MOCK mode."
                )
                self.use_mock = True

    def calculate_gop(
        self,
        audio_float: ArrayLike,
        target_text: str,
        transcription: str | None = None,
    ) -> float:
        """Assess a target word or phrase and return its aggregate GOP score.

        Args:
            audio_float: Mono waveform sampled at 16 kHz. Ignored in mock mode.
            target_text: Expected word or phrase in the model's vocabulary.
            transcription: Optional recognized text used only in mock mode.

        Returns:
            A float between 0 and 100. Acoustic processing errors, empty target
            token sequences, invalid model outputs, and impossible alignments
            return 0.0. Mock mode returns text similarity multiplied by 100,
            or 0.0 when no transcription is provided.

        Raises:
            AttributeError: In mock mode, if non-string text inputs do not
                support the required string operations. Acoustic-path
                exceptions are caught, reported, and converted to 0.0.

        Notes:
            Only the first 298 feature frames are used; shorter inputs are
            zero-padded after normalization. Alignment uses all model output
            frames, including outputs influenced by padding. The result is
            frame-weighted, so tokens held for more frames contribute more.
        """
        if self.use_mock:
            from difflib import SequenceMatcher

            if transcription:
                t_clean = transcription.lower().strip()
                target_clean = target_text.lower().strip()
                # Preserve the exact-word shortcut for a single target word
                # embedded in a longer transcription. Phrases use similarity.
                if target_clean in t_clean.split():
                    similarity = 1.0
                else:
                    similarity = SequenceMatcher(
                        None, target_clean, t_clean
                    ).ratio()
            else:
                similarity = 0.0

            return float(similarity * 100.0)

        try:
            # 1. Extract features and satisfy the RKNN model's static shape.
            log_mel = self.preprocessor.preprocess(audio_float)
            STATIC_T = 298
            if log_mel.shape[1] < STATIC_T:
                log_mel = np.pad(
                    log_mel,
                    ((0, 0), (0, STATIC_T - log_mel.shape[1])),
                    mode="constant",
                )
            else:
                log_mel = log_mel[:, :STATIC_T]
            log_mel = np.expand_dims(log_mel, axis=0).astype(np.float32)

            # 2. Infer acoustic symbols. The first batch of the first output
            # must be a time-by-vocabulary matrix, possibly downsampled in time.
            outputs = self.rknn.inference(inputs=[log_mel])
            logits = np.asarray(outputs[0][0])
            if (
                logits.ndim != 2
                or 0 in logits.shape
                or not np.all(np.isfinite(logits))
            ):
                return 0.0

            # Subtracting each frame's maximum stabilizes exponentiation.
            # Normalization also works for already-normalized log probabilities.
            # The final floor prevents log(0) after exponent underflow.
            exp_logits = np.exp(
                logits - np.max(logits, axis=-1, keepdims=True)
            )
            log_probs = np.log(
                exp_logits / np.sum(exp_logits, axis=-1, keepdims=True) + 1e-20
            )

            # 3. Translate the requested text into acoustic vocabulary IDs.
            target_tokens = self.tokenizer.tokenize(target_text)
            if not target_tokens:
                return 0.0

            T, V = log_probs.shape
            if any(token < 0 or token >= V for token in target_tokens):
                return 0.0

            # 4. CTC forced alignment uses a blank-interleaved state sequence:
            # [blank, token_1, blank, token_2, ..., blank]. A state identifies
            # a particular target position, even when token IDs are repeated.
            Y_prime: list[int] = []
            for token in target_tokens:
                Y_prime.append(0)
                Y_prime.append(token)
            Y_prime.append(0)
            S = len(Y_prime)

            # dp[t, s] is the best cumulative log probability of reaching
            # target state s at frame t. Unreachable states remain -infinity.
            # Complexity is O(T*S) in both time and stored tables.
            dp = np.full((T, S), -np.inf)
            backpointers = np.zeros((T, S), dtype=int)

            # A valid CTC path starts at the initial blank or first token.
            dp[0, 0] = log_probs[0, Y_prime[0]]
            if S > 1:
                dp[0, 1] = log_probs[0, Y_prime[1]]

            for t in range(1, T):
                for s in range(S):
                    # Staying permits a token or blank to occupy many frames.
                    opt1 = dp[t - 1, s]

                    # Advancing one state enters the next token or blank.
                    opt2 = dp[t - 1, s - 1] if s > 0 else -np.inf

                    # Skipping a blank is allowed only between different
                    # tokens. Repeated tokens require a separating blank so
                    # CTC collapse does not merge them into one occurrence.
                    if (
                        s > 1
                        and Y_prime[s] != 0
                        and Y_prime[s] != Y_prime[s - 2]
                    ):
                        opt3 = dp[t - 1, s - 2]
                    else:
                        opt3 = -np.inf

                    max_val = max(opt1, opt2, opt3)
                    if max_val == -np.inf:
                        continue

                    dp[t, s] = log_probs[t, Y_prime[s]] + max_val

                    # Deterministic ties prefer staying, then advancing one.
                    if max_val == opt1:
                        backpointers[t, s] = s
                    elif max_val == opt2:
                        backpointers[t, s] = s - 1
                    else:
                        backpointers[t, s] = s - 2

            # 5. A complete alignment ends at the final token or trailing
            # blank. Any earlier state would leave target tokens unconsumed.
            best_s = (
                S - 1 if dp[T - 1, S - 1] > dp[T - 1, S - 2] else S - 2
            )
            if dp[T - 1, best_s] == -np.inf:
                return 0.0

            path: list[int] = []
            curr_s = best_s
            for t in range(T - 1, -1, -1):
                path.append(curr_s)
                curr_s = backpointers[t, curr_s]
            path.reverse()

            # 6. Score only token states; blank frames carry no direct GOP
            # contribution. For each token frame:
            #   score = log P(target | frame) - max_v log P(v | frame).
            # This is nonpositive and equals zero when the target is best.
            scores: list[float] = []
            for t in range(T):
                state = path[t]
                if state % 2 == 1:
                    token_id = Y_prime[state]
                    frame_log_probs = log_probs[t]
                    max_log_prob = np.max(frame_log_probs)
                    frame_score = frame_log_probs[token_id] - max_log_prob
                    scores.append(float(frame_score))

            if not scores:
                return 0.0

            # Exponentiating the mean log ratio yields the geometric mean
            # of target-to-best posterior ratios, scaled to 0--100.
            mean_score = np.mean(scores)
            gop_score = np.exp(mean_score) * 100.0
            return float(gop_score)

        except Exception as e:
            print(f"[Citrinet GOP] Error during assessment: {e}")
            return 0.0

    # --- Runtime Lifecycle ---

    def close(self) -> None:
        """Release the RKNN runtime's hardware resources if it was created.

        Call this during perception shutdown or in a ``finally`` block.
        Assessments must not be performed after releasing the runtime.

        Returns:
            None.

        Raises:
            Exception: Any error raised by the RKNN runtime's ``release``
                method is propagated to the caller.

        Notes:
            Repeated-release behavior is determined by RKNNLite; this method
            does not guarantee that repeated calls are safe.
        """
        if self.rknn is not None:
            self.rknn.release()
            self.rknn = None
