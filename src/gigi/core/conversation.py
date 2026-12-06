"""Language-model conversations, retrieval, and speech-ready streaming for Gigi.

This module connects the robot framework to one of two HTTP language-model
backends, selected by :data:`gigi.core.config.IS_ROBOT`:

* On the Orange Pi RK3588 robot, requests go to the local RKLLM NPU service at
  ``http://localhost:8080/rkllm_chat`` using the ``qwen`` model.
* On PC/Mac development machines, requests go to Ollama's OpenAI-compatible
  endpoint at ``http://localhost:11434/v1/chat/completions`` using
  ``llama3.2:1b-instruct-q4_K_M``.

Both services must support the chat-completion payload used here. Streaming
additionally requires OpenAI-style ``choices`` containing ``delta.content`` or
``text``. The client accepts server-sent event (SSE) data lines and newline-
delimited JSON records. Each HTTP request uses the shared ``LLM_TIMEOUT``.

The optional retrieval-augmented generation (RAG) layer reads a local UTF-8 text
file, indexes its paragraphs with scikit-learn's TF-IDF vectorizer, and selects
context using cosine similarity. This is a lightweight lexical retriever:
it needs neither an embedding service nor a vector database.

The public API supports three interaction patterns:

* Stateless requests, optionally augmented with the current speaker and RAG.
* Stateful dialogue with a bounded recent history and a retained system prompt.
* Sentence-chunked streaming that can pre-buffer speech audio and notify a
  consumer as text arrives.

A character object may be attached externally as ``conversation.character``.
Its optional ``current_speaker`` attribute labels user prompts; its optional
``speech.update_audio_objects`` method prepares audio for streamed sentences.
This module does not directly control microphones, speakers, or robot actuators.

Fluid dialogue evaluation uses a separate classifier prompt to decide whether
a transcript answers the most recent robot-side history entry. Response
sanitization removes common role echoes and hallucinated additional turns.

Dependencies:
    ``requests`` for HTTP transport, ``scikit-learn`` for TF-IDF retrieval, and
    the Gigi configuration module for backend selection. Model servers and
    model installation are managed outside this module.

Notes:
    Network and retrieval failures normally produce logged diagnostics and
    fallback responses. Selected non-streaming methods can propagate request
    errors through ``raise_on_error``. Conversation history is mutable and is
    not synchronized; callers should serialize stateful access when sharing
    an instance across threads.
"""

import json
import requests
import threading
import random
import re
from typing import Any, Callable, Iterator

from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity
from gigi.core.config import IS_ROBOT


# Requests applies this timeout to connection establishment and socket reads;
# it is not a wall-clock limit for an entire streaming conversation.
LLM_TIMEOUT = 120


# ------------------------------------------------------------------
# Response sanitization and sentence extraction
# ------------------------------------------------------------------
def clean_response(text: str) -> str:
    """Remove role echoes and hallucinated speaker turns from model output.

    A leading robot/assistant/student/Gigi label is stripped. A subsequent
    newline followed by a recognized speaker label ends the response, preventing
    the model's invented next dialogue turn from being spoken. Ordinary sentence
    boundaries are not truncated.

    Args:
        text: Raw model response.

    Returns:
        Sanitized text. An empty input is returned unchanged; a nonempty input
        that becomes empty after sanitization receives a conversational fallback.

    Raises:
        TypeError: If a truthy non-string input is passed to the regular
            expression operations.

    Example:
        >>> clean_response("Assistant: Hello!\\nStudent: Hi.")
        'Hello!'
    """
    if not text:
        return text

    # Remove only a leading role echo, not labels embedded in normal prose.
    text = re.sub(
        r"^(robot:|assistant:|student:|gigi:)\s*",
        "",
        text.strip(),
        flags=re.IGNORECASE,
    )

    # A role label on a new line marks a likely hallucinated extra turn.
    text = re.split(
        r"\n\s*(student:|robot:|user:|assistant:|gigi:)",
        text,
        flags=re.IGNORECASE,
    )[0]
    return text.strip() or "That sounds really interesting — tell me more!"


