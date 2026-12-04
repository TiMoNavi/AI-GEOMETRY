"""Face-connected components of inner and outer covers of a Morton selection."""

from collections import defaultdict

from ...core.errors import WorldError
from ..assets.voxel_assets import _decode_morton
from .cell_selection import normalize_regions


MAX_CONTACT_TESTS = 1_000_000
_UNCERTAIN = {"boundary", "unknown", "mixed"}
_COVERS = {
    "solid": {"solid"},
    "empty": {"empty"},
    "boundary": {"boundary"},
    "possible_material": {"solid", *_UNCERTAIN},
    "possible_empty": {"empty", *_UNCERTAIN},
}


def _visit_face_neighbors(addresses, max_depth, max_contacts, on_contact):
    """Find pairs with positive face area using aligned dyadic face squares.

    Process coarse faces first. Each finer square either misses the opposite
    face or is contained in a single previously indexed square. Index lookups
    are bounded by the number of input cubes times the tree depth, independently
    of the number of cells on a shared plane.
    """
    # Each plane side has tables only for depths with previously seen faces.
    planes = {}
    contacts = probes = 0
    for index, (depth, morton) in enumerate(addresses):
        coord = _decode_morton(morton, depth)
        shift = max_depth - depth
        for axis in range(3):
            u, v = coord[(axis + 1) % 3], coord[(axis + 2) % 3]
            for side in (0, 1):
                offset = (coord[axis] + side) << shift
                if offset == 0 or offset == 1 << max_depth:
                    continue
                key = (axis, offset)
                sides = planes.get(key)
                if sides is None:
                    sides = planes[key] = ({}, {})
                # Coarse-first input makes reverse insertion order deepest first.
                for ancestor_depth, faces in reversed(sides[1 - side].items()):
                    probes += 1
                    delta = depth - ancestor_depth
                    neighbor = faces.get((u >> delta, v >> delta))
                    if neighbor is not None:
                        if contacts == max_contacts:
                            return False, contacts, probes
                        on_contact(index, neighbor)
                        contacts += 1
                        break
                levels = sides[side]
                faces = levels.get(depth)
                if faces is None:
                    faces = levels[depth] = {}
                faces[u, v] = index
    return True, contacts, probes


def _face_neighbors(addresses, max_depth, max_contacts):
    parent = list(range(len(addresses)))
    sizes = [1] * len(parent)
    def root(index):
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def join(first, second):
        first, second = root(first), root(second)
        if first != second:
            if sizes[first] < sizes[second]:
                first, second = second, first
            parent[second] = first
            sizes[first] += sizes[second]

    complete, contacts, probes = _visit_face_neighbors(addresses, max_depth, max_contacts, join)
    groups = defaultdict(list)
    for index, (depth, morton) in enumerate(addresses):
        groups[root(index)].append({"depth": depth, "morton": morton})
    return list(groups.values()), complete, contacts, probes


def connected_cell_regions(tree, walk, *, state="solid", max_contacts=100_000):
    """Partition the requested inner/outer cover within the walk's selected domain.

    A component of a possible cover is only a candidate region. Unknown material
    or a gap in observed evidence can split it; conversely separate components of
    an inner cover can be bridged by material in an unobserved cube. Counts refer
    to the reported cover, never to semantic objects.
    """
    if not isinstance(state, str) or state not in _COVERS:
        raise WorldError(f"state must be one of {', '.join(_COVERS)}")
    if type(max_contacts) is not int or not 0 <= max_contacts <= MAX_CONTACT_TESTS:
        raise WorldError(f"max_contacts must be between 0 and {MAX_CONTACT_TESTS}")
    eligible = _COVERS[state]
    addresses = [(c["depth"], c["morton"]) for c in walk["cells"] if c["state"] in eligible]
    uncertain_cells = sum(c["state"] in _UNCERTAIN for c in walk["cells"])
    frontier = walk["frontier"]
    if "unknown" in eligible:
        addresses.extend((c["depth"], c["morton"]) for c in frontier)

    max_depth = tree["max_depth"]
    groups, partition_complete, contacts, probes = _face_neighbors(
        sorted(addresses), max_depth, max_contacts)
    uncertain = uncertain_cells + len(frontier)
    walk_complete = walk["complete"] and not frontier
    complete = partition_complete and walk_complete and uncertain == 0
    if not partition_complete:
        reason = "contact_budget_reached"
    elif not walk_complete:
        reason = "node_budget_reached"
    elif uncertain:
        reason = "occupancy_uncertain"
    else:
        reason = "selection_covered"
    components = [{"regions": normalize_regions(group, max_depth), "cell_count": len(group)}
                  for group in groups]
    cover = "observed_boundary_cells" if state == "boundary" else "outer" if "unknown" in eligible else "inner"
    return {"state": state, "cover": cover,
            "adjacency": "face", "components": components, "component_count": len(groups),
            "selected_cell_count": len(addresses), "uncertain_cell_count": uncertain,
            "frontier_cell_count": len(frontier), "contact_tests": contacts,
            "face_index_probes": probes, "max_contacts": max_contacts,
            "partition_complete": partition_complete, "walk_complete": walk_complete,
            "complete": complete, "stop_reason": reason}
