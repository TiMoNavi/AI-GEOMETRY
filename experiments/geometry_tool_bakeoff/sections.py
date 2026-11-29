"""Compare indexed sections with a transient part-wide axis-range filter on real tasks."""

import argparse
from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
from time import perf_counter

import numpy as np

from angrid.application.session import Session
from angrid.core.geometry_reads import current_geometry_reads, geometry_read_scope
from angrid.core.rotation import IDENTITY, is_lattice_rotation
from angrid.core.world import read_json
from angrid.geometry.assets.volume import part_volume_status
from angrid.geometry.queries.geometry_sections import measure_triangle_mesh_section
from angrid.geometry.queries.section_search import find_section


ROOT = Path(__file__).resolve().parents[2]
PARTS = ["A001", "C003", "C040"]
TOLERANCE = 1e-9
EVIDENCE = ("plane_point_m", "plane_normal", "coordinate_space", "tolerance_m", "closed_mesh",
            "intersected_face_ids", "segments", "contours", "touch_points_m", "coplanar_face_ids",
            "section_area_m2", "area_status", "complete_for_section", "stop_reason")


def prepare_axis_sections(session, entity_id, part_id, normal, *, branch, step):
    """Prepare exact sections for one immutable asset in a signed-axis-permutation pose."""
    if list(normal) not in ([1, 0, 0], [0, 1, 0], [0, 0, 1]):
        raise ValueError("This prototype supports positive world-axis normals")
    axis = list(normal).index(1)
    _, entity, _ = session._measurement_target(entity_id, branch, step)
    rotation = entity.get("rotation_axes", IDENTITY)
    if not is_lattice_rotation(rotation):
        raise ValueError("This prototype supports signed-axis-permutation rotations")
    asset = session._store.indexed_asset(entity["geometry_ref"], session._lock,
                                          part_ids=[part_id], include_surface=True)
    part, = asset["parts"]
    triangles = asset.read_surface_faces(part_id)
    local_axis = abs(rotation[axis]) - 1
    sign = int(np.sign(rotation[axis]))
    translation = entity["translation_m"]
    heights = triangles[:, :, local_axis] * sign + translation[axis]
    minimum, maximum = heights.min(axis=1), heights.max(axis=1)
    # The kernel rebases and adds the translation separately. Enlarge the slab at
    # the absolute coordinate scale so this change of operation order is conservative.
    scale = max(1.0, np.max(np.abs(triangles[:, :, local_axis])),
                abs(translation[axis]), abs(part["octree"]["origin_m"][local_axis]))
    classifiable = part_volume_status(part) == "solid_for_closed_meshes"

    def measure(point):
        plane = point[axis]
        guard = TOLERANCE + 32 * np.spacing(max(scale, abs(plane)))
        selected = np.flatnonzero((minimum <= plane + guard) & (maximum >= plane - guard))
        return measure_triangle_mesh_section(
            triangles[selected].tolist(), selected.tolist(), point, normal,
            source_complete=len(selected) == len(triangles), section_candidates_complete=True,
            closed_mesh=part["closed_mesh"], volume_classifiable=classifiable,
            coordinate_space="world", tolerance_m=TOLERANCE, translation_m=translation,
            rotation_axes=rotation, mesh_origin=part["octree"]["origin_m"])
    return measure


@dataclass
class Case:
    name: str
    entity: str
    part: str
    normal: list
    positions: list
    find_target: bool = False


def invoke(session, tool, **arguments):
    reply = session.invoke(tool, arguments, expected_revision=session.revision)
    if reply["status"] != "ok":
        raise RuntimeError(reply.get("error", reply["status"]))
    return reply["result"]


def evidence(section):
    return {key: section[key] for key in EVIDENCE}


