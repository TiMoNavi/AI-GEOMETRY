"""Volume evidence shared by import reports and queries on stored part headers."""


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
