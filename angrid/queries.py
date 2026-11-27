"""Precision-bounded queries over placed cube primitives."""

from decimal import Decimal, localcontext
from fractions import Fraction
import math

from .oriented_box import BoxFrame, closest_pair
from .rotation import IDENTITY, is_lattice_rotation
from .world import WorldError, finite_number, geometry_world


DEFAULT_EPSILON_M = 0.001
DEFAULT_MAX_CELLS = 2000
MAX_CELLS = 1_000_000
SOURCE_POLICIES = ("exact_v1_cube", "voxel_only")


def query_point(point_m):
    if (not isinstance(point_m, (list, tuple)) or len(point_m) != 3
            or any(not finite_number(value) for value in point_m)):
        raise WorldError("point_m must contain three finite coordinates in metres")
    return tuple(Fraction(value) for value in point_m)


def cube_bounds(size, entity):
    """Compute physical corners from the exact input parameters before rounding for JSON."""
    if "rotation_axes" in entity:
        lower = tuple(size * cell for cell in entity["local_cell"])
        return BoxFrame(entity).bounds(lower, tuple(value + size for value in lower))
    lower = tuple(size * cell + Fraction(translation)
                  for cell, translation in zip(entity["local_cell"], entity["translation_m"]))
    return lower, tuple(value + size for value in lower)


def oriented_cube(size, entity):
    axes = entity.get("rotation_axes", IDENTITY)
    if is_lattice_rotation(axes):
        return None
    return BoxFrame(entity).cube(tuple(size * i for i in entity["local_cell"]), size)


def _float_enclosure(value):
    """Return adjacent float bounds that contain an exact rational number."""
    with localcontext() as context:
        context.prec = 100
        estimate = float(Decimal(value.numerator) / Decimal(value.denominator))
    if not math.isfinite(estimate):
        raise WorldError("query result is outside the supported finite metre range")
    represented = Fraction.from_float(estimate)
    lower = estimate if represented <= value else math.nextafter(estimate, -math.inf)
    upper = estimate if represented >= value else math.nextafter(estimate, math.inf)
    if not (math.isfinite(lower) and math.isfinite(upper)):
        raise WorldError("query result is outside the supported finite metre range")
    return lower, upper


def distance_interval(value_sq):
    with localcontext() as context:
        context.prec = 100
        estimate = float((Decimal(value_sq.numerator) / Decimal(value_sq.denominator)).sqrt())
    if not math.isfinite(estimate):
        raise WorldError("query result is outside the supported finite metre range")
    represented_sq = Fraction.from_float(estimate) ** 2
    lower = estimate if represented_sq <= value_sq else math.nextafter(estimate, -math.inf)
    upper = estimate if represented_sq >= value_sq else math.nextafter(estimate, math.inf)
    if not math.isfinite(upper):
        raise WorldError("query result is outside the supported finite metre range")
    return lower, upper


def precision_options(options, *, has_voxels=False):
    if options is None:
        options = {}
    if not isinstance(options, dict) or set(options) - {"epsilon_m", "max_cells", "source_policy"}:
        raise WorldError("query_options may contain epsilon_m, max_cells, and source_policy")
    epsilon = options.get("epsilon_m", DEFAULT_EPSILON_M)
    if not finite_number(epsilon) or epsilon <= 0:
        raise WorldError("query_options.epsilon_m must be a finite positive number in metres")
    budget = options.get("max_cells", DEFAULT_MAX_CELLS)
    if type(budget) is not int or not 1 <= budget <= MAX_CELLS:
        raise WorldError(f"query_options.max_cells must be an integer from 1 to {MAX_CELLS}")
    source = options.get("source_policy", "voxel_only" if has_voxels else "exact_v1_cube")
    if source == "voxel_only" and not has_voxels:
        raise WorldError("the current world stores exact v1 cubes, not a voxel-only geometry payload")
    if source == "exact_v1_cube" and has_voxels:
        raise WorldError("this scene contains imported voxels; use source_policy voxel_only")
    if source not in SOURCE_POLICIES:
        raise WorldError("source_policy must be exact_v1_cube or voxel_only")
    return float(epsilon), budget, source


def query_cube_clearance(world, entity_id, point_m, query_options=None):
    """Measure signed point-to-surface distance from one exact v1 cube.

    A negative result means the point is inside the cube, zero means it lies on
    its surface, and a positive result means it is outside. Computation uses the
    stored pose and cube dimensions, including the oriented faces.
    """
    world = geometry_world(world)
    epsilon, budget, source = precision_options(query_options)
    if not isinstance(entity_id, str) or not entity_id.strip():
        raise WorldError("entity_id must be a non-empty entity ID")
    point = query_point(point_m)
    entity = next((item for item in world["entities"] if item["id"] == entity_id), None)
    if entity is None:
        raise WorldError(f"unknown entity ID: {entity_id}")
    if entity.get("geometry_ref"):
        raise WorldError("query_cube_clearance accepts one legacy cube entity; use query_scene_distance")

    size = Fraction(world["cell_size_m"])
    lower, upper = cube_bounds(size, entity)
    box = oriented_cube(size, entity)
    if box is not None:
        verdict, squared = box.point_side(point)
        if verdict == "outside":
            squared, _, _ = closest_pair(box, point)
        low, high = distance_interval(squared)
        if verdict == "inside":
            low, high = -high, -low
    else:
        offsets = tuple(max(a - p, Fraction(0), p - b) for a, b, p in zip(lower, upper, point))
        if any(offsets):
            low, high = distance_interval(sum(offset * offset for offset in offsets))
            verdict = "outside"
        else:
            nearest_face = min(min(p - a, b - p) for a, b, p in zip(lower, upper, point))
            low, high = _float_enclosure(-nearest_face)
            verdict = "surface" if nearest_face == 0 else "inside"

    interval_width = high - low
    meets_tolerance = interval_width <= epsilon
    return {
        "world_version": world["version"],
        "entity_id": entity_id,
        "geometry_version": entity["geometry_version"],
        "metric": "signed_point_to_cube_surface_distance",
        "unit": "m",
        "exact_distance_m": low * 0.5 + high * 0.5,
        "interval_m": [low, high],
        "verdict": verdict,
        "query_options": {
            "epsilon_m": epsilon,
            "max_cells": budget,
            "source_policy": source,
        },
        "visited_nodes": 1,
        "interval_width_m": interval_width,
        "stop_reason": "exact_geometry" if meets_tolerance else "float_output_precision",
        "met_tolerance": meets_tolerance,
        "evidence": {
            "method": "oriented_cube" if box is not None else "analytic_axis_aligned_cube",
            "point_m": list(point_m),
            "bounds_m": [[float(value) for value in lower], [float(value) for value in upper]],
            "source": "v1_entity_cube",
        },
    }
