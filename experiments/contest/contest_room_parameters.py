"""Regenerate the three Q06 states from one room copy, then query each output GLB.

python -m experiments.contest.contest_room_parameters --output-dir .angrid/q06
"""

import argparse
from contextlib import closing
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from shapely import constrained_delaunay_triangles
from shapely.geometry import Polygon, box
import trimesh

from angrid.application.documents import EMPTY_WORLD
from angrid.application.session import Session
from angrid.importers.gltf import MODEL_ROOT
from angrid.core.world import read_json
from experiments.contest.contest_door_clearance import call, C_NODES, SOURCE


# The recipe binds these roles once. All dimensions and plane positions come
# from the input geometry. The official file is glTF Y-up, AnGrid is Z-up.
FLOOR, LEFT, BACK, RIGHT = "C001", "C002", "C003", "C004"
FRAME, GLASS = "C020", "C021"
MOVING = (RIGHT, "C030", "C031")
PROFILE_PARTS = (BACK, FRAME, GLASS)
ELEVATION = [0, -1, 0]
LENGTH_TOL = 0.001
AREA_TOL = 1e-5  # local experiment tolerance for metre-square GLB encoding


def inspect_model(path):
    with closing(Session(read_json(EMPTY_WORLD))) as session:
        result = call(session, "import_model", source_path=str(path), part_ids=C_NODES, voxel_size_m=.4)
        matrix = result["source"]["source_to_asset"]
        call(session, "instantiate_geometry_asset", base_version=0, entity_id="room",
             asset_ref=result["asset_ref"], translation_m=[-matrix[i] for i in (3, 7, 11)])
        bounds = {}
        for part in C_NODES:
            report = call(session, "query_entity_bounds", entity_id="room", part_id=part)
            bounds[part] = np.array(list(report["source_geometry_bounds_world_m"][k] for k in ("min", "max")))
        regions = {}
        for part in PROFILE_PARTS:
            view = call(session, "geometry-measure-projection", entity_id="room",
                        part_ids=[part], plane_normal=ELEVATION)
            assert view["source_complete"] and view["axis_u"] == [1, 0, 0] and view["axis_v"] == [0, 0, 1]
            region, = view["covered_regions"]
            regions[part] = region
        opening, = regions[BACK]["holes_uv_m"]
        center_y = float(bounds[BACK][:, 1].mean())
        section = call(session, "geometry-measure-section", entity_id="room", part_id=BACK,
                       plane_point_m=[0, center_y, 0], plane_normal=ELEVATION)
        assert section["area_status"] == "determined", section["stop_reason"]
        inner, = [loop for loop in section["contours"] if loop["nesting_depth"] == 1]
        profile = call(session, "geometry-derive-equal-area-profile", outline_uv_m=opening, target_shape="circle")
        assert abs(profile["source_area_m2"] - inner["area_m2"]) < AREA_TOL
        return bounds, regions, profile, {"asset_ref": result["asset_ref"], "sha256": result["source"]["sha256"],
                                         "section_area_m2": inner["area_m2"],
                                         "section_search_method": section["search_method"],
                                         "section_visited_nodes": section["visited_nodes"],
                                         "section_triangles_tested": section["triangles_tested"]}


def disk_outline(center, radius, sides):
    # A regular polygon adjusted to the analytic disk area. Its full radial
    # deviation (including the middle of every chord) is checked on readback.
    theta = 2 * math.pi / sides
    vertex_radius = radius * math.sqrt(theta / math.sin(theta))
    return [(center[0] + vertex_radius * math.cos(theta * i),
             center[1] + vertex_radius * math.sin(theta * i)) for i in range(sides)]


def extrude(profile, y_limits):
    """Extrude an X,Z profile into glTF axes (X,Z,-Y), preserving all holes."""
    if not profile.is_valid or profile.area <= 0:
        raise ValueError("requested profile overlaps its boundary or has no material")
    triangles = constrained_delaunay_triangles(profile)
    coords = np.array([list(triangle.exterior.coords)[:3] for triangle in triangles.geoms])
    vertices, indices = np.unique(coords.reshape(-1, 2), axis=0, return_inverse=True)
    mesh = trimesh.creation.extrude_triangulation(vertices, indices.reshape(-1, 3),
                                                  height=float(y_limits[1] - y_limits[0]))
    mesh.apply_translation([0, 0, -y_limits[1]])
    assert mesh.is_volume and math.isclose(mesh.volume, profile.area * np.diff(y_limits)[0], rel_tol=1e-6)
    return mesh


