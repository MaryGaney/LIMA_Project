"""
Background face tracking shared by robot activities and educational games.

This module provides a small lifecycle wrapper around ``robot.follow_face`` so
an activity can keep responding to users while the robot tracks a face on a
separate thread. The robot supplies the vision system and any hardware control
used by face following; this module depends only on Python's standard library
and does not initialize cameras, motors, or vision models itself.

The robot interface must expose a ``vision`` attribute and a
``follow_face(stop_event=...)`` method. Face following must periodically check
the supplied :class:`threading.Event` and return when it is set. Shutdown is
cooperative: Python threads cannot be forcibly terminated, so stopping the
tracker requests cancellation and waits for at most 1.5 seconds.

A daemon thread prevents face tracking alone from keeping the process alive.
Activities should nevertheless call ``stop()`` during cleanup to request an
orderly shutdown. Lifecycle calls are intended to be made serially, with one
``start()`` per tracking session; this wrapper does not guard against repeated
starts or concurrent lifecycle calls.
"""

# --- Standard-library dependencies ---

import threading
import logging
from typing import Any

# --- Module logging ---

logger = logging.getLogger("gigi.activities.tracker")


# --- Background tracking lifecycle ---

class BackgroundFaceTracker:
    """Manage background face following for an activity.

    The tracker delegates all face detection and robot motion to
    ``robot.follow_face``. A shared event communicates cancellation to that
    worker without blocking the activity's main execution path.

    Args:
        robot: Robot exposing ``vision`` and
            ``follow_face(stop_event=...)``. A falsy robot value is accepted;
            ``start()`` logs an informational message and does nothing.

    Attributes:
        robot (Any): Robot used for vision and face following.
        stop_event (threading.Event): Cooperative cancellation signal passed
            to the face-following worker.
        thread (threading.Thread | None): Most recently started worker, or
            ``None`` before startup and after ``stop()``. An earlier worker
            may still be running if shutdown exceeded the join timeout.

    Examples:
        Run face following while an activity executes::

            tracker = BackgroundFaceTracker(robot)
            tracker.start()
            try:
                run_activity(robot)
            finally:
                tracker.stop()
    """

    # --- Initialization ---

    def __init__(self, robot: Any) -> None:
        """Initialize tracking state without starting a worker.

        Args:
            robot: Robot providing the vision and face-following interface.

        Returns:
            None.
        """
        self.robot: Any = robot
        self.stop_event: threading.Event = threading.Event()
        self.thread: threading.Thread | None = None

    # --- Public lifecycle API ---

    def start(self) -> None:
        """Start face following in a daemon thread when vision is enabled.

        A falsy robot or falsy ``robot.vision`` causes an informational log
        message and an immediate return without launching a worker. Otherwise,
        the cancellation event is cleared and passed to ``robot.follow_face``
        as the ``stop_event`` keyword argument.

        Call this method only once per session. Repeated calls create additional
        workers sharing the same event and replace the stored thread reference.
        After stopping, start another session only once the previous worker has
        exited, because clearing the event also clears its cancellation signal.

        Returns:
            None.

        Raises:
            AttributeError: If a truthy robot does not expose ``vision`` or,
                when vision is enabled, ``follow_face``.
            RuntimeError: If the runtime cannot start the worker thread.

        Notes:
            Exceptions raised inside ``robot.follow_face`` occur in the worker
            thread and are handled by Python's threading exception machinery;
            they are not propagated to the caller of this method.
        """
        if not self.robot or not self.robot.vision:
            logger.info("Vision is disabled or robot unavailable; cannot start face tracking.")
            return

        # Reuse the cancellation event for a new session. The worker must
        # inspect this event itself; setting it does not interrupt a thread.
        self.stop_event.clear()
        self.thread = threading.Thread(
            target=self.robot.follow_face,
            kwargs={"stop_event": self.stop_event},
            daemon=True,
        )
        self.thread.start()
        logger.info("Background face follow tracker started.")

    def stop(self) -> None:
        """Request cancellation and wait briefly for the tracked worker.

        If a thread reference exists, set the shared cancellation event and
        wait up to 1.5 seconds for that thread to exit. The reference is then
        cleared, even if the worker is still running. The event remains set so
        a slow worker can observe the cancellation request later.

        Calling this method when no thread is stored does nothing. Call it
        from the activity's controlling thread, not from the tracking worker.

        Returns:
            None.

        Raises:
            RuntimeError: If joining the current thread or a thread that has
                not been started.

        Notes:
            The shutdown log records completion of this bounded cleanup
            attempt; it does not guarantee that the worker has exited.
        """
        if self.thread:
            # Signal first, then allow cooperative face following a bounded
            # interval to finish without indefinitely blocking activity cleanup.
            self.stop_event.set()
            self.thread.join(timeout=1.5)
            self.thread = None
            logger.info("Background face follow tracker stopped.")
