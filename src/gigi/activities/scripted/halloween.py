"""Define and run Gigi's Halloween-themed interactive robot activity.

The activity is a declarative state graph built on
:class:`gigi.activities.scripted.script_graph.ScriptGraph`. The scripted
execution engine interprets node types to coordinate speech, motion sensing,
motor gestures, facial expressions, audio playback, and image display. This
module describes the interaction; it does not directly control hardware.

Visitors are greeted before the robot waits for motion. Detected motion
triggers a scare gesture, ``scream.wav``, and a Halloween image. The robot then
reassures the visitor, plays ``laugh.wav``, and invites them to take a treat.
The treat interaction is a spoken invitation with a downward look and lowered
arms, not a command to a physical treat dispenser. Subsequent motion checks
allow the interaction to repeat.

Runtime dependencies include the Gigi robot framework, its graph execution
engine, configured speech and audio services, motion sensing, motor control,
and face/image rendering. The deployment must provide the ``wave_hello``,
``look_from_side_to_side``, ``scare``, and ``arms_down`` motor sequences, the
``look_down`` and ``smile`` face sequences, and the referenced audio/image
assets. Asset lookup and timing semantics are delegated to the framework.

The graph retains its generated node identifiers, edge labels, and terminal
fragment so existing offsets and framework call sites remain compatible.
When run directly, the module creates an English-speaking female character,
disables look-at calibration, generates speech, checks assets, and executes
the graph. Importing the module does not create a robot or run the activity.

Examples:
    Build the graph without starting the robot::

        activity = Halloween()
        activity.init_graph()

    Run on a configured robot::

        python -m gigi.activities.scripted.halloween

    Resume from a numbered node::

        python -m gigi.activities.scripted.halloween --offset 7
"""

# --- Framework and standard-library dependencies ---

import json
import sys
import argparse
import shutil

from gigi.core.robot import GigiRobot as Character
from gigi.core.config import CHARACTER_FOLDER
from gigi.expression.face_definitions import basic_sequences
from gigi.activities.scripted.engine import Script
from gigi.activities.scripted.script_graph import ScriptGraph


# --- Activity metadata ---

# Auto-generated activity identity; preserve for framework discovery.
# Name: Halloween
# Character: female
activity_name: str = 'Halloween'


# --- Declarative activity graph ---

