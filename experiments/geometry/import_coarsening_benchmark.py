"""Measure one import and one indexed section per part against a specified AnGrid checkout."""

import argparse
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sys
from time import perf_counter


PROJECT = Path(__file__).resolve().parents[2]
SOURCE = "GLTF/AI_Geometry_Input.glb"
SECTIONS = {"C002": [1, 0, 0], "C003": [0, 1, 0], "C004": [1, 0, 0], "A001": [0, 0, 1]}


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def observe(session, part_id, normal):
    def invoke(name, **args):
        receipt = session.invoke(name, args, expected_revision=session.revision)
        if receipt["status"] != "ok":
            raise RuntimeError(receipt)
        return receipt["result"]

    start = perf_counter()
    imported = invoke("import_model", source_path=SOURCE, part_ids=[part_id], voxel_size_m=.05)
    import_s = perf_counter() - start
    ref = imported["asset_ref"]
    invoke("instantiate_geometry_asset", asset_ref=ref, entity_id="target", translation_m=[0., 0., 0.],
           base_version=session.world["version"])
    box = imported["parts"][0]["bounds_m"]
    point = [(a + b) / 2 for a, b in zip(box["min"], box["max"])]
    if part_id == "A001":
        point[2] = box["min"][2] + .5
    start = perf_counter()
    section = invoke("geometry-measure-section", entity_id="target", part_id=part_id,
                     coordinate_space="asset_local", plane_point_m=point, plane_normal=normal,
                     surface_policy="indexed_only")
    section_s = perf_counter() - start
    if not section["complete_for_section"]:
        raise ValueError(f"Incomplete section for {part_id}")
    store = session._store
    tree = store.get_asset(ref)["parts"][0]["octree"]
    db = store.db
    uses_blocks = db.execute("SELECT 1 FROM sqlite_master WHERE name='octree_planar_blocks'").fetchone()
    geometry = {k: section[k] for k in ("plane_point_m", "plane_normal", "intersected_face_ids", "segments",
                                       "contours", "touch_points_m", "coplanar_face_ids", "section_area_m2",
                                       "area_status", "stop_reason")}
    return {
        "import_s": import_s, "section_s": section_s,
        "logical_nodes": len(tree["nodes"]), "logical_node_sha256": digest(tree["nodes"]),
        "interior_finest_cells": tree["solid_cells"], "boundary_finest_cells": tree["boundary_cells"],
        "stored_node_rows": db.execute("SELECT count(*) FROM octree_nodes").fetchone()[0],
        "stored_planar_blocks": db.execute("SELECT count(*) FROM octree_planar_blocks").fetchone()[0] if uses_blocks else 0,
        "manifest_bytes": db.execute("SELECT length(cast(manifest AS blob)) FROM assets WHERE id=?", (ref,)).fetchone()[0],
        "source_faces": imported["parts"][0]["triangle_count"],
        "import_counters": {k: v for k, v in imported["geometry_reads"].items() if k.startswith("import_")},
        "section": {
            "method": section["search_method"], "plane_point_m": point, "plane_normal": normal,
            "area_m2": geometry["section_area_m2"], "geometry_sha256": digest(geometry),
            "visited_nodes": section["visited_nodes"], "indexed_faces_read": section["geometry_reads"]["indexed_surface_face_reads"],
            "radial_pruned_nodes": section.get("radial_pruned_nodes", 0),
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--implementation-root", type=Path, default=PROJECT)
    args = parser.parse_args()
    sys.path.insert(0, str(args.implementation_root.resolve()))
    from angrid.application.session import Session
    from angrid.geometry.assets.source_mesh import prepare_importer_runtime
    from angrid.importers import gltf

    gltf.MODEL_ROOT = PROJECT / "competition" / "AI-Geometry-Models"
    prepare_importer_runtime()
    world = json.loads((PROJECT / "examples/m1/empty.json").read_text(encoding="utf-8"))
    results = {}
    for part_id, normal in SECTIONS.items():
        with closing(Session(world)) as session:
            results[part_id] = observe(session, part_id, normal)
    print(json.dumps(results, sort_keys=True))


if __name__ == "__main__":
    main()
