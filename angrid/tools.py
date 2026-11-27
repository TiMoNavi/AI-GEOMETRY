"""Discoverable tools for one AnGrid editing session."""

from copy import deepcopy
from dataclasses import dataclass
from typing import Callable, Union

from .operations import generate_stack, rotate, select_ids, translate
from .render import DEFAULT_IMAGE_SIZE, MAX_IMAGE_SIZE, MIN_IMAGE_SIZE, VIEW_NAMES
from .generators.chair import CHAIR_INPUT_SCHEMA
from .geometry_components import analyze_connected_components
from .geometry_inspection import list_geometry_parts
from .geometry_point import query_point_to_part
from .geometry_sections import measure_triangle_mesh_section
from .parametric_parts import BINDING_SCHEMA
from .importers import MODEL_IMPORT_SCHEMA


def _generate(world, selection, **args):
    updated = generate_stack(world, **args)
    return updated, selection, [e["id"] for e in updated["entities"]]


def _select_ids(world, selection, ids):
    hits = select_ids(world, ids)
    return world, hits, hits


def _translate(world, selection, **args):
    return translate(world, **args), selection, args["ids"]


def _rotate(world, selection, **args):
    return rotate(world, **args), selection, args["ids"]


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
_region = {**_snapshot, "entity_id": {"type": "string", "minLength": 1},
           "part_id": {"type": "string", "minLength": 1, "description": "Omit for the entire entity."},
           "depth": {**_integer, "default": 0}, "morton": {**_integer, "default": 0}}

_entity_id = {"type": "string", "minLength": 1}
_leaf_face = {"type": "object", "additionalProperties": False,
              "properties": {"entity_id": _entity_id, "part_id": _entity_id, "depth": _integer,
                             "morton": _integer, "face_id": _integer},
              "required": ["entity_id", "part_id", "depth", "morton", "face_id"]}
_translation = {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3}
_landmarks = {"type": "array", "minItems": 2, "maxItems": 8,
              "items": {"type": "array", "minItems": 2, "maxItems": 2, "items": {"type": "number"}}}
_length = {"type": "number", "exclusiveMinimum": 0}
_motion_members = {"type": "array", "minItems": 1, "maxItems": 16, "uniqueItems": True,
                   "items": {"type": "object", "properties": {"entity_id": _entity_id, "part_id": _entity_id},
                             "required": ["entity_id", "part_id"], "additionalProperties": False}}
