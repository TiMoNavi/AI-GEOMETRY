"""Compare finest-grid DDA with exact dyadic-leaf skipping on archived occupancy."""

from collections import Counter
from contextlib import closing
from fractions import Fraction
from hashlib import sha256
from math import lcm
from pathlib import Path
from random import Random
from statistics import median
from time import perf_counter
import json
import platform
import sqlite3
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))
from angrid.persistence.store import BranchStore
from angrid.geometry.assets.voxel_assets import _decode_morton

STATES = ("empty", "solid", "boundary", "unknown")


def hierarchy(tree):
    return {(r["depth"], r["morton"]): (-(r["child_mask"]) if "child_mask" in r else STATES.index(r["state"]))
            for r in tree["nodes"]}


def dense_grid(tree):
    n = 1 << tree["max_depth"]
    dense = bytearray([STATES.index(tree["default_leaf_state"])]) * n**3
    for r in tree["nodes"]:
        if "state" not in r:
            continue
        width = n >> r["depth"]
        x, y, z = (i * width for i in _decode_morton(r["morton"], r["depth"]))
        line = bytes([STATES.index(r["state"])]) * width
        for i in range(x, x + width):
            for j in range(y, y + width):
                offset = (i * n + j) * n + z
                dense[offset:offset + width] = line
    return dense


def leaf_at(records, maximum_depth, default, cell):
    code = 0
    for depth in range(maximum_depth + 1):
        node = records[depth, code]
        width = 1 << (maximum_depth - depth)
        if node >= 0:
            return node, width
        octant = sum(bool(value & (width >> 1)) << axis for axis, value in enumerate(cell))
        if not ((-node) & (1 << octant)):
            return default, width >> 1
        code = 8 * code + octant
    raise ValueError("unterminated tree")