def measure_case(session, case, method):
    with geometry_read_scope():
        start = perf_counter()
        if method == "current":
            measure, _ = session._section_evaluator(case.entity, case.part, case.normal, "world",
                                                    TOLERANCE, 100_000, "main", 1, "indexed_only")
        else:
            measure = prepare_axis_sections(session, case.entity, case.part, case.normal, branch="main", step=1)
        prepared = perf_counter()
        sections = []

        def sample(point):
            result = measure(point)
            sections.append(result)
            return result

        axis = case.normal.index(1)
        if case.find_target:
            point = [0, 0, 0]
            point[axis] = case.positions[0]
            solution = find_section(sample, point, case.normal, [0, case.positions[1] - case.positions[0]],
                                    1., 1e-7, 32)
            if solution["search_status"] != "found":
                raise ValueError(f"Unresolved Q3 target: {solution['stop_reason']}")
            offset = solution["offset_m"]
        else:
            offset = None
            for height in case.positions:
                point = [0, 0, 0]
                point[axis] = height
                sample(point)
        elapsed = perf_counter() - start
        reads = current_geometry_reads.get()
        work = {"indexed_node_lookups": reads.indexed_node_lookups, "db_node_reads": reads.indexed_node_db_reads,
                "indexed_face_reads": reads.indexed_surface_face_reads, "source_blob_reads": reads.source_blob_reads,
                "vectorized_interval_tests": reads.indexed_surface_face_reads * len(sections) if method == "axis_filter" else 0,
                "triangles_tested": sum(section["triangles_tested"] for section in sections)}
    return sections, offset, work, {"total_ms": elapsed * 1000, "prepare_ms": (prepared - start) * 1000}


def bench_case(session, case, repeats, *, start_with_filter=False):
    timings = {"current": [], "axis_filter": []}
    reference = None
    result = {"entity": case.entity, "part": case.part, "world_axis": "xyz"[case.normal.index(1)],
              "positions_or_bracket_m": case.positions}
    first_order = ("axis_filter", "current") if start_with_filter else ("current", "axis_filter")
    for repeat in range(repeats):
        order = first_order if repeat % 2 == 0 else reversed(first_order)
        for method in order:
            # Each timing starts with an empty application node cache. SQLite/OS may stay warm.
            session._store._cached_node.cache_clear()
            sections, offset, work, timing = measure_case(session, case, method)
            timings[method].append(timing)
            digest = sha256(json.dumps([evidence(s) for s in sections], allow_nan=False,
                                       separators=(",", ":"), sort_keys=True).encode()).hexdigest()
            if reference is None:
                # Check this evaluator also matches the public operation's actual evidence.
                first = sections[0]
                public = invoke(session, "geometry-measure-section", entity_id=case.entity, part_id=case.part,
                                plane_point_m=first["plane_point_m"], plane_normal=case.normal,
                                coordinate_space="world", surface_policy="indexed_only", branch="main", step=1)
                if evidence(public) != evidence(first):
                    raise AssertionError(f"Public section mismatch in {case.name}")
                reference = (digest, offset)
                result.update(evidence_sha256=digest, plane_count=len(sections), offset_from_bottom_m=offset,
                              areas_m2=[s["section_area_m2"] for s in sections],
                              contours_per_plane=[len(s["contours"]) for s in sections],
                              status_per_plane=[s["stop_reason"] for s in sections])
            if reference != (digest, offset):
                raise AssertionError(f"Section geometry, statuses or source-face witnesses changed in {case.name}")
            if method in result and result[method] != work:
                raise AssertionError(f"Work counters changed under repetition in {case.name}")
            result[method] = work
    for method, samples in timings.items():
        result[method].update(samples_ms=samples,
                              median_total_ms=median(s["total_ms"] for s in samples),
                              median_prepare_ms=median(s["prepare_ms"] for s in samples))
    return result


def public_q3_search(session, case, reference, repeats):
    """Current full-mode contest entry point, including dispatch and result persistence."""
    durations = []
    for _ in range(repeats):
        session._store._cached_node.cache_clear()
        start = perf_counter()
        row = invoke(session, "geometry-find-section", entity_id=case.entity, part_id=case.part,
                     plane_normal=case.normal, plane_point_m=[0, 0, case.positions[0]],
                     offset_range_m=[0, case.positions[1] - case.positions[0]], target_area_m2=1.,
                     area_tolerance_m2=1e-7, branch="main", step=1)
        durations.append((perf_counter() - start) * 1000)
        areas = [step["area_m2"] for step in row["samples"]]
        if (row["search_status"] != "found" or abs(row["offset_m"] - reference["offset_from_bottom_m"]) > 1e-9
                or not np.allclose(areas, reference["areas_m2"], rtol=0, atol=1e-9)):
            raise AssertionError("Production Q3 public root search disagrees on sampled areas or final height")
    reads = row["geometry_reads"]
    return {"samples_ms": durations, "median_total_ms": median(durations), "samples": len(areas),
            "offset_from_bottom_m": row["offset_m"], "final_area_m2": row["section"]["section_area_m2"],
            "source_blob_reads": reads["source_blob_reads"], "source_mesh_faces_loaded": reads["source_mesh_faces_loaded"],
            "indexed_node_lookups": reads["indexed_node_lookups"], "db_node_reads": reads["indexed_node_db_reads"]}


