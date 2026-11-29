"""Associate components of parallel cell sections using positive-area planar overlap."""

from bisect import bisect_left
from collections import defaultdict
from typing import NamedTuple

from ...core.errors import WorldError
from ..assets.voxel_assets import _decode_morton
from .cell_connectivity import MAX_CONTACT_TESTS, _COVERS, _UNCERTAIN, connected_cell_regions
from .cell_measurements import _planar_span
from .cell_selection import broad_part_window, regions_fill_window, sampled_layers


def broad_layer_footprint(tree, bounds, box, axis, positions, regions=None):
    """Count sampled grid positions for boxes covering at least 90% of each part span."""
    if axis not in ("x", "y", "z"):
        raise WorldError("layer tracking requires an x/y/z axis")
    normal = "xyz".index(axis)
    depth = tree["max_depth"]
    overlaps = broad_part_window(tree, bounds, box, depth)
    if overlaps is None:
        return 0
    spans = [hi - lo for lo, hi in overlaps]
    lo, hi = overlaps[normal]
    layers = {index for index in sampled_layers(tree, normal, positions) if index is not None and lo <= index < hi}
    size = len(layers) * spans[(normal + 1) % 3] * spans[(normal + 2) % 3]
    if regions is not None and not regions_fill_window(regions, depth, depth, overlaps):
        return 0
    return size


def _layer_walks(tree, walk, normal, indices):
    depth = tree["max_depth"]
    window = walk.get("finest_index_window")
    active = [(layer, i) for i, layer in enumerate(indices)
              if layer is not None and (window is None or window[normal][0] <= layer < window[normal][1])]
    layers = [layer for layer, _ in active]
    slices = [{"cells": [], "frontier": [], "unread_window_ancestors": []} for _ in indices]
    for key in ("cells", "frontier"):
        for cell in walk[key]:
            d = cell["depth"]
            width = 1 << (depth - d)
            coord = _decode_morton(cell["morton"], d)
            start = coord[normal] * width
            bucket = key
            if key == "frontier" and window is not None:
                # An unread cube straddling the window can join unrelated components outside it.
                # Keep its address for a new read without inferring connectivity through the whole cube.
                if any(c * width < lo or (c + 1) * width > hi for c, (lo, hi) in zip(coord, window)):
                    bucket = "unread_window_ancestors"
            for _, index in active[bisect_left(layers, start):bisect_left(layers, start + width)]:
                slices[index][bucket].append(cell)
    for sliced in slices:
        sliced["complete"] = not sliced["frontier"] and not sliced["unread_window_ancestors"]
    return slices


class _SectionCell(NamedTuple):
    start: int
    end: int
    component: int
    axial_start: int
    axial_end: int
    confirmed: bool
    depth: int
    morton: int

    def address(self):
        return {"depth": self.depth, "morton": self.morton}


def _component_spans(tree, components, normal, known):
    """Morton intervals encode disjoint projected squares on a shared sampled plane."""
    result = []
    for component in components:
        for address in component["regions"]:
            d, m = address["depth"], address["morton"]
            shift = tree["max_depth"] - d
            start, end = _planar_span(d, m, shift, (normal + 1) % 3, (normal + 2) % 3)
            axial_start = _decode_morton(m, d)[normal] << shift
            result.append(_SectionCell(start, end, component["id"], axial_start,
                                       axial_start + (1 << shift), (d, m) in known, d, m))
    return sorted(result)


def _associate(before, after, limit):
    i = j = tests = 0
    links = {}
    while i < len(before) and j < len(after):
        a, b = before[i], after[j]
        if a.start < b.end and b.start < a.end:
            if tests == limit:
                break
            tests += 1
            key = a.component, b.component
            # Their projected squares overlap. Directly touching or overlapping
            # axial intervals offer a continuous column between both planes.
            continuous = a.confirmed and b.confirmed and a.axial_start <= b.axial_end and b.axial_start <= a.axial_end
            if key not in links or (continuous and not links[key][0]):
                links[key] = (continuous, a, b)
        if a.end <= b.end:
            i += 1
        if b.end <= a.end:
            j += 1
    outgoing, incoming = defaultdict(list), defaultdict(list)
    records = []
    for (start, end), (continuous, a, b) in sorted(links.items()):
        outgoing[start].append(end)
        incoming[end].append(start)
        records.append({"from_component": start, "to_component": end, "witness_regions": [a.address(), b.address()],
                        "evidence": "confirmed_contiguous_cells" if continuous else "projected_overlap_only"})
    return {"links": records, "overlap_enumeration_complete": i == len(before) or j == len(after),
            "split_candidates": [{"from_component": k, "to_components": v} for k, v in outgoing.items() if len(v) > 1],
            "merge_candidates": [{"from_components": v, "to_component": k} for k, v in incoming.items() if len(v) > 1],
            "overlap_tests": tests}


