"""On-demand developer access for the Gigi daemon.

Only authenticated daemon/Bluetooth command handlers should call the enable
functions. This module does not authenticate callers or Bluetooth peers; SSH
continues to provide authentication for bridged connections.

Importing this module never starts a hotspot or RFCOMM listener. It makes a
bounded, best-effort attempt to disable and remove a previously saved hotspot.
NetworkManager must permit these operations for startup isolation to be
guaranteed. Newly created hotspot profiles have autoconnect explicitly disabled.

Run a hardware-independent stream-bridging probe with:
    python -m gigi.core.remote_access --max-steps 5
"""

from __future__ import annotations

import argparse
import atexit
import ipaddress
import logging
import os
from pathlib import Path
import platform
import re
import select
import shlex
import signal
import socket
import subprocess
import sys
import threading
import time
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

__all__ = [
    "HOTSPOT_CON_NAME",
    "DEFAULT_HOTSPOT_IP",
    "DEFAULT_HOTSPOT_PASSWORD",
    "DEFAULT_BT_SSH_CHANNEL",
    "BluetoothSSHManager",
    "BluetoothShellManager",
    "get_hotspot_status",
    "start_wifi_hotspot",
    "stop_wifi_hotspot",
    "enable_bt_ssh",
    "disable_bt_ssh",
    "get_bt_ssh_status",
    "run_bt_shell_command",
    "send_bt_shell_input",
    "stop_bt_shell_command",
    "get_bt_shell_status",
]

HOTSPOT_CON_NAME = "GigiHotspot"
DEFAULT_HOTSPOT_IP = "10.42.0.1"
DEFAULT_HOTSPOT_PASSWORD = "gigi198420"
DEFAULT_BT_SSH_CHANNEL = 2

_LOG = logging.getLogger(__name__)
_HOTSPOT_LOCK = threading.RLock()
_hotspot_ssid = ""
_hotspot_password = ""


def _robot_name() -> str:
    try:
        from gigi.hardware.identity import get_robot_bt_name

        name = get_robot_bt_name()
        if isinstance(name, str) and name:
            return name
    except Exception:
        _LOG.debug("Robot Bluetooth name unavailable", exc_info=True)
    return "Gigi"


def _robot_mac() -> str:
    try:
        from gigi.hardware.identity import get_robot_bt_mac

        address = get_robot_bt_mac()
        if isinstance(address, str):
            return address
    except Exception:
        _LOG.debug("Robot Bluetooth MAC unavailable", exc_info=True)
    return ""


@dataclass(frozen=True)
class _CommandResult:
    success: bool
    output: str = ""


