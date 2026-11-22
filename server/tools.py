"""Host-supplied tools and the capability filter.

The core never implements domain tools itself. A host registers a ``Tool`` for
each action it wants the model to take. A tool whose ``write`` flag is set is
automatically withheld when the config says ``read_only``.

The handler contract is::

    handler(arguments: dict, context: Context, state: dict, emit_status) -> dict

``arguments`` comes from the model. ``context`` describes the page the user is
on. ``state`` is the per-request scratch pad shared by all tools; setting
``state["open"] = {"url": ..., "title": ..., "path": ...}`` asks the browser to
navigate, and a write tool that succeeds marks the reply as edited.
``emit_status(state, message)`` lets a long tool report progress. Returning a
dict with an ``error`` key (or raising) reports a tool error to the model
instead of aborting the conversation.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any

from .contract import Context, EmitStatus

ToolHandler = Callable[[dict[str, Any], Context, dict[str, Any], EmitStatus], dict[str, Any]]
"""``(arguments, context, state, emit_status) -> result``."""


@dataclass(init=False)
class Tool:
    """One native Ollama function tool, bound to a host handler.

    Keyword construction is preferred. Both positional orders
    ``Tool(name, description, parameters, handler, write)`` and
    ``Tool(name, description, parameters, write, handler)`` are accepted, since
    hosts naturally follow either the handler-first or the write-first listing.
    """

    name: str
    description: str
    parameters: dict[str, Any]
    write: bool = False
    handler: ToolHandler | None = field(default=None, repr=False)

    def __init__(
        self,
        name: str,
        description: str,
        parameters: dict[str, Any],
        handler: ToolHandler | bool | None = None,
        write: ToolHandler | bool = False,
    ) -> None:
        if isinstance(handler, bool) and callable(write):
            # The caller used the write-first positional order.
            handler, write = write, handler
        if not callable(handler):
            raise TypeError("A tool needs a callable handler")
        self.name = name
        self.description = description
        self.parameters = parameters
        self.handler = handler
        self.write = bool(write)

    def definition(self) -> dict[str, Any]:
        """Return the native Ollama tool definition for the model."""

        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


@dataclass(init=False)
class ToolRegistry:
    """An ordered collection of tools with a read-only capability filter."""

    tools: tuple[Tool, ...] = ()

    def __init__(self, tools: Iterable[Tool] = ()) -> None:
        self.tools = tuple(tools)

    def __iter__(self) -> Iterator[Tool]:
        return iter(self.tools)

    def __len__(self) -> int:
        return len(self.tools)

    def get(self, name: str) -> Tool | None:
        return next((tool for tool in self.tools if tool.name == name), None)

    def for_capabilities(self, read_only: bool) -> "ToolRegistry":
        """Return a registry with write tools removed when ``read_only``."""

        if not read_only:
            return self
        return ToolRegistry(tool for tool in self.tools if not tool.write)

    def as_openai_tools(self) -> list[dict[str, Any]]:
        """Return the tool definitions Ollama's native ``/api/chat`` expects."""

        return [tool.definition() for tool in self.tools]

    @classmethod
    def of(cls, *tools: Tool) -> "ToolRegistry":
        """Convenience constructor: ``ToolRegistry.of(a, b)``."""

        return cls(tools)


def tool_definitions(tools: Sequence[Tool]) -> list[dict[str, Any]]:
    """Free-function form of :meth:`ToolRegistry.as_openai_tools`."""

    return [tool.definition() for tool in tools]
