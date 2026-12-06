from __future__ import annotations

import argparse
import copy
import dataclasses
import importlib
import json
import logging
import math
import os
import re
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

"""
Gigi's autonomous Seat-4 One Night Ultimate Werewolf activity.

Both embedded and HTTP play use the installed gigi_werewolf_player backend.
Hardware, live perception, and live listening are opt-in outside robot deployments.
"""

LOGGER = logging.getLogger(__name__)
GAME_ANALYSIS = Path(
    r"C:\Users\gorengor\Goren\IUB\Research\WerewolfRobot\Code\GameAnalysis"
)
DEFAULT_ROOM = "GIGI-STUDY"
DEFAULT_ROLE = "Troublemaker"
DEFAULT_CONDITION = "C3_Social_VLA_Fun_Gigi_Peer"
ROLE_CHOICES = ("Troublemaker", "Robber", "Seer", "Werewolf")
CONDITION_CHOICES = (
    "C1_Passive_App_Baseline",
    "C2_Task_Only_Gigi_Peer",
    DEFAULT_CONDITION,
)


def _bootstrap_paths() -> None:
    if GAME_ANALYSIS.is_dir() and str(GAME_ANALYSIS) not in sys.path:
        sys.path.insert(0, str(GAME_ANALYSIS))
    for parent in Path(__file__).resolve().parents:
        if (parent / "gigi" / "activities" / "base.py").is_file():
            if str(parent) not in sys.path:
                sys.path.insert(0, str(parent))
            break


_bootstrap_paths()

try:
    from gigi.activities.base import BaseActivity
except ModuleNotFoundError as exc:
    if exc.name not in {"gigi", "gigi.activities", "gigi.activities.base"}:
        raise

    class BaseActivity:
        """Standalone lifecycle implementation for desktop probes."""

        def __init__(self, name: str, robot: Any = None) -> None:
            self.name = name
            self.robot = robot
            self.running = False

        def start(self) -> None:
            self.running = True

        def stop(self) -> None:
            self.running = False


try:
    from gigi.core.robot import GigiRobot
except ModuleNotFoundError as exc:
    if exc.name not in {"gigi", "gigi.core", "gigi.core.robot"}:
        raise
    GigiRobot = None  # type: ignore[assignment,misc]

try:
    from gigi.core.daemon import scan_files
except ModuleNotFoundError as exc:
    if exc.name not in {"gigi", "gigi.core", "gigi.core.daemon"}:
        raise
    scan_files = None  # type: ignore[assignment]

robot_config: Any = None
for _config_module in ("gigi.config", "gigi.core.config", "gigi.robot_config"):
    try:
        robot_config = importlib.import_module(_config_module)
        break
    except ModuleNotFoundError as exc:
        if exc.name != _config_module and not _config_module.startswith(
            f"{exc.name}."
        ):
            raise

HAS_FACE: bool = bool(getattr(robot_config, "HAS_FACE", True))
IS_ROBOT: bool = bool(getattr(robot_config, "IS_ROBOT", False))
BRIDGE_IMPORT_ERROR: str | None = None

try:
    from gigi_werewolf_player import (
        ACTIVE_ROLES,
        CONDITIONS,
        GAZE_COORDINATES,
        GAZE_DEGREES,
        GIGI_SEAT,
        HUMAN_SEATS,
        GigiHardwareAdapter,
        GigiNightActionPolicy,
        GigiWerewolfPeerAgent,
        HumanObservation,
        ObservationSource,
        SocialVLAActionRecord,
        SocialVLABridge,
        WerewolfServerClient,
        discover_observation_file,
        write_atomic,
    )
