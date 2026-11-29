"""Rebuild the two official Q01 snapshots and check their measurements against the source GLB."""

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path

import numpy as np
import trimesh

from angrid.application.documents import EMPTY_WORLD
from angrid.application.session import Session
from angrid.core.world import read_json
from angrid.importers.gltf import MODEL_ROOT
from experiments.workbench.live_room_pivot import PARTS, TARGETS, measure
from .contest_door_clearance import SOURCE, call
from .task05_acceptance import read_reference, outline


OUTPUT = Path(__file__).resolve().parents[2] / "outputs/task01-acceptance/report.json"
QUARTER_TURN = np.array([[0, -1, 0], [1, 0, 0], [0, 0, 1]])


class LocalProject:
    def __init__(self, session):
        self.session = session

    def call(self, name, args, message):
        # Use the same JSON scalar types that the HTTP workbench passes to Session.
        args = json.loads(json.dumps(args, allow_nan=False))
        response = self.session.invoke(name, args, expected_revision=self.session.revision, source_message=message)
        if response["status"] != "ok":
            raise RuntimeError(f"{name}: {response['error']}")
        return response["result"]


def surface_distance(first, second):
    """Exhaustive vertex-face and interior edge-edge minima on separated triangles."""
    def mesh(triangles):
        vertices, inverse = np.unique(triangles.reshape(-1, 3), axis=0, return_inverse=True)
        return trimesh.Trimesh(vertices=vertices, faces=inverse.reshape(-1, 3), process=False)

    a, b = mesh(first), mesh(second)
    assert np.any((a.bounds[1] < b.bounds[0]) | (b.bounds[1] < a.bounds[0]))
    _, d1, _ = trimesh.proximity.closest_point_naive(a, b.vertices)
    _, d2, _ = trimesh.proximity.closest_point_naive(b, a.vertices)
    best = float(min(d1.min(), d2.min()))
    a_edges = a.vertices[a.edges_unique]
    b_edges = b.vertices[b.edges_unique]
    v = b_edges[:, 1] - b_edges[:, 0]
    for p, end in a_edges:
        u = end - p
        cross = np.cross(u, v)
        denominator = np.einsum("ij,ij->i", cross, cross)
        active = denominator > 0
        if not active.any():
            continue
        diff = b_edges[active, 0] - p
        c, v_active = cross[active], v[active]
        t = np.einsum("ij,ij->i", np.cross(diff, v_active), c) / denominator[active]
        s = np.einsum("ij,ij->i", np.cross(diff, u), c) / denominator[active]
        eligible = (t >= 0) & (t <= 1) & (s >= 0) & (s <= 1)
        if eligible.any():
            delta = t[eligible, None] * u - diff[eligible] - s[eligible, None] * v_active[eligible]
            best = min(best, float(np.linalg.norm(delta, axis=1).min()))
    return best


def wide_normal(triangles):
    cross = np.cross(triangles[:, 1]-triangles[:, 0], triangles[:, 2]-triangles[:, 0])
    n = cross[np.linalg.norm(cross, axis=1).argmax()]
    return n / np.linalg.norm(n)


def verify(result, reference, rotate):
    triangles, floor, height, gate, _ = reference
    pivot = np.array([floor.bounds[0], floor.bounds[1], height])
    axes = QUARTER_TURN if rotate else np.eye(3)
    def positioned(points):
        return (np.asarray(points) - pivot) @ axes.T + pivot

    footprint = outline(triangles["C040"], [0, 1])
    x0, y0, x1, y1 = footprint.bounds
    chair = np.array([(x0+x1)/2, (y0+y1)/2, height])
    inner = np.array([gate[0][0], (gate[0][1]+gate[1][1])/2, height])
    wall_x = triangles["C002"][:, :, 0]
    middle = np.array([(wall_x.max()+wall_x.min())/2, inner[1], height])
    def match(actual, expected):
        np.testing.assert_allclose(actual, expected, atol=1e-6, rtol=0)
    match(result["frame"]["pivot_m"], pivot)
    match(result["frame"]["right_back_up"], axes.T)
    match(result["opening_center_room_side_m"], positioned(inner))
    match(result["opening_center_floor_m"], positioned(middle))
    match(result["chair_footprint_center_m"], positioned(chair))
    match(result["offset_in_room_m"], chair-middle)
    match(result["offset_from_room_side_in_room_m"], chair-inner)
    match(result["chair_footprint_area_m2"], footprint.area)
    rotated = {name: positioned(t) for name, t in triangles.items()}
    center_errors = {}
    for part, points in rotated.items():
        center = (points.min(axis=(0, 1)) + points.max(axis=(0, 1))) / 2
        match(result["bounds_centers_world_m"][part], center)
        center_errors[part] = float(np.linalg.norm(result["bounds_centers_world_m"][part] - center))
    angle = float(np.degrees(np.arccos(np.clip(abs(wide_normal(rotated["C002"]) @ wide_normal(rotated["C011"])), 0, 1))))
    match(result["door_wall_angle_deg"], angle)
    distances = {}
    for row in result["surface_distances"]:
        part = row["part_id"]
        dist = surface_distance(rotated["C040"], rotated[part])
        match(row["distance_interval_m"], [dist, dist])
        distances[part] = dist
    ranking = sorted(distances, key=distances.get)
    assert ranking == [part for _, part in TARGETS]
    return {"chair_from_midwall_right_back_up_m": (chair-middle).tolist(), "chair_from_inner_wall_right_back_up_m": (chair-inner).tolist(),
            "distances_exhaustive_mesh_m": distances, "near_to_far": ranking, "door_wall_angle_deg": angle,
            "source_bounds_center_errors_m": center_errors, "world_pivot_m": pivot.tolist(),
            "world_door_center_midwall_m": positioned(middle).tolist(), "world_chair_footprint_center_m": positioned(chair).tolist()}


def run():
    source = MODEL_ROOT / SOURCE
    reference = read_reference(source)
    with closing(Session(read_json(EMPTY_WORLD))) as session:
        asset = call(session, "import_model", source_path=SOURCE, part_ids=PARTS, voxel_size_m=.25)
        shift = [-asset["source"]["source_to_asset"][i] for i in (3, 7, 11)]
        call(session, "instantiate_geometry_asset", entity_id="room", asset_ref=asset["asset_ref"], translation_m=shift, base_version=0)
        project = LocalProject(session)
        before = measure(project, 1, True)
        call(session, "geometry-rotate", ids=["room"], pivot_m=before["frame"]["pivot_m"], axis="z", angle_deg=90, base_version=1)
        after = measure(project, 2, True)
    return {"source": SOURCE, "source_sha256": sha256(source.read_bytes()).hexdigest(), "asset_ref": asset["asset_ref"],
            "evidence_basis": "Public tools using octree bounds with source triangle witnesses and source projections; independent values from the original file and analytic pivot rotation.",
            "axes_units": "world X right, Y back and Z up in the original pose; lengths in metres and angles in degrees",
            "original": before, "rotated": after, "independent_original": verify(before, reference, False),
            "independent_rotated": verify(after, reference, True), "reproduce": "python -m experiments.contest.task01_acceptance"}


if __name__ == "__main__":
    report = run()
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(OUTPUT, report["independent_rotated"]["distances_exhaustive_mesh_m"])
