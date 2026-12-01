#!/usr/bin/env python3
"""Introduce Gigi through a scripted, seven-act classroom presentation.

This activity sits above the robot's hardware and animation services. It uses
``GigiRobot`` (imported as ``Character``) to coordinate synthesized speech,
viseme animation, named movement sequences, facial expressions, and vision.
The presentation is designed for an Indiana University Human-Robot Interaction
(HRI) class and normally lasts more than five minutes, depending on speech and
movement execution times.

The seven acts cover:

1. A warm welcome and Hoosier spirit.
2. Physical embodiment and social presence.
3. Neck, torso, shoulder, and elbow degrees of freedom.
4. Facial expressiveness, visemes, gaze, and the uncanny valley.
5. Perception and edge computing, including a five-second camera demonstration.
6. Student projects and safe hardware experimentation.
7. A closing message and handoff to the instructor.

Hardware and software dependencies:
    The installed ``gigi`` package supplies robot configuration and the
    ``GigiRobot`` interface. Hardware selection and service initialization are
    delegated to that interface; this module does not directly configure servo
    PWM, speech synthesis, cameras, or displays. Physical demonstrations require
    the corresponding robot services and configured movement sequences. The
    camera presentation uses frames returned by the vision service, including
    any annotations that service provides, and displays them through the face
    service. Optional face, movement, and vision services are checked where
    accessed directly.

Design:
    Explicit, sequential acts keep the classroom script easy to edit. Named
    movements delegate motion timing and joint control to the robot framework.
    Speech usually precedes standalone demonstrations so students can identify
    the feature being shown. Pauses allow gestures and expressions to register.

    SIGINT and SIGTERM request a cooperative stop by clearing ``running`` and
    setting ``stop_event``. Helpers and act boundaries inspect ``running``;
    currently executing robot calls and sleeps are not forcibly interrupted.
    Resource cleanup runs when ``run`` exits, including after an exception.

Example:
    Run as a module in an environment with the Gigi dependencies installed::

        python -m gigi.activities.social.intro_to_gigi

    Or construct and run the activity from the main thread::

        activity = IntroToGigiActivity()
        activity.run()
"""

# --- Standard library and robot dependencies ---

import os
import sys
import time
import signal
import random
import threading
from types import FrameType
from typing import Optional

from gigi.core.robot import GigiRobot as Character
from gigi.core.config import IS_ROBOT


# --- Classroom presentation controller ---