except ImportError as exc:
    BRIDGE_IMPORT_ERROR = f"{type(exc).__name__}: {exc}"
    ACTIVE_ROLES = ROLE_CHOICES
    CONDITIONS = CONDITION_CHOICES
    GIGI_SEAT = 4
    HUMAN_SEATS = (0, 1, 2, 3)
    GAZE_COORDINATES = (-0.72, -0.24, 0.24, 0.72)
    GAZE_DEGREES = {}
    GigiHardwareAdapter = None
    GigiNightActionPolicy = None
    GigiWerewolfPeerAgent = None
    HumanObservation = None
    ObservationSource = None
    SocialVLAActionRecord = None
    SocialVLABridge = None
    WerewolfServerClient = None
    discover_observation_file = None
    write_atomic = None


def _number(value: Any, default: float = 0.0) -> float:
    try:
        result = float(value)
    except (ValueError, TypeError, OverflowError):
        return default
    return result if math.isfinite(result) else default


def _unit(value: Any, default: float = 0.0) -> float:
    return min(1.0, max(0.0, _number(value, default)))


def _field(value: Any, name: str, default: Any = None) -> Any:
    return value.get(name, default) if isinstance(value, Mapping) else getattr(
        value, name, default
    )


def _seat(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    match = re.fullmatch(r"(?:seat[\s_-]*)?([0-4])", str(value).strip(), re.I)
    return int(match.group(1)) if match else None


def _jsonable(value: Any, depth: int = 0) -> Any:
    if depth > 16:
        return "<maximum serialization depth>"
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Path):
        return str(value)
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {
            field.name: _jsonable(getattr(value, field.name), depth + 1)
            for field in dataclasses.fields(value)
        }
    if isinstance(value, Mapping):
        return {str(k): _jsonable(v, depth + 1) for k, v in value.items()}
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return [_jsonable(item, depth + 1) for item in value]
    return repr(value)


