"""
Session-based interaction and telemetry logging for the Gigi social robot.

Social robotics applications collect conversational turns, visual state changes
(emotions and gestures), and interaction variables to help understand a session.
Logging proceeds in two phases: before a user is identified, events are buffered
in memory; after identification, a writable session directory is selected and
the buffers are flushed to disk. Subsequent events are written directly.

The primary storage layout is::

    DATA_DIR/
        users/
            user_mapping.json
            <user_id>/
                <YYYY-MM-DD_HH-MM-SS>_<safe_script_name>/
                    conversation.txt
                    visuals.txt
                    variables.json

``conversation.txt`` contains timestamped speaker/text entries, ``visuals.txt``
contains timestamped emotion and gesture transitions, and ``variables.json``
contains the latest successfully written value for each variable. Files are
created as needed. If the primary session directory is not writable, the logger
tries directories under ``~/.gigi/users`` and the system temporary directory.

Child privacy requires particular care: ``user_mapping.json`` associates supplied
names with persistent directory identifiers. Guest identifiers provide limited
pseudonymization, but named-user identifiers currently include the supplied name,
and the mapping can link identifiers back to users. This is not anonymization.
Conversation text and variables can also contain identifying information.
Deployments should apply appropriate consent, access controls, retention, and
deletion policies to both logs and mappings.

Writes are best-effort and errors are reported to standard output. File updates
are not atomic, and this logger does not provide concurrent-writer coordination.
"""

import os
import time
import json
import re
import uuid
import tempfile
import threading
from typing import Optional, Any, Dict
from pathlib import Path

from gigi.core.config import DATA_DIR