def _run_command(
    arguments: Sequence[str], *, timeout: float = 10.0
) -> _CommandResult:
    """Never invoke a shell or log command arguments containing credentials."""
    try:
        result = subprocess.run(
            list(arguments),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            env={**os.environ, "LC_ALL": "C"},
        )
        return _CommandResult(result.returncode == 0, result.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        return _CommandResult(False)


def _nmcli(*arguments: str, timeout: float = 10.0) -> _CommandResult:
    return _run_command(["nmcli", *arguments], timeout=timeout)


def _split_nmcli(line: str) -> list[str]:
    """Split nmcli terse output, respecting escaped colons and backslashes."""
    fields: list[str] = []
    current: list[str] = []
    escaped = False
    for character in line:
        if escaped:
            current.append(character)
            escaped = False
        elif character == "\\":
            escaped = True
        elif character == ":":
            fields.append("".join(current))
            current.clear()
        else:
            current.append(character)
    if escaped:
        current.append("\\")
    fields.append("".join(current))
    return fields


def _configured_password() -> str:
    return os.environ.get("GIGI_HOTSPOT_PASSWORD", DEFAULT_HOTSPOT_PASSWORD)


def _hotspot_status_unlocked(timeout: float = 3.0) -> dict[str, Any]:
    result = _nmcli(
        "-t",
        "-f",
        "NAME,TYPE,DEVICE,STATE",
        "connection",
        "show",
        "--active",
        timeout=timeout,
    )
    device = ""
    active = False
    if result.success:
        for line in result.output.splitlines():
            fields = _split_nmcli(line)
            if (
                len(fields) == 4
                and fields[0] == HOTSPOT_CON_NAME
                and fields[3] == "activated"
            ):
                active = True
                device = fields[2]
                break

    if not active:
        return {
            "active": False,
            "ssid": "",
            "ip": "No IP",
            "password": "",
            "ssh_command": "",
        }

    ssid = _hotspot_ssid
    password = _hotspot_password or _configured_password()
    profile = _nmcli(
        "--show-secrets",
        "-g",
        "802-11-wireless.ssid,802-11-wireless-security.psk",
        "connection",
        "show",
        HOTSPOT_CON_NAME,
        timeout=timeout,
    )
    if profile.success:
        lines = profile.output.splitlines()
        if lines:
            ssid = ":".join(_split_nmcli(lines[0]))
        if len(lines) > 1 and lines[1] not in ("", "--"):
            password = ":".join(_split_nmcli(lines[1]))

    ip_address = DEFAULT_HOTSPOT_IP
    if device and device != "--":
        addresses = _nmcli(
            "-g", "IP4.ADDRESS", "device", "show", device, timeout=timeout
        )
        if addresses.success:
            for line in addresses.output.splitlines():
                try:
                    interface = ipaddress.IPv4Interface(line.strip())
                except ValueError:
                    continue
                if not interface.ip.is_unspecified:
                    ip_address = str(interface.ip)
                    break

    return {
        "active": True,
        "ssid": ssid,
        "ip": ip_address,
        "password": password,
        "ssh_command": f"ssh orangepi@{ip_address}",
    }


def get_hotspot_status() -> dict[str, Any]:
    """Report the currently active Gigi hotspot without enabling anything."""
    with _HOTSPOT_LOCK:
        return _hotspot_status_unlocked()


def _remove_hotspot(
    *,
    timeout: float = 10.0,
    asynchronous: bool = False,
    reset_radio: bool = False,
) -> None:
    prefix = ("--wait", "0") if asynchronous else ()
    _nmcli(
        *prefix, "connection", "down", HOTSPOT_CON_NAME, timeout=timeout
    )
    _nmcli(
        *prefix, "connection", "delete", HOTSPOT_CON_NAME, timeout=timeout
    )
    if reset_radio and not asynchronous:
        # Restore brcmfmac to a clean managed/STA state after AP teardown.
        _nmcli("radio", "wifi", "off", timeout=5.0)
        time.sleep(0.5)
        _nmcli("radio", "wifi", "on", timeout=5.0)
        time.sleep(1.0)


def _hotspot_failure(message: str) -> dict[str, Any]:
    return {
        "status": "wifi_hotspot_result",
        "success": False,
        "active": False,
        "message": message,
    }


def start_wifi_hotspot(
    ssid: str | None = None, password: str | None = None
) -> dict[str, Any]:
    """Explicitly enable a non-autoconnecting WPA2 developer hotspot."""
    global _hotspot_ssid, _hotspot_password

    if ssid is not None and not isinstance(ssid, str):
        return _hotspot_failure("SSID must be a string.")
    if password is not None and not isinstance(password, str):
        return _hotspot_failure("Password must be a string.")

    resolved_ssid = ssid or _robot_name()
    resolved_password = password or _configured_password()
    try:
        encoded_ssid = resolved_ssid.encode("utf-8")
    except UnicodeError:
        return _hotspot_failure("SSID must contain valid UTF-8 characters.")
    if (
        not resolved_ssid.strip()
        or not 1 <= len(encoded_ssid) <= 32
        or any(unicodedata.category(c).startswith("C") for c in resolved_ssid)
    ):
        return _hotspot_failure(
            "SSID must contain 1–32 UTF-8 bytes and no control characters."
        )
    if (
        not 8 <= len(resolved_password) <= 63
        or any(not 32 <= ord(c) <= 126 for c in resolved_password)
    ):
        return _hotspot_failure(
            "WPA2 password must contain 8–63 printable ASCII characters."
        )

    with _HOTSPOT_LOCK:
        if not _nmcli("radio", "wifi", "on").success:
            return _hotspot_failure("Unable to enable Wi-Fi through NetworkManager.")

        _remove_hotspot(reset_radio=True)
        common = [
            "con-name",
            HOTSPOT_CON_NAME,
            "ssid",
            resolved_ssid,
            "password",
            resolved_password,
        ]
        started = _nmcli(
            "dev", "wifi", "hotspot", "ifname", "wlan0", *common, timeout=25.0
        )
        if not started.success:
            started = _nmcli("dev", "wifi", "hotspot", *common, timeout=25.0)
        if not started.success:
            _remove_hotspot()
            return _hotspot_failure(
                f"NetworkManager could not start the hotspot. {started.output}".strip()
            )

        secured = _nmcli(
            "connection",
            "modify",
            HOTSPOT_CON_NAME,
            "connection.autoconnect",
            "no",
            "802-11-wireless-security.key-mgmt",
            "wpa-psk",
            "802-11-wireless-security.proto",
            "rsn",
            "802-11-wireless-security.pairwise",
            "ccmp",
            "802-11-wireless-security.group",
            "ccmp",
            "802-11-wireless-security.pmf",
            "1",
            "802-11-wireless-security.wps-method",
            "1",
            "802-11-wireless-security.psk",
            resolved_password,
        )
        if not secured.success:
            _remove_hotspot()
            return _hotspot_failure(
                "Unable to secure the hotspot profile; shutdown was requested."
            )

        reapplied = _nmcli(
            "connection",
            "up",
            HOTSPOT_CON_NAME,
            timeout=20.0,
        )
        if not reapplied.success:
            _remove_hotspot()
            return _hotspot_failure(
                f"Unable to apply WPA2 hotspot security settings. {reapplied.output}".strip()
            )

        _hotspot_ssid = resolved_ssid
        _hotspot_password = resolved_password
        status = _hotspot_status_unlocked()
        if not status["active"]:
            _remove_hotspot()
            _hotspot_ssid = ""
            _hotspot_password = ""
            return _hotspot_failure("Hotspot activation could not be verified.")

        ip_address = str(status["ip"])
        return {
            "status": "wifi_hotspot_result",
            "success": True,
            "active": True,
            "ssid": resolved_ssid,
            "password": resolved_password,
            "ip": ip_address,
            "ssh_command": f"ssh orangepi@{ip_address}",
            "message": (
                f"Gigi Wi-Fi router initialized on '{resolved_ssid}' ({ip_address})"
            ),
        }


def stop_wifi_hotspot() -> dict[str, Any]:
    """Stop and delete the hotspot; an already absent profile is harmless."""
    global _hotspot_ssid, _hotspot_password
    with _HOTSPOT_LOCK:
        _remove_hotspot(reset_radio=True)
        status = _hotspot_status_unlocked()
        if status["active"]:
            return {
                "status": "wifi_hotspot_result",
                "success": False,
                **status,
                "message": "NetworkManager did not stop the Gigi Wi-Fi router.",
            }
        _hotspot_ssid = ""
        _hotspot_password = ""
        return {
            "status": "wifi_hotspot_result",
            "success": True,
            "active": False,
            "ssid": "",
            "ip": "No IP",
            "message": "Gigi Wi-Fi router stopped.",
        }


def _close_socket(connection: socket.socket) -> None:
    try:
        connection.shutdown(socket.SHUT_RDWR)
    except OSError:
        ...
    try:
        connection.close()
    except OSError:
        ...


class _StreamBridge:
    """A tracked, cancellable stream pair with independent EOF half-closes."""

    def __init__(
        self,
        client: socket.socket,
        on_close: Callable[[_StreamBridge], None],
    ) -> None:
        self._lock = threading.RLock()
        self._client = client
        self._upstream: socket.socket | None = None
        self._on_close = on_close
        self._closed = False
        self._finished = 0

    def attach(self, upstream: socket.socket) -> bool:
        with self._lock:
            if self._closed:
                _close_socket(upstream)
                return False
            if self._upstream is not None:
                raise RuntimeError("Bridge already has an upstream socket.")
            self._upstream = upstream
            return True

    def start(self) -> None:
        with self._lock:
            if self._closed:
                return
            upstream = self._upstream
            if upstream is None:
                raise RuntimeError("Bridge requires an upstream socket.")
            pairs = ((self._client, upstream), (upstream, self._client))
            try:
                for source, target in pairs:
                    threading.Thread(
                        target=self._pipe,
                        args=(source, target),
                        name="gigi-bt-ssh-pipe",
                        daemon=True,
                    ).start()
            except RuntimeError:
                self.close()

    def _pipe(self, source: socket.socket, target: socket.socket) -> None:
        try:
            while True:
                data = source.recv(65536)
                if not data:
                    try:
                        target.shutdown(socket.SHUT_WR)
                    except OSError:
                        ...
                    break
                target.sendall(data)
        except OSError:
            self.close()
        finally:
            with self._lock:
                self._finished += 1
                finished = self._finished == 2
            if finished:
                self.close()

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            upstream = self._upstream
        _close_socket(self._client)
        if upstream is not None:
            _close_socket(upstream)
        self._on_close(self)


# This script deliberately uses only the system Python standard library.
_BT_SSH_SUBPROCESS_SCRIPT = r"""
import socket
import sys
import threading

channel = int(sys.argv[1])
host = sys.argv[2]
port = int(sys.argv[3])


def close_socket(connection):
    try:
        connection.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    try:
        connection.close()
    except OSError:
        pass


def connect_session(client):
    upstream = None
    try:
        client.settimeout(None)
        upstream = socket.create_connection((host, port), timeout=3.0)
        upstream.settimeout(None)
    except (OSError, ValueError, UnicodeError):
        close_socket(client)
        if upstream is not None:
            close_socket(upstream)
        return

    lock = threading.Lock()
    finished = 0
    closed = False

    def close_pair():
        nonlocal closed
        with lock:
            if closed:
                return
            closed = True
        close_socket(client)
        close_socket(upstream)

    def pipe(source, target):
        nonlocal finished
        try:
            while True:
                data = source.recv(65536)
                if not data:
                    try:
                        target.shutdown(socket.SHUT_WR)
                    except OSError:
                        pass
                    break
                target.sendall(data)
        except OSError:
            close_pair()
        finally:
            with lock:
                finished += 1
                done = finished == 2
            if done:
                close_pair()

    try:
        for source, target in ((client, upstream), (upstream, client)):
            threading.Thread(
                target=pipe, args=(source, target), daemon=True
            ).start()
    except RuntimeError:
        close_pair()


listener = None
try:
    listener = socket.socket(
        socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM
    )
    try:
        listener.bind(
            (getattr(socket, "BDADDR_ANY", "00:00:00:00:00:00"), channel)
        )
    except (OSError, ValueError):
        listener.bind(("", channel))
    listener.listen(8)
    print("READY", flush=True)
    while True:
        client, _ = listener.accept()
        try:
            threading.Thread(
                target=connect_session, args=(client,), daemon=True
            ).start()
        except RuntimeError:
            close_socket(client)
except Exception as error:
    print("ERROR: " + str(error), flush=True)
    sys.exit(1)
finally:
    if listener is not None:
        close_socket(listener)
"""


def _stop_process(process: subprocess.Popen) -> None:
    """Reap the helper with bounded waits and release its pipes."""
    try:
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=1.0)
    except (OSError, subprocess.TimeoutExpired):
        try:
            process.kill()
        except OSError:
            pass
        try:
            process.wait(timeout=1.0)
        except (OSError, subprocess.TimeoutExpired):
            pass
    finally:
        for pipe in (process.stdin, process.stdout, process.stderr):
            if pipe is not None:
                try:
                    pipe.close()
                except OSError:
                    pass