class Halloween(ScriptGraph):
    """Describe the Halloween greeting, scare, and treat interaction.

    Nodes declare actions for the script engine rather than executing them
    during graph construction. Motion-search nodes have ``yes`` and ``no``
    branches; all other connected action nodes advance along their declared
    edges. Pauses and motion-search timeouts are interpreted by the engine.

    Args:
        None.

    Attributes:
        graph: Graph supplied by ``ScriptGraph`` and populated by
            :meth:`init_graph`.

    Examples:
        Construct the activity before passing it to the execution engine::

            activity = Halloween()
            activity.init_graph()
            script = Script(graph=activity, character=robot)
            script.run(start_node='start')
    """

    def __init__(self) -> None:
        """Initialize the base graph container without adding activity nodes.

        Args:
            None.

        Returns:
            None.

        Raises:
            Exception: Initialization errors from ``ScriptGraph`` propagate
                unchanged.
        """
        super().__init__()

    def init_graph(self) -> None:
        """Populate the graph with the original Halloween action sequence.

        The first motion check follows the greeting. A timeout takes the
        ``no`` branch back to the greeting; detected motion takes the ``yes``
        branch through the scare, reassurance, and treat invitation. After
        the farewell, a second motion check either repeats the closing
        greeting or starts another scare and treat cycle.

        Node identifiers, action attributes, and edge labels are preserved
        for compatibility with saved offsets and the execution engine.
        This method mutates the inherited graph and performs no robot
        actions itself.

        Args:
            None.

        Returns:
            None.

        Raises:
            KeyError: If a required face sequence is absent from
                ``basic_sequences``.
            Exception: Graph-construction errors from the underlying
                framework propagate unchanged.
        """
        # Entry and greeting: the engine handles character setup and
        # coordinates speech with the named motor sequences.
        self.graph.add_node('start', type=['character'])
        self.graph.add_edge('start', 'Node_2', label='start_2')
        self.graph.add_node('Node_2', type=['speak', 'move'], text='Hello friends! I`m Gigi the robot!', motors='wave_hello')
        self.graph.add_edge('Node_2', 'Node_3', label='Node_2_3')
        self.graph.add_node('Node_3', type=['speak', 'move'], text='Happy Halloween', motors='look_from_side_to_side')
        self.graph.add_edge('Node_3', 'Node_4', label='Node_3_4')

        # The motion-search result selects an outgoing edge by label:
        # "no" retries the greeting, while "yes" triggers the scare.
        self.graph.add_node('Node_4', type=['find'], what='motion', timeout=15)
        self.graph.add_node('Node_5', type=['speak'], text='Hello')
        self.graph.add_edge('Node_4', 'Node_5', label='no')
        self.graph.add_edge('Node_5', 'Node_2', label='Node_5_2')
        self.graph.add_node('Node_6', type=['audio', 'show', 'move'], audio='scream.wav', image='../Assets/Halloween/scary.png', motors='scare')
        self.graph.add_edge('Node_4', 'Node_6', label='yes')
        self.graph.add_edge('Node_6', 'Node_7', label='Node_6_7')

        # Reassure the visitor after the scare, then soften the interaction
        # with laughter and another introduction.
        self.graph.add_node('Node_7', type=['speak'], text='Hope I did not scare you too much')
        self.graph.add_edge('Node_7', 'Node_8', label='Node_7_8')
        self.graph.add_node('Node_8', type=['audio'], audio='laugh.wav')
        self.graph.add_edge('Node_8', 'Node_9', label='Node_8_9')
        self.graph.add_node('Node_9', type=['speak', 'move'], text='I`m Gigi the robot!', motors='wave_hello')
        self.graph.add_edge('Node_9', 'Node_10', label='Node_9_10')

        # Invite the visitor to take a treat. The downward face sequence,
        # lowered arms, and post-action pause support the invitation;
        # no automated dispensing action is declared.
        self.graph.add_node('Node_10', type=['speak', 'face', 'move'], text='You are welcome to take a treat', face=basic_sequences['look_down'], motors='arms_down', pause={'after': 2.5})
        self.graph.add_edge('Node_10', 'Node_11', label='Node_10_11')
        self.graph.add_node('Node_11', type=['speak'], text='Have a great Halloween')
        self.graph.add_edge('Node_11', 'Node_12', label='Node_11_12')
        self.graph.add_node('Node_12', type=['speak', 'move', 'face'], text='Bye Bye', motors='wave_hello', face=basic_sequences['smile'], pause={'after': 7.5})
        self.graph.add_edge('Node_12', 'Node_13', label='Node_12_13')

        # Continue monitoring after the farewell. A timeout repeats the
        # closing sequence; detected motion rejoins the reassurance path
        # after a fresh scare.
        self.graph.add_node('Node_13', type=['find'], what='motion', timeout=15)
        self.graph.add_node('Node_14', type=['speak'], text='Hello')
        self.graph.add_edge('Node_13', 'Node_14', label='no')
        self.graph.add_edge('Node_14', 'Node_11', label='Node_14_11')
        self.graph.add_node('Node_15', type=['audio', 'show', 'move'], audio='scream.wav', image='../Assets/Halloween/scary.png', motors='scare')
        self.graph.add_edge('Node_13', 'Node_15', label='yes')
        self.graph.add_edge('Node_15', 'Node_7', label='Node_15_7')

        # Preserve the original disconnected farewell fragment. Node_16
        # has no incoming edge in the main loop, and Node_17 has no explicit
        # action definition here; its handling remains the engine's concern.
        self.graph.add_node('Node_16', type=['speak'], text='Bye Bye')
        self.graph.add_edge('Node_16', 'Node_17', label='Node_16_17')


# --- Command-line execution ---

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description='Run Monolingual_Ferris script.')
    parser.add_argument('--offset', type=str, help='Offset from a specific node')
    args = parser.parse_args()

    # Preserve the CLI contract: an offset is a node suffix, not a complete
    # node identifier. Without an offset, enter through character setup.
    if not args.offset:
        start_node = 'start'
    else:
        start_node = f"Node_{args.offset}"

    sg = Halloween()
    sg.init_graph()

    fuzzy = Character(child=False, gender='female', activity='Halloween', languages=['en'])
    fuzzy.lookat_calibration = None  # Disable look-at calibration for script runs.

    # Prepare speech and validate assets before handing execution to the
    # engine. Framework failures propagate to the caller without suppression.
    script = Script(graph=sg, character=fuzzy)
    script.generateAllSpeech()
    script.check_assets()
    script.run(start_node=start_node)
