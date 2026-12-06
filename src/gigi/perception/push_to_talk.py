"""
Push-to-talk foot pedal.

LIMA uses a USB foot pedal (PCsensor / iKKEGOL "FootSwitch") so students who need
time to think are not cut off or re-prompted: the robot only uses the microphone
while the pedal is held down, and waits patiently while it is up.

The pedal is a plain USB keyboard. Whatever key it was programmed to send (with
the Windows FootSwitch / ElfKey app; the setting is stored in the pedal), it
reports "key down" when pressed and "key up" when released. On the robot we read
it with python-evdev and *grab* the device, so that key never reaches the desktop
or the face window. Any key from the pedal counts, so its exact key does not
matter; it must be set to a single key (not a text string or macro), because
strings and macros press and release instantly.

Settings (core/config.py, environment variables):
    GIGI_PUSH_TO_TALK   auto (default): use the pedal if one is plugged in
                        on:  same, but warn loudly if no pedal is found
                        off: never use it
    GIGI_PTT_DEVICE     name fragment or /dev/input/... path of the pedal
                        (default matches "FootSwitch" and "PCsensor")

Without a pedal (or on Windows/macOS, or in the virtual robot), ``open_pedal``
returns None and hearing behaves exactly as before.
"""

from __future__ import annotations

import sys
import threading
import time
from typing import Callable, Iterable, Optional

DEFAULT_NAME_MATCH = ("footswitch", "pcsensor")


class PushToTalk:
    """Pressed/released state of a push-to-talk switch (thread-safe)."""

    def __init__(self, name: str = "pedal"):
        self.name = name
        self._pressed = False
        self._available = True
        self._cond = threading.Condition()
        self.last_press_time: Optional[float] = None
        self.last_release_time: Optional[float] = None

    # -- state -----------------------------------------------------------
    @property
    def available(self) -> bool:
        return self._available

    @property
    def pressed(self) -> bool:
        return self._available and self._pressed

    def set_pressed(self, pressed: bool) -> None:
        """Record a press/release (called by the reader thread; tests and the virtual robot call it too)."""
        with self._cond:
            if pressed == self._pressed:
                return
            self._pressed = pressed
            if pressed:
                self.last_press_time = time.time()
            else:
                self.last_release_time = time.time()
            self._cond.notify_all()

    def mark_unavailable(self) -> None:
        """The pedal was unplugged; hearing goes back to normal (voice-activity) listening."""
        with self._cond:
            self._available = False
            self._pressed = False
            self._cond.notify_all()

    def pressed_since(self, t: float) -> bool:
        """True if the pedal is held now or was pressed at or after time ``t``."""
        return self.pressed or (self.last_press_time is not None and self.last_press_time >= t)

    # -- waiting ---------------------------------------------------------
    def wait_for(self, pressed: bool, timeout: Optional[float] = None,
                 stop_check: Optional[Callable[[], bool]] = None, poll: float = 0.1) -> bool:
        """
        Block until the pedal is pressed (or released). Returns True when that
        happened, False on timeout, when ``stop_check()`` returns True, or when the
        pedal disappears.
        """
        deadline = None if timeout is None else time.time() + timeout
        with self._cond:
            while True:
                if not self._available:
                    return False
                if self._pressed == pressed:
                    return True
                if stop_check is not None and stop_check():
                    return False
                remaining = poll if deadline is None else min(poll, deadline - time.time())
                if remaining <= 0:
                    return False
                self._cond.wait(remaining)

    def close(self) -> None:
        pass


class EvdevPushToTalk(PushToTalk):
    """Reads a USB pedal through Linux evdev (needs read access to /dev/input/event*)."""

    def __init__(self, devices: list, grab: bool = True):
        super().__init__(name=", ".join(sorted({d.name for d in devices})))
        self._devices = devices
        self._held: set[tuple[str, int]] = set()
        self._stop = threading.Event()
        for dev in devices:
            if grab:
                try:
                    dev.grab()  # keep the pedal's key away from the desktop and the face window
                except OSError as e:
                    print(f"[PushToTalk] Could not grab {dev.path} ({e}); its key may also reach the desktop.")
        self._thread = threading.Thread(target=self._read_loop, name="push-to-talk", daemon=True)
        self._thread.start()

    def _read_loop(self) -> None:
        import select

        from evdev import ecodes

        fds = {dev.fd: dev for dev in self._devices}
        while not self._stop.is_set():
            try:
                ready, _, _ = select.select(list(fds), [], [], 0.5)
                for fd in ready:
                    dev = fds[fd]
                    for event in dev.read():
                        if event.type != ecodes.EV_KEY:
                            continue
                        key = (dev.path, event.code)
                        if event.value == 1:      # down (2 = auto-repeat, ignored)
                            self._held.add(key)
                        elif event.value == 0:    # up
                            self._held.discard(key)
                        self.set_pressed(bool(self._held))
            except (OSError, ValueError) as e:
                print(f"[PushToTalk] Pedal disconnected ({e}). Listening without the pedal.")
                self.mark_unavailable()
                return

    def close(self) -> None:
        self._stop.set()
        for dev in self._devices:
            try:
                dev.ungrab()
            except Exception:
                pass
            try:
                dev.close()
            except Exception:
                pass


def find_pedal_devices(match: str | Iterable[str] | None = None) -> list:
    """evdev devices whose name (or path) matches the pedal; [] when evdev is missing."""
    try:
        import evdev
        from evdev import ecodes
    except ImportError:
        return []
    if match is None or match == "":
        fragments = DEFAULT_NAME_MATCH
    elif isinstance(match, str):
        fragments = (match.lower(),)
    else:
        fragments = tuple(m.lower() for m in match)
    found = []
    for path in evdev.list_devices():
        try:
            dev = evdev.InputDevice(path)
        except OSError:
            continue  # no permission (add the user to the "input" group) or device went away
        name = (dev.name or "").lower()
        if any(f in name or f == path.lower() for f in fragments) and ecodes.EV_KEY in dev.capabilities():
            found.append(dev)
        else:
            dev.close()
    return found


def open_pedal(mode: str = "auto", match: str | None = None) -> Optional[PushToTalk]:
    """
    The connected pedal, or None. ``mode`` is the GIGI_PUSH_TO_TALK setting
    (auto | on | off).
    """
    mode = (mode or "auto").strip().lower()
    if mode in ("off", "0", "false", "no"):
        return None
    if not sys.platform.startswith("linux"):
        if mode in ("on", "1", "true", "yes"):
            print("[PushToTalk] Push-to-talk needs Linux (evdev); listening without the pedal.")
        return None
    devices = find_pedal_devices(match)
    if not devices:
        if mode in ("on", "1", "true", "yes"):
            print("[PushToTalk] WARNING: push-to-talk is on but no foot pedal was found "
                  "(is it plugged in, is python-evdev installed, is the user in the 'input' group?). "
                  "Listening without the pedal.")
        return None
    pedal = EvdevPushToTalk(devices)
    print(f"[PushToTalk] Foot pedal ready: {pedal.name}. The microphone is used only while it is held down.")
    return pedal
