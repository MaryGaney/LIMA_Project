"""
Interactive, graph-driven motor calibration for the Gigi social robot.

This hardware verification activity maps the robot's logical joints to the
16 channels of a PCA9685 PWM controller, discovers each joint's minimum and
maximum command values, and persists the resulting calibration to the
robot-local, untracked ``motorData_calibrated.json`` file.

Architecture:
    ``MotorCalibration`` subclasses ``ScriptGraph`` and builds a directed
    dialogue graph. The scripted activity engine executes speech, listening,
    movement, and image-display nodes. Custom ``change`` and ``update`` handlers
    mutate graph node data and the in-memory motor map as the user confirms
    joint identities and endpoints. A ``Character`` supplies the activity's
    speech/personality context, and ``Script`` prepares and runs the graph.

    The wizard visits PCA9685 channels 0 through 15 in order. For each channel,
    the user either reports no movement or identifies the joint that moved.
    The graph then repeatedly nudges a PWM command by +10 or -10 until the
    user confirms that the corresponding reference pose has been reached.

Dependencies and hardware:
    Requires the Gigi scripted activity framework, robot configuration,
    calibration storage helpers, and the framework's speech, recognition,
    image-display, and movement backends. Normal hardware execution requires
    an accessible PWM controller and connected motors. ``Movement`` is created
    with ``allow_uncalibrated=True`` because obtaining calibration is the
    purpose of this activity. If movement initialization fails, construction
    falls back to loading the motor map through ``load_motor_calibration``;
    this fallback does not itself guarantee that hardware execution will work.

Command units and safety:
    Although node data and the public API use the historical name ``angle``,
    these values are commands in the movement backend's native calibration
    units, not necessarily degrees. For PCA9685-based configurations they
    represent PWM counts. This module does not convert joint angles to PWM,
    detect mechanical endpoints, or impose additional travel limits. Endpoint
    detection depends on the operator, so run the wizard with appropriate
    supervision and reference images.

Persistence:
    ``update`` records channel assignments and endpoints and computes the
    neutral command as ``(min + max) // 2``. ``done`` delegates disk persistence
    to ``save_motor_calibration``. It retains the existing completion policy:
    all channel-bearing motor entries and the overall system are marked
    calibrated when the graph completes, including entries not visited during
    this session.

Example:
    Run a supervised calibration using the default starting command::

        python -m gigi.verification.hardware.calibrate_motors

    A positional integer overrides the starting command::

        python -m gigi.verification.hardware.calibrate_motors 300
"""

import os
import sys
import json
import logging
from typing import Optional, Any

from gigi.activities.scripted.engine import Script
from gigi.activities.scripted.script_graph import ScriptGraph
from gigi.core.robot import Character
from gigi.hardware.calibration import load_motor_calibration, save_motor_calibration
from gigi.core.config import PROJECT_ROOT

# --- Activity configuration ---

logger = logging.getLogger(__name__)

activity_name = "Motor Calibration"


# --- Calibration graph and state handlers ---

