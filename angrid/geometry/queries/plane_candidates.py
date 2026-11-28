"""Conservative source-face cover of a plane in a part-local octree."""

from fractions import Fraction
import math

from ..assets.adaptive import IndexedAsset, octree_parts
from ...core.rotation import IDENTITY, inverse_axes, rotate_vector, valid_axes
from ...core.errors import WorldError
from ...core.validation import finite_number


def plane_face_candidates(asset, part, plane_point_m, plane_normal, *, tolerance_m=1e-9,
                          translation_m=(0, 0, 0), rotation_axes=IDENTITY, record_cut_cells=False):
    """Return sorted face IDs or None when the saved index lacks complete coverage."""
    stats = {"search_method": "direct", "visited_nodes": 0}
    if (part.get("surface_evidence") or {}).get("candidate_coverage") != "conservative":
        return None, stats
    if isinstance(asset, IndexedAsset):
        face_count = part.get("indexed_surface_face_count")
    else:
        face_count = len({f for n in part["octree"]["nodes"] for f in n.get("surface_refs", ())})
    if face_count != part["triangle_count"]:
        return None, stats

    vectors = (plane_point_m, plane_normal, translation_m)
    if any(not isinstance(v, (tuple, list)) or len(v) != 3 or not all(map(finite_number, v))
           for v in vectors):
        raise WorldError("plane coordinates, normal and translation must contain three finite numbers")
    if not any(plane_normal):
        raise WorldError("plane_normal must be non-zero")
    if not valid_axes(rotation_axes):
        raise WorldError("rotation_axes must specify a proper rotation")
    if not finite_number(tolerance_m) or tolerance_m <= 0:
        raise WorldError("tolerance_m must be positive and finite")

    _, tree, read = next(octree_parts(asset, part["part_id"]))
    world_normal = tuple(map(Fraction, plane_normal))
    normal = rotate_vector(inverse_axes(rotation_axes), world_normal)
    norm1 = sum(map(abs, normal))
    width = Fraction(tree["root_size_m"])
    # Form the offset before rounding. A far-away plane anchor or world translation
    # may cancel entirely in an oblique plane's normal direction.
    minimum = sum(n * Fraction(origin) for n, origin in zip(normal, tree["origin_m"]))
    minimum += sum(n * (Fraction(shift) - Fraction(anchor))
                   for n, shift, anchor in zip(world_normal, translation_m, plane_point_m))
    minimum += width * sum(min(n, 0) for n in normal)
    # Tolerance is measured along a unit normal. Its L1 upper bound only enlarges
    # the search slab. Pad for rounded cell bounds, rebasing and the narrow phase.
    source_transform = asset.get("source", {}).get("source_to_asset", [])
    scale = max(tree["root_size_m"], *map(abs, tree["origin_m"]), *map(abs, source_transform[3:12:4]))
    guard = norm1 * (Fraction(tolerance_m) + 32 * Fraction(math.ulp(scale)))
    # Moving from a parent projection minimum to a child minimum only adds
    # contributions from high octants on positive axes and low ones on negative axes.
    octant_steps = [sum(abs(n) for axis, n in enumerate(normal)
                        if bool(octant & (1 << axis)) == (n > 0)) for octant in range(8)]
    child_offsets = [[step * (width / (1 << depth)) for step in octant_steps]
                     for depth in range(tree["max_depth"] + 1)]
    spans = [norm1 * width / (1 << depth) for depth in range(tree["max_depth"] + 1)]

    seen_faces = set()
    cut_cells = {}
    stats["search_method"] = "octree"
    pending = [(0, 0, minimum)]
    while pending:
        depth, morton, low = pending.pop()
        if low > guard or low + spans[depth] < -guard:
            continue
        node = read(depth, morton)
        if node is None:
            raise WorldError(f"missing indexed octree node in {part['part_id']}")
        stats["visited_nodes"] += 1
        if "child_mask" in node:
            for octant in range(8):
                if node["child_mask"] & (1 << octant):
                    pending.append((depth + 1, morton * 8 + octant,
                                    low + child_offsets[depth + 1][octant]))
        elif node.get("state") == "boundary":
            seen_faces.update(node["surface_refs"])
            if record_cut_cells and node["surface_refs"]:
                # LIFO visits descending Morton addresses within each level.
                runs = cut_cells.setdefault(depth, [])
                if runs and morton + 1 == runs[-1][0]:
                    runs[-1][0] = morton
                else:
                    runs.append([morton, morton])
    if record_cut_cells:
        stats["candidate_cell_ranges"] = [
            {"depth": d, "inclusive_morton_ranges": list(reversed(cut_cells[d]))} for d in sorted(cut_cells)]
    return sorted(seen_faces), stats
