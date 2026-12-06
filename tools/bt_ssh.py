#!/usr/bin/env python3
"""SSH over Bluetooth RFCOMM, without changing Wi-Fi or routing configuration.

Examples:
    python tools/bt_ssh.py --name gigi-847 --enable-remote
    python tools/bt_ssh.py --name gigi-847 --auto-enable
    python tools/bt_ssh.py --serial-device /dev/cu.gigi-847
    python tools/bt_ssh.py --serial-device COM17
    ssh -p 2222 orangepi@127.0.0.1

OpenSSH ProxyCommand:
    ssh -o 'ProxyCommand=python tools/bt_ssh.py --mac AA:BB:CC:DD:EE:FF --stdio' orangepi@gigi

Hardware-independent probe:
    python tools/bt_ssh.py --self-test
"""

from __future__ import annotations

import argparse
import ctypes
import glob
import json
import math
import os
import re
import select
import shlex
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, BinaryIO


MAC_PATTERN = re.compile(r"^[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}$")
MAX_RESPONSE_BYTES = 1024 * 1024
BUFFER_SIZE = 65536


class UtilityError(Exception):
    """An actionable utility failure."""


@dataclass(frozen=True)
class Device:
    name: str
    mac: str


def diagnostic(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def normalize_mac(value: str) -> str:
    normalized = value.strip().replace("-", ":").upper()
    if not MAC_PATTERN.fullmatch(normalized):
        raise argparse.ArgumentTypeError(
            "MAC must contain six hexadecimal octets, e.g. AA:BB:CC:DD:EE:FF"
        )
    return normalized


def positive_timeout(value: str) -> float:
    try:
        result = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("timeout must be a number") from exc
    if not math.isfinite(result) or result <= 0:
        raise argparse.ArgumentTypeError("timeout must be finite and greater than zero")
    return result


def bounded_integer(value: str, minimum: int, maximum: int) -> int:
    try:
        result = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("expected an integer") from exc
    if not minimum <= result <= maximum:
        raise argparse.ArgumentTypeError(
            f"value must be between {minimum} and {maximum}"
        )
    return result


def channel_argument(value: str) -> int:
    return bounded_integer(value, 1, 30)


def port_argument(value: str) -> int:
    return bounded_integer(value, 1, 65535)


def steps_argument(value: str) -> int:
    try:
        result = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("max-steps must be an integer") from exc
    if result < 0:
        raise argparse.ArgumentTypeError("max-steps must be nonnegative")
    return result


def linux_devices(timeout: float) -> list[Device]:
    try:
        result = subprocess.run(
            ["bluetoothctl", "devices"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise UtilityError(
            "bluetoothctl is unavailable; install BlueZ or specify --mac."
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise UtilityError("Bluetooth discovery timed out; try --mac.") from exc
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip()
        raise UtilityError(f"bluetoothctl devices failed: {detail or result.returncode}")
    devices: list[Device] = []
    for line in result.stdout.splitlines():
        match = re.match(r"^Device\s+(\S+)\s+(.+)$", line.strip())
        if match is not None:
            try:
                mac = normalize_mac(match.group(1))
            except argparse.ArgumentTypeError:
                continue
            devices.append(Device(match.group(2).strip(), mac))
    return devices


def windows_devices() -> list[Device]:
    """Enumerate remembered, authenticated, connected and nearby Windows devices."""
    from ctypes import wintypes

    class SystemTime(ctypes.Structure):
        _fields_ = [
            ("year", wintypes.WORD),
            ("month", wintypes.WORD),
            ("day_of_week", wintypes.WORD),
            ("day", wintypes.WORD),
            ("hour", wintypes.WORD),
            ("minute", wintypes.WORD),
            ("second", wintypes.WORD),
            ("milliseconds", wintypes.WORD),
        ]

    class DeviceInfo(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("address", ctypes.c_ulonglong),
            ("device_class", wintypes.ULONG),
            ("connected", wintypes.BOOL),
            ("remembered", wintypes.BOOL),
            ("authenticated", wintypes.BOOL),
            ("last_seen", SystemTime),
            ("last_used", SystemTime),
            ("name", wintypes.WCHAR * 248),
        ]

    class SearchParams(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("return_authenticated", wintypes.BOOL),
            ("return_remembered", wintypes.BOOL),
            ("return_unknown", wintypes.BOOL),
            ("return_connected", wintypes.BOOL),
            ("issue_inquiry", wintypes.BOOL),
            ("timeout_multiplier", ctypes.c_ubyte),
            ("radio", wintypes.HANDLE),
        ]

    try:
        library: Any = ctypes.WinDLL("bthprops.cpl", use_last_error=True)
    except (AttributeError, OSError) as exc:
        raise UtilityError(
            "Windows Bluetooth discovery is unavailable; specify --mac."
        ) from exc

    first: Any = library.BluetoothFindFirstDevice
    first.argtypes = [ctypes.POINTER(SearchParams), ctypes.POINTER(DeviceInfo)]
    first.restype = wintypes.HANDLE
    next_device: Any = library.BluetoothFindNextDevice
    next_device.argtypes = [wintypes.HANDLE, ctypes.POINTER(DeviceInfo)]
    next_device.restype = wintypes.BOOL
    close_search: Any = library.BluetoothFindDeviceClose
    close_search.argtypes = [wintypes.HANDLE]
    close_search.restype = wintypes.BOOL

    params = SearchParams()
    params.dwSize = ctypes.sizeof(SearchParams)
    params.return_authenticated = True
    params.return_remembered = True
    params.return_unknown = True
    params.return_connected = True
    params.issue_inquiry = True
    params.timeout_multiplier = 1

    info = DeviceInfo()
    info.dwSize = ctypes.sizeof(DeviceInfo)
    handle = first(ctypes.byref(params), ctypes.byref(info))
    if not handle:
        error = ctypes.get_last_error()
        if error == 1238 and params.issue_inquiry:
            # Intel/Windows Bluetooth adapters return ERROR_CONNECTION_COUNT_LIMIT (1238)
            # when issuing a live inquiry while an active ACL connection is open;
            # fall back to enumerating cached/paired/connected devices without inquiry.
            params.issue_inquiry = False
            info = DeviceInfo()
            info.dwSize = ctypes.sizeof(DeviceInfo)
            handle = first(ctypes.byref(params), ctypes.byref(info))
            if not handle:
                error = ctypes.get_last_error()
        if not handle:
            if error in (0, 259, 1168):
                return []
            raise UtilityError(f"BluetoothFindFirstDevice failed (Windows error {error}).")

    devices: list[Device] = []
    try:
        while True:
            address = int(info.address) & 0xFFFFFFFFFFFF
            mac = ":".join(
                f"{(address >> shift) & 0xFF:02X}" for shift in range(40, -1, -8)
            )
            devices.append(Device(str(info.name).strip(), mac))
            info.dwSize = ctypes.sizeof(DeviceInfo)
            if not next_device(handle, ctypes.byref(info)):
                error = ctypes.get_last_error()
                if error not in (0, 259):
                    raise UtilityError(
                        f"BluetoothFindNextDevice failed (Windows error {error})."
                    )
                break
    finally:
        close_search(handle)
    return devices


def macos_devices(timeout: float) -> list[Device]:
    """Discover Bluetooth devices and usable macOS serial-device placeholders."""
    devices: dict[tuple[str, str], Device] = {}
    discovery_error: UtilityError | None = None

    def add(name: Any, address: Any) -> None:
        if not isinstance(name, str) or not name.strip():
            return
        if not isinstance(address, str):
            return
        try:
            mac = normalize_mac(address)
        except argparse.ArgumentTypeError:
            return
        name = name.strip()
        devices[(name.casefold(), mac)] = Device(name, mac)

    def visit(value: Any) -> None:
        if isinstance(value, dict):
            address = value.get("device_address") or value.get("address")
            add(value.get("device_name") or value.get("name"), address)
            for key, child in value.items():
                if isinstance(child, dict):
                    add(key, child.get("device_address") or child.get("address"))
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    try:
        result = subprocess.run(
            ["system_profiler", "SPBluetoothDataType", "-json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        if result.returncode != 0:
            detail = result.stderr.strip() or result.stdout.strip()
            discovery_error = UtilityError(
                f"system_profiler failed: {detail or result.returncode}"
            )
        else:
            visit(json.loads(result.stdout, parse_constant=reject_json_constant))
    except FileNotFoundError:
        discovery_error = UtilityError(
            "system_profiler is unavailable; specify --mac or --serial-device."
        )
    except subprocess.TimeoutExpired:
        discovery_error = UtilityError(
            "Bluetooth discovery timed out; try --mac or --serial-device."
        )
    except (OSError, ValueError, RecursionError) as exc:
        discovery_error = UtilityError(f"Bluetooth discovery failed: {exc}")

    known_names = {device.name.casefold() for device in devices.values()}
    for path in sorted(glob.glob("/dev/cu.*")):
        name = os.path.basename(path)[len("cu."):]
        if name.casefold().startswith("gigi-") and name.casefold() not in known_names:
            # A path is an unambiguous placeholder when no MAC is published.
            devices[(name.casefold(), path)] = Device(name, path)
            known_names.add(name.casefold())

    if not devices and discovery_error is not None:
        raise discovery_error
    return list(devices.values())


def resolve_mac(mac: str | None, name: str | None, timeout: float) -> str:
    if mac is not None:
        return mac
    if sys.platform == "win32":
        devices = windows_devices()
    elif sys.platform.startswith("linux"):
        devices = linux_devices(timeout)
    elif sys.platform == "darwin":
        devices = macos_devices(timeout)
    else:
        raise UtilityError(
            "Automatic discovery supports Linux, Windows and macOS; "
            "specify --mac or --serial-device."
        )

    requested = name.casefold() if name is not None else None
    matches: dict[str, Device] = {}
    for device in devices:
        candidate = device.name.casefold()
        if (
            candidate == requested
            if requested is not None
            else candidate.startswith("gigi-")
        ):
            matches[device.mac] = device
    if not matches:
        target = repr(name) if name is not None else "a device named gigi-*"
        raise UtilityError(
            f"Could not find {target}. Pair/discover the robot first or specify "
            "--mac or --serial-device."
        )
    if len(matches) != 1:
        choices = ", ".join(f"{d.name} ({d.mac})" for d in matches.values())
        raise UtilityError(f"Multiple matching robots: {choices}. Specify --mac.")
    device = next(iter(matches.values()))
    diagnostic(f"Discovered {device.name}: {device.mac}")
    return device.mac


def close_socket(connection: socket.socket) -> None:
    try:
        connection.shutdown(socket.SHUT_RDWR)
    except OSError:
        # An unconnected socket or a peer that already closed needs no shutdown.
        return_close(connection)
    else:
        return_close(connection)


def return_close(connection: socket.socket) -> None:
    try:
        connection.close()
    except OSError:
        # Closing is best-effort during cancellation and interpreter shutdown.
        return


def shutdown_write(connection: socket.socket) -> None:
    try:
        connection.shutdown(socket.SHUT_WR)
    except OSError:
        return


def locate_serial_device(
    mac: str, name: str | None, serial_device: str | None
) -> str:
    if serial_device is not None:
        return serial_device
    if mac.startswith("/dev/cu."):
        return mac

    paths = sorted(glob.glob("/dev/cu.*"))
    compact = mac.replace(":", "").replace("-", "").casefold()
    needles = []
    if name:
        needles.append(name.casefold())
    needles.append("gigi")
    if compact:
        needles.append(compact)

    for needle in needles:
        matches = [
            path for path in paths
            if needle in os.path.basename(path).casefold()
        ]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise UtilityError(
                "Multiple matching serial devices: "
                + ", ".join(matches)
                + ". Specify --serial-device."
            )
    raise UtilityError(
        "No matching /dev/cu.* Bluetooth serial device was found. "
        "Pair the robot and specify --serial-device."
    )


def open_posix_serial(
    path: str,
) -> tuple[Callable[[], bytes], Callable[[bytes], int], Callable[[], None]]:
    import fcntl
    import termios
    import tty

    fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    try:
        tty.setraw(fd)
        attributes = termios.tcgetattr(fd)
        attributes[2] &= ~(termios.CSIZE | termios.PARENB | termios.CSTOPB)
        attributes[2] &= ~getattr(termios, "CRTSCTS", 0)
        attributes[2] |= termios.CS8 | termios.CLOCAL | termios.CREAD
        attributes[4] = termios.B115200
        attributes[5] = termios.B115200
        attributes[6][termios.VMIN] = 0
        attributes[6][termios.VTIME] = 1
        termios.tcsetattr(fd, termios.TCSANOW, attributes)
        flags = fcntl.fcntl(fd, fcntl.F_GETFL)
        fcntl.fcntl(fd, fcntl.F_SETFL, flags & ~os.O_NONBLOCK)
    except BaseException:
        os.close(fd)
        raise

    def read() -> bytes:
        readable, _, _ = select.select([fd], [], [], 0.1)
        if not readable:
            return b""
        data = os.read(fd, BUFFER_SIZE)
        if not data:
            raise OSError("Serial device closed or disconnected.")
        return data

    def write(data: bytes) -> int:
        _, writable, _ = select.select([], [fd], [], 0.1)
        if not writable:
            return 0
        return os.write(fd, data[:1024])

    return read, write, lambda: os.close(fd)


def open_windows_serial(
    path: str, timeout: float
) -> tuple[Callable[[], bytes], Callable[[bytes], int], Callable[[], None]]:
    """Open a Windows COM port using only the standard library."""
    from ctypes import wintypes

    class DCB(ctypes.Structure):
        _fields_ = [
            ("length", wintypes.DWORD),
            ("baud_rate", wintypes.DWORD),
            ("flags", wintypes.DWORD),
            ("reserved", wintypes.WORD),
            ("xon_limit", wintypes.WORD),
            ("xoff_limit", wintypes.WORD),
            ("byte_size", ctypes.c_ubyte),
            ("parity", ctypes.c_ubyte),
            ("stop_bits", ctypes.c_ubyte),
            ("xon_char", ctypes.c_char),
            ("xoff_char", ctypes.c_char),
            ("error_char", ctypes.c_char),
            ("eof_char", ctypes.c_char),
            ("event_char", ctypes.c_char),
            ("reserved1", wintypes.WORD),
        ]

    class CommTimeouts(ctypes.Structure):
        _fields_ = [
            ("read_interval", wintypes.DWORD),
            ("read_multiplier", wintypes.DWORD),
            ("read_constant", wintypes.DWORD),
            ("write_multiplier", wintypes.DWORD),
            ("write_constant", wintypes.DWORD),
        ]

    kernel: Any = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    kernel.GetCommState.argtypes = [wintypes.HANDLE, ctypes.POINTER(DCB)]
    kernel.GetCommState.restype = wintypes.BOOL
    kernel.SetCommState.argtypes = [wintypes.HANDLE, ctypes.POINTER(DCB)]
    kernel.SetCommState.restype = wintypes.BOOL
    kernel.SetCommTimeouts.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(CommTimeouts)
    ]
    kernel.SetCommTimeouts.restype = wintypes.BOOL
    for function in (kernel.ReadFile, kernel.WriteFile):
        function.argtypes = [
            wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
        ]
        function.restype = wintypes.BOOL

    if re.fullmatch(r"COM[0-9]+", path, re.IGNORECASE):
        path = "\\\\.\\" + path.upper()
    handle = kernel.CreateFileW(
        path, 0xC0000000, 0, None, 3, 0, None
    )
    if handle == ctypes.c_void_p(-1).value or handle is None:
        raise ctypes.WinError(ctypes.get_last_error())

    try:
        dcb = DCB()
        dcb.length = ctypes.sizeof(DCB)
        if not kernel.GetCommState(handle, ctypes.byref(dcb)):
            raise ctypes.WinError(ctypes.get_last_error())
        dcb.baud_rate = 115200
        # Binary mode, no software/hardware flow control, 8N1.
        dcb.flags = 1
        dcb.byte_size = 8
        dcb.parity = 0
        dcb.stop_bits = 0
        if not kernel.SetCommState(handle, ctypes.byref(dcb)):
            raise ctypes.WinError(ctypes.get_last_error())
        timeouts = CommTimeouts()
        timeouts.read_interval = 0xFFFFFFFF
        timeouts.read_constant = 100
        timeouts.write_constant = int(max(1.0, min(timeout, 1.0) * 1000))
        if not kernel.SetCommTimeouts(handle, ctypes.byref(timeouts)):
            raise ctypes.WinError(ctypes.get_last_error())
    except BaseException:
        kernel.CloseHandle(handle)
        raise

    def read() -> bytes:
        buffer = ctypes.create_string_buffer(BUFFER_SIZE)
        count = wintypes.DWORD()
        if not kernel.ReadFile(
            handle, buffer, BUFFER_SIZE, ctypes.byref(count), None
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        return buffer.raw[:count.value]

    def write(data: bytes) -> int:
        buffer = ctypes.create_string_buffer(data)
        count = wintypes.DWORD()
        if not kernel.WriteFile(
            handle, buffer, len(data), ctypes.byref(count), None
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        if count.value == 0:
            raise OSError("Serial write timed out.")
        return count.value

    return read, write, lambda: kernel.CloseHandle(handle)


def serial_socket(path: str, timeout: float) -> socket.socket:
    """Adapt a serial port to a real socket, with bounded polling and cleanup."""
    if sys.platform == "win32":
        read, write, close = open_windows_serial(path, timeout)
    elif os.name == "posix":
        read, write, close = open_posix_serial(path)
    else:
        raise UtilityError("Serial forwarding supports POSIX and Windows.")

    try:
        connection, bridge = socket.socketpair()
    except BaseException:
        close()
        raise

    stop = threading.Event()
    lock = threading.Lock()
    remaining_workers = 2

    def finish() -> None:
        nonlocal remaining_workers
        stop.set()
        try:
            bridge.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        with lock:
            remaining_workers -= 1
            if remaining_workers == 0:
                return_close(bridge)
                try:
                    close()
                except OSError:
                    pass

    def serial_to_socket() -> None:
        try:
            while not stop.is_set():
                data = read()
                if data:
                    bridge.sendall(data)
        except (OSError, ValueError):
            # Closing the adapter propagates serial disconnection as socket EOF.
            pass
        finally:
            finish()

    def socket_to_serial() -> None:
        try:
            while not stop.is_set():
                data = bridge.recv(BUFFER_SIZE)
                if not data:
                    return
                offset = 0
                while offset < len(data) and not stop.is_set():
                    written = write(data[offset:])
                    if written < 0 or written > len(data) - offset:
                        raise OSError("Invalid serial write length.")
                    offset += written
        except (OSError, ValueError):
            pass
        finally:
            finish()

    workers = [
        threading.Thread(target=serial_to_socket, daemon=True),
        threading.Thread(target=socket_to_serial, daemon=True),
    ]
    started = 0
    try:
        for worker in workers:
            worker.start()
            started += 1
    except BaseException:
        close_socket(connection)
        for _ in range(len(workers) - started):
            finish()
        raise
    return connection


def connect_bluetooth(
    mac: str,
    channel: int,
    timeout: float,
    name: str | None = None,
    serial_device: str | None = None,
) -> socket.socket:
    family = getattr(socket, "AF_BLUETOOTH", None)
    protocol = getattr(socket, "BTPROTO_RFCOMM", None)

    # An explicit serial device must take precedence, including on Linux/Windows.
    if serial_device is not None:
        return serial_socket(serial_device, timeout)
    if sys.platform == "darwin" and (
        family is None or protocol is None or mac.startswith("/dev/cu.")
    ):
        return serial_socket(locate_serial_device(mac, name, None), timeout)

    if family is None or protocol is None:
        raise UtilityError(
            "This Python build lacks AF_BLUETOOTH/BTPROTO_RFCOMM support. "
            "Specify --serial-device for a paired Bluetooth serial port "
            "(for example COM17 on Windows), or use a Bluetooth-enabled "
            "Python build."
        )
    connection = socket.socket(family, socket.SOCK_STREAM, protocol)
    try:
        connection.settimeout(timeout)
        connection.connect((mac, channel))
        connection.settimeout(None)
        return connection
    except BaseException:
        close_socket(connection)
        raise


def reject_json_constant(value: str) -> Any:
    raise ValueError(f"non-finite JSON value: {value}")


def enable_remote(
    mac: str,
    channel: int,
    timeout: float,
    name: str | None = None,
    serial_device: str | None = None,
) -> Any:
    connection = connect_bluetooth(mac, channel, timeout, name, serial_device)
    try:
        started = time.monotonic()
        deadline = started + timeout
        greeting_deadline = started + min(1.2, timeout * 0.25)
        command_sent = False
        response = bytearray()
        decoder = json.JSONDecoder(parse_constant=reject_json_constant)

        def send_command() -> None:
            nonlocal command_sent
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise UtilityError("Timed out waiting for the main daemon's response.")
            connection.settimeout(remaining)
            connection.sendall(b'{"command":"bt_ssh","enabled":true}\n')
            command_sent = True

        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise UtilityError("Timed out waiting for the main daemon's response.")

            if b"\n" in response:
                line, _, remainder = response.partition(b"\n")
                response = remainder
                try:
                    text = line.decode("utf-8")
                except UnicodeDecodeError as exc:
                    raise UtilityError(
                        f"Invalid JSON response from main daemon: {exc}"
                    ) from exc

                # TTY echo/control characters and concatenated objects may share
                # a line. Decode each object without requiring a clean prefix.
                objects: list[dict[str, Any]] = []
                position = 0
                decode_error: BaseException | None = None
                while True:
                    position = text.find("{", position)
                    if position < 0:
                        break
                    try:
                        parsed, end = decoder.raw_decode(text, position)
                    except (ValueError, RecursionError) as exc:
                        decode_error = exc
                        position += 1
                        continue
                    objects.append(parsed)
                    position = end

                if not objects:
                    detail = decode_error or "expected an object"
                    raise UtilityError(
                        f"Invalid JSON response from main daemon: {detail}"
                    )

                for parsed in objects:
                    status = parsed.get("status")
                    if status in ("busy", "error") or parsed.get("success") is False:
                        raise UtilityError(
                            f"Main daemon rejected Bluetooth SSH: {parsed}"
                        )
                    if status == "ready":
                        # The daemon has opened the RFCOMM TTY in raw mode.
                        if not command_sent:
                            send_command()
                        continue
                    if status in ("telemetry", "wifi_status"):
                        continue
                    if parsed.get("command") == "bt_ssh" and "status" not in parsed:
                        continue
                    if status == "bt_ssh_result":
                        return parsed
                continue

            # Some peers do not greet until a command is sent. Keep this wait
            # short and retain partial greeting data for subsequent parsing.
            if not command_sent:
                greeting_remaining = greeting_deadline - time.monotonic()
                if greeting_remaining <= 0:
                    send_command()
                    continue
                remaining = min(remaining, greeting_remaining)

            if len(response) >= MAX_RESPONSE_BYTES:
                raise UtilityError("Main daemon response exceeds the 1 MiB limit.")
            connection.settimeout(remaining)
            try:
                chunk = connection.recv(
                    min(BUFFER_SIZE, MAX_RESPONSE_BYTES - len(response))
                )
            except socket.timeout:
                if not command_sent:
                    send_command()
                    continue
                raise UtilityError(
                    "Timed out waiting for the main daemon's response."
                ) from None
            if not chunk:
                raise UtilityError("Main daemon closed before sending a JSON line.")
            response.extend(chunk)
    finally:
        close_socket(connection)


def socket_bridge(
    left: socket.socket,
    right: socket.socket,
    stop: threading.Event | None = None,
) -> None:
    """Forward in both directions; propagate EOF as a write-side half-close."""
    failed = threading.Event()
    errors: list[OSError] = []
    error_lock = threading.Lock()

    def pump(source: socket.socket, destination: socket.socket) -> None:
        try:
            while True:
                data = source.recv(BUFFER_SIZE)
                if not data:
                    shutdown_write(destination)
                    return
                destination.sendall(data)
        except OSError as exc:
            with error_lock:
                errors.append(exc)
            failed.set()

    workers = [
        threading.Thread(target=pump, args=(left, right), daemon=True),
        threading.Thread(target=pump, args=(right, left), daemon=True),
    ]
    try:
        for worker in workers:
            worker.start()
        while any(worker.is_alive() for worker in workers):
            if failed.wait(0.02) or (stop is not None and stop.is_set()):
                break
    finally:
        close_socket(left)
        close_socket(right)
        for worker in workers:
            if worker.ident is not None:
                worker.join(timeout=0.2)
    if errors and not (stop is not None and stop.is_set()):
        raise UtilityError(f"Bridge I/O failed: {errors[0]}")


def stdio_bridge(connection: socket.socket) -> None:
    """Keep stdout exclusively for the SSH byte stream."""
    input_stream: BinaryIO = sys.stdin.buffer
    output_stream: BinaryIO = sys.stdout.buffer
    input_errors: list[BaseException] = []

    # Windows CRT text mode would otherwise translate bytes in the SSH stream.
    if sys.platform == "win32":
        import msvcrt

        msvcrt.setmode(input_stream.fileno(), os.O_BINARY)
        msvcrt.setmode(output_stream.fileno(), os.O_BINARY)

    def stdin_to_socket() -> None:
        try:
            while True:
                # os.read avoids BufferedReader.read waiting for an entire buffer.
                data = os.read(input_stream.fileno(), BUFFER_SIZE)
                if not data:
                    shutdown_write(connection)
                    return
                connection.sendall(data)
        except (OSError, ValueError) as exc:
            input_errors.append(exc)
            close_socket(connection)

    worker = threading.Thread(target=stdin_to_socket, daemon=True)
    try:
        worker.start()
        while True:
            data = connection.recv(BUFFER_SIZE)
            if not data:
                break
            view = memoryview(data)
            while view:
                written = output_stream.write(view)
                if written is None or written <= 0:
                    raise UtilityError("Could not write the SSH stream to stdout.")
                view = view[written:]
            output_stream.flush()
        if input_errors:
            raise UtilityError(f"Could not forward stdin: {input_errors[0]}")
    finally:
        close_socket(connection)
        if worker.ident is not None:
            # A terminal/pipe read cannot portably be cancelled; this is a daemon.
            worker.join(timeout=0.1)


def tcp_listener(bind: str, port: int) -> socket.socket:
    addresses = socket.getaddrinfo(
        bind, port, socket.AF_UNSPEC, socket.SOCK_STREAM, 0, socket.AI_PASSIVE
    )
    last_error: OSError | None = None
    for family, kind, protocol, _, address in addresses:
        listener = socket.socket(family, kind, protocol)
        try:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(address)
            listener.listen(16)
            listener.settimeout(0.25)
            return listener
        except OSError as exc:
            last_error = exc
            close_socket(listener)
    raise UtilityError(f"Cannot listen on {bind}:{port}: {last_error or 'no addresses'}")


def serve_local(
    mac: str,
    channel: int,
    bind: str,
    port: int,
    timeout: float,
    name: str | None = None,
    serial_device: str | None = None,
) -> None:
    stop = threading.Event()
    lock = threading.Lock()
    active: set[socket.socket] = set()
    listener = tcp_listener(bind, port)

    def register(connection: socket.socket) -> bool:
        with lock:
            if stop.is_set():
                close_socket(connection)
                return False
            active.add(connection)
            return True

    def handle_client(client: socket.socket) -> None:
        bluetooth: socket.socket | None = None
        try:
            bluetooth = connect_bluetooth(
                mac, channel, timeout, name, serial_device
            )
            if not register(bluetooth):
                return
            socket_bridge(client, bluetooth, stop)
        except (OSError, UtilityError) as exc:
            if not stop.is_set():
                diagnostic(f"Client connection failed: {exc}")
        finally:
            close_socket(client)
            if bluetooth is not None:
                close_socket(bluetooth)
            with lock:
                active.discard(client)
                if bluetooth is not None:
                    active.discard(bluetooth)

    host = bind
    if bind == "0.0.0.0":
        host = "127.0.0.1"
    elif bind == "::":
        host = "::1"
    command = shlex.join(["ssh", "-p", str(port), f"orangepi@{host}"])
    target = serial_device or mac
    diagnostic(f"Listening on {bind}:{port} -> Bluetooth {target}, channel {channel}")
    diagnostic(f"Run: {command}")
    diagnostic("Wi-Fi and internet routing are unchanged. Press Ctrl+C to stop.")
    if bind not in ("127.0.0.1", "::1", "localhost"):
        diagnostic("Warning: this bind address may expose the bridge to other hosts.")

    try:
        while not stop.is_set():
            try:
                client, _ = listener.accept()
            except socket.timeout:
                continue
            if not register(client):
                break
            worker = threading.Thread(
                target=handle_client, args=(client,), daemon=True
            )
            try:
                worker.start()
            except RuntimeError:
                with lock:
                    active.discard(client)
                close_socket(client)
                raise
    finally:
        stop.set()
        close_socket(listener)
        with lock:
            connections = tuple(active)
            active.clear()
        for connection in connections:
            close_socket(connection)


def tcp_pair() -> tuple[socket.socket, socket.socket]:
    """Create a genuine local TCP pair, also supported on Windows."""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    connector: socket.socket | None = None
    accepted: socket.socket | None = None
    try:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(0.3)
        connector = socket.create_connection(listener.getsockname(), timeout=0.3)
        accepted, _ = listener.accept()
        connector.settimeout(None)
        accepted.settimeout(None)
        return connector, accepted
    except BaseException:
        if connector is not None:
            close_socket(connector)
        if accepted is not None:
            close_socket(accepted)
        raise
    finally:
        close_socket(listener)


def self_test(max_steps: int | None) -> None:
    """Bound the probe to eight iterations, regardless of the requested budget."""
    steps = 1 if max_steps is None else max(1, min(max_steps, 8))
    deadline = time.monotonic() + 1.5
    sockets: list[socket.socket] = []
    stop = threading.Event()
    failures: list[BaseException] = []
    worker: threading.Thread | None = None

    def receive_exact(connection: socket.socket, expected: bytes) -> None:
        received = bytearray()
        while len(received) < len(expected):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise UtilityError("Self-test exceeded its time budget.")
            connection.settimeout(remaining)
            data = connection.recv(len(expected) - len(received))
            if not data:
                raise UtilityError("Self-test encountered premature EOF.")
            received.extend(data)
        if bytes(received) != expected:
            raise UtilityError("Self-test detected corrupted bytes.")

    try:
        left, bridge_left = tcp_pair()
        sockets.extend((left, bridge_left))
        right, bridge_right = tcp_pair()
        sockets.extend((right, bridge_right))

        def run_bridge() -> None:
            try:
                socket_bridge(bridge_left, bridge_right, stop)
            except BaseException as exc:
                failures.append(exc)

        worker = threading.Thread(target=run_bridge, daemon=True)
        worker.start()
        for step in range(steps):
            forward = b"SSH-forward\x00\xff\n" + bytes([step]) + bytes(range(256))
            reverse = b"SSH-reverse\x00\xfe\n" + bytes([step]) + bytes(range(255, -1, -1))
            left.settimeout(max(0.001, deadline - time.monotonic()))
            left.sendall(forward)
            right.settimeout(max(0.001, deadline - time.monotonic()))
            right.sendall(reverse)
            receive_exact(right, forward)
            receive_exact(left, reverse)

        shutdown_write(left)
        right.settimeout(max(0.001, deadline - time.monotonic()))
        if right.recv(1) != b"":
            raise UtilityError("Self-test did not propagate forward EOF.")
        # The opposite direction must remain usable after the first half-close.
        right.sendall(b"after-half-close")
        receive_exact(left, b"after-half-close")
        shutdown_write(right)
        left.settimeout(max(0.001, deadline - time.monotonic()))
        if left.recv(1) != b"":
            raise UtilityError("Self-test did not propagate reverse EOF.")
        worker.join(timeout=max(0.0, deadline - time.monotonic()))
        if worker.is_alive() or failures:
            raise UtilityError(f"Self-test bridge failed: {failures or 'did not stop'}")
    finally:
        stop.set()
        for connection in sockets:
            close_socket(connection)
        if worker is not None and worker.ident is not None:
            worker.join(timeout=0.1)
    diagnostic(f"Self-test passed: {steps} bidirectional TCP round-trip(s), including EOF.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Bridge SSH over Bluetooth RFCOMM without changing Wi-Fi.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--enable-remote", action="store_true",
        help="Enable Bluetooth SSH through the main daemon, then exit.",
    )
    modes.add_argument(
        "--stdio", action="store_true",
        help="Raw stdin/stdout forwarding for OpenSSH ProxyCommand.",
    )
    parser.add_argument("--mac", type=normalize_mac, help="Robot Bluetooth MAC.")
    parser.add_argument("--name", help="Exact device name; otherwise discover gigi-*.")
    parser.add_argument(
        "--serial-device",
        help="Use a paired Bluetooth serial port, e.g. /dev/cu.gigi-847 or COM17. "
             "The port's assigned RFCOMM service determines the remote channel.",
    )
    parser.add_argument("--channel", type=channel_argument, default=2)
    parser.add_argument(
        "--daemon-channel", "--control-channel",
        dest="daemon_channel", type=channel_argument, default=1,
    )
    parser.add_argument(
        "--local-port", "--listen-port",
        dest="local_port", type=port_argument, default=2222,
    )
    parser.add_argument(
        "--bind", "--listen-host", dest="bind", default="127.0.0.1"
    )
    parser.add_argument(
        "--auto-enable", action="store_true",
        help="Enable remote Bluetooth SSH before starting the local TCP bridge.",
    )
    parser.add_argument(
        "--timeout", type=positive_timeout, default=10.0,
        help="Connection, discovery and daemon-response timeout in seconds.",
    )
    parser.add_argument(
        "--max-steps", type=steps_argument, default=None,
        help="Run only a hardware-free probe; verify 1 to 8 rounds, then exit.",
    )
    parser.add_argument(
        "--self-test", action="store_true",
        help="Run the fast hardware-free TCP forwarding probe, then exit.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        # Probe before device resolution, platform checks or operational validation.
        if args.self_test or args.max_steps is not None:
            self_test(args.max_steps)
            return 0

        if args.auto_enable and (args.enable_remote or args.stdio):
            parser.error("--auto-enable is only valid in local TCP bridge mode")
        if args.name is not None and not args.name.strip():
            parser.error("--name must not be empty")
        if not args.bind.strip():
            parser.error("--bind must not be empty")
        if args.serial_device is not None and not args.serial_device.strip():
            parser.error("--serial-device must not be empty")

        # An explicit serial path needs neither a MAC nor Bluetooth discovery.
        mac = (
            args.mac or args.serial_device
            if args.serial_device is not None
            else resolve_mac(args.mac, args.name, args.timeout)
        )
        if args.enable_remote:
            response = enable_remote(
                mac, args.daemon_channel, args.timeout,
                args.name, args.serial_device,
            )
            print(json.dumps(response, ensure_ascii=True, allow_nan=False), flush=True)
        elif args.stdio:
            stdio_bridge(connect_bluetooth(
                mac, args.channel, args.timeout, args.name, args.serial_device
            ))
        else:
            if args.auto_enable:
                try:
                    response = enable_remote(
                        mac, args.daemon_channel, args.timeout,
                        args.name, args.serial_device,
                    )
                    diagnostic(
                        "Main daemon response: "
                        + json.dumps(response, ensure_ascii=True, allow_nan=False)
                    )
                    time.sleep(1.0)
                except (UtilityError, OSError) as exc:
                    diagnostic(
                        f"Warning: could not auto-enable via channel {args.daemon_channel} ({exc}); "
                        f"continuing to channel {args.channel} in case Bluetooth SSH is already enabled."
                    )
            serve_local(
                mac, args.channel, args.bind, args.local_port, args.timeout,
                args.name, args.serial_device,
            )
        return 0
    except KeyboardInterrupt:
        diagnostic("Stopped.")
        return 130
    except (UtilityError, OSError, ValueError, RuntimeError) as exc:
        diagnostic(f"Error: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
