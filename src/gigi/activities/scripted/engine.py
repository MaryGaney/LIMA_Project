"""Execute graph-authored activities using the Gigi robot's subsystem interfaces.

This module connects scripted activity definitions to the robot runtime. A
``Script`` wraps an initialized graph provider exposing ``graph`` and ``data``.
The graph uses the NetworkX-style node and outgoing-edge APIs; its nodes describe
actions or sensory operations, and its labeled edges describe state transitions.

The execution model is a synchronous directed-graph state machine:

* Custom node handlers compute their own next-node identifier.
* Hearing nodes select transitions from recognized text or a conversation reply.
* Vision nodes select transitions from detection results.
* Nested scripts run another activity graph before advancing.
* Action nodes submit speech, motion, and display requests together to the robot.

The engine delegates hardware access, timing, speech synthesis, hearing, vision,
conversation services, and action coordination to ``GigiRobot``. Consequently,
the enabled node types determine which robot subsystems and external services
must be available. Graph definitions must supply the fields required by their
node types and compatible edge labels.

Nested graph providers are loaded with ``importlib``. The loader first tries the
``gigi.activities.scripted`` namespace, then falls back to the supplied package
name after ``ModuleNotFoundError``. This compatibility behavior permits both
built-in and externally importable activity modules; it also applies when a
dependency inside the first import is missing (BUG-261007-20).

Asset helpers use filesystem existence checks and the configured ``ASSETS_DIR``.
They retain the legacy, working-directory-relative activity asset lookup. They
do not decode media, download assets, or verify hardware readiness.

Design notes:
    Graph definitions remain authoritative: this engine does not validate or
    rewrite their transition topology. Node type names are normalized in place,
    and custom handlers share the provider's mutable ``data`` dictionary.
    Exceptions propagate to the caller; completion callbacks and robot shutdown
    execute after normal traversal, not as exception-safe cleanup.
"""

# --- Dependencies and asset locations ---

from os.path import exists
import sys
import importlib
import json
from typing import Any

from gigi.core.robot import GigiRobot as Character
from gigi.core.config import ASSETS_DIR

audio_path: str = str(ASSETS_DIR / "speech" / "audio") + "/"
image_folder_path: str = str(ASSETS_DIR) + "/"


# --- Graph execution engine ---