def _wait_process_ready(process: subprocess.Popen) -> None:
    """Read the startup handshake without allowing a partial line to block."""
    if process.stdout is None:
        raise RuntimeError("RFCOMM helper has no startup output pipe.")
    deadline = time.monotonic() + 3.0
    output = bytearray()
    pending = bytearray()
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError("RFCOMM helper did not become ready within 3 seconds.")
        readable, _, _ = select.select(
            [process.stdout], [], [], min(remaining, 0.1)
        )
        if readable:
            chunk = os.read(process.stdout.fileno(), 4096)
            if not chunk:
                detail = output.decode("utf-8", errors="replace").strip()
                raise RuntimeError(detail or "RFCOMM helper exited before READY.")
            output.extend(chunk)
            pending.extend(chunk)
            while b"\n" in pending:
                line, _, rest = pending.partition(b"\n")
                pending = bytearray(rest)
                if line.strip() == b"READY":
                    if process.poll() is not None:
                        raise RuntimeError("RFCOMM helper exited during startup.")
                    return
                if line.startswith(b"ERROR:"):
                    raise RuntimeError(line.decode("utf-8", errors="replace"))
            if len(output) > 65536:
                raise RuntimeError("Unexpected excessive RFCOMM helper output.")
        elif process.poll() is not None:
            detail = output.decode("utf-8", errors="replace").strip()
            raise RuntimeError(detail or "RFCOMM helper exited before READY.")


