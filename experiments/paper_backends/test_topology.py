from fractions import Fraction
from itertools import product
from random import Random

import pytest

from experiments.paper_backends.topology import VoxelDAG, trace_segment


def tree():
    # The first two octants have identical descendants. The third differs by one face ID.
    nodes = [{"depth": 0, "morton": 0, "child_mask": 7}]
    for coarse in range(3):
        nodes.append({"depth": 1, "morton": coarse, "child_mask": 7})
        for octant, state in enumerate(("boundary", "unknown", "solid")):
            node = {"depth": 2, "morton": coarse * 8 + octant, "state": state}
            if octant == 0:
                node["surface_refs"] = [2, 9 + (coarse == 2)]
            nodes.append(node)
    return {"origin_m": [-2, 1, 3], "root_size_m": 2, "max_depth": 2,
            "default_leaf_state": "unknown", "nodes": nodes}


def test_all_stored_addresses_and_shared_descendants():
    source = tree()
    dag = VoxelDAG(source)
    rows = {(n["depth"], n["morton"]): {k: v for k, v in n.items() if k not in ("depth", "morton")}
            for n in source["nodes"]}
    for depth in range(3):
        for morton in range(8 ** depth):
            assert dag.read(depth, morton) == rows.get((depth, morton))
    assert dag.stats()["unique_nodes"] == 7
    assert dag.stats()["logical_nodes"] == 13
    dag.read(2, 0)["surface_refs"].clear()
    assert dag.read(2, 8)["surface_refs"] == [2, 9]
    assert dag.read(2, 16)["surface_refs"] == [2, 10]


def oracle(source, a, b):
    # Intersect all finest axis planes, then classify an interior midpoint of every interval
    # by enumerating explicit node boxes. Adjacent intervals in the same logical leaf coalesce.
    a, b = list(map(Fraction, a)), list(map(Fraction, b))
    direction = [y - x for x, y in zip(a, b)]
    depth = source["max_depth"]
    pitch = Fraction(source["root_size_m"], 1 << depth)
    ticks = {Fraction(0), Fraction(1)}
    for k, d in enumerate(direction):
        if d:
            for i in range((1 << depth) + 1):
                t = (source["origin_m"][k] + i * pitch - a[k]) / d
                if 0 < t < 1:
                    ticks.add(t)
    ticks = sorted(ticks)
    rows = {(r["depth"], r["morton"]): r for r in source["nodes"]}
    runs = []
    for t, u in zip(ticks, ticks[1:]):
        p = [x + d * (t + u) / 2 - lo for x, d, lo in zip(a, direction, source["origin_m"])]
        if not any(direction) or not all(0 <= x < source["root_size_m"] for x in p):
            continue
        code = 0
        for level in range(depth + 1):
            row = rows.get((level, code))
            if row is None or "state" in row:
                break
            width = Fraction(source["root_size_m"], 2 ** (level + 1))
            bits = [int(x // width) % 2 for x in p]
            code = code * 8 + bits[0] + 2 * bits[1] + 4 * bits[2]
        tag = (level, code, row is not None, row["state"] if row else source["default_leaf_state"],
               tuple(row.get("surface_refs", ())) if row else ())
        if runs and runs[-1][2] == tag:
            runs[-1] = (runs[-1][0], u, tag)
        else:
            runs.append((t, u, tag))
    return runs


def test_segment_exact_intervals_and_first_hits():
    source = tree()
    dag = VoxelDAG(source)
    lo = source["origin_m"]
    points = list(product(*[(x - 1, x, x + 1, x + 2, x + 3) for x in lo]))
    rng = Random(312)
    cases = [(rng.choice(points), rng.choice(points)) for _ in range(200)]
    cases += [([rng.uniform(x - 1, x + 3) for x in lo], [rng.uniform(x - 1, x + 3) for x in lo])
              for _ in range(100)]
    cases += [(lo, lo), (lo, [0, 3, 5]), ([0, 3, 5], lo), ([-3, 3, 3], [1, 3, 3]),
              ([-3, 2, 3], [-2, 1, 3])]
    for a, b in cases:
        measured = trace_segment(dag, a, b)
        intervals = measured["intervals"]
        assert [(Fraction(r["t_enter"]), Fraction(r["t_exit"]),
                 (r["depth"], r["morton"], r["stored"], r["state"], tuple(r.get("surface_refs", ()))))
                for r in intervals] == oracle(source, a, b)
        assert measured["first_possible"] == next((r for r in intervals if r["state"] != "empty"), None)
        assert measured["first_solid"] == next((r for r in intervals if r["state"] == "solid"), None)


@pytest.mark.parametrize("a", ([[1]], [True, 1, 1], [float("nan"), 1, 3], [1, float("inf"), 2]))
def test_malformed_endpoint(a):
    with pytest.raises(ValueError):
        trace_segment(VoxelDAG(tree()), a, (1, 2, 3))
