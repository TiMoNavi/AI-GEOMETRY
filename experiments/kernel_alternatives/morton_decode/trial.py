"""Compare a 3-bit-per-level decoder and the production decoder on identical archive calls."""

from collections import Counter
from contextlib import closing, contextmanager
import gc
from hashlib import file_digest, sha256
import json
from pathlib import Path
import platform
import random
import sqlite3
from statistics import median
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns

ROOT = Path(__file__).resolve().parents[3]
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from angrid.application.session import Session
from angrid.geometry.assets.voxel_assets import _decode_morton as production


def previous(morton, depth):
    coordinate = [0, 0, 0]
    for level in range(depth):
        shift = (depth - level - 1) * 3
        octant = (morton >> shift) & 7
        coordinate[0] = coordinate[0] * 2 + (octant & 1)
        coordinate[1] = coordinate[1] * 2 + ((octant >> 1) & 1)
        coordinate[2] = coordinate[2] * 2 + ((octant >> 2) & 1)
    return coordinate


ARMS = {"previous": previous, "production": production}
CASES = {"task02": (5550,), "task03": (5521, 5525), "task04": (5440,),
         "task05": (5349,), "task07": (5335,), "task09": (5343,)}


def digest(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(raw.encode()).hexdigest()


def aliases(function):
    for name, module in tuple(sys.modules.items()):
        if name.startswith("angrid.") and module is not None:
            for attr, value in tuple(vars(module).items()):
                if value is function:
                    yield module, attr


@contextmanager
def decoder(function):
    if function is production:
        yield
        return
    for module, attr in aliases(production):
        setattr(module, attr, function)
    try:
        yield
    finally:
        # Lazy imports during this call can retain the temporary decoder too.
        for module, attr in aliases(function):
            setattr(module, attr, production)


def microbench():
    rng = random.Random(4201)
    workloads = {}
    for depth in range(18):
        keys = [rng.getrandbits(3 * depth) for _ in range(4096)]
        times = {arm: [] for arm in ARMS}
        for key in keys:
            assert previous(key, depth) == production(key, depth)
        for repeat in range(7):
            for arm in (ARMS if repeat % 2 == 0 else reversed(ARMS)):
                function = ARMS[arm]
                start = perf_counter_ns()
                for key in keys:
                    function(key, depth)
                times[arm].append((perf_counter_ns() - start) / 1e6)
        workloads[depth] = {"ms": times, "median_ms": {a: median(t) for a, t in times.items()}}
    return workloads


def invoke(session, call):
    response = session.invoke(call["tool"], call["args"])
    assert response["status"] == "ok", response
    return response["result"]


def replay(path, call):
    expected = {}
    counts = {}
    timings = {phase: {arm: [] for arm in ARMS} for phase in ("cold", "warm")}
    for arm, function in ARMS.items():
        by_depth = Counter()

        def counted(key, depth):
            by_depth[depth] += 1
            return function(key, depth)

        with closing(Session.from_record(None, db_path=path)) as session, decoder(counted):
            for phase in timings:
                by_depth.clear()
                result = invoke(session, call)
                info = {"result_sha256": digest(result), "events": len(result.get("operation_trace", {}).get("events", ())),
                        "geometry_reads": result.get("geometry_reads"), "decoder_by_depth": dict(sorted(by_depth.items()))}
                if phase not in expected:
                    expected[phase] = info
                assert info == expected[phase], (call["id"], phase)
                counts[phase] = sum(by_depth.values())
                del result
    for repeat in range(7):
        for arm in (ARMS if repeat % 2 == 0 else reversed(ARMS)):
            with closing(Session.from_record(None, db_path=path)) as session, decoder(ARMS[arm]):
                for phase in timings:
                    gc.collect()
                    start = perf_counter_ns()
                    result = invoke(session, call)
                    timings[phase][arm].append((perf_counter_ns() - start) / 1e6)
                    assert digest(result) == expected[phase]["result_sha256"], (arm, call["id"], phase)
                    del result
    return {"id": call["id"], "tool": call["tool"], "args": call["args"], "evidence": expected,
            "calls_to_decoder": counts, "ms": timings,
            "median_ms": {p: {a: median(t) for a, t in phase.items()} for p, phase in timings.items()}}


def main():
    results = {"python": sys.version, "platform": platform.platform(), "repeats": 7, "microbench": microbench(),
               "archive_replay": {}}
    with TemporaryDirectory() as directory:
        for task, ids in CASES.items():
            folder = ROOT / "result" / task
            archive = folder / "project.angrid"
            calls = {c["id"]: c for c in json.loads((folder / "calls.json").read_bytes())}
            path = Path(directory) / (task + ".angrid")
            with closing(sqlite3.connect(archive.as_uri() + "?mode=ro&immutable=1", uri=True)) as src:
                with closing(sqlite3.connect(path)) as dst:
                    src.backup(dst)
            with archive.open("rb") as stream:
                fingerprint = file_digest(stream, "sha256").hexdigest()
            cases = []
            for call_id in ids:
                case = replay(path, calls[call_id])
                cases.append(case)
                print(task, call_id, case["calls_to_decoder"], case["median_ms"], flush=True)
            results["archive_replay"][task] = {"sha256": fingerprint, "cases": cases}
    (HERE / "results.json").write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
