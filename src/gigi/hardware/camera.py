"""
OpenCV-based camera discovery and initialization for the Gigi robot.

This module provides the hardware boundary used by vision components to locate
local video devices and obtain an initialized ``cv2.VideoCapture``. Device indices
are passed directly to OpenCV, which selects a platform-specific capture backend.
A camera is considered available when its capture handle reports ``isOpened()``;
probing does not read frames or guarantee that subsequent frame reads succeed.

Camera access requires OpenCV, a supported operating-system video backend, and
permission to access the device. Drivers, device availability, and exclusive use
by another application can affect discovery. Requested resolutions are best-effort:
the backend or camera may reject them or select a different supported mode.

Discovery releases every temporary capture handle. Initialization releases
unsuccessful handles and transfers ownership of a successful handle to the caller,
which must eventually call ``release()``. This module does not synchronize capture
access; callers sharing a handle between threads must coordinate reads and cleanup.

NumPy remains an existing dependency of this module; OpenCV exposes captured
frames as NumPy arrays.

On Linux, V4L2 is requested first, with a fallback to the default backend if it
cannot open the device. Automatic initialization scans indices 0 through 11 on
Linux and requires a successful, non-empty frame read before returning a handle.
"""

import logging
import sys
from typing import Optional, List

import cv2
import numpy as np


# --- Module Logging ---

logger = logging.getLogger(__name__)


def _create_capture(port: int) -> cv2.VideoCapture:
    """Construct a capture, preferring V4L2 on Linux."""
    if sys.platform.startswith("linux"):
        cap = None
        keep_capture = False
        try:
            try:
                cap = cv2.VideoCapture(port, cv2.CAP_V4L2)
                if cap.isOpened():
                    keep_capture = True
                    return cap
            except cv2.error:
                # A failed V4L2 attempt may still work with the default backend.
                pass
        finally:
            if cap is not None and not keep_capture:
                cap.release()

    return cv2.VideoCapture(port)


# --- Camera Discovery ---

def find_camera_ports(max_ports: int = 6) -> List[int]:
    """Probe OpenCV device indices and return those that can be opened.

    Each index in ``range(max_ports)`` is tested once, in ascending order.
    Every successfully constructed capture handle is released, whether or not
    the device opens. No frames are acquired during discovery.

    Args:
        max_ports: Exclusive upper bound for device indices to probe. The
            default probes indices 0 through 5. Zero or negative values result
            in no probes.

    Returns:
        A list of available device indices in ascending order. An empty list
        indicates that no probed device could be opened.

    Raises:
        TypeError: If ``max_ports`` cannot be interpreted as an integer by
            ``range``.
        cv2.error: If OpenCV raises during capture construction, inspection,
            or cleanup. Ordinary failures to open a device are skipped.

    Example:
        >>> ports = find_camera_ports(max_ports=6)
        >>> isinstance(ports, list)
        True
    """
    available_ports: List[int] = []
    for port in range(max_ports):
        cap = _create_capture(port)
        try:
            if cap.isOpened():
                available_ports.append(port)
        finally:
            # Failed probes can also own backend resources. Release every
            # constructed handle rather than only those that opened.
            cap.release()
    return available_ports


# --- Camera Initialization ---

def open_camera(port: Optional[int] = None, width: int = 640, height: int = 480) -> Optional[cv2.VideoCapture]:
    """Open a camera and request a capture resolution in pixels.

    When no port is supplied, device indices 0 through 5 are tried in ascending
    order and the first opened device is returned. An explicit port is tried
    alone; failure does not trigger a fallback scan.

    On Linux, automatic scanning instead tries indices 0 through 11 and verifies
    a successful, non-empty frame read after requesting the resolution. Nodes
    that cannot capture a frame are released and skipped. This verification
    consumes one frame and is not performed when a port is explicitly supplied.

    Width and height are requested separately through OpenCV capture properties.
    Their boolean return values are intentionally not used to reject a camera:
    some backends ignore these settings or substitute supported dimensions.
    The informational log records the requested, not verified, resolution.

    Args:
        port: OpenCV camera device index, or ``None`` to scan indices 0 through 5.
        width: Requested frame width in pixels. Defaults to 640.
        height: Requested frame height in pixels. Defaults to 480.

    Returns:
        An opened capture handle owned by the caller, or ``None`` if no attempted
        device opens. The caller must release the returned handle after use and
        check the success flag from each ``read()`` call.

    Raises:
        cv2.error: If OpenCV raises during capture construction, inspection,
            configuration, or cleanup.
        TypeError: If an argument cannot be converted by the OpenCV bindings.
            Arguments are forwarded without additional validation.

    Example:
        >>> camera = open_camera(width=640, height=480)
        >>> if camera is not None:
        ...     try:
        ...         success, frame = camera.read()
        ...         if success:
        ...             print(frame.shape)
        ...     finally:
        ...         camera.release()
    """
    is_linux = sys.platform.startswith("linux")
    max_ports = 12 if is_linux else 6
    ports = [port] if port is not None else range(max_ports)
    for p in ports:
        cap = _create_capture(p)
        keep_capture = False
        try:
            if cap.isOpened():
                # Resolution requests are best-effort and backend-dependent.
                cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
                cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
                if is_linux and port is None:
                    # Metadata/ISP nodes may open but cannot capture frames.
                    try:
                        success, frame = cap.read()
                    except cv2.error:
                        continue
                    if not success or not isinstance(frame, np.ndarray) or frame.size == 0:
                        continue
                logger.info(f"Camera opened on port {p} ({width}x{height})")
                # Transfer ownership only after initialization completes.
                keep_capture = True
                return cap
        finally:
            # Clean up failed probes and initialization failures, but leave a
            # successfully returned handle open for its caller.
            if not keep_capture:
                cap.release()

    logger.warning("No functioning camera port could be opened.")
    return None