def room_copy(path):
    source = trimesh.load_scene(path, process=False)
    meshes = {}
    for part in C_NODES:
        transform, mesh_id = source.graph[part]
        mesh = source.geometry[mesh_id].copy()
        mesh.apply_transform(transform)
        meshes[part] = mesh
    return meshes


def regenerate(meshes, bounds, regions, profile, width, old_width, shape, sides):
    left_x = bounds[LEFT][1, 0]
    delta = width - old_width
    for part in MOVING:
        meshes[part].apply_translation([delta, 0, 0])
    floor = meshes[FLOOR]
    floor.vertices[:, 0] = left_x + (floor.vertices[:, 0] - left_x) * (width / old_width)
    back_min, back_max = bounds[BACK]
    back_end = left_x + width + (back_max[0] - bounds[RIGHT][0, 0])
    outer = box(back_min[0], back_min[2], back_end, back_max[2]).exterior.coords
    original_center = profile["source_centroid_uv_m"]
    center = (left_x + width / 2, original_center[1])
    window = Polygon(regions[BACK]["holes_uv_m"][0])
    aperture = Polygon(regions[FRAME]["holes_uv_m"][0])
    if shape == "square":
        shift = np.subtract(center, original_center)
        hole = np.array(window.exterior.coords) + shift
        inner = np.array(aperture.exterior.coords) + shift
    else:
        radius = profile["analytic_profile"]["radius_m"]
        thicknesses = np.abs(np.subtract(aperture.bounds, window.bounds))
        if np.ptp(thicknesses) > LENGTH_TOL:
            raise ValueError("frame has asymmetric profile widths; select its circular offset explicitly")
        hole = disk_outline(center, radius, sides)
        inner = disk_outline(center, radius - np.mean(thicknesses), sides)
    for part, polygon in ((BACK, Polygon(outer, [hole])), (FRAME, Polygon(hole, [inner])), (GLASS, Polygon(inner))):
        mesh = extrude(polygon, bounds[part][:, 1])
        mesh.visual = trimesh.visual.TextureVisuals(material=meshes[part].visual.material)
        meshes[part] = mesh


