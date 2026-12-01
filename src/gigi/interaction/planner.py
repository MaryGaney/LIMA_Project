"""Synthesize educational robot activity plans from natural-language descriptions.

This module provides the planning layer for robot-facilitated group activities.
``ActivityPlanner`` combines an activity description with a ``StrategyCatalog``
and asks an ``LLMClient`` to produce a linear plan in JSON format. The catalog
supplies educational strategy context; the prompt defines the requested plan
structure and distinguishes fixed speech from interactive facilitation.

Plans contain activity metadata and a sequence of two kinds of steps:

* ``canned`` steps specify the exact words the robot should say.
* ``open`` steps specify an interactive goal, suggested discussion topics, and
  an explicit ``closing_condition`` that guides progression to the next step.

The planner generates descriptions of robot behavior rather than executing
them. It does not directly control speech, sensors, actuators, or activity
execution. LLM access and any associated network, authentication, or backend
requirements are delegated to the supplied client. Strategy serialization is
delegated to the supplied catalog; JSON decoding uses the standard library.

The output schema is communicated through the prompt rather than enforced
locally. For compatibility, responses are decoded without additional schema
validation. Empty responses and invalid JSON return ``None``; dependency errors
propagate to the caller.
"""

import json

from gigi.interaction.llm.client import LLMClient
from gigi.interaction.strategies import StrategyCatalog


# --- Activity Planning Engine ---


class ActivityPlanner:
    """Generate structured plans for educational group activities.

    The planner uses a strategy catalog as prompt context and an LLM client as
    the synthesis backend. It requests a complete, linear activity flow with
    fixed robot speech and interactive steps. Explicit closing conditions help
    downstream facilitation logic decide when an interactive step is complete.

    Args:
        llm_client (LLMClient): Client used to request JSON-mode completions.
        strategy_catalog (StrategyCatalog): Catalog of educational strategies
            serialized into the system prompt.

    Attributes:
        llm_client (LLMClient): The supplied completion client.
        strategy_catalog (StrategyCatalog): The supplied strategy catalog.

    Examples:
        With a configured client and catalog::

            planner = ActivityPlanner(llm_client, strategy_catalog)
            plan = planner.generate_plan(
                "A 20-minute teamwork activity for ten fourth-grade students."
            )
            if plan is not None:
                print(plan["activity_title"])
    """

    # --- Initialization ---

    def __init__(self, llm_client: LLMClient, strategy_catalog: StrategyCatalog):
        """Store the dependencies used for activity-plan generation.

        Initialization does not request a completion or serialize the catalog.
        Both dependencies are retained as supplied, allowing their configured
        behavior to govern subsequent planning requests.

        Args:
            llm_client (LLMClient): Client providing ``get_completion`` with
                support for the ``json_mode`` argument.
            strategy_catalog (StrategyCatalog): Catalog providing ``to_string``
                for inclusion in the planning prompt.

        Returns:
            None.
        """
        self.llm_client = llm_client
        self.strategy_catalog = strategy_catalog

    # --- Public Planning API ---

    def generate_plan(self, activity_description: str) -> dict:
        """Synthesize a linear activity plan from a free-form description.

        The system prompt includes the strategy catalog and requests activity
        metadata plus an ordered list of steps. Canned steps contain a
        ``robot_script``; open steps contain a ``goal``, ``suggested_topics``,
        and a ``closing_condition``. Closing conditions are requested as
        explicit progression criteria, such as a number of student responses
        or agreement on a group plan.

        The client is called with ``json_mode=True``. A nonempty response is
        decoded with ``json.loads``. Invalid JSON produces a diagnostic on
        standard output and returns ``None``; an empty response also returns
        ``None``.

        Args:
            activity_description (str): Natural-language description of the
                activity, optionally including audience, duration, group size,
                learning goals, or other constraints.

        Returns:
            dict: The decoded activity plan, normally containing
            ``activity_title``, ``target_audience``, ``approximate_duration``,
            ``number_of_students``, and ``steps``. Returns ``None`` for an empty
            response or invalid JSON. The existing ``dict`` annotation is
            retained for compatibility; no root-type or schema validation is
            performed, so other valid JSON values are returned unchanged.

        Raises:
            TypeError: If a nonempty client response has a type unsupported by
                ``json.loads``.
            UnicodeDecodeError: If a bytes-like response cannot be decoded by
                ``json.loads``. Errors from catalog serialization or the LLM
                client also propagate without interception.

        Examples:
            With an initialized planner::

                plan = planner.generate_plan(
                    "Help six students brainstorm ways to welcome a new classmate."
                )
                if plan is None:
                    print("No usable JSON response was received.")
        """
        # Include the current catalog on each request so its strategies inform
        # synthesis without duplicating strategy selection logic in the planner.
        catalog_str = self.strategy_catalog.to_string()

        # The schema is a generation instruction, not a local validator.
        # Closing conditions provide downstream execution with explicit
        # criteria for progressing beyond an interactive step.
        system_prompt = f"""You are an expert educational robot activity designer.
Your goal is to transform a brief activity description into a structured Activity Plan for a robot working with children.
The robot facilitates group activities to foster soft skills.

RELIES ON:
{catalog_str}

OUTPUT FORMAT:
You must return a strictly valid JSON object with the following structure:
{{
  "activity_title": "String",
  "target_audience": "String (Grade/Age)",
  "approximate_duration": "String",
  "number_of_students": "String (e.g., '10-15 students')",
  "steps": [
    {{
      "step_type": "canned",
      "robot_script": "Exact words the robot should say."
    }},
    {{
      "step_type": "open",
      "goal": "Description of the interactive goal",
      "suggested_topics": ["Topic 1", "Topic 2"],
      "closing_condition": "Explicit condition for when to move to the next step (e.g., 'After 2-3 students share' or 'When the group agrees on a plan')"
    }},
    ... more steps ...
  ]
}}

INSTRUCTIONS:
1. Break the activity into a linear sequence of steps.
2. Alternate between "canned" (fixed robot speech) and "open" (interactive) steps as needed.
3. "canned": Use for instructions, explanations, transitions, and specific content delivery.
4. "open": Use for discussions, brainstorming, Q&A, or feedback. The robot will dynamically facilitate these.
5. Ensure the flow is logical and covers the entire activity from start to finish.
6. "closing_condition" in open steps is CRITICAL. It defines when the robot should decide to move on.
Ensure the tone is friendly, encouraging, and age-appropriate.
"""

        user_prompt = f"Activity Description: {activity_description}"

        response_text = self.llm_client.get_completion(
            system_prompt, user_prompt, json_mode=True
        )

        # Decode JSON without evaluating generated content or imposing new
        # schema restrictions. Catch only malformed JSON; dependency and type
        # errors remain visible to callers.
        if response_text:
            try:
                plan = json.loads(response_text)
                return plan
            except json.JSONDecodeError:
                print("Error: LLM returned invalid JSON.")
                return None
        return None
