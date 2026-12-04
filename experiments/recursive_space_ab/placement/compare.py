"""Compare per-constraint and per-candidate receipts on the original task 05 inputs."""

import argparse
import hashlib
import json
import platform
import sys
from collections import defaultdict
from pathlib import Path
from time import perf_counter_ns

import numpy as np
import shapely
from shapely.affinity import translate
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import nearest_points, unary_union
import trimesh

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))
from angrid.geometry.assets.source_mesh import GLTF_Y_UP_TO_Z_UP


TARGETS = {"P1": (0.70, 1.62), "P2": (1.60, 1.62), "P3": (1.20, 2.40)}
CHECKS = ("identity", "placement", "footprint", "walls", "doors", "supports")


def meshes(path):
    scene = trimesh.load_scene(path, process=False)
    result = {}
    for node in sorted(scene.graph.nodes_geometry):
        transform, key = scene.graph[node]
        mesh = scene.geometry[key].copy()
        mesh.apply_transform(np.asarray(GLTF_Y_UP_TO_Z_UP) @ transform)
        result[node] = mesh
    return result


def projection(triangles):
    polygons = [Polygon(triangle[:, :2]) for triangle in triangles]
    return unary_union([p for p in polygons if p.area > 0])


def bottoms(mesh):
    return np.max(np.abs(mesh.triangles[:, :, 2] - mesh.bounds[0, 2]), axis=1) < 1e-8


def feet(chair):
    all_triangles = np.concatenate([m.triangles for m in chair.values()])
    floor_z = all_triangles[:, :, 2].min()
    pieces = []
    for name, mesh in chair.items():
        ids = np.where(np.max(np.abs(mesh.triangles[:, :, 2] - floor_z), axis=1) < 1e-8)[0]
        for i in ids:
            assert mesh.face_normals[i, 2] < -0.999999
            pieces.append((name, int(i), Polygon(mesh.triangles[i, :, :2])))
    joined = unary_union([p for _, _, p in pieces])
    pads = sorted(joined.geoms, key=lambda p: (p.centroid.y, p.centroid.x))
    return floor_z, [(pad, [(n, i) for n, i, p in pieces if pad.covers(p.representative_point())])
                     for pad in pads]


def split_chair(path, output):
    scene = trimesh.load_scene(path, process=False)
    node, = scene.graph.nodes_geometry
    transform, key = scene.graph[node]
    original = scene.geometry[key]
    world = meshes(path)
    z, pads = feet(world)
    groups = defaultdict(list)
    for face_id, tri in enumerate(world[node].triangles):
        low = tri[np.abs(tri[:, 2] - z) < 1e-8]
        group = "body"
        if len(low):
            point = Point(low[:, :2].mean(axis=0))
            matching = [f"foot_{j+1}" for j, (pad, _) in enumerate(pads) if pad.distance(point) < 1e-8]
            group, = matching
        groups[group].append(face_id)
    dst = trimesh.Scene()
    for group, ids in sorted(groups.items()):
        part = trimesh.Trimesh(vertices=original.vertices.copy(), faces=original.faces[ids], process=False)
        part.remove_unreferenced_vertices()
        dst.add_geometry(part, geom_name=group, node_name=group, transform=transform)
    dst.export(output, file_type="glb")
    return {k: len(v) for k, v in groups.items()}


def triangles_signature(parts):
    # Preserve orientation. Ignore only node order, face order, and the starting corner.
    def canonical(tri):
        points = [tuple(0. if x == 0. else x for x in p) for p in tri]
        return min(tuple(points[i:] + points[:i]) for i in range(3))
    tris = sorted(canonical(t) for m in parts.values() for t in m.triangles)
    return hashlib.sha256(np.asarray(tris, dtype="<f8").tobytes()).hexdigest()


def room_geometry(room):
    floor = room["C001"]
    top_z = floor.bounds[1, 2]
    top = np.max(np.abs(floor.triangles[:, :, 2] - top_z), axis=1) < 1e-8
    floor_shape = projection(floor.triangles[top])
    walls = {}
    doors = {}
    for name in ("C002", "C003", "C004"):
        wall = room[name]
        walls[name] = projection(wall.triangles)
        bottom = projection(wall.triangles[bottoms(wall)])
        slabs = [bottom] if bottom.geom_type == "Polygon" else list(bottom.geoms)
        tangent = int(np.argmax(np.ptp(wall.bounds[:, :2], axis=0)))
        normal = 1 - tangent
        near = min(wall.bounds[:, normal], key=lambda v: abs(v - floor_shape.centroid.coords[0][normal]))
        slabs = sorted((s.bounds[tangent], s.bounds[tangent + 2]) for s in slabs)
        for j, ((_, a), (b, _)) in enumerate(zip(slabs, slabs[1:])):
            if b - a > 1e-8:
                points = [[0., 0.], [0., 0.]]
                for p, t in zip(points, (a, b)):
                    p[tangent], p[normal] = t, near
                doors[f"{name}/opening-{j+1}"] = LineString(points)
    return floor_shape, top_z, walls, doors


