"""Command-line entry points for the AnGrid world, replay and local tool service."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import sys

from .application.session import Session, run_demo
from .persistence.records import replay
from .core.errors import WorldError
from .core.world import load_world, read_json, save_world, write_json


def main():
    parser = argparse.ArgumentParser(prog="python -m angrid")
    commands = parser.add_subparsers(dest="command", required=True)
    generate = commands.add_parser("generate", help="generate a 3x3x3 stack from an empty world")
    generate.add_argument("initial")
    generate.add_argument("output")
    demo = commands.add_parser("demo", help="run generate, select, translate and save the call record")
    demo.add_argument("initial")
    demo.add_argument("record")
    play = commands.add_parser("replay", help="restore a step from a saved record")
    play.add_argument("record")
    play.add_argument("--step", type=int, help="0 = initial, default = last step")
    play.add_argument("--output", help="write restored world and selection as JSON")
    spatial = commands.add_parser("spatial", help="query an archived part using one JSON operation or batch on stdin")
    spatial.add_argument("project", type=Path, help="exported .angrid document")
    spatial.add_argument("--asset-ref", required=True, help="immutable asset reference")
    spatial.add_argument("--part", required=True, help="part ID in that asset")
    service = commands.add_parser("serve", help="serve one local workbench tool session")
    service.add_argument("--record", help="initial record (default: bundled three-step demo)")
    service.add_argument("--db", help="SQLite workspace to create or reopen (overrides ANGRID_DB)")
    service.add_argument("--port", type=int, default=8765, help="loopback port (0 = auto)")
    service.add_argument("--watch-stdin", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()

    try:
        if args.command == "spatial":
            from .application.documents import Documents
            from .core.world import new_world

            operations = json.load(sys.stdin)
            if isinstance(operations, dict):
                operations = [operations]
            with closing(Documents(Session(new_world()), None)) as docs:
                with args.project.open("rb") as source:
                    copied = docs.import_file(source, args.project.stat().st_size)
                with docs.use(copied["id"]) as session:
                    response = session.invoke("geometry-query-spatial", {
                        "asset_ref": args.asset_ref, "part_id": args.part, "operations": operations})
                    if response["status"] != "ok":
                        raise WorldError(response["error"])
                    print(json.dumps(response["result"], allow_nan=False, separators=(",", ":")))
            return 0
        if args.command == "serve":
            from .transport.server import serve
            serve(args.record, args.port, args.watch_stdin, args.db)
            return 0
        if args.command == "generate":
            session = Session(load_world(args.initial))
            response = session.invoke("generate_stack", {"base_version": session.world["version"]},
                                      expected_revision=session.revision)
            if response["status"] == "failed":
                raise WorldError(response["error"])
            world = session.world
            save_world(args.output, world)
        elif args.command == "demo":
            world = load_world(args.initial)
            if world["entities"]:
                parser.error("the demo requires an empty world")
            record = run_demo(world)
            write_json(args.record, record)
            for step in record["steps"]:
                print(f"{step['step']} {step['tool']} {step['status']}  "
                      f"v{step['version_before']} -> v{step['version_after']}  "
                      f"hits={len(step['hit_ids'])} changes={len(step['changes'])}")
                if step["status"] == "failed":
                    print(step["error"], file=sys.stderr)
                    return 1
            return 0
        else:
            world, selection = replay(read_json(args.record), args.step)
            if args.output:
                write_json(args.output, {"world": world, "selection": selection})
            print(f"selected={len(selection)} ids={','.join(selection)}")
        print(f"world v{world['version']}  entities={len(world['entities'])}  "
              f"cell={world['cell_size_m']} m  Z up")
    except (ValueError, OSError) as exc:
        parser.exit(1, f"{parser.prog}: {exc}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
