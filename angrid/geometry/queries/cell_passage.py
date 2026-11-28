"""Void connectivity between opposite faces of a bounded octree region."""

from heapq import heapify, heappop, heappush
from itertools import chain

from ...core.errors import WorldError
from ..assets.voxel_assets import _decode_morton
from .cell_connectivity import MAX_CONTACT_TESTS, _visit_face_neighbors
from .cell_selection import normalize_regions


def _route(neighbors, starts, ends, certain, visit=None):
    """Minimize cells needing evidence, then length in face crossings."""
    cost = {node: (int(node not in certain), 0) for node in starts}
    parents = {node: None for node in starts}
    queue = [(unknown, steps, node) for node, (unknown, steps) in cost.items()]
    heapify(queue)
    while queue:
        unknown, steps, node = heappop(queue)
        if (unknown, steps) != cost[node]:
            continue
        if visit is not None:
            visit(node, unknown)
        if node in ends:
            path = []
            while node is not None:
                path.append(node)
                node = parents[node]
            return path[::-1]
        for other in neighbors[node]:
            candidate = (unknown + int(other not in certain), steps + 1)
            if other not in cost or candidate < cost[other]:
                cost[other] = candidate
                parents[other] = node
                heappush(queue, (*candidate, other))
    return []


def _void_cells(walk, region):
    depth, morton = region["depth"], region["morton"]
    states = {}
    records = ((c, c["state"]) for c in walk["cells"])
    for cell, state in chain(records, ((c, "unread") for c in walk["frontier"])):
        if state == "solid":
            continue
        if state not in ("empty", "unknown", "mixed", "boundary", "unread"):
            raise WorldError("invalid cell occupancy in passage query")
        d, m = cell["depth"], cell["morton"]
        if d < depth:
            if m == morton >> (3 * (depth - d)):
                states[depth, morton] = "unknown" if state == "boundary" else state
        elif m >> (3 * (d - depth)) == morton:
            states[d, m] = state
    return states


def check_cell_passage(tree, walk, *, axis, region, max_contacts=100000, events=None):
    """Test for a positive-face-connected void path confined to selection ∩ region.

    Every confirmed empty cell may be traversed. Every unresolved or unread
    cell is allowed in a second, conservative test. A closed end or a solid
    separator in the latter rules out a passage for any allowed material.
    """
    if axis not in ("x", "y", "z"):
        raise WorldError("passage axis must be x, y or z")
    if type(max_contacts) is not int or not 0 <= max_contacts <= MAX_CONTACT_TESTS:
        raise WorldError(f"max_contacts must be between 0 and {MAX_CONTACT_TESTS}")
    if walk.get("slice") is not None or walk.get("position_range") is not None:
        raise WorldError("passage requires a volume walk covering the selected region")
    max_depth = tree["max_depth"]
    region, = normalize_regions([region], max_depth)
    depth, morton = region["depth"], region["morton"]
    normal = "xyz".index(axis)
    coord = _decode_morton(morton, depth)[normal]
    region_lo = coord << (max_depth - depth)
    region_hi = (coord + 1) << (max_depth - depth)
    states = _void_cells(walk, region)
    addresses = sorted(states)
    starts, ends, certain = [], set(), set()
    for i, (d, m) in enumerate(addresses):
        idx = _decode_morton(m, d)[normal]
        if (idx << (max_depth - d)) == region_lo:
            starts.append(i)
        if ((idx + 1) << (max_depth - d)) == region_hi:
            ends.add(i)
        if states[d, m] == "empty":
            certain.add(i)

    def address(i):
        d, m = addresses[i]
        return {"depth": d, "morton": m}

    def visit(i, unknown):
        events.append({"action": "search", **address(i), "state": states[addresses[i]],
                       "reason": "certain_empty_candidate" if unknown == 0 else "possible_void_candidate"})

    neighbors = [[] for _ in addresses]
    def add_edge(i, j):
        neighbors[i].append(j)
        neighbors[j].append(i)

    complete, tested, probes = True, 0, 0
    path = []
    status, reason, kind = "blocked", "no_possible_path", None
    if starts and ends:
        complete, tested, probes = _visit_face_neighbors(addresses, max_depth, max_contacts, add_edge)
        path = _route(neighbors, starts, ends, certain, visit if events is not None else None)
        if path and all(i in certain for i in path):
            status, reason, kind = "through", "confirmed_empty_path", "confirmed_empty"
        else:
            if path:
                status, reason, kind = "unresolved", "path_uses_uncertain_cells", "possible_empty"
            if not complete:
                status, reason = "unresolved", "contact_budget_reached"
    uncertain = [i for i in path if i not in certain]
    if events is not None:
        previous = None
        for i in path:
            current = address(i)
            event = {"action": "path", **current, "state": states[addresses[i]],
                     "reason": "possible_void_path" if uncertain else "certain_empty_path"}
            if previous is not None:
                event["previous_cell"] = previous
            events.append(event)
            previous = current
    pending = [address(i) for i in uncertain if states[addresses[i]] == "unread"]
    measured = [address(i) for i in uncertain if states[addresses[i]] != "unread"]
    retry = None
    if not complete and status == "unresolved" and max_contacts < MAX_CONTACT_TESTS:
        retry = min(MAX_CONTACT_TESTS, max(1, 2 * max_contacts))
    return {"axis": axis, "region": region, "status": status, "stop_reason": reason,
            "domain": "selection_intersect_region", "terminals": "opposite_region_faces",
            "adjacency": "positive_face_area", "witness_kind": kind,
            "witness_path": [address(i) for i in path],
            "recheck_regions": [address(i) for i in uncertain], "unread_regions": pending,
            "refinement_regions": measured, "contact_budget_exhausted": not complete, "retry_max_contacts": retry,
            "certain_empty_cells": len(certain), "possible_empty_cells": len(addresses),
            "contact_tests": tested, "max_contacts": max_contacts, "face_index_probes": probes,
            "adjacency_search_complete": complete}