class IntroToGigiActivity:
    """Coordinate the scripted Introduction to Gigi classroom activity.

    The controller owns a robot instance and runs seven presentation acts in
    order. Speech, posture, gaze, and camera helpers centralize service access
    and report recoverable demonstration errors without abandoning the script.

    Attributes:
        gigi: Robot facade providing speech, movement, face, and vision services.
        running: Cooperative execution flag cleared by a stop signal.
        stop_event: Event set by a stop signal for external observers. Local
            pauses use ``time.sleep`` rather than waiting on this event.
        start_time: Wall-clock timestamp recorded by ``run``, or ``None`` before
            execution begins.

    Note:
        Construct this class in the main thread because initialization registers
        process signal handlers. Registration replaces existing SIGINT and
        SIGTERM handlers; this activity does not restore them during cleanup.

    Example:
        >>> activity = IntroToGigiActivity()  # Requires configured robot services.
        >>> activity.run()
    """

    # --- Initialization and cooperative signal handling ---

    def __init__(self) -> None:
        """Initialize the robot, stop state, and process signal handlers.

        The robot is started with the ``fuzzy`` character and given a brief
        settling interval before the presentation can begin.

        Args:
            None.

        Returns:
            None.

        Raises:
            ValueError: If signal handlers are registered outside the main
                thread.
            OSError: If the platform cannot register a requested signal handler.

        Note:
            Robot initialization errors propagate from ``Character``. Cleanup
            in ``run`` only applies after construction has completed.
        """
        print("====================================================")
        print("    GIGI Social Robot - Introduction to Gigi        ")
        print("   IU Bloomington - Department of Informatics (HRI) ")
        print("====================================================")

        self.gigi: Character = Character(
            character_name="fuzzy", wakeup=True, activity="Intro to Gigi"
        )
        self.running: bool = True
        self.stop_event: threading.Event = threading.Event()
        self.start_time: Optional[float] = None

        # Signal callbacks only request a stop. Robot resource release is left
        # to run()'s finally block rather than performed inside the callback.
        signal.signal(signal.SIGINT, self._handle_signal)
        signal.signal(signal.SIGTERM, self._handle_signal)

        # Allow initialized robot services and posture to settle.
        time.sleep(1.5)

    def _handle_signal(self, signum: int, frame: Optional[FrameType]) -> None:
        """Request a cooperative stop when a process signal is delivered.

        Args:
            signum: Received signal number, normally SIGINT or SIGTERM.
            frame: Interrupted Python frame supplied by ``signal``; unused.

        Returns:
            None.

        Note:
            This does not cancel an in-flight robot command or sleep. The next
            execution guard observes ``running`` and skips further work.
        """
        print(f"\n[Intro] Stop signal received ({signum}). Cleaning up gracefully...")
        self.running = False
        self.stop_event.set()

    # --- Speech, movement, and facial demonstration helpers ---

    def speak(
        self,
        text: str,
        movement: Optional[str] = None,
        pause_after: float = 0.8,
    ) -> None:
        """Deliver speech with visemes and an optional concurrent movement.

        Args:
            text: Text passed to the robot's speech and viseme pipeline.
            movement: Named movement sequence, or ``None`` for speech alone.
            pause_after: Seconds to pause afterward when positive and running.

        Returns:
            None.

        Note:
            Robot command exceptions are logged and suppressed so the next
            segment can proceed. Speech synthesis and synchronization are
            implemented by ``run_character``, not by this helper.

        Example:
            >>> activity.speak("Hello everyone!", movement="wave_hello")
        """
        if not self.running:
            return

        print(f'\n[Intro] Speech: "{text}"')
        if movement:
            print(f"[Intro] -> Posture/Movement: {movement}")

        try:
            # A missing audio file delegates speech generation to the robot.
            self.gigi.run_character(
                viseme_data={"text": text, "file": None},
                movement_data=movement,
            )
        except Exception as e:
            print(f"[Intro] Error during speech segment: {e}")

        if pause_after > 0 and self.running:
            time.sleep(pause_after)

    def move(self, movement_name: str, pause_after: float = 0.5) -> None:
        """Execute a named physical movement without a speech segment.

        Args:
            movement_name: Movement sequence recognized by the robot framework.
            pause_after: Seconds to pause afterward when positive and running.

        Returns:
            None.

        Note:
            Robot command exceptions are logged and suppressed. Motor limits,
            interpolation, and PWM generation remain the movement service's
            responsibility.

        Example:
            >>> activity.move("look_from_side_to_side", pause_after=0.8)
        """
        if not self.running:
            return

        print(f"[Intro] -> Demonstrating Movement: {movement_name}")
        try:
            self.gigi.run_character(movement_data=movement_name)
        except Exception as e:
            print(f"[Intro] Error executing movement: {e}")

        if pause_after > 0 and self.running:
            time.sleep(pause_after)

    def set_eyes(self, eye_sequence: str, pause_after: float = 0.5) -> None:
        """Request a facial or gaze sequence when a face service is available.

        Args:
            eye_sequence: Face sequence name, such as ``look_up`` or ``idle``.
            pause_after: Seconds to pause afterward when positive and running.

        Returns:
            None.

        Note:
            Face command exceptions are logged and suppressed. The pause also
            occurs when no face service is available, preserving script pacing.

        Example:
            >>> activity.set_eyes("look_up", pause_after=1.5)
        """
        if not self.running:
            return

        print(f"[Intro] -> Demonstrating Eye Sequence: {eye_sequence}")
        if self.gigi.face:
            try:
                self.gigi.face.run_sequence(eye_sequence)
            except Exception as e:
                print(f"[Intro] Error setting eye sequence: {e}")

        if pause_after > 0 and self.running:
            time.sleep(pause_after)

    # --- Live perception demonstration ---

    def show_camera_feed_for(self, duration_seconds: float = 5.0) -> None:
        """Temporarily show vision frames in place of the animated face.

        Vision is started and given a one-second warm-up interval. When movement
        is available, the torso and neck pan gently before frame presentation.
        The latest available frame is polled about every 50 milliseconds and
        sent to the face display. Annotation, including face bounding boxes,
        belongs to the vision service.

        Args:
            duration_seconds: Requested frame-display interval in seconds,
                excluding warm-up, movement, and face-restoration overhead.
                If vision is unavailable, this is the fallback pause duration.

        Returns:
            None.

        Raises:
            ValueError: If the no-vision fallback receives a sleep duration
                rejected by ``time.sleep``.
            Exception: If the final ``home`` command fails; the enclosing
                ``run`` method handles activity-level errors.

        Note:
            Camera demonstration errors and idle-face restoration errors are
            logged. On the normal path, vision is stopped before restoring the
            animated face. Activity cleanup also attempts to stop vision if a
            demonstration error prevents the normal stop call.

        Example:
            >>> activity.show_camera_feed_for(duration_seconds=5.0)
        """
        if not self.running:
            return

        print(
            f"\n[Intro] >>> Displaying live camera feed with marked faces for "
            f"{duration_seconds} seconds <<<"
        )
        if self.gigi.vision:
            try:
                self.gigi.vision.run_vision()
                time.sleep(1.0)

                # These normalized joint targets are interpreted by the movement
                # service; this activity does not calculate servo pulse widths.
                if self.gigi.movement:
                    self.gigi.movement.move_motors({"torso": -0.2, "neck": -0.15})

                feed_start = time.time()
                while time.time() - feed_start < duration_seconds and self.running:
                    # A missing frame is normal while capture initializes or
                    # updates. Display only frames supplied by the service.
                    frame = self.gigi.vision.get_latest_frame()
                    if frame is not None and self.gigi.face:
                        self.gigi.face.display_face(frame)
                    time.sleep(0.05)

                if self.gigi.movement:
                    self.gigi.movement.move_motors({"torso": 0.0, "neck": 0.0})

                self.gigi.vision.stop_vision()
            except Exception as e:
                print(f"[Intro] Notice during camera feed display: {e}")
        else:
            time.sleep(duration_seconds)

        # Resume the character display after temporarily showing camera imagery.
        if self.gigi.face:
            try:
                self.gigi.face.run_sequence("idle")
            except Exception as e:
                print(f"[Intro] Error restoring idle face: {e}")
        self.gigi.run_character(movement_data="home")
        time.sleep(0.5)

    # --- Seven-act classroom monologue ---

    def act_1_warm_welcome(self) -> None:
        """Present the warm welcome and Hoosier-themed introduction (~45 s).

        Args:
            None.

        Returns:
            None.

        Raises:
            Exception: If the direct closing ``home`` command fails.

        Note:
            Duration is approximate and depends on speech and movement services.
            Speech helpers honor the cooperative stop flag.
        """
        print("\n====================================================")
        print("    Act 1: The Warm Welcome & Hoosier Spirit        ")
        print("====================================================")

        self.speak(
            "Hello everyone! Welcome to Human-Robot Interaction!",
            movement="wave_hello",
            pause_after=1.2,
        )

        self.speak(
            "I am Gigi, and it is an absolute pleasure to meet all of you here in the Department of Informatics at Indiana University Bloomington!",
            movement="open_arms",
            pause_after=1.0,
        )

        self.speak(
            "Before we dive into the fascinating world of social robotics, let me say one very important thing: Go Hoosiers!",
            movement="clap",
            pause_after=1.0,
        )

        self.speak(
            "Sure, my internal wiring is mostly copper, silicon, and 3D-printed brackets, but my digital heart proudly beats in cream and crimson.",
            movement="alive_shift",
            pause_after=1.2,
        )

        self.gigi.run_character(movement_data="home")
        time.sleep(0.5)

    def act_2_meet_gigi_embodiment(self) -> None:
        """Explain physical embodiment and its role in social presence (~50 s).

        Args:
            None.

        Returns:
            None.

        Raises:
            Exception: If the direct closing ``home`` command fails.

        Note:
            Head, torso, and arm gestures accompany the comparison between
            embodied robots and voice-only assistants.
        """
        print("\n====================================================")
        print("    Act 2: Meet Gigi & Physical Embodiment          ")
        print("====================================================")

        self.speak(
            "You might be wondering: what exactly am I? Well, I am an open-source, fully programmable social robot platform, built specifically for HRI education and research.",
            movement="look_from_side_to_side",
            pause_after=1.0,
        )

        self.speak(
            "In your course this semester, you will explore a fundamental question: why does physical embodiment matter?",
            movement="alive_look_around",
            pause_after=1.2,
        )

        self.speak(
            "Think about it. A voice assistant on your phone or a smart speaker on a counter can answer questions, but it lacks physical presence, gaze direction, and spatial rapport.",
            movement="alive_gently_look_left",
            pause_after=1.0,
        )

        self.speak(
            "When a robot has a physical body that can look at you, turn its head, express emotion, and share your physical space, the entire psychology of interaction changes completely.",
            movement="open_close_arms",
            pause_after=1.2,
        )

        self.gigi.run_character(movement_data="home")

    def act_3_hardware_and_degrees_of_freedom(self) -> None:
        """Show neck, torso, shoulder, and elbow motion capabilities (~75 s).

        Args:
            None.

        Returns:
            None.

        Raises:
            Exception: If a direct ``home`` command fails.

        Note:
            Separate narration and demonstrations highlight neck pan, torso
            rotation, and dual-arm gestures. Named sequences encapsulate joint
            coordination; no kinematics or PWM calculations occur here.
        """
        print("\n====================================================")
        print("    Act 3: Anatomy & Degrees of Freedom             ")
        print("====================================================")

        self.speak(
            "Let me give you a quick guided tour of my anatomy, because soon, you will be building, calibrating, and programming robots just like me!",
            movement="arms_up",
            pause_after=1.0,
        )
        self.gigi.run_character(movement_data="home")

        # Explain each capability before its standalone demonstration so
        # students can connect the observed motion to the relevant joint.
        self.speak(
            "Starting with my head and neck. I have a dedicated neck servo that lets me pan smoothly to direct my attention right toward you.",
            pause_after=0.4,
        )
        self.move("look_from_side_to_side", pause_after=0.8)

        self.speak(
            "Next is my torso. My base rotation gives me full body orientation, so I can face individual groups, track who is speaking, and display active listening posture.",
            pause_after=0.4,
        )
        self.move("alive_shift", pause_after=0.8)

        self.speak(
            "And of course, check out my dual arms! Each arm has independent shoulder and elbow degrees of freedom, allowing me to express rich communicative gestures.",
            movement="arms_up_and_down",
            pause_after=0.8,
        )

        self.speak(
            "For example, I can give a friendly wave hello...",
            pause_after=0.3,
        )
        self.move("wave_hello", pause_after=0.8)

        self.speak(
            "I can enthusiastically celebrate when your python code compiles without any runtime errors...",
            pause_after=0.3,
        )
        self.move("clap", pause_after=0.8)

        self.speak(
            "Or I can stretch my arms out wide when I am thinking really big thoughts!",
            pause_after=0.3,
        )
        self.move("arms_circle", pause_after=0.8)

        self.speak(
            "All of these joints are controlled with pulse width modulation and smooth S-curve interpolation to keep my gestures natural and fluid.",
            movement="arms_down",
            pause_after=1.0,
        )

        self.gigi.run_character(movement_data="home")

    def act_4_face_visemes_and_expressiveness(self) -> None:
        """Demonstrate visemes, eye gaze, and lifelike nonverbal cues (~65 s).

        Args:
            None.

        Returns:
            None.

        Raises:
            Exception: If the direct closing ``home`` command fails.

        Note:
            Gaze demonstrations include held upward and downward looks followed
            by a left-to-right scan. Facial animation and speech synchronization
            are delegated to the robot's face and speech services.
        """
        print("\n====================================================")
        print("    Act 4: Face, Visemes & Emotional Expressiveness ")
        print("====================================================")

        self.speak(
            "Now, take a close look at my face. In Human-Robot Interaction, nonverbal facial cues are essential for building trust and understanding.",
            movement="alive_gently_look_right",
            pause_after=1.0,
        )

        self.speak(
            "Notice how my mouth moves synchronously with every word I say? That is real-time viseme mapping! My software analyzes the acoustic energy envelope of synthesized speech and maps it onto animated mouth visemes with zero delay.",
            movement="alive_shift",
            pause_after=1.0,
        )

        # Hold each gaze after its explanation to make the change visible.
        self.speak(
            "My eyes are also fully expressive. I can glance up in deep contemplation...",
            pause_after=0.3,
        )
        self.set_eyes("look_up", pause_after=1.5)

        self.speak(
            "Glance down when feeling thoughtful or humble...",
            pause_after=0.3,
        )
        self.set_eyes("look_down", pause_after=1.5)

        self.speak(
            "Or shift my gaze dynamically from left to right as I scan the lecture hall!",
            pause_after=0.3,
        )
        self.set_eyes("look_left", pause_after=0.6)
        self.move("look_from_side_to_side", pause_after=0.4)
        self.set_eyes("look_right", pause_after=0.6)
        self.set_eyes("idle", pause_after=0.5)

        self.speak(
            "We also include lifelike micro-movements, random blinking intervals, and subtle breathing posture shifts. Without these, robots can quickly fall into the creepy uncanny valley!",
            movement="alive_look_around",
            pause_after=1.2,
        )

        self.gigi.run_character(movement_data="home")

    def act_5_perception_and_neural_brain(self) -> None:
        """Introduce perception and edge AI with a five-second feed (~70 s).

        Args:
            None.

        Returns:
            None.

        Raises:
            Exception: If an unhandled camera-restoration or closing ``home``
                command fails.

        Note:
            The live demonstration displays vision-service frames. Descriptions
            of face tracking, gestures, audio processing, and neural computing
            are presentation content, not implementations of those features.
        """
        print("\n====================================================")
        print("    Act 5: Perception, Senses & Neural Brain        ")
        print("====================================================")

        self.speak(
            "Of course, a social robot cannot just talk; it must perceive its environment and understand the people around it.",
            movement="open_arms",
            pause_after=1.0,
        )

        # Announce the display transition before replacing the animated face.
        self.speak(
            "Mounted right on my torso, I have an integrated camera for computer vision. Let me switch my screen over to show you my live camera feed with face tracking for the next 5 seconds!",
            movement="look_left",
            pause_after=0.8,
        )

        self.show_camera_feed_for(duration_seconds=5.0)

        self.speak(
            "As you can see, I can perform real-time multi-face tracking, estimate emotional valence, recognize hand gestures like a thumbs up, and maintain an egocentric memory map of where everyone is located.",
            movement="alive_shift",
            pause_after=1.0,
        )

        self.speak(
            "For audio, I process microphone input with neural speech recognition and identify distinct speakers by their voice embeddings.",
            movement="alive_gently_look_left",
            pause_after=1.0,
        )

        self.speak(
            "All of this runs locally on an Orange Pi 5 Pro single-board computer, powered by an onboard Neural Processing Unit for blazing fast edge AI inference!",
            movement="open_close_arms",
            pause_after=1.2,
        )

        self.gigi.run_character(movement_data="home")

    def act_6_student_mission_and_humor(self) -> None:
        """Describe student projects and encourage safe experimentation (~50 s).

        Args:
            None.

        Returns:
            None.

        Raises:
            Exception: If the direct closing ``home`` command fails.

        Note:
            The script connects assembly, calibration, and multimodal interaction
            design to possible HRI projects, with a lighthearted safety reminder.
        """
        print("\n====================================================")
        print("    Act 6: The Student Mission & HRI Challenges     ")
        print("====================================================")

        self.speak(
            "Now, let's talk about why you are all here. Throughout this course, you will not just study HRI theories from a textbook—you will get your hands dirty building and programming robots!",
            movement="arms_up",
            pause_after=1.0,
        )

        self.speak(
            "You will assemble 3D-printed chassis, crimp wiring harnesses, tune motor calibration limits, and design novel multi-modal interaction architectures.",
            movement="alive_look_around",
            pause_after=1.0,
        )

        self.speak(
            "You might teach robots how to be empathetic tutors, interactive game companions, healthcare assistants, or expressive storytellers.",
            movement="open_arms",
            pause_after=1.0,
        )

        self.speak(
            "Now, I do have one small personal favor to ask as your robot platform:",
            movement="alive_gently_look_right",
            pause_after=1.2,
        )

        self.speak(
            "When you are experimenting with my motor calibration scripts, please remember: there is no Ctrl-Z for gravity! Double-check your servo angles, be gentle with my gears, and please give me a fun personality!",
            movement="clap",
            pause_after=1.2,
        )

        self.gigi.run_character(movement_data="home")

    def act_7_grand_finale_and_handoff(self) -> None:
        """Close the presentation and hand attention to the instructor (~35 s).

        Args:
            None.

        Returns:
            None.

        Raises:
            Exception: If the direct closing ``home`` command fails.

        Note:
            A final wave is followed by the home posture and a settling pause.
        """
        print("\n====================================================")
        print("    Act 7: Grand Finale & Handoff                   ")
        print("====================================================")

        self.speak(
            "Social robotics is one of the most exciting frontiers in science, engineering, and design. The way humans and robots interact in the coming decades will be shaped by the work you do right here in this classroom.",
            movement="open_arms",
            pause_after=1.0,
        )

        self.speak(
            "I cannot wait to see what brilliant ideas, creative experiments, and breakthrough HRI projects you will create with me this semester!",
            movement="arms_up_and_down",
            pause_after=1.0,
        )

        self.speak(
            "Thank you so much for your attention. Have a wonderful, inspiring semester, and Go Hoosiers! I will now hand the stage back to your instructor!",
            movement="wave_hello",
            pause_after=1.5,
        )

        self.gigi.run_character(movement_data="home")
        time.sleep(1.0)

    # --- Execution and resource lifecycle ---

    def run(self) -> None:
        """Execute all seven acts sequentially and then clean up resources.

        Args:
            None.

        Returns:
            None.

        Note:
            Each act starts only while ``running`` is true. Activity exceptions
            are logged with a traceback and suppressed, and cleanup executes in
            the ``finally`` block. Elapsed wall-clock time covers presentation
            execution but excludes cleanup.

            The completion banner reports reaching the end of the execution
            block; it is also printed after a cooperative stop skips later acts.
        """
        self.start_time = time.time()
        print(
            f"\n[Intro] Starting Introduction to Gigi monologue activity at "
            f"{time.strftime('%H:%M:%S')}..."
        )

        try:
            # Guards at act boundaries prevent starting another act after a stop.
            # Helpers inside each act provide finer-grained cooperative checks.
            if self.running:
                self.act_1_warm_welcome()
            if self.running:
                self.act_2_meet_gigi_embodiment()
            if self.running:
                self.act_3_hardware_and_degrees_of_freedom()
            if self.running:
                self.act_4_face_visemes_and_expressiveness()
            if self.running:
                self.act_5_perception_and_neural_brain()
            if self.running:
                self.act_6_student_mission_and_humor()
            if self.running:
                self.act_7_grand_finale_and_handoff()

            elapsed = time.time() - self.start_time
            minutes = int(elapsed // 60)
            seconds = int(elapsed % 60)
            print("\n====================================================")
            print(
                f"  Activity Completed Successfully! Total Duration: "
                f"{minutes}m {seconds}s ({elapsed:.1f}s)"
            )
            print("====================================================")

        except Exception as e:
            print(f"\n[Intro] Error during activity execution: {e}")
            import traceback

            traceback.print_exc()
        finally:
            self.cleanup()

    def cleanup(self) -> None:
        """Attempt to stop vision, home the robot, and stop character services.

        Args:
            None.

        Returns:
            None.

        Note:
            Cleanup exceptions are logged and suppressed. Operations share one
            exception handler, so a failure in an earlier operation skips the
            remaining operations. The final shutdown message is printed even
            when an operation fails; it is not a verified hardware status.
        """
        print("[Intro] Cleaning up character resources...")
        try:
            if self.gigi:
                if self.gigi.vision:
                    self.gigi.vision.stop_vision()
                if self.gigi.movement:
                    self.gigi.movement.home_position()
                self.gigi.stop_character()
        except Exception as e:
            print(f"[Intro] Error during cleanup: {e}")
        print("[Intro] Gigi shutdown cleanly.")


# --- Module entry point ---


def main() -> None:
    """Construct and run the classroom introduction from the main thread.

    Args:
        None.

    Returns:
        None.

    Raises:
        Exception: If activity construction fails, including robot startup or
            signal registration errors. Execution errors after construction
            are handled by ``IntroToGigiActivity.run``.

    Example:
        Invoke this module directly or through ``python -m`` to start the
        complete seven-act presentation.
    """
    activity = IntroToGigiActivity()
    activity.run()


if __name__ == "__main__":
    main()
