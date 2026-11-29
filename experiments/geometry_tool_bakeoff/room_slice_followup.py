"""Q09: compare fixed and Jev-directed local host-wall slices on three anonymous regions."""

import argparse
from contextlib import ExitStack, closing
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from time import perf_counter

import numpy as np
import trimesh

from angrid.application.session import Session
from angrid.core.world import new_world
from angrid.geometry.io.glb_voxelization import voxelize_glb
from experiments.jev_gateway.run import save
from experiments.jev_recursive.fixture import SOURCE
from .rank import Recording


HERE = Path(__file__).resolve().parent
PITCH = .05
ROUTES = {"lower_center": "Across the frame center at 0.30 m, with neighboring host-wall control.",
          "upper_repeat": "Across the frame center at 1.64 m, with neighboring host-wall control.",
          "lower_neighbor": "Only through adjacent host wall at 0.30 m, away from the candidate."}
ROLES = {"door": "Floor-reaching opening consistent with a door.",
         "window": "Elevated wall opening consistent with a window.",
         "frame": "Wall remains continuous behind the decorative frame.",
         "unknown": "The supplied measurements do not distinguish the alternatives."}
INSTRUCTIONS = ("Three prelocalized rectangular candidates, each with its isolated host wall. Furniture, trim, "
                "glazing, the door leaf and frame panels are withheld. Canonical horizontal slices read a "
                "strip across the host's entire thickness. # is material, ~ is surface, . is known empty. "
                "A door has an opening at upper and low levels, a window at the upper level with wall below, "
                "and a decorative frame has continuous backing. Require geometric support, allow unknown. "
                "Candidate IDs carry no semantic meaning. Classify candidates independently.")


def prepare():
    """Fixture preparer supplies the host parts and coarse tangent centers. Source roles are scoring-only."""
    source = SOURCE.read_bytes()
    scene = trimesh.load_scene(BytesIO(source), file_type="glb", process=False,
                               merge_primitives=True, skip_materials=True, resolver={})
    walls, truth = {}, {}
    # All public frames have X tangential, Y through the wall and Z up. The same
    # control at X=+1.15 m lies on the host wall, beside all three rectangles.
    for rid, node, tangent, center, role in (
            ("K8", "C002", 1, -1.05, "door"), ("K3", "C004", 1, .12, "frame"),
            ("K6", "C003", 0, 7., "window")):
        transform, name = scene.graph[node]
        mesh = scene.geometry[name].copy()
        mesh.apply_transform(transform)
        xyz = mesh.vertices[:, [0, 2, 1]] * [1, -1, 1]
        normal = 1 - tangent
        ymid = .5 * (xyz[:, normal].min() + xyz[:, normal].max())
        # Keep the axis permutation proper to preserve mesh winding in the canonical frame.
        normal_sign = 1 if tangent == 0 else -1
        x, y, z = xyz[:, tangent] - center, normal_sign * (xyz[:, normal] - ymid), xyz[:, 2]
        local = np.column_stack([x, z, -y])  # GLB is Y up
        anonymous = trimesh.Scene()
        anonymous.add_geometry(trimesh.Trimesh(vertices=local, faces=mesh.faces, process=False),
                               node_name="host", geom_name="host")
        walls[rid] = anonymous.export(file_type="glb")
        truth[rid] = role
    return walls, truth, sha256(source).hexdigest()


class Host:
    def __init__(self, raw, stack):
        start = perf_counter()
        asset = voxelize_glb(raw, PITCH, preserve_origin=True)
        self.asset = asset["asset_ref"]
        part, = asset["parts"]
        self.depth = part["octree"]["max_depth"]
        self.session = stack.enter_context(closing(Session(new_world())))
        with self.session.locked_store() as store, store.atomic():
            store.put_geometry_blob(asset["source_blob_ref"], raw)
            store.put_asset(self.asset, asset)
        self.call("instantiate_geometry_asset", "place", base_version=0, entity_id="anonymous",
                  asset_ref=self.asset, translation_m=[0, 0, 0])
        self.preparation_seconds = perf_counter() - start
        self.receipts = {}

    def call(self, tool, call_id, **args):
        reply = self.session.invoke(tool, args, call_id=call_id, expected_revision=self.session.revision)
        if reply["status"] != "ok" or reply["call_id"] != call_id:
            raise RuntimeError(reply.get("error", reply["status"]))
        return reply["result"]

    def cut(self, probe):
        if probe in self.receipts:
            return self.receipts[probe]["observation"]
        heights = {"initial": 1.60, "lower_center": .30, "upper_repeat": 1.64, "lower_neighbor": .30}
        z = heights[probe]
        # One production traversal contains target and control strips, unless
        # this route explicitly samples only the known neighboring host.
        left = .97 if probe == "lower_neighbor" else -.18
        box = [[left, -.28, z - .01], [1.33, .28, z + .01]]
        start = perf_counter()
        result = self.call("geometry-select-cells", f"probe-{probe}", format="ascii", depth=self.depth,
                           slice_axis="z", slice_m=z, local_box_m=box, max_nodes=10000,
                           selection={"entity_id": "anonymous", "part_id": "host"}, step=1, branch="main")
        seconds = perf_counter() - start
        grid = result["ascii_slice"]
        traversal = result["traversal"]
        if not traversal["complete"] or grid["column_direction"] != "+x" or grid["row_direction"] != "-y":
            raise ValueError("Incomplete or mis-oriented ASCII slice")
        x0, _, _ = grid["first_pixel_center_m"]
        step = grid["cell_size_m"]
        def strip(x):
            col = round((x - x0) / step)
            if not 0 <= col < grid["width"]:
                raise ValueError("Requested strip not covered")
            chars = "".join(row[col] for row in grid["rows"])
            if set(chars) - set(".~#"):
                raise ValueError(f"Insufficient voxel evidence in strip {chars}")
            return chars
        observation = {"height_m": z, "neighbor_across_thickness": strip(1.15)}
        if probe != "lower_neighbor":
            observation["center_across_thickness"] = strip(0)
        self.receipts[probe] = {"tool": "geometry-select-cells", "call_id": f"probe-{probe}",
                                "asset_ref": self.asset, "branch": "main", "step": 1, "box": box,
                                "rows": grid["rows"], "first_pixel_center_m": grid["first_pixel_center_m"],
                                "cell_size_m": step, "seconds": seconds, "node_reads": traversal["node_reads"],
                                "observation": observation}
        return observation


