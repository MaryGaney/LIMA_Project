"""
The robot-hosted LIMA web page, switched on from the Gigi app (daemon command ``lima_web``).

Phones cannot use the robot's Bluetooth link (iPhones not at all), so students who
want to type, and Peer Mentors or staff who log in, use the LIMA web app served by
the robot on its Wi-Fi network: http://<robot-ip>:5080/student and /login.

Like the professor's hotspot and Bluetooth SSH, it is off after every boot and only
runs once someone connected over Bluetooth turns it on. While it runs, a watcher
starts check-ins that students begin from their phones: the daemon accepts only one
app connection at a time, so the web app cannot send its own ``run`` command while
the Gigi app is connected. The watcher hands pending sessions to the daemon's normal
``run mentor_checkin_<id>`` path instead.

Known gaps (see CLAUDE.md): plain HTTP on the local network and local passwords,
not IU SSO; the student page trusts the typed name.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

from gigi.core.config import PROJECT_ROOT

DEFAULT_PORT = int(os.environ.get("LIMA_WEB_PORT", "5080"))
# Set for the web app process: pending sessions are started by the watcher, not over TCP.
WATCHER_ENV = "LIMA_DAEMON_STARTS_PENDING"


class LimaWebService:
    def __init__(self, start_checkin: Callable[[str], bool], is_busy: Callable[[], bool],
                 port: int = DEFAULT_PORT, store_factory: Callable[[], Any] | None = None,
                 popen: Callable[..., Any] = subprocess.Popen, poll: float = 1.0):
        self.start_checkin, self.is_busy = start_checkin, is_busy
        self.port, self.poll, self._popen = port, poll, popen
        self._store_factory = store_factory
        self._proc = None
        self._watcher: threading.Thread | None = None
        self._stop = threading.Event()
        self._launched: set[int] = set()
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _store(self):
        if self._store_factory:
            return self._store_factory()
        from gigi.mentor.store import MentorStore
        return MentorStore()

    def status(self, ip: str | None = None) -> dict[str, Any]:
        base = f"http://{ip}:{self.port}" if ip and self.running else None
        try:
            has_admin = any(u["role"] == "admin" and u["active"] for u in self._store().list_staff())
        except Exception:
            has_admin = False
        return {
            "status": "lima_web", "running": self.running, "port": self.port, "ip": ip,
            "student_url": f"{base}/student" if base else None,
            "staff_url": f"{base}/login" if base else None,
            "has_admin": has_admin,
            "message": (f"LIMA web page is on at {base}/student (phones must be on the same Wi-Fi)." if base
                        else "LIMA web page is on, but the robot has no Wi-Fi address yet." if self.running
                        else "LIMA web page is off."),
        }

    def start(self, ip: str | None = None) -> dict[str, Any]:
        with self._lock:
            if not self.running:
                src = str(Path(PROJECT_ROOT) / "src")
                env = dict(os.environ)
                env["PYTHONPATH"] = src + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
                env[WATCHER_ENV] = "1"
                self._proc = self._popen(
                    [sys.executable, "-m", "gigi.cli", "lima", "--host", "0.0.0.0", "--port", str(self.port)],
                    cwd=str(PROJECT_ROOT), env=env)
                self._stop.clear()
                self._watcher = threading.Thread(target=self._watch, name="lima-web-watcher", daemon=True)
                self._watcher.start()
        return self.status(ip)

    def stop(self) -> dict[str, Any]:
        with self._lock:
            self._stop.set()
            if self.running:
                self._proc.terminate()
                try:
                    self._proc.wait(timeout=5)
                except Exception:
                    self._proc.kill()
            self._proc = None
        return self.status()

    # ------------------------------------------------------------------
    def check_pending(self) -> int | None:
        """Start the oldest waiting web check-in if the robot is free. Returns its session id."""
        if self.is_busy():
            return None
        store = self._store()
        if hasattr(store, "has_active_session") and store.has_active_session():
            return None  # a student is already talking with LIMA (e.g. walked up and used the pedal)
        pending = store.next_pending_session()
        if not pending or pending["id"] in self._launched:
            return None
        self._launched.add(pending["id"])
        print(f"[LIMA web] Starting check-in '{pending['flow']}' requested from the web page.")
        return pending["id"] if self.start_checkin(pending["flow"]) else None

    def _watch(self) -> None:
        while not self._stop.wait(self.poll):
            try:
                self.check_pending()
            except Exception as e:
                print(f"[LIMA web] Watcher error: {e}")
                time.sleep(5)
