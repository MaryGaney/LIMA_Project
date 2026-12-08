"""
Activities for the robot: the LIMA mentor check-in, alive (idle) mode, and shared helpers.
"""

from gigi.activities.base import BaseActivity
from gigi.activities.common.tracker import BackgroundFaceTracker
from gigi.activities.common.utils import extract_name

__all__ = [
    "BaseActivity",
    "BackgroundFaceTracker",
    "extract_name",
]