def _write_json(path: str, payload: Mapping[str, Any]) -> None:
    target = Path(path).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary = handle.name
            json.dump(_jsonable(payload), handle, indent=2, allow_nan=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
        temporary = None
    finally:
        if temporary is not None:
            Path(temporary).unlink(missing_ok=True)


def _attempt(label: str, function: Callable[[], Any], errors: list[str]) -> None:
    try:
        function()
    except Exception as exc:
        message = f"{label}: {type(exc).__name__}: {exc}"
        errors.append(message)
        LOGGER.warning("%s", message)


def _cleanup_robot(robot: Any, errors: list[str]) -> None:
    """Independent finally blocks ensure all hardware cleanup is attempted."""
    if robot is None:
        return
    try:
        vision = getattr(robot, "vision", None)
        if vision is not None and callable(getattr(vision, "stop_vision", None)):
            _attempt("stop_vision", vision.stop_vision, errors)
    finally:
        try:
            stop_character = getattr(robot, "stop_character", None)
            if callable(stop_character):
                _attempt("stop_character", stop_character, errors)
        finally:
            movement = getattr(robot, "movement", None)
            release = getattr(movement, "release", None)
            if callable(release):
                _attempt("movement.release", release, errors)


@contextmanager
def _guard_robot_face(
    robot: Any, consent: bool, stop_event: threading.Event
):
    """Guard expression dispatch without changing the bridge's motor trajectory.

    The bridge retains the actual robot instance. Its normalized, minimum-jerk
    motor commands are not converted, regenerated, or replaced here.
    """
    if robot is None:
        yield
        return

    run_character = getattr(robot, "run_character", None)
    if not callable(run_character):
        yield
        return

    attributes = getattr(robot, "__dict__", {})
    had_instance_attribute = "run_character" in attributes
    previous_attribute = attributes.get("run_character")

    def guarded_run_character(*args: Any, **kwargs: Any) -> Any:
        if not consent or stop_event.is_set():
            return None
        if not HAS_FACE or getattr(robot, "face", None) is None:
            # run_character's expression arguments are viseme_data, face_data,
            # and movement_data. Handle positional and keyword face dispatch.
            if len(args) >= 2:
                positional = list(args)
                positional[1] = None
                args = tuple(positional)
                kwargs.pop("face_data", None)
            else:
                kwargs["face_data"] = None
        return run_character(*args, **kwargs)

    # Fail explicitly if the robot cannot be guarded, rather than sending face
    # commands to a face-less robot.
    setattr(robot, "run_character", guarded_run_character)
    try:
        yield
    finally:
        if had_instance_attribute:
            setattr(robot, "run_character", previous_attribute)
        else:
            delattr(robot, "run_character")


_ObservationBase: Any = ObservationSource if ObservationSource is not None else object


class GigiLiveObservationSource(_ObservationBase):
    """Blend identifiable live evidence into the bridge's four observations.

    Anonymous faces and unidentified speech do not get assigned arbitrary seats.
    Missing, invalid, or unmatched evidence preserves the baseline observation.
    """

    def __init__(
        self,
        data_path: Any,
        robot: Any = None,
        *,
        seed: int = 2026,
        bridge: Any = None,
        consent: bool = True,
        identity_to_seat: Mapping[str, int] | None = None,
    ) -> None:
        if ObservationSource is None:
            raise RuntimeError(
                f"ObservationSource is unavailable: {BRIDGE_IMPORT_ERROR}"
            )
        super().__init__(data_path, seed, bridge=bridge)
        self.robot = robot
        self.consent = consent
        self.identity_to_seat = dict(identity_to_seat or {})
        self._seen_transcripts: dict[str, float] = {}
        self._last_speech: dict[int, float] = {}
        self._lock = threading.RLock()

    def _identity_seat(self, record: Any) -> int | None:
        for key in ("seat", "seat_id", "player_seat"):
            seat = _seat(_field(record, key))
            if seat in HUMAN_SEATS:
                return seat
        for key in ("identity", "name", "speaker", "person_id"):
            identity = _field(record, key)
            if identity is None:
                continue
            mapped = self.identity_to_seat.get(str(identity))
            seat = _seat(mapped) if mapped is not None else _seat(identity)
            if seat in HUMAN_SEATS:
                return seat
        if isinstance(record, (str, int)):
            seat = _seat(record)
            if seat in HUMAN_SEATS:
                return seat
        return None

    @staticmethod
    def _face_records(raw: Any) -> list[Any]:
        if isinstance(raw, Mapping):
            if "faces" in raw or "face_data" in raw:
                return GigiLiveObservationSource._face_records(
                    raw.get("faces", raw.get("face_data"))
                )
            if any(
                key in raw
                for key in ("seat", "seat_id", "smile", "bbox", "emotions")
            ):
                return [raw]
            records: list[Any] = []
            for identity, record in raw.items():
                if isinstance(record, Mapping):
                    record = dict(record)
                    record.setdefault("identity", identity)
                records.append(record)
            return records
        if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
            return list(raw)
        return []

    def _faces(self) -> list[Any]:
        vision = getattr(self.robot, "vision", None)
        if vision is None:
            return []
        get_last_data = getattr(vision, "get_last_data", None)
        if callable(get_last_data):
            try:
                records = self._face_records(get_last_data())
                if records:
                    return records
            except Exception as exc:
                LOGGER.debug("Live vision cache unavailable: %s", exc)
        cache = getattr(vision, "face_cache", None)
        get_faces = getattr(cache, "get_all_faces", None)
        return self._face_records(get_faces()) if callable(get_faces) else []

    def _speech(self, now: float) -> None:
        hearing = getattr(self.robot, "hearing", None)
        texts = getattr(hearing, "texts", ()) if hearing is not None else ()
        if isinstance(texts, str):
            texts = [texts]
        elif isinstance(texts, Mapping):
            texts = list(texts.values())
        elif not isinstance(texts, Sequence):
            texts = []
        speaker = getattr(self.robot, "current_speaker", None)
        for item in list(texts)[-32:]:
            text = item if isinstance(item, str) else _field(item, "text", "")
            if not isinstance(text, str) or not text.strip():
                continue
            seat = self._identity_seat(item)
            if seat is None:
                seat = self._identity_seat(speaker)
            key = f"{seat}:{text.strip()}"
            if key not in self._seen_transcripts:
                self._seen_transcripts[key] = now
                if seat in HUMAN_SEATS:
                    self._last_speech[seat] = now
        # Keep transcripts still in the hearing cache marked as seen, so old
        # cached text cannot repeatedly become new speech activity.
        current_keys: set[str] = set()
        for item in list(texts)[-32:]:
            text = item if isinstance(item, str) else _field(item, "text", "")
            if not isinstance(text, str) or not text.strip():
                continue
            seat = self._identity_seat(item)
            if seat is None:
                seat = self._identity_seat(speaker)
            current_keys.add(f"{seat}:{text.strip()}")
        self._seen_transcripts = {
            key: stamp
            for key, stamp in self._seen_transcripts.items()
            if key in current_keys or now - stamp < 120.0
        }

    @staticmethod
    def _updated_observation(
        observation: Any, evidence: Mapping[str, Any]
    ) -> Any:
        """Retain the backend's observation type and all non-live fields."""
        updates: dict[str, Any] = {}
        for name, value in evidence.items():
            baseline = _field(observation, name)
            if baseline is None:
                continue
            if name in {
                "participation", "speech_activity", "speaking", "engagement"
            }:
                value = max(_unit(baseline), _unit(value))
            elif name in {"offset", "head_offset", "gaze_offset"}:
                value = _number(value, _number(baseline))
            else:
                value = _unit(value, _unit(baseline))
            updates[name] = value
        if not updates:
            return observation
        if dataclasses.is_dataclass(observation):
            init_fields = {
                field.name
                for field in dataclasses.fields(observation)
                if field.init
            }
            return dataclasses.replace(
                observation,
                **{key: value for key, value in updates.items() if key in init_fields},
            )
        replacement = copy.copy(observation)
        for name, value in updates.items():
            setattr(replacement, name, value)
        return replacement

    def sample(self, step: int) -> Any:
        with self._lock:
            base_obs = super().sample(step)
            if self.robot is None or not self.consent:
                return base_obs

            evidence: dict[int, dict[str, Any]] = {
                seat: {} for seat in HUMAN_SEATS
            }
            now = time.monotonic()
            try:
                for face in self._faces():
                    seat = self._identity_seat(face)
                    if seat not in evidence:
                        continue
                    emotions = _field(face, "emotions", {})
                    smile = _field(face, "smile", _field(emotions, "happy"))
                    offset = _field(
                        face, "offset",
                        _field(face, "head_offset", _field(face, "gaze_offset")),
                    )
                    engagement = _field(
                        face, "engagement", _field(face, "attention")
                    )
                    if smile is not None:
                        evidence[seat]["smile"] = smile
                    if offset is not None:
                        for name in ("offset", "head_offset", "gaze_offset"):
                            evidence[seat][name] = offset
                    if engagement is not None:
                        evidence[seat]["engagement"] = engagement
            except Exception as exc:
                LOGGER.warning("Live vision unavailable: %s", exc)

            try:
                self._speech(now)
                for seat, stamp in self._last_speech.items():
                    strength = max(0.0, 1.0 - (now - stamp) / 30.0)
                    if strength > 0.0:
                        evidence[seat].update(
                            participation=strength,
                            speech_activity=strength,
                            speaking=strength,
                            engagement=0.5 + strength * 0.5,
                        )
            except Exception as exc:
                LOGGER.warning("Live speech activity unavailable: %s", exc)

            blended = []
            for observation in base_obs:
                seat = self._identity_seat(observation)
                try:
                    blended.append(
                        self._updated_observation(
                            observation, evidence.get(seat, {})
                        )
                    )
                except Exception as exc:
                    LOGGER.warning("Live observation blending failed: %s", exc)
                    blended.append(observation)
            return tuple(blended) if isinstance(base_obs, tuple) else blended


def _listen(
    robot: Any, consent: bool, timeout: float, stop_event: threading.Event
) -> str | None:
    if robot is None or not consent or stop_event.is_set():
        return None
    listen = getattr(robot, "listen_fluid", None)
    if not callable(listen):
        return None
    response = listen(timeout=timeout, silence_duration=2.0)
    if stop_event.is_set():
        return None
    if isinstance(response, str):
        text = response.strip()
    else:
        candidate = _field(response, "text", "")
        text = candidate.strip() if isinstance(candidate, str) else ""
    return text or None


def play_werewolf_peer(
    robot: Any = None,
    server_url: str | None = None,
    room_code: str = DEFAULT_ROOM,
    gigi_role: str = DEFAULT_ROLE,
    condition: str = DEFAULT_CONDITION,
    max_steps: int | None = None,
    use_live_vlm: bool = False,
    participant_consent: bool = True,
    output_json: str | None = None,
    *,
    connect_gigi_hardware: bool = False,
    listen_live: bool | None = None,
    listen_timeout: float = 2.5,
    stop_event: threading.Event | None = None,
) -> dict[str, Any]:
    if max_steps is None:
        raw_steps = os.environ.get("GIGI_WEREWOLF_MAX_STEPS", "10")
        try:
            max_steps = int(raw_steps)
        except ValueError as exc:
            raise ValueError("GIGI_WEREWOLF_MAX_STEPS must be an integer") from exc
    if isinstance(max_steps, bool) or not isinstance(max_steps, int) or max_steps < 0:
        raise ValueError("max_steps must be a non-negative integer")
    if gigi_role not in ROLE_CHOICES:
        raise ValueError(f"Unsupported Gigi role: {gigi_role!r}")
    if condition not in CONDITION_CHOICES:
        raise ValueError(f"Unsupported condition: {condition!r}")
    if not isinstance(room_code, str) or not room_code.strip():
        raise ValueError("room_code must be a nonempty string")
    if not isinstance(participant_consent, bool) or not isinstance(use_live_vlm, bool):
        raise TypeError("participant_consent and use_live_vlm must be booleans")
    if not isinstance(connect_gigi_hardware, bool):
        raise TypeError("connect_gigi_hardware must be a boolean")
    if listen_live is not None and not isinstance(listen_live, bool):
        raise TypeError("listen_live must be a boolean or None")
    if output_json is not None and (
        not isinstance(output_json, str) or not output_json.strip()
    ):
        raise ValueError("output_json must be a nonempty path string")
    if isinstance(listen_timeout, bool):
        raise ValueError("listen_timeout must be finite and positive")
    listen_timeout = _number(listen_timeout, float("nan"))
    if not math.isfinite(listen_timeout) or listen_timeout <= 0:
        raise ValueError("listen_timeout must be finite and positive")

    if server_url is None or server_url == "":
        server_url = os.environ.get("GIGI_WEREWOLF_SERVER_URL", "embedded")
    if not isinstance(server_url, str):
        raise TypeError("server_url must be a string")
    server_url = server_url.strip()
    if server_url.lower() == "embedded":
        server_url = "embedded"
    elif not server_url.lower().startswith(("http://", "https://")):
        raise ValueError("server_url must be 'embedded' or an HTTP(S) URL")

    if listen_live is None:
        listen_live = os.environ.get("GIGI_WEREWOLF_LISTEN", "0") == "1"
    cancellation = stop_event if stop_event is not None else threading.Event()
    cleanup_errors: list[str] = []
    started = time.monotonic()
    result: dict[str, Any] = {
        "activity": "werewolf_peer",
        "seat": GIGI_SEAT,
        "room_code": room_code,
        "gigi_role": gigi_role,
        "condition": condition,
        "max_steps": max_steps,
        "participant_consent": participant_consent,
        "use_live_vlm": use_live_vlm,
        "backend": "embedded" if server_url == "embedded" else "external",
        "live_transcripts": [],
    }
    client: Any = None
    hardware: Any = None
    try:
        if max_steps == 0 or cancellation.is_set():
            result.update(
                steps=0,
                completed=False,
                status="cancelled" if cancellation.is_set() else "ok",
            )
            return result

        if (
            WerewolfServerClient is None
            or GigiWerewolfPeerAgent is None
            or GigiHardwareAdapter is None
            or ObservationSource is None
            or SocialVLABridge is None
            or discover_observation_file is None
        ):
            raise RuntimeError(
                "Werewolf play requires the GameAnalysis bridge: "
                f"{BRIDGE_IMPORT_ERROR}"
            )

        if robot is None and (connect_gigi_hardware or IS_ROBOT):
            if GigiRobot is None:
                raise RuntimeError("GigiRobot is unavailable; install the Gigi framework")
            robot = GigiRobot()

        data_path = discover_observation_file(None)
        bridge = SocialVLABridge(
            condition == DEFAULT_CONDITION,
            horizon=2.0,
            max_steps=max(1, max_steps),
            use_live_vlm=use_live_vlm and server_url != "embedded",
            data_path=data_path,
        )
        source = GigiLiveObservationSource(
            data_path,
            seed=2026,
            bridge=bridge,
            robot=robot,
            consent=participant_consent,
        )
        client = WerewolfServerClient(
            server_url, room_code, gigi_role, seed=2026, timeout=1.0
        )
        hardware = GigiHardwareAdapter(False, consent=participant_consent)
        if robot is not None:
            hardware.robot = robot

        agent = GigiWerewolfPeerAgent(
            client,
            hardware,
            source,
            bridge,
            condition,
            gigi_role,
            seed=2026,
            max_steps=max(1, max_steps),
            horizon=2.0,
            participant_consent=participant_consent,
        )
        if cancellation.is_set():
            result.update(steps=0, completed=False, status="cancelled")
            return result

        with _guard_robot_face(robot, participant_consent, cancellation):
            agent_result = agent.run()

        if not isinstance(agent_result, Mapping):
            raise TypeError("GigiWerewolfPeerAgent.run() must return a mapping")
        result.update(agent_result)
        result.setdefault("live_transcripts", [])

        if listen_live and robot is not None and not cancellation.is_set():
            try:
                transcript = _listen(
                    robot, participant_consent, listen_timeout, cancellation
                )
                if transcript:
                    transcripts = result["live_transcripts"]
                    if not isinstance(transcripts, list):
                        transcripts = list(transcripts) if isinstance(
                            transcripts, (list, tuple)
                        ) else []
                        result["live_transcripts"] = transcripts
                    transcripts.append(transcript)
            except Exception as exc:
                LOGGER.warning("Live listening failed: %s", exc)

        result["status"] = "cancelled" if cancellation.is_set() else "ok"
    except Exception as exc:
        result.update(status="error", error=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        try:
            if client is not None:
                close = getattr(client, "close", None)
                if callable(close):
                    _attempt("server_client.close", close, cleanup_errors)
        finally:
            try:
                if hardware is not None:
                    close = getattr(hardware, "close", None)
                    if callable(close):
                        _attempt("hardware.close", close, cleanup_errors)
            finally:
                try:
                    _cleanup_robot(robot, cleanup_errors)
                finally:
                    result["elapsed_seconds"] = time.monotonic() - started
                    result["cleanup_errors"] = cleanup_errors
                    if output_json is not None:
                        _write_json(output_json, result)
    return _jsonable(result)


class WerewolfPeerActivity(BaseActivity):
    def __init__(
        self,
        robot: Any = None,
        server_url: str | None = None,
        room_code: str = DEFAULT_ROOM,
        gigi_role: str = DEFAULT_ROLE,
        condition: str = DEFAULT_CONDITION,
        max_steps: int | None = None,
        use_live_vlm: bool = False,
        participant_consent: bool = True,
        output_json: str | None = None,
    ) -> None:
        super().__init__(name="werewolf_peer", robot=robot)
        self.server_url = server_url
        self.room_code = room_code
        self.gigi_role = gigi_role
        self.condition = condition
        self.max_steps = max_steps
        self.use_live_vlm = use_live_vlm
        self.participant_consent = participant_consent
        self.output_json = output_json
        self.last_result: dict[str, Any] | None = None
        self._stop_requested = False
        self._stop_event = threading.Event()
        self._lifecycle_lock = threading.Lock()
        self._active = False

    def start(self) -> dict[str, Any]:
        with self._lifecycle_lock:
            if self._active:
                raise RuntimeError("werewolf_peer is already running")
            self._active = True
            self._stop_requested = False
            self._stop_event.clear()
        try:
            super().start()
            self.last_result = play_werewolf_peer(
                robot=self.robot,
                server_url=self.server_url,
                room_code=self.room_code,
                gigi_role=self.gigi_role,
                condition=self.condition,
                max_steps=self.max_steps,
                use_live_vlm=self.use_live_vlm,
                participant_consent=self.participant_consent,
                output_json=self.output_json,
                stop_event=self._stop_event,
            )
            return self.last_result
        finally:
            with self._lifecycle_lock:
                self._active = False

    def stop(self) -> None:
        try:
            super().stop()
        finally:
            self._stop_requested = True
            self._stop_event.set()
            vision = getattr(self.robot, "vision", None) if self.robot is not None else None
            if vision is not None:
                stop_vision = getattr(vision, "stop_vision", None)
                if callable(stop_vision):
                    errors: list[str] = []
                    _attempt("activity.stop_vision", stop_vision, errors)


def _nonnegative_integer(value: str) -> int:
    try:
        number = int(value)
    except (ValueError, TypeError) as exc:
        raise argparse.ArgumentTypeError("must be an integer") from exc
    if number < 0:
        raise argparse.ArgumentTypeError("must be non-negative")
    return number


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run Gigi as the autonomous Seat-4 werewolf peer."
    )
    parser.add_argument(
        "--max-steps",
        type=_nonnegative_integer,
        default=os.environ.get("GIGI_WEREWOLF_MAX_STEPS", "10"),
    )
    parser.add_argument(
        "--server-url",
        default=os.environ.get("GIGI_WEREWOLF_SERVER_URL", "embedded"),
    )
    parser.add_argument(
        "--room-code", default=os.environ.get("GIGI_WEREWOLF_ROOM_CODE", DEFAULT_ROOM)
    )
    parser.add_argument(
        "--gigi-role",
        choices=ROLE_CHOICES,
        default=os.environ.get("GIGI_WEREWOLF_ROLE", DEFAULT_ROLE),
    )
    parser.add_argument(
        "--condition",
        choices=CONDITION_CHOICES,
        default=os.environ.get("GIGI_WEREWOLF_CONDITION", DEFAULT_CONDITION),
    )
    parser.add_argument("--connect-gigi-hardware", action="store_true")
    parser.add_argument("--use-live-vlm", action="store_true")
    parser.add_argument(
        "--listen-live",
        action="store_true",
        default=os.environ.get("GIGI_WEREWOLF_LISTEN", "0") == "1",
    )
    parser.add_argument("--output-json", default=None)
    args = parser.parse_args(argv)
    if args.gigi_role not in ROLE_CHOICES:
        parser.error("GIGI_WEREWOLF_ROLE specifies an unsupported role")
    if args.condition not in CONDITION_CHOICES:
        parser.error("GIGI_WEREWOLF_CONDITION specifies an unsupported condition")
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    cancellation = threading.Event()
    try:
        result = play_werewolf_peer(
            server_url=args.server_url,
            room_code=args.room_code,
            gigi_role=args.gigi_role,
            condition=args.condition,
            max_steps=args.max_steps,
            connect_gigi_hardware=args.connect_gigi_hardware,
            use_live_vlm=args.use_live_vlm,
            listen_live=args.listen_live,
            output_json=args.output_json,
            stop_event=cancellation,
        )
        print(json.dumps(_jsonable(result), allow_nan=False))
        return 0
    except KeyboardInterrupt:
        cancellation.set()
        LOGGER.info("werewolf_peer interrupted")
        return 130
    except Exception as exc:
        LOGGER.error("werewolf_peer failed: %s: %s", type(exc).__name__, exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