class Scene:
    def __init__(self, path, room):
        chair = meshes(path)
        self.chair_hash = triangles_signature(chair)
        self.triangles = sum(len(m.faces) for m in chair.values())
        self.nodes = list(chair)
        self.floor, self.floor_z, self.walls, self.doors = room
        self.foot_z, self.pads = feet(chair)
        self.outline = projection(np.concatenate([m.triangles for m in chair.values()]))
        a, b, c, d = self.outline.bounds
        self.center = np.array([(a+c)/2, (b+d)/2])
        self.axes_origin = np.asarray(self.floor.bounds[:2])

    def candidate(self, target):
        delta = self.axes_origin + target - self.center
        return Candidate(self, target, delta)


class Candidate:
    def __init__(self, scene, target, delta):
        self.scene = scene
        self.target = list(target)
        self.delta = delta
        self.outline = translate(scene.outline, *delta)

    def identity(self):
        return {"furniture_count": 1, "node_names": self.scene.nodes,
                "source_and_instance_mesh_sha256": self.scene.chair_hash,
                "face_count": self.scene.triangles, "rotation_from_source": np.eye(3).tolist()}

    def placement(self):
        a, b, c, d = self.outline.bounds
        measured = np.array([(a+c)/2, (b+d)/2]) - self.scene.axes_origin
        return {"requested_from_left_front_m": self.target, "measured_from_left_front_m": measured.tolist(),
                "translation_xy_m": self.delta.tolist(), "travel_m": float(np.linalg.norm(self.delta))}

    def footprint(self):
        return {"projected_area_m2": self.outline.area,
                "outside_floor_m2": self.outline.difference(self.scene.floor).area,
                "floor_covers_entire_projection": self.scene.floor.covers(self.outline)}

    def walls(self):
        return {n: {"xy_projection_clearance_lower_bound_m": self.outline.distance(w)}
                for n, w in self.scene.walls.items()}

    def doors(self):
        result = {}
        for name, line in self.scene.doors.items():
            a, b = nearest_points(self.outline.boundary, line)
            result[name] = {"door_bottom_xy_m": list(map(list, line.coords)),
                            "nearest_chair_door_xy_m": [list(a.coords[0]), list(b.coords[0])],
                            "distance_m": self.outline.boundary.distance(line)}
        return result

    def supports(self):
        result = []
        for pad, refs in self.scene.pads:
            foot = translate(pad, *self.delta)
            result.append({"bottom_triangles": refs, "gap_m": self.scene.foot_z-self.scene.floor_z,
                           "pad_area_m2": foot.area, "contact_with_floor_m2": foot.intersection(self.scene.floor).area,
                           "center_xy_m": list(foot.centroid.coords[0])})
        return result


def wire(x):
    return json.dumps(x, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def run_path(scene, mode, targets):
    evidence = {}
    transferred = calls = 0
    first_evidence = first_complete = None
    start = perf_counter_ns()
    for candidate_id, target in targets.items():
        item = scene.candidate(target)
        evidence[candidate_id] = {}
        groups = [(k,) for k in CHECKS] if mode == "atomic" else [CHECKS]
        for group in groups:
            request = wire({"candidate": candidate_id, "requested": group})
            args = json.loads(request)
            measured = {key: getattr(item, key)() for key in args["requested"]}
            receipt = wire({"candidate": args["candidate"], "observations": measured})
            evidence[candidate_id].update(json.loads(receipt)["observations"])
            transferred += len(request) + len(receipt)
            calls += 1
            if first_evidence is None:
                first_evidence = (perf_counter_ns() - start) / 1e6
        if first_complete is None:
            first_complete = (perf_counter_ns() - start) / 1e6
    return evidence, {"calls": calls, "wire_bytes": transferred, "kernel_checks": len(CHECKS)*len(targets),
                      "first_evidence_ms": first_evidence, "first_complete_candidate_ms": first_complete,
                      "total_ms": (perf_counter_ns() - start) / 1e6}


def assess(item):
    reasons = []
    if item["identity"]["furniture_count"] < 1 or not np.array_equal(item["identity"]["rotation_from_source"], np.eye(3)):
        reasons.append("identity")
    loc = item["placement"]
    if max(abs(np.subtract(loc["requested_from_left_front_m"], loc["measured_from_left_front_m"]))) > .001:
        reasons.append("placement")
    if not item["footprint"]["floor_covers_entire_projection"]:
        reasons.append("footprint")
    if any(v["xy_projection_clearance_lower_bound_m"] <= 0 for v in item["walls"].values()):
        reasons.append("unresolved_wall_clearance")
    if not item["doors"] or any(v["distance_m"] < 1 for v in item["doors"].values()):
        reasons.append("door")
    if len(item["supports"]) != 4 or any(abs(s["gap_m"]) > 1e-8 or
            abs(s["contact_with_floor_m2"] - s["pad_area_m2"]) > 1e-10 for s in item["supports"]):
        reasons.append("supports")
    return reasons


def save(name, data):
    (HERE/name).write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)+"\n", encoding="utf8")


