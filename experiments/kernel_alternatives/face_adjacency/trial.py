"""Compare probing every coarser depth with sparse face tables on two archived assets."""

from collections import defaultdict
from contextlib import ExitStack, closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from statistics import median
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))
from angrid.application.session import Session
from angrid.geometry.assets.voxel_assets import _decode_morton
from angrid.geometry.queries import cell_connectivity, cell_passage


def every_depth(addresses, max_depth, max_contacts, on_contact):
    planes = defaultdict(dict)
    contacts = probes = 0
    for index, (depth, morton) in enumerate(addresses):
        coord = _decode_morton(morton, depth)
        shift = max_depth - depth
        for axis in range(3):
            u, v = coord[(axis + 1) % 3], coord[(axis + 2) % 3]
            for side in (0, 1):
                offset = (coord[axis] + side) << shift
                if offset == 0 or offset == 1 << max_depth:
                    continue
                plane = planes[axis, offset]
                for ancestor_depth in range(depth, -1, -1):
                    probes += 1
                    delta = depth - ancestor_depth
                    other = plane.get((1 - side, ancestor_depth, u >> delta, v >> delta))
                    if other is not None:
                        if contacts == max_contacts:
                            return False, contacts, probes
                        on_contact(index, other)
                        contacts += 1
                        break
                plane[side, depth, u, v] = index
    return True, contacts, probes


def cases(task):
    entity, part, step = ("A-sphere", "A001", 2) if task == "task07" else ("scene09", "surface", 1)
    selection = {"entity_id": entity, "part_id": part}
    args = {"selection": selection, "step": step, "branch": "main", "max_nodes": 32768}
    group = {**args, "state": "boundary", "scan_scope": "whole_connectivity"}
    passage = {**args, "region": {"depth": 1, "morton": 0}, "axis": "x"}
    return [
        ("group", "geometry-group-cells", group),
        ("passage", "geometry-check-cell-passage", passage),
        ("limited", "geometry-check-cell-passage", {**passage, "max_contacts": 5}),
    ]


def trial(archive, tmp):
    providers = {"old": every_depth, "sparse": cell_connectivity._visit_face_neighbors}
    with ExitStack() as resources:
        sessions = {}
        for mode in providers:
            path = tmp / (archive.parent.name + mode + ".angrid")
            with closing(sqlite3.connect(archive.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as src:
                with closing(sqlite3.connect(path)) as dst:
                    src.backup(dst)
            sessions[mode] = resources.enter_context(closing(Session.from_record(None, db_path=path)))
        records = {}
        for name, tool, args in cases(archive.parent.name):
            timings = {mode: [] for mode in providers}
            for rnd in range(9):
                for mode in providers if rnd % 2 == 0 else reversed(providers):
                    def measured(addresses, depth, budget, on_contact):
                        nonlocal search_ns
                        t = perf_counter_ns()
                        result = providers[mode](addresses, depth, budget, on_contact)
                        search_ns += perf_counter_ns() - t
                        return result

                    search_ns = 0
                    with patch.object(cell_connectivity, "_visit_face_neighbors", measured), \
                            patch.object(cell_passage, "_visit_face_neighbors", measured):
                        start = perf_counter_ns()
                        reply = sessions[mode].invoke(tool, args)
                        ms = (perf_counter_ns() - start) / 1_000_000
                    assert reply["status"] == "ok", reply
                    result = dict(reply["result"])
                    probes = result.pop("face_index_probes")
                    digest = sha256(json.dumps(result, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
                    timings[mode].append({"search_ms": search_ns / 1_000_000, "tool_ms": ms,
                                          "probes": probes, "result_sha256": digest})
                # First-call SQLite reads can differ from a repeat; compare matching rounds.
                assert timings["old"][-1]["result_sha256"] == timings["sparse"][-1]["result_sha256"]
            data = {mode: {field: median(row[field] for row in values[1:])
                           for field in ("search_ms", "tool_ms", "probes")} for mode, values in timings.items()}
            records[name] = {"tool": tool, "args": args, "warm_median": data, "samples": timings,
                             "contacts": result["contact_tests"], "stop_reason": result["stop_reason"]}
            print(archive.parent.name, name, data, flush=True)
    return records


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        data = {}
        for task in ("task07", "task09"):
            archive = ROOT / "result" / task / "project.angrid"
            data[task] = {"archive_sha256": sha256(archive.read_bytes()).hexdigest(),
                          "cases": trial(archive, Path(tmp))}
        (HERE / "results.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf8")
