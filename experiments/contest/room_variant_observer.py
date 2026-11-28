"""Serve anonymous project copies over the standard workbench/MCP transport and save the blind run."""

import argparse
from collections import Counter
from contextlib import ExitStack, closing
from hashlib import sha256
import json
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
from threading import Thread
from time import sleep
from unittest.mock import patch

from angrid.transport.server import create_server


def provide_client(public, run):
    """Use the same stdio bridge inside an observer workspace without exposing the solution tree."""
    root = Path(__file__).resolve().parents[2]
    sdk = run / "sdk"
    shutil.copytree(root / "angrid", sdk / "angrid",
                    ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", "*.pyc"))
    client = Path("experiments/workbench/workbench_mcp_client.py")
    (sdk / client.parent).mkdir(parents=True)
    shutil.copyfile(root / client, sdk / client)
    shutil.copyfile(public / "task.json", run / "task.json")
    shutil.copyfile(Path(__file__).with_name("room_variant_client.py"), run / "observe.py")


def write_json(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
                         encoding="utf-8", newline="\n")
    temporary.replace(path)


def journal(server):
    calls = []
    cursor = None
    while True:
        page = server.calls.page("default", limit=100, order="asc", boundary=cursor)
        for call in page["calls"]:
            result = call.get("result") or {}
            fields = ("traversal", "geometry_reads", "source_triangle_reads", "status", "stop_reason",
                      "pair_tests", "contact_tests", "distance_interval_m", "threshold_status",
                      "overlap_volume_interval_m3", "outside_area_interval_m2")
            calls.append({**{key: call.get(key) for key in
                             ("id", "source", "trace_id", "tool", "args", "source_message", "status", "error")},
                          "result": {key: result[key] for key in fields if key in result}})
        cursor = page["next_after"]
        if cursor is None:
            return calls


def serve(public, run):
    projects = sorted(public.glob("*.angrid"))
    if not projects or not (public / "task.json").is_file():
        raise ValueError("expected the public task and anonymous project files")
    run.mkdir(parents=True, exist_ok=False)
    provide_client(public, run)
    with TemporaryDirectory() as tmp, ExitStack() as stack:
        servers, guards = {}, {}
        for original in projects:
            copy = Path(tmp) / original.name
            with closing(sqlite3.connect(original.as_uri() + "?mode=ro", uri=True)) as source:
                with closing(sqlite3.connect(copy)) as target:
                    source.backup(target)
            server = create_server(db_path=copy)
            servers[original.stem] = server
            stack.callback(server.server_close)
            guards[original.stem] = stack.enter_context(patch.object(
                server.session._store, "surface_bytes", side_effect=AssertionError("blind voxel trial source access")))
            thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .05}, daemon=True)
            thread.start()
            stack.callback(thread.join)
            stack.callback(server.shutdown)
        write_json(run / "endpoints.json", {k: f"http://127.0.0.1:{s.server_port}" for k, s in servers.items()})
        print(f"Ready: {run / 'endpoints.json'}", flush=True)
        while not (run / "prediction.sha256").exists():
            sleep(.25)
        prediction = (run / "prediction.json").read_bytes()
        digest = sha256(prediction).hexdigest()
        if digest != (run / "prediction.sha256").read_text(encoding="ascii").strip():
            raise ValueError("submitted bytes differ from the observer's frozen prediction")
        calls = {k: journal(s) for k, s in servers.items()}
        attempts = {k: guard.call_count for k, guard in guards.items()}
        write_json(run / "trace.json", {
            "prediction_sha256": digest,
            "public_task_sha256": sha256((public / "task.json").read_bytes()).hexdigest(),
            "observed_project_sha256": {p.stem: sha256(p.read_bytes()).hexdigest() for p in projects},
            "source_blob_read_attempts": attempts,
            "tool_counts": dict(Counter(c["tool"] for case in calls.values() for c in case)),
            "calls": calls,
        })
        if any(attempts.values()) or not all(calls.values()):
            raise ValueError("blind trial requires observations in every case and zero source-blob reads")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("public", type=Path)
    parser.add_argument("run", type=Path)
    args = parser.parse_args()
    serve(args.public.resolve(), args.run.resolve())
