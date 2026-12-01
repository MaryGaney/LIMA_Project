"""Verify camera access and barcode/QR decoding on the robot's host computer.

This standalone hardware-verification utility probes local camera indices and
opens the first available device for interactive scanning. It helps confirm that
the robot's camera, host capture backend, and barcode-decoding dependencies work
together; it does not configure or control other robot subsystems.

Dependencies:
    * OpenCV (``cv2``) with a working camera capture backend and HighGUI support.
    * PyZBar (``pyzbar``) and its native ZBar library dependency.
    * A connected camera, permission to access it, and a graphical desktop for
      the live preview window.

Discovery checks indices 0 through 9 in ascending order and stops at the first
device OpenCV can open. An open device is not necessarily able to deliver frames;
the scanning stage checks frame capture separately. Frames are passed directly
to PyZBar, which may detect other supported barcode formats as well as QR codes.

Each capture handle is released after use, including unsuccessful probes. The
scanner also closes OpenCV windows on exit. Run this module directly to discover
a camera and scan until a code is decoded, capture fails, or the user presses
``q`` while the preview window has focus.
"""

import cv2
from pyzbar.pyzbar import decode


# --- Camera Discovery ---


def find_camera_ports() -> list[int]:
    """Find the first camera index that OpenCV can open.

    Probe indices 0 through 9 using a separate ``cv2.VideoCapture`` handle for
    each attempt. Release every handle before continuing or returning so that
    discovery does not retain ownership of a device needed by the scanner.

    Despite the plural function name, probing intentionally stops after the
    first successful open. This preserves the script's first-camera selection
    behavior and avoids opening additional devices unnecessarily.

    Args:
        None.

    Returns:
        A list containing the first available camera index, or an empty list
        if none of the tested indices can be opened. Availability here means
        ``isOpened()`` succeeds, not that frame capture has been verified.

    Raises:
        cv2.error: If an OpenCV operation raises rather than reporting an
            unavailable device through ``isOpened()``.

    Examples:
        >>> ports = find_camera_ports()  # Prints each attempted index.
        >>> if ports:
        ...     scan_qr_code(ports[0])
    """
    available_ports: list[int] = []
    for port in range(10):  # Probe local device indices, not network cameras.
        print("Checking port ", port)
        cap = cv2.VideoCapture(port)
        try:
            if cap.isOpened():
                available_ports.append(port)
                break
        finally:
            # Failed opens may still allocate backend resources.
            cap.release()
    return available_ports


# --- Interactive Barcode / QR Verification ---


def scan_qr_code(camera_port: int) -> None:
    """Display camera frames until a barcode/QR code is decoded or scanning ends.

    Open the requested camera with ``cv2.VideoCapture`` and read frames
    synchronously. Pass each captured frame to PyZBar's ``decode`` function,
    which searches all supported barcode formats by default, including QR
    codes. Decode the first detected object's payload as UTF-8, print it, and
    return; decoded data is not returned to the caller.

    When no code is detected, display the frame in an OpenCV preview window.
    ``cv2.waitKey`` processes window events and checks for ``q`` to exit.
    Capture failure also ends scanning. There is no timeout: scanning continues
    until one of these conditions occurs.

    The capture handle is released and all OpenCV windows are destroyed when
    scanning exits, including when decoding or display raises an exception.
    Window cleanup is process-wide, so this utility is best run independently
    of applications that own other OpenCV windows.

    Args:
        camera_port: Local camera device index, typically obtained from
            ``find_camera_ports``.

    Returns:
        None. Status and the first decoded payload are printed to standard
        output. An unavailable camera produces a message and returns.

    Raises:
        cv2.error: If camera capture, preview display, event handling, or
            OpenCV cleanup fails. Preview requires a GUI-capable environment.
        UnicodeDecodeError: If the first detected payload is not valid UTF-8.
        Exception: If PyZBar or its native decoder raises an error. Decoder
            errors are propagated rather than treated as an absent code.

    Examples:
        >>> scan_qr_code(0)  # Requires camera 0 and a graphical desktop.
    """
    cap = cv2.VideoCapture(camera_port)
    try:
        if not cap.isOpened():
            print(f"Unable to open camera at port {camera_port}")
            return

        print("Waiting for QR code...")

        while True:
            ret, frame = cap.read()
            if not ret:
                print("Failed to capture frame. Exiting.")
                break

            # No symbol filter is supplied: PyZBar can also detect barcodes.
            decoded_objects = decode(frame)
            if decoded_objects:
                for obj in decoded_objects:
                    qr_data = obj.data.decode("utf-8")
                    print(f"QR Code detected: {qr_data}")
                    # The finally block owns cleanup on this early return.
                    return

            cv2.imshow("QR Code Scanner", frame)

            # HighGUI needs waitKey to service window events. Mask the key
            # result to its low byte before comparing with the ASCII key.
            if cv2.waitKey(1) & 0xFF == ord("q"):
                print("Exiting...")
                break
    finally:
        cap.release()
        cv2.destroyAllWindows()


# --- Standalone Verification Entry Point ---


if __name__ == "__main__":
    print("Scanning for available camera ports...")
    ports = find_camera_ports()
    if not ports:
        print("No camera ports detected. Please connect a camera.")
    else:
        print(f"Available camera ports: {ports}")
        # Discovery intentionally returns at most one device.
        selected_port = ports[0]
        print(f"Using camera at port {selected_port}")
        scan_qr_code(selected_port)
