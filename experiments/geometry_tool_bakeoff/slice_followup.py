"""B002: choose two scored, real vertical voxel cuts from a horizontal ASCII overview."""

import argparse
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
from time import perf_counter

import numpy as np
from scipy.ndimage import binary_fill_holes, label
from shapely.geometry import LineString, Point, Polygon

from angrid.application.documents import Documents, EMPTY_WORLD
from angrid.application.session import Session
from angrid.core.world import read_json
from experiments.jev_gateway.run import save
from experiments.jev_recursive.fixture import SECTIONS, SOURCE
from experiments.observation.platform_recursive_document import OUTPUT, call, create_history, survey_region
from .rank import Recording, select


HERE = Path(__file__).resolve().parent
PREDICATE = "The proposed vertical plane crosses a recessed socket with a floor and an opening above it."


def read_cut(session, step, depth, axis, position, box, label):
    args = {"branch": "main", "step": step, "selection": {"entity_id": "B002", "part_id": "B002"},
            "depth": depth, "slice_axis": axis, "slice_m": position, "format": "ascii",
            "max_nodes": 65536, "local_box_m": box}
    start = perf_counter()
    reply = session.invoke("geometry-select-cells", args, expected_revision=session.revision,
                           call_id=label, source_message="按给定局部坐标读平台体素截面。")
    elapsed = perf_counter() - start
    if reply["status"] != "ok":
        raise RuntimeError(reply.get("error"))
    r = reply["result"]
    if not r["traversal"]["complete"] or r["source_triangle_reads"]:
        raise ValueError("Expected a complete source-free voxel cut")
    return {"call_id": reply["call_id"], "step": step, "asset_ref": r["subject"]["asset_ref"],
            "grid": r["ascii_slice"], "node_reads": r["traversal"]["node_reads"], "seconds": elapsed,
            "source_triangle_reads": r["source_triangle_reads"]}


def proposals(grid):
    # Horizontal overview: columns increase X, rows decrease Y.
    pixels = np.array([list(row) for row in grid["rows"]])
    pitch = grid["cell_size_m"]
    first = grid["first_pixel_center_m"]
    candidates = {}
    lines = {}
    for axis in ("x", "y"):
        count = pixels.shape[1 if axis == "x" else 0]
        # All rows and columns crossing the observed solid deck interior are eligible.
        for index in range(count):
            line = "".join(pixels[:, index] if axis == "x" else pixels[index])
            if "#" not in line:
                continue
            coordinate = (first[0] + pitch * index) if axis == "x" else (first[1] - pitch * index)
            key = f"{axis}{index:02d}"
            candidates[key] = {"axis": axis, "position_m": round(coordinate, 8),
                               "overview_column" if axis == "x" else "overview_row": index}
            lines[key] = (axis, index, coordinate)
    return candidates, lines


def rank_lines(grid, lines):
    pixels = np.array([list(s) for s in grid["rows"]])
    solid = pixels == "#"
    inside = binary_fill_holes(solid)
    suspicious = inside & ~solid
    empty = inside & (pixels == ".")
    scores = {}
    for key, (axis, index, _) in lines.items():
        cut = np.s_[:, index] if axis == "x" else np.s_[index, :]
        scores[key] = (int(empty[cut].sum()), int(suspicious[cut].sum()))
    return sorted(lines, key=lambda key: (-scores[key][0], -scores[key][1], key))


def floor_columns(grid, deck_z, z):
    """Conservative column witness: known interior air through top, boundary band beneath and solid below."""
    rows = grid["rows"]
    v0 = grid["first_pixel_center_m"][2]
    pitch = grid["cell_size_m"]
    mid = round((v0 - z) / pitch)
    first = grid["first_pixel_center_m"][1 if grid["axis"] == "x" else 0]
    positions = []
    for col in range(grid["width"]):
        stack = "".join(row[col] for row in rows)
        if any(c != "." for c in stack[:mid + 1]) or v0 < deck_z:
            continue
        below = stack[mid + 1:].lstrip(".")
        if below.startswith("~") and below.lstrip("~").startswith("#"):
            positions.append(first + col * pitch)
    return positions


