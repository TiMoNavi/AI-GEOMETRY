"""Measure same-level subtree sharing while preserving AnGrid's sparse material/evidence semantics."""

from array import array
from bisect import bisect_left
from collections import Counter
from contextlib import closing
from functools import lru_cache
from hashlib import file_digest
import json
from pathlib import Path
import platform
from random import Random
import sqlite3
from statistics import median
import sys
from threading import RLock
from time import perf_counter_ns

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))
from angrid.geometry.assets.voxel_assets import resolve_octree_address
from angrid.persistence.store import BranchStore


STATES = ("branch", "empty", "solid", "boundary", "unknown")
MODES = ("tree_material", "dag_material", "tree_evidence", "dag_evidence", "dag_address_evidence")


class Layout:
    def __init__(self, header, nodes, mode):
        self.default = header["default_leaf_state"]
        self.masks = bytearray()
        self.states = bytearray()
        self.starts = array("I")
        self.links = array("I")
        self.address_faces = mode == "dag_address_evidence"
        self.face_slots = array("Q" if self.address_faces else "I")
        self.face_starts = array("I", [0])
        self.faces = array("I")
        self.shared = mode.startswith("dag")
        self.evidence = mode.endswith("evidence")
        self.depth = header["max_depth"]
        assert self.starts.itemsize == 4
        if self.shared:
            self.root = self.build_shared(nodes)
        else:
            self.root = self.build_plain(nodes)
        if self.address_faces:
            for depth, level in enumerate(nodes):
                for code in sorted(level):
                    refs = level[code].get("surface_refs")
                    if refs:
                        self.face_slots.append((1 << (3 * depth)) + code)
                        self.faces.extend(refs)
                        self.face_starts.append(len(self.faces))

    def append(self, state, mask, start, faces):
        slot = len(self.masks)
        self.masks.append(mask)
        self.states.append(state)
        self.starts.append(start)
        if faces:
            self.face_slots.append(slot)
            self.faces.extend(faces)
            self.face_starts.append(len(self.faces))
        return slot

    def build_plain(self, nodes):
        # Children of a node occupy consecutive slots: the tree incurs no edge pointers.
        addresses = [(0, 0)]
        for depth, code in addresses:
            row = nodes[depth][code]
            mask = row.get("child_mask", 0)
            faces = row.get("surface_refs", ()) if self.evidence else ()
            self.append(STATES.index(row.get("state", "branch")), mask, len(addresses), faces)
            if mask:
                addresses.extend((depth + 1, code * 8 + octant) for octant in range(8) if mask & (1 << octant))
        return 0

    def build_shared(self, nodes):
        children = {}
        for level in reversed(nodes):
            intern = {}
            current = {}
            for code, row in level.items():
                mask = row.get("child_mask", 0)
                state = STATES.index(row.get("state", "branch"))
                faces = tuple(row.get("surface_refs", ())) if self.evidence and not self.address_faces else ()
                links = tuple(children[code * 8 + i] for i in range(8) if mask & (1 << i)) if mask else ()
                key = (state, mask, links, faces)
                if key not in intern:
                    intern[key] = self.append(state, mask, len(self.links), faces)
                    self.links.extend(links)
                current[code] = intern[key]
            children = current
        return children[0]

    def resolve(self, depth, code):
        slot = self.root
        for level in range(depth + 1):
            shift = 3 * (depth - level)
            if slot < 0:
                return level, code >> shift, self.default, False, 0, ()
            mask = self.masks[slot]
            if level == depth or not mask:
                faces = ()
                if self.evidence and self.states[slot] == 3:
                    key = (1 << (3 * level)) + (code >> shift) if self.address_faces else slot
                    i = bisect_left(self.face_slots, key)
                    if i < len(self.face_slots) and self.face_slots[i] == key:
                        faces = tuple(self.faces[self.face_starts[i]:self.face_starts[i + 1]])
                return level, code >> shift, STATES[self.states[slot]], True, mask, faces
            bit = 1 << ((code >> (shift - 3)) & 7)
            if mask & bit:
                index = self.starts[slot] + (mask & (bit - 1)).bit_count()
                slot = self.links[index] if self.shared else index
            else:
                slot = -1

    def stats(self):
        payload = sum(a.itemsize * len(a) for a in (self.face_slots, self.face_starts, self.faces))
        return {"nodes": len(self.masks), "child_pointers": len(self.links), "face_bytes": payload,
                "array_bytes": len(self.masks) + len(self.states) + self.starts.itemsize * len(self.starts)
                + self.links.itemsize * len(self.links) + payload}


def tick():
    return perf_counter_ns() / 1_000_000


