"""Compare the public cell tools with and without cached material pages on archived calls."""

from collections import Counter
from contextlib import ExitStack, closing, nullcontext
import gc
from hashlib import sha256
import json
from pathlib import Path
import platform
import sqlite3
from statistics import median
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))
from angrid.application.session import Session


CALLS = {"task03": [5521, 5522, 5523, 5525, 5607], "task04": [5440],
         "task07": [5335, 5353], "task09": [5343]}
READS = ("indexed_node_lookups", "indexed_node_db_reads", "material_page_reads", "material_page_rows",
         "planar_block_node_reads", "boundary_block_node_reads", "indexed_surface_face_reads",
         "source_blob_reads", "cell_measurement_cache_hits")
EXPERIMENTAL_TOOL = "geometry-compare-cell-footprints"


def digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                             allow_nan=False).encode("utf-8")).hexdigest()


def archive_session(archive, workdir, name):
    path = workdir / (name + ".angrid")
    with closing(sqlite3.connect(archive.as_uri() + "?mode=ro&immutable=1", uri=True)) as source:
        with closing(sqlite3.connect(path)) as target:
            source.backup(target)
    return closing(Session.from_record(None, db_path=path))


def invoke(session, tool, args):
    response = session.invoke(tool, args)
    if response["status"] != "ok":
        raise RuntimeError(response["error"])
    return response["result"]


def restore_regions(preview, full):
    assert full[:len(preview) - 1] == preview[:-1]
    assert len(full) == len(preview) - 1 + preview[-1]["omitted_items"]
    return full


def recover_back_wall(calls, archive, workdir):
    # The archived agent ranked the mixed depth-2 cells, then passed its selection to #5522.
    with archive_session(archive, workdir, "recover") as session:
        coarse = invoke(session, calls[5381]["tool"], calls[5381]["args"])
        mixed = [{k: cell[k] for k in ("depth", "morton")} for cell in coarse["cells"] if cell["state"] == "mixed"]
        ranking = calls[5469]["args"]
        selection = ranking["selection"]
        ranked = invoke(session, calls[5469]["tool"], {**ranking, "selection": {
            **selection, "regions": restore_regions(selection["regions"], mixed)}})
        selection = calls[5522]["args"]["selection"]
        selection["regions"] = restore_regions(selection["regions"], ranked["selection"]["regions"])


def measure(session, arm, call):
    reader = session._store.indexed_asset

    def override_pages(*args, **kwargs):
        return reader(*args, **{**kwargs, "material_pages": arm == "pages" and not kwargs.get("include_surface")})

    override = arm == "point" or call["tool"] == EXPERIMENTAL_TOOL
    change = patch.object(session._store, "indexed_asset", override_pages) if override else nullcontext()
    with change:
        # Release the previous digest/fixture's garbage outside the new call's timing.
        gc.collect()
        start = perf_counter()
        result = invoke(session, call["tool"], call["args"])
        ms = (perf_counter() - start) * 1000
    reads = result.pop("geometry_reads")
    events = result.get("operation_trace", {}).get("events", [])
    info = {"result_sha256": digest(result), "event_sha256": digest(events), "event_count": len(events),
            "frontier_sha256": digest(result.get("remaining_regions")), "traversal": result.get("traversal"),
            "returned_states": dict(Counter(cell["state"] for cell in result.get("cells", []))),
            "excluded_states": result.get("state_filter", {}).get("excluded_counts_by_state", {})}
    if "traversal" in call["result"]:
        assert info["traversal"] == call["result"]["traversal"]
    return {"ms": ms, **{k: reads.get(k, 0) for k in READS}}, info


def compare(archive, folder, call):
    arms = ["point", "pages"]
    samples = {temperature: {arm: [] for arm in arms} for temperature in ("cold", "warm")}
    reference = None
    for rep in range(5):
        with ExitStack() as stack:
            sessions = {arm: stack.enter_context(archive_session(archive, folder, arm)) for arm in arms}
            rounds = ["cold"] + (["warm"] * 9 if rep == 4 else [])
            for i, temperature in enumerate(rounds):
                for arm in arms if (rep + i) % 2 == 0 else reversed(arms):
                    sample, info = measure(sessions[arm], arm, call)
                    if reference is None:
                        reference = info
                    assert reference == info, (call["id"], arm, temperature)
                    samples[temperature][arm].append(sample)
    medians = {temperature: {arm: median(sample["ms"] for sample in records)
                             for arm, records in data.items()} for temperature, data in samples.items()}
    return {"id": call["id"], "tool": call["tool"], "args": call["args"],
            "page_path": "experimental" if call["tool"] == EXPERIMENTAL_TOOL else "production_default",
            **reference, "median_ms": medians, "samples": samples}


def run():
    report = {"python": sys.version, "platform": platform.platform(), "workloads": []}
    with TemporaryDirectory() as tmp:
        for task, ids in CALLS.items():
            path = ROOT / "result" / task
            archive = path / "project.angrid"
            calls = {entry["id"]: entry for entry in json.loads((path / "calls.json").read_bytes())}
            if task == "task03":
                recover_back_wall(calls, archive, Path(tmp))
            for call_id in ids:
                case = compare(archive, Path(tmp), calls[call_id])
                report["workloads"].append({"task": task, **case})
                print(task, call_id, case["median_ms"], flush=True)
    return report


if __name__ == "__main__":
    (HERE / "material_pages_results.json").write_text(json.dumps(run(), ensure_ascii=False, indent=2)
                                                      + "\n", encoding="utf-8")