class BluetoothSSHManager:
    """Thread-safe, explicitly enabled RFCOMM-to-TCP SSH proxy."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._enabled = False
        self._channel = DEFAULT_BT_SSH_CHANNEL
        self._ssh_host = "127.0.0.1"
        self._ssh_port = 22
        self._listener: socket.socket | None = None
        self._proc: subprocess.Popen | None = None
        self._stop_event = threading.Event()
        self._sessions: set[_StreamBridge] = set()

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._enabled

    @staticmethod
    def _ssh_command(name: str) -> str:
        return (
            f"python tools/bt_ssh.py --name {shlex.quote(name)}"
            "  # then: ssh -p 2222 orangepi@127.0.0.1"
        )

    @staticmethod
    def _prepare_linux(channel: int = DEFAULT_BT_SSH_CHANNEL) -> None:
        if platform.system() != "Linux":
            return
        running = _run_command(
            ["systemctl", "is-active", "--quiet", "ssh.service"], timeout=1.0
        )
        if not running.success:
            started = _run_command(
                ["systemctl", "start", "ssh.service"], timeout=1.0
            )
            if not started.success:
                started = _run_command(
                    ["systemctl", "start", "sshd.service"], timeout=1.0
                )
                if not started.success:
                    _run_command(["service", "ssh", "start"], timeout=1.0)
        _run_command(["hciconfig", "hci0", "piscan"], timeout=1.0)
        _run_command(
            ["sdptool", "add", f"--channel={channel}", "SP"], timeout=2.0
        )

    @staticmethod
    def _find_system_python() -> str | None:
        probe = (
            "import socket, sys; "
            "sys.exit(0 if hasattr(socket, 'AF_BLUETOOTH') and "
            "hasattr(socket, 'BTPROTO_RFCOMM') else 1)"
        )
        for candidate in ("/usr/bin/python3", "/usr/bin/python3.10", "python3"):
            if _run_command([candidate, "-c", probe], timeout=1.0).success:
                return candidate
        return None

    def _watch_process(self, process: subprocess.Popen) -> None:
        process.wait()
        with self._lock:
            if self._proc is process:
                self._proc = None
                self._enabled = False
                self._stop_event.set()
        _stop_process(process)

    def _enable_subprocess(
        self, python: str, channel: int, ssh_host: str, ssh_port: int
    ) -> dict[str, Any]:
        process: subprocess.Popen | None = None
        try:
            self._prepare_linux(channel)
            process = subprocess.Popen(
                [
                    python,
                    "-u",
                    "-c",
                    _BT_SSH_SUBPROCESS_SCRIPT,
                    str(channel),
                    ssh_host,
                    str(ssh_port),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                bufsize=0,
                env={**os.environ, "LC_ALL": "C"},
            )
            _wait_process_ready(process)
            self._channel = channel
            self._ssh_host = ssh_host
            self._ssh_port = ssh_port
            self._stop_event = threading.Event()
            self._proc = process
            self._enabled = True
            threading.Thread(
                target=self._watch_process,
                args=(process,),
                name="gigi-bt-ssh-process",
                daemon=True,
            ).start()
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
            self._enabled = False
            self._proc = None
            self._stop_event.set()
            if process is not None:
                _stop_process(process)
            return self._result(
                False, f"Unable to start the RFCOMM SSH listener: {error}"
            )
        return self._result(
            True, f"SSH over Bluetooth enabled on RFCOMM channel {channel}."
        )

    def _result(self, success: bool, message: str) -> dict[str, Any]:
        name = _robot_name()
        shell_info = _BT_SHELL_MANAGER.get_status_fields(name)
        return {
            "status": "bt_ssh_result",
            "success": success,
            "enabled": self._enabled,
            "channel": self._channel,
            "bt_name": name,
            "bt_mac": _robot_mac(),
            "ssh_command": self._ssh_command(name) if self._enabled else "",
            "message": message,
            **shell_info,
        }

    def enable(
        self,
        channel: int = DEFAULT_BT_SSH_CHANNEL,
        ssh_host: str = "127.0.0.1",
        ssh_port: int = 22,
    ) -> dict[str, Any]:
        valid = (
            type(channel) is int
            and 2 <= channel <= 30
            and isinstance(ssh_host, str)
            and bool(ssh_host.strip())
            and not any(unicodedata.category(c).startswith("C") for c in ssh_host)
            and type(ssh_port) is int
            and 1 <= ssh_port <= 65535
        )
        with self._lock:
            if not valid:
                return self._result(
                    False,
                    "Use RFCOMM channel 2–30, a valid host, and TCP port 1–65535.",
                )
            if self._enabled:
                same = (channel, ssh_host, ssh_port) == (
                    self._channel,
                    self._ssh_host,
                    self._ssh_port,
                )
                return self._result(
                    same,
                    f"SSH over Bluetooth enabled on RFCOMM channel {self._channel}."
                    if same
                    else "Disable Bluetooth SSH before changing its configuration.",
                )
            if not (
                hasattr(socket, "AF_BLUETOOTH")
                and hasattr(socket, "BTPROTO_RFCOMM")
            ):
                if platform.system() == "Linux":
                    python = self._find_system_python()
                    if python is not None:
                        return self._enable_subprocess(
                            python, channel, ssh_host, ssh_port
                        )
                return self._result(False, "RFCOMM is unavailable on this platform.")

            listener: socket.socket | None = None
            try:
                self._prepare_linux(channel)
                listener = socket.socket(
                    socket.AF_BLUETOOTH,
                    socket.SOCK_STREAM,
                    socket.BTPROTO_RFCOMM,
                )
                try:
                    listener.bind(
                        (getattr(socket, "BDADDR_ANY", "00:00:00:00:00:00"), channel)
                    )
                except (OSError, ValueError):
                    listener.bind(("", channel))
                listener.listen(8)
                listener.settimeout(0.2)
                stop_event = threading.Event()
                self._channel = channel
                self._ssh_host = ssh_host
                self._ssh_port = ssh_port
                self._stop_event = stop_event
                self._listener = listener
                self._enabled = True
                threading.Thread(
                    target=self._accept_loop,
                    args=(listener, stop_event, ssh_host, ssh_port),
                    name="gigi-bt-ssh-listener",
                    daemon=True,
                ).start()
            except (OSError, RuntimeError, ValueError) as error:
                self._enabled = False
                self._listener = None
                self._stop_event.set()
                if listener is not None:
                    _close_socket(listener)
                return self._result(
                    False, f"Unable to start the RFCOMM SSH listener: {error}"
                )
            return self._result(
                True, f"SSH over Bluetooth enabled on RFCOMM channel {channel}."
            )

    def _forget_session(self, bridge: _StreamBridge) -> None:
        with self._lock:
            self._sessions.discard(bridge)

    def _connect_session(
        self,
        bridge: _StreamBridge,
        stop_event: threading.Event,
        host: str,
        port: int,
    ) -> None:
        try:
            addresses = socket.getaddrinfo(
                host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP
            )
            deadline = time.monotonic() + 3.0
            for family, kind, protocol, _, address in addresses:
                if stop_event.is_set() or time.monotonic() >= deadline:
                    break
                upstream = socket.socket(family, kind, protocol)
                if not bridge.attach(upstream):
                    return
                try:
                    upstream.settimeout(max(0.01, deadline - time.monotonic()))
                    upstream.connect(address)
                    upstream.settimeout(None)
                    if stop_event.is_set():
                        bridge.close()
                    else:
                        bridge.start()
                    return
                except OSError:
                    # A bridge owns its attached socket. Close this session
                    # rather than exposing an untracked replacement socket.
                    bridge.close()
                    return
        except (OSError, RuntimeError, UnicodeError):
            bridge.close()
            return
        bridge.close()

    def _accept_loop(
        self,
        listener: socket.socket,
        stop_event: threading.Event,
        host: str,
        port: int,
    ) -> None:
        try:
            while not stop_event.is_set():
                try:
                    client, _ = listener.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                client.settimeout(None)
                bridge = _StreamBridge(client, self._forget_session)
                with self._lock:
                    if stop_event.is_set() or self._listener is not listener:
                        bridge.close()
                        continue
                    self._sessions.add(bridge)
                try:
                    threading.Thread(
                        target=self._connect_session,
                        args=(bridge, stop_event, host, port),
                        name="gigi-bt-ssh-connect",
                        daemon=True,
                    ).start()
                except RuntimeError:
                    bridge.close()
        finally:
            with self._lock:
                if self._listener is listener:
                    self._enabled = False
                    self._listener = None
                    stop_event.set()
                    sessions = tuple(self._sessions)
                    self._sessions.clear()
                else:
                    sessions = ()
            _close_socket(listener)
            for bridge in sessions:
                bridge.close()

    def disable(self) -> dict[str, Any]:
        with self._lock:
            self._enabled = False
            self._stop_event.set()
            listener = self._listener
            self._listener = None
            process = self._proc
            self._proc = None
            sessions = tuple(self._sessions)
            self._sessions.clear()
            # Close while serialized with enable, but never join pipe threads.
            if listener is not None:
                _close_socket(listener)
            if process is not None:
                _stop_process(process)
            for bridge in sessions:
                bridge.close()
            _BT_SHELL_MANAGER.stop_command()
            return self._result(True, "SSH over Bluetooth disabled.")

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            name = _robot_name()
            shell_info = _BT_SHELL_MANAGER.get_status_fields(name)
            return {
                "enabled": self._enabled,
                "channel": self._channel,
                "active_sessions": len(self._sessions),
                "bt_name": name,
                "bt_mac": _robot_mac(),
                "ssh_command": self._ssh_command(name) if self._enabled else "",
                **shell_info,
            }


_ANSI_ESCAPE_RE = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")
_CWD_SENTINEL_PREFIX = "__GIGI_CWD__:"


def _default_shell_cwd() -> str:
    for candidate in (
        "/home/orangepi/Code/gigi",
        "/home/orangepi",
        str(Path(__file__).resolve().parents[3]),
        os.path.expanduser("~"),
    ):
        try:
            if candidate and os.path.isdir(candidate):
                return os.path.abspath(candidate)
        except OSError:
            continue
    try:
        return os.getcwd()
    except OSError:
        return "/"


class BluetoothShellManager:
    """Interactive browser terminal manager gated on Bluetooth SSH enablement."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._cwd = _default_shell_cwd()
        self._proc: subprocess.Popen | None = None
        self._current_command = ""

    def _home_dir(self) -> str:
        if os.path.isdir("/home/orangepi"):
            return "/home/orangepi"
        return os.path.expanduser("~")

    def format_prompt(self, host_name: str | None = None) -> str:
        host = (host_name or _robot_name() or "gigi").strip()
        cwd = self._cwd
        home = self._home_dir()
        if home and (cwd == home or cwd.startswith(home + os.sep)):
            short_cwd = "~" + cwd[len(home) :]
        else:
            short_cwd = cwd
        short_cwd = short_cwd.replace("\\", "/")
        return f"orangepi@{host}:{short_cwd}$"

    def get_status_fields(self, host_name: str | None = None) -> dict[str, Any]:
        with self._lock:
            running = self._proc is not None and self._proc.poll() is None
            return {
                "shell_cwd": self._cwd,
                "shell_prompt": self.format_prompt(host_name),
                "shell_running": running,
            }

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            name = _robot_name()
            return {
                "status": "bt_shell_status",
                "success": True,
                "enabled": _BT_SSH_MANAGER.enabled,
                "cwd": self._cwd,
                "prompt": self.format_prompt(name),
                "running": self._proc is not None and self._proc.poll() is None,
                "command": self._current_command,
            }

    def send_input(self, data: str) -> dict[str, Any]:
        if not _BT_SSH_MANAGER.enabled:
            return {
                "status": "bt_shell_input_result",
                "success": False,
                "message": "SSH over Bluetooth is disabled.",
            }
        with self._lock:
            proc = self._proc
            if proc is None or proc.poll() is not None or proc.stdin is None:
                return {
                    "status": "bt_shell_input_result",
                    "success": False,
                    "message": "No running terminal command is waiting for input.",
                }
            payload = data if data.endswith("\n") else data + "\n"
            try:
                proc.stdin.write(payload.encode("utf-8", errors="replace"))
                proc.stdin.flush()
                return {
                    "status": "bt_shell_input_result",
                    "success": True,
                    "message": "Sent input to running command.",
                }
            except OSError as error:
                return {
                    "status": "bt_shell_input_result",
                    "success": False,
                    "message": f"Failed to write to stdin: {error}",
                }

    def stop_command(self) -> dict[str, Any]:
        with self._lock:
            proc = self._proc
            self._proc = None
            self._current_command = ""
        if proc is None or proc.poll() is not None:
            return {
                "status": "bt_shell_stop_result",
                "success": True,
                "message": "No command was running.",
                "cwd": self._cwd,
                "prompt": self.format_prompt(),
            }
        try:
            if os.name == "posix":
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGINT)
                except OSError:
                    proc.terminate()
            else:
                proc.terminate()
            try:
                proc.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                if os.name == "posix":
                    try:
                        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                    except OSError:
                        proc.kill()
                else:
                    proc.kill()
                try:
                    proc.wait(timeout=0.5)
                except subprocess.TimeoutExpired:
                    pass
        except OSError:
            pass
        return {
            "status": "bt_shell_stop_result",
            "success": True,
            "message": "^C Interrupted running command.",
            "cwd": self._cwd,
            "prompt": self.format_prompt(),
        }

    def run_command(
        self,
        command: str,
        publish: Callable[[dict[str, Any]], None] | None = None,
        *,
        timeout: float = 300.0,
    ) -> dict[str, Any]:
        def _emit(payload: dict[str, Any]) -> dict[str, Any]:
            if publish is not None:
                try:
                    publish(payload)
                except Exception:
                    _LOG.debug("Failed to publish bt_shell payload", exc_info=True)
            return payload

        if not _BT_SSH_MANAGER.enabled:
            return _emit(
                {
                    "status": "bt_shell_result",
                    "success": False,
                    "returncode": -1,
                    "command": command if isinstance(command, str) else "",
                    "output": "",
                    "error": "SSH over Bluetooth is disabled. Enable SSH over Bluetooth first.",
                    "cwd": self._cwd,
                    "prompt": self.format_prompt(),
                }
            )

        if not isinstance(command, str) or not command.strip():
            return _emit(
                {
                    "status": "bt_shell_result",
                    "success": True,
                    "returncode": 0,
                    "command": "",
                    "output": "",
                    "cwd": self._cwd,
                    "prompt": self.format_prompt(),
                }
            )

        clean_cmd = command.strip()
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return _emit(
                    {
                        "status": "bt_shell_result",
                        "success": False,
                        "returncode": -1,
                        "command": clean_cmd,
                        "output": "",
                        "error": "Another command is still running. Press Stop (Ctrl+C) first.",
                        "cwd": self._cwd,
                        "prompt": self.format_prompt(),
                    }
                )
            cwd = self._cwd if os.path.isdir(self._cwd) else _default_shell_cwd()
            self._cwd = cwd
            prompt_before = self.format_prompt()

        _emit(
            {
                "status": "bt_shell_started",
                "command": clean_cmd,
                "cwd": cwd,
                "prompt": prompt_before,
            }
        )

        env = dict(os.environ)
        env["TERM"] = "dumb"
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["DEBIAN_FRONTEND"] = "noninteractive"
        env["PYTHONUNBUFFERED"] = "1"

        popen_kwargs: dict[str, Any] = {
            "cwd": cwd,
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "env": env,
            "bufsize": 0,
        }

        if os.name == "posix":
            popen_kwargs["start_new_session"] = True
            if hasattr(os, "geteuid") and os.geteuid() == 0:
                try:
                    import grp
                    import pwd

                    pw = pwd.getpwnam("orangepi")
                    env["HOME"] = pw.pw_dir
                    env["USER"] = "orangepi"
                    env["LOGNAME"] = "orangepi"
                    extra_gids = [
                        g.gr_gid
                        for g in grp.getgrall()
                        if "orangepi" in g.gr_mem or g.gr_gid == pw.pw_gid
                    ]
                    popen_kwargs["user"] = pw.pw_uid
                    popen_kwargs["group"] = pw.pw_gid
                    popen_kwargs["extra_groups"] = extra_gids
                except (ImportError, KeyError, OSError):
                    pass
            if os.path.isdir("/home/orangepi/miniforge3/bin"):
                env["PATH"] = (
                    "/home/orangepi/miniforge3/bin:/home/orangepi/.local/bin:"
                    + env.get(
                        "PATH",
                        "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
                    )
                )
            shell_bin = "/bin/bash" if os.path.exists("/bin/bash") else "/bin/sh"
            wrapped = (
                "sudo() { command sudo -n \"$@\" 2>/dev/null || "
                "printf 'orangepi\\n' | command sudo -S -p '' \"$@\"; }\n"
                f"{clean_cmd}\n"
                "__gigi_rc=$?\n"
                f"printf '\\n{_CWD_SENTINEL_PREFIX}%s:%d\\n' \"$PWD\" \"$__gigi_rc\"\n"
                "exit $__gigi_rc\n"
            )
            argv = [shell_bin, "-c", wrapped]
        else:
            wrapped = (
                f"{clean_cmd}\r\n"
                "set __gigi_rc=%ERRORLEVEL%\r\n"
                f"echo {_CWD_SENTINEL_PREFIX}%CD%:%__gigi_rc%\r\n"
                "exit /b %__gigi_rc%"
            )
            argv = ["cmd.exe", "/d", "/c", wrapped]

        process: subprocess.Popen | None = None
        output_lines: list[str] = []
        returncode = -1
        error_msg = ""

        try:
            process = subprocess.Popen(argv, **popen_kwargs)
            with self._lock:
                self._proc = process
                self._current_command = clean_cmd

            deadline = time.monotonic() + max(1.0, float(timeout))
            pending = bytearray()

            def _handle_line(raw_line: bytes) -> None:
                nonlocal returncode
                text = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                text = _ANSI_ESCAPE_RE.sub("", text)
                if _CWD_SENTINEL_PREFIX in text:
                    prefix, _, meta = text.partition(_CWD_SENTINEL_PREFIX)
                    if prefix.strip():
                        output_lines.append(prefix)
                        _emit(
                            {
                                "status": "bt_shell_output",
                                "command": clean_cmd,
                                "data": prefix + "\n",
                            }
                        )
                    new_cwd, sep, rc_str = meta.rpartition(":")
                    if sep and new_cwd and os.path.isdir(new_cwd):
                        with self._lock:
                            self._cwd = os.path.abspath(new_cwd)
                    try:
                        returncode = int(rc_str.strip())
                    except ValueError:
                        pass
                    return
                output_lines.append(text)
                _emit(
                    {
                        "status": "bt_shell_output",
                        "command": clean_cmd,
                        "data": text + "\n",
                    }
                )

            assert process.stdout is not None
            while True:
                if time.monotonic() >= deadline:
                    error_msg = f"Command timed out after {int(timeout)}s."
                    self.stop_command()
                    break
                chunk = process.stdout.read(1024)
                if not chunk:
                    break
                pending.extend(chunk)
                while b"\n" in pending:
                    line, _, rest = pending.partition(b"\n")
                    pending = bytearray(rest)
                    _handle_line(line)

            if pending:
                _handle_line(bytes(pending))

            proc_rc = process.wait(timeout=2.0)
            if returncode == -1:
                returncode = proc_rc if proc_rc is not None else 0
        except Exception as error:
            error_msg = str(error)
        finally:
            with self._lock:
                if self._proc is process:
                    self._proc = None
                    self._current_command = ""
            if process is not None:
                _stop_process(process)

        full_output = "\n".join(output_lines).strip("\n")
        result_payload: dict[str, Any] = {
            "status": "bt_shell_result",
            "success": returncode == 0 and not error_msg,
            "returncode": returncode,
            "command": clean_cmd,
            "output": full_output,
            "cwd": self._cwd,
            "prompt": self.format_prompt(),
        }
        if error_msg:
            result_payload["error"] = error_msg
        return _emit(result_payload)


