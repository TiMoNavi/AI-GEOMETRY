"""Reopen the editable Q06 project, export each state and verify it against the official room.

Run from the repository with python -m experiments.contest.task06_acceptance.
"""

import argparse
import base64
from contextlib import closing
from hashlib import sha256
import json
import math
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

import numpy as np
from scipy.spatial import cKDTree
import shapely
from shapely.geometry import Polygon, box

from angrid.application.documents import EMPTY_WORLD
from angrid.application.session import Session
from angrid.core.world import read_json
from angrid.importers.gltf import MODEL_ROOT
from experiments.contest.contest_room_parameters import (
    AREA_TOL, BACK, C_NODES, FLOOR, FRAME, GLASS, LEFT, LENGTH_TOL, MOVING, RIGHT, SOURCE, room_copy,
)


ROOT = Path(__file__).resolve().parents[2]
ARCHIVE = ROOT / ".angrid/q06-workbench/186ff21c1db543f797b9222cf02016b8/Q06-Room.angrid"
OUTPUT = ROOT / "outputs/task06-acceptance"


def call(session, name, args, note):
    response = session.invoke(name, args, source_message=note, expected_revision=session.revision)
    if response["status"] != "ok":
        raise ValueError(f"{name}: {response.get('error')}")
    return response["result"]


def read_geometry(path):
    """Transform GLB instances to AnGrid world axes, then cut the actual triangles at mid-thickness."""
    meshes = room_copy(path)
    for mesh in meshes.values():
        mesh.vertices = mesh.vertices[:, [0, 2, 1]] * [1, -1, 1]
    bounds = {part: mesh.bounds for part, mesh in meshes.items()}
    contours = {}
    for part in (BACK, FRAME, GLASS):
        mesh = meshes[part]
        y = bounds[part][:, 1].mean()
        cut = mesh.section(plane_origin=[0, y, 0], plane_normal=[0, 1, 0])
        if cut is None:
            raise ValueError(f"{part} has no mid-thickness section")
        loops = []
        for line in cut.discrete:
            if np.linalg.norm(line[0] - line[-1]) > 1e-7:
                raise ValueError(f"open section in {part}")
            loops.append(Polygon(line[:, [0, 2]]))
        contours[part] = sorted(loops, key=lambda p: -p.area)
    wall, hole = contours[BACK]
    outer, inner = contours[FRAME]
    glass, = contours[GLASS]
    # Projection over the whole thickness supplies an independent check that a section is a through opening.
    mesh = meshes[BACK]
    tris = shapely.polygons(mesh.vertices[:, [0, 2]][mesh.faces])
    projection = shapely.union_all(tris[shapely.area(tris) > 0])
    projected_hole, = projection.interiors
    return meshes, bounds, (wall, hole, outer, inner, glass, projected_hole)


def close(observed, expected, label, tol=LENGTH_TOL):
    error = float(np.max(np.abs(np.asarray(observed) - expected)))
    if not math.isfinite(error) or error > tol:
        raise ValueError(f"{label} differs by {error}, allowed {tol}")