def track_cell_layers(tree, walk, *, axis, positions_m, state="solid", max_contacts=100000):
    """Inspect 2–32 increasing local positions and report associations between successive planes.

    Components are numbered locally per plane. Projected overlap across a gap
    supports a correspondence hypothesis. A witnessed continuous column is
    separately identified. Neither establishes semantic object identity.
    """
    if axis not in ("x", "y", "z") or not isinstance(state, str) or state not in _COVERS:
        raise WorldError("layer tracking requires an x/y/z axis and a cell cover state")
    if type(max_contacts) is not int or not 0 <= max_contacts <= MAX_CONTACT_TESTS:
        raise WorldError(f"max_contacts must be between 0 and {MAX_CONTACT_TESTS}")
    normal = "xyz".index(axis)
    indices = sampled_layers(tree, normal, positions_m)
    sampled = walk.get("sample_planes")
    if sampled is not None and (sampled["axis"] != axis or
            any(i is not None and i not in sampled["finest_layers"] for i in indices)):
        raise WorldError("layer positions must be covered by the sampled planes of the walk")
    window = walk.get("position_range")
    if ((walk.get("slice") is not None and sampled is None) or (window and (window["axis"] != axis or
            positions_m[0] < window["position_range_m"][0] or positions_m[-1] > window["position_range_m"][1]))):
        raise WorldError("layer positions must lie within the axial range of the walk")
    slices = _layer_walks(tree, walk, normal, indices)
    known_state = {"possible_material": "solid", "possible_empty": "empty"}.get(state, state)
    used = 0
    layers, transitions = [], []
    refine, unread = set(), set()
    previous = None
    for index, (position, layer, sliced) in enumerate(zip(positions_m, indices, slices)):
        grouped = connected_cell_regions(tree, sliced, state=state, max_contacts=max_contacts - used)
        used += grouped["contact_tests"]
        components = [{"id": i, **c} for i, c in enumerate(grouped["components"])]
        known = set()
        for cell in sliced["cells"]:
            key = cell["depth"], cell["morton"]
            if cell["state"] == known_state and state != "boundary":
                known.add(key)
            elif cell["state"] in _UNCERTAIN and (state != "boundary" or cell["state"] == "unknown"):
                refine.add(key)
        unread.update((r["depth"], r["morton"]) for r in (*sliced["frontier"], *sliced["unread_window_ancestors"]))
        spans = _component_spans(tree, components, normal, known)
        if previous is not None:
            relation = _associate(previous, spans, max_contacts - used)
            used += relation["overlap_tests"]
            transitions.append({"from_layer": index - 1, "to_layer": index, **relation})
        previous = spans
        layers.append({"position_m": position, "finest_layer_index": layer, "components": components,
                       "component_count": len(components),
                       "component_scope": ("partial_window" if sliced["unread_window_ancestors"] else "sampled_cover"),
                       "partition_complete": grouped["partition_complete"],
                       "uncertain_cell_count": grouped["uncertain_cell_count"] + len(sliced["unread_window_ancestors"]),
                       "face_contacts": grouped["contact_tests"]})
    enumerated = (all(r["partition_complete"] for r in layers)
                  and all(r["overlap_enumeration_complete"] for r in transitions))
    uncertain = bool(unread or refine)

    def addresses(keys):
        return [{"depth": d, "morton": m} for d, m in sorted(keys)]

    retry = None
    if not enumerated and max_contacts < MAX_CONTACT_TESTS:
        retry = min(MAX_CONTACT_TESTS, max(1, 2 * max_contacts))
    return {"axis": axis, "state": state, "layers": layers, "transitions": transitions,
            "association_basis": "positive_projected_area_between_sampled_layers",
            "status": "complete" if enumerated and not uncertain else "partial",
            "associations_complete_for_cover": enumerated and all(layer["component_scope"] == "sampled_cover" for layer in layers),
            "contact_tests": used, "max_contacts": max_contacts,
            "stop_reason": ("contact_budget_reached" if not enumerated else
                            "uncertain_cells_on_layers" if uncertain else "sampled_layers_covered"),
            "retry_max_contacts": retry, "contact_budget_exhausted": not enumerated,
            "unread_regions": addresses(unread), "refinement_regions": addresses(refine),
            "recheck_regions": addresses(unread) + addresses(refine)}
