"""
Synchronous LLM clients for Gigi's robot interaction engine.

The interaction engine supplies a system prompt describing the assistant's
behavior and a user prompt containing the current request. These clients adapt
that shared interface to either a local Ollama server or the hosted OpenAI chat
completions API, returning generated text without interpreting it or triggering
robot actions.

Providers:
    BaseLLMClient: Interface implemented by concrete providers.
    OllamaLLMClient: HTTP client for local Ollama models. The default endpoint is
        ``http://localhost:11434`` and the default model is ``qwen2.5:0.5b``.
    OpenAILLMClient: Wrapper around the optional OpenAI Python SDK.
    LLMClient: Backward-compatible alias for OllamaLLMClient, not a separate
        factory implementation.

Dependencies and configuration:
    ``requests`` is required for Ollama HTTP requests. Ollama must be running
    separately with the selected model available. Its hardware acceleration and
    model execution are managed by the server, not by this module. Configure the
    endpoint and model with ``OLLAMA_BASE_URL`` and ``OLLAMA_MODEL``, or pass them
    directly to the constructor.

    The ``openai`` package is required only when configuring OpenAILLMClient with
    an API key. Hosted requests require network access and a valid key, supplied
    explicitly or through ``OPENAI_API_KEY``.

Design:
    Both providers use synchronous, non-streaming calls and a temperature of
    0.7. Provider-call failures are logged and return ``None`` so callers can
    implement their own recovery policy. JSON mode requests JSON-formatted model
    output, but this module neither parses nor validates the returned text.
    There is no direct interaction with robot sensors or actuators.

Example:
    >>> client = LLMClient(model="qwen2.5:0.5b")
    >>> # Requires a running Ollama server with this model installed.
    >>> reply = client.get_completion(
    ...     "You are a helpful robot assistant.", "Say hello."
    ... )
"""

import os
import logging
from typing import Optional, Dict, Any, List

import requests

logger = logging.getLogger(__name__)


# --- Shared Provider Interface ---


class BaseLLMClient:
    """Define the synchronous completion interface for interaction providers.

    Subclasses implement ``get_completion`` using their provider's protocol.
    Successful calls return generated text; concrete implementations in this
    module log provider-call failures and return ``None``.
    """

    def get_completion(self, system_prompt: str, user_prompt: str, json_mode: bool = False) -> Optional[str]:
        """Generate a response to a system prompt and a user prompt.

        Args:
            system_prompt: Instructions establishing the assistant's behavior.
            user_prompt: User request to answer.
            json_mode: Whether to request JSON-formatted output. This does not
                imply parsing or schema validation.

        Returns:
            Generated text, or ``None`` on a provider-call failure in a concrete
            implementation. This base implementation does not return.

        Raises:
            NotImplementedError: Always; subclasses must implement this method.
        """
        raise NotImplementedError


# --- Local Ollama Provider ---


