"""Discover scripted activities and prepare their speech and other assets.

This module connects story definitions in ``gigi.activities.scripted`` to the
robot framework's scripted activity engine. ``get_scripts`` reads neighboring
Python files and builds a registry of activity names, module names, and graph
class names without importing or executing the story modules.

Discovery uses a lightweight, line-oriented convention rather than a Python
parser: story files must contain a line beginning with ``activity_name =`` after
whitespace is removed, and a line beginning with ``class ``. The first matching
activity declaration and class declaration are used. Consequently, declarations
should be simple, single-line statements; this scanner does not evaluate Python
expressions or determine whether a class implements the graph interface.

When executed as a script, this module imports each discovered story, constructs
its graph, and calls ``init_graph``. It then creates a ``GigiRobot`` character and
a ``Script`` engine instance, pregenerates speech with ``generateAllSpeech``, and
verifies assets with ``check_assets``. Package-qualified imports are attempted
first, with a local-module fallback for direct execution contexts
(BUG-261007-20).

Dependencies include the Python standard library, the Gigi scripted engine, and
the Gigi robot implementation. Discovery itself only reads local source files,
although importing this module also imports those framework dependencies.
Executing the asset preparation workflow may require the robot configuration,
speech services, hardware integrations, and asset storage used by those
dependencies. This module does not implement speech synthesis or hardware
control directly.

Example:
    Discover activities without running the asset preparation workflow::

        from gigi.activities.scripted.script_assets import get_scripts

        for activity_name, metadata in get_scripts().items():
            print(activity_name, metadata["package_name"])

    Run speech pregeneration and asset verification from the project environment::

        python -m gigi.activities.scripted.script_assets
"""

# --- Framework and filesystem dependencies ---

import os
import re

from gigi.activities.scripted.engine import Script
from gigi.core.robot import GigiRobot as Character


# --- Story discovery ---

def get_scripts() -> dict[str, dict[str, str]]:
    """Scan neighboring Python story files for activity and graph metadata.

    Every ``.py`` file except ``__init__.py`` is considered, including helper
    modules. Files without both a nonempty activity name and a class name are
    omitted. The scanner stops reading each file as soon as both values are
    available, so it does not discover multiple activities in a single file.

    Activity names are extracted from lines whose stripped text starts with
    ``activity_name =``. The text after the first equals sign is stripped of
    surrounding whitespace and quote characters. Class names are extracted
    from the second whitespace-delimited token of a class declaration, with
    any parenthesized base-class portion removed. This is textual extraction,
    not syntax validation: expressions, comments, or unusual declaration
    formatting are not interpreted.

    Module names are filename stems, suitable for the package-qualified import
    performed by the executable workflow below. Duplicate activity names
    overwrite earlier entries in filesystem enumeration order. Each candidate
    filename stem is printed for diagnostic purposes.

    Args:
        None.

    Returns:
        A dictionary keyed by activity name. Each value contains
        ``package_name``, the story's filename without its extension, and
        ``class_name``, the extracted graph class name. Returns an empty
        dictionary if the directory containing this module does not exist.

    Raises:
        OSError: If the directory cannot be listed or a candidate cannot be
            opened or read.
        UnicodeDecodeError: If a candidate file is not valid UTF-8.

    Example:
        For a story containing ``activity_name = "Greeting"`` and
        ``class GreetingGraph(BaseGraph):`` in ``greeting.py``::

            scripts = get_scripts()
            metadata = scripts["Greeting"]
            assert metadata["package_name"] == "greeting"
            assert metadata["class_name"] == "GreetingGraph"
    """
    scripts_folder = os.path.dirname(__file__)
    list_of_scripts_: dict[str, dict[str, str]] = {}
    if not os.path.exists(scripts_folder):
        return list_of_scripts_

    for file_name in os.listdir(scripts_folder):
        if file_name.endswith(".py") and file_name not in (
            "__init__.py",
            "engine.py",
            "script_graph.py",
            "script_assets.py",
        ):
            script_name = os.path.splitext(file_name)[0]
            print("Script name:", script_name)
            file_path = os.path.join(scripts_folder, file_name)

            # Reading source avoids executing stories during discovery.
            with open(file_path, "r", encoding="utf-8") as script_file:
                activity_name: str | None = None
                class_name: str | None = None
                for line in script_file:
                    if re.match(r"^activity_name\s*(?::\s*str\s*)?=", line.strip()):
                        activity_name = (
                            line.split("=")[1].strip().strip('"').strip("'")
                        )
                    if line.strip().startswith("class "):
                        class_name = line.split()[1].split("(")[0]

                    # Register only after both declarations have been found.
                    if activity_name and class_name:
                        list_of_scripts_[activity_name] = {
                            "package_name": script_name,
                            "class_name": class_name,
                        }
                        break

    return list_of_scripts_


# --- Executable speech and asset preparation workflow ---

if __name__ == "__main__":
    list_of_scripts = get_scripts()

    import importlib

    for script_name, script_info in list_of_scripts.items():
        print("Script name:", script_name)
        pkg_name = script_info["package_name"]
        try:
            # Prefer package resolution so story-relative imports work.
            scriptGraph_package = importlib.import_module(
                f"gigi.activities.scripted.{pkg_name}"
            )
        except ModuleNotFoundError:
            # Preserve the direct-execution fallback (BUG-261007-20).
            # This also catches missing dependencies within the first import;
            # errors from the fallback import are allowed to propagate.
            scriptGraph_package = importlib.import_module(pkg_name)

        # Story graphs are constructed without arguments and initialized
        # before being passed to the scripted activity engine.
        scriptGraph_instance = getattr(
            scriptGraph_package, script_info["class_name"]
        )()
        scriptGraph_instance.init_graph()

        fuzzy = Character()
        script_instance = Script(graph=scriptGraph_instance, character=fuzzy)

        # Prepare speech first, then let the engine verify required assets.
        # Failures propagate so an unsuccessful preparation is not hidden.
        script_instance.generateAllSpeech()
        script_instance.check_assets()