def controls():
    # Same occupancy and topology, different source IDs. Also distinguish a missing child
    # from an explicitly stored leaf whose state happens to equal the default.
    header = {"max_depth": 2, "default_leaf_state": "unknown"}
    nodes = [{0: {"child_mask": 3}}, {0: {"child_mask": 3}, 1: {"child_mask": 3}},
             {0: {"state": "boundary", "surface_refs": [2]}, 1: {"state": "unknown"},
              8: {"state": "boundary", "surface_refs": [3]}, 9: {"state": "unknown"}}]
    material = Layout(header, nodes, "dag_material")
    rich = Layout(header, nodes, "dag_evidence")
    assert len(material.masks) < len(rich.masks)
    assert rich.resolve(2, 0)[5] == (2,) and rich.resolve(2, 8)[5] == (3,)
    assert rich.resolve(2, 1) == (2, 1, "unknown", True, 0, ())
    assert rich.resolve(2, 2) == (2, 2, "unknown", False, 0, ())
    nodes[-1][8]["surface_refs"] = [2]
    new = Layout(header, nodes, "dag_evidence")
    assert new.resolve(2, 8)[5] == (2,) and rich.resolve(2, 8)[5] == (3,)
    assert len(new.masks) < len(rich.masks)
    return {"evidence_collision": True, "implicit_vs_explicit": True, "replacement_snapshot": True}


def study(store, asset, part, header):
    reader = store.indexed_asset(asset, RLock(), part_ids=[part], include_surface=True)

    @lru_cache(maxsize=None)
    def read(address):
        return reader.read_node(part, *address)

    depth = header["max_depth"]
    levels = [{} for _ in range(depth + 1)]
    pending = [(0, 0)]
    while pending:
        d, code = pending.pop()
        row = read((d, code))
        levels[d][code] = row
        mask = row.get("child_mask", 0)
        pending.extend((d + 1, code * 8 + bit) for bit in range(8) if mask & (1 << bit))

    times = {mode: {"build": [], "batch_512": []} for mode in MODES}
    trees = {}
    for rep in range(10):
        for mode in MODES[rep % len(MODES):] + MODES[:rep % len(MODES)]:
            start = tick()
            tree = Layout(header, levels, mode)
            times[mode]["build"].append(tick() - start)
            trees[mode] = tree

    evidence_addresses = implicit = 0
    states = Counter()
    for d in range(depth + 1):
        for code in range(8 ** d):
            row = resolve_octree_address(asset, part, header, read, d, code)["node"]
            ref = (row["depth"], row["morton"], row["state"], row["stored"],
                   row.get("child_mask", 0), tuple(row.get("surface_refs", ())))
            evidence_addresses += bool(ref[-1])
            implicit += not row["stored"]
            if d == depth:
                states[row["state"]] += 1
            for mode, tree in trees.items():
                assert tree.resolve(d, code) == (ref if tree.evidence else (*ref[:-1], ())), (part, mode, d, code)

    rng = Random(731)
    inputs = [rng.sample(range(8 ** depth), 512) for _ in range(25)]
    for rep, batch in enumerate(inputs):
        for mode in MODES[rep % len(MODES):] + MODES[:rep % len(MODES)]:
            tree = trees[mode]
            start = tick()
            answers = [tree.resolve(depth, code) for code in batch]
            elapsed = tick() - start
            times[mode]["batch_512"].append(elapsed)
            assert len(answers) == 512
            del answers
    return {"asset": asset, "part": part, "depth": depth, "default": header["default_leaf_state"],
            "unique_addresses": sum(8 ** d for d in range(depth + 1)), "implicit_hits": implicit,
            "requests_with_face_evidence": evidence_addresses, "finest_states": dict(states),
            "layouts": {m: {**t.stats(), "build_p50_ms": median(times[m]["build"]),
                            "batch_p50_ms": median(times[m]["batch_512"]), "samples_ms": times[m]}
                        for m, t in trees.items()}}


def run():
    report = {"python": sys.version, "os": platform.platform(), "controls": controls(), "archives": {}}
    for task in ("task07", "task09"):
        path = ROOT / "result" / task / "project.angrid"
        with path.open("rb") as f:
            sha = file_digest(f, "sha256").hexdigest()
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as raw:
            with closing(BranchStore()) as store:
                raw.backup(store.db)
                cases = [study(store, asset, part, json.loads(value)) for asset, part, value in
                         list(store.db.execute("SELECT asset_ref,part_id,tree FROM octree_parts ORDER BY id"))]
        report["archives"][task] = {"sha256": sha, "cases": cases}
    return report


if __name__ == "__main__":
    (HERE / "results.json").write_text(json.dumps(run(), indent=2) + "\n", encoding="utf-8")