_BT_SSH_MANAGER = BluetoothSSHManager()
_BT_SHELL_MANAGER = BluetoothShellManager()


def enable_bt_ssh(
    channel: int = DEFAULT_BT_SSH_CHANNEL,
    ssh_host: str = "127.0.0.1",
    ssh_port: int = 22,
) -> dict[str, Any]:
    return _BT_SSH_MANAGER.enable(channel, ssh_host, ssh_port)


def disable_bt_ssh() -> dict[str, Any]:
    return _BT_SSH_MANAGER.disable()


def get_bt_ssh_status() -> dict[str, Any]:
    return _BT_SSH_MANAGER.get_status()


def run_bt_shell_command(
    command: str,
    publish: Callable[[dict[str, Any]], None] | None = None,
    *,
    timeout: float = 300.0,
) -> dict[str, Any]:
    return _BT_SHELL_MANAGER.run_command(command, publish, timeout=timeout)


def send_bt_shell_input(data: str) -> dict[str, Any]:
    return _BT_SHELL_MANAGER.send_input(data)


def stop_bt_shell_command() -> dict[str, Any]:
    return _BT_SHELL_MANAGER.stop_command()


def get_bt_shell_status() -> dict[str, Any]:
    return _BT_SHELL_MANAGER.get_status()