class OllamaLLMClient(BaseLLMClient):
    """Access local Ollama models through the non-streaming chat HTTP API.

    The server handles model loading and inference on its configured hardware.
    Each completion sends system and user messages to ``/api/chat``. JSON mode
    adds Ollama's ``format="json"`` option to the request.

    Attributes:
        base_url: Ollama server endpoint, including scheme and optional port.
        model: Ollama model identifier, such as ``qwen2.5:0.5b``.
    """

    def __init__(self, base_url: Optional[str] = None, model: Optional[str] = None) -> None:
        """Configure the endpoint and model without contacting the server.

        Args:
            base_url: Server endpoint. A missing or empty value falls back to
                ``OLLAMA_BASE_URL``, defaulting to ``http://localhost:11434``
                when the environment variable is absent.
            model: Model identifier. A missing or empty value falls back to
                ``OLLAMA_MODEL``, defaulting to ``qwen2.5:0.5b`` when the
                environment variable is absent.
        """
        self.base_url: str = base_url or os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
        self.model: str = model or os.getenv("OLLAMA_MODEL", "qwen2.5:0.5b")

    def get_completion(self, system_prompt: str, user_prompt: str, json_mode: bool = False) -> Optional[str]:
        """Request a complete response from Ollama.

        Args:
            system_prompt: Instructions sent as the system message.
            user_prompt: Request sent as the user message.
            json_mode: Request JSON-formatted output using Ollama's ``format``
                option. The returned content remains an unparsed string.

        Returns:
            Content of the response's assistant message, or ``None`` if the
            request, HTTP status check, JSON decoding, or content extraction
            fails. Failures are logged.

        Notes:
            The HTTP request uses a 60-second timeout. Streaming is disabled so
            the interaction engine receives one complete response per call.
        """
        messages: List[Dict[str, str]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        payload: Dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "options": {"temperature": 0.7},
        }
        if json_mode:
            # Ollama's JSON option controls output formatting, not validation.
            payload["format"] = "json"

        try:
            response = requests.post(f"{self.base_url}/api/chat", json=payload, timeout=60)
            response.raise_for_status()
            return response.json()["message"]["content"]
        except Exception as e:
            # Keep transport and response-processing failures behind the shared
            # Optional[str] interface so the caller can choose a fallback.
            logger.error(f"Error calling Ollama at {self.base_url}: {e}")
            return None


# --- Hosted OpenAI Provider ---


class OpenAILLMClient(BaseLLMClient):
    """Access OpenAI chat completions through the optional OpenAI SDK.

    SDK initialization is attempted only when an API key is available. Missing
    credentials or a missing SDK leave the client unconfigured; completion
    requests then log an error and return ``None``.

    Attributes:
        api_key: Explicit API key or the value of ``OPENAI_API_KEY``.
        model: OpenAI model identifier.
        client: Initialized SDK client, or ``None`` when not configured.
    """

    def __init__(self, api_key: Optional[str] = None, model: str = "gpt-4o-mini") -> None:
        """Configure credentials and initialize the optional SDK client.

        Args:
            api_key: API key. A missing or empty value falls back to
                ``OPENAI_API_KEY``.
            model: OpenAI chat model identifier.

        Raises:
            Exception: Non-import errors from SDK initialization propagate.
                An unavailable SDK is instead logged as a warning.
        """
        self.api_key: Optional[str] = api_key or os.getenv("OPENAI_API_KEY")
        self.model: str = model
        self.client: Optional[Any] = None

        if self.api_key:
            try:
                # Lazy import keeps Ollama usable without the OpenAI SDK.
                from openai import OpenAI

                self.client = OpenAI(api_key=self.api_key)
            except ImportError:
                logger.warning("openai package not installed.")

    def get_completion(self, system_prompt: str, user_prompt: str, json_mode: bool = False) -> Optional[str]:
        """Request a complete response from OpenAI.

        Args:
            system_prompt: Instructions sent as the system message.
            user_prompt: Request sent as the user message.
            json_mode: Request JSON-object output via ``response_format``.
                Prompts must satisfy the selected model's JSON-mode
                requirements; returned content is not parsed or validated.

        Returns:
            The first completion choice's message content, which may be
            ``None``. Also returns ``None`` when the client is unconfigured or
            an API call or response extraction fails. Failures are logged.

        Notes:
            Request timeouts and retries follow the SDK's defaults; this
            wrapper does not override them.
        """
        if not self.client:
            logger.error("OpenAI client not configured or missing API key.")
            return None

        messages: List[Dict[str, str]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        try:
            response = self.client.chat.completions.create(
                model=self.model,
                messages=messages,
                response_format={"type": "json_object"} if json_mode else None,
                temperature=0.7,
            )
            return response.choices[0].message.content
        except Exception as e:
            logger.error(f"Error calling OpenAI API: {e}")
            return None


# --- Backward-Compatible Default Provider ---

# Existing callers can construct LLMClient(...) with the Ollama signature.
# This remains a class alias rather than a provider-selecting factory.
LLMClient = OllamaLLMClient