class Script:
    """Run an initialized activity graph against a Gigi robot.

    A graph provider supplies ``graph`` and ``data`` attributes. ``graph`` must
    support ``nodes[node_id]``, ``nodes(data=True)``, and
    ``out_edges(node_id, data=True)``. ``data['types']`` maps normalized custom
    type names to handlers and may also hold values used for text substitution.

    Node schema:
        ``type`` is a string or a nonempty collection of strings. Built-in
        action types can be combined; custom and sensory branches take priority
        over action processing.

        * ``hear``: Optional ``words``, ``silence``, or ``conversation`` fields,
          plus an optional ``timeout`` in seconds (default: 10).
        * ``find``: Required ``what`` (for example, ``face`` or ``qr``), optional
          ``timeout`` (default: -1, interpreted by the vision subsystem), and
          optional ``guidance``.
        * ``speak``: Required ``text``.
        * ``audio``: Required ``audio`` filename, passed to the viseme subsystem.
        * ``move``: Required ``motors`` sequence name or motor-to-angle mapping.
        * ``show``: A ``caption``, ``image``, or ``video`` value, checked in that
          order; only the first present display field is submitted.
        * ``face``: Required ``face`` sequence name, configuration dictionary,
          or parts specification.
        * ``script``: Required ``script`` mapping with ``package_name`` and
          ``class_name``, and an ``activity`` identifier for the nested script.

        Any node may supply ``pause={'before': seconds, 'after': seconds}``.
        Pauses require a character. Text, caption, and conversation fields
        containing ``%`` use the text after the final ``%`` as a lookup key in
        ``data['types']``; this is a whole-value lookup, not interpolation.

    Transition schema:
        Outgoing edges are ``(source, destination, attributes)`` triples.
        Sensory edges require a ``label``. Hearing uses exact recognized-text
        matching or substring matching against a conversation response; vision
        uses ``yes``, ``no``, or detected-result keys. Edge iteration order
        determines the first match and the default action/hearing destination.

    Args:
        graph: Initialized graph provider. Although the default is ``None`` for
            compatibility, construction requires a provider with ``graph`` and
            ``data`` attributes.
        character: Robot instance used for sensory and action operations.
            Character-free execution is limited to paths that do not require
            robot subsystems or pauses.
        activity: Optional activity identifier passed to
            ``character.set_activity`` when truthy.

    Attributes:
        graph: Directed graph referenced from the provider.
        data: Shared activity data referenced from the provider.
        character: Robot instance, or ``None``.
        activity: Activity identifier supplied at construction.

    Examples:
        With an initialized graph provider and configured robot::

            provider.init_graph()
            script = Script(graph=provider, character=robot, activity="Greeting")
            script.generateAllSpeech()
            script.run(start_node="start")
    """

    # --- Initialization ---

    def __init__(
        self,
        graph: Any = None,
        character: Character | None = None,
        activity: Any = None,
    ) -> None:
        """Bind the graph provider and optionally select the robot activity.

        Args:
            graph: Provider exposing an initialized ``graph`` and ``data``.
            character: Robot instance to receive execution requests.
            activity: Optional activity identifier; truthy values immediately
                select that activity on the supplied character.

        Returns:
            None.

        Raises:
            AttributeError: If the provider lacks required attributes, or a
                truthy activity is supplied without a compatible character.
            Exception: If the robot's activity-selection operation fails.
        """
        self.graph: Any = graph.graph
        self.data: dict[str, Any] = graph.data
        self.character: Character | None = character
        self.activity: Any = activity
        if activity:
            self.character.set_activity(activity)

    # --- State-machine traversal ---

    def run(self, start_node: Any = "start") -> None:
        """Traverse the graph synchronously from the specified starting node.

        Traversal stops before processing the reserved ``"The End"`` node, or
        when the current node has no outgoing edges. Consequently, an ordinary
        leaf node's actions are not executed. Cycles are allowed and there is no
        step limit; graph authors must provide an eventual exit when required.

        Branch priority is custom handler, hearing, vision, nested script, then
        combined robot actions. A custom handler is called with ``current_node``,
        ``current_data``, and ``data_`` keyword arguments and must return the next
        node identifier. Vision paths must supply a matching outgoing edge;
        unlike hearing, they do not establish a fallback destination.

        Normal completion invokes ``data['done_fun']`` when present, then calls
        ``character.stop_character()`` if a character is bound. These operations
        are not guaranteed when traversal or the completion callback raises.

        Args:
            start_node: Identifier of the initial graph node.

        Returns:
            None.

        Raises:
            KeyError: If a referenced node, required node field, shared-data
                entry, or sensory edge label is missing.
            IndexError: If the node's type collection is empty, or simulated
                hearing attempts to use an empty word collection.
            AttributeError: If a required robot subsystem or graph API is absent.
            TypeError: If node values, custom handlers, or conversation responses
                are incompatible with the operations performed on them.
            UnboundLocalError: If a path uses a next-node destination before one
                has been assigned, such as an initial unmatched vision branch.
            Exception: If a custom handler, imported activity, robot operation,
                or completion callback fails.
        """
        current_node = start_node
        visited = []  # Execution history; intentionally not used as a cycle limit.

        try:
            while current_node != "The End":
                print("current_node:", current_node)
                current_data = self.graph.nodes[current_node]
                edges = self.graph.out_edges(current_node, data=True)
                print("Edges:", edges)
                if len(edges) == 0:
                    break

                # Collect action requests into one robot-coordinated submission.
                node_data = {
                    'viseme': None,
                    'face': None,
                    'audio': None,
                    'movement': None,
                    'caption': None,
                    'image': None,
                    'video': None
                }

                visited.append(current_node)
                print("Current node data: ", current_data)

                # Normalize the graph's stored type value, not a detached copy.
                if isinstance(current_data['type'], str):
                    current_data['type'] = [current_data['type']]
                current_data['type'] = [k.lower() for k in current_data['type']]
                print("Current node data type: ", current_data['type'])

                if 'pause' in current_data:
                    if 'before' in current_data['pause']:
                        self.character.idle(duration=current_data['pause']['before'])

                # Custom types take precedence and own their transition decision.
                if current_data["type"][0] in self.data['types']:
                    print("Custom type: ", current_data["type"][0])
                    next_node = self.data['types'][current_data['type'][0]](
                        current_node=current_node,
                        current_data=current_data,
                        data_=self.data
                    )

                # --- Sensory branches ---

                elif "hear" in current_data['type']:
                    if self.character:
                        if self.character.hearing:
                            if "words" in current_data:
                                print("Hear, listening for one of the following: ", current_data["words"])
                                self.character.hearing.words = current_data["words"]
                            elif "silence" in current_data:
                                print("Hear, listening for silence...")
                                self.character.hearing.words = None
                            elif "conversation" in current_data:
                                print("Hear, listening for response ...")
                                self.character.hearing.words = None

                            if 'timeout' in current_data:
                                timeout = current_data['timeout']
                            else:
                                timeout = 10
                            self.character.listen_backchannel(timeout=timeout)

                            # Use the hearing subsystem's latest available result.
                            if len(self.character.hearing.texts) == 0:
                                output = 'timeout'
                            else:
                                output = self.character.hearing.texts[-1]
                            print("hear output: ", output)
                        else:
                            # A robot without hearing simulates the first configured word.
                            words = current_data["words"]
                            if isinstance(words, str):
                                words = json.loads(words)
                            output = words[0]
                            print("Simulated hear output: ", output)

                        is_conversation = False
                        response = None
                        if "conversation" in current_data:
                            if '%' in current_data['conversation']:
                                local_var = current_data['conversation'].split('%')[-1].strip()
                                print(f'local_var: {local_var}')
                                if local_var in self.data['types']:
                                    print(f"prompt: {self.data['types'][local_var]}")
                                    prompt_data = self.data['types'][local_var].replace("RESPONSE", output)
                                    print(f'prompt data: {prompt_data}')
                                    response = self.character.conv.get_response_with_tts_sync(prompt_data)
                                    print(f'response: {response}')
                                    is_conversation = True

                        # Default to the first edge; the first matching label overrides it.
                        # Conversation labels are substrings, not exact reply matches.
                        next_node = list(edges)[0][1]
                        for u, v, data in edges:
                            if is_conversation:
                                if data['label'] in response:
                                    next_node = v
                                    break
                            else:
                                if data['label'] == output:
                                    next_node = v
                                    break

                        # Preserve the multiplication activity's per-round telemetry.
                        # Correctness follows the selected YES destination, not a new
                        # arithmetic comparison performed by this engine.
                        if self.character and self.character.activity_name == 'Game_Multiplication' and is_conversation:
                            import time

                            q_text = self.data['types'].get('text', '')
                            correct_val = self.data['types'].get('the_answer', '')

                            is_correct = "NO"
                            for u, v, data in edges:
                                if data['label'] == 'YES' and next_node == v:
                                    is_correct = "YES"
                                    break

                            mult_logs = self.data.get('_mult_logs', [])
                            mult_logs.append({
                                "question": q_text,
                                "correct_answer": correct_val,
                                "user_response": output,
                                "is_correct": is_correct,
                                "timestamp": time.strftime("%H:%M:%S")
                            })
                            self.data['_mult_logs'] = mult_logs
                            self.character.log_variable("math_rounds", mult_logs)

                elif "find" in current_data['type']:
                    print("Looking for %s..." % current_data['what'])
                    next_node = list(edges)[0][1]
                    if self.character:
                        what = current_data['what']
                        timeout = -1
                        if 'timeout' in current_data:
                            timeout = current_data['timeout']
                        if 'guidance' in current_data:
                            self.character.face.guidance = current_data['guidance']
                        found_something = self.character.lookat_something(
                            what=what,
                            timeout=timeout
                        )
                        self.character.face.guidance = None
                        print(f"Found something: {found_something}, details: {self.character.vision.found[what]}")

                        # Evaluate edges in graph order. A generic yes edge also
                        # transfers detection details to its destination node.
                        for u, v, data in edges:
                            if found_something and data['label'] == 'yes':
                                next_node = v
                                self.graph.nodes[v]['found'] = self.character.vision.found[what]
                                break
                            if not found_something and data['label'] in ('no', 'timeout'):
                                next_node = v
                                break
                            if found_something and data['label'] in self.character.vision.found[what].keys():
                                next_node = v
                                break

                # --- Nested activity loading ---

                elif "script" in current_data['type']:
                    print("Running script: ", current_data['script'], ". Activity name:", current_data['activity'])
                    pkg_name = current_data['script']['package_name']

                    # BUG-261007-20: retain namespaced loading followed by the
                    # external-module fallback. ModuleNotFoundError can originate
                    # from either the requested module or one of its dependencies.
                    try:
                        scriptGraph_package = importlib.import_module(f"gigi.activities.scripted.{pkg_name}")
                    except ModuleNotFoundError:
                        scriptGraph_package = importlib.import_module(pkg_name)

                    scriptGraph_instance = getattr(
                        scriptGraph_package,
                        current_data['script']['class_name']
                    )()
                    scriptGraph_instance.init_graph()
                    script_instance = Script(
                        graph=scriptGraph_instance,
                        character=self.character,
                        activity=current_data['activity']
                    )
                    # Nested execution uses the same robot and its normal lifecycle;
                    # the parent activity is not automatically restored afterward.
                    script_instance.run()
                    next_node = list(edges)[0][1]

                # --- Combined action dispatch ---

                elif self.character:
                    if "speak" in current_data['type']:
                        print("Speak: ", current_data['text'])
                        if '%' in current_data['text']:
                            local_var = current_data['text'].split('%')[-1].strip()
                            if local_var in self.data['types']:
                                text_data = self.data['types'][local_var]
                            else:
                                text_data = ""
                        else:
                            text_data = current_data['text']
                        node_data['viseme'] = {'text': text_data, 'file': None}

                    if "audio" in current_data['type']:
                        print("Audio: ", current_data['audio'])
                        # Audio and speech share the viseme request slot. If both
                        # types are present, the audio request takes precedence.
                        node_data['viseme'] = {'file': current_data['audio'], 'text': None}

                    if "move" in current_data['type']:
                        print("Move motors  ", current_data['motors'])
                        node_data['movement'] = current_data['motors']

                    if "show" in current_data['type']:
                        if 'caption' in current_data:
                            if '%' in current_data['caption']:
                                local_var = current_data['caption'].split('%')[-1].strip()
                                if local_var in self.data['types']:
                                    caption_data = self.data['types'][local_var]
                                else:
                                    caption_data = ""
                            else:
                                caption_data = current_data['caption']
                            print("Show caption: ", caption_data)
                            node_data['caption'] = {"caption": caption_data}
                        elif 'image' in current_data:
                            print("Show image: ", current_data['image'])
                            node_data['image'] = {"filename": current_data['image']}
                        elif 'video' in current_data:
                            print("Show video: ", current_data['video'])
                            node_data['video'] = {"filename": current_data['video']}

                    if "face" in current_data['type']:
                        print("Show face: ", current_data['face'])
                        if isinstance(current_data['face'], str):
                            node_data['face'] = {'sequence': current_data['face']}
                        elif isinstance(current_data['face'], dict):
                            node_data['face'] = current_data['face']
                        else:
                            node_data['face'] = {'parts': current_data['face']}

                    # Robot subsystems, rather than the graph engine, coordinate
                    # execution of the collected speech, motion, and display data.
                    self.character.run_character(
                        viseme_data=node_data['viseme'],
                        movement_data=node_data['movement'],
                        caption_data=node_data['caption'],
                        image_data=node_data['image'],
                        video_data=node_data['video'],
                        face_data=node_data['face']
                    )
                    next_node = list(edges)[0][1]

                print("-----")
                if current_node == "The End":
                    break
                current_node = next_node

                # The after-pause belongs to the completed node, even though the
                # next destination has already been selected.
                if 'pause' in current_data:
                    if 'after' in current_data['pause']:
                        self.character.idle(duration=current_data['pause']['after'])

            # --- Normal-completion lifecycle ---

            if "done_fun" in self.data:
                self.data["done_fun"]()
        finally:
            if self.character is not None:
                try:
                    self.character.stop_character()
                finally:
                    movement = getattr(self.character, 'movement', None)
                    if movement is not None:
                        movement.release()

    # --- Speech preparation ---

    def generateAllSpeech(self) -> None:
        """Prepare static speech text and recorded audio through the robot.

        All graph nodes with truthy ``text`` or ``audio`` fields are scanned,
        regardless of their node types. Text containing ``%`` is skipped because
        its value is resolved during execution. Each remaining entry is passed
        individually to ``character.speech.update_audio_objects``; duplicates
        are not removed by this method.

        Args:
            None.

        Returns:
            None.

        Raises:
            AttributeError: If a media-bearing graph has no compatible character
                or speech subsystem.
            TypeError: If a text value does not support the string membership
                operation used to detect dynamic text.
            Exception: If speech generation or audio preparation fails.

        Examples:
            Prepare media before graph execution::

                script.generateAllSpeech()
                script.run()
        """
        print("Starting pre-script speech generation.")

        script_texts = [
            attr.get('text')
            for node, attr in self.graph.nodes(data=True)
            if attr.get('text')
        ]
        for text in script_texts:
            print("Generating text: ", text)
            if '%' not in text:
                self.character.speech.update_audio_objects(text=text)

        script_audio = [
            attr.get('audio')
            for node, attr in self.graph.nodes(data=True)
            if attr.get('audio')
        ]
        for audio in script_audio:
            print("Generating audio: ", audio)
            self.character.speech.update_audio_objects(file=audio)

    # --- Asset diagnostics ---

    def check_assets(self) -> None:
        """Print missing-media diagnostics for all graph nodes.

        Each truthy ``audio``, ``image``, or ``video`` field is checked at its
        supplied path first. Audio then falls back to the activity's ``audio``
        directory and the configured speech audio directory. Images and videos
        fall back to the activity's ``face`` directory and ``ASSETS_DIR``.

        The activity directory is ``../Assets/<activity_name>/``, relative to the
        current working directory. Fallbacks retain only the filename, splitting
        on ``/`` as in the legacy graph format. The method neither modifies node
        paths nor returns a validation result. Existing directories also satisfy
        the underlying ``exists`` check.

        Args:
            None.

        Returns:
            None. Diagnostics are printed to standard output.

        Raises:
            AttributeError: If the character has no ``activity_name``, or a media
                value lacks the string operations required by fallback lookup.
            TypeError: If a media value is not accepted by filesystem path checks.
            Exception: If graph iteration or filesystem checking fails.

        Examples:
            Inspect paths before starting an activity::

                script.check_assets()
        """
        missing = False
        script_assets = []
        activity_path = str(ASSETS_DIR / str(self.character.activity_name)) + '/'
        if not exists(activity_path):
            activity_path = f"../Assets/{self.character.activity_name}/"
        for node, attr in self.graph.nodes(data=True):
            if attr.get('audio'):
                audio_file = attr.get('audio')
                if not exists(audio_file):
                    audio_file = activity_path + 'audio/' + audio_file.split('/')[-1]
                if not exists(audio_file):
                    audio_file = audio_path + audio_file.split('/')[-1]
                if not exists(audio_file):
                    print("Missing audio file: ", audio_file)
                    missing = True

            if attr.get('image'):
                image_file = attr.get('image')
                if not exists(image_file):
                    image_file = activity_path + 'face/' + image_file.split('/')[-1]
                if not exists(image_file):
                    image_file = image_folder_path + image_file.split('/')[-1]
                if not exists(image_file):
                    print("Missing image file: ", image_file)
                    missing = True

            if attr.get('video'):
                video_file = attr.get('video')
                if not exists(video_file):
                    video_file = activity_path + 'face/' + video_file.split('/')[-1]
                if not exists(video_file):
                    video_file = image_folder_path + video_file.split('/')[-1]
                if not exists(video_file):
                    print("Missing video file: ", video_file)
                    missing = True

        if not missing:
            print("All assets are present.")


# --- Direct execution ---

if __name__ == "__main__":
    # Activity orchestration is provided by the framework, not a standalone CLI.
    pass