class MotorCalibration(ScriptGraph):
    """Stateful dialogue graph for identifying and calibrating robot motors.

    The inherited ``data`` mapping holds the motor calibration map. Graph node
    attributes hold mutable PWM commands used by the custom transition handlers.
    Construction loads motor data but leaves graph construction to
    ``init_graph``, allowing callers to set ``base_angle`` beforehand.

    Args:
        movement: Optional movement backend exposing ``motor_map``. When absent
            or false-valued, an uncalibrated-capable ``Movement`` is created.
            If that fails, the calibration loader supplies the motor map.

    Attributes:
        movement: Supplied or initialized movement backend.
        motor_words: JSON-formatted recognition vocabulary containing logical
            joint names with underscores replaced by spaces and ``[unk]``.
        number_motors: Number of motor entries plus the unknown-word token.
        base_angle: Starting command for each movement node; defaults to 300.

    Raises:
        Exception: Errors from superclass initialization, fallback calibration
            loading, or an incompatible motor map propagate. Errors while
            initializing the default movement backend are logged before the
            fallback is attempted.

    Example:
        Construct and configure a graph before attaching it to ``Script``::

            graph = MotorCalibration(movement=movement_backend)
            graph.base_angle = 300
            graph.init_graph()
            graph.add_function("change", graph.change)
            graph.add_function("update", graph.update)
            graph.add_done()
    """

    def __init__(self, movement: Optional[Any] = None) -> None:
        """Initialize the graph container and obtain the motor calibration map.

        Args:
            movement: Optional backend with a ``motor_map`` attribute.

        Returns:
            None.

        Raises:
            Exception: Initialization or calibration-loading errors not handled
                by the default movement initialization fallback.
        """
        super().__init__()

        self.movement = movement
        if not self.movement:
            try:
                from gigi.expression.movement import Movement
                self.movement = Movement(allow_uncalibrated=True)
                self.data['motors'] = self.movement.motor_map
            except Exception as e:
                logger.warning(f"Could not initialize Movement with allow_uncalibrated: {e}")
                self.data['motors'] = load_motor_calibration()
        else:
            self.data['motors'] = getattr(self.movement, "motor_map", load_motor_calibration())

        # Recognition labels must match the spoken joint names on graph edges.
        self.motor_words = "[" + " ".join(["\"%s\"," % m.replace("_", " ") for m in self.data['motors']]) + "\"[unk]\"]"
        self.number_motors = len(self.data['motors']) + 1
        self.base_angle = 300

    # --- Graph construction ---

    def init_graph(self) -> None:
        """Build the introduction, channel scan, endpoint loops, and ending.

        Channels are visited in ascending order from 0 to 15. Each channel is
        commanded to ``base_angle`` and the user is asked whether anything
        moved. A ``no`` advances to the next channel; a ``yes`` asks for the
        logical joint name and selects that joint's calibration subgraph.

        Each joint subgraph displays a maximum-pose reference image and nudges
        its maximum movement node by +10 before every endpoint question.
        Repeated ``no`` responses continue that loop; ``yes`` records the
        maximum. The minimum-pose loop similarly nudges by -10 and records the
        minimum, then clears the reference image and advances to the next
        channel. After channel 15, the graph reaches its terminal node.

        Maximum and minimum movement nodes each start independently at
        ``base_angle``. The minimum search therefore does not start from the
        maximum recorded during the preceding search. Node commands are
        mutable, so repeated loop visits accumulate their respective nudges.

        Recognition vocabularies include ``[unk]``, but this method does not
        create explicit unknown-response edges; recognition and unmatched-edge
        behavior are left to the script engine.

        Args:
            None.

        Returns:
            None. Nodes and edges are added to ``self.graph``.

        Raises:
            AttributeError: If the inherited graph does not support the required
                node and edge operations.
            KeyError: If the motor map is missing from ``self.data``.
            TypeError: If motor names or graph data have incompatible types.
        """
        # Introduce the supported joints before scanning physical channels.
        self.graph.add_node("start", type="speak", text="Hi, let's calibrate my motors, together.")
        text = [
            "I am going to move one motor at a time and ask you which joint it is.",
            "It can be either my neck which moves my head.",
            "It can be my torso.",
            "It can be my left or right shoulders.",
            "It can be my left or right elbows.",
            "Let's try"
        ]
        for i, t in enumerate(text):
            self.graph.add_node("text_%d" % i, type="speak", text=t)
            if i > 0:
                self.graph.add_edge("text_%d" % (i-1), "text_%d" % i, label="text_link_%d_%d" % (i-1, i))

        self.graph.add_edge("start", "text_0", label="start speak")
        self.graph.add_edge("text_%d" % (len(text)-1), "channel_move_0", label="start speak")

        # PCA9685 exposes 16 output channels. Each channel has its own dialogue
        # and joint-specific endpoint loops, selected by recognition edge labels.
        for channel_idx in range(16):
            # Move the channel and ask whether the operator observed movement.
            self.graph.add_node("channel_move_%d" % channel_idx, type="move",
                                motors={channel_idx: self.base_angle})

            self.graph.add_node("channel_ask_%d" % channel_idx, type="speak", text="Did something move, say yes or no.")
            self.graph.add_edge("channel_move_%d" % channel_idx,
                                "channel_ask_%d" % channel_idx,
                                label="move ask confirmation %d" % channel_idx)

            self.graph.add_node("confirmation_moved_%d" % channel_idx, type="hear", words='["yes", "no", "[unk]"]')
            self.graph.add_edge("channel_ask_%d" % channel_idx,
                                "confirmation_moved_%d" % channel_idx,
                                label="ask hear confirmation %d" % channel_idx)

            # No observed movement skips calibration for this physical channel.
            self.graph.add_node("channel_not_moved_%d" % channel_idx, type="speak", text="Trying again.")
            self.graph.add_edge("confirmation_moved_%d" % channel_idx,
                                "channel_not_moved_%d" % channel_idx,
                                label="no")

            if channel_idx < 15:
                self.graph.add_edge("channel_not_moved_%d" % channel_idx,
                                    "channel_move_%d" % (channel_idx + 1),
                                    label="trying next one")
            else:
                self.graph.add_edge("channel_not_moved_%d" % channel_idx,
                                    "finished",
                                    label="tried last one")

            # Recognition maps an observed physical channel to a logical joint.
            self.graph.add_node("channel_moved_%d" % channel_idx, type="speak", text="which joint?")
            self.graph.add_edge("confirmation_moved_%d" % channel_idx,
                                "channel_moved_%d" % channel_idx,
                                label="yes")

            self.graph.add_node("confirmation_joint_%d" % channel_idx, type="hear", words=self.motor_words)
            self.graph.add_edge("channel_moved_%d" % channel_idx,
                                "confirmation_joint_%d" % channel_idx,
                                label="what moved")

            for w in self.data['motors'].keys():
                self.graph.add_node("start_calibrate_%s_%d" % (w, channel_idx), type="speak",
                                    text="Excellent. Now we will calibrate the %s motor." % w.replace("_", " "))
                self.graph.add_edge("confirmation_joint_%d" % channel_idx,
                                    "start_calibrate_%s_%d" % (w, channel_idx),
                                    label=w.replace("_", " "))

                # Maximum endpoint: show the target pose, increment the command,
                # move, and loop until the user confirms the pose was reached.
                self.graph.add_node("show_max_%s_%d" % (w, channel_idx), type="show",
                                    image="%s_max.jpg" % w)
                self.graph.add_edge("start_calibrate_%s_%d" % (w, channel_idx),
                                    "show_max_%s_%d" % (w, channel_idx),
                                    label="show max %s" % w)

                self.graph.add_node("explain_max_%s_%d" % (w, channel_idx), type="speak",
                                    text="I will move my motor until it reaches this position.")
                self.graph.add_edge("show_max_%s_%d" % (w, channel_idx),
                                    "explain_max_%s_%d" % (w, channel_idx),
                                    label="explain max %s" % w)

                self.graph.add_node("channel_change_max_%s_%d" % (w, channel_idx), type="change",
                                    what="angle", by=10)
                self.graph.add_edge("explain_max_%s_%d" % (w, channel_idx),
                                    "channel_change_max_%s_%d" % (w, channel_idx),
                                    label="change max %s" % w)

                self.graph.add_node("channel_move_max_%s_%d" % (w, channel_idx), type="move",
                                    motors={channel_idx: self.base_angle})
                self.graph.add_edge("channel_change_max_%s_%d" % (w, channel_idx),
                                    "channel_move_max_%s_%d" % (w, channel_idx),
                                    label="move max %s" % w)

                self.graph.add_node("channel_ask_max_%s_%d" % (w, channel_idx), type="speak",
                                    text="Did the %s reach the shown position? Say yes or no." % w.replace("_", " "))
                self.graph.add_edge("channel_move_max_%s_%d" % (w, channel_idx),
                                    "channel_ask_max_%s_%d" % (w, channel_idx),
                                    label="move ask confirmation max %d %s" % (channel_idx, w))

                self.graph.add_node("confirmation_moved_max_%s_%d" % (w, channel_idx), type="hear",
                                    words='["yes", "no", "[unk]"]')
                self.graph.add_edge("channel_ask_max_%s_%d" % (w, channel_idx),
                                    "confirmation_moved_max_%s_%d" % (w, channel_idx),
                                    label="ask hear confirmation_%s_%d" % (w, channel_idx))

                self.graph.add_edge("confirmation_moved_max_%s_%d" % (w, channel_idx),
                                    "channel_change_max_%s_%d" % (w, channel_idx),
                                    label="no")

                self.graph.add_node("update_max_%s_%d" % (w, channel_idx), type="update",
                                    channel=channel_idx, motor=w, what="max")
                self.graph.add_edge("confirmation_moved_max_%s_%d" % (w, channel_idx),
                                    "update_max_%s_%d" % (w, channel_idx),
                                    label="yes")

                # Minimum endpoint uses an independent command initialized at
                # base_angle and decremented on each pass through its loop.
                self.graph.add_node("show_min_%s_%d" % (w, channel_idx), type="show",
                                    image="%s_min.jpg" % w)
                self.graph.add_edge("update_max_%s_%d" % (w, channel_idx),
                                    "show_min_%s_%d" % (w, channel_idx),
                                    label="yes")

                self.graph.add_node("explain_min_%s_%d" % (w, channel_idx), type="speak",
                                    text="Excellent. Let us do the other side. I will move my motor until it reaches this position.")
                self.graph.add_edge("show_min_%s_%d" % (w, channel_idx),
                                    "explain_min_%s_%d" % (w, channel_idx),
                                    label="explain min %s" % w)

                self.graph.add_node("channel_change_min_%s_%d" % (w, channel_idx), type="change",
                                    what="angle", by=-10)
                self.graph.add_edge("explain_min_%s_%d" % (w, channel_idx),
                                    "channel_change_min_%s_%d" % (w, channel_idx),
                                    label="change min %s" % w)

                self.graph.add_node("channel_move_min_%s_%d" % (w, channel_idx), type="move",
                                    motors={channel_idx: self.base_angle})
                self.graph.add_edge("channel_change_min_%s_%d" % (w, channel_idx),
                                    "channel_move_min_%s_%d" % (w, channel_idx),
                                    label="move min %s" % w)

                self.graph.add_node("channel_ask_min_%s_%d" % (w, channel_idx), type="speak",
                                    text="Did the %s reach the shown position? Say yes or no." % w.replace("_", " "))
                self.graph.add_edge("channel_move_min_%s_%d" % (w, channel_idx),
                                    "channel_ask_min_%s_%d" % (w, channel_idx),
                                    label="move ask confirmation min %d %s" % (channel_idx, w))

                self.graph.add_node("confirmation_moved_min_%s_%d" % (w, channel_idx), type="hear",
                                    words='["yes", "no", "[unk]"]')
                self.graph.add_edge("channel_ask_min_%s_%d" % (w, channel_idx),
                                    "confirmation_moved_min_%s_%d" % (w, channel_idx),
                                    label="ask hear confirmation_%s_%d" % (w, channel_idx))

                self.graph.add_edge("confirmation_moved_min_%s_%d" % (w, channel_idx),
                                    "channel_change_min_%s_%d" % (w, channel_idx),
                                    label="no")

                self.graph.add_node("update_min_%s_%d" % (w, channel_idx), type="update",
                                    channel=channel_idx, motor=w, what="min")
                self.graph.add_edge("confirmation_moved_min_%s_%d" % (w, channel_idx),
                                    "update_min_%s_%d" % (w, channel_idx),
                                    label="yes")

                # Clear the reference image before continuing the channel scan.
                self.graph.add_node("stop_show_%s_%d" % (w, channel_idx), type="show", image=None)
                self.graph.add_edge("update_min_%s_%d" % (w, channel_idx),
                                    "stop_show_%s_%d" % (w, channel_idx),
                                    label="stop show")

                self.graph.add_node("congratulate_%s_%d" % (w, channel_idx), type="speak",
                                    text="Excellent. We calibrated the %s motor together. Let us continue." % w.replace("_", " "))
                self.graph.add_edge("stop_show_%s_%d" % (w, channel_idx),
                                    "congratulate_%s_%d" % (w, channel_idx),
                                    label="congratulate %s" % w)

                if channel_idx < 15:
                    self.graph.add_edge("congratulate_%s_%d" % (w, channel_idx),
                                        "channel_move_%d" % (channel_idx + 1),
                                        label="trying next one")
                else:
                    self.graph.add_edge("congratulate_%s_%d" % (w, channel_idx),
                                        "finished",
                                        label="tried last one")

        self.graph.add_node("finished", type="speak", text="That was an amazing effort. I am now calibrated.")
        self.graph.add_node("The End", type="end")
        self.graph.add_edge("finished", "The End", label="finished")

    # --- Script engine transition callbacks ---

    def change(self, current_node: str, current_data: dict[str, Any], data_: Any) -> str:
        """Nudge the command stored in the next movement node.

        This callback changes graph state; the following ``move`` node performs
        the hardware operation. The channel is parsed from the final component
        of the current node's name. Graph construction guarantees one outgoing
        edge to a movement node containing that channel.

        Args:
            current_node: Active change-node identifier, ending in ``_<channel>``.
            current_data: Node attributes containing ``what`` and, for an angle
                change, the signed increment ``by`` in backend command units.
            data_: Script engine callback context; unused by this handler.

        Returns:
            Identifier of the first outgoing node. If ``what`` is ``"angle"``,
            its stored command has been incremented before returning.

        Raises:
            IndexError: If the current node has no outgoing edge.
            KeyError: If required node attributes or motor commands are absent.
            ValueError: If the node suffix cannot be parsed as a channel number.
            TypeError: If the stored command and increment cannot be added.
        """
        edges = self.graph.out_edges(current_node, data=True)
        next_node = list(edges)[0][1]
        current_channel = int(current_node.split("_")[-1])
        change_what = current_data["what"]
        current_angle = self.graph.nodes[next_node]["motors"][current_channel]
        if change_what == "angle":
            # Mutating the movement node makes subsequent loop passes cumulative.
            self.graph.nodes[next_node]["motors"][current_channel] = current_angle + current_data["by"]
        return next_node

    def update(self, current_node: str, current_data: dict[str, Any], data_: Any) -> str:
        """Record a confirmed channel assignment and endpoint in memory.

        The endpoint command is read from the matching movement node rather
        than from recognition output. Recording a minimum marks the motor
        calibrated and computes its neutral PWM command using integer midpoint
        arithmetic: ``(min + max) // 2``. Missing midpoint inputs retain the
        existing fallback values of 200 for minimum and 400 for maximum.

        This callback does not persist to disk or validate mechanical range
        ordering; persistence occurs in ``done``.

        Args:
            current_node: Active update-node identifier ending in the channel.
            current_data: Attributes containing ``motor`` (logical joint name),
                ``channel`` (physical channel), and ``what`` (``"min"`` or
                ``"max"``).
            data_: Script engine callback context; unused by this handler.

        Returns:
            Identifier of the first outgoing node after updating the motor map.

        Raises:
            KeyError: If motor data, movement nodes, or required attributes are
                absent.
            ValueError: If the node suffix cannot be parsed as a channel number.
            TypeError: If endpoint values do not support midpoint arithmetic.
            IndexError: If the update node has no outgoing edge.
        """
        self.data['motors'][current_data['motor']]['channel'] = current_data['channel']
        motor_name = "channel_move_%s_%s_%d" % (current_data['what'], current_data['motor'], current_data['channel'])
        current_channel = int(current_node.split("_")[-1])
        angle = self.graph.nodes[motor_name]['motors'][current_channel]
        self.data['motors'][current_data['motor']][current_data['what']] = angle
        if current_data['what'] == 'min':
            self.data['motors'][current_data['motor']]['calibrated'] = True
            # Floor division keeps the neutral command integral for integer PWM
            # endpoints, including when their sum is odd.
            m_min = self.data['motors'][current_data['motor']].get('min', 200)
            m_max = self.data['motors'][current_data['motor']].get('max', 400)
            self.data['motors'][current_data['motor']]['center'] = (m_min + m_max) // 2

        edges = self.graph.out_edges(current_node, data=True)
        next_node = list(edges)[0][1]
        logger.info(f"Updated {current_data['motor']} {current_data['what']} = {angle}")
        return next_node

    # --- Completion and persistence ---

    def done(self) -> None:
        """Mark completion and save the motor calibration through the helper.

        Adds ``system_calibrated=True`` and a local ISO-format ``calibrated_at``
        timestamp to the save payload, marks every dictionary entry containing
        a channel as calibrated, prints the payload, and delegates writing the
        robot-local calibration file to ``save_motor_calibration``.

        The payload is a shallow copy: top-level completion metadata is added
        only to the payload, while nested motor calibration flags also update
        the in-memory motor map. Completion does not check whether every motor
        was identified or both endpoints were measured during this session.

        Args:
            None.

        Returns:
            None. The helper's saved path is printed rather than returned.

        Raises:
            KeyError: If the in-memory motor map is missing.
            TypeError: If the payload cannot be converted or JSON serialized.
            OSError: If output or calibration-file persistence fails.
            Exception: Other validation or persistence errors raised by
                ``save_motor_calibration`` propagate to the caller.
        """
        import datetime
        print("\n[MotorCalibration] Calibration routine complete. Persisting parameters:")
        save_payload = dict(self.data["motors"])
        save_payload["system_calibrated"] = True
        save_payload["calibrated_at"] = datetime.datetime.now().isoformat()
        for k, v in save_payload.items():
            if isinstance(v, dict) and "channel" in v:
                v["calibrated"] = True
        print(json.dumps(save_payload, indent=4))
        saved_path = save_motor_calibration(save_payload)
        print(f"[MotorCalibration] SUCCESS: Saved local calibration to: {saved_path}")