def measure(path, baseline, width, shape):
    meshes, bounds, (_wall, hole, outer, inner, glass, projected) = read_geometry(path)
    original, original_bounds, (_, ref_hole, _, ref_inner, _, _) = baseline
    left = bounds[LEFT][1, 0]
    right = bounds[RIGHT][0, 0]
    initial_width = original_bounds[RIGHT][0, 0] - original_bounds[LEFT][1, 0]
    margins = [hole.bounds[0] - left, right - hole.bounds[2]]
    center = list(hole.centroid.coords[0])
    close(right - left, width, "clear width")
    close(left, original_bounds[LEFT][1, 0], "fixed left wall")
    close(center, [(left + right) / 2, ref_hole.centroid.y], "center")
    close(margins[0], margins[1], "left / right margins")
    close(hole.area, ref_hole.area, "opening area", AREA_TOL)
    fit = {"wall_hole_to_frame_outer": hole.exterior.hausdorff_distance(outer.exterior),
           "frame_inner_to_glass": inner.exterior.hausdorff_distance(glass.exterior),
           "through_projection_to_mid_wall_section": projected.hausdorff_distance(hole.exterior)}
    close(list(fit.values()), 0, "component fit")
    radius = math.sqrt(ref_hole.area / math.pi)
    ref_frame_width = ref_hole.bounds[2] - ref_inner.bounds[2]
    if shape == "circle":
        close(hole.convex_hull.area, hole.area, "convex circle outline", AREA_TOL)
        radii = np.linalg.norm(np.asarray(hole.exterior.coords) - center, axis=1)
        deviation = max(abs(radii.max() - radius), abs(hole.exterior.distance(hole.centroid) - radius))
        frame_width = math.sqrt(hole.area / math.pi) - math.sqrt(inner.area / math.pi)
    else:
        ref_size = np.subtract(ref_hole.bounds[2:], ref_hole.bounds[:2])
        expected = box(*(np.asarray(center) - ref_size / 2), *(np.asarray(center) + ref_size / 2))
        deviation = hole.exterior.hausdorff_distance(expected.exterior)
        frame_width = hole.bounds[2] - inner.bounds[2]
    close(deviation, 0, "whole outline")
    close(frame_width, ref_frame_width, "frame width")
    close(bounds[FLOOR][:, 0], [left, right], "floor ends at inner walls")
    close(bounds[BACK][:, 0], [bounds[LEFT][0, 0], bounds[RIGHT][1, 0]], "back wall ends")
    artwork_gap = right - bounds["C030"][1, 0]
    close(artwork_gap, 0, "artwork attachment to right wall")
    for part in C_NODES:
        close(bounds[part][:, 1], original_bounds[part][:, 1], part + " front and rear depths")
        if shape == "square" or part not in (FRAME, GLASS):
            close(bounds[part][:, 2], original_bounds[part][:, 2], part + " height")
    rigid = {}
    for part in sorted(set(C_NODES) - {FLOOR, BACK, FRAME, GLASS}):
        shift = width - initial_width if part in MOVING else 0
        target = original[part].vertices + [shift, 0, 0]
        actual = meshes[part].vertices
        deviation_rigid = max(cKDTree(target).query(actual)[0].max(), cKDTree(actual).query(target)[0].max())
        close(deviation_rigid, 0, part + " rigid vertices")
        rigid[part] = float(deviation_rigid)
    for part in (BACK, FRAME, GLASS, FLOOR):
        if not meshes[part].is_watertight or not meshes[part].is_winding_consistent:
            raise ValueError(f"{part} failed shell check")
    return {"mesh_sha256": sha256(path.read_bytes()).hexdigest(), "shape": shape, "clear_width_m": right - left,
            "left_inner_x_m": left, "clear_depth_m": bounds[BACK][0, 1] - bounds[FLOOR][0, 1],
            "wall_height_m": bounds[BACK][1, 2] - bounds[FLOOR][1, 2],
            "wall_thickness_lbr_m": [np.ptp(bounds[p][:, axis]) for p, axis in ((LEFT, 0), (BACK, 1), (RIGHT, 0))],
            "opening_area_m2": hole.area, "center_xz_m": center, "left_right_margins_m": margins,
            "opening_outline_max_error_m": float(deviation), "frame_width_m": frame_width, "contour_error_m": fit,
            "right_wall_and_artwork_expected_dx_m": width - initial_width,
            "artwork_back_to_right_wall_signed_gap_m": artwork_gap,
            "rigid_part_vertex_deviation_m": rigid}