def _startup_hotspot_shutdown() -> None:
    with _HOTSPOT_LOCK:
        _nmcli(
            "--wait",
            "0",
            "connection",
            "modify",
            HOTSPOT_CON_NAME,
            "connection.autoconnect",
            "no",
            timeout=0.15,
        )
        _remove_hotspot(timeout=0.15, asynchronous=True)


def _shutdown() -> None:
    # Avoid identity lookups and long-running subprocesses during interpreter exit.
    with _BT_SSH_MANAGER._lock:
        _BT_SSH_MANAGER._enabled = False
        _BT_SSH_MANAGER._stop_event.set()
        listener = _BT_SSH_MANAGER._listener
        _BT_SSH_MANAGER._listener = None
        process = _BT_SSH_MANAGER._proc
        _BT_SSH_MANAGER._proc = None
        sessions = tuple(_BT_SSH_MANAGER._sessions)
        _BT_SSH_MANAGER._sessions.clear()
    if listener is not None:
        _close_socket(listener)
    if process is not None:
        _stop_process(process)
    for bridge in sessions:
        bridge.close()
    with _BT_SHELL_MANAGER._lock:
        shell_proc = _BT_SHELL_MANAGER._proc
        _BT_SHELL_MANAGER._proc = None
        _BT_SHELL_MANAGER._current_command = ""
    if shell_proc is not None:
        _stop_process(shell_proc)


