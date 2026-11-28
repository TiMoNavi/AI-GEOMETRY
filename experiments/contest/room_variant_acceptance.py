"""Prepare a seeded, grid-native room blind trial for Q04/Q05/Q09 subquestions.

Run `python -m experiments.contest.room_variant_acceptance prepare DIRECTORY --seed N`.
Give the observer only DIRECTORY/public. Freeze the prediction file's SHA-256,
then run the same module with `score DIRECTORY PREDICTION --sha256 DIGEST`.
The seven unlabeled instances are presegmented. The independent scorer uses the
authoring boxes and a planar polygon union. It never consults an AnGrid query.
"""

import argparse
import json
import math
import random
from contextlib import closing
from hashlib import sha256
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from zlib import compress

from shapely import union_all
from shapely.geometry import LineString, box

from angrid.application.session import Session
from angrid.core.world import new_world
from angrid.geometry.assets.voxel_assets import (
    _asset_digest,
    _CellSet,
    _make_octree,
    validate_voxel_asset,
)
from angrid.persistence.document_format import default_document

from .contest_door_clearance import call

PITCH = 0.125
CASES = ("base", "v1", "v2", "v3", "v4")
WALLS = ("door_wall", "window_wall", "picture_wall")
TOLERANCE_M = 0.005


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def dump(path, value):
    path.write_text(json.dumps(value, indent=2, allow_nan=False), encoding="utf8")


