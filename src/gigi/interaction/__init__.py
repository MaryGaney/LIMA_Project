"""
LLM clients and the behavior safety filter shared by the robot.

The children's lesson planner, pedagogical strategies, and interaction runners
were removed for LIMA (see CHANGELOG.md).
"""

from gigi.interaction.safety_filter import check_behavior
from gigi.interaction.llm.client import LLMClient

__all__ = [
    "check_behavior",
    "LLMClient",
]