def wall_state(value):
    if value is None:
        return "unknown"
    if not ("#" in value["neighbor_across_thickness"] or "~" in value["neighbor_across_thickness"]):
        return "unknown"
    center = value.get("center_across_thickness", "")
    if "#" in center:
        return "backed"
    if center and set(center) == {"."}:
        return "open"
    return "unknown"


def rule(records):
    upper = wall_state(records[0])
    if upper == "backed":
        return "frame"
    lower = next((wall_state(r) for r in records if r["height_m"] < 1), "unknown")
    return {("open", "backed"): "window", ("open", "open"): "door"}.get((upper, lower), "unknown")


def ask(trial, key, state, criteria, prompt):
    questions = {rid: {"type": "choice", "criteria": criteria, "instructions": f"For {rid}: {prompt}"}
                 for rid in state["candidates"]}
    answers = trial.ask(key, "choice", state, questions)
    if set(answers) != set(questions):
        raise ValueError("Incomplete answer set")
    choices = {}
    for rid, value in answers.items():
        probs = value["probabilities"]
        if (value["type"] != "choice" or value["choice"] not in criteria or set(probs) != set(criteria)
                or not all(type(v) in (float, int) and 0 <= v <= 1 for v in probs.values())):
            raise ValueError("Malformed Choice")
        choices[rid] = value["choice"]
    return choices


def run(trial):
    walls, truth, digest = prepare()
    report = {"source_sha256": digest, "pitch_m": PITCH, "policies": {}}
    with ExitStack() as stack:
        hosts = {rid: Host(raw, stack) for rid, raw in sorted(walls.items())}
        first = {rid: host.cut("initial") for rid, host in hosts.items()}
        def state(records):
            return {"task": INSTRUCTIONS, "candidates": records}
        chosen = ask(trial, "room-slice/next", state({rid: [r] for rid, r in first.items()}), ROUTES,
                     "Select one additional probe most useful for identifying this candidate.")
        for name, routes in (("neighbor_control", dict.fromkeys(hosts, "lower_neighbor")),
                             ("fixed_lower", dict.fromkeys(hosts, "lower_center")), ("jev_directed", chosen)):
            records = {rid: [first[rid], host.cut(routes[rid])] for rid, host in hosts.items()}
            inputs = state(records)
            predictions = ask(trial, f"room-slice/{name}", inputs, ROLES,
                              "Which role does the supplied local host-wall geometry support? "
                              "Choose unknown if the two elevations cannot be distinguished.")
            local = {rid: rule(rows) for rid, rows in records.items()}
            report["policies"][name] = {"followups": routes, "state": inputs, "local": local, "jev": predictions,
                "query_count": 2 * len(hosts),
                "node_reads": sum(host.receipts[r]["node_reads"] for rid, host in hosts.items()
                                  for r in ("initial", routes[rid]))}
        report["evidence"] = {rid: {"setup_seconds": host.preparation_seconds, "calls": host.receipts}
                              for rid, host in hosts.items()}
    report["truth"] = truth
    for case in report["policies"].values():
        case["scores"] = {method: {"correct": sum(case[method][r] == t for r, t in truth.items()),
                                   "unknown": sum(p == "unknown" for p in case[method].values()),
                                   "geometry_supported": sum(case[method][r] == case["local"][r] != "unknown"
                                                             for r in truth)}
                          for method in ("local", "jev")}
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("record", "replay"))
    parser.add_argument("--trace", type=Path, default=HERE / "room-slice-trace.json")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.out and args.out.resolve() == args.trace.resolve():
        parser.error("Use distinct trace and result files")
    report = run(Recording(args.trace, args.mode))
    if args.out:
        save(args.out, report)
    for key, row in report["policies"].items():
        print(key, row["scores"], row["node_reads"])