class InteractionLogger:
    """
    Manage buffered telemetry and disk-backed sessions for the Gigi robot.

    Events collected before recognition remain in memory until
    ``initialize_session`` selects a writable session directory. Visual state
    changes are debounced to avoid repeatedly logging unchanged states.
    """

    def __init__(self, character=None, base_dir: Optional[Path] = None):
        """
        Create an uninitialized logger ready to buffer interaction events.

        Args:
            character: Optional robot character reference retained by the
                logger. It is not otherwise used by logging operations.
            base_dir (Optional[Path]): Root data directory. A truthy value is
                converted to a Path; otherwise, the configured DATA_DIR is used.

        Returns:
            None.
        """
        self._lock = threading.RLock()
        self.character = character
        self.user_name: Optional[str] = None
        self.user_id: Optional[str] = None
        self.script_name: Optional[str] = None
        self.session_dir: Optional[str] = None
        self.is_initialized: bool = False

        # Buffers for early logs
        self.conversation_buffer = []  # List of tuples (timestamp, speaker, text)
        self.visuals_buffer = []       # List of tuples (timestamp, type, event)
        self.variables_buffer: Dict[str, Any] = {}

        # Remember the last accepted states to debounce unchanged visual events.
        self.last_logged_emotion: Optional[str] = None
        self.last_logged_gesture: Optional[str] = None

        self.data_dir = Path(base_dir) if base_dir else DATA_DIR

    def close_session(self) -> None:
        """
        Attempt to flush and then close the active logging session.

        Call this at the end of an interaction or before switching users or
        scripts. Session metadata and visual debounce state are reset only if
        a session is initialized. If no session is active, this is a no-op.

        Failed flushes retain their buffers even though the session is closed;
        those entries may be flushed during a later initialization.

        Args:
            None.

        Returns:
            None.
        """
        with self._lock:
            if self.is_initialized:
                self._flush_buffers()
                self.is_initialized = False
                self.session_dir = None
                self.user_name = None
                self.script_name = None
                self.user_id = None
                self.last_logged_emotion = None
                self.last_logged_gesture = None

    def initialize_session(self, user_name: str, script_name: Optional[str] = None, force: bool = False) -> None:
        """
        Select a user session directory and flush pre-identification telemetry.

        Typically called after face recognition or another identification step.
        The user mapping is loaded or created under the primary users directory.
        Directory creation is attempted there first, then under the home
        directory, and finally under the system temporary directory.

        Reinitializing the same user and script is a no-op unless forced.
        Otherwise, an active session is closed before initialization proceeds.
        Directory names use second-resolution timestamps, so repeated
        initialization within one second can reuse the same directory.

        Args:
            user_name (str): User name, stripped of surrounding whitespace.
                Empty or falsey names default to "Friend". Names matching
                ``face_XXXX`` receive corresponding guest identifiers.
            script_name (Optional[str]): Interaction script name. Its sanitized
                form is included in the session directory name; a falsey value
                uses "None" for that directory component.
            force (bool): Whether to bypass the same-user, same-script no-op
                and attempt initialization again.

        Returns:
            None. On success, is_initialized is True and session_dir identifies
            the selected directory. Filesystem failures are printed; if no
            writable directory is found, the logger remains uninitialized.
        """
        with self._lock:
            clean_name = user_name.strip() if user_name else "Friend"
            if not clean_name:
                clean_name = "Friend"

            if self.is_initialized:
                if not force and self.user_name == clean_name and self.script_name == script_name:
                    return
                # Close previous session cleanly before starting a new one
                self.close_session()

            print(f"[Logger] Initializing logging session for user '{clean_name}' and script '{script_name}'...")
            self.user_name = clean_name
            self.script_name = script_name

            users_root = self.data_dir / "users"
            try:
                users_root.mkdir(parents=True, exist_ok=True)
            except Exception as e:
                print(f"[Logger] Warning: Could not create Users root directory '{users_root}': {e}")

            # This mapping links directory identifiers to names; treat it as sensitive.
            mapping_path = users_root / "user_mapping.json"
            mapping: Dict[str, str] = {}
            if mapping_path.exists():
                try:
                    with open(mapping_path, "r", encoding="utf-8") as f:
                        mapping = json.load(f)
                except Exception as e:
                    print(f"[Logger] Warning loading user mapping: {e}")

            clean_name = user_name.strip() if user_name else "Friend"
            if not clean_name:
                clean_name = "Friend"

            safe_name = re.sub(r"[^\w\-]", "_", clean_name)
            if clean_name not in mapping:
                if re.match(r"^face_\d{4}$", clean_name):
                    suffix = clean_name.split("_")[1]
                    uid = f"guest_{suffix}"
                elif clean_name.lower() in ["unknown", "friend"]:
                    uid = f"guest_{str(uuid.uuid4())[:8]}"
                else:
                    uid = f"user_{safe_name}_{str(uuid.uuid4())[:8]}"
                mapping[clean_name] = uid
                try:
                    # Direct overwrite, not atomic: no temporary-file/os.replace step.
                    with open(mapping_path, "w", encoding="utf-8") as f:
                        json.dump(mapping, f, indent=4)
                except Exception as e:
                    print(f"[Logger] Warning: Error writing user mapping: {e}")

            self.user_id = mapping.get(clean_name, f"guest_{safe_name}")

            timestamp = time.strftime("%Y-%m-%d_%H-%M-%S")
            safe_script_name = re.sub(r"[^\w\-]", "_", script_name or "None")

            primary_dir = str(users_root / self.user_id / f"{timestamp}_{safe_script_name}")
            fallback_paths = [
                primary_dir,
                os.path.join(os.path.expanduser("~"), ".gigi", "users", self.user_id, f"{timestamp}_{safe_script_name}"),
                os.path.join(tempfile.gettempdir(), "gigi_logs", self.user_id, f"{timestamp}_{safe_script_name}"),
            ]

            success = False
            for target_dir in fallback_paths:
                try:
                    os.makedirs(target_dir, exist_ok=True)
                    test_file = os.path.join(target_dir, ".write_test")
                    with open(test_file, "w", encoding="utf-8") as f:
                        f.write("test")
                    os.remove(test_file)

                    self.session_dir = target_dir
                    success = True
                    break
                except Exception as e:
                    print(f"[Logger] Warning: Target directory '{target_dir}' is not writable: {e}")

            if success:
                self.is_initialized = True
                print(f"[Logger] Session folder initialized: {self.session_dir}")
                self._flush_buffers()
            else:
                print("[Logger] Critical Error: Could not initialize any writable session folder.")

    def _flush_buffers(self) -> None:
        """
        Persist pending telemetry to the active session directory.

        Used during session initialization and closure. Conversation and visual
        entries are appended in buffer order using local-time timestamps.
        Buffered variables are merged into the existing JSON object, replacing
        values with matching keys.

        Each buffer is cleared only after its write succeeds. A failed write
        retains that buffer and prints an error. Partial writes are possible,
        so retrying an append can duplicate entries already written. Without
        an initialized session and directory, this method is a no-op.

        Args:
            None.

        Returns:
            None.
        """
        with self._lock:
            if not self.is_initialized or not self.session_dir:
                return

            if self.conversation_buffer:
                conversation_file = os.path.join(self.session_dir, "conversation.txt")
                try:
                    with open(conversation_file, "a", encoding="utf-8") as f:
                        for ts, speaker, text in self.conversation_buffer:
                            time_str = time.strftime("%H:%M:%S", time.localtime(ts))
                            f.write(f"[{time_str}] {speaker}: {text}\n")
                    self.conversation_buffer.clear()
                except Exception as e:
                    print(f"[Logger] Error flushing conversation buffer: {e}")

            if self.visuals_buffer:
                visuals_file = os.path.join(self.session_dir, "visuals.txt")
                try:
                    with open(visuals_file, "a", encoding="utf-8") as f:
                        for ts, event_type, val in self.visuals_buffer:
                            time_str = time.strftime("%H:%M:%S", time.localtime(ts))
                            f.write(f"[{time_str}] {event_type}: {val}\n")
                    self.visuals_buffer.clear()
                except Exception as e:
                    print(f"[Logger] Error flushing visuals buffer: {e}")

            if self.variables_buffer:
                variables_file = os.path.join(self.session_dir, "variables.json")
                try:
                    existing = {}
                    if os.path.exists(variables_file):
                        with open(variables_file, "r", encoding="utf-8") as f:
                            existing = json.load(f)
                    existing.update(self.variables_buffer)
                    # This read-modify-write is not atomic or safe for concurrent writers.
                    with open(variables_file, "w", encoding="utf-8") as f:
                        json.dump(existing, f, indent=4)
                    self.variables_buffer.clear()
                except Exception as e:
                    print(f"[Logger] Error flushing variables buffer: {e}")

    def log_conversation(self, speaker: str, text: str) -> None:
        """
        Record a conversational turn from the robot or an interaction partner.

        Before initialization, the turn is buffered with its capture timestamp.
        During an active session, it is appended directly to conversation.txt.
        Direct-write failures are printed and are not buffered for retry.

        Args:
            speaker (str): Speaker label included in the log entry.
            text (str): Utterance text. Surrounding whitespace is stripped;
                empty or whitespace-only text is ignored.

        Returns:
            None.
        """
        with self._lock:
            text = text.strip()
            if not text:
                return

            ts = time.time()
            if not self.is_initialized:
                self.conversation_buffer.append((ts, speaker, text))
            else:
                conversation_file = os.path.join(self.session_dir, "conversation.txt")
                try:
                    with open(conversation_file, "a", encoding="utf-8") as f:
                        time_str = time.strftime("%H:%M:%S", time.localtime(ts))
                        f.write(f"[{time_str}] {speaker}: {text}\n")
                except Exception as e:
                    print(f"[Logger] Error writing conversation log: {e}")

    def log_visuals(self, emotion: Optional[str] = None, gesture: Optional[str] = None) -> None:
        """
        Record changes in visual emotion and gesture states.

        Suitable for repeated calls from a perception loop: unchanged states,
        None, and the exact label "Unknown" are ignored. Accepted transitions
        are buffered before initialization or appended to visuals.txt afterward.

        Debounce state is updated before persistence. A failed direct write is
        printed but not retried by a subsequent call with the same state.

        Args:
            emotion (Optional[str]): Current emotion label, or None if absent.
            gesture (Optional[str]): Current gesture label, or None if absent.

        Returns:
            None.
        """
        with self._lock:
            ts = time.time()
            log_entries = []

            # Only accepted state transitions produce events, preventing frame-by-frame
            # spam. Missing/unknown observations do not reset the last accepted state.
            if emotion is not None and emotion != self.last_logged_emotion and emotion != "Unknown":
                self.last_logged_emotion = emotion
                log_entries.append(("Emotion", emotion))

            if gesture is not None and gesture != self.last_logged_gesture and gesture != "Unknown":
                self.last_logged_gesture = gesture
                log_entries.append(("Gesture", gesture))

            if not log_entries:
                return

            if not self.is_initialized:
                for event_type, val in log_entries:
                    self.visuals_buffer.append((ts, event_type, val))
            else:
                visuals_file = os.path.join(self.session_dir, "visuals.txt")
                try:
                    with open(visuals_file, "a", encoding="utf-8") as f:
                        time_str = time.strftime("%H:%M:%S", time.localtime(ts))
                        for event_type, val in log_entries:
                            f.write(f"[{time_str}] {event_type}: {val}\n")
                except Exception as e:
                    print(f"[Logger] Error writing visuals log: {e}")

    def log_variable(self, name: str, value: Any) -> None:
        """
        Record the latest value of an interaction-specific variable.

        Before initialization, values are buffered by name, replacing earlier
        buffered values for the same key. During an active session, the value
        is merged into variables.json. This records current values, not a
        timestamped history. Direct-write failures are printed without retry.

        Args:
            name (str): Variable key, such as a task outcome or preference name.
            value (Any): Variable value. It must be JSON-serializable when
                persisted; buffered values are not validated in advance.

        Returns:
            None.
        """
        with self._lock:
            if not self.is_initialized:
                self.variables_buffer[name] = value
            else:
                variables_file = os.path.join(self.session_dir, "variables.json")
                try:
                    existing = {}
                    if os.path.exists(variables_file):
                        with open(variables_file, "r", encoding="utf-8") as f:
                            existing = json.load(f)
                    existing[name] = value
                    # Direct overwrite preserves existing behavior, but is not atomic;
                    # interruption or serialization failure can leave a partial file.
                    with open(variables_file, "w", encoding="utf-8") as f:
                        json.dump(existing, f, indent=4)
                except Exception as e:
                    print(f"[Logger] Error writing variable log: {e}")

    def log_interaction_variables(self, dict_vars: Dict[str, Any]) -> None:
        """
        Record multiple interaction variables through log_variable.

        Useful for logging a collection of task results or session attributes.
        Entries are processed individually in dictionary iteration order; this
        is not a single transactional or atomic batch update. An empty
        dictionary is a no-op.

        Args:
            dict_vars (Dict[str, Any]): Variable names and their values.
                Values must be JSON-serializable when written to disk.

        Returns:
            None.
        """
        for name, value in dict_vars.items():
            self.log_variable(name, value)
