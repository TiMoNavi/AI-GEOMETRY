"""Discoverable tools for one AnGrid editing session."""

from copy import deepcopy
from dataclasses import dataclass
from typing import Callable, Union

from .operations import generate_stack, select_ids, select_top, translate
from .render import DEFAULT_IMAGE_SIZE, MAX_IMAGE_SIZE, MIN_IMAGE_SIZE, VIEW_NAMES
from .generators.chair import CHAIR_INPUT_SCHEMA
from .importers import MODEL_IMPORT_SCHEMA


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
        # Selection edits also append replayable steps while keeping the world version.
        return callable(self.handler) or self.effect == "world_write"


_integer = {"type": "integer", "minimum": 0}
_branch = {"type": "string", "minLength": 1}
_ids = {"type": "array", "items": {"type": "string"}, "uniqueItems": True}
DEFAULT_VIEWS = ("front", "right", "top", "isometric")
_dimension = {"type": "integer", "minimum": MIN_IMAGE_SIZE, "maximum": MAX_IMAGE_SIZE,
              "default": DEFAULT_IMAGE_SIZE}
_snapshot = {"branch": _branch, "step": _integer}
_region = {**_snapshot, "entity_id": {"type": "string", "minLength": 1},
           "part_id": {"type": "string", "minLength": 1, "description": "Omit for the entire entity."},
           "depth": {**_integer, "default": 0}, "morton": {**_integer, "default": 0}}

TOOL_REGISTRY = {
    "generate_stack": Tool("Generate a cubic stack in an empty world.", _generate, "world_write",
                           {"base_version": _integer, "size": {"type": "integer", "minimum": 1,
                                                               "default": 3}}, ("base_version",)),
    "select_top": Tool("Select all entities tied for the highest occupied world Z.", _select_top, "session_write", {}),
    "select_ids": Tool("Replace the current selection with these entity IDs.", _select_ids,
                       "session_write", {"ids": _ids}, ("ids",)),
    "translate": Tool("Translate the specified entities along world axes in metres.", _translate, "world_write",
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
    "capture_view": Tool("Render orthographic PNG views of a recorded world and its selection. "
                         "Omit step to capture the saved editing position of the requested branch.",
                         "_prepare_capture", "read",
                         {"branch": _branch, "step": _integer, "width": _dimension, "height": _dimension,
                          "views": {"type": "array", "minItems": 1, "maxItems": len(VIEW_NAMES),
                                    "uniqueItems": True, "items": {"type": "string", "enum": list(VIEW_NAMES)},
                                    "default": list(DEFAULT_VIEWS)}}),
    "state_read": Tool("Read the world, selection and complete call at one historical step. "
                       "Omit step to read the saved editing position of the requested branch.",
                       "_read_state", "read", {"branch": _branch, "step": _integer}),
    "resolve_region": Tool("Inspect one entity at a historical step, or a part's octree region by depth "
                           "and Morton address. Returns canonical local and world bounds, child addresses "
                           "and the covering leaf if the supplied address is below a leaf.",
                           "_resolve_region", "read", _region, ("entity_id",)),
    "set_region_focus": Tool("Share one region with the workbench and AI at an explicit branch and step. "
                             "Pass entity_id and optionally part_id/depth/morton, or clear=true. "
                             "Focus updates session metadata independently of the whole-entity selection.",
                             "_set_region_focus", "session_write", {**_region, "clear": {"type": "boolean"}},
                             ("branch", "step")),
    "read_region_focus": Tool("Read the shared region and its original snapshot. is_current compares it to "
                              "the active editing position; matches_snapshot compares it to branch and step.",
                              "_read_region_focus", "read", _snapshot),
    "query_cube_clearance": Tool("Measure the signed distance from a world-space point to the surface "
                                 "of one exact v1 cube. Bind branch and step to the same state_read snapshot.",
                                 "_prepare_query_cube_clearance", "read",
                                 {"branch": _branch, "step": _integer,
                                  "entity_id": {"type": "string", "minLength": 1},
                                  "point_m": {"type": "array", "items": {"type": "number"},
                                              "minItems": 3, "maxItems": 3},
                                  "query_options": {"type": "object", "additionalProperties": False,
                                                    "properties": {
                                      "epsilon_m": {"type": "number", "exclusiveMinimum": 0,
                                                    "default": 0.001},
                                      "max_cells": {"type": "integer", "minimum": 1, "maximum": 1000000,
                                                    "default": 2000},
                                      "source_policy": {"type": "string",
                                                        "enum": ["exact_v1_cube", "voxel_only"],
                                                        "default": "exact_v1_cube"},
                                  }},},
                                 ("entity_id", "point_m")),
    "query_scene_distance": Tool("Bound the distance to the union of occupied scene cells. Includes "
                                 "imported octree leaves. Open meshes contribute observed cells only.",
                                 "_prepare_query_scene_distance", "read",
                                 {"branch": _branch, "step": _integer,
                                  "point_m": {"type": "array", "items": {"type": "number"},
                                              "minItems": 3, "maxItems": 3},
                                  "query_options": {"type": "object", "additionalProperties": False,
                                                    "properties": {
                                      "epsilon_m": {"type": "number", "exclusiveMinimum": 0,
                                                    "default": 0.001},
                                      "max_cells": {"type": "integer", "minimum": 1, "maximum": 1000000,
                                                    "default": 2000},
                                      "source_policy": {"type": "string",
                                                        "enum": ["exact_v1_cube", "voxel_only"],
                                                        "description": "Defaults to voxel_only for scenes with imported geometry, exact_v1_cube otherwise."},
                                  }},},
                                 ("point_m",)),
    "generate_chair_asset": Tool("Create and store a deterministic six-part voxel-aligned chair asset candidate. "
                                 "This writes an asset manifest without adding a v1 world entity.",
                                 "_generate_chair_asset", "asset_write",
                                 deepcopy(CHAIR_INPUT_SCHEMA["properties"])),
    "read_geometry_asset": Tool("Read a geometry manifest, or inspect a part's octree node and its eight "
                                "children. An address inside a stored or implicit leaf returns that covering leaf.",
                                "_read_geometry_asset", "read",
                                {"asset_ref": {"type": "string", "minLength": 1},
                                 "part_id": {"type": "string", "minLength": 1},
                                 "depth": {**_integer, "default": 0}, "morton": {**_integer, "default": 0}},
                                ("asset_ref",)),
    "import_model": Tool("Import an allowlisted glTF 2.0 binary model as an immutable, part-preserving "
                         "voxel-octree candidate stored by content reference. Closed meshes are filled; "
                         "open meshes remain surface observations.",
                         "_import_model_asset", "asset_write", deepcopy(MODEL_IMPORT_SCHEMA["properties"]),
                         tuple(MODEL_IMPORT_SCHEMA["required"])),
    "instantiate_geometry_asset": Tool("Create a history-tracked scene entity referencing one imported "
                                      "geometry asset. The immutable asset remains shared by reference.",
                                      "_instantiate_geometry_asset", "world_write",
                                      {"base_version": _integer,
                                       "asset_ref": {"type": "string", "minLength": 1},
                                       "entity_id": {"type": "string", "minLength": 1},
                                       "translation_m": {"type": "array", "items": {"type": "number"},
                                                         "minItems": 3, "maxItems": 3}},
                                      ("base_version", "asset_ref", "entity_id", "translation_m")),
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
