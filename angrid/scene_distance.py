"""Best-first distance bounds for a point and the union of a v1 scene's solid cubes."""

from dataclasses import dataclass
from fractions import Fraction
import heapq
from itertools import count
import math

from .queries import cube_bounds, distance_interval, precision_options, query_point
from .world import validate_world


@dataclass
class _Node:
    bounds: tuple
    # One real cube in this subtree. Its nearest point supplies an attainable upper bound.
    representative: tuple
    children: tuple = ()


def _build(items):
    if len(items) == 1:
        return _Node(items[0][1], items[0])
    lower = tuple(min(bounds[0][i] for _, bounds in items) for i in range(3))
    upper = tuple(max(bounds[1][i] for _, bounds in items) for i in range(3))
    axis = max(range(3), key=lambda i: upper[i] - lower[i])
    # Equal-size cubes have the same centre ordering as their lower corners.
    items.sort(key=lambda item: (item[1][0][axis], item[0]))
    middle = len(items) // 2
    left, right = _build(items[:middle]), _build(items[middle:])
    return _Node((lower, upper), left.representative, (left, right))


def _nearest(point, bounds):
    corner = tuple(min(max(p, low), high) for p, low, high in zip(point, *bounds))
    return sum((p - c) ** 2 for p, c in zip(point, corner)), corner


def _width(low, high):
    """Enclose the difference of two JSON floats from above."""
    exact = Fraction(high) - Fraction(low)
    width = high - low
    return math.nextafter(width, math.inf) if Fraction(width) < exact else width


def query_scene_distance(world, point_m, query_options=None):
    """Measure nonnegative distance to occupied volume; inside and touching give zero.

    The build uses only geometric bounds and is independent of the query point.
    max_cells counts nodes whose boxes are evaluated during best-first search,
    including the root. A split evaluates both children together.
    """
    validate_world(world)
    epsilon, budget, source = precision_options(query_options)
    point = query_point(point_m)
    size = Fraction(world["cell_size_m"])
    items = []
    containing = []
    for entity in world["entities"]:
        bounds = cube_bounds(size, entity)
        items.append((entity["id"], bounds))
        if all(low <= coordinate <= high for coordinate, low, high in zip(point, *bounds)):
            containing.append(entity["id"])
    evidence = {"source": source, "method": "point_location_then_best_first_aabb", "point_m": list(point_m),
                "preprocessing_entities": len(items), "preprocessing_nodes": 0,
                "point_location_tests": len(items),
                "witness_entity_id": None, "witness_point_m": None}
    result = {"world_version": world["version"], "metric": "point_to_solid_union_distance", "unit": "m",
              "source_policy": source,
              "query_options": {"epsilon_m": epsilon, "max_cells": budget, "source_policy": source},
              "interval_m": None, "interval_width_m": None, "met_tolerance": False, "visited_nodes": 0,
              "verdict": "empty", "stop_reason": "empty_world", "evidence": evidence}
    if not items:
        return result
    if containing:
        witness = min(containing)
        evidence.update(witness_entity_id=witness, witness_point_m=[float(value) for value in point])
        result.update(interval_m=[0, 0], interval_width_m=0, met_tolerance=True,
                      verdict="inside_or_surface", stop_reason="exact_geometry")
        return result

    # The minimum unresolved node distance is a lower bound for every unvisited
    # descendant. Frontier entries at or above a witnessed upper bound can be discarded.
    root = _build(items)
    evidence["preprocessing_nodes"] = max(0, 2 * len(items) - 1)
    serials = count()
    root_lower, _ = _nearest(point, root.bounds)
    witness, witness_bounds = root.representative
    best, witness_point = _nearest(point, witness_bounds)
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
            entity_id, entity_bounds = child.representative
            upper, candidate = _nearest(point, entity_bounds)
            if upper < best or (upper == best and entity_id < witness):
                best, witness, witness_point = upper, entity_id, candidate
            if child.children:
                bound, _ = _nearest(point, child.bounds)
                if bound < best:
                    heapq.heappush(frontier, (bound, next(serials), child))

    low, high = distance_interval(lower)[0], distance_interval(best)[1]
    width = _width(low, high)
    if stop == "exact_geometry" and width > epsilon:
        stop = "float_output_precision"
    verdict = "inside_or_surface" if best == 0 else "outside" if lower > 0 else "undetermined"
    evidence.update(witness_entity_id=witness, witness_point_m=[float(coord) for coord in witness_point])
    result.update(interval_m=[low, high], interval_width_m=width, verdict=verdict, visited_nodes=visited,
                  met_tolerance=width <= epsilon, stop_reason=stop)
    return result