def setup(n, ray):
    origin, direction, length8 = ray
    # Origins and segment duration are eighths. Each cube-face crossing gets an integer tick.
    mult = lcm(*(abs(v) for v in direction if v))
    scale = 8 * mult
    start = tuple(v * mult for v in origin)
    enter, exit_ = 0, length8 * mult
    for o, d in zip(start, direction):
        if d:
            endpoints = sorted((-o // d, (n * scale - o) // d))
            enter, exit_ = max(enter, endpoints[0]), min(exit_, endpoints[1])
        elif not 0 <= o < n * scale:
            return None
    if enter >= exit_:
        return None
    return start, direction, scale, enter, exit_


def forward_cell(start, direction, scale, tick):
    # The position immediately after entry chooses the lower cell for negative motion on a face.
    return [(o + d * tick - (d < 0)) // scale for o, d in zip(start, direction)]


def samples_fine(geometry, fetch):
    if geometry is None:
        return
    start, direction, scale, tick, end = geometry
    cell = forward_cell(start, direction, scale, tick)
    delta = [scale // abs(d) if d else 0 for d in direction]
    upcoming = [(((i + (d > 0)) * scale - o) // d) if d else end
                for i, o, d in zip(cell, start, direction)]
    while tick < end:
        stop = min(end, *upcoming)
        yield tick, stop, fetch(cell)
        tick = stop
        if tick == end:
            return
        for axis, d in enumerate(direction):
            if upcoming[axis] == tick:
                cell[axis] += 1 if d > 0 else -1
                upcoming[axis] += delta[axis]


def samples_leaves(geometry, resolve):
    if geometry is None:
        return
    start, direction, scale, tick, end = geometry
    while tick < end:
        cell = forward_cell(start, direction, scale, tick)
        state, width = resolve(cell)
        stop = end
        for i, o, d in zip(cell, start, direction):
            if d:
                wall = (i // width + (d > 0)) * width
                stop = min(stop, (wall * scale - o) // d)
        assert stop > tick
        yield tick, stop, state
        tick = stop


def oracle(n, dense, ray):
    # Independently intersect the segment with *all* finest lattice planes.
    origin, direction, length8 = ray
    events = {Fraction(0), Fraction(length8, 8)}
    for o8, d in zip(origin, direction):
        if d:
            events.update(t for w in range(n + 1) if 0 <= (t := Fraction(8*w - o8, 8*d)) <= Fraction(length8, 8))
    events = sorted(events)
    runs = []
    scale = 8 * lcm(*(abs(v) for v in direction if v))
    for a, b in zip(events, events[1:]):
        mid = (a + b) / 2
        cell = [(Fraction(o, 8) + d * mid).__floor__() for o, d in zip(origin, direction)]
        if all(0 <= c < n for c in cell):
            x, y, z = cell
            runs.append((int(a * scale), int(b * scale), dense[(x * n + y) * n + z]))
    return coalesce(runs)


def coalesce(records):
    runs = []
    for a, b, state in records:
        assert b > a
        if runs and runs[-1][1:] == (a, state):
            runs[-1] = (runs[-1][0], b, state)
        else:
            runs.append((a, b, state))
    return runs


def first_hits(records):
    possible = solid = None
    steps = 0
    for t, _, state in records:
        steps += 1
        if state and possible is None:
            possible = (t, state)
        if state == 1:
            solid = t
            break
    return (possible, solid), steps


def rays(n):
    rng = Random(181 + n)
    axis, diagonal = [], []
    for index in range(48):
        direction = [0, 0, 0]
        axis_id = index % 3
        sign = 1 if index % 2 else -1
        direction[axis_id] = sign
        origin = [rng.randrange(8*n) for _ in range(3)]
        origin[axis_id] = -8 if sign == 1 else (n+1)*8
        axis.append((origin, direction, 8*(n+2)))
        direction = [rng.choice([-3, -2, -1, 1, 2, 3]) for _ in range(3)]
        origin = [8 * rng.randrange(n//4, 3*n//4) - direction[i] * (4*n) for i in range(3)]
        diagonal.append((origin, direction, 8*n))
    ties = [
        ((0,0,0), (1,1,1), 8*n), ((8*n,8*n,8*n), (-1,-1,-1), 8*n),
        ((0,8*n,0), (1,0,0), 8*n), ((0,0,0), (1,0,0), 8*n),
        ((-8,8,0), (1,-1,0), 8*n), ((8*n,8*n,8*n), (1,1,1), 8*n),
        ((4*n,4*n,4*n), (-1,0,0), 3), ((-1,0,0), (1,0,0), 1),
    ]
    return {"axis": axis, "oblique": diagonal, "edge_controls": ties}


def duration(fn):
    start = perf_counter()
    value = fn()
    return value, (perf_counter() - start) * 1000


def trial(tree):
    maximum_depth = tree["max_depth"]
    n = 1 << maximum_depth
    default = STATES.index(tree["default_leaf_state"])
    records, tree_ms = duration(lambda: hierarchy(tree))
    dense, dense_ms = duration(lambda: dense_grid(tree))
    def lookup(c):
        return leaf_at(records, maximum_depth, default, c)
    def dense_at(c):
        return dense[(c[0] * n + c[1]) * n + c[2]]
    methods = {"finest_dense": lambda ray: samples_fine(setup(n,ray), dense_at),
               "finest_tree": lambda ray: samples_fine(setup(n,ray), lambda c: lookup(c)[0]),
               "leaf_skip_tree": lambda ray: samples_leaves(setup(n,ray), lookup)}
    workloads = {}
    for name, batch in rays(n).items():
        correct = [oracle(n, dense, ray) for ray in batch]
        answers = [first_hits(runs)[0] for runs in correct]
        for i, ray in enumerate(batch):
            for generate in methods.values():
                assert coalesce(generate(ray)) == correct[i]
        costs = {method: [] for method in methods}
        steps = {}
        for repeat in range(7):
            order = list(methods)[repeat % 3:] + list(methods)[:repeat % 3]
            for method in order:
                hits, elapsed = duration(lambda: [first_hits(methods[method](ray)) for ray in batch])
                assert [v for v,_ in hits] == answers
                steps[method] = sum(k for _, k in hits)
                costs[method].append(elapsed)
        workloads[name] = {"rays": len(batch), "state_runs_verified": sum(map(len, correct)), "steps": steps,
                           "possible_first": dict(Counter("miss" if p is None else STATES[p[1]] for p,_ in answers)),
                           "solid_hits": sum(s is not None for _,s in answers),
                           "p50_ms": {k: median(v) for k,v in costs.items()}, "ms": costs}
    return {"side": n, "nodes": len(records), "default": STATES[default],
            "tree_prepare_ms": tree_ms, "dense_prepare_ms": dense_ms, "dense_bytes": len(dense), "workloads": workloads}


def checkerboard(depth=4):
    nodes = []
    for d in range(depth + 1):
        for m in range(8**d):
            value = ({"child_mask": 255} if d < depth else
                     {"state": ("empty", "boundary")[sum(_decode_morton(m, d)) % 2]})
            nodes.append({"depth": d, "morton": m, **value})
    return {"max_depth": depth, "default_leaf_state": "empty", "nodes": nodes}


def main():
    report = {"python": platform.python_version(), "platform": platform.platform(), "parts": {}, "archives": {}}
    for task in ("task07", "task09"):
        path = ROOT / "result" / task / "project.angrid"
        report["archives"][task] = sha256(path.read_bytes()).hexdigest()
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as src, closing(BranchStore()) as store:
            src.backup(store.db)
            for ref, part in store.db.execute("SELECT asset_ref,part_id FROM octree_parts ORDER BY id").fetchall():
                asset = store.get_asset(ref)
                tree = next(p["octree"] for p in asset["parts"] if p["part_id"] == part)
                report["parts"][part] = trial(tree)
    report["parts"]["checkerboard_control"] = trial(checkerboard())
    (HERE / "results.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
