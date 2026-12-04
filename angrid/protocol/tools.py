"""Discoverable tools for one AnGrid editing session."""

from copy import deepcopy
from dataclasses import dataclass
from typing import Callable, Union

from ..geometry.editing.operations import MAX_BATCH_INSTANCES, generate_stack, select_ids, translate
from ..visualization.render import DEFAULT_IMAGE_SIZE, MAX_IMAGE_SIZE, MIN_IMAGE_SIZE, VIEW_NAMES
from ..generators.chair import CHAIR_INPUT_SCHEMA
from ..geometry.editing.parametric_parts import BINDING_SCHEMA
from ..geometry.queries.datum_constraints import DATUM_RELATIONS
from ..geometry.queries.datum_frames import DATUM_FIELDS
from ..geometry.queries.cell_selection import WHOLE_CELL_SCAN_SCOPES
from ..importers import MODEL_IMPORT_SCHEMA


def _generate(world, selection, **args):
    updated = generate_stack(world, **args)
    return updated, selection, [e["id"] for e in updated["entities"]]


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
    scope: str = "session"
    tool_group: str | None = None
    records_selection: bool = False

    @property
    def read_only(self):
        return self.effect == "read"

    @property
    def required_envelope(self):
        if self.scope == "workspace":
            return ("expected_revision", "call_id")
        return () if self.read_only else ("expected_revision",)

    @property
    def geometry(self):
        # Selection edits also append replayable steps while keeping the world version.
        return self.records_selection or self.effect == "world_write"


_integer = {"type": "integer", "minimum": 0}
_branch = {"type": "string", "minLength": 1}
_ids = {"type": "array", "items": {"type": "string"}, "uniqueItems": True}
DEFAULT_VIEWS = ("front", "right", "top", "isometric")
_dimension = {"type": "integer", "minimum": MIN_IMAGE_SIZE, "maximum": MAX_IMAGE_SIZE,
              "default": DEFAULT_IMAGE_SIZE}
_snapshot = {"branch": _branch, "step": _integer}
_surface_policy = {"type": "string", "enum": ["source_mesh", "indexed_only"], "default": "source_mesh",
                   "description": "indexed_only reads persisted octree surface evidence and requires a prepared face index."}
_region = {**_snapshot, "entity_id": {"type": "string", "minLength": 1},
           "part_id": {"type": "string", "minLength": 1, "description": "Omit for the entire entity."},
           "depth": {**_integer, "default": 0}, "morton": {**_integer, "default": 0}}

_entity_id = {"type": "string", "minLength": 1}
_cell_address = {"type": "object", "properties": {"depth": _integer, "morton": _integer},
                 "required": ["depth", "morton"], "additionalProperties": False}
_cell_selection = {
    "type": "object", "additionalProperties": False, "required": ["entity_id", "part_id"],
    "properties": {"entity_id": _entity_id, "part_id": _entity_id, "asset_ref": _entity_id,
                   "regions": {"type": "array", "items": _cell_address,
                               "description": "Union of local octree addresses. Omitted means root, [] means empty."}},
}
_whole_part_selection = {
    **_cell_selection,
    "properties": {key: _cell_selection["properties"][key] for key in ("entity_id", "part_id", "asset_ref")},
    "description": "A complete part identified by entity_id and part_id, with optional asset_ref.",
}
_cell_budget = {"type": "integer", "minimum": 1, "maximum": 65536, "default": 4096,
                "description": "Maximum visits per selection, including paths to its regions."}
_support_axis = {"type": "object", "additionalProperties": False, "required": ["selection", "side"],
                 "properties": {"selection": _cell_selection, "side": {"enum": ["min", "max", "center"]},
                                "basis": {"enum": ["octree", "projection_grids", "indexed_surface"], "default": "octree",
                                          "description": "Use indexed_surface on a complete part for world-axis extremal surface vertices and face witnesses. Use projection_grids with imported grids on an aligned axis. Center uses both extrema."}}}
_support_axes = {"type": "object", "additionalProperties": False, "required": list("xyz"),
                 "properties": {axis: _support_axis for axis in "xyz"}}
_anchor_inputs = {"axes": _support_axes, "max_nodes": _cell_budget,
                  "tolerance_m": {"type": "number", "minimum": 0,
                                  "description": "Maximum Euclidean error of the world reference point in metres."}}
_cell_output_budget = {**_cell_budget, "default": 32768, "description": "Maximum generated octree nodes."}
_axis = {"type": "string", "enum": ["x", "y", "z"]}
_cell_slice = {"slice_axis": {**_axis, "default": "z"}, "slice_m": {"type": "number",
               "description": "Only visit three-dimensional cells intersecting this asset-local plane."}}
_cell_inputs = {**_snapshot, "selection": _cell_selection, "max_nodes": _cell_budget}
_scan_scope = {
    tool: {"type": "string", "enum": ["local", *whole_scopes],
           "description": "Use local for bounded queries. Select a whole-part scope only to answer that explicit question."}
    for tool, whole_scopes in WHOLE_CELL_SCAN_SCOPES.items()
}
_cell_pair_inputs = {**_snapshot, "moving": _cell_selection, "fixed": _cell_selection, "max_nodes": _cell_budget}
_leaf_face = {"type": "object", "additionalProperties": False,
              "properties": {"entity_id": _entity_id, "part_id": _entity_id, "depth": _integer,
                             "morton": _integer, "face_id": _integer},
              "required": ["entity_id", "part_id", "depth", "morton", "face_id"]}
_translation = {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3}
_cell_query_box = {"type": "array", "items": _translation, "minItems": 2, "maxItems": 2,
                   "description": "Asset-local [minimum, maximum] in metres. Intersect the selection with "
                                  "the box rounded outward to cells at the requested depth."}
_spatial_selection = {
    "max_nodes": {**_cell_budget, "minimum": 0}, "stop_depth": _integer,
    "regions": _cell_selection["properties"]["regions"], "local_box_m": _cell_query_box,
    "slice_axis": {"enum": ["x", "y", "z"]}, "slice_m": {"type": "number"},
    "position_range_m": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2},
    "positions_m": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 32},
    "accepted_states": {"type": "array", "items": {"enum": ["empty", "solid", "boundary", "unknown"]}},
}
_spatial_points = {"type": "array", "items": _translation, "maxItems": 8192}
_spatial_field = {"resolution": {"type": "integer", "minimum": 3, "maximum": 32}}
_spatial_distance = {**_spatial_field, "points": _spatial_points, "threshold_m": {"type": "number"}}
_spatial_operations = {
    "dag-stats": ({}, ()),
    "select-dag": (_spatial_selection, ()),
    "select-brick": ({**_spatial_selection, "brick_size": {"enum": [0, 4, 8]}}, ()),
    "trace-segment": ({"start": _translation, "end": _translation}, ("start", "end")),
    "material-vdb": ({"coordinates": {"type": "array", "items": {**_translation, "items": _integer}}},
                     ("coordinates",)),
    "signed-distance": (_spatial_distance, ("points", "threshold_m")),
    "dual-contour": (_spatial_field, ()),
    "rank-points": ({**_spatial_distance, "limit": {**_integer, "maximum": 64}}, ("points", "threshold_m")),
}
_cell_members = {"type": "array", "minItems": 1, "maxItems": 16, "items": _cell_selection}
_cell_sweep = {**_snapshot, "moving": _cell_members, "obstacles": _cell_members, "max_nodes": _cell_budget}
_cell_pair_budget = {**_cell_budget, "description": "Total cell-pair tests across all moving/obstacle pairs."}
_cell_features = {"type": "array", "minItems": 2, "maxItems": 6,
                  "items": {"type": "object", "additionalProperties": False, "required": ["selection", "occupancy"],
                            "properties": {"selection": _cell_selection, "occupancy": {"enum": ["solid", "empty"]}}}}
_datum = {
    "type": "object",
    "description": "Analytic datum in its declared frame. point_m is in metres. Directions must be nonzero.",
    "oneOf": [
        {"properties": {"kind": {"const": kind}, **{field: _translation for field in fields}},
         "required": ["kind", *fields], "additionalProperties": False}
        for kind, fields in DATUM_FIELDS.items()
    ],
}
_landmarks = {"type": "array", "minItems": 2, "maxItems": 8,
              "items": {"type": "array", "minItems": 2, "maxItems": 2, "items": {"type": "number"}}}
_length = {"type": "number", "exclusiveMinimum": 0}
_motion_members = {"type": "array", "minItems": 1, "maxItems": 16, "uniqueItems": True,
                   "items": {"type": "object", "properties": {"entity_id": _entity_id, "part_id": _entity_id},
                             "required": ["entity_id", "part_id"], "additionalProperties": False}}
_patch = {"entity_id": _entity_id, "part_id": _entity_id, "surface_policy": _surface_policy,
          "seed_face_id": {**_integer, "description": "Source face ID from geometry-read-cell-surface."},
          "plane_tolerance_m": {**_length, "default": 1e-7,
                                "description": "Source-plane distance tolerance and maximum stored vertex error."}}
_hole = {"entity_id": _entity_id,
         "width_m": {**_length, "description": "Hole width along local X in metres."},
         "depth_m": {**_length, "description": "Hole width along local Y in metres. Defaults to width_m."},
         "center_m": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2,
                      "description": "Local [X,Y] centre in metres. Defaults to the existing hole centre, or plate centre."}}


def _classify_tool_group(name):
    """Classify prefixed tools and explicitly mapped legacy names."""
    if name.startswith("geometry-"):
        return "geometry"
    if name.startswith("motion-"):
        return "motion"
    if name.startswith("model-"):
        return "model"
    if name in {"create_project", "branch_project"}:
        return "project"
    if name.startswith("history_"):
        return "history"
    if name == "capture_view":
        return "view"
    if name in {"generate_chair_asset", "read_geometry_asset", "import_model",
                "instantiate_geometry_asset"}:
        return "model"
    if name in {"generate_stack", "select_top", "select_ids", "translate", "state_read",
                "resolve_region", "set_region_focus", "read_region_focus", "query_cube_clearance",
                "query_scene_distance", "query_entity_relation", "list_geometry_parts",
                "query_entity_bounds", "analyze_geometry_components", "query_point_to_part",
                "resume_geometry_query"}:
        return "geometry"
    return "legacy"

