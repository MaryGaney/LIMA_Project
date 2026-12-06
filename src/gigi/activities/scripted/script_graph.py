"""Represent scripted story interactions using a directed NetworkX graph.

This component provides the graph and handler registry used by the robot's
scripted activity layer. ``ScriptGraph.graph`` is a ``networkx.DiGraph`` whose
nodes and directed edges can describe interaction states and their transitions.
Callers populate and traverse the graph; this module does not execute a story
or impose a node or edge attribute schema.

The separate ``data`` dictionary holds three entries:

* ``types`` maps handler names to custom node functions. Consumers define how
  graph nodes refer to these names and what arguments handlers receive.
* ``output`` stores activity output managed by consumers.
* ``done_fun`` holds the completion callback, initially the instance's no-op
  ``done`` method. Consumers are responsible for dispatching this callback.

NetworkX is the only external dependency. This module performs no hardware
access, device discovery, scheduling, or I/O. Registered handlers may integrate
with robot hardware or other software services, but those interactions remain
the responsibility of the caller. Keeping graph structure and executable
handlers separate allows story definitions and execution logic to evolve
independently.
"""

from collections.abc import Callable, Hashable
from typing import Any

import networkx as nx


# --- Scripted Interaction Graph ---


class ScriptGraph:
    """Store a directed story graph and its execution-related metadata.

    Each instance owns an independent graph and dictionaries. Graph structure,
    handler invocation, output management, and completion callback dispatch are
    controlled by the surrounding scripted activity framework.

    Attributes:
        graph (nx.DiGraph): Directed graph of interaction states and transitions.
        data (dict[str, Any]): Mutable execution metadata containing ``types``,
            ``output``, and ``done_fun``. The handler and output dictionaries
            are initially empty.

    Examples:
        >>> story = ScriptGraph()
        >>> story.graph.add_edge("greeting", "farewell")
        >>> story.add_function("speak", lambda text: text)
        >>> story.data["types"]["speak"]("Hello!")
        'Hello!'
        >>> story.add_done(lambda: "finished")
        >>> callback = story.data["done_fun"]
        >>> callback() if callback is not None else None
        'finished'
    """

    # --- Initialization ---

    def __init__(self) -> None:
        """Initialize an empty graph and instance-local execution metadata.

        Args:
            None.

        Returns:
            None.

        Raises:
            None.
        """
        self.graph: nx.DiGraph = nx.DiGraph()
        self.data: dict[str, Any] = {
            'types': {},
            'output': {},
            # Store the bound default callback without invoking it.
            'done_fun': self.done
        }

    # --- Handler Registration ---

    def add_function(self, name: Hashable, fun: Callable[..., Any]) -> None:
        """Register or replace a custom node function handler.

        Registration stores the function without invoking or validating it.
        The consuming activity determines the handler's calling convention
        and how graph nodes select handlers from the ``types`` mapping.

        Args:
            name: Hashable registry key, typically a string naming a node type.
            fun: Handler to store under ``name``.

        Returns:
            None.

        Raises:
            TypeError: If ``name`` is not hashable.

        Examples:
            >>> story = ScriptGraph()
            >>> story.add_function("echo", lambda value: value)
            >>> story.data["types"]["echo"]("hello")
            'hello'
        """
        self.data['types'][name] = fun

    # --- Completion Lifecycle ---

    def done(self) -> None:
        """Provide the default no-op completion callback.

        This bound method is stored in ``data['done_fun']`` during
        initialization. It does not traverse the graph or change metadata.

        Args:
            None.

        Returns:
            None.

        Raises:
            None.
        """
        pass

    def add_done(self, done: Callable[[], Any] | None = None) -> None:
        """Replace the completion callback without invoking it.

        The surrounding activity dispatches ``data['done_fun']`` when
        appropriate. Calling this method without an argument stores ``None``;
        it does not restore the default ``done`` method. Consumers must check
        for ``None`` before dispatching a cleared callback.

        Args:
            done: Completion callback to store, or ``None`` to clear it.

        Returns:
            None.

        Raises:
            None.

        Examples:
            >>> story = ScriptGraph()
            >>> story.add_done(lambda: "complete")
            >>> story.data["done_fun"]()
            'complete'
            >>> story.add_done()
            >>> story.data["done_fun"] is None
            True
        """
        self.data['done_fun'] = done
