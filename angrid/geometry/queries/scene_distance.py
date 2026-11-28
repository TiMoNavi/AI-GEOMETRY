"""Distance bounds to known occupancy in cube worlds and voxelized models."""

from dataclasses import dataclass
from fractions import Fraction
import heapq
from itertools import count
import math

from ..spatial.oriented_box import BoxFrame, closest_pair, cube_bounds, oriented_cube
from .queries import distance_interval, precision_options, query_point
from ..assets.voxel_assets import iter_asset_voxels
from ..assets.volume import part_volume_status, source_volume_status
from ...core.errors import WorldError
from ...core.world import geometry_world


@dataclass
class _Node:
    bounds: tuple
    # One real cube in this subtree. Its nearest point supplies an attainable upper bound.
    representative: tuple
    children: tuple = ()


def _build(items):
    if len(items) == 1:
        return _Node(items[0][1], items[0])
    lower = tuple(min(item[1][0][i] for item in items) for i in range(3))
    upper = tuple(max(item[1][1][i] for item in items) for i in range(3))
    axis = max(range(3), key=lambda i: upper[i] - lower[i])
    # Equal-size cubes have the same centre ordering as their lower corners.
    items.sort(key=lambda item: (item[1][0][axis], item[0]))
    middle = len(items) // 2
    left, right = _build(items[:middle]), _build(items[middle:])
    return _Node((lower, upper), left.representative, (left, right))


def _nearest(point, bounds, box=None):
    if box is not None:
        squared, nearest, _ = closest_pair(box, point)
        return squared, nearest
    corner = tuple(min(max(p, low), high) for p, low, high in zip(point, *bounds))
    return sum((p - c) ** 2 for p, c in zip(point, corner)), corner


def _width(low, high):
    """Enclose the difference of two JSON floats from above."""
    exact = Fraction(high) - Fraction(low)
    width = high - low
    return math.nextafter(width, math.inf) if Fraction(width) < exact else width