_startup_hotspot_shutdown()
atexit.register(_shutdown)


def _tcp_pair(timeout: float) -> tuple[socket.socket, socket.socket]:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(timeout)
        client = socket.create_connection(listener.getsockname(), timeout=timeout)
        try:
            server, _ = listener.accept()
        except BaseException:
            _close_socket(client)
            raise
        return client, server


def _receive_exact(connection: socket.socket, length: int, deadline: float) -> bytes:
    chunks: list[bytes] = []
    remaining = length
    while remaining:
        timeout = deadline - time.monotonic()
        if timeout <= 0:
            raise TimeoutError("Micro-probe deadline exceeded.")
        connection.settimeout(timeout)
        chunk = connection.recv(remaining)
        if not chunk:
            raise RuntimeError("Unexpected EOF during stream-bridging probe.")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _micro_probe(max_steps: int) -> None:
    deadline = time.monotonic() + 1.0
    if _BT_SSH_MANAGER.enabled:
        raise RuntimeError("Bluetooth SSH must be disabled at startup.")
    with _HOTSPOT_LOCK:
        if _hotspot_status_unlocked(timeout=0.1)["active"]:
            raise RuntimeError("Gigi hotspot remains active after startup shutdown.")

    sockets: list[socket.socket] = []
    bridge: _StreamBridge | None = None
    try:
        left, left_bridge = _tcp_pair(0.2)
        sockets.extend((left, left_bridge))
        right, right_bridge = _tcp_pair(0.2)
        sockets.extend((right, right_bridge))
        left_bridge.settimeout(None)
        right_bridge.settimeout(None)
        closed = threading.Event()
        bridge = _StreamBridge(left_bridge, lambda _: closed.set())
        if not bridge.attach(right_bridge):
            raise RuntimeError("Could not attach probe sockets.")
        bridge.start()

        for step in range(max_steps):
            forward = f"gigi-forward-{step}\x00".encode()
            reverse = f"gigi-reverse-{step}\xff".encode("latin-1")
            left.settimeout(max(0.001, deadline - time.monotonic()))
            right.settimeout(max(0.001, deadline - time.monotonic()))
            left.sendall(forward)
            right.sendall(reverse)
            if _receive_exact(right, len(forward), deadline) != forward:
                raise RuntimeError("Forward stream data mismatch.")
            if _receive_exact(left, len(reverse), deadline) != reverse:
                raise RuntimeError("Reverse stream data mismatch.")

        left.shutdown(socket.SHUT_WR)
        if _receive_exact(right, 0, deadline) != b"":
            raise RuntimeError("Invalid empty receive.")
        right.settimeout(max(0.001, deadline - time.monotonic()))
        if right.recv(1) != b"":
            raise RuntimeError("Forward EOF was not propagated.")
        final_payload = b"reverse-after-forward-eof"
        right.sendall(final_payload)
        if _receive_exact(left, len(final_payload), deadline) != final_payload:
            raise RuntimeError("Half-close discarded reverse traffic.")
        right.shutdown(socket.SHUT_WR)
        left.settimeout(max(0.001, deadline - time.monotonic()))
        if left.recv(1) != b"":
            raise RuntimeError("Reverse EOF was not propagated.")
        if not closed.wait(max(0.0, deadline - time.monotonic())):
            raise RuntimeError("Bridge did not close cleanly.")
    finally:
        if bridge is not None:
            bridge.close()
        for connection in sockets:
            _close_socket(connection)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--max-steps",
        type=int,
        default=5,
        help="Number of bidirectional TCP bridging rounds (1–10000; default: 5).",
    )
    arguments = parser.parse_args(argv)
    if not 1 <= arguments.max_steps <= 10000:
        parser.error("--max-steps must be between 1 and 10000.")
    try:
        _micro_probe(arguments.max_steps)
    except (OSError, RuntimeError) as error:
        print(f"Remote-access probe failed: {error}", file=sys.stderr)
        return 1
    print(
        "Startup access disabled; "
        f"{arguments.max_steps} bidirectional TCP bridging rounds verified."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
