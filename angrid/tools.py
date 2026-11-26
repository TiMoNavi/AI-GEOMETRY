"""Discoverable tools for one AnGrid editing session."""

from copy import deepcopy
from dataclasses import dataclass
from typing import Callable, Union

from .operations import generate_stack, select_ids, select_top, translate


def _generate(world, selection, **args):
    updated = generate_stack(world, **args)
    return updated, selection, [e["id"] for e in updated["entities"]]


def _select_top(world, selection):
    hits = select_top(world)
    return world, hits, hits


def _select_ids(world, selection, ids):
    hits = select_ids(world, ids)
    return world, hits, hits


def _translate(world, selection, **args):
    return translate(world, **args), selection, args["ids"]


@dataclass(frozen=True)
class Tool:
    description: str
    handler: Union[Callable, str]
    effect: str
    properties: dict
    required: tuple = ()
    tool_version: int = 1

    @property
    def read_only(self):
        return self.effect == "read"

    @property
    def geometry(self):
        return callable(self.handler)


_integer = {"type": "integer", "minimum": 0}
_branch = {"type": "string", "minLength": 1}
_ids = {"type": "array", "items": {"type": "string"}, "uniqueItems": True}

TOOL_REGISTRY = {
    "generate_stack": Tool("Generate a cubic stack in an empty world.", _generate, "world_write",
                           {"base_version": _integer, "size": {"type": "integer", "minimum": 1,
                                                               "default": 3}}, ("base_version",)),
    "select_top": Tool("Select all cubes tied for the highest world Z.", _select_top, "session_write", {}),
    "select_ids": Tool("Replace the current selection with these entity IDs.", _select_ids,
                       "session_write", {"ids": _ids}, ("ids",)),
    "translate": Tool("Translate the specified cubes along world axes in metres.", _translate, "world_write",
                      {"base_version": _integer, "ids": {**_ids, "minItems": 1},
                       "unit": {"type": "string", "enum": ["m"]},
                       "delta": {"type": "array", "items": {"type": "number"},
                                 "minItems": 3, "maxItems": 3}}, ("base_version", "ids", "unit", "delta")),
    "history_read": Tool("Read session state and a page of call summaries. Read a complete step by "
                         "number, or include the full branch archive.", "_read", "read",
                         {"branch": _branch, "step": _integer,
                          "limit": {"type": "integer", "minimum": 0, "maximum": 100, "default": 20},
                          "before_step": {"type": "integer", "minimum": 1,
                                          "description": "Exclusive end of the page."},
                          "include_record": {"type": "boolean", "default": False}}),
    "history_undo": Tool("Undo one geometry or selection change on the active branch.", "_undo", "session_write", {}),
    "history_redo": Tool("Restore the next recorded geometry or selection change.", "_redo", "session_write", {}),
    "history_switch": Tool("Switch to another branch at its saved editing position.", "_switch",
                           "session_write", {"branch": _branch}, ("branch",)),
}


def tool_definitions():
    """Each inputSchema describes the args object of Session.invoke."""
    return [{"name": name, "description": tool.description, "tool_version": tool.tool_version,
             "effect": tool.effect,
             "inputSchema": {"type": "object", "properties": deepcopy(tool.properties),
                             "required": list(tool.required), "additionalProperties": False},
             "annotations": {"readOnlyHint": tool.read_only}} for name, tool in TOOL_REGISTRY.items()]
