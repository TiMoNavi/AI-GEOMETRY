"""Volume evidence shared by import reports and queries on stored part headers."""

import heapq


MAX_VOLUME_PAGE_NODES = 65_536


def keep_uncertain_leaf(examples, units, depth, morton, state):
    item = (units, -depth, -morton, state)
    if len(examples) < 8:
        heapq.heappush(examples, item)
    elif item > examples[0]:
        heapq.heapreplace(examples, item)


def root_volume_summary(tree):
    """Summarize all logical leaves, including implicit siblings with unknown occupancy."""
    max_depth = tree["max_depth"]
    implicit_unknown = tree["default_leaf_state"] == "unknown"
    solid = uncertain = count = 0
    examples = []
    for node in tree["nodes"]:
        depth = node["depth"]
        units = 1 << (3 * (max_depth - depth))
        state = node.get("state")
        if state == "solid":
            solid += units
        elif state in ("boundary", "unknown"):
            uncertain += units
            count += 1
            keep_uncertain_leaf(examples, units, depth, node["morton"], state)
        elif implicit_unknown and "child_mask" in node:
            missing = 255 ^ node["child_mask"]
            child_units = units // 8
            count += missing.bit_count()
            uncertain += missing.bit_count() * child_units
            while missing:
                bit = missing & -missing
                child = node["morton"] * 8 + bit.bit_length() - 1
                keep_uncertain_leaf(examples, child_units, depth + 1, child, "unknown")
                missing ^= bit
    return {"node_count": len(tree["nodes"]), "solid_units": solid, "uncertain_units": uncertain,
            "uncertain_leaf_count": count,
            "largest_leaves": [[-d, -m, state] for _, d, m, state in sorted(examples, reverse=True)]}


def material_cell_counts(tree):
    """Count finest-level cell volumes from the logical leaves, including locally refined trees."""
    if tree["default_leaf_state"] != "empty":
        return None
    counts = {"solid": 0, "boundary": 0}
    for node in tree["nodes"]:
        state = node.get("state")
        if state == "unknown":
            return None
        if state in counts:
            counts[state] += 1 << (3 * (tree["max_depth"] - node["depth"]))
    return counts


def part_volume_status(part):
    """A watertight index alone cannot certify the material inside its shells."""
    if part.get("closed_mesh") is False:
        return "unknown_if_open_mesh"
    if (part.get("closed_mesh") is True and part.get("occupancy_semantics") == "solid_volume"
            and part.get("solid_topology", {}).get("volume_classifiable") is True):
        return "solid_for_closed_meshes"
    return "unknown_volume"


def source_volume_status(statuses):
    statuses = set(statuses)
    if "unknown_volume" in statuses:
        return "unknown_volume"
    if "unknown_if_open_mesh" in statuses:
        return "unknown_if_open_mesh"
    return "solid_for_closed_meshes" if statuses else "exact_v1_cube"


def volume_counts(parts):
    solid = sum(part_volume_status(part) == "solid_for_closed_meshes" for part in parts)
    surface_only = sum(part.get("occupancy_semantics") in ("unknown_volume", "observed_surface")
                       for part in parts)
    counts = {"solid_part_count": solid, "surface_only_part_count": surface_only}
    if solid + surface_only < len(parts):
        # Older importers filled watertight meshes before shell certification existed.
        counts["unverified_part_count"] = len(parts) - solid - surface_only
    return counts


def effective_import_report(manifest):
    """Derive a current report without changing the hashed, archived manifest."""
    return {**manifest["import_report"], **volume_counts(manifest["parts"])}


def legacy_report_corrections(assets):
    corrections = {}
    for reference, manifest in assets.items():
        if manifest.get("kind") == "voxel_octree" and "import_report" in manifest:
            report = effective_import_report(manifest)
            if report != manifest["import_report"]:
                corrections[reference] = report
    return corrections
