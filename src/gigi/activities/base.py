"""
Define the shared lifecycle interface for Gigi activities.

Activities are interactive applications or educational games that coordinate
robot services. ``BaseActivity`` provides a context manager and a convenience
``run()`` method so that activity-specific shutdown and hardware cleanup are
attempted after normal completion or an exception.

The lifecycle is intentionally small: entering the context marks the activity
as running, ``start()`` performs activity-specific work, and exiting calls
``stop()`` before cleaning up shared hardware. ``run()`` does not provide an
event loop or wait for background work; subclasses must manage that behavior.

This module depends only on the Python standard library. The optional robot
object is duck-typed: its movement service may expose ``release()`` to release
servo hold current, and its vision service may expose ``stop_vision()`` to stop
OpenCV capture and associated threads. Hardware drivers and OpenCV are owned
by those services, not imported or managed directly here.

Cleanup is best-effort and independently attempts both services, including
when activity startup or shutdown fails (BUG-261009-09). Hardware cleanup
errors are logged rather than propagated so that one failing service does not
prevent cleanup of the other.
"""

from abc import ABC, abstractmethod
from typing import Any, Optional
from types import TracebackType
import logging

logger = logging.getLogger("gigi.activities")


# --- Activity lifecycle interface ---


class BaseActivity(ABC):
    """Abstract lifecycle contract for interactive Gigi activities.

    Subclasses must implement ``start()`` and ``stop()``. Their base
    implementations update ``is_running`` and can be invoked through
    ``super()``. A subclass that does not call them is responsible for keeping
    that state consistent.

    Args:
        name: Human-readable activity name.
        robot: Optional robot exposing movement and vision services. Missing
            services or cleanup methods are accepted.

    Attributes:
        name (str): Human-readable activity name.
        robot (Any): Robot services object, or ``None`` for hardware-free use.
        is_running (bool): Lifecycle flag set on context entry and cleared by
            the base ``stop()`` implementation.

    Examples:
        A minimal synchronous activity can delegate state changes to the base
        implementations::

            class GreetingActivity(BaseActivity):
                def start(self) -> None:
                    super().start()
                    print("Hello from Gigi!")

                def stop(self) -> None:
                    super().stop()

            activity = GreetingActivity("Greeting")
            activity.run()

        For explicit lifecycle control, use the context manager::

            with GreetingActivity("Greeting") as activity:
                activity.start()
    """

    # --- Initialization ---

    def __init__(self, name: str, robot: Any = None):
        """Store activity metadata without starting work or accessing hardware.

        Args:
            name: Human-readable activity name.
            robot: Optional robot services object.

        Returns:
            None.
        """
        self.name = name
        self.robot = robot
        self.is_running = False

    # --- Context manager protocol ---

    def __enter__(self) -> "BaseActivity":
        """Mark the activity as running and return it to the context body.

        This method does not call ``start()``; callers using ``with`` directly
        must start the activity themselves.

        Returns:
            This activity instance.
        """
        self.is_running = True
        return self

    def __exit__(
        self,
        exc_type: Optional[type[BaseException]],
        exc_value: Optional[BaseException],
        traceback: Optional[TracebackType],
    ) -> None:
        """Attempt activity shutdown and hardware cleanup on context exit.

        Hardware cleanup runs even if ``stop()`` raises. Returning ``None``
        leaves exceptions from the context body unsuppressed. As with ordinary
        context managers, an exception from ``stop()`` can supersede an
        exception already being handled.

        Args:
            exc_type: Type of the context-body exception, or ``None``.
            exc_value: Context-body exception instance, or ``None``.
            traceback: Context-body exception traceback, or ``None``.

        Returns:
            None; context-body exceptions are not suppressed.

        Raises:
            Exception: If the subclass's ``stop()`` implementation raises.
        """
        try:
            self.stop()
        finally:
            # Always attempt hardware shutdown, even after failed startup or
            # activity-specific shutdown.
            self.cleanup_hardware()

    # --- Subclass lifecycle hooks ---

    @abstractmethod
    def start(self) -> None:
        """Initialize assets and begin activity-specific work.

        Subclasses may display introductory screens, start workers, or run a
        synchronous interaction loop here. The base implementation only marks
        the activity as running.

        Returns:
            None.

        Raises:
            Exception: Subclass implementations may propagate initialization
                or execution failures. When invoked through ``run()``, context
                exit still attempts shutdown and hardware cleanup.
        """
        self.is_running = True

    @abstractmethod
    def stop(self) -> None:
        """Stop activity-specific work and return the robot to idle.

        Subclasses should stop their background threads, audio, and movement
        as appropriate. The base implementation only clears ``is_running``;
        shared hardware cleanup is performed separately on context exit.

        Returns:
            None.

        Raises:
            Exception: Subclass implementations may propagate shutdown
                failures. Context exit still attempts hardware cleanup.
        """
        self.is_running = False

    # --- Shared hardware cleanup ---

    def cleanup_hardware(self) -> None:
        """Attempt to release servo hold current and stop vision capture.

        If available, call ``robot.movement.release()`` and then
        ``robot.vision.stop_vision()``. These service methods own the actual
        servo release and OpenCV capture/thread shutdown. This method does not
        directly control hardware or join threads.

        A missing robot, service, or callable cleanup method is harmless.
        Service lookup and invocation failures derived from ``Exception`` are
        logged independently, allowing vision cleanup after a movement
        failure.

        Returns:
            None.

        Examples:
            Hardware cleanup can also be requested explicitly::

                activity.cleanup_hardware()
        """
        if self.robot is None:
            return

        # Keep service cleanup independent: a failed servo release must not
        # leave vision capture running merely because it was attempted first.
        try:
            movement = getattr(self.robot, "movement", None)
            release = getattr(movement, "release", None)
            if callable(release):
                release()
        except Exception:
            logger.exception("Failed to release robot movement")

        try:
            vision = getattr(self.robot, "vision", None)
            stop_vision = getattr(vision, "stop_vision", None)
            if callable(stop_vision):
                stop_vision()
        except Exception:
            logger.exception("Failed to stop robot vision")

    # --- Convenience execution ---

    def run(self) -> None:
        """Execute ``start()`` inside the managed activity lifecycle.

        Enter the context, call ``start()``, and then attempt ``stop()`` and
        hardware cleanup when ``start()`` returns or raises. This method does
        not wait for workers started asynchronously by a subclass.

        Returns:
            None.

        Raises:
            Exception: If ``start()`` or ``stop()`` raises. Hardware cleanup
                is attempted before the exception leaves the context.

        Examples:
            Run a concrete activity with automatic exit cleanup::

                activity.run()
        """
        with self:
            self.start()