TOOL_REGISTRY = {
    "geometry-query-spatial": Tool(
        "Batch spatial queries against one immutable part. Coordinates are asset-local metres. DAG and brick "
        "selection return octree cells. Segment traversal returns positive-length material intervals. VDB "
        "coordinates are finest-grid integer indices. Signed distance and contouring require a closed solid. "
        "Dual contours approximate the source. Point ranking verifies only its selected candidates.",
        "_prepare_spatial_queries", "read", {"asset_ref": _entity_id, "part_id": _entity_id,
        "operations": {"type": "array", "minItems": 1, "items": {"type": "object", "oneOf": [
            {"properties": {"op": {"const": op}, **fields}, "required": ["op", *required],
             "additionalProperties": False} for op, (fields, required) in _spatial_operations.items()]}}},
        ("asset_ref", "part_id", "operations")),
    "motion-check-cell-rotation": Tool(
        "Check a continuous right-hand rotation of a rigid group of voxel selections around a common world pivot "
        "and axis against static obstacles. Zero degrees means the saved orientation. Report proved clear angles, "
        "solid-cell interference witnesses and unresolved intervals. Start with moving, obstacles, pivot_m, axis "
        "and angle_range_deg. Continue the pinned snapshot with only continuation_ref, page budgets, and optional "
        "focus_angle_deg. Resolution examples identify candidate leaves and widths. A followup_hint identifies "
        "pairs whose unresolved intervals and witnesses stalled across pages as resolution limits accumulated.",
        "_check_cell_rotation", "read", {**_cell_sweep, "pivot_m": _translation, "axis": {"oneOf": [_axis, _translation]},
        "angle_range_deg": {"type": "array", "items": {"type": "number", "minimum": -36000, "maximum": 36000},
                            "minItems": 2, "maxItems": 2,
                            "description": "Signed start and end angles relative to the snapshot, at most one turn."},
        "angular_tolerance_deg": {"type": "number", "exclusiveMinimum": 0, "maximum": 360, "default": 1},
        "max_intervals": {"type": "integer", "minimum": 1, "maximum": 4096, "default": 64},
        "max_pairs": {**_cell_pair_budget, "default": 256},
        "focus_angle_deg": {"type": "number", "minimum": -36000, "maximum": 36000,
                            "description": "Process remaining intervals nearest this signed snapshot-relative angle first."},
        "continuation_ref": {"type": "string", "minLength": 1,
                             "description": "Single-use rotation frontier from the preceding page."}}),
    "motion-check-cell-translation": Tool(
        "Check a continuous straight translation or sliding insertion of a rigid group of voxel selections "
        "against static obstacles. Distinguish closed contact from positive-volume interference and include "
        "the end pose. Report definite and possible intervals over normalized travel from 0 to 1. "
        "For whole-part subvoxel clearance or terminal face support use motion-check-translation directly.",
        "_check_cell_translation", "read", {**_cell_sweep, "delta_m": _translation, "max_pairs": _cell_pair_budget},
        ("moving", "obstacles", "delta_m")),
    "geometry-match-cell-features": Tool(
        "Propose one rigid planar mating pose and feature correspondences from 2 to 6 voxel dowels, sockets "
        "or other selected features on each side. Use explicitly bounded local regions for empty cavities. "
        "Returns projected center residuals for the group, alternatives and uncertainty. Check material "
        "clearance, seating and insertion travel separately.",
        "_match_cell_features", "read", {**_snapshot, "moving": _cell_features, "fixed": _cell_features,
        "max_nodes": _cell_budget, "axis": {**_axis, "default": "z"},
        "tolerance_m": {"type": "number", "minimum": 0, "default": .001}}, ("moving", "fixed")),
    "geometry-match-section-contours": Tool(
        "Match closed pin contours to socket holes on two world-horizontal sections. Fit a single planar rigid "
        "transform and check the transformed contours for containment and wall clearance. Uses indexed leaf faces.",
        "_prepare_match_section_contours", "read", {**_snapshot,
        "moving_entity_id": _entity_id, "moving_part_id": _entity_id, "moving_section_z_m": {"type": "number"},
        "fixed_entity_id": _entity_id, "fixed_part_id": _entity_id, "fixed_section_z_m": {"type": "number"},
        "rms_tolerance_m": {"type": "number", "minimum": 0, "default": .001},
        "min_clearance_m": {"type": "number", "minimum": 0, "default": 0},
        "permutation_budget": {"type": "integer", "minimum": 1, "maximum": 40320, "default": 720}},
        ("moving_entity_id", "moving_part_id", "moving_section_z_m",
         "fixed_entity_id", "fixed_part_id", "fixed_section_z_m")),
    "motion-check-rotation": Tool(
        "Check continuous right-hand rotation of selected source parts around one world axis against static "
        "parts. The saved pose is at reference_angle_deg. Returns inclusive contact and positive-volume "
        "overlap intervals with endpoint flags. Signed world-coordinate axes support certified prism "
        "projections with clipped leaf witnesses. Swept hulls and recursive occupied-cell bounds can "
        "exclude other shapes and oblique axes. Inspect complete and unresolved_intervals_deg. For indexed "
        "sweeps, followup_strategy can propose the next evidence query on an unresolved pair.",
        "_prepare_motion_check_rotation", "read",
        {**_snapshot, "moving": {**_motion_members,
                                 "description": "All members rotating together at the saved pose."},
         "obstacles": _motion_members, "pivot_m": _translation,
         "axis": {**_translation, "description": "Nonzero world-space direction, normalized on use."},
         "angle_range_deg": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2,
                             "description": "Increasing interval, up to one revolution."},
         "reference_angle_deg": {"type": "number", "default": 0,
                                 "description": "Measured angle of the saved pose in the requested angular frame. "
                                                "At angle a, the geometry rotates by a - reference_angle_deg."},
         "surface_policy": _surface_policy,
         "followup_strategy": {"type": "string", "enum": ["local", "jev"],
                               "description": "Optional evidence-query selection for indexed_only sweeps. "
                                              "local uses geometry rules. jev requests Jev Choice when multiple "
                                              "queries apply, with local fallback. Execute followup.next_call "
                                              "to collect the proposed evidence."},
         "max_faces": {"type": "integer", "minimum": 1, "maximum": 1000000, "default": 100000,
                       "description": "Maximum indexed faces to read during the sweep."},
         "cell_pair_budget": {"type": "integer", "minimum": 0, "maximum": 50000, "default": 4096,
                              "description": "Node pairs available for each unresolved part pair."},
         "min_interval_deg": {"type": "number", "exclusiveMinimum": 0, "maximum": 360, "default": 0.25,
                              "description": "Minimum width for angular bisection during cell exclusion. "
                                             "Unproved intervals remain unresolved."},
         "feature_budget": {"type": "integer", "minimum": 1, "maximum": 4096, "default": 512}},
        ("moving", "obstacles", "pivot_m", "axis", "angle_range_deg")),
    "generate_stack": Tool("Generate a cubic stack in an empty world.", _generate, "world_write",
                           {"base_version": _integer, "size": {"type": "integer", "minimum": 1,
                                                               "default": 3}}, ("base_version",)),
    "select_top": Tool("Select all entities tied for the highest occupied world Z.", "_select_top", "session_write", {},
                       records_selection=True),
    "select_ids": Tool("Replace the current selection with these entity IDs.", _select_ids,
                       "session_write", {"ids": _ids}, ("ids",), records_selection=True),
    "translate": Tool("Move each specified entity or geometry instance by a world displacement vector in metres. "
                      "This rigid body translation preserves shape and orientation. To move a part separately, "
                      "instantiate it as an independent entity first.", _translate, "world_write",
                      {"base_version": _integer, "ids": {**_ids, "minItems": 1},
                       "unit": {"type": "string", "enum": ["m"]},
                       "delta": {"type": "array", "items": {"type": "number"},
                                 "minItems": 3, "maxItems": 3}}, ("base_version", "ids", "unit", "delta")),
    "geometry-rotate": Tool(
        "Rotate entities and their descendants once around a shared world-space pivot. "
        "Accepts any finite signed angle in degrees. Positive angles follow the right-hand rule. "
        "For a pivot inferred from named part boundaries, pass point_world_m as pivot_m and pivot_evidence "
        "from geometry-locate-cell-anchor. This checks the active snapshot and requested positional accuracy.",
        "_rotate", "world_write",
        {"base_version": _integer, "ids": {**_ids, "minItems": 1},
         "pivot_m": {**_translation, "description": "World-space point on the rotation axis, in metres."},
         "pivot_evidence": {"type": "object", "additionalProperties": False,
                            "properties": {**_anchor_inputs, **_snapshot, "world_version": _integer},
                            "required": [*_anchor_inputs, *_snapshot, "world_version"]},
         "axis": {"oneOf": [{"type": "string", "enum": ["x", "y", "z"]}, _translation],
                  "description": "World x/y/z, or a nonzero [dx,dy,dz] direction (normalized on use)."},
         "angle_deg": {"type": "number", "description": "Signed angle in degrees, including fractions."}},
        ("base_version", "ids", "pivot_m", "axis", "angle_deg")),
    "project-save-finding": Tool(
        "Save a conclusion, structured measurements and optional execution-log references at the current "
        "project snapshot. Saving the same id at this branch and step replaces that finding.",
        "_save_finding", "session_write",
        {"id": {**_entity_id, "maxLength": 128}, "title": {**_entity_id, "maxLength": 200},
         "summary": {**_entity_id, "maxLength": 4000}, "details": {"type": "object"},
         "evidence_call_ids": {"type": "array", "maxItems": 256, "uniqueItems": True,
                               "items": {"type": "string", "pattern": "^[0-9]{1,19}$"}}},
        ("id", "title", "summary"), tool_group="project"),
    "project-list-findings": Tool(
        "List saved conclusions and evidence. Supply branch and/or step to read a single snapshot "
        "(defaults for a missing field: current branch or that branch's saved head). Omit both for all snapshots.",
        "_list_findings", "read", _snapshot, tool_group="project"),
    "history_read": Tool("Read session state and a page of call summaries. Read a complete step by "
                         "number, or include the full branch archive.", "_read", "read",
                         {"branch": _branch, "step": _integer,
                          "limit": {"type": "integer", "minimum": 0, "maximum": 100, "default": 20},
                          "before_step": {"type": "integer", "minimum": 1,
                                          "description": "Exclusive end of the page."},
                          "include_record": {"type": "boolean", "default": False}}),
    "capture_view": Tool("Render orthographic PNG views of a snapshot. Isolate and auto-frame an entity, its "
                         "assembly descendants, or a part of one instance. layout=sheet returns one labelled PNG "
                         "at a shared scale. Omit step for the saved editing position on the requested branch.",
                         "_prepare_capture", "read",
                         {"branch": _branch, "step": _integer, "width": _dimension, "height": _dimension,
                          "entity_id": _entity_id, "part_id": {**_entity_id, "description": "Requires entity_id."},
                          "layout": {"type": "string", "enum": ["separate", "sheet"], "default": "separate"},
                          "views": {"type": "array", "minItems": 1, "maxItems": len(VIEW_NAMES),
                                    "uniqueItems": True, "items": {"type": "string", "enum": list(VIEW_NAMES)},
                                    "description": "Defaults to front/right/top/isometric separately. Sheet default "
                                                   "is front/left/isometric then back/right/top. Width and height "
                                                   "are pixels per panel before captions."}}),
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
                                                        "enum": ["exact_v1_cube"],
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
    "query_entity_relation": Tool("Measure the distance interval and occupancy relation between two entities or parts. "
                                  "The default adaptive_cells policy uses cell bounds for conservative lower bounds, "
                                  "splits relevant boundary cells, and uses source-triangle or certified solid-cell "
                                  "witnesses for upper bounds. It reports only conclusions supported by those bounds. "
                                  "Exact contact can remain undetermined when the cell and source evidence cannot "
                                  "distinguish touching from overlap. Uncertified volumes use source-surface distance "
                                  "when source-face coverage is complete, and leave the volume relation undetermined. "
                                  "voxel_only reports the stored occupied-box relation at its current resolution. "
                                  "Use source_surface for source-surface separation or source_topology for "
                                  "boundary-intersection dimension and solid-interior classification when "
                                  "diagnostic source evidence is required. If supplied, triangle_budget requires "
                                  "an explicit source_policy and limits source-face work for that query policy.",
                                  "_prepare_query_entity_relation", "read",
                                  {"branch": _branch, "step": _integer,
                                   "entity_a_id": {"type": "string", "minLength": 1},
                                   "entity_b_id": {"type": "string", "minLength": 1},
                                   "part_a_id": {"type": "string", "minLength": 1},
                                   "part_b_id": {"type": "string", "minLength": 1},
                                   "query_options": {"type": "object", "additionalProperties": False,
                                                     "if": {"required": ["triangle_budget"]},
                                                     "then": {
                                                         "required": ["source_policy"],
                                                         "properties": {"source_policy": {
                                                             "enum": ["adaptive_cells", "source_surface",
                                                                      "source_topology"]}},
                                                     },
                                                     "allOf": [{"if": {"required": ["source_policy"],
                                                                        "properties": {"source_policy": {"const": "source_topology"}}},
                                                                "then": {"not": {"anyOf": [{"required": ["threshold_m"]},
                                                                                           {"required": ["epsilon_m"]}]}}}],
                                                     "properties": {
                                       "epsilon_m": {"type": "number", "exclusiveMinimum": 0,
                                                     "default": 0.001},
                                       "max_cells": {"type": "integer", "minimum": 1,
                                                      "maximum": 1000000, "default": 2000},
                                       "threshold_m": {"type": "number", "minimum": 0},
                                       "triangle_budget": {"type": "integer", "minimum": 1, "maximum": 1000000},
                                       "source_policy": {"type": "string",
                                                         "enum": ["adaptive_cells", "exact_v1_cube", "voxel_only",
                                                                  "source_surface", "source_topology"],
                                                         "default": "adaptive_cells"},
                                   }}},
                                  ("entity_a_id", "entity_b_id")),
    "geometry-measure-projection": Tool(
        "Orthogonally project selected source or native parts of an instance onto a world plane and "
        "measure their union in square metres. A simple clip polygon in plane UV metres also returns "
        "uncovered regions and whether they touch the clip boundary. In one explicit part, component_ids "
        "or face_ids restricts the union to the selected source surface. The result includes the UV basis.",
        "_prepare_geometry_measure_projection", "read",
        {**_snapshot, "entity_id": _entity_id,
         "surface_policy": {"type": "string", "enum": ["source_mesh", "indexed_only"], "default": "source_mesh"},
         "part_ids": {**_ids, "minItems": 1, "items": _entity_id},
         "component_ids": {**_ids, "minItems": 1, "items": _entity_id},
         "face_ids": {"type": "array", "minItems": 1, "uniqueItems": True, "items": _integer},
         "plane_point_m": {**_translation, "default": [0, 0, 0]},
         "plane_normal": {**_translation, "default": [0, 0, 1]},
         "clip_polygon_uv_m": {"type": "array", "minItems": 3,
                               "items": {"type": "array", "minItems": 2, "maxItems": 2,
                                         "items": {"type": "number"}}}},
        ("entity_id",), tool_group="geometry"),
    "geometry-survey-surface-levels": Tool(
        "Descend the stored octree in an optional closed asset-local slab. Return the ordered source-vertex "
        "coordinates on one axis, axis-aligned face IDs by orientation, and leaf witnesses. Between complete "
        "adjacent levels a plane section encounters no new source vertices. Budgets count nodes and leaf face references.",
        "_prepare_geometry_survey_levels", "read",
        {**_snapshot, "surface_policy": _surface_policy, "entity_id": _entity_id, "part_id": _entity_id,
         "axis": {"type": "string", "enum": ["x", "y", "z"], "default": "z"},
         "range_m": {"type": "array", "minItems": 2, "maxItems": 2, "items": {"type": "number"}},
         "max_cells": {"type": "integer", "minimum": 1, "maximum": 1000000, "default": 100000},
         "triangle_budget": {"type": "integer", "minimum": 1, "maximum": 1000000, "default": 100000}},
        ("entity_id", "part_id")),
    "geometry-analyze-recesses": Tool(
        "Trace inner rims of upward horizontal patches on a single closed outward shell in asset-local Z, "
        "including walls, floors, through exits, source face IDs and boundary leaf witnesses. Inspect unresolved "
        "and complete for the requested horizontal level.",
        "_prepare_geometry_analyze_recesses", "read",
        {"asset_ref": _entity_id, "part_id": _entity_id, "top_z_m": {"type": "number"},
         "triangle_budget": {"type": "integer", "minimum": 1, "maximum": 1000000, "default": 100000}},
        ("asset_ref", "part_id")),
    "geometry-transform-datum": Tool(
        "Convert a point, direction, axis or plane between local entity or assembly coordinate frames "
        "at one snapshot. Omit either frame ID for world coordinates. Only positions receive translation. "
        "The returned datum can be used as input to another datum tool.",
        "_transform_datum", "read",
        {**_snapshot, "datum": _datum, "source_entity_id": _entity_id, "target_entity_id": _entity_id},
        ("datum",)),
    "geometry-solve-translation": Tool(
        "Solve for a signed translation along one world direction that places moving local points "
        "at specified signed offsets from fixed planes. All constraints share tolerance_m. Omit "
        "fixed_entity_id for world planes. Returns the admissible travel interval, conflicting constraints "
        "or a verified candidate with arguments for translate. Preview is read-only at the requested snapshot.",
        "_prepare_solve_translation", "read",
        {**_snapshot, "moving_entity_id": _entity_id, "fixed_entity_id": _entity_id,
         "direction_world": {**_translation, "description": "Nonzero direction in world coordinates."},
         "constraints": {"type": "array", "minItems": 1, "maxItems": 64, "items": {
             "type": "object", "additionalProperties": False, "required": ["point_m", "plane"],
             "properties": {
                 "point_m": {**_translation, "description": "Point in the moving entity's local frame, in metres."},
                 "plane": {"type": "object", "additionalProperties": False, "required": ["kind", "point_m", "normal"],
                           "properties": {"kind": {"const": "plane", "type": "string"},
                                          "point_m": _translation, "normal": _translation}},
                 "target_offset_m": {"type": "number", "default": 0,
                                     "description": "Signed point-to-plane offset along the fixed plane normal."}}}},
         "tolerance_m": {"type": "number", "minimum": 0},
         "travel_range_m": {"type": "array", "minItems": 2, "maxItems": 2, "items": {"type": "number"},
                            "description": "Optional closed [minimum, maximum] signed travel in metres."}},
        ("moving_entity_id", "direction_world", "constraints", "tolerance_m")),
    "geometry-measure-constraint": Tool(
        "Measure distance or angular residuals between two declared analytic datums at one snapshot. "
        "Omit a datum's entity ID to use world coordinates. Values and witnesses are in the second frame. "
        "Use point_plane_offset for a point's signed offset along the second plane's normal. "
        "Coplanar and coaxial return both angular and anchor-position residuals. Uses declared geometry only.",
        "_measure_datum_constraint", "read",
        {**_snapshot, "first": _datum, "second": _datum, "first_entity_id": _entity_id,
         "second_entity_id": _entity_id,
         "relation": {"type": "string", "enum": list(DATUM_RELATIONS)},
         "target_offset_m": {"type": "number", "default": 0,
                             "description": "Signed target in metres for point_plane_offset."}},
        ("first", "second", "relation")),
    "geometry-match-planar-landmarks": Tool(
        "Match two unordered XY point sets by proper rotation and translation. Enumerate correspondences "
        "within the RMS tolerance, reporting ambiguity and permutation-budget exhaustion.",
        "_prepare_match_planar_landmarks", "read",
        {"source_xy_m": _landmarks, "target_xy_m": _landmarks,
         "rms_tolerance_m": {"type": "number", "minimum": 0},
         "permutation_budget": {"type": "integer", "minimum": 1, "maximum": 40320, "default": 720}},
        ("source_xy_m", "target_xy_m", "rms_tolerance_m")),
    "model-export-posed-glb": Tool(
        "Export the complete recorded source GLB, applying one shared rigid transform to named roots of its "
        "active scene and all their descendants. Use original source-scene Z-up metre coordinates: rotate "
        "around pivot_m, then translate. Returns a separate GLB, including source nodes outside the import filter.",
        "_prepare_export_posed_glb", "read",
        {"asset_ref": _entity_id, "root_names": {**_ids, "minItems": 1, "items": _entity_id},
         "pivot_m": _translation, "axis": {"type": "string", "enum": ["x", "y", "z"]},
         "angle_deg": {"type": "number"}, "translation_m": _translation},
        ("asset_ref", "root_names", "pivot_m", "axis", "angle_deg", "translation_m")),
    "motion-check-translation": Tool(
        "Sweep one geometry entity or part along a straight world-space translation against another. "
        "The optional start_offset_m shifts the starting pose. Returns continuous boundary contact, "
        "solid penetration and end face support perpendicular to motion, with null for unresolved evidence. "
        "After an overshoot, first_contact_target.displacement_m gives the exactly representable travel to "
        "first contact. Repeat the sweep with that displacement to verify the required end contact; "
        "first_contact_target.translate_args reproduces the checked pose from the same starting snapshot when available. "
        "For whole-part terminal support or subvoxel features use indexed_only directly. It checks swept "
        "occupied bounds before following candidate indexed surfaces across the full travel.",
        "_prepare_translation_sweep", "read",
        {**_snapshot, "surface_policy": _surface_policy, "moving_entity_id": _entity_id, "fixed_entity_id": _entity_id, "displacement_m": _translation,
         "moving_part_id": _entity_id, "fixed_part_id": _entity_id, "start_offset_m": _translation,
         "max_cells": {"type": "integer", "minimum": 1, "maximum": 1000000, "default": 100000},
         "triangle_budget": {"type": "integer", "minimum": 1, "maximum": 1000000, "default": 100000}},
        ("moving_entity_id", "fixed_entity_id", "displacement_m")),
    "geometry-measure-volume": Tool(
        "Measure material volume in cubic metres for one part or the union of an instance's parts. "
        "source_mesh integrates closed shells, using the persisted mesh for surface_policy=indexed_only. octree_bounds "
        "requests lower and upper bounds from stored cell evidence. For one source_mesh part, give an asset-local "
        "plane_point_m and plane_normal to also measure the volumes on its negative and positive sides.",
        "_prepare_geometry_measure_volume", "read",
        {**_snapshot, "entity_id": _entity_id, "part_id": _entity_id,
         "surface_policy": _surface_policy,
         "plane_point_m": {**_translation, "description": "Point on the plane in asset-local metres."},
         "plane_normal": {**_translation, "description": "Nonzero plane normal in asset-local coordinates."},
         "triangle_budget": {"type": "integer", "minimum": 1, "maximum": 1000000, "default": 100000,
                             "description": "Maximum selected faces for indexed mesh integration."},
         "method": {"type": "string", "enum": ["source_mesh", "octree_bounds"], "default": "source_mesh"}},
        ("entity_id",), tool_group="geometry"),
    "geometry-query-projection-containment": Tool(
        "Test whether a selected footprint lies entirely inside another projection on the same world plane, "
        "including its boundary. Supports persisted indexed faces. Returns outside area and a UV witness, "
        "including line or point overhangs.",
        "_prepare_geometry_query_projection_containment", "read",
        {**_snapshot, "entity_id": _entity_id, "container_entity_id": _entity_id,
         "surface_policy": {"type": "string", "enum": ["source_mesh", "indexed_only"], "default": "source_mesh"},
         "part_ids": {**_ids, "minItems": 1, "items": _entity_id},
         "container_part_ids": {**_ids, "minItems": 1, "items": _entity_id},
         "plane_point_m": {**_translation, "default": [0, 0, 0]},
         "plane_normal": {**_translation, "default": [0, 0, 1]}},
        ("entity_id", "container_entity_id"), tool_group="geometry"),
    "geometry-derive-equal-area-profile": Tool(
        "Derive an analytic circle or square with the area of a simple polygon in planar UV metres. "
        "Its centre defaults to the polygon's area centroid.",
        "_derive_equal_area_profile", "read",
        {"outline_uv_m": {"type": "array", "minItems": 3, "maxItems": 65536,
                          "items": {"type": "array", "minItems": 2, "maxItems": 2, "items": {"type": "number"}}},
         "target_shape": {"type": "string", "enum": ["circle", "square"]},
         "center_uv_m": {"type": "array", "minItems": 2, "maxItems": 2, "items": {"type": "number"}}},
        ("outline_uv_m", "target_shape"), tool_group="geometry"),
    "geometry-measure-projection-distance": Tool(
        "Measure one entity or part's XY projection against a 2D line segment using all imported "
        "source triangles or native analytic boundary triangles. A triangle budget can leave a "
        "conservative distance interval and an undetermined threshold result. Choose region (default) or "
        "boundary (the complete footprint rim, including holes). Select one part_id, several part_ids, "
        "or omit both to measure the whole instance.",
        "_prepare_geometry_measure_projection_distance", "read",
        {"branch": _branch, "step": _integer,
         "entity_id": {"type": "string", "minLength": 1},
         "part_id": {"type": "string", "minLength": 1},
         "part_ids": {**_ids, "minItems": 1, "items": _entity_id},
         "projection_target": {"type": "string", "enum": ["region", "boundary"], "default": "region"},
         "gate_segment_m": {"type": "array", "minItems": 2, "maxItems": 2,
                            "items": {"type": "array", "minItems": 2, "maxItems": 2,
                                      "items": {"type": "number"}}},
         "threshold_m": {"type": "number", "minimum": 0},
         "triangle_budget": {"type": "integer", "minimum": 1, "maximum": 1000000,
                             "default": 100000}},
        ("entity_id", "gate_segment_m", "threshold_m"), tool_group="geometry"),
    "geometry-measure-section": Tool(
        "Intersect one imported or native part with a plane. Returns boundary-face intersection segments "
        "and a section area only when complete closed geometry proves the contours.",
        "_prepare_geometry_measure_section", "read",
        {**_snapshot, "surface_policy": _surface_policy,
         "entity_id": {"type": "string", "minLength": 1},
         "part_id": {"type": "string", "minLength": 1},
         "plane_point_m": {"type": "array", "items": {"type": "number"},
                           "minItems": 3, "maxItems": 3},
         "plane_normal": {"type": "array", "items": {"type": "number"},
                          "minItems": 3, "maxItems": 3},
         "coordinate_space": {"type": "string", "enum": ["world", "asset_local"],
                              "default": "world"},
         "tolerance_m": {"type": "number", "exclusiveMinimum": 0, "default": 1e-9},
         "triangle_budget": {"type": "integer", "minimum": 1, "maximum": 1000000,
                             "default": 100000}},
        ("entity_id", "part_id", "plane_point_m", "plane_normal"), tool_group="geometry"),
    "geometry-find-section": Tool(
        "Find one measured plane section matching a target material area. Give two offsets along the "
        "unit normal from plane_point_m whose measured areas bracket the target. Returns measured "
        "area residual and contour evidence, or an undetermined reason. The search can find one of multiple matches.",
        "_prepare_geometry_find_section", "read",
        {**_snapshot, "entity_id": _entity_id, "part_id": _entity_id, "plane_point_m": _translation,
         "plane_normal": _translation, "target_area_m2": {"type": "number", "minimum": 0},
         "offset_range_m": {"type": "array", "minItems": 2, "maxItems": 2, "items": {"type": "number"}},
         "coordinate_space": {"type": "string", "enum": ["world", "asset_local"], "default": "world"},
         "area_tolerance_m2": {**_length, "default": 1e-6}, "tolerance_m": {**_length, "default": 1e-9},
         "max_iterations": {"type": "integer", "minimum": 1, "maximum": 64, "default": 32},
         "triangle_budget": {"type": "integer", "minimum": 1, "maximum": 1000000, "default": 100000,
                             "description": "Maximum source triangles tested per sampled plane."}},
        ("entity_id", "part_id", "plane_point_m", "plane_normal", "target_area_m2", "offset_range_m"),
        tool_group="geometry"),
    "geometry-measure-surface-area": Tool(
        "Measure one part's surface area in square metres from its hash-verified imported mesh "
        "or its versioned native boundary. Degenerate triangles contribute zero area.",
        "_prepare_geometry_measure_surface_area", "read",
        {"branch": _branch, "step": _integer,
         "entity_id": {"type": "string", "minLength": 1},
         "part_id": {"type": "string", "minLength": 1}},
        ("entity_id", "part_id"), tool_group="geometry"),
    "list_geometry_parts": Tool("Return a paged inventory of stable part IDs, source mesh bounds, occupied "
                                "box bounds, stored projection/support grids (local axis, kind and pitch), "
                                "triangle and voxel counts, and available surface evidence.",
                                "_list_geometry_parts", "read",
                                {"asset_ref": {"type": "string", "minLength": 1},
                                 "offset": {"type": "integer", "minimum": 0, "default": 0},
                                 "limit": {"type": "integer", "minimum": 1, "maximum": 256,
                                           "default": 100}}, ("asset_ref",)),
    "geometry-locate-bounds": Tool(
        "Locate a geometry entity or part for coarse search using stored voxel bounds and its snapshot pose. "
        "Returns conservative local and transformed world AABBs without reading octree nodes, faces or source geometry. "
        "An older asset without a part index returns its entity envelope and a null selection. "
        "Pass compare_to={branch,step} to check this entity's local geometry and world pose against another "
        "snapshot in this document before reusing a measurement. Check each operand and its reference frame. "
        "Use these boxes for search. For precision placement measure the surface datum and footprint center "
        "with geometry-locate-cell-anchor, basis=indexed_surface, and remeasure after moving.",
        "_geometry_locate_bounds", "read", {**_snapshot, "entity_id": _entity_id, "part_id": _entity_id,
        "compare_to": {"type": "object", "properties": _snapshot, "additionalProperties": False,
                       "required": ["branch", "step"]}},
        ("entity_id",), tool_group="geometry"),
    "query_entity_bounds": Tool("Return source and occupied-box bounds in local and world coordinates. "
                                "Assemblies aggregate descendant geometry and return null bounds when empty. "
                                "Supply part_id only with a member geometry entity.",
                                "_prepare_query_entity_bounds", "read",
                                {"branch": _branch, "step": _integer,
                                 "entity_id": {"type": "string", "minLength": 1},
                                 "part_id": {"type": "string", "minLength": 1}}, ("entity_id",)),
    "analyze_geometry_components": Tool("Analyze connected source-surface components within one imported part. "
                                        "Components follow shared indexed vertices. For a selected component, "
                                        "include_triangles returns asset-local vertices in page face-ID order. "
                                        "Pass next_face_call to call_tool for the next page of that component. "
                                        "Null marks the last face page. face_offset counts positions within the component. "
                                        "This reports geometric connectivity and does not infer semantic part names.",
                                        "_analyze_geometry_components", "read",
                                        {"asset_ref": {"type": "string", "minLength": 1},
                                         "part_id": {"type": "string", "minLength": 1},
                                         "component_id": {"type": "string", "minLength": 1},
                                         "component_offset": {"type": "integer", "minimum": 0, "default": 0},
                                         "component_limit": {"type": "integer", "minimum": 1, "maximum": 256,
                                                              "default": 64},
                                         "face_offset": {"type": "integer", "minimum": 0, "default": 0},
                                         "face_limit": {"type": "integer", "minimum": 1, "maximum": 256,
                                                         "default": 64},
                                         "include_triangles": {"type": "boolean", "default": False},
                                         "triangle_budget": {"type": "integer", "minimum": 1,
                                                              "maximum": 1000000, "default": 100000}},
                                        ("asset_ref", "part_id")),
    "query_point_to_part": Tool("Measure a world-space point to one imported or native part's triangle surface. "
                                "Search locally in the octree. An optional inclusive threshold can be "
                                "settled before exact distance or inside/outside classification. "
                                "On budget exhaustion return the remaining bounds and a region to inspect.",
                                "_prepare_query_point_to_part", "read",
                                {"branch": _branch, "step": _integer,
                                 "entity_id": {"type": "string", "minLength": 1},
                                 "part_id": {"type": "string", "minLength": 1},
                                 "point_m": {"type": "array", "items": {"type": "number"},
                                             "minItems": 3, "maxItems": 3},
                                 "triangle_budget": {"type": "integer", "minimum": 1,
                                                      "maximum": 1000000, "default": 1000000},
                                 "max_cells": {"type": "integer", "minimum": 1, "maximum": 1000000,
                                               "default": 1000000},
                                 "threshold_m": {"type": "number", "minimum": 0}},
                                ("entity_id", "part_id", "point_m")),
    "generate_chair_asset": Tool("Create and store a deterministic six-part voxel-aligned chair asset candidate. "
                                 "This writes an asset manifest without adding a v1 world entity.",
                                 "_generate_chair_asset", "asset_write",
                                 deepcopy(CHAIR_INPUT_SCHEMA["properties"])),
    "resume_geometry_query": Tool("Continue a budget-limited point or entity-pair search at its original "
                                  "snapshot. Each continuation_ref is single-use. Budgets are additional.",
                                  "_resume_geometry_query", "read",
                                  {"branch": _branch, "continuation_ref": {"type": "string", "minLength": 1},
                                   "max_cells": {"type": "integer", "minimum": 1, "maximum": 1000000},
                                   "triangle_budget": {"type": "integer", "minimum": 1, "maximum": 1000000}},
                                  ("continuation_ref", "max_cells")),
    "read_geometry_asset": Tool("Read a geometry manifest, or inspect a part's octree node and its eight "
                                "children. An address inside a stored or implicit leaf returns that covering leaf. "
                                "A boundary leaf can page candidate source triangles in asset-local coordinates. "
                                "Historical manifests retain their content hash. The reply includes an "
                                "effective_import_report when current volume counts differ from the saved report.",
                                "_read_geometry_asset", "read",
                                {"branch": _branch, "asset_ref": {"type": "string", "minLength": 1},
                                 "part_id": {"type": "string", "minLength": 1},
                                 "depth": {**_integer, "default": 0}, "morton": {**_integer, "default": 0},
                                 "include_surface": {"type": "boolean", "default": True},
                                 "surface_offset": {**_integer, "default": 0},
                                 "surface_limit": {"type": "integer", "minimum": 1, "maximum": 256,
                                                   "default": 64}},
                                ("asset_ref",)),
    "import_model": Tool("Import an allowlisted glTF 2.0 binary model as an immutable, part-preserving "
                         "voxel-octree candidate stored by content reference. A part is filled only after "
                         "its shells and material regions are classified. Other parts retain surface observations.",
                         "_import_model_asset", "asset_write", deepcopy(MODEL_IMPORT_SCHEMA["properties"]),
                         tuple(MODEL_IMPORT_SCHEMA["required"])),
    "model-prepare-surface-index": Tool(
        "Prepare derived surface coordinates for an existing asset. A legacy asset requires a one-time source "
        "read. Repeating this operation reuses the completed index.", "_prepare_surface_index", "asset_write",
        {"asset_ref": _entity_id}, ("asset_ref",)),
    "instantiate_geometry_asset": Tool("Create a history-tracked scene entity referencing one generated or imported "
                                      "geometry asset, including every part. The entity name is a label. For an "
                                      "independently movable body import its split file or only its part_ids first.",
                                      "_instantiate_geometry_asset", "world_write",
                                      {"base_version": _integer,
                                       "asset_ref": {"type": "string", "minLength": 1},
                                       "entity_id": {"type": "string", "minLength": 1},
                                       "translation_m": {"type": "array", "items": {"type": "number"},
                                                         "minItems": 3, "maxItems": 3}},
                                      ("base_version", "asset_ref", "entity_id", "translation_m")),
    "model-instantiate-geometry-assets": Tool(
        "Place one or more shared geometry assets in one atomic history step. Every row places ALL parts of its "
        "asset_ref. To move bodies separately, import their split files or selected part_ids first. Each row sets its origin "
        "and optional right-handed rotation about its own origin. Use this to build repeated assembly members "
        "without separate placement, rotation or parenting calls. The write receipt includes the next revision "
        "and world version.", "_instantiate_geometry_assets", "world_write",
        {"base_version": _integer,
         "pose_space": {"type": "string", "enum": ["parent", "world"], "default": "parent",
                        "description": "Frame for all translations and rotation axes. Parent means the local frame "
                                       "of each row's assembly; rows without a parent use the world frame."},
         "instances": {"type": "array", "minItems": 1, "maxItems": MAX_BATCH_INSTANCES,
                       "items": {"type": "object", "additionalProperties": False,
                                 "required": ["asset_ref", "entity_id", "translation_m"],
                                 "properties": {"asset_ref": _entity_id, "entity_id": _entity_id,
                                                "translation_m": _translation,
                                                "parent_id": {**_entity_id, "description": "An existing assembly ID."},
                                                "rotation": {"type": "object", "additionalProperties": False,
                                                             "required": ["axis", "angle_deg"],
                                                             "properties": {"axis": {"oneOf": [_axis, _translation]},
                                                                            "angle_deg": {"type": "number"}}}}}}},
        ("base_version", "instances")),
    "geometry-select-cells": Tool(
        "Inspect a voxel selection at a coarse or fine local depth, filter by occupancy state, and return "
        "a reusable asset-bound selection. An optional asset-local local_box_m maps directly to a conservative "
        "outward-rounded region at depth, so only intersecting octree branches are visited. Refine the returned "
        "selection with a larger depth. A broad mixed frontier includes a followup_hint for budgeted shape "
        "searches. Any unread candidates are listed separately. When states filters cells, "
        "state_filter reports accepted states and excluded counts by state, including when the result is empty. "
        "An empty result applies only to that filter, depth and queried region. For a readable local occupancy "
        "cross-section, set format=ascii and slice_m. Supply selection or its fields directly.",
        "_select_cells", "read", {**_cell_inputs, **_cell_selection["properties"], **_cell_slice,
        "depth": {**_integer, "maximum": 17, "default": 1},
        "scan_scope": _scan_scope["geometry-select-cells"],
        "format": {"enum": ["cells", "ascii"], "default": "cells",
                   "description": "cells returns addresses and a reusable selection. ascii requires slice_m and "
                   "returns oriented text rows, a legend, pitch and first pixel center in local metres. "
                   "Limit 96 rows and columns per crop. A smaller box or lower depth reduces its extent."},
        "states": {"type": "array", "items": {"enum": ["mixed", "solid", "boundary", "unknown", "empty"]},
                   "uniqueItems": True, "minItems": 1},
        "local_box_m": _cell_query_box}),
    "geometry-combine-cells": Tool(
        "Combine the spatial regions of two voxel selections in the same instance and part using union, "
        "intersection or difference. The reusable output can be grouped, measured or extruded.",
        "_combine_cells", "read", {**_snapshot, "left": _cell_selection, "right": _cell_selection,
        "operation": {"type": "string", "enum": ["union", "intersection", "difference"]}},
        ("left", "right", "operation")),
    "geometry-prioritize-cell-regions": Tool(
        "Propose up to region_budget octree regions to inspect for a shape goal. Use when fine probes are "
        "limited and a direct geometry query cannot answer within budget. Read only bounded occupancy "
        "observations from this snapshot. By default (auto), when more structural candidates than the budget "
        "remain, send the goal and anonymous observations to configured Jev Choice; otherwise select directly. "
        "Use local for offline ranking or jev to explicitly request Jev. Unavailable Jev falls back to local. "
        "Pass the proposed selection and returned branch/step to geometry-select-cells for a finer read.",
        "_prioritize_cell_regions", "read", {**_cell_inputs,
        "goal": {"type": "string", "minLength": 1, "maxLength": 500,
                 "description": "Geometric features to look for in the anonymous regions."},
        "region_budget": {"type": "integer", "minimum": 1, "maximum": 8,
                          "description": "Maximum distinct regions proposed for subsequent fine inspection."},
        "candidate_depth": {"type": "integer", "minimum": 1, "maximum": 17, "default": 2},
        "observation_levels": {"type": "integer", "minimum": 0, "maximum": 3, "default": 1,
                               "description": "Additional shallow occupancy levels available for ranking. "
                                              "Zero uses only candidate bounds and occupancy."},
        "strategy": {"type": "string", "enum": ["auto", "local", "jev"], "default": "auto"}},
        ("selection", "goal", "region_budget")),
    "geometry-group-cells": Tool(
        "Group a voxel selection by positive-area face connectivity across octree depths. Return reusable "
        "component selections for solid or empty evidence, or for their possible covers.",
        "_group_cells", "read", {**_cell_inputs, **_cell_slice, "state": {"type": "string", "default": "solid",
        "enum": ["solid", "empty", "boundary", "possible_material", "possible_empty"]},
        "scan_scope": _scan_scope["geometry-group-cells"],
        "max_contacts": {"type": "integer", "minimum": 0, "maximum": 1000000, "default": 100000}},
        ("selection",)),
    "geometry-check-cell-passage": Tool(
        "Check whether face-connected void crosses between opposite sides of one bounded voxel region on a local "
        "axis. Exclude routes around the exterior of the region. Return a through path, blockage, or unresolved cells.",
        "_check_cell_passage", "read", {**_cell_inputs, "region": _cell_address, "axis": _axis,
        "max_contacts": {"type": "integer", "minimum": 0, "maximum": 1000000, "default": 100000}},
        ("selection", "region", "axis")),
    "geometry-track-cell-layers": Tool(
        "Track components across ordered local voxel section layers. Link overlapping projected regions and return "
        "candidate splits and merges with reusable selections and sampling limits. For a local feature, pass "
        "its bounds or selection.regions. For complete sections spanning a large part use whole_layer_sections.",
        "_track_cell_layers", "read", {**_cell_inputs, "axis": _axis,
        "scan_scope": _scan_scope["geometry-track-cell-layers"],
        "positions_m": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 32},
        "state": {"enum": ["solid", "empty", "boundary", "possible_material", "possible_empty"], "default": "solid"},
        "detail": {"enum": ["regions", "summary"], "description": "Use summary for component bounds, counts and witnesses; regions returns complete component selections."},
        "local_box_m": {"type": "array", "items": _translation, "minItems": 2, "maxItems": 2,
                        "description": "Optional asset-local box [minimum,maximum]. Only visit sampled layers in finest cells overlapping its interior."},
        "max_contacts": {"type": "integer", "minimum": 0, "maximum": 1000000, "default": 100000}},
        ("selection", "axis", "positions_m")),
    "geometry-compare-cell-material": Tool(
        "Compare two 3D voxel material selections in their world poses. Bound intersection and both difference "
        "volumes and distinguish separated sets, face, edge, point contact and positive volume overlap. "
        "For collision, penetration or touching alone use measure=intersection. A certified positive envelope gap "
        "settles the comparison immediately. Return dimension bounds, witnesses and local recheck addresses when uncertain.",
        "_compare_cell_material", "read", {**_snapshot, "left": _cell_selection, "right": _cell_selection,
        "measure": {"enum": ["intersection", "volumes"], "default": "volumes",
                    "description": "Both modes bound overlap and contact dimension. volumes also returns both directed differences."},
        "max_nodes": _cell_budget, "max_pairs": _cell_pair_budget}, ("left", "right")),
    "geometry-measure-cell-support-contact": Tool(
        "Measure two aligned world-axis support planes and the area where their separately projected cell covers overlap. "
        "Only report face contact when both support heights are exactly bounded to the same plane and the "
        "projected inner-area bound is positive. Uses import-time support-plane grids rather than whole-part projections.",
        "_measure_cell_support_contact", "read", {**_snapshot, "first": _whole_part_selection, "second": _whole_part_selection,
        "axis": _axis, "first_side": {"enum": ["min", "max"]}, "second_side": {"enum": ["min", "max"]}},
        ("first", "second", "axis", "first_side", "second_side")),
    "geometry-fit-cell-datum": Tool(
        "Fit a local point, axis or plane to the selected voxel boundary cells. Report model assumptions, support, "
        "residual bounds, directional uncertainty, degeneracy and addresses for local recheck.",
        "_fit_cell_datum", "read", {**_cell_inputs, "kind": {"enum": ["point", "axis", "plane"]}},
        ("selection", "kind")),
    "geometry-measure-cell-datum-angle": Tool(
        "Measure the smaller angle between two voxel plane or axis fits at their world poses. Propagate both "
        "direction uncertainties to a model-conditional interval in degrees and return local recheck options.",
        "_measure_cell_datum_angle", "read", {**_snapshot, "left": _cell_selection, "right": _cell_selection,
        "max_nodes": _cell_budget, "left_kind": {"enum": ["axis", "plane"], "default": "plane"},
        "right_kind": {"enum": ["axis", "plane"], "default": "plane"}}, ("left", "right")),
    "geometry-bound-cell-volume": Tool(
        "Bound a voxel selection's volume, visiting the largest unresolved contribution first. Start with selection "
        "and tolerance_m3 (maximum interval width); resume with continuation_ref and max_nodes. At stored resolution "
        "returns the highest-contribution uncertain leaves in asset-local coordinates for optional import refinement.",
        "_bound_cell_volume", "read", {**_cell_inputs, "tolerance_m3": {"type": "number", "minimum": 0},
                                      "continuation_ref": _entity_id}),
    "geometry-measure-cells": Tool(
        "Measure voxel material volume, union projection area, footprint bounds center, directional supports "
        "and optional section area in asset-local metres. For a section alone, use measure=section with slice_m "
        "to traverse only branches crossing that plane. Pass a candidate selection or bound the part with "
        "local_box_m and depth in this call. Conservative intervals include mixed cells and the unread frontier.",
        "_measure_cells", "read", {**_cell_inputs, **_cell_selection["properties"], "axis": {**_axis, "default": "z"},
        "scan_scope": _scan_scope["geometry-measure-cells"],
        "local_box_m": _cell_query_box,
        "depth": {**_integer, "maximum": 17, "description": "Stop subdivision within selected regions at "
                  "this octree depth. Defaults to the finest stored level. Used for outward box rounding."},
        "measure": {"type": "string", "enum": ["all", "section"], "default": "all",
                    "description": "all measures the selected volume, projection and supports; section measures only the slice."},
        "slice_m": {"type": "number", "description": "Optional asset-local section coordinate in metres."}}),
    "geometry-locate-cell-anchor": Tool(
        "Measure a footprint center, reference surface or world datum for precision placement. "
        "Locate the intersection of three world-axis support planes from named part-local cell selections. "
        "For each world axis choose min, max or the midpoint of that part's support extrema. Returns coordinate "
        "intervals, nominal point_world_m, worst-case position error and snapshot-bound pivot_evidence for rotation. "
        "Each axis can reference a different part. Use basis=indexed_surface for original mesh measurements "
        "and repeat on the edited step to verify offsets. The point may lie outside the material.",
        "_locate_cell_anchor", "read", {**_snapshot, **_anchor_inputs}, ("axes", "tolerance_m")),
    "geometry-find-cell-sections": Tool(
        "Find every local axial section band whose voxel area bounds include a target area. Search a closed "
        "coordinate range without assuming a monotone profile. Returns certified or possible bands and sample positions.",
        "_find_cell_sections", "read", {**_cell_inputs, "axis": {**_axis, "default": "z"},
        "target_area_m2": {"type": "number", "minimum": 0},
        "position_range_m": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2,
                             "description": "Closed interval in the asset-local frame. Defaults to the root span."}},
        ("selection", "target_area_m2")),
    "geometry-compare-cell-footprints": Tool(
        "Compare voxel footprint containment on a world coordinate plane. Bound intersection and outside area "
        "of the subject projection relative to the container and return a witness of protrusion when proved. "
        "Requires grid-aligned instance axes.",
        "_compare_cell_footprints", "read", {**_snapshot, "subject": _cell_selection, "container": _cell_selection,
        "axis": {**_axis, "default": "z"}, "max_nodes": _cell_budget}, ("subject", "container")),
    "geometry-measure-cell-footprint-distance": Tool(
        "Bound the world-plane distance from a voxel footprint boundary (including holes) to a finite segment. "
        "Uses the full projected selection at a grid-aligned pose and an optional inclusive minimum clearance. "
        "The supplied segment is a geometric argument; feature identity requires separate evidence. "
        "Use geometry-measure-cell-opening-distance to locate a physical gap in a wall base.",
        "_measure_cell_footprint_distance", "read", {**_cell_inputs, "axis": {**_axis, "default": "z"},
        "segment_uv_m": {"type": "array", "minItems": 2, "maxItems": 2,
                         "items": {"type": "array", "minItems": 2, "maxItems": 2, "items": {"type": "number"}},
                         "description": "Two endpoints in the remaining world axes in x/y/z order, in metres."},
        "threshold_m": {"type": "number", "minimum": 0, "description": "Minimum acceptable distance in metres."}},
        ("selection", "segment_uv_m")),
    "geometry-measure-cell-opening-distance": Tool(
        "Locate finite floor-level gaps between straight sections of a wall using its lower-support cell grid "
        "and the floor's upper-support cell grid. Measure the subject's complete projected cell footprint to "
        "each gap at the selected inner side. Requires wall, floor and subject as separately addressable complete "
        "parts. For one mesh combining them, inspect host cross-sections with geometry-measure-section. "
        "Compare candidate hosts, including continuous bases with zero gaps. "
        "Returns bounded endpoints, nearest-pair witnesses and threshold checks. If import omitted the grids, "
        "supply indexed_grid_pitch_m to build the missing grids for these parts from their indexed triangles.",
        "_measure_cell_opening_distance", "read", {**_snapshot, "wall": _whole_part_selection, "floor": _whole_part_selection,
        "subject": _whole_part_selection, "normal_axis": _axis, "side": {"enum": ["min", "max"]},
        "axis": {**_axis, "default": "z"}, "tolerance_m": {"type": "number", "exclusiveMinimum": 0},
        "threshold_m": {"type": "number", "minimum": 0},
        "indexed_grid_pitch_m": {"type": "number", "minimum": 1e-9, "maximum": 1e3,
            "description": "Optional pitch for missing grids in metres, at least the project minimum."},
        "max_indexed_faces": {"type": "integer", "minimum": 1, "maximum": 65536, "default": 4096,
            "description": "Combined face-read budget for missing grids. Checked before reading any faces."}},
        ("wall", "floor", "subject", "normal_axis", "side")),
    "geometry-align-cells": Tool(
        "Compute the world-axis translation interval to align two voxel selections by min, center or max "
        "support, evaluating each oriented cell in its instance pose. Read-only.",
        "_align_cells", "read", {**_cell_pair_inputs, "axis": _axis,
        "mode": {"enum": ["min", "center", "max"], "default": "center"}}, ("moving", "fixed", "axis")),
    "geometry-measure-cell-clearance": Tool(
        "Bound the shortest world-space distance between voxel material sets from two selections with a "
        "best-first search. Start with moving and fixed, or resume the immutable snapshot with only "
        "continuation_ref and per-page budgets. Returns attainable upper bounds, candidate lower bounds "
        "and local regions requiring finer spatial evidence. For minimum unsigned surface distance, ranking "
        "or a nearest-face witness on open/thin meshes, choose metric=indexed_surface on complete parts. "
        "Supply threshold_m to decide whether the gap is at least that distance. A lower bound can prove it "
        "immediately. A smaller gap is witnessed by source faces and world points. "
        "Use material evidence to classify solid containment or interpenetration.",
        "_measure_cell_clearance", "read", {**_cell_pair_inputs, "max_pairs": {**_cell_budget,
        "description": "Maximum new candidate pairs on this page."},
        "metric": {"enum": ["material", "indexed_surface"], "description": "Defaults to material. Omit on continuation."},
        "threshold_m": {"type": "number", "minimum": 0,
                        "description": "Optional inclusive minimum distance for indexed_surface. Omit on continuation."},
        "continuation_ref": {"type": "string"}}, ()),
    "geometry-extrude-cells": Tool(
        "Extrude the union projection of a voxel selection along its local x/y/z axis between two "
        "coordinates in metres. Create an immutable cell asset in the input local frame. "
        "Pass branch and step for the input snapshot; base_version applies to world edits. "
        "Use model-instantiate-geometry-assets to place the result. To move an existing planar surface in place, "
        "inspect it and use geometry-offset-planar-patch.",
        "_extrude_cells", "asset_write", {**_cell_inputs, "axis": _axis, "start_m": {"type": "number"},
        "end_m": {"type": "number"}, "max_output_nodes": _cell_output_budget}, ("selection", "axis", "start_m", "end_m")),
    "geometry-clip-cells": Tool(
        "Clip a voxel selection with a local plane and keep the positive or negative half-space as an immutable "
        "cell asset. Refine only cells crossing the cut. Instantiate the asset to measure the retained material.",
        "_clip_cells", "asset_write", {**_cell_inputs, "plane_point_m": _translation, "plane_normal": _translation,
        "keep_side": {"enum": ["positive", "negative"], "default": "positive"},
        "extra_levels": {**_integer, "maximum": 17, "default": 0,
                         "description": "Extra cut refinement beyond input depth, subject to total depth 17."},
        "max_output_nodes": _cell_output_budget}, ("selection", "plane_point_m", "plane_normal")),
    "geometry-observe-cells": Tool("Read existing octree cells from an asset-local address, optionally on an "
                                   "axis-aligned slice. Each cell has its actual size and occupancy state. "
                                   "complete means the requested levels were visited. Resume each frontier "
                                   "address with its returned levels and the same slice at the same snapshot.",
                                   "_observe_cells", "read",
                                   {**_snapshot, "entity_id": _entity_id, "part_id": _entity_id,
                                    "depth": {**_integer, "default": 0}, "morton": {**_integer, "default": 0},
                                    "levels": {"type": "integer", "minimum": 0, "maximum": 17, "default": 1},
                                    "max_nodes": {"type": "integer", "minimum": 1, "maximum": 4096, "default": 512},
                                    "axis": {"type": "string", "enum": ["x","y","z"], "default": "z"},
                                    "slice_m": {"type": "number", "description": "Asset-local plane coordinate in metres."}},
                                   ("entity_id", "part_id")),
    "geometry-read-cell-surface": Tool("Read the available surface evidence clipped to one stored boundary leaf. "
                                       "Page through the candidate face IDs and inspect patch coverage and winding.",
                                       "_inspect_cell_surface", "read",
                                       {**_region, "surface_policy": _surface_policy, "part_id": _entity_id, "offset": {**_integer, "default": 0},
                                        "limit": {"type":"integer", "minimum":1, "maximum":256, "default":64}},
                                       ("entity_id","part_id","depth","morton")),
    "geometry-refine-region": Tool("Re-evaluate boundary cells in a part-local box against their saved surface "
                                   "evidence. Commit the new index on one instance. Report achieved cell size, "
                                   "charged tests and unresolved addresses for subsequent observation.",
                                   "_refine_region", "world_write",
                                   {"base_version": _integer, "entity_id": _entity_id, "part_id": _entity_id,
                                    "asset_ref": {**_entity_id, "description": "Optional expected immutable source asset."},
                                    "region_m": {"type": "array", "items": _translation, "minItems": 2, "maxItems": 2,
                                                 "description": "Asset-local [minimum XYZ, maximum XYZ] in metres. "
                                                                "Equal bounds on an axis restrict the region to a plane."},
                                    "target_cell_size_m": _length,
                                    "max_child_tests": {**_integer, "default": 128},
                                    "max_triangle_tests": {**_integer, "default": 100000}},
                                   ("base_version", "entity_id", "part_id", "region_m", "target_cell_size_m")),
    "geometry-measure-plane-angle": Tool(
        "Measure the smaller angle in degrees between two source planes identified by positive-area "
        "patches in stored boundary leaves. Returns world normals and clipped polygon witnesses at one snapshot.",
        "_measure_plane_angle", "read", {**_snapshot, "surface_a": _leaf_face, "surface_b": _leaf_face},
        ("surface_a", "surface_b")),
    "geometry-inspect-surface-region": Tool(
        "Trace the edge-connected components of selected source faces, including ordered boundary rings, "
        "local vertices and adjacent unselected faces. Inspect completeness and issues before treating a "
        "rim as a joint. Uses the source triangle numbering of one immutable asset.",
        "_inspect_surface_region", "read",
        {"asset_ref": _entity_id, "part_id": _entity_id,
         "face_ids": {"type": "array", "minItems": 1, "uniqueItems": True, "items": _integer}},
        ("asset_ref", "part_id", "face_ids")),
    "geometry-detach-surface-region": Tool(
        "Detach a connected source-face region from a closed part, along its verified local rim. Use "
        "a planar cap or supply an inferred interface disk of source vertex-index triples. Both solids "
        "are closed and keep their placement. Supply the exact asset used to select the region.",
        "_detach_surface_region", "world_write",
        {"base_version": _integer, "entity_id": _entity_id, "part_id": _entity_id, "asset_ref": _entity_id,
         "new_entity_id": _entity_id, "face_ids": {"type": "array", "minItems": 1, "uniqueItems": True, "items": _integer},
         "interface_triangles": {"type": "array", "minItems": 1,
                                 "items": {"type": "array", "minItems": 3, "maxItems": 3, "items": _integer}}},
        ("base_version", "entity_id", "part_id", "asset_ref", "new_entity_id", "face_ids")),
    "geometry-preview-split-components": Tool(
        "Preview candidate mesh groups in a GLB part by shared edges and shell nesting. "
        "Touching objects may share a group, and one assembly may span several groups. "
        "Load the whole source part to report component IDs, face counts, asset-local bounds and cavity counts "
        "for geometry-split-components. Use geometry-measure-section to compare candidate cross-sections "
        "and geometry-read-cell-surface (include_diagnostics=true) for source faces in a selected boundary leaf.",
        "_preview_split_components", "read", {"part_id": _entity_id, "asset_ref": _entity_id}, ("asset_ref", "part_id")),
    "geometry-split-components": Tool(
        "Split disconnected source surfaces of an imported GLB part into independently movable children "
        "of the original instance. Uses shared source edges and groups closed cavity shells with their body. "
        "Keeps asset-local source triangles and world placement. Other parts stay together in a remaining child. "
        "Rebuilds the new child grids at the original base voxel pitch. "
        "Returns component IDs, entity IDs, asset refs and local bounds. A connected feature can be selected "
        "and detached separately with geometry-detach-surface-region.",
        "_split_components", "world_write",
        {"base_version": _integer, "entity_id": _entity_id, "part_id": _entity_id, "asset_ref": _entity_id},
        ("base_version", "entity_id", "part_id", "asset_ref")),
    "geometry-inspect-planar-patch": Tool(
        "Find the edge-connected, equally oriented planar patch containing seed_face_id from a leaf or coplanar section. Return asset-local "
        "normal, area, bounds, selected and adjacent triangle counts, and a reusable plane datum. "
        "Pass the datum with the same snapshot and entity frame to geometry-measure-constraint.",
        "_inspect_planar_patch", "read", {**_snapshot, **_patch}, ("entity_id", "part_id", "seed_face_id")),
    "geometry-offset-planar-patch": Tool(
        "Translate a connected planar patch by offset_m along the seed triangle's asset-local winding normal. "
        "Shared vertices deform incident triangles. The edited source must remain a valid solid. Supply the "
        "asset_ref used for selection. The operation updates the existing single-part instance and rebuilds its part "
        "index. Import multipart targets independently with part_ids or extract the part before editing.",
        "_offset_planar_patch", "world_write",
        {"base_version": _integer, "asset_ref": _entity_id, **_patch, "offset_m": {"type": "number"}},
        ("base_version", "asset_ref", "entity_id", "part_id", "seed_face_id", "offset_m")),
    "geometry-extract-part": Tool("Detach an existing part into an independently movable entity at the same "
                                  "position. The last detached part leaves its original node as an assembly.",
                                  "_extract_part", "world_write",
                                  {"base_version": _integer, "entity_id": _entity_id, "part_id": _entity_id,
                                   "new_entity_id": _entity_id}, ("base_version", "entity_id", "part_id", "new_entity_id")),
    "geometry-split-part": Tool("Split a closed triangle part by an asset-local plane and cap both sides. "
                                "The edit receipt's stored_mesh_checks verifies encoded topology, cap area and "
                                "plane residual, and compares strictly retained source triangles for each kept side. "
                                "keep_side=both (default) keeps the negative side in the original entity and "
                                "requires positive_entity_id. For positive or negative, the selected capped half "
                                "stays in the original entity. Other existing parts move together "
                                "to the remaining_entity_id returned in the receipt. New triangles retain source "
                                "face references and cap labels in the edit receipt. indexed_only uses the "
                                "complete stored face index to preserve the uncut mesh and validates capped solids.",
                                "_split_part", "world_write",
                                {"base_version": _integer, "entity_id": _entity_id, "part_id": _entity_id,
                                 "positive_entity_id": _entity_id, "plane_point_m": _translation, "plane_normal": _translation,
                                 "surface_policy": _surface_policy, "triangle_budget": {"type": "integer", "minimum": 1,
                                     "maximum": 1000000, "description": "Input face budget including retained siblings; "
                                         "indexed_only defaults to 100000."},
                                 "keep_side": {"type": "string", "enum": ["both", "positive", "negative"], "default": "both"}},
                                ("base_version", "entity_id", "part_id", "plane_point_m", "plane_normal")),
    "geometry-edit-linked-profiles": Tool(
        "Atomically rebuild and position linked prismatic profiles across separate indexed geometry instances. "
        "For a through opening, rim and insert, use each closed section's exterior (ring_index 0) and "
        "holes (1 onward, sorted by UV bounds). Bind once using world axis_u and axis_v and snapshot asset_refs. "
        "Each binding part_id or stretches entry names a supplied member role. Reshaped roles require "
        "single-part instances; translations apply to the whole instance. Width delta stretches or moves "
        "each specified role by its factor. Circle mode uses the measured area of circle_source and optional "
        "radial_offset_m. Later provide owner_id with width_m or profile_mode. Returns rebuilt and moved IDs.",
        "_edit_linked_profiles", "world_write",
        {"base_version": _integer, "owner_id": _entity_id, "binding": BINDING_SCHEMA, "width_m": _length,
         "surface_policy": {"type": "string", "enum": ["indexed_only"], "default": "indexed_only"},
         "output_tolerance_m": {"type": "number", "exclusiveMinimum": 0, "default": .001},
         "members": {"type": "array", "minItems": 1, "maxItems": 4096, "items": {
             "type": "object", "properties": {"role": _entity_id, "entity_id": _entity_id, "asset_ref": _entity_id},
             "required": ["role", "entity_id", "asset_ref"], "additionalProperties": False}},
         "profile_mode": {"type": "string", "enum": ["source", "circle"]},
         "triangle_budget": {"type": "integer", "minimum": 1, "maximum": 1000000, "default": 100000}},
        ("base_version", "owner_id")),
    "geometry-edit-parametric-parts": Tool(
        "Bind and rebuild parts of one geometry instance from a stable source datum; axes are asset-local. "
        "Provide binding once, then change width_m or profile_mode in subsequent edits. "
        "stretches grow the +U end by the width delta, translations move by factor times that delta. "
        "Rings use index 0 for the exterior, then holes sorted by UV bounds. Each ring's move_factor "
        "shifts along U and stretch_factor grows its U span. In circle mode, circle_source specifies the "
        "equal-area source ring; radial_offset_m sets an optional concentric offset. Extrusions reuse "
        "the original axial limits and must reproduce their source caps before modification.",
        "_edit_parametric_parts", "world_write",
        {"base_version": _integer, "entity_id": _entity_id, "binding": BINDING_SCHEMA, "width_m": _length,
         "profile_mode": {"type": "string", "enum": ["source", "circle"]}}, ("base_version", "entity_id")),
    "geometry-create-plate": Tool("Generate an immutable rectangular plate in metres, with thickness along Z. "
                                  "Pass its asset_ref in one row of model-instantiate-geometry-assets.",
                                  "_generate_plate_asset", "asset_write",
                                  {"width_m": {**_length, "default": .125}, "depth_m": {**_length, "default": .125},
                                   "thickness_m": {**_length, "default": .015625},
                                   "voxel_size_m": {**_length, "default": .0078125}}, tool_group="geometry"),
    "geometry-preview-plate-hole": Tool("Preview one rectangular through-hole in a native plate at a snapshot. "
                                       "Changing the parameters recomputes the hole from the original plate.",
                                       "_preview_plate_hole", "read", {**_snapshot, **_hole},
                                       ("entity_id", "width_m"), tool_group="geometry"),
    "geometry-edit-plate-hole": Tool("Cut or resize the rectangular through-hole on one native plate instance. "
                                    "Supply the preview_ref to commit exactly the previewed version and parameters.",
                                    "_edit_plate_hole", "world_write",
                                    {"base_version": _integer, **_hole, "preview_ref": _entity_id},
                                    ("base_version", "entity_id", "width_m"), tool_group="geometry"),
    "geometry-create-assembly": Tool("Create an assembly with a local translation in metres.",
                                    "_create_assembly", "world_write",
                                    {"base_version": _integer, "entity_id": _entity_id, "parent_id": _entity_id,
                                     "translation_m": _translation}, ("base_version", "entity_id"),
                                    tool_group="geometry"),
    "geometry-reparent-entity": Tool("Move an entity under an assembly or to the world root. By default its "
                                    "world position is preserved. Omit parent_id for the root.",
                                    "_reparent_entity", "world_write",
                                    {"base_version": _integer, "entity_id": _entity_id,
                                     "parent_id": _entity_id, "keep_world": {"type": "boolean", "default": True}},
                                    ("base_version", "entity_id"), tool_group="geometry"),
    "geometry-list-children": Tool("Read the direct children of an assembly, or the roots of a world snapshot.",
                                  "_assembly_children", "read", {**_snapshot, "entity_id": _entity_id},
                                  tool_group="geometry"),
    "model-export-geometry": Tool("Export geometry from a historical snapshot as base64 GLB (metres, Y-up). "
                                 "assembly exports the union, parts retains separate component shells. "
                                 "auto uses native geometry or occupied cells. source preserves the current "
                                 "triangles of selected parts, including caps. indexed reads the stored face "
                                 "coordinates in face order. Use mode=parts for multiple triangle meshes.",
                                 "_export_geometry", "read",
                                 {**_snapshot, "entity_ids": {**_ids, "minItems": 1},
                                  "part_ids": {**_ids, "minItems": 1, "description":
                                               "Optional subset of part IDs unique within the selected entities. "
                                               "Omit for whole entities, including repeated instances."},
                                  "mode": {"type": "string", "enum": ["assembly", "parts"], "default": "assembly"},
                                  "surface": {"type": "string", "enum": ["auto", "voxel", "exact", "source", "indexed"], "default": "auto"},
                                  "verify_mesh": {"type": "boolean", "default": False, "description":
                                                  "Decode the emitted GLB and report its SHA-256 and per-node edge "
                                                  "incidence, winding, duplicate and degenerate triangles."},
                                  "max_cells": {"type": "integer", "minimum": 1, "maximum": 2_000_000},
                                  "max_triangles": {"type": "integer", "minimum": 1, "maximum": 500_000}},
                                 tool_group="model"),
    "history_undo": Tool("Undo one geometry or selection change on the active branch.", "_undo", "session_write", {}),
    "history_redo": Tool("Restore the next recorded geometry or selection change.", "_redo", "session_write", {}),
    "history_switch": Tool("Switch to another branch at its saved editing position.", "_switch",
                           "session_write", {"branch": _branch}, ("branch",)),
    "create_project": Tool("Create a new empty project in the shared workspace. Returns its document ID and URL.",
                            "workspace_create_project", "document_write",
                            {"name": {"type": "string", "minLength": 1, "maxLength": 120}}, ("name",),
                            scope="workspace"),
    "branch_project": Tool("Create an independent project copy at the selected branch and step. In MCP, execute "
                            "result.next_call for the new copy's cursor. Set working_copy_id on each call to "
                            "read or edit the copy. Omit it to target the original project.",
                           "workspace_branch_project", "document_write",
                           {"name": {"type": "string", "minLength": 1, "maxLength": 120},
                            "source_branch": _branch, "step": _integer}, ("name",), scope="workspace"),
}