def compare(session, recording, local_only):
    region = survey_region(session)
    z = region[0][2]
    stages = []
    for step, pitch in ((2, .2), (3, .1), (4, .05)):
        bounds = call(session, "query_entity_bounds", {"entity_id": "B002", "part_id": "B002", "step": step})
        metadata = call(session, "geometry-observe-cells", {"entity_id": "B002", "part_id": "B002",
                        "step": step, "levels": 0, "max_nodes": 32})
        depth = metadata["tree_max_depth"]
        lo, hi = [bounds["occupied_representation_bounds_local_m"][k] for k in ("min", "max")]
        box = [[*lo[:2], z-pitch/4], [*hi[:2], z+pitch/4]]
        prefix = f"b002-cut-{step}"
        overview = read_cut(session, step, depth, "z", z, box, prefix+"-overview")
        grid = overview["grid"]
        if not np.isclose(grid["cell_size_m"], pitch, atol=1e-10, rtol=0):
            raise ValueError("Archived stage has unexpected cell width")
        empty = np.array([list(row) for row in grid["rows"]]) == "."
        components, count = label(empty)
        exterior = set(np.r_[components[0], components[-1], components[:, 0], components[:, -1]])
        enclosed_empty = sum(i not in exterior for i in range(1, count+1))
        candidates, lines = proposals(grid)
        state = {"overview": {"rows": grid["rows"], "legend": grid["legend"], "row_direction": "-y",
                              "column_direction": "+x", "cell_size_m": pitch},
                 "task": "Choose two vertical planes for geometric inspection. Maximize coverage of distinct "
                         "socket cavities; a socket should have a lower floor and open space above. "
                         "x cuts follow a column; y cuts follow a row. Both indices are zero-based.",
                 "candidates": candidates}
        rank_start = perf_counter()
        first, *rest = rank_lines(grid, lines)
        # Avoid spending both plane reads on adjacent pixels of the same cavity.
        first_axis, _, first_pos = lines[first]
        second = next(key for key in rest if lines[key][0] != first_axis
                      or abs(first_pos - lines[key][2]) >= 2 * pitch - 1e-12)
        choices = {"geometric": [first, second]}
        rank_seconds = perf_counter() - rank_start
        if not local_only:
            choices["jev"] = select(recording, prefix, "choice", state, {"cut": PREDICATE},
                                    limit=2, allow_absent=False)["cut"]
        cuts = {}
        for name, pair in choices.items():
            samples = []
            for index, key in enumerate(pair):
                axis, _, pos = lines[key]
                bounds_lo = [lo[0], lo[1], lo[2]-pitch]
                bounds_hi = [hi[0], hi[1], hi[2]+pitch]
                axis_id = "xy".index(axis)
                bounds_lo[axis_id], bounds_hi[axis_id] = pos-pitch/4, pos+pitch/4
                cut = read_cut(session, step, depth, axis, pos, [bounds_lo, bounds_hi],
                               f"{prefix}-{name}-{index}")
                cut.update(proposal=key, floor_columns_m=floor_columns(cut["grid"], hi[2], z))
                samples.append(cut)
            cuts[name] = samples
        stages.append({"step": step, "pitch_m": pitch, "overview": overview, "candidate_count": len(lines),
                       "enclosed_empty_components": enclosed_empty, "metadata_node_reads": metadata["node_reads"],
                       "translation_m": bounds["translation_m"], "geometric_sort_seconds": rank_seconds,
                       "choices": choices, "cuts": cuts})
    return stages


def evaluate(stages):
    report = json.loads(SECTIONS.read_text(encoding="utf-8"))
    if report["source_sha256"] != sha256(SOURCE.read_bytes()).hexdigest():
        raise AssertionError("Reference labels differ from the geometry being tested")
    for stage in stages:
        shift = stage["translation_m"]
        polygons = [Polygon([(x-shift[0], y-shift[1]) for x,y,z in p["opening_loop_m"]])
                    for p in report["coarse"]["pairs"]]
        for cuts in stage["cuts"].values():
            for cut in cuts:
                grid = cut["grid"]
                x_axis = grid["axis"] == "x"
                plane = grid["position_m"]
                def xy(value):
                    return (plane,value) if x_axis else (value,plane)
                cut["crossed_pockets"] = []
                cut["witnessed_pockets"] = []
                for i, poly in enumerate(polygons, start=1):
                    lo, hi = poly.bounds[1 if x_axis else 0], poly.bounds[3 if x_axis else 2]
                    line = LineString([xy(lo-1), xy(hi+1)])
                    if line.intersects(poly) and line.intersection(poly).length > 1e-9:
                        cut["crossed_pockets"].append(i)
                    if any(poly.contains(Point(xy(v))) for v in cut["floor_columns_m"]):
                        cut["witnessed_pockets"].append(i)
    return {"source_sha256": report["source_sha256"], "stages": stages}


def run(recording, local_only):
    with closing(Documents(Session(read_json(EMPTY_WORLD)), None)) as docs:
        if OUTPUT.is_file():
            with OUTPUT.open("rb") as stream:
                doc = docs.import_file(stream, OUTPUT.stat().st_size)["id"]
        else:
            doc = docs.create("B002 platform voxel evidence")["id"]
            with docs.use(doc) as s:
                create_history(s)
        with docs.use(doc) as s:
            stages = compare(s, recording, local_only)
    return evaluate(stages)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("record", "replay", "local"))
    parser.add_argument("--trace", type=Path, default=HERE/"slice_followup-trace.json")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.out and args.out.resolve() == args.trace.resolve():
        parser.error("Use separate report and trace paths")
    report = run(Recording(args.trace, args.mode), args.mode == "local")
    if args.out:
        save(args.out, report)
    for stage in report["stages"]:
        for method, cuts in stage["cuts"].items():
            print(stage["pitch_m"], method, [(c["proposal"], c["crossed_pockets"], c["witnessed_pockets"])
                                             for c in cuts])