def query_scene_distance(world, point_m, query_options=None, *, geometry_assets=None):
    """Measure nonnegative distance to occupied volume; inside and touching give zero.

    The build uses only geometric bounds and is independent of the query point.
    max_cells counts nodes whose boxes are evaluated during best-first search,
    including the root. A split evaluates both children together.
    """
    world = geometry_world(world)
    geometry_assets = geometry_assets or {}
    has_voxels = any(entity.get("geometry_ref") for entity in world["entities"])
    epsilon, budget, source = precision_options(query_options, has_voxels=has_voxels)
    point = query_point(point_m)
    size = Fraction(world["cell_size_m"])
    items = []
    containing = []
    for entity in world["entities"]:
        if entity.get("geometry_ref"):
            asset_ref = entity["geometry_ref"]
            asset = geometry_assets.get(asset_ref)
            if asset is None:
                raise WorldError(f"missing geometry asset: {asset_ref}")
            frame = BoxFrame(entity)
            for part_id, state, corner, width, depth, morton in iter_asset_voxels(
                    asset, include_address=True):
                upper = tuple(Fraction(x) + Fraction(width) for x in corner)
                bounds = frame.bounds(corner, upper)
                box = None if frame.aligned else frame.cube(corner, width)
                cell = {"part_id": part_id, "state": state, "depth": depth, "morton": morton,
                        "corner_m": list(map(float, bounds[0] if box is None else box.origin)), "cell_size_m": width}
                if box is not None:
                    cell["rotation_axes"] = entity["rotation_axes"]
                candidate = (entity["id"], bounds, cell, box)
                items.append(candidate)
                if (all(low <= coordinate <= high for coordinate, low, high in zip(point, *bounds))
                        and (box is None or box.point_side(point)[0] != "outside")):
                    containing.append(candidate)
            continue
        bounds = cube_bounds(size, entity)
        box = oriented_cube(size, entity)
        candidate = (entity["id"], bounds, None, box)
        items.append(candidate)
        if (all(low <= coordinate <= high for coordinate, low, high in zip(point, *bounds))
                and (box is None or box.point_side(point)[0] != "outside")):
            containing.append(candidate)
    evidence = {"source": source, "method": "point_location_then_best_first_aabb", "point_m": list(point_m),
                "preprocessing_entities": len(world["entities"]), "preprocessing_nodes": 0,
                "point_location_tests": len(items),
                "witness_entity_id": None, "witness_point_m": None}
    classification = source_volume_status(
        part_volume_status(part)
        for entity in world["entities"] if entity.get("geometry_ref")
        for part in geometry_assets[entity["geometry_ref"]]["parts"]
    )
    result = {"world_version": world["version"],
              "metric": "point_to_occupied_union_distance" if has_voxels else "point_to_solid_union_distance",
              "unit": "m",
              "source_policy": source,
              "source_volume_classification": classification,
              "query_options": {"epsilon_m": epsilon, "max_cells": budget, "source_policy": source},
              "interval_m": None, "interval_width_m": None, "met_tolerance": False, "visited_nodes": 0,
              "verdict": "empty", "stop_reason": "empty_world", "evidence": evidence}
    if not items:
        return result
    if containing:
        witness = min(containing, key=lambda item: item[0])
        evidence.update(witness_entity_id=witness[0], witness_point_m=[float(value) for value in point],
                        witness_cell=witness[2])
        result.update(interval_m=[0, 0], interval_width_m=0, met_tolerance=True,
                      verdict="inside_or_surface", stop_reason="exact_geometry")
        return result

    # The minimum unresolved node distance is a lower bound for every unvisited
    # descendant. Frontier entries at or above a witnessed upper bound can be discarded.
    root = _build(items)
    evidence["preprocessing_nodes"] = max(0, 2 * len(items) - 1)
    serials = count()
    root_lower, _ = _nearest(point, root.bounds)
    witness, witness_bounds, witness_cell, box = root.representative
    best, witness_point = _nearest(point, witness_bounds, box)
    frontier = [(root_lower, next(serials), root)]
    visited = 1
    epsilon_sq = Fraction(epsilon) ** 2
    while True:
        lower = min(best, frontier[0][0]) if frontier else best
        if lower == best:
            stop = "exact_geometry"
            break
        # sqrt(best) - sqrt(lower) <= epsilon, tested on exact squared quantities.
        excess = best - lower - epsilon_sq
        if excess <= 0 or excess ** 2 <= 4 * epsilon_sq * lower:
            low, high = distance_interval(lower)[0], distance_interval(best)[1]
            if _width(low, high) <= epsilon:
                stop = "tolerance_reached"
                break
        if visited + 2 > budget:
            stop = "node_budget_reached"
            break
        _, _, node = heapq.heappop(frontier)
        for child in node.children:
            visited += 1
            entity_id, entity_bounds, cell, box = child.representative
            upper, candidate = _nearest(point, entity_bounds, box)
            if upper < best or (upper == best and entity_id < witness):
                best, witness, witness_point, witness_cell = upper, entity_id, candidate, cell
            if child.children:
                bound, _ = _nearest(point, child.bounds)
                if bound < best:
                    heapq.heappush(frontier, (bound, next(serials), child))

    low, high = distance_interval(lower)[0], distance_interval(best)[1]
    width = _width(low, high)
    if stop == "exact_geometry" and width > epsilon:
        stop = "float_output_precision"
    verdict = "inside_or_surface" if best == 0 else "outside" if lower > 0 else "undetermined"
    evidence.update(witness_entity_id=witness, witness_point_m=[float(coord) for coord in witness_point],
                    witness_cell=witness_cell)
    result.update(interval_m=[low, high], interval_width_m=width, verdict=verdict, visited_nodes=visited,
                  met_tolerance=width <= epsilon, stop_reason=stop)
    return result