def run(archive, output, probe_width):
    if probe_width in (4.8, 6., 5.4):
        raise ValueError("the reopen verification needs a width absent from the four archived states")
    output.mkdir(parents=True, exist_ok=True)
    project = output / "Q06-Room.angrid"
    if archive.resolve() != project.resolve():
        shutil.copyfile(archive, project)
    official = MODEL_ROOT / SOURCE
    baseline = read_geometry(official)
    states = []

    def check_state(session, step, width, shape, filename):
        result = call(session, "model-export-geometry", {"branch": "main", "step": step, "entity_ids": ["room"],
                      "mode": "parts", "surface": "source", "verify_mesh": True}, "Export the selected Q06 snapshot")
        target = output / filename
        target.write_bytes(base64.b64decode(result["content_base64"], validate=True))
        measured = measure(target, baseline, width, shape)
        if measured["mesh_sha256"] != result["mesh_verification"]["sha256"]:
            raise ValueError("GLB digest differs from export receipt")
        states.append({"step": step, "branch": "main", "expected_width_m": width, "file": filename, **measured})

    with closing(Session(read_json(EMPTY_WORLD), db_path=project)) as session:
        history = call(session, "history_read", {}, "Read the saved sequence before acceptance")
        if session.branch != "main" or session.head != 4:
            raise ValueError("expected a saved main/4 Q06 model")
        recipe_steps = []
        for step, (width, shape) in enumerate(((4.8, "square"), (6., "square"), (6., "circle"), (5.4, "circle")), 1):
            snapshot = call(session, "state_read", {"step": step}, "Read the saved edit arguments")
            recipe_steps.append(snapshot["entry"])
            check_state(session, step, width, shape, f"step-{step}-{shape}.glb")
    replayed = []
    with closing(Session(read_json(EMPTY_WORLD))) as session, TemporaryDirectory(dir=output) as replay_dir:
        imported = call(session, "import_model", {"source_path": str(SOURCE), "part_ids": list(C_NODES),
                        "voxel_size_m": .4}, "Import a fresh copy of the official room")
        for saved, expected in zip(recipe_steps, states):
            args = dict(saved["args"])
            if saved["tool"] == "instantiate_geometry_asset":
                args["asset_ref"] = imported["asset_ref"]
            call(session, saved["tool"], args, "Replay the saved Q06 recipe on the official model")
            exported = call(session, "model-export-geometry", {"entity_ids": ["room"], "mode": "parts",
                            "surface": "source", "verify_mesh": True}, "Verify fresh replay against delivered mesh")
            candidate = Path(replay_dir) / "fresh.glb"
            candidate.write_bytes(base64.b64decode(exported["content_base64"], validate=True))
            actual = measure(candidate, baseline, expected["expected_width_m"], expected["shape"])
            close(actual["opening_area_m2"], expected["opening_area_m2"], "replayed hole area", AREA_TOL)
            close(actual["center_xz_m"], expected["center_xz_m"], "replayed window center")
            replayed.append({"step": saved["step"], "tool": saved["tool"], "passed_independent_measurements": True,
                             "mesh_sha256": actual["mesh_sha256"], "same_bytes_as_archive":
                             actual["mesh_sha256"] == expected["mesh_sha256"], "clear_width_m": actual["clear_width_m"],
                             "opening_area_m2": actual["opening_area_m2"], "center_xz_m": actual["center_xz_m"]})
    # Open a fresh copy after the delivered file has closed; change only width, then close before exporting.
    with TemporaryDirectory(dir=output) as tmp:
        restored = Path(tmp) / "reopened.angrid"
        shutil.copyfile(project, restored)
        with closing(Session(read_json(EMPTY_WORLD), db_path=restored)) as session:
            call(session, "history_read", {}, "Read reopened Q06 history")
            edit_args = {"entity_id": "room", "base_version": session.world["version"], "width_m": probe_width}
            edit = call(session, "geometry-edit-parametric-parts", edit_args, "Drive the persisted width binding")
            if session.head != 5 or edit["step"]["status"] != "ok":
                raise ValueError("expected one width-only edit")
        with closing(Session(read_json(EMPTY_WORLD), db_path=restored)) as session:
            check_state(session, 5, probe_width, "circle", "reopened-width-probe.glb")

    summary = {"status": "passed", "official_model": str(Path(SOURCE).as_posix()),
               "official_sha256": sha256(official.read_bytes()).hexdigest(),
               "project": project.name, "project_sha256": sha256(project.read_bytes()).hexdigest(),
               "source_archive_sha256": sha256(archive.read_bytes()).hexdigest(),
               "source": "Persisted official model C parameter recipe; source mesh triangles and rigid poses.",
               "verification": "Independent world-space GLB mid-depth sections, projected wall aperture, whole circle "
                               "radial bounds, both contour interfaces and bidirectional rigid vertex distances.",
               "length_tolerance_m": LENGTH_TOL, "area_tolerance_m2": AREA_TOL,
               "history_tools": [s["tool"] for s in history["steps"]], "fresh_official_model_replay": replayed,
               "reopened_call": edit_args, "states": states}
    (output / "report.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=ARCHIVE if ARCHIVE.exists() else OUTPUT / "Q06-Room.angrid")
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--probe-width", type=float, default=5.73)
    args = parser.parse_args()
    report = run(args.project, args.output, args.probe_width)
    print([(s["clear_width_m"], s["shape"], s["opening_area_m2"]) for s in report["states"]])