def layout(rng):
    w, d, h = rng.randint(36, 44), rng.randint(30, 39), rng.randint(23, 27)
    gate_y, gate_width, gate_height = rng.randint(5, 10), rng.randint(8, 10), rng.randint(16, 18)
    win_x, win_z = rng.randint(8, 14), rng.randint(7, 11)
    win_w, win_h = rng.randint(9, 13), rng.randint(7, 10)
    art_y, art_z = rng.randint(10, 15), rng.randint(8, 12)
    leg_gap = rng.choice((4, 6))
    seat_z = rng.randint(4, 6)
    # Axis-aligned boxes in integer grid units, stored as (lower XYZ, upper XYZ).
    pieces = {
        "floor": [(0, 0, -2, w, d, 0)],
        "door_wall": [
            (-2, 0, 0, 0, gate_y, h),
            (-2, gate_y + gate_width, 0, 0, d, h),
            (-2, gate_y, gate_height, 0, gate_y + gate_width, h),
        ],
        "window_wall": [
            (0, d, 0, win_x, d + 2, h),
            (win_x + win_w, d, 0, w, d + 2, h),
            (win_x, d, 0, win_x + win_w, d + 2, win_z),
            (win_x, d, win_z + win_h, win_x + win_w, d + 2, h),
        ],
        "window": [
            (win_x, d, win_z, win_x + 1, d + 2, win_z + win_h),
            (win_x + win_w - 1, d, win_z, win_x + win_w, d + 2, win_z + win_h),
            (win_x + 1, d, win_z, win_x + win_w - 1, d + 2, win_z + 1),
            (win_x + 1, d, win_z + win_h - 1, win_x + win_w - 1, d + 2, win_z + win_h),
        ],
        "picture_wall": [(w, 0, 0, w + 2, d, h)],
        "picture": [(w - 1, art_y, art_z, w, art_y + 8, art_z + 7)],
        "furniture": [
            (0, 0, seat_z, leg_gap, leg_gap, seat_z + 1),
            (0, leg_gap - 1, seat_z + 1, leg_gap, leg_gap, seat_z + 5),
        ],
    }
    pieces["furniture"] += [(x, y, 0, x + 1, y + 1, seat_z) for x, y in product((0, leg_gap - 1), repeat=2)]
    middle_y = gate_y + (gate_width - leg_gap) // 2
    placements = [
        (rng.randint(8, 11), middle_y),
        (rng.randint(16, 20), middle_y + 4),
        (rng.randint(1, 4), middle_y + 2),
        (w - 2, d // 2),
    ]
    rng.shuffle(placements)
    return (
        pieces,
        dict(zip(CASES, [(rng.randint(2, 4), middle_y)] + placements)),
        [(0, gate_y), (0, gate_y + gate_width)],
    )


def transform_xy(point, turns, offset):
    x, y = point
    for _ in range(turns):
        x, y = -y, x
    return x + offset[0], y + offset[1]


def transform_boxes(boxes, turns, offset):
    transformed = []
    for x, y, z, xx, yy, zz in boxes:
        a, b = transform_xy((x, y), turns, offset), transform_xy((xx, yy), turns, offset)
        transformed.append((min(a[0], b[0]), min(a[1], b[1]), z, max(a[0], b[0]), max(a[1], b[1]), zz))
    return transformed


def xyz_offset(boxes, offset):
    return [tuple(v + offset[i % 3] for i, v in enumerate(b)) for b in boxes]


def cell_asset(boxes):
    """Author exact local cubes, with the anonymous grid itself as the asset's source."""
    anchor = [min(b[i] for b in boxes) for i in range(3)]
    local = xyz_offset(boxes, [-x for x in anchor])
    cells = {p for x, y, z, xx, yy, zz in local for p in product(range(x, xx), range(y, yy), range(z, zz))}
    body = compress(canonical({"pitch_m": PITCH, "cells": sorted(cells)}))
    blob = "sha256:" + sha256(body).hexdigest()
    tree = _make_octree(_CellSet(cells, (), None), PITCH, [0, 0, 0], closed=True)
    bounds = {"min": [0.0, 0.0, 0.0], "max": [max(b[i] for b in local) * PITCH for i in (3, 4, 5)]}
    asset = {
        "asset_format": 2,
        "kind": "voxel_octree",
        "unit": "m",
        "up_axis": "Z",
        "voxel_size_m": PITCH,
        "finest_cell_size_m": PITCH,
        "bounds_m": bounds,
        "voxel_bounds_m": bounds,
        "source": {"format": "explicit_cube_union"},
        "source_blob_ref": blob,
        "parts": [
            {
                "part_id": "p",
                "bounds_m": bounds,
                "octree": tree,
                "triangle_count": 0,
                "closed_mesh": None,
                "occupancy_semantics": "bounded_material",
            }
        ],
    }
    asset["asset_ref"] = _asset_digest(asset)
    return validate_voxel_asset(asset), body, anchor


def independent_answers(boxes, gate, delta):
    def footprint(role):
        return union_all([box(b[0] * PITCH, b[1] * PITCH, b[3] * PITCH, b[4] * PITCH) for b in boxes[role]])

    furniture = footprint("furniture")
    contained = footprint("floor").covers(furniture)
    overlap = any(
        all(max(a[i], b[i]) < min(a[i + 3], b[i + 3]) for i in range(3))
        for a in boxes["furniture"]
        for role in WALLS
        for b in boxes[role]
    )
    distance = furniture.boundary.distance(LineString(gate))
    return {
        "contained": contained,
        "wall_overlap": overlap,
        "door_distance_m": distance,
        "passes": contained and not overlap and distance >= 1.0,
        "displacement_m": math.hypot(*delta) * PITCH,
    }


def prepare(destination, seed):
    destination = Path(destination)
    if destination.exists():
        raise ValueError("prepare requires a new destination directory")
    destination.parent.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    pieces, poses, gate = layout(rng)
    turns = rng.randrange(4)
    origin = rng.randint(-32, 32), rng.randint(-32, 32)
    gate = [[n * PITCH for n in transform_xy(p, turns, origin)] for p in gate]
    order = list(pieces)
    rng.shuffle(order)
    labels = dict(zip(order, (f"e{n:04d}" for n in rng.sample(range(1000, 10000), len(order)))))
    geometry = {role: transform_boxes(pieces[role], turns, origin) for role in order}
    assets = {role: cell_asset(geometry[role]) for role in order}
    roles = dict(labels)
    roles["walls"] = [labels[r] for r in WALLS]
    answers = {}
    with TemporaryDirectory(dir=destination.parent) as scratch:
        stage = Path(scratch) / "dataset"
        public, private = stage / "public", stage / "reference"
        public.mkdir(parents=True)
        private.mkdir()
        identity = {}
        for case, pose in poses.items():
            xy = transform_xy(pose, turns, (0, 0))
            delta = (*xy, 0)
            case_boxes = {**geometry, "furniture": xyz_offset(geometry["furniture"], delta)}
            answers[case] = independent_answers(
                case_boxes, gate, [pose[i] - poses["base"][i] for i in (0, 1)]
            )
            scene = []
            with closing(Session(new_world(), db_path=public / f"{case}.angrid")) as session:
                with session.locked_store() as store, store.atomic():
                    default_document(store)
                    for asset, body, _ in assets.values():
                        store.put_geometry_blob(asset["source_blob_ref"], body)
                        store.put_asset(asset["asset_ref"], asset)
                for role in order:
                    asset, _, anchor = assets[role]
                    pos = [
                        (v + (delta[i] if role == "furniture" else 0)) * PITCH for i, v in enumerate(anchor)
                    ]
                    call(
                        session,
                        "instantiate_geometry_asset",
                        entity_id=labels[role],
                        asset_ref=asset["asset_ref"],
                        translation_m=pos,
                        base_version=session.world["version"],
                    )
                    scene.append((labels[role], asset["asset_ref"], pos))
            identity[case] = sha256(canonical(scene)).hexdigest()
        passing = [c for c in CASES[1:] if answers[c]["passes"]]
        assert len(passing) >= 2 and len(passing) < len(CASES) - 1
        best = min(passing, key=lambda c: answers[c]["displacement_m"])
        dump(
            private / "key.json",
            {
                "seed": seed,
                "scene_digests": identity,
                "roles": roles,
                "gate_xy_m": gate,
                "cases": answers,
                "best": best,
                "project_sha256": {
                    c: sha256((public / f"{c}.angrid").read_bytes()).hexdigest() for c in CASES
                },
            },
        )
        task = {
            "cases": list(CASES),
            "units": "world metres, Z up",
            "numeric_tolerance_m": TOLERANCE_M,
            "input": "Five independent projects of the same unlabeled room; base is the initial pose.",
            "geometry": "The input solids are unions of exact cubes. Identify the assigned part instances from geometry.",
            "roles": "Return entity IDs for floor, walls (all three), door_wall, furniture, window, window_wall, picture, picture_wall.",
            "gate_xy_m": "Return the two world XY endpoints of the door opening at the interior wall face on floor level.",
            "rules": "One furniture instance, complete footprint inside floor, no positive-volume intersection with any wall, distance from full footprint boundary to finite gate segment at least 1.0 m. Boundary contact is allowed.",
            "cases_output": "For every case return contained, wall_overlap, door_distance_m, passes and displacement_m (world XY from base).",
            "best": "Return the candidate other than base with smallest displacement among those passing every rule.",
            "submission": {
                "roles": {
                    "floor": "ID",
                    "walls": ["ID", "ID", "ID"],
                    "door_wall": "ID",
                    "furniture": "ID",
                    "window": "ID",
                    "window_wall": "ID",
                    "picture": "ID",
                    "picture_wall": "ID",
                },
                "gate_xy_m": [["x", "y"], ["x", "y"]],
                "cases": {
                    c: {
                        "contained": "boolean",
                        "wall_overlap": "boolean",
                        "door_distance_m": "number",
                        "passes": "boolean",
                        "displacement_m": "number",
                    }
                    for c in CASES
                },
                "best": "v#",
            },
        }
        dump(public / "task.json", task)
        stage.rename(destination)


def score(destination, prediction, digest):
    raw = prediction.read_bytes()
    if sha256(raw).hexdigest() != digest:
        raise ValueError("prediction differs from its frozen SHA-256")
    key = json.loads((destination / "reference/key.json").read_bytes())
    for case, expected in key["project_sha256"].items():
        if sha256((destination / "public" / f"{case}.angrid").read_bytes()).hexdigest() != expected:
            raise ValueError(f"project changed since preparation: {case}")
    actual = json.loads(raw)
    if not isinstance(actual, dict):
        raise TypeError("prediction must be a JSON object")

    def near(x, y):
        return type(x) in (int, float) and y - TOLERANCE_M <= x <= y + TOLERANCE_M

    role_rows = {}
    roles = actual.get("roles")
    roles = roles if isinstance(roles, dict) else {}
    for role, value in key["roles"].items():
        if role == "walls":
            ids = roles.get(role)
            role_rows[role] = (
                isinstance(ids, list)
                and len(ids) == 3
                and all(isinstance(i, str) for i in ids)
                and set(ids) == set(value)
            )
        else:
            role_rows[role] = roles.get(role) == value
    gate = actual.get("gate_xy_m")
    valid_gate = (
        isinstance(gate, list) and len(gate) == 2 and all(isinstance(p, list) and len(p) == 2 for p in gate)
    )
    gate_ok = valid_gate and any(
        all(near(x, y) for a, b in zip(gate, perm) for x, y in zip(a, b))
        for perm in (key["gate_xy_m"], list(reversed(key["gate_xy_m"])))
    )
    case_rows = {}
    placements = actual.get("cases")
    for case, values in key["cases"].items():
        submitted = placements.get(case) if isinstance(placements, dict) else None
        submitted = submitted if isinstance(submitted, dict) else {}
        case_rows[case] = {
            k: (submitted.get(k) is v if type(v) is bool else near(submitted.get(k), v))
            for k, v in values.items()
        }
    best_ok = actual.get("best") == key["best"]
    checks = [
        *role_rows.values(),
        gate_ok,
        best_ok,
        *(c for row in case_rows.values() for c in row.values()),
    ]
    return {
        "prediction_sha256": digest,
        "correct": sum(checks),
        "total": len(checks),
        "passed": all(checks),
        "role_checks": role_rows,
        "gate_check": gate_ok,
        "case_checks": case_rows,
        "best_check": best_ok,
        "reference": {k: key[k] for k in ("gate_xy_m", "cases", "best")},
        "scene_digests": key["scene_digests"],
    }


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="command", required=True)
    gen = commands.add_parser("prepare")
    gen.add_argument("destination", type=Path)
    gen.add_argument("--seed", type=int, required=True)
    review = commands.add_parser("score")
    review.add_argument("destination", type=Path)
    review.add_argument("prediction", type=Path)
    review.add_argument("--sha256", required=True)
    args = cli.parse_args()
    if args.command == "prepare":
        prepare(args.destination, args.seed)
        print(args.destination / "public")
    else:
        report = score(args.destination, args.prediction, args.sha256)
        print(json.dumps(report, indent=2))
        raise SystemExit(0 if report["passed"] else 1)


if __name__ == "__main__":
    main()
