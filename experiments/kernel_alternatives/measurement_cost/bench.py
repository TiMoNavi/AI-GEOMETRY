"""Profile real cell measurement and an in-process JSON cache experiment."""

from contextlib import ExitStack
from copy import deepcopy
from functools import wraps
import gc
import json
from pathlib import Path
import platform
from statistics import median
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from types import SimpleNamespace
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))
from angrid.application.handlers import cell_tools
from experiments.recursive_space_ab.storage.material_pages_trial import archive_session, digest


def timed(fn, *args, **kwargs):
    start = perf_counter_ns()
    result = fn(*args, **kwargs)
    return result, (perf_counter_ns() - start) / 1e6


def profile(session, call, mode, expected, capture):
    stages = {}
    def wrap(fn, key):
        @wraps(fn)
        def run(*args, **kwargs):
            if key == "measure_ms" and capture is not None:
                capture.update(tree=args[0], walk=args[1], axis=kwargs["axis"])
            value, elapsed = timed(fn, *args, **kwargs)
            stages[key] = elapsed
            return value
        return run

    with ExitStack() as stack:
        for obj, key, label in ((cell_tools._Selection, "walk", "walk_ms"),
                                (cell_tools, "measure_selection", "measure_ms"),
                                (cell_tools._Selection, "operation_trace", "trace_wrapper_ms")):
            stack.enter_context(patch.object(obj, key, wrap(getattr(obj, key), label)))
        encode = deepcopy if mode == "deepcopy" else cell_tools._encode_cell_measurement
        decode = deepcopy if mode == "deepcopy" else json.loads
        stack.enter_context(patch.object(cell_tools, "_encode_cell_measurement", wrap(encode, "cache_copy_ms")))
        stack.enter_context(patch.object(cell_tools, "json",
                                        SimpleNamespace(dumps=json.dumps, loads=wrap(decode, "cache_copy_ms"))))
        gc.collect()
        response, elapsed = timed(session.invoke, call["tool"], call["args"])
    assert response["status"] == "ok", response.get("error")
    # Same encoding used by ToolHandler.reply, before any journal/transport processing.
    wire, wire_ms = timed(lambda: json.dumps(response, allow_nan=False).encode("utf-8"))
    result = response["result"]
    reads = result["geometry_reads"]
    semantic = {k: v for k, v in result.items() if k != "geometry_reads"}
    assert digest(semantic) == expected
    stages["other_ms"] = elapsed - sum(stages.values())
    stages.update(invoke_ms=elapsed, json_envelope_ms=wire_ms, json_envelope_bytes=len(wire),
                  cache_hits=reads["cell_measurement_cache_hits"],
                  node_lookups=reads["indexed_node_lookups"],
                  events=len(result["operation_trace"]["events"]))
    if capture is not None:
        n = result["operation_trace"]["atoms"][0]["count"]
        capture.update(accumulation=result["operation_trace"]["events"][n:],
                       full_response=semantic)
    if mode == "json_cache":
        record, = session._cell_measurement_cache.values()
        stages["cached_payload_bytes"] = len(record["payload"])
    return stages


def event_ablation(capture):
    tree, walk = capture["tree"], capture["walk"]
    samples = {"with_trace_ms": [], "without_trace_ms": []}
    for rep in range(7):
        for want in ((True, False) if rep % 2 == 0 else (False, True)):
            events = [] if want else None
            gc.collect()
            output, elapsed = timed(cell_tools.measure_selection, tree, walk,
                                    axis=capture["axis"], events=events)
            assert all(value == capture["full_response"][key] for key, value in output.items())
            if want:
                assert events == capture["accumulation"]
            samples["with_trace_ms" if want else "without_trace_ms"].append(elapsed)
    return {"cells": len(walk["cells"]), "frontier": len(walk["frontier"]),
            "accumulation_events": len(capture["accumulation"]), "samples": samples,
            "p50": {k: median(values) for k, values in samples.items()}}


def run():
    archive = ROOT / "result/task03/project.angrid"
    call = next(row for row in json.loads((archive.parent / "calls.json").read_bytes())
                if row["id"] == 5525)
    baseline = json.loads((ROOT / "experiments/recursive_space_ab/storage/material_pages_results.json").read_bytes())
    expected = next(case["result_sha256"] for case in baseline["workloads"] if case["id"] == 5525)
    modes = ("deepcopy", "json_cache")
    samples = {mode: {"cold": [], "warm": []} for mode in modes}
    capture = {}
    with TemporaryDirectory() as tmp:
        for i in range(5):
            for mode in modes if i % 2 == 0 else reversed(modes):
                with archive_session(archive, Path(tmp), mode) as session:
                    for j in range(3):
                        stages = profile(session, call, mode, expected,
                                         capture if (mode, i, j) == ("deepcopy", 0, 0) else None)
                        assert stages["cache_hits"] == int(j != 0)
                        samples[mode]["cold" if not j else "warm"].append(stages)
    medians = {mode: {phase: {key: median(s[key] for s in values) for key in values[0]}
                      for phase, values in groups.items()} for mode, groups in samples.items()}
    return {"platform": platform.platform(), "python": sys.version, "task": 3, "id": call["id"],
            "args": call["args"], "semantic_sha256": expected, "medians": medians,
            "measurement_ablation": event_ablation(capture), "samples": samples}


if __name__ == "__main__":
    report = run()
    (HERE / "results.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report["medians"], indent=2))
    print(report["measurement_ablation"]["p50"])