def intersecting_single_plane_controls(repeats):
    results = {}
    for pitch in (.25, .1):
        with closing(Session(read_json(ROOT / "examples/m1/empty.json"))) as session:
            asset = invoke(session, "import_model", source_path="GLTF/AI_Geometry_Input.glb",
                           part_ids=["A001"], voxel_size_m=pitch)
            invoke(session, "instantiate_geometry_asset", base_version=0, asset_ref=asset["asset_ref"],
                   entity_id="sphere", translation_m=[0, 0, 0])
            bounds = invoke(session, "query_entity_bounds", entity_id="sphere", part_id="A001",
                            branch="main", step=1)["source_geometry_bounds_local_m"]
            rows = {}
            for height in (.0001, .5):
                case = Case(f"single_sphere_{height}", "sphere", "A001", [0, 0, 1], [bounds["min"][2] + height])
                row = bench_case(session, case, repeats)
                if row["status_per_plane"] != ["closed_source_contours"] or row["areas_m2"][0] <= 0:
                    raise AssertionError("Expected a nonempty closed section, including the near-pole control")
                rows[str(height)] = row
            results[str(pitch)] = rows
    return results


def sphere_batch_crossover(repeats=5):
    """Nested, preselected dyadic heights; clear app caches before each paired arm."""
    sizes = [1, 2, 4, 8, 16]
    # First 16 points of the base-two van der Corput sequence, strictly inside the lower hemisphere.
    fractions = [k / 32 for k in (16, 8, 24, 4, 20, 12, 28, 2, 18, 10, 26, 6, 22, 14, 30, 1)]
    report = {"repeats": repeats, "batch_sizes": sizes, "fractions_of_radius_from_bottom": fractions, "pitches": {}}
    for pitch_id, pitch in enumerate((.25, .1)):
        with closing(Session(read_json(ROOT / "examples/m1/empty.json"))) as session:
            asset = invoke(session, "import_model", source_path="GLTF/AI_Geometry_Input.glb",
                           part_ids=["A001"], voxel_size_m=pitch)
            report["source_sha256"] = asset["source"]["sha256"]
            invoke(session, "instantiate_geometry_asset", base_version=0, asset_ref=asset["asset_ref"],
                   entity_id="sphere", translation_m=[0, 0, 0])
            bounds = invoke(session, "query_entity_bounds", entity_id="sphere", part_id="A001",
                            branch="main", step=1)["source_geometry_bounds_local_m"]
            bottom = bounds["min"][2]
            radius = (bounds["max"][2] - bottom) / 2
            heights = [bottom + fraction * radius for fraction in fractions]
            rows = {}
            for sample_id, size in enumerate(sizes):
                case = Case(f"sphere_prefix_{size}", "sphere", "A001", [0, 0, 1], heights[:size])
                row = bench_case(session, case, repeats, start_with_filter=(pitch_id + sample_id) % 2 == 1)
                if any(status != "closed_source_contours" for status in row["status_per_plane"]):
                    raise AssertionError("Every interior sphere slice must resolve to a closed contour")
                rows[str(size)] = row

            calls = []
            for height in heights:
                cut = invoke(session, "geometry-measure-section", entity_id="sphere", part_id="A001",
                             plane_point_m=[0, 0, height], plane_normal=[0, 0, 1], coordinate_space="world",
                             surface_policy="indexed_only", branch="main", step=1)
                calls.append(cut["geometry_reads"]["indexed_surface_face_reads"])
            full = rows["16"]["axis_filter"]["indexed_face_reads"]
            cumulative = np.cumsum(calls).tolist()
            for size in sizes:
                if rows[str(size)]["current"]["indexed_face_reads"] != cumulative[size - 1]:
                    raise AssertionError("Per-plane public face reads differ from paired workload")
            first_faster = next((size for size in sizes if rows[str(size)]["axis_filter"]["median_total_ms"]
                                 < rows[str(size)]["current"]["median_total_ms"]), None)
            report["pitches"][str(pitch)] = {
                "cases": rows, "current_cumulative_face_reads": cumulative, "axis_filter_face_reads": full,
                "first_prefix_with_fewer_face_reads": next((i for i, count in enumerate(cumulative, 1)
                                                           if full < count), None),
                "first_timed_size_with_lower_median_latency": first_faster}
    return report