_patch = {"entity_id": _entity_id, "part_id": _entity_id,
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
    "motion-check-rotation": Tool(
        "Check continuous right-hand rotation of selected source parts around one world axis against static "
        "parts. The saved pose is at reference_angle_deg. Returns inclusive contact and positive-volume "
        "overlap intervals with endpoint flags. Signed world-coordinate axes support certified prism "
        "projections with clipped leaf witnesses. Swept hulls and recursive occupied-cell bounds can "
        "exclude other shapes and oblique axes. Inspect complete and unresolved_intervals_deg.",
        "_prepare_motion_check_rotation", "read",
        {**_snapshot, "moving": _motion_members, "obstacles": _motion_members, "pivot_m": _translation,
         "axis": {**_translation, "description": "Nonzero world-space direction, normalized on use."},
         "angle_range_deg": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2,
                             "description": "Increasing interval, up to one revolution."},
         "reference_angle_deg": {"type": "number", "default": 0},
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
    "translate": Tool("Translate the specified entities along world axes in metres.", _translate, "world_write",
                      {"base_version": _integer, "ids": {**_ids, "minItems": 1},
                       "unit": {"type": "string", "enum": ["m"]},
                       "delta": {"type": "array", "items": {"type": "number"},
                                 "minItems": 3, "maxItems": 3}}, ("base_version", "ids", "unit", "delta")),
    "geometry-rotate": Tool(
        "Rotate entities and their descendants once around a shared world-space pivot. "
        "Accepts any finite signed angle in degrees. Positive angles follow the right-hand rule. "
        "The local octree and its Morton addresses move with the instance.",
        _rotate, "world_write",
        {"base_version": _integer, "ids": {**_ids, "minItems": 1},
         "pivot_m": {**_translation, "description": "World-space point on the rotation axis, in metres."},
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
    "project-list-findings": Tool("List the project's saved conclusions, including their snapshots and evidence.",
                                  "_list_findings", "read", {}, tool_group="project"),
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
    "query_entity_relation": Tool("Measure clearance and occupancy relation between two entities or parts. "
                                  "Results describe the stored occupied-box representation. Imported model "
                                  "boxes use their voxelized geometry. Traverses indexed nodes on demand. "
                                  "threshold_m asks whether clearance is at least that many metres. "
                                  "source_surface measures unsigned source-surface separation, including "
                                  "surfaces of nested objects. source_topology classifies boundary intersection "
                                  "dimension and solid interiors with independent evidence. triangle_budget "
                                  "limits source face pairs in either source mode.",
                                  "_prepare_query_entity_relation", "read",
                                  {"branch": _branch, "step": _integer,
                                   "entity_a_id": {"type": "string", "minLength": 1},
                                   "entity_b_id": {"type": "string", "minLength": 1},
                                   "part_a_id": {"type": "string", "minLength": 1},
                                   "part_b_id": {"type": "string", "minLength": 1},
                                   "query_options": {"type": "object", "additionalProperties": False,
                                                     "if": {"required": ["triangle_budget"]},
                                                     "then": {"required": ["source_policy"],
                                                              "properties": {"source_policy": {"enum": ["source_surface", "source_topology"]}}},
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
                                                         "enum": ["exact_v1_cube", "voxel_only", "source_surface", "source_topology"]},
                                   }}},
                                  ("entity_a_id", "entity_b_id")),
    "geometry-measure-projection": Tool(
        "Orthogonally project selected source or native parts of an instance onto a world plane and "
        "measure their union in square metres. A simple clip polygon in plane UV metres also returns "
        "uncovered regions and whether they touch the clip boundary. In one explicit part, component_ids "
        "or face_ids restricts the union to the selected source surface. The result includes the UV basis.",
        "_prepare_geometry_measure_projection", "read",
        {**_snapshot, "entity_id": _entity_id,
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
        {**_snapshot, "entity_id": _entity_id, "part_id": _entity_id,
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
        "solid penetration and end face support perpendicular to motion, with null for unresolved evidence.",
        "_prepare_translation_sweep", "read",
        {**_snapshot, "moving_entity_id": _entity_id, "fixed_entity_id": _entity_id, "displacement_m": _translation,
         "moving_part_id": _entity_id, "fixed_part_id": _entity_id, "start_offset_m": _translation,
         "max_cells": {"type": "integer", "minimum": 1, "maximum": 1000000, "default": 100000},
         "triangle_budget": {"type": "integer", "minimum": 1, "maximum": 1000000, "default": 100000}},
        ("moving_entity_id", "fixed_entity_id", "displacement_m")),
    "geometry-measure-volume": Tool(
        "Measure material volume in cubic metres for one part or the union of an instance's parts. "
        "source_mesh uses the solid topology of source meshes or native boundaries. octree_bounds "
        "requests lower and upper bounds from stored cell evidence. Unresolved solids can return unknown.",
        "_prepare_geometry_measure_volume", "read",
        {**_snapshot, "entity_id": _entity_id, "part_id": _entity_id,
         "method": {"type": "string", "enum": ["source_mesh", "octree_bounds"], "default": "source_mesh"}},
        ("entity_id",), tool_group="geometry"),
    "geometry-query-projection-containment": Tool(
        "Test whether a complete source or native projection lies within another projection on the same world "
        "plane, including its boundary. Returns outside area and a UV witness, including line or point overhangs.",
        "_prepare_geometry_query_projection_containment", "read",
        {**_snapshot, "entity_id": _entity_id, "container_entity_id": _entity_id,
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
        {"branch": _branch, "step": _integer,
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
                                "box bounds, triangle and voxel counts, and available surface evidence.",
                                "_list_geometry_parts", "read",
                                {"asset_ref": {"type": "string", "minLength": 1},
                                 "offset": {"type": "integer", "minimum": 0, "default": 0},
                                 "limit": {"type": "integer", "minimum": 1, "maximum": 256,
                                           "default": 100}}, ("asset_ref",)),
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
    "instantiate_geometry_asset": Tool("Create a history-tracked scene entity referencing one generated or imported "
                                      "geometry asset. The immutable asset remains shared by reference.",
                                      "_instantiate_geometry_asset", "world_write",
                                      {"base_version": _integer,
                                       "asset_ref": {"type": "string", "minLength": 1},
                                       "entity_id": {"type": "string", "minLength": 1},
                                       "translation_m": {"type": "array", "items": {"type": "number"},
                                                         "minItems": 3, "maxItems": 3}},
                                      ("base_version", "asset_ref", "entity_id", "translation_m")),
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
                                       {**_region, "part_id": _entity_id, "offset": {**_integer, "default": 0},
                                        "limit": {"type":"integer", "minimum":1, "maximum":256, "default":64}},
                                       ("entity_id","part_id","depth","morton")),
    "geometry-refine-region": Tool("Re-evaluate boundary cells in a part-local box against their saved surface "
                                   "evidence. Commit the new index on one instance. Report achieved cell size, "
                                   "charged tests and unresolved addresses for subsequent observation.",
                                   "_refine_region", "world_write",
                                   {"base_version": _integer, "entity_id": _entity_id, "part_id": _entity_id,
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
    "geometry-inspect-planar-patch": Tool(
        "Find the edge-connected, equally oriented planar patch containing a source triangle. Return asset-local "
        "normal, area, bounds, and selected and adjacent triangle counts for verification before editing.",
        "_inspect_planar_patch", "read", {**_snapshot, **_patch}, ("entity_id", "part_id", "seed_face_id")),
    "geometry-offset-planar-patch": Tool(
        "Translate a connected planar patch by offset_m along the seed triangle's asset-local winding normal. "
        "Shared vertices deform incident triangles. The edited source must remain a valid solid. Supply the "
        "asset_ref used for selection. For a multipart instance, detach the target with geometry-extract-part.",
        "_offset_planar_patch", "world_write",
        {"base_version": _integer, "asset_ref": _entity_id, **_patch, "offset_m": {"type": "number"}},
        ("base_version", "asset_ref", "entity_id", "part_id", "seed_face_id", "offset_m")),
    "geometry-extract-part": Tool("Detach an existing part into an independently movable entity at the same "
                                  "position. The last detached part leaves its original node as an assembly.",
                                  "_extract_part", "world_write",
                                  {"base_version": _integer, "entity_id": _entity_id, "part_id": _entity_id,
                                   "new_entity_id": _entity_id}, ("base_version", "entity_id", "part_id", "new_entity_id")),
    "geometry-split-part": Tool("Split a closed triangle part by an asset-local plane and cap both sides. "
                                "keep_side=both (default) keeps the negative side in the original entity and "
                                "requires positive_entity_id. For positive or negative, the selected capped half "
                                "stays in the original entity. Other existing parts move together "
                                "to the remaining_entity_id returned in the receipt. New triangles retain source "
                                "face references and cap labels in the edit receipt.",
                                "_split_part", "world_write",
                                {"base_version": _integer, "entity_id": _entity_id, "part_id": _entity_id,
                                 "positive_entity_id": _entity_id, "plane_point_m": _translation, "plane_normal": _translation,
                                 "keep_side": {"type": "string", "enum": ["both", "positive", "negative"], "default": "both"}},
                                ("base_version", "entity_id", "part_id", "plane_point_m", "plane_normal")),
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
                                  "Pass its asset_ref to instantiate_geometry_asset.",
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
                                 "triangles of selected parts, including caps. Use parts for multiple source meshes.",
                                 "_export_geometry", "read",
                                 {**_snapshot, "entity_ids": {**_ids, "minItems": 1},
                                  "part_ids": {**_ids, "minItems": 1},
                                  "mode": {"type": "string", "enum": ["assembly", "parts"], "default": "assembly"},
                                  "surface": {"type": "string", "enum": ["auto", "voxel", "exact", "source"], "default": "auto"},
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
    "branch_project": Tool("Create an independent project copy from this project's saved history, assets, and "
                            "branches. The copy opens at the selected source branch and step.",
                           "workspace_branch_project", "document_write",
                           {"name": {"type": "string", "minLength": 1, "maxLength": 120},
                            "source_branch": _branch, "step": _integer}, ("name",), scope="workspace"),
}


# Describes the geometry algorithm, including construction and reads of stored
# octree nodes. Scene hierarchy, snapshot I/O and replay are separate concerns.
_OCTREE_USAGE = {
    "none": frozenset({
        "geometry-inspect-surface-region",
        "project-save-finding", "project-list-findings",
        "model-export-posed-glb",
        "geometry-match-planar-landmarks",
        "generate_stack", "select_ids", "translate", "geometry-rotate",
        "generate_chair_asset", "query_cube_clearance", "geometry-measure-surface-area",
        "geometry-derive-equal-area-profile",
        "geometry-create-assembly", "geometry-reparent-entity", "geometry-list-children",
        "read_region_focus", "state_read", "history_read", "history_undo", "history_redo",
        "history_switch", "create_project", "branch_project",
    }),
    "conditional": frozenset({
        "motion-check-translation", "motion-check-rotation", "geometry-analyze-recesses",
        "capture_view", "select_top", "read_geometry_asset", "instantiate_geometry_asset", "resolve_region",
        "set_region_focus", "query_entity_bounds", "query_scene_distance", "query_entity_relation",
        "resume_geometry_query", "geometry-extract-part", "geometry-split-part", "model-export-geometry",
        "geometry-measure-projection", "geometry-measure-volume", "geometry-measure-projection-distance",
        "geometry-measure-section", "geometry-find-section",
        "geometry-inspect-planar-patch", "geometry-query-projection-containment",
    }),
    "used": frozenset({
        "geometry-detach-surface-region",
        "geometry-survey-surface-levels",
        "query_point_to_part", "geometry-observe-cells", "geometry-read-cell-surface",
        "geometry-measure-plane-angle",
        "geometry-refine-region", "list_geometry_parts", "analyze_geometry_components", "import_model",
        "geometry-create-plate", "geometry-preview-plate-hole", "geometry-edit-plate-hole",
        "geometry-offset-planar-patch", "geometry-edit-parametric-parts",
    }),
}
TOOL_OCTREE_USAGE = {name: usage for usage, names in _OCTREE_USAGE.items() for name in names}


def tool_title(name):
    return f"{name} [非八叉树]" if TOOL_OCTREE_USAGE.get(name) == "none" else name


def tool_definitions():
    """Describe tool arguments; workspace-scope calls require a document service dispatcher."""
    return [{"name": name, "title": tool_title(name), "octree_usage": TOOL_OCTREE_USAGE.get(name, "unclassified"),
             "description": tool.description, "tool_version": tool.tool_version,
             "effect": tool.effect, "scope": tool.scope, "required_envelope": list(tool.required_envelope),
             "tool_group": tool.tool_group or _classify_tool_group(name),
             "inputSchema": {"type": "object", "properties": deepcopy(tool.properties),
                             "required": list(tool.required), "additionalProperties": False},
             "annotations": {"readOnlyHint": tool.read_only}} for name, tool in TOOL_REGISTRY.items()]
