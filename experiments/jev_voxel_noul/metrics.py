"""Private geometry scores for the frozen three-level searches."""

import numpy as np

from experiments.jev_recursive.recursive import score_node, score_nodes


def platform_surface_types(index, pockets):
    """Split the reference pocket triangles by height in the upright object frame."""
    faces = {"wall": set(), "floor": set()}
    for face_ids in pockets.values():
        ids = np.array(sorted(face_ids))
        z = index.triangles[ids, :, 2]
        on_floor = np.all(np.isclose(z, z.min(), atol=1e-7, rtol=0), axis=1)
        if not on_floor.any() or on_floor.all():
            raise ValueError("Pocket surface labels need floor and wall triangles")
        faces["floor"].update(int(i) for i in ids[on_floor])
        faces["wall"].update(int(i) for i in ids[~on_floor])
    return faces


def _score_union(index, addresses, groups, centers=None):
    if addresses:
        return score_nodes(index, addresses, groups, centers)
    # An exhausted search has no final cells. Retain the true per-feature denominators.
    totals = score_node(index, (0, 0), groups)["per_feature"]
    return {
        "target_area_fraction": 0.0, "features_touched": 0, "features_complete": 0,
        "centers_inside": 0 if centers is not None else None,
        "per_feature": {name: {"covered_area_m2": 0.0, "target_area_m2": row["target_area_m2"],
                               "area_fraction": 0.0, "center_inside": False}
                        for name, row in totals.items()},
    }


def evaluate(index, sample, levels, *, role="platform", receipts=None):
    """Score final cells and total logical search work after the choices are frozen.

    An emitted cell is a false positive when clipping the tagged source faces to
    that cell yields zero positive surface area. A center is a separate measure.
    Receipt seconds include the recorded request even when a replay reused it.
    """
    final = levels[-1] if levels and levels[-1]["depth"] == 3 else {"cells": []}
    addresses = [cell["address"] for cell in final["cells"]]
    groups = sample.features[role]
    centers = sample.centers[role]
    union = _score_union(index, addresses, groups, centers)
    cells = []
    for address in addresses:
        row = score_node(index, tuple(address), groups, centers)
        area = sum(feature["covered_area_m2"] for feature in row["per_feature"].values())
        cells.append({
            "address": list(address), "target_area_m2": area,
            "centers_inside": row["centers_inside"], "false_positive": area == 0.0,
            "per_feature_area_m2": {key: part["covered_area_m2"] for key, part in row["per_feature"].items()},
        })
    false_positive = [cell["address"] for cell in cells if cell["false_positive"]]

    calls = [key for level in levels for key in level["calls"]]
    model_seconds = None if calls else 0.0
    if receipts is not None:
        used = [receipts[key].get("receipt", receipts[key]) for key in calls]
        model_seconds = sum(receipt["seconds"] for receipt in used)
    result = {
        "final_cell_count": len(addresses), "final_cells": cells,
        "false_positive_addresses": false_positive, "false_positive_count": len(false_positive),
        "centers_inside": union["centers_inside"], "target_area_fraction": union["target_area_fraction"],
        "features_complete": union["features_complete"], "features_touched": union["features_touched"],
        "per_feature": union["per_feature"],
        "node_visits": sum(level["node_visits"] for level in levels),
        "node_reads": sum(level["node_reads"] for level in levels),
        "observation_seconds": sum(level["observation_seconds"] for level in levels),
        "model_request_count": len(calls), "model_seconds": model_seconds,
    }
    if role == "platform":
        surfaces = platform_surface_types(index, groups)
        result["per_surface_type"] = _score_union(index, addresses, surfaces)["per_feature"]
    return result