# Describes the geometry algorithm, including construction and reads of stored
# octree nodes. Scene hierarchy, snapshot I/O and replay are separate concerns.
_OCTREE_USAGE = {
    "none": frozenset({
        "geometry-inspect-surface-region", "geometry-locate-bounds", "geometry-preview-split-components",
        "project-save-finding", "project-list-findings",
        "model-export-posed-glb",
        "geometry-match-planar-landmarks", "geometry-transform-datum", "geometry-measure-constraint",
        "geometry-solve-translation",
        "generate_stack", "select_ids", "translate",
        "generate_chair_asset", "query_cube_clearance", "geometry-measure-surface-area",
        "geometry-derive-equal-area-profile",
        "geometry-create-assembly", "geometry-reparent-entity", "geometry-list-children",
        "read_region_focus", "state_read", "history_read", "history_undo", "history_redo",
        "history_switch", "create_project", "branch_project",
    }),
    "conditional": frozenset({
        "geometry-query-spatial",
        "motion-check-translation", "motion-check-rotation", "geometry-analyze-recesses", "geometry-rotate",
        "capture_view", "select_top", "read_geometry_asset", "instantiate_geometry_asset", "resolve_region",
        "model-instantiate-geometry-assets",
        "set_region_focus", "query_entity_bounds", "query_scene_distance", "query_entity_relation",
        "resume_geometry_query", "geometry-extract-part", "geometry-split-part", "model-export-geometry",
        "geometry-measure-projection", "geometry-measure-volume", "geometry-measure-projection-distance",
        "geometry-measure-section", "geometry-find-section",
        "geometry-inspect-planar-patch", "geometry-query-projection-containment",
    }),
    "used": frozenset({
        "geometry-select-cells", "geometry-measure-cells", "geometry-bound-cell-volume", "geometry-locate-cell-anchor", "geometry-align-cells", "geometry-measure-cell-clearance",
        "geometry-extrude-cells", "geometry-group-cells", "geometry-combine-cells", "geometry-prioritize-cell-regions",
        "geometry-find-cell-sections", "geometry-compare-cell-footprints", "geometry-clip-cells",
        "geometry-measure-cell-footprint-distance", "geometry-measure-cell-opening-distance",
        "geometry-measure-cell-support-contact",
        "geometry-check-cell-passage", "geometry-track-cell-layers", "geometry-compare-cell-material",
        "geometry-fit-cell-datum", "geometry-measure-cell-datum-angle",
        "motion-check-cell-rotation", "motion-check-cell-translation", "geometry-match-cell-features",
        "geometry-detach-surface-region", "geometry-split-components",
        "geometry-survey-surface-levels", "geometry-match-section-contours", "model-prepare-surface-index",
        "query_point_to_part", "geometry-observe-cells", "geometry-read-cell-surface",
        "geometry-measure-plane-angle",
        "geometry-refine-region", "list_geometry_parts", "analyze_geometry_components", "import_model",
        "geometry-create-plate", "geometry-preview-plate-hole", "geometry-edit-plate-hole",
        "geometry-offset-planar-patch", "geometry-edit-parametric-parts", "geometry-edit-linked-profiles",
    }),
}
TOOL_OCTREE_USAGE = {name: usage for usage, names in _OCTREE_USAGE.items() for name in names}


