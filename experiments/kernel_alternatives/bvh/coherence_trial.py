"""Re-evaluate an earlier face pair after rigid edits through the public clearance tool."""

from contextlib import ExitStack, closing
import json
from pathlib import Path
from shutil import copyfile
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

from production_trial import GAP, HERE, TOOL, Session, check, fixture, invoke, plane_gap


def run():
    modes = ("fresh_search", "prior_faces")
    with TemporaryDirectory() as tmp, ExitStack() as stack:
        folder = Path(tmp)
        scene = folder / "scene.angrid"
        meshes = fixture(scene)
        sessions = {}
        for mode in modes:
            db = folder / (mode + ".angrid")
            copyfile(scene, db)
            sessions[mode] = stack.enter_context(closing(Session.from_record(None, db_path=db)))
        cube = meshes["A-cube"]
        near = meshes["near-sphere"]
        # Move the sphere around to the opposite cube face, retaining an analytic axial gap.
        alternate = float(cube[:, :, 0].min() - GAP - near[:, :, 0].max())
        args = dict(moving={"entity_id": "A-cube", "part_id": "A002"},
                    fixed={"entity_id": "near-sphere", "part_id": "A001"}, metric="indexed_surface",
                    max_pairs=65536, max_nodes=65536)
        offsets = (("initial", 0, 2 * GAP), ("small_motion", GAP / 4, 2 * GAP),
                   ("opposite_face", alternate, 2 * GAP), ("inclusive_threshold", 0, GAP),
                   ("distant", 64., 1.))
        rows = []
        previous = 0
        for label, offset, threshold in offsets:
            current = near + [offset, 0, 0]
            truth = plane_gap(cube, current)
            samples = {mode: [] for mode in modes}
            # Three independent motions from the preceding pose. Reset the seed by a real query
            # at that pose before each timed call. Both arms keep their part-local BVHs warm.
            for repeat in range(3):
                for mode in modes if repeat % 2 == 0 else reversed(modes):
                    session = sessions[mode]
                    delta = offset - previous
                    if label != "initial":
                        invoke(session, TOOL, {**args, "threshold_m": 2 * GAP})
                        invoke(session, "translate", dict(base_version=session.world["version"],
                               ids=["near-sphere"], delta=[delta, 0, 0], unit="m"))
                    if mode == "fresh_search":
                        session._clearance_face_pairs.clear()
                    start = perf_counter()
                    result = invoke(session, TOOL, {**args, "threshold_m": threshold})
                    elapsed = (perf_counter() - start) * 1000
                    check(result, truth, threshold, cube, current)
                    samples[mode].append({"ms": elapsed, "seed_tried": result.get("prior_face_pair_retested", False),
                                          "verdict": result["meets_threshold"], "interval": result["distance_interval_m"],
                                          "witness": result["evidence"], "visited_pairs": result["visited_pairs"],
                                          "tested_triangles": result["triangle_pairs_tested"]})
                    if label != "initial" and repeat < 2:
                        invoke(session, "translate", dict(base_version=session.world["version"],
                               ids=["near-sphere"], delta=[-delta, 0, 0], unit="m"))
            previous = offset
            rows.append({"case": label, "known_m": truth, "threshold_m": threshold, "samples": samples,
                         "median_ms": {k: median(item["ms"] for item in v) for k, v in samples.items()}})
        return rows


if __name__ == "__main__":
    (HERE / "coherence_results.json").write_text(json.dumps(run(), indent=2) + "\n", encoding="utf-8")