def main(repeats):
    files = ROOT / "result/task05/模型"
    chair_path, room_path = files / "C-chair.glb", files / "C-room-without-chair.glb"
    variant_path = HERE / "split-chair.glb"
    split_faces = split_chair(chair_path, variant_path)
    room = room_geometry(meshes(room_path))
    scenes = {"original": Scene(chair_path, room), "split": Scene(variant_path, room)}
    assert scenes["original"].chair_hash == scenes["split"].chair_hash
    assert len(split_faces) == 5 and sum(split_faces.values()) == 176
    primary = {name:run_path(scene,"grouped",TARGETS)[0] for name,scene in scenes.items()}
    save("evidence.json", primary)
    result = {"repeats": repeats, "versions": {"python":platform.python_version(), "shapely":shapely.__version__,
              "trimesh":trimesh.__version__, "numpy":np.__version__}, "split_faces":split_faces, "runs":{}}
    for name, scene in scenes.items():
        rows = {"atomic":[], "grouped":[]}
        for rep in range(repeats):
            for mode in (("atomic","grouped") if rep%2 == 0 else ("grouped","atomic")):
                actual, stats = run_path(scene,mode,TARGETS)
                assert actual == primary[name]
                rows[mode].append(stats)
        summary = {}
        for mode, records in rows.items():
            summary[mode] = {k:{"p50":float(np.median([r[k] for r in records])),
                                "p95":float(np.percentile([r[k] for r in records],95))}
                             for k in records[0] if k.endswith("_ms")}
            summary[mode].update({k:records[0][k] for k in ("calls","kernel_checks","wire_bytes")})
        expected_reasons = {"P1":["door"],"P2":[],"P3":[]}
        decisions = {k:assess(v) for k,v in primary[name].items()}
        assert decisions == expected_reasons
        # Independent rectangle-to-segment analytic distances for the three archived poses (rounded inputs).
        reference_distances = [0.47,1.37,float(np.hypot(.97,.70))]
        actual_distances = [next(iter(i["doors"].values()))["distance_m"] for i in primary[name].values()]
        assert np.allclose(actual_distances,reference_distances,atol=1e-6,rtol=0)
        winner = min((k for k,v in decisions.items() if not v),key=lambda k:primary[name][k]["placement"]["travel_m"])
        assert winner=="P2"
        doors = list(scene.doors.values())
        assert len(doors)==1
        door_x = doors[0].coords[0][0]
        delta = door_x+1.-scene.outline.bounds[0]
        edges = {}
        for additional in (-.002,0.,.002):
            offset = np.array([delta+additional,0.])
            target = scene.center+offset-scene.axes_origin
            item = Candidate(scene,target,offset)
            record = {k:getattr(item,k)() for k in CHECKS}
            value = next(iter(record["doors"].values()))["distance_m"]
            assert abs(value-(1.+additional))<1e-12
            assert assess(record)==(["door"] if additional<0 else [])
            edges[str(additional)] = {"distance_m":value,"exclusions":assess(record)}
        result["runs"][name] = {"summary":summary,"excluding_constraints":decisions,"winner":winner,
                                "door_distances_m":actual_distances,"edge_cases":edges}
    save("results.json", result)
    print(json.dumps(result["runs"], indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--repeats",type=int,default=31)
    opts = parser.parse_args()
    if opts.repeats < 1:
        parser.error("--repeats must be positive")
    main(opts.repeats)
