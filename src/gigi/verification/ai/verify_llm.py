#!/usr/bin/env python3
"""Verify that the robot's Ollama chat endpoint can serve an LLM request.

This standalone diagnostic checks the HTTP service used for language-model
interactions without requiring the rest of the robot framework or any robot
hardware. It requires Python 3.10+, the ``requests`` package, a running Ollama
server, and a model available to that server. Model execution and any CPU/GPU
selection remain the responsibility of Ollama.

The script sends a non-streaming POST request to Ollama's ``/api/chat`` endpoint.
The JSON payload contains a model identifier, a ``messages`` list with system
and user roles, and ``stream: false``. The system message requests name
extraction; the user message supplies the text to process. A successful response
must contain a string at ``message.content``.

The check verifies endpoint availability and response structure, not the
semantic accuracy of the model's answer. Transport, HTTP, JSON decoding, and
response-format failures are reported and produce a false result. A finite
timeout prevents an unavailable service from blocking the diagnostic forever.

Examples:
    Run with the original localhost endpoint and model::

        python verify_llm.py

    Select a different endpoint and model::

        python verify_llm.py --url http://localhost:11434/api/chat --model qwen2.5:0.5b

    Call the diagnostic from Python::

        success = test_ollama(
            "http://localhost:11434/api/chat",
            "qwen2.5:0.5b",
            "Hi, my name is David",
        )
"""

import argparse
import json

import requests


# --- Default Endpoint and REST Payload ---

# Keep the original defaults available at module scope for existing consumers.
url: str = "http://localhost:11434/api/chat"
payload: dict[str, object] = {
    "model": "hf.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF:Q4_K_M",
    "messages": [
        {
            "role": "system",
            "content": "Extract only name form text",
        },
        {
            "role": "user",
            "content": "Hi, my name is David",
        },
    ],
    "stream": False,
}

DEFAULT_PROMPT: str = "Hi, my name is David"

# Separate connect/read limits allow model startup time while bounding waits.
# The read timeout limits socket inactivity, not the total request duration.
REQUEST_TIMEOUT: tuple[float, float] = (10.0, 120.0)


# --- Reusable Endpoint Verification ---

def test_ollama(url: str, model: str, prompt: str) -> bool:
    """Send a name-extraction request and validate the Ollama chat response.

    A fresh payload is constructed for each call. The system role supplies the
    extraction instruction, and the user role carries ``prompt``. Disabling
    streaming requests one JSON response rather than newline-delimited chunks.

    Args:
        url: Full Ollama chat endpoint URL, including ``/api/chat``.
        model: Model identifier recognized by the Ollama server.
        prompt: User text from which the model should extract a name.

    Returns:
        True if the HTTP request succeeds and ``message.content`` is a string;
        False if inputs are invalid or the request or response validation fails.
        An empty string is accepted as a structurally valid model response.

    Raises:
        No expected input, HTTP, transport, or parsing errors are propagated.
        ``requests.HTTPError`` from unsuccessful HTTP status codes and other
        ``requests.RequestException`` failures are caught and printed.

    Examples:
        >>> success = test_ollama(
        ...     "http://localhost:11434/api/chat",
        ...     "qwen2.5:0.5b",
        ...     "Hi, my name is David",
        ... )  # Requires a running Ollama server.
    """
    print("Testing Ollama server...")
    print(f"URL: {url}")
    print(f"Model: {model}\n")

    try:
        if not isinstance(url, str) or not url.strip():
            raise ValueError("URL must be a non-empty string.")
        if not isinstance(model, str) or not model.strip():
            raise ValueError("Model must be a non-empty string.")
        if not isinstance(prompt, str):
            raise TypeError("Prompt must be a string.")

        request_payload: dict[str, object] = {
            "model": model,
            "messages": [
                {"role": "system", "content": "Extract only name form text"},
                {"role": "user", "content": prompt},
            ],
            "stream": False,
        }

        # requests serializes the payload and sets the JSON content type.
        with requests.post(
            url,
            json=request_payload,
            timeout=REQUEST_TIMEOUT,
        ) as response:
            # Reject HTTP errors before trying to parse their response bodies.
            response.raise_for_status()
            result = response.json()

        # Validate each level before indexing; a valid JSON value need not be
        # an object, and an error response may omit the expected message.
        if not isinstance(result, dict):
            raise ValueError("Expected a JSON object from the Ollama server.")

        message = result.get("message")
        if not isinstance(message, dict):
            raise ValueError("Response is missing a valid 'message' object.")

        content = message.get("content")
        if not isinstance(content, str):
            raise ValueError("Response 'message.content' must be a string.")

        print("Response:")
        print(content)
        print("\n✓ Ollama server is working!")
        return True

    except requests.HTTPError as e:
        print(f"✗ Error: {e}")
    except requests.RequestException as e:
        # Includes connection failures, timeouts, and requests' JSON errors.
        print(f"✗ Error: {e}")
    except json.JSONDecodeError as e:
        # Also support decoders that raise the standard-library exception.
        print(f"✗ Error: {e}")
    except (ValueError, TypeError) as e:
        print(f"✗ Error: {e}")

    return False


# --- Command-Line Entry Point ---

def main() -> int:
    """Parse command-line options and run the endpoint verification.

    Args:
        None. Options are read from the process command line.

    Returns:
        Process exit status: 0 for a successful check, or 1 for a failed check.

    Raises:
        SystemExit: Raised by argparse for ``--help`` or invalid CLI arguments.

    Examples:
        Run ``python verify_llm.py --model qwen2.5:0.5b`` to override the model.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--url",
        default=url,
        help="Ollama chat endpoint URL (default: %(default)s).",
    )
    parser.add_argument(
        "--model",
        default=payload["model"],
        help="Ollama model identifier (default: %(default)s).",
    )
    parser.add_argument(
        "--prompt",
        default=DEFAULT_PROMPT,
        help="User text for the name-extraction check (default: %(default)s).",
    )
    args = parser.parse_args()
    return 0 if test_ollama(args.url, args.model, args.prompt) else 1


if __name__ == "__main__":
    raise SystemExit(main())