def verify_output(path, baseline, width, shape):
    bounds, regions, fitted, receipt = inspect_model(path)
    initial, _, profile, _ = baseline
    hole = Polygon(regions[BACK]["holes_uv_m"][0])
    frame_hole = Polygon(regions[FRAME]["holes_uv_m"][0])
    frame_outside = Polygon(regions[FRAME]["exterior_uv_m"])
    panel = Polygon(regions[GLASS]["exterior_uv_m"])
    left, right = bounds[LEFT][1, 0], bounds[RIGHT][0, 0]
    margins = [hole.bounds[0] - left, right - hole.bounds[2]]
    assert abs((right - left) - width) < LENGTH_TOL and abs(margins[0] - margins[1]) < LENGTH_TOL
    assert abs(hole.centroid.y - profile["source_centroid_uv_m"][1]) < LENGTH_TOL
    area_error = abs(hole.area - profile["source_area_m2"])
    fit_error = max(hole.boundary.hausdorff_distance(frame_outside.boundary),
                    frame_hole.boundary.hausdorff_distance(panel.boundary))
    assert area_error < AREA_TOL and fit_error < LENGTH_TOL
    # Check the full depth and height of every part plus both floor ends and
    # the back wall ends against their material extents before the edits.
    for part in C_NODES:
        assert np.max(np.abs(bounds[part][:, 1:] - initial[part][:, 1:])) < LENGTH_TOL or (
            part in (FRAME, GLASS) and shape == "circle" and
            np.max(np.abs(bounds[part][:, 1] - initial[part][:, 1])) < LENGTH_TOL)
    assert max(abs(bounds[FLOOR][0, 0] - left), abs(bounds[FLOOR][1, 0] - right),
               abs(bounds[BACK][0, 0] - bounds[LEFT][0, 0]),
               abs(bounds[BACK][1, 0] - bounds[RIGHT][1, 0])) < LENGTH_TOL
    # Reopen both GLBs and check every original vertex for rigid components,
    # including wall attachment faces and all the door and chair geometry.
    original, updated = room_copy(MODEL_ROOT / SOURCE), room_copy(path)
    initial_width = initial[RIGHT][0, 0] - initial[LEFT][1, 0]
    rigid_error = 0.
    for part in set(C_NODES) - set(PROFILE_PARTS) - {FLOOR}:
        shift_x = width - initial_width if part in MOVING else 0.
        deviation = updated[part].vertices - original[part].vertices - [shift_x, 0, 0]
        rigid_error = max(rigid_error, float(np.linalg.norm(deviation, axis=1).max()))
    assert rigid_error < LENGTH_TOL
    shape_error = 0.
    if shape == "circle":
        radius = profile["analytic_profile"]["radius_m"]
        vertices = np.asarray(hole.exterior.coords)[:-1]
        c = np.array(fitted["source_centroid_uv_m"])
        # Convexity plus the min/max radius across the polyline bounds the
        # entire exported boundary, including points between the vertices.
        assert abs(hole.area - hole.convex_hull.area) < AREA_TOL
        shape_error = max(abs(np.linalg.norm(vertices - c, axis=1).max() - radius),
                          abs(hole.boundary.distance(hole.centroid) - radius))
        initial_inner = Polygon(baseline[1][FRAME]["holes_uv_m"][0])
        frame_width = (Polygon(baseline[1][BACK]["holes_uv_m"][0]).bounds[2] - initial_inner.bounds[2])
        frame_width_error = abs((radius - math.sqrt(frame_hole.area / math.pi)) - frame_width)
        assert frame_width_error < LENGTH_TOL
    else:
        relative_corners = np.array(baseline[1][BACK]["holes_uv_m"][0]) - profile["source_centroid_uv_m"]
        expected = Polygon(relative_corners + fitted["source_centroid_uv_m"])
        shape_error = hole.boundary.hausdorff_distance(expected.boundary)
    assert shape_error < LENGTH_TOL
    return {**receipt, "width_m": right - left, "shape": shape, "center_xz_m": fitted["source_centroid_uv_m"],
            "margins_m": margins, "opening_area_m2": hole.area, "area_error_m2": area_error,
            "outline_error_m": float(shape_error), "frame_glass_fit_error_m": fit_error,
            "rigid_vertex_error_m": rigid_error}


def run(output_dir, wide=6., final=5.4, sides=128):
    baseline = inspect_model(SOURCE)
    bounds, regions, profile, first_receipt = baseline
    meshes = room_copy(MODEL_ROOT / SOURCE)
    old_width = bounds[RIGHT][0, 0] - bounds[LEFT][1, 0]
    output_dir.mkdir(parents=True, exist_ok=True)
    reports = []
    # Public import_model reads files under MODEL_ROOT. The temporary file
    # and the deliverable have identical bytes; no source model is replaced.
    with TemporaryDirectory(dir=MODEL_ROOT) as mirror:
        for i, (width, shape) in enumerate(((wide, "square"), (wide, "circle"), (final, "circle")), 1):
            if not math.isfinite(width) or width <= 0 or not 8 <= sides <= 1024:
                raise ValueError("width must be finite and positive and sides must be between 8 and 1024")
            regenerate(meshes, bounds, regions, profile, width, old_width, shape, sides)
            name = f"06-{i}-{shape}.glb"
            scene = trimesh.Scene()
            for part, mesh in meshes.items():
                scene.add_geometry(mesh, node_name=part, geom_name=part)
            encoded = scene.export(file_type="glb")
            checked = Path(mirror, name)
            checked.write_bytes(encoded)
            reports.append(verify_output(checked, baseline, width, shape))
            (output_dir / name).write_bytes(encoded)
            old_width = width
    report = {"source": first_receipt, "source_profile": profile, "polygon_sides": sides, "states": reports}
    (output_dir / "measurements.json").write_text(json.dumps(report, indent=2), encoding="utf8")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--wide", type=float, default=6.)
    parser.add_argument("--final", type=float, default=5.4)
    parser.add_argument("--sides", type=int, default=128)
    options = parser.parse_args()
    print(json.dumps(run(options.output_dir, options.wide, options.final, options.sides), indent=2))
