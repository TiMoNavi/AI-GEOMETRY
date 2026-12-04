"""Compare production clearance after a pose change and two native geometry edits."""

from contextlib import closing, nullcontext
from functools import partial
import json
from math import hypot, isclose
from pathlib import Path
from statistics import median
import sys
from time import perf_counter
from unittest.mock import patch

import numpy as np
from trimesh.triangles import closest_point

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "bvh"))
from production_trial import Session, TOOL, invoke
from angrid.application.documents import EMPTY_WORLD
from angrid.core.world import geometry_world, read_json
from angrid.geometry.assets.surface_bvh import SurfaceBVH
from angrid.geometry.spatial.oriented_box import BoxFrame


def replay(strategy):
    force_median = patch("angrid.geometry.assets.surface_bvh.SurfaceBVH",
                         partial(SurfaceBVH, split_strategy="median"))
    with (force_median if strategy == "median" else nullcontext()), closing(Session(read_json(EMPTY_WORLD))) as s:
        for name, dims, loc in (("body", [1., 1., .25], [0, 0, 0]),
                                ("probe", [.125] * 3, [.4375, .4375, .3125])):
            ref = invoke(s, "geometry-create-plate", dict(width_m=dims[0], depth_m=dims[1],
                         thickness_m=dims[2], voxel_size_m=.125))["asset_ref"]
            invoke(s, "instantiate_geometry_asset", dict(base_version=s.world["version"],
                   entity_id=name, asset_ref=ref, translation_m=loc))
        args = dict(metric="indexed_surface", moving=dict(entity_id="body", part_id="plate"),
                    fixed=dict(entity_id="probe", part_id="plate"))
        rows = []

        def query(stage, gap, builds, **options):
            start = perf_counter()
            result = invoke(s, TOOL, {**args, **options})
            elapsed = (perf_counter() - start) * 1000
            evidence = result["evidence"]
            reads = result["geometry_reads"]
            assert reads["surface_bvh_builds"] == builds and not reads["source_blob_reads"]
            lo, hi = result["distance_interval_m"]
            if "threshold_m" in options:
                assert result["meets_threshold"] is False and hi < options["threshold_m"]
                assert result.get("prior_face_pair_retested")
            else:
                assert result["distance_exact"] and isclose(hi, gap, abs_tol=1e-12)
            assert lo <= gap + 1e-12 and hi >= gap - 1e-12
            points = np.array(evidence["points_m"])
            assert isclose(np.linalg.norm(points[0] - points[1]), hi, abs_tol=1e-12)
            world = geometry_world(s._store.snapshot(result["branch"], result["step"])[0])
            body_face = None
            for side, entity_id, xyz in zip("ab", ("body", "probe"), points):
                entity = next(e for e in world["entities"] if e["id"] == entity_id)
                face = s._store.indexed_surface_faces(entity["geometry_ref"], "plate", [evidence["face_" + side]])[0]
                vertices = np.array([BoxFrame(entity).point(v) for v in face], dtype=float)
                np.testing.assert_allclose(closest_point(vertices[None], xyz[None])[0], xyz, rtol=0, atol=1e-12)
                if side == "a":
                    body_face = face
            rows.append(dict(stage=stage, ms=elapsed, expected_m=gap, interval_m=[lo, hi],
                             build_count=builds, node_pairs=result["visited_pairs"],
                             triangle_pairs=result["triangle_pairs_tested"], face_a=evidence["face_a"],
                             face_b=evidence["face_b"], witness_m=evidence["points_m"], step=result["step"],
                             asset_ref=result["moving"]["asset_ref"], reused_hint=bool(result.get("prior_face_pair_retested"))))
            return body_face

        gap = .0625
        face = query("original_first", gap, 2)
        assert np.all(face[:, 2] == .25)
        query("original_warm", gap, 0)
        invoke(s, "geometry-rotate", dict(base_version=s.world["version"], ids=["body"],
               pivot_m=[.5, .5, .125], axis="y", angle_deg=180))
        query("rotate_test_old_hint", gap, 0, threshold_m=.125)
        face = query("rotate_exact", gap, 0)
        assert np.all(face[:, 2] == 0)
        history = []
        for width in (.5, .75):
            invoke(s, "geometry-edit-plate-hole", dict(base_version=s.world["version"], entity_id="body",
                   width_m=width))
            distance = hypot((width - .125) / 2, gap)
            query(f"hole_{width}_first", distance, 1)
            history.append((rows[-1]["step"], rows[-1]["asset_ref"], distance))
            query(f"hole_{width}_warm", distance, 0)
        assert len({rows[0]["asset_ref"], *(ref for _, ref, _ in history)}) == 3
        for idx, (step, ref, distance) in enumerate([(rows[0]["step"], rows[0]["asset_ref"], gap), history[0]]):
            query(f"historical_{idx}", distance, 0, branch="main", step=step)
            assert rows[-1]["asset_ref"] == ref
        return rows


if __name__ == "__main__":
    samples = {"median": [], "auto": []}
    for repetition in range(3):
        for arm in samples if repetition % 2 == 0 else reversed(samples):
            samples[arm].append(replay(arm))
    medians = {arm: {row["stage"]: median(run[i]["ms"] for run in runs)
                     for i, row in enumerate(runs[0])} for arm, runs in samples.items()}
    result = {"independent_sessions_per_arm": 3, "median_ms": medians, "samples": samples}
    (HERE / "motion_edits_results.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf8")
    print(json.dumps(medians, indent=2))
