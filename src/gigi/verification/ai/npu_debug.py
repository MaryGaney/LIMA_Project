"""Manually inspect responses from Gigi's RKLLM inference server.

This diagnostic script sends a fixed educational conversation to the
``/rkllm_chat`` HTTP endpoint and prints both the raw model output and a
role-marker-cleaned version. It helps investigate response formatting outside
the robot's main conversation loop; it does not advance lesson state or control
robot hardware.

In the RK3588 deployment, the separately running RKLLM server hosts the language
model and performs inference using the Rockchip NPU. This script is only an HTTP
client: it requires the third-party ``requests`` package and a reachable server,
but does not directly import RKLLM libraries or access the NPU. The default URL
assumes the server is running locally on port 8080.

The POST body uses a chat-style JSON schema:

    {
        "model": "qwen",
        "messages": [
            {"role": "system", "content": "..."},
            {"role": "user", "content": "..."}
        ],
        "stream": false
    }

Non-streaming mode allows the client to parse one JSON response. The expected
response contains a nonempty ``choices`` array whose first item has
``message.content``. Responses without choices are printed as formatted JSON
for inspection; request failures and unexpected response structures are caught
and reported to the console.

Elapsed request time is measured with ``time.time()`` immediately before and
after ``requests.post``. This is wall-clock request latency, including transport
and server processing, not isolated NPU inference time. It excludes subsequent
JSON parsing and text cleaning and can be affected by system clock adjustments.

The local ``clean_response`` helper simulates role stripping from
``conversation.py``: it removes one leading speaker label and cuts off text at a
newline followed by another recognized speaker label. It deliberately does not
enforce the prompt's sentence limit or remove non-verbal action markers.

Run this diagnostic with the RKLLM server already available::

    python npu_debug.py
"""

import requests
import json
import time
import re

# --- Server Configuration and Diagnostic Conversation ---

# Match the endpoint used by conversation.py; inference is handled by the server.
url: str = "http://localhost:8080/rkllm_chat"

# The system prompt defines the current lesson step and spoken-output constraints.
system_content: str = """You are Gigi, a friendly educational robot talking to a child.
CURRENT STEP: {
  "closing_condition": "After the student shares at least two basic needs.",
  "goal": "Encourage the student to brainstorm what humans need to survive anywhere, especially on another planet.",
  "step_type": "open",
  "suggested_topics": [
    "Food and water",
    "Air",
    "Shelter",
    "Clothing",
    "Fun activities"
  ]
}

YOUR ROLE:
1. Analyze the student's input in the context of the current step.
2. If the "closing_condition" is met, output exactly: [NEXT_STEP]
3. Otherwise, keep the conversation flowing naturally towards the goal.

MANDATORY OUTPUT RULES:
- Reply with ONLY ONE or TWO short spoken sentences.
- DO NOT use lists, bullet points, or numbering.
- DO NOT give multiple points or long explanations.
- Speak naturally like you are talking out loud.
- Include non-verbal actions in square brackets (e.g., [nod], [wave hands]).
- Stop immediately after the first or second sentence.
"""

# A fixed interaction history makes repeated manual diagnostics reproducible.
user_content: str = """Recent Interaction History:
robot: Hello, explorers! Today, we’re going to imagine what it would be like to live on Mars. Our mission is to design the perfect habitat for humans to survive and thrive on the Red Planet. Are you ready? [smile] Please tell me some basic needs to survive on Mars!
student: We would need water.

Generate Robot Response:"""

# Disable streaming so the diagnostic can inspect a complete JSON response.
payload: dict[str, object] = {
    "model": "qwen",
    "messages": [
        {"role": "system", "content": system_content},
        {"role": "user", "content": user_content},
    ],
    "stream": False,
}

# --- Manual Inference Diagnostic ---


def test_npu() -> None:
    """Send the configured conversation and print latency and response details.

    Uses the module-level ``url`` and ``payload`` without modifying them. The
    request uses a 120-second timeout. A successful response is parsed as JSON,
    and the first choice's message content is printed before and after the local
    role-stripping helper is applied. Missing or empty choices cause the entire
    decoded response to be printed instead.

    Args:
        None.

    Returns:
        None. Diagnostic information is written to standard output.

    Raises:
        Request, HTTP status, JSON decoding, and response-processing exceptions
        derived from ``Exception`` are caught and printed rather than propagated.

    Examples:
        With the RKLLM server running, invoke the diagnostic directly::

            test_npu()
    """
    print("--- NPU DEBUG TEST ---")
    print(f"URL: {url}")
    # Retain the historical diagnostic label; payload is the actual request body.
    print(f"Student Input: \"We wouldn't... need water. Doctor. wouldn't need water.\"")
    print("-" * 30)

    try:
        # Measure wall-clock latency for the HTTP request, excluding JSON parsing.
        start_time = time.time()
        response = requests.post(url, json=payload, timeout=120)
        duration = time.time() - start_time

        # Reject unsuccessful HTTP statuses before interpreting the response body.
        response.raise_for_status()
        result = response.json()

        print(f"Time taken: {duration:.2f}s")

        if "choices" in result and result["choices"]:
            # The server's chat schema nests generated text in message.content.
            # Unexpected structures are reported by the diagnostic's exception handler.
            content = result["choices"][0]["message"]["content"]
            print("\nLLM Output (Raw):")
            print(content)

            def clean_response(text: str) -> str:
                """Remove speaker labels and truncate a generated extra turn.

                Matching is case-insensitive. One leading ``robot:``,
                ``assistant:``, ``student:``, or ``gigi:`` label is removed.
                The remaining text is truncated at the first newline followed
                by a recognized label, also including ``user:``. Labels within
                a sentence are preserved, as are square-bracket action markers.

                Args:
                    text: Raw string content from the model's first choice.

                Returns:
                    Stripped text preceding any detected subsequent turn.
                    Empty or whitespace-only input returns an empty string.

                Raises:
                    AttributeError: If the input does not support ``strip``.
                    TypeError: If the stripped input is not a string accepted
                        by the regular-expression operations.

                Examples:
                    >>> clean_response("Robot: Hello! [nod]")
                    'Hello! [nod]'
                    >>> clean_response("Hello!\\nstudent: Water.")
                    'Hello!'
                """
                # Anchor removal to the start so labels in ordinary prose remain.
                text = re.sub(
                    r"^(robot:|assistant:|student:|gigi:)\s*",
                    "",
                    text.strip(),
                    flags=re.IGNORECASE,
                )
                # Element zero is the text before the first extra speaker turn;
                # any captured role labels in later split elements are discarded.
                text = re.split(
                    r"\n\s*(student:|robot:|user:|assistant:|gigi:)",
                    text,
                    flags=re.IGNORECASE,
                )[0]
                return text.strip()

            cleaned = clean_response(content)
            print("\nLLM Output (Cleaned):")
            print(cleaned)
        else:
            print("\nNo choices returned in response.")
            print(json.dumps(result, indent=2))

    except Exception as e:
        # Keep failures visible without crashing this manual debugging script.
        print(f"\nError calling NPU server: {e}")


# --- Script Entry Point ---

if __name__ == "__main__":
    test_npu()
