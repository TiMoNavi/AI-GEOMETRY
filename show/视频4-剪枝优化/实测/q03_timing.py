"""Replay the 26 archived Q03 sphere slices and write timings beside this script."""

import gc
import hashlib
import json
import platform
import sys
from contextlib import closing
from pathlib import Path
from statistics import median
from time import perf_counter_ns

import numpy as np
import trimesh

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from angrid.application.session import Session
from angrid.core.world import read_json
from experiments.geometry_tool_bakeoff.sections import invoke

SOURCE = Path("competition/AI-Geometry-Models/GLTF/AI_Geometry_Input.glb")
ARCHIVE = Path("experiments/geometry_tool_bakeoff/sections-results.json")


def archived_planes(case):
    low, high = case["positions_or_bracket_m"]
    heights = [low, high]
    for area in case["areas_m2"][2:]:
        height = (high + low) / 2
        heights.append(height)
        if area < 1.0:
            low = height
        else:
            high = height
    if len(heights) != 26 or heights[-1] != case["offset_from_bottom_m"]:
        raise ValueError("Q03 archived bisection path changed")
    return heights


def run():
    source = ROOT / SOURCE
    archive = json.loads((ROOT / ARCHIVE).read_text(encoding="utf-8"))
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    if digest != archive["source_sha256"]:
        raise ValueError("The source mesh differs from the archived run")
    case = archive["cases"]["q3_sphere_area_1"]
    heights = archived_planes(case)
    expected = np.array(case["areas_m2"])

    scene = trimesh.load_scene(source, process=False)
    transform, geometry_id = scene.graph["A001"]
    mesh = scene.geometry[geometry_id].copy()
    mesh.apply_transform(transform)
    x, _, z = mesh.bounds.mean(axis=0)
    bottom = mesh.bounds[0, 1]

    def baseline_sections():
        areas = []
        for height in heights:
            section = mesh.section(plane_origin=[x, bottom + height, z], plane_normal=[0, 1, 0])
            areas.append(section.to_2D()[0].area if section is not None else 0.0)
        return areas

    trials = []
    with closing(Session(read_json(ROOT / "examples/m1/empty.json"))) as session:
        asset = invoke(session, "import_model", source_path="GLTF/AI_Geometry_Input.glb",
                       part_ids=["A001"], voxel_size_m=0.25)
        if asset["source"]["sha256"] != digest:
            raise ValueError("AnGrid loaded a different model")
        invoke(session, "instantiate_geometry_asset", base_version=0, entity_id="sphere",
               asset_ref=asset["asset_ref"], translation_m=[0, 0, 0])

        def angrid_sections():
            measure, _ = session._section_evaluator(
                "sphere", "A001", [0, 0, 1], "world", 1e-9, 100_000, "main", 1,
                "source_mesh", repeated_planes=True)
            return [measure([0, 0, h])["section_area_m2"] for h in heights]

        methods = {"baseline_trimesh": baseline_sections, "angrid": angrid_sections}
        for i in range(6):
            order = list(methods) if i % 2 == 0 else list(reversed(methods))
            for name in order:
                session._store._cached_node.cache_clear()
                gc.collect()
                start = perf_counter_ns()
                values = methods[name]()
                elapsed_ms = (perf_counter_ns() - start) / 1_000_000
                np.testing.assert_allclose(values, expected, rtol=0, atol=1e-7)
                trials.append({"round": i, "method": name, "elapsed_ms": elapsed_ms,
                               "max_area_error_m2": float(np.max(np.abs(values - expected)))})

    return {
        "source": SOURCE.as_posix(), "sha256": digest, "part": "A001",
        "planes_archive": ARCHIVE.as_posix(), "heights_from_sphere_bottom_m": heights,
        "reference_areas_m2": expected.tolist(),
        "baseline_procedure": "The external Python routine used in the SolidWorks Q03 run calls "
                              "trimesh.section, projects the section to 2D and returns its area. "
                              "The original script evaluated 50 bisection steps and 3 check planes. "
                              "This replay gives it the same 26 preselected planes as AnGrid.",
        "angrid_procedure": "A new production section evaluator per batch reads the source mesh, "
                            "prepares repeated-plane filtering, forms contours with source-face IDs "
                            "and section status, and returns each section area.",
        "time_scope": "Elapsed wall time per batch in one Python process with both models already "
                      "imported. The baseline reuses its in-memory mesh. The AnGrid session reuses "
                      "its store. Excludes import, initial indexing, MCP, native SolidWorks, AI "
                      "turns, garbage collection, reference checks and report writing.",
        "order": "Excluded warmup (round 0), then five alternately ordered pairs. Clear the "
                 "AnGrid node cache before each arm. The OS cache and trimesh caches may be warm.",
        "environment": {"python": platform.python_version(), "platform": platform.platform(),
                        "processor": platform.processor(), "numpy": np.__version__,
                        "trimesh": trimesh.__version__},
        "trials": trials,
        "median_ms": {name: median(row["elapsed_ms"] for row in trials
                                   if row["round"] and row["method"] == name) for name in methods},
    }


if __name__ == "__main__":
    report = run()
    Path(__file__).with_suffix(".json").write_text(
        json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(json.dumps(report["median_ms"]))