# These operations expose cell addresses or source-face details that are useful
# for diagnosis, but should not be the first tools an Agent reaches for during
# an ordinary measurement task.
AGENT_DIAGNOSTIC_TOOLS = frozenset({
    "geometry-query-spatial",
    "resolve_region",
    "read_geometry_asset",
    "analyze_geometry_components",
    "geometry-observe-cells",
    "geometry-read-cell-surface",
    "geometry-refine-region",
    "geometry-survey-surface-levels",
    "geometry-measure-plane-angle",
    "geometry-inspect-surface-region",
    "geometry-detach-surface-region",
})


def tool_title(name):
    return f"{name} [非八叉树]" if TOOL_OCTREE_USAGE.get(name) == "none" else name


_CELL_QUERY_START_FIELDS = {
    "geometry-bound-cell-volume": ("selection", "tolerance_m3"),
    "geometry-measure-cell-clearance": ("moving", "fixed"),
    "motion-check-cell-rotation": ("moving", "obstacles", "axis", "pivot_m", "angle_range_deg"),
}


def _input_schema(name, tool):
    schema = {"type": "object", "properties": deepcopy(tool.properties),
              "required": list(tool.required), "additionalProperties": False}
    if name in ("geometry-select-cells", "geometry-measure-cells"):
        schema["oneOf"] = [
            {"required": ["selection"], "not": {"anyOf": [{"required": [k]} for k in _cell_selection["properties"]]}},
            {"required": ["entity_id", "part_id"], "not": {"required": ["selection"]}},
        ]
    start = _CELL_QUERY_START_FIELDS.get(name)
    if start:
        bound = start + (("max_nodes", "angular_tolerance_deg") if name == "motion-check-cell-rotation" else ())
        if name == "geometry-measure-cell-clearance":
            bound += ("metric", "threshold_m")
            schema["if"] = {"required": ["threshold_m"]}
            schema["then"] = {"required": ["metric"], "properties": {"metric": {"const": "indexed_surface"}}}
        schema["oneOf"] = [
            {"required": list(start), "not": {"required": ["continuation_ref"]}},
            {"required": ["continuation_ref"], "not": {"anyOf": [{"required": [k]} for k in bound]}},
        ]
    return schema


def tool_definitions():
    """Describe tool arguments; workspace-scope calls require a document service dispatcher."""
    return [{"name": name, "title": tool_title(name), "octree_usage": TOOL_OCTREE_USAGE.get(name, "unclassified"),
             "description": tool.description, "tool_version": tool.tool_version,
             "effect": tool.effect, "scope": tool.scope, "required_envelope": list(tool.required_envelope),
             "tool_group": tool.tool_group or _classify_tool_group(name),
             "agent_visibility": "diagnostic" if name in AGENT_DIAGNOSTIC_TOOLS else "default",
             "inputSchema": _input_schema(name, tool),
             "annotations": {"readOnlyHint": tool.read_only}} for name, tool in TOOL_REGISTRY.items()]