def run(repeats=5):
    if repeats < 1:
        raise ValueError("At least one paired timing is required")
    with closing(Session(read_json(ROOT / "examples/m1/empty.json"))) as session:
        imported = invoke(session, "import_model", source_path="GLTF/AI_Geometry_Input.glb",
                          part_ids=PARTS, voxel_size_m=.25)
        ref = imported["asset_ref"]
        invoke(session, "model-instantiate-geometry-assets", base_version=0, instances=[
            {"entity_id": "original", "asset_ref": ref, "translation_m": [0, 0, 0]},
            {"entity_id": "turned", "asset_ref": ref, "translation_m": [3, -2, 1],
             "rotation": {"axis": "z", "angle_deg": 90}}])
        bounds = {part: invoke(session, "query_entity_bounds", entity_id="original", part_id=part,
                               branch="main", step=1)["source_geometry_bounds_local_m"] for part in PARTS}
        bottom = bounds["A001"]["min"][2]
        top = bounds["A001"]["max"][2]
        # The wall-thickness cuts touch an end face, cross the window, and miss the wall.
        wall_lo, wall_hi = (bounds["C003"][end][1] for end in ("min", "max"))
        wall = [wall_lo, wall_lo + .25 * (wall_hi - wall_lo), (wall_lo + wall_hi) / 2,
                wall_lo + .75 * (wall_hi - wall_lo), wall_hi + .1]
        chair = np.linspace(bounds["C040"]["min"][2], bounds["C040"]["max"][2], 7).tolist()
        cases = [
            Case("q3_sphere_area_1", "original", "A001", [0, 0, 1], [bottom, (bottom + top) / 2], True),
            Case("q7_sphere_cut_0.5", "original", "A001", [0, 0, 1], [bottom + .5]),
            Case("sphere_plane_outside", "original", "A001", [0, 0, 1], [top + 1]),
            Case("q3_window_wall", "original", "C003", [0, 1, 0], wall),
            Case("q3_window_wall_yaw90", "turned", "C003", [1, 0, 0], [3 - v for v in wall]),
            Case("chair_height_controls", "original", "C040", [0, 0, 1], chair),
        ]
        results = {case.name: bench_case(session, case, repeats) for case in cases}
        q3 = cases[0]
        report = {"source_sha256": imported["source"]["sha256"], "snapshot": "main/1", "voxel_size_m": .25,
                  "repeats": repeats, "cases": results,
                  "public_q3_find_section": public_q3_search(session, q3, results[q3.name], repeats)}
    report["single_plane_pitch_controls"] = intersecting_single_plane_controls(repeats)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--crossover", action="store_true", help="run only the nested sphere batch-size comparison")
    args = parser.parse_args()
    report = sphere_batch_crossover(args.repeats) if args.crossover else run(args.repeats)
    if args.out:
        args.out.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    if args.crossover:
        for pitch, control in report["pitches"].items():
            print(f"pitch {pitch}: first measured time win {control['first_timed_size_with_lower_median_latency']}, "
                  f"first face-read win {control['first_prefix_with_fewer_face_reads']}")
        raise SystemExit
    for name, row in report["cases"].items():
        print(f"{name} ({row['plane_count']} planes)")
        for method in ("current", "axis_filter"):
            r = row[method]
            print(f"  {method}: {r['median_total_ms']:.1f} ms, {r['indexed_face_reads']} faces, "
                  f"{r['triangles_tested']} tests, {r['db_node_reads']} DB nodes")