# --- Activity entry point ---

def main(base_angle: int = 300, run_script: bool = True) -> None:
    """Prepare and optionally run the interactive calibration activity.

    Constructs the calibration graph, sets the starting command before graph
    nodes are created, registers custom handlers and the completion hook, and
    creates the activity's ``Character`` and ``Script``. Speech generation and
    asset checks occur regardless of whether execution is requested.

    Args:
        base_angle: Initial command for channel probes and both endpoint
            movement nodes, in the movement backend's native calibration units.
        run_script: If True, execute the prepared script. If False, only prepare
            speech and check assets; backend initialization still occurs, so
            this is not a hardware-independent dry run.

    Returns:
        None.

    Raises:
        Exception: Unhandled graph, calibration-loading, character, speech,
            asset, hardware, script execution, or persistence errors propagate.

    Example:
        Prepare the activity without entering the dialogue loop::

            main(base_angle=300, run_script=False)
    """
    print("=" * 60)
    print("      Gigi Interactive Motor Calibration Wizard")
    print("=" * 60)
    mcsg = MotorCalibration()
    mcsg.base_angle = base_angle
    mcsg.init_graph()
    mcsg.add_function("change", mcsg.change)
    mcsg.add_function("update", mcsg.update)
    mcsg.add_done()

    fuzzy = Character(activity=activity_name, gender='female')
    script = Script(graph=mcsg, character=fuzzy)
    script.generateAllSpeech()
    script.check_assets()
    if run_script:
        print("[MotorCalibration] Running calibration session...")
        script.run()


if __name__ == "__main__":
    # Preserve the positional digit-only override; other arguments leave the
    # default starting command unchanged.
    angle = 300
    if len(sys.argv) > 1 and sys.argv[1].isdigit():
        angle = int(sys.argv[1])
    main(base_angle=angle)