def _first_sentence(text: str) -> str:
    """Sanitize text and extract its first punctuation-delimited sentence.

    This deliberately simple heuristic splits after ``.``, ``!``, or ``?``
    followed by whitespace. It does not perform linguistic sentence detection
    and can therefore treat abbreviations as sentence endings.

    Args:
        text: Raw model response.

    Returns:
        The first cleaned sentence, including its ending punctuation when
        present. An empty input is returned unchanged.

    Raises:
        TypeError: If a truthy non-string input cannot be sanitized.

    Example:
        >>> _first_sentence("Gigi: Hello! How are you?")
        'Hello!'
    """
    if not text:
        return text
    cleaned = clean_response(text)

    # End-of-string punctuation already belongs to the final split segment.
    sentences = re.split(r"(?<=[.!?])\s+", cleaned)
    if sentences:
        return sentences[0].strip()
    return cleaned


# ------------------------------------------------------------------
# Conversation client
# ------------------------------------------------------------------
class Conversation:
    """Coordinate model requests, optional retrieval, and dialogue history.

    Backend selection is automatic and uses ``IS_ROBOT``. Stateless methods
    leave ``conversation_history`` untouched, while
    :meth:`get_response_with_tts_sync` appends user and assistant turns.
    :meth:`chat` exposes the raw non-streaming completion interface, and
    :meth:`stream_chat` exposes sentence-oriented streaming.

    Args:
        system_prompt: Initial stateful system instruction. A falsey value uses
            the built-in child-friendly Gigi prompt.
        use_rag: Whether to enable local TF-IDF context retrieval.
        rag_file_path: Optional path to the UTF-8 knowledge file. Initialization
            occurs only when both this path and ``use_rag`` are truthy.

    Attributes:
        conversation_history: Mutable messages for stateful dialogue.
        max_history: Number of recent turn pairs used when trimming history.
        rag_chunks: Nonempty document paragraphs used by the retriever.
        vectorizer: Fitted TF-IDF vectorizer, or ``None`` before initialization.
        tfidf_matrix: Sparse document matrix, or ``None`` before initialization.
        ollama_url: Selected backend URL; the name is retained for compatibility.
        ollama_model: Default model name for the selected backend.
        fast_model: Model used for fluid dialogue evaluation.
        waiting_options: Available conversational waiting phrases.
        timeout_options: Fallback phrases used after completion failures.

    Notes:
        Construction does not contact the model server. Optional RAG setup
        errors are logged rather than propagated. An externally assigned
        ``character`` can provide speaker labels and streaming speech support.

    Example:
        >>> conversation = Conversation()  # No model request yet.
        >>> conversation.conversation_history[0]["role"]
        'system'
    """

    def __init__(
        self,
        system_prompt: str | None = None,
        use_rag: bool = False,
        rag_file_path: str | None = None,
    ) -> None:
        """Initialize backend settings, local retrieval, and dialogue state.

        Args:
            system_prompt: Optional initial system message.
            use_rag: Enable retrieval from a local document.
            rag_file_path: UTF-8 document path used when retrieval is enabled.

        Returns:
            None.

        Notes:
            File-reading and vectorizer errors are handled by
            :meth:`_initialize_rag`. No model-server connection is opened here.
        """
        self.use_rag = use_rag
        self.rag_file_path = rag_file_path
        self.rag_chunks: list[str] = []
        self.vectorizer: TfidfVectorizer | None = None
        # fit_transform returns a SciPy sparse matrix; avoid introducing a
        # direct SciPy import solely to describe this implementation detail.
        self.tfidf_matrix: Any = None

        if self.use_rag and self.rag_file_path:
            self._initialize_rag()

        # Keep endpoint and model selection centralized so all request paths
        # share the same robot/development configuration.
        if IS_ROBOT:
            self.ollama_url = "http://localhost:8080/rkllm_chat"
            self.ollama_model = "qwen"
            self.fast_model = "qwen"
        else:
            self.ollama_url = "http://localhost:11434/v1/chat/completions"
            self.ollama_model = "llama3.2:1b-instruct-q4_K_M"
            self.fast_model = "llama3.2:1b-instruct-q4_K_M"

        self.conversation_history: list[dict[str, Any]] = []

        default_system = (
            "Your name is Gigi, a social robot teaching assistant. "
            "You are going to interact with children in a friendly and engaging manner. "
            "You are perky, curious and generally happy. "
            "Reply with ONE short conversational sentence. "
            "Do NOT use lists, bullet points, or numbers. "
            "Do NOT give multiple ideas or explanations. "
            "Speak naturally as if talking out loud. "
            "Stop immediately after the first sentence."
        )

        self.conversation_history.append({
            "role": "system",
            "content": system_prompt if system_prompt else default_system,
        })

        self.max_history = 5

        self.waiting_options = [
            "You know, that is a really thoughtful way to look at it. I was just considering how that fits into our activity today.",
            "Let me take a good look at what we have found so far. It is really interesting how all these pieces are coming together.",
            "I am really glad you shared that with me. It is exactly that kind of creativity that makes working on this so much fun.",
            "You know, I was just noticing how much effort you are putting into this today. It is really wonderful to see how you are approaching these ideas.",
            "It is so interesting to hear your perspective on this. I always find that everyone sees things just a little bit differently.",
        ]

        self.timeout_options = [
            "That was great, thank you.",
            "Thank you for sharing your thoughts.",
            "Amazing discussions.",
        ]

    # ------------------------------------------------------------------
    # Local TF-IDF retrieval
    # ------------------------------------------------------------------
    def _initialize_rag(self) -> None:
        """Read the knowledge file and build its TF-IDF retrieval index.

        Blank-line-separated paragraphs become chunks. If that produces no
        chunks, nonempty individual lines are tried. English stop words are
        removed by the vectorizer, and the resulting sparse matrix is retained
        for subsequent query comparisons.

        Returns:
            None. Updates ``rag_chunks``, ``vectorizer``, and ``tfidf_matrix``.

        Notes:
            File, encoding, and vectorizer errors—including an empty vocabulary
            for documents containing only stop words—are logged and suppressed.
            Initialization may leave partial state; retrieval also handles
            indexing errors and returns no context on failure.
        """
        try:
            with open(self.rag_file_path, "r", encoding="utf-8") as f:
                content = f.read()

            # Paragraph boundaries preserve coherent pieces of knowledge.
            chunks = [c.strip() for c in content.split("\n\n") if c.strip()]
            if not chunks:
                chunks = [c.strip() for c in content.split("\n") if c.strip()]

            self.rag_chunks = chunks
            if self.rag_chunks:
                self.vectorizer = TfidfVectorizer(stop_words="english")
                self.tfidf_matrix = self.vectorizer.fit_transform(self.rag_chunks)
                print(f"RAG initialized with {len(self.rag_chunks)} chunks.")
        except Exception as e:
            print(f"Error initializing RAG: {e}")

    def retrieve_rag_context(self, user_query: str, top_k: int = 2) -> str:
        """Retrieve document chunks lexically similar to a user query.

        The query is transformed with the document vocabulary. Cosine
        similarities rank the chunks, and only candidates with a score strictly
        above ``0.05`` are included. Out-of-vocabulary queries generally yield
        zero similarity and therefore no context.

        Args:
            user_query: Query text to compare against the indexed document.
            top_k: Maximum number of ranked candidates to inspect. Intended to
                be a positive integer; values above the chunk count are capped.

        Returns:
            Selected chunks joined by blank lines, or an empty string when
            retrieval is disabled, unavailable, irrelevant, or unsuccessful.

        Notes:
            Retrieval exceptions are logged and suppressed. This method does
            not mutate conversation history or contact the model backend.
        """
        if not self.use_rag or not self.rag_chunks or self.vectorizer is None:
            return ""
        try:
            query_vec = self.vectorizer.transform([user_query])
            similarities = cosine_similarity(query_vec, self.tfidf_matrix).flatten()
            k = min(top_k, len(self.rag_chunks))

            # argsort is ascending; take its highest-ranked tail and reverse it
            # so context appears from most to least similar.
            top_indices = similarities.argsort()[-k:][::-1]
            retrieved = [
                self.rag_chunks[idx]
                for idx in top_indices
                if similarities[idx] > 0.05
            ]
            if retrieved:
                return "\n\n".join(retrieved)
        except Exception as e:
            print(f"Error retrieving RAG context: {e}")
        return ""

    # ------------------------------------------------------------------
    # Shared non-streaming transport
    # ------------------------------------------------------------------
    def _call_npu(
        self,
        messages: list[dict[str, Any]],
        model: str | None = None,
        raise_on_error: bool = False,
    ) -> str:
        """Request a raw completion from the configured backend.

        The legacy method name applies to both RKLLM and Ollama. The payload
        follows the OpenAI chat-completion shape with streaming disabled.

        Args:
            messages: Ordered role/content message dictionaries.
            model: Model override. A falsey value uses ``ollama_model``.
            raise_on_error: Propagate transport, HTTP, JSON-decoding, or response
                extraction errors instead of returning a fallback phrase.

        Returns:
            The first choice's message content, without sanitization. Returns
            a randomly selected timeout phrase on handled errors or empty
            choices. The backend is expected to supply string content.

        Raises:
            Exception: The original request or response-processing exception
                when ``raise_on_error`` is true.

        Notes:
            Empty choices are logged and use a fallback even when
            ``raise_on_error`` is true. No conversation history is modified.
        """
        payload = {
            "model": model if model else self.ollama_model,
            "messages": messages,
            "stream": False,
        }
        try:
            response = requests.post(
                self.ollama_url, json=payload, timeout=LLM_TIMEOUT
            )
            response.raise_for_status()
            data = response.json()
            if "choices" in data and data["choices"]:
                return data["choices"][0]["message"]["content"]
            print(f"[Warning] NPU returned empty choices: {data}")
        except Exception as e:
            print(f"[Error] NPU Server Error: {e}")
            if raise_on_error:
                raise e
        return random.choice(self.timeout_options)

    # ------------------------------------------------------------------
    # Sentence streaming and optional speech pre-buffering
    # ------------------------------------------------------------------
    def stream_chat(
        self,
        messages: list[dict[str, Any]],
        model: str | None = None,
        on_sentence: Callable[[str], Any] | None = None,
    ) -> Iterator[str]:
        """Yield sanitized sentence chunks from a streaming completion.

        SSE ``data:`` prefixes and metadata lines are handled before each JSON
        record is parsed. Token text accumulates until punctuation followed by
        whitespace or the current buffer end is found. Completed chunks are
        cleaned, optionally prepared for speech, and then yielded. Any remaining
        text is emitted when the stream ends, even without final punctuation.

        Args:
            messages: Ordered role/content dictionaries sent unchanged.
            model: Optional backend model override.
            on_sentence: Synchronous callback invoked with each cleaned stream
                chunk, after optional audio preparation and before yielding.

        Yields:
            Cleaned sentence chunks. On a handled streaming failure, yields one
            raw non-streaming fallback response instead.

        Raises:
            Exception: If closing the streaming response fails.

        Notes:
            If available, ``character.speech.update_audio_objects(text=...)``
            pre-buffers each chunk. HTTP, framing, JSON, content, audio, and
            callback errors inside stream processing are logged and trigger
            :meth:`_call_npu`. That fallback is not cleaned, split, or passed
            through the audio/callback hooks. Already yielded chunks remain
            delivered, so a late failure can be followed by a full fallback
            completion.

            This is a punctuation heuristic, not a language-aware segmenter.
            A punctuation mark at the current buffer end is emitted immediately;
            later tokens cannot revise that boundary. The response is closed
            when iteration completes or the generator is closed.
        """
        payload = {
            "model": model or self.ollama_model,
            "messages": messages,
            "stream": True,
        }
        response = None
        sentence_buffer = ""
        received_text = False

        def prepare_sentence(text: str) -> str:
            """Clean a chunk and run its synchronous delivery hooks.

            Args:
                text: Candidate sentence text from the token buffer.

            Returns:
                Cleaned sentence text, or an empty string for whitespace-only
                input.

            Raises:
                Exception: If sanitization, speech preparation, or the callback
                    fails. The enclosing streaming handler catches these errors.
            """
            if not text.strip():
                return ""
            sentence = clean_response(text)
            if sentence:
                # Character/speech integration is optional, allowing the same
                # client to run without robot audio components on a workstation.
                character = getattr(self, "character", None)
                speech = getattr(character, "speech", None)
                if speech:
                    update_audio = getattr(speech, "update_audio_objects", None)
                    if callable(update_audio):
                        update_audio(text=sentence)
                if on_sentence is not None:
                    on_sentence(sentence)
            return sentence

        try:
            response = requests.post(
                self.ollama_url,
                json=payload,
                stream=True,
                timeout=LLM_TIMEOUT,
            )
            response.raise_for_status()

            for line in response.iter_lines(decode_unicode=True):
                # Requests may still yield bytes when the server omits encoding
                # metadata. Normalize before inspecting SSE framing.
                if isinstance(line, bytes):
                    line = line.decode("utf-8")
                if not line:
                    continue
                line = line.strip()
                if not line or line.startswith(":"):
                    continue
                if line.startswith(("event:", "id:", "retry:")):
                    continue
                if line.startswith("data:"):
                    line = line[5:].strip()
                if line == "[DONE]":
                    break
                if not line:
                    continue

                # Validate protocol structure explicitly so unsupported or
                # malformed responses enter the non-streaming fallback path.
                data = json.loads(line)
                if not isinstance(data, dict):
                    raise ValueError("Invalid streaming response")
                if "error" in data:
                    raise ValueError(f"Streaming server error: {data['error']}")
                choices = data.get("choices")
                if not isinstance(choices, list):
                    raise ValueError("Streaming response has no choices")
                if not choices:
                    continue

                choice = choices[0]
                if not isinstance(choice, dict):
                    raise ValueError("Invalid streaming choice")
                if "delta" in choice:
                    delta = choice["delta"]
                    if not isinstance(delta, dict):
                        raise ValueError("Invalid streaming delta")
                    token = delta.get("content")
                elif "text" in choice:
                    token = choice["text"]
                else:
                    raise ValueError("Endpoint did not return streaming content")

                # Role-only deltas commonly omit content. They are not errors
                # and must not count as receipt of usable response text.
                if token is None or token == "":
                    continue
                if not isinstance(token, str):
                    raise ValueError("Streaming content must be text")

                received_text = True
                sentence_buffer += token

                # A single token can complete several sentences. Consume all
                # complete prefixes while retaining the unfinished suffix.
                while True:
                    match = re.match(
                        r"^.*?[.!?](?:\s+|$)", sentence_buffer, flags=re.DOTALL
                    )
                    if match is None:
                        break
                    sentence_buffer = sentence_buffer[match.end():]
                    sentence = prepare_sentence(match.group(0))
                    if sentence:
                        yield sentence

            if not received_text:
                raise ValueError("Endpoint returned no streaming text")

            # Preserve the final fragment rather than requiring punctuation.
            sentence = prepare_sentence(sentence_buffer)
            if sentence:
                yield sentence
        except Exception as e:
            print(f"[Error] LLM streaming error: {e}")
            yield self._call_npu(messages, model=model)
        finally:
            # Also executes when a consumer explicitly closes the generator.
            if response is not None:
                close = getattr(response, "close", None)
                if callable(close):
                    close()

    def stream_response(
        self,
        system_prompt: str,
        user_prompt: str,
        on_sentence: Callable[[str], Any] | None = None,
    ) -> Iterator[str]:
        """Stream a stateless response with speaker labeling and RAG context.

        Builds the same two-message prompt as :meth:`get_response`, then
        delegates sentence delivery to :meth:`stream_chat`. Persistent dialogue
        history is neither read into the payload nor modified.

        Args:
            system_prompt: System instruction for this request.
            user_prompt: User text, also used as the retrieval query.
            on_sentence: Optional synchronous sentence callback passed through
                to ``stream_chat``.

        Yields:
            Sentence chunks, or the raw non-streaming fallback on stream errors.

        Raises:
            Exception: If prompt construction or streaming-response cleanup
                fails. Stream-processing errors are handled by ``stream_chat``.
        """
        speaker_name = None
        if hasattr(self, "character") and self.character:
            speaker_name = getattr(self.character, "current_speaker", None)

        tagged_prompt = f"{speaker_name}: {user_prompt}" if speaker_name else user_prompt

        rag_content = self.retrieve_rag_context(user_prompt)
        final_system = system_prompt
        if rag_content:
            final_system += f"\n\nContext information:\n{rag_content}"

        messages = [
            {"role": "system", "content": final_system},
            {"role": "user", "content": tagged_prompt},
        ]
        yield from self.stream_chat(messages, on_sentence=on_sentence)

    # ------------------------------------------------------------------
    # Fluid dialogue evaluation
    # ------------------------------------------------------------------
    def check_fluid_done(self, transcript: str) -> bool:
        """Ask the fast model whether a transcript answers the robot's question.

        Searches history backward for the latest assistant, system, Gigi, or
        robot entry. A dedicated evaluator prompt accepts a valid answer
        anywhere in the transcript, even amid unrelated speech. This supports
        fluid interaction where children may answer without a rigid turn ending.

        Args:
            transcript: User speech transcript to evaluate.

        Returns:
            True when the evaluator concludes ``ANSWERED``; otherwise False.
            Errors and unrecognized conclusions return False.

        Notes:
            The initial system entry is eligible as the robot query when no
            later robot-side entry exists. Structured conclusions are preferred;
            a final-line keyword check supports less strictly formatted output.
            This is model-based classification, not deterministic semantic
            validation, and does not modify history.
        """
        last_robot_query = ""
        for msg in reversed(self.conversation_history):
            if msg["role"] in ["assistant", "system", "gigi", "robot"]:
                last_robot_query = msg["content"]
                break

        system_prompt = (
            "You are a logical evaluator. Classify if the User's response answers the Robot's question. "
            "If the user provides a valid answer ANYWHERE in their response, even if they also talk about unrelated things, it is considered ANSWERED. "
            "First, print your reasoning. Then, on a new line at the very end, output exactly 'CONCLUSION: ANSWERED' or 'CONCLUSION: UNANSWERED'.\n\n"
            "=== EXAMPLES ===\n"
            "Robot: What's your favorite color?\nUser: My favorite is blue.\n"
            "Reasoning: The user explicitly states their favorite color is blue.\nCONCLUSION: ANSWERED\n\n"
            "Robot: What's your favorite color?\nUser: Today is Thursday.\n"
            "Reasoning: The user talks about the day of the week, which does not answer the question about color.\nCONCLUSION: UNANSWERED\n\n"
            "Robot: What did you eat for breakfast?\nUser: I woke up really late today and was super tired, but I managed to eat some cereal.\n"
            "Reasoning: The user mentions eating cereal, which answers the question, despite the unrelated preamble.\nCONCLUSION: ANSWERED\n"
            "=== END OF EXAMPLES ==="
        )

        user_prompt = (
            "Now, evaluate the following:\n\n"
            f"Robot: {last_robot_query}\n"
            f"User: {transcript}\n"
            "Reasoning:"
        )

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

        try:
            raw = self._call_npu(messages, model=self.fast_model)
            response_text = raw.strip().upper()
            print(f"DEBUG: Response from check_fluid_done:\n{response_text}")

            # UNANSWERED contains ANSWERED as a substring, so reject the
            # negative conclusion explicitly before accepting a positive one.
            if (
                "CONCLUSION: ANSWERED" in response_text
                and "CONCLUSION: UNANSWERED" not in response_text
            ):
                return True
            elif "CONCLUSION: UNANSWERED" in response_text:
                return False

            # Some models omit the required prefix; inspect only the last line
            # to avoid treating an intermediate reasoning statement as a verdict.
            last_line = response_text.split("\n")[-1]
            if "ANSWERED" in last_line and "UNANSWERED" not in last_line:
                return True
            return False
        except Exception as e:
            print(f"Error in check_fluid_done: {e}")
            return False

    # ------------------------------------------------------------------
    # Stateless non-streaming API
    # ------------------------------------------------------------------
    def get_response(
        self,
        system_prompt: str,
        user_prompt: str,
        raise_on_error: bool = False,
    ) -> str:
        """Generate a cleaned stateless response for the interaction manager.

        The request contains a fresh system/user pair. An available current
        speaker labels the user text, and retrieved context is appended to the
        system instruction. Conversation history is not modified.

        Args:
            system_prompt: System instruction for this request.
            user_prompt: User text and RAG retrieval query.
            raise_on_error: Forward request errors from ``_call_npu`` instead of
                returning its fallback phrase.

        Returns:
            Sanitized model response. Sentence count is not enforced here;
            callers may request one sentence through their system instruction.

        Raises:
            Exception: If prompt construction or sanitization fails, or if a
                backend error occurs with ``raise_on_error`` enabled.

        Example:
            With a running backend::

                conversation = Conversation()
                reply = conversation.get_response(
                    system_prompt="You are Gigi. Reply in one short sentence.",
                    user_prompt="Why is the sky blue?",
                )
        """
        speaker_name = None
        if hasattr(self, "character") and self.character:
            speaker_name = getattr(self.character, "current_speaker", None)

        tagged_prompt = f"{speaker_name}: {user_prompt}" if speaker_name else user_prompt

        rag_content = self.retrieve_rag_context(user_prompt)
        final_system = system_prompt
        if rag_content:
            final_system += f"\n\nContext information:\n{rag_content}"

        messages = [
            {"role": "system", "content": final_system},
            {"role": "user", "content": tagged_prompt},
        ]

        raw = self._call_npu(messages, raise_on_error=raise_on_error)
        # Preserve the full cleaned reply; unlike the stateful API below, this
        # method does not truncate to the first sentence.
        result = clean_response(raw)
        print(f"[Gigi] Gigi: {result}")
        return result

    def chat(
        self,
        messages: list[dict[str, Any]],
        model: str | None = None,
        raise_on_error: bool = False,
    ) -> str:
        """Generate a raw response from a caller-managed message sequence.

        Args:
            messages: Complete ordered chat payload, including any system
                instructions or prior turns the caller wants to supply.
            model: Optional model override.
            raise_on_error: Propagate backend request/processing errors when
                true.

        Returns:
            Raw completion text, or a timeout phrase on handled failures.

        Raises:
            Exception: A backend request or response-processing error when
                ``raise_on_error`` is true.

        Notes:
            This compatibility entry point performs no sanitization, speaker
            labeling, RAG injection, or conversation-history updates.
        """
        return self._call_npu(messages, model=model, raise_on_error=raise_on_error)

    # ------------------------------------------------------------------
    # Stateful dialogue API
    # ------------------------------------------------------------------
    def get_response_with_tts_sync(self, text: str) -> str:
        """Generate a first-sentence response while maintaining dialogue history.

        Adds the user turn, trims older history, augments a request-local copy
        with RAG context, and stores the assistant's cleaned first sentence.

        Args:
            text: User text. A falsey value returns an acknowledgment of missing
                input without modifying history.

        Returns:
            The assistant's first cleaned sentence, ``"I didn't understand
            that."`` for missing input, or ``"Connection issue."`` after an
            unhandled processing error.

        Notes:
            Despite its legacy name, this method does not directly synthesize
            or play speech. It returns text for the caller's TTS workflow.
            Exceptions are logged and suppressed, but history updates made
            before an error are not rolled back.
        """
        if not text:
            return "I didn't understand that."

        try:
            speaker_name = None
            if hasattr(self, "character") and self.character:
                speaker_name = getattr(self.character, "current_speaker", None)

            tagged_text = f"{speaker_name}: {text}" if speaker_name else text

            self.conversation_history.append({"role": "user", "content": tagged_text})

            # Retain recent messages and separately preserve the leading system
            # instruction. The assistant reply is appended after this trimming.
            if len(self.conversation_history) > (self.max_history * 2):
                if self.conversation_history[0].get("role") == "system":
                    self.conversation_history = (
                        [self.conversation_history[0]]
                        + self.conversation_history[-(self.max_history * 2):]
                    )
                else:
                    self.conversation_history = self.conversation_history[
                        -(self.max_history * 2):
                    ]

            print(self.conversation_history)

            # A shallow list copy is sufficient because the augmented system
            # dictionary is replaced, not edited in place. Persistent history
            # therefore does not accumulate retrieved context across requests.
            api_messages = list(self.conversation_history)
            rag_content = self.retrieve_rag_context(text)
            if rag_content:
                if api_messages and api_messages[0].get("role") == "system":
                    api_messages[0] = {
                        "role": "system",
                        "content": (
                            api_messages[0]["content"]
                            + f"\n\nContext information:\n{rag_content}"
                        ),
                    }
                else:
                    api_messages.insert(
                        0,
                        {
                            "role": "system",
                            "content": f"Context information:\n{rag_content}",
                        },
                    )

            raw = self._call_npu(api_messages)
            result = _first_sentence(raw)

            self.conversation_history.append({"role": "assistant", "content": result})

            print(f"[Gigi] Gigi: {result}")
            print(f"[History] History: {len(self.conversation_history)} messages")
            return result

        except Exception as e:
            print(f"[Error] LLM error: {e}")
            return "Connection issue."

    # ------------------------------------------------------------------
    # Caller-started background requests
    # ------------------------------------------------------------------
    def get_response_threaded(
        self,
        system_prompt: str,
        user_prompt: str,
        on_success: Callable[[str], Any],
    ) -> threading.Thread:
        """Create an unstarted daemon thread for a stateless request.

        Args:
            system_prompt: System instruction passed to ``get_response``.
            user_prompt: User text passed to ``get_response``.
            on_success: Callback receiving the returned response on the worker
                thread. Backend fallback phrases also reach this callback.

        Returns:
            An unstarted daemon thread. The caller must invoke ``start()`` to
            execute the request and may use ``join()`` to wait for completion.

        Notes:
            Request and callback exceptions are logged inside the worker.
            The callback is not dispatched onto a UI or robot event-loop thread;
            callers must arrange any required thread-safe handoff.

        Example:
            With a running backend::

                worker = conversation.get_response_threaded(
                    "You are Gigi.", "Hello!", on_success=print
                )
                worker.start()
                worker.join()
        """
        def worker() -> None:
            """Execute the request and deliver its result on the worker thread.

            Returns:
                None.

            Notes:
                Uses the enclosing request arguments and logs exceptions from
                either response generation or the success callback.
            """
            try:
                result = self.get_response(system_prompt, user_prompt)
                on_success(result)
            except Exception as e:
                print(f"Threaded LLM Error: {e}")

        return threading.Thread(target=worker, daemon=True)


# ------------------------------------------------------------------
# Manual backend smoke test
# ------------------------------------------------------------------
if __name__ == "__main__":
    # Requires the backend selected by IS_ROBOT to be running locally.
    conv = Conversation()
    resp = conv.get_response(system_prompt="You are Gigi.", user_prompt="Hello, how are you?")
    print(resp)
