"""Label seven already-separated toy rocket solids using size or size plus real voxel capture views."""

import argparse
from base64 import b64decode
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import random
from time import perf_counter

import numpy as np
from PIL import Image
import trimesh

from angrid.geometry.assets.source_mesh import GLTF_Y_UP_TO_Z_UP
from experiments.jev_gateway.run import save
from experiments.jev_recursive.fixture import PARTS
from .exact import indexed_session
from .rank import Recording


HERE = Path(__file__).resolve().parent
GLB = PARTS.with_name("rocket-seven-parts-docked.glb")
VIEWS = ["front", "back", "left", "right", "top", "bottom"]
OPTIONS = {"body": "Main central body", "pin": "Docking insertion pin protruding below the body",
           "fin": "Tail fin, a vane protruding laterally", "unknown": "The geometry is insufficient"}


def observe():
    metadata = json.loads(PARTS.read_text(encoding="utf8"))
    if metadata["verdict"] != "pass" or metadata["decomposition"]["missing_or_duplicate_source_faces"]:
        raise ValueError("Incomplete archived split")
    scene = trimesh.load_scene(GLB, process=False)
    cards, references, receipts = [], [], []
    for record in metadata["decomposition"]["components"]:
        entity = record["entity_id"]
        transform, mesh_id = scene.graph[f"entity/{entity}/part/B001"]
        mesh = scene.geometry[mesh_id].copy()
        mesh.apply_transform(GLTF_Y_UP_TO_Z_UP @ transform)
        center = mesh.bounds.mean(axis=0)
        with indexed_session(mesh.triangles - center) as (session, asset):
            part, = asset["parts"]
            args = {"entity_id": "scene", "part_id": part["part_id"], "width": 96, "height": 96,
                    "layout": "sheet", "views": VIEWS}
            start = perf_counter()
            response = session.invoke("capture_view", args, call_id=f"piece-sheet-{len(cards)+1}",
                                      expected_revision=session.revision)
            if response["status"] != "ok":
                raise ValueError(response.get("error"))
            rendered, = response["result"]["images"]
            raw = b64decode(rendered["data"], validate=True)
            image = Image.open(BytesIO(raw))
            if image.mode != "P" or len(rendered["panels"]) != 6:
                raise AssertionError("Expected six palette-indexed panels")
            panels = {}
            for item in rendered["panels"]:
                if item["camera"]["meters_per_pixel"] != rendered["meters_per_pixel"]:
                    raise AssertionError("Inconsistent per-piece view scale")
                x, y, width, height = [item[k] for k in ("x", "y", "width", "height")]
                ink = np.asarray(image.crop((x, y, x+width, y+height))) != 0
                mask = ink.reshape(16, height//16, 16, width//16).mean(axis=(1, 3)) >= .25
                panels[item["view"]] = ["".join("#" if v else "." for v in row) for row in mask]
            receipts.append({"call_id": response["call_id"], "png_sha256": sha256(raw).hexdigest(),
                             "capture_and_encode_seconds": perf_counter()-start,
                             "meters_per_pixel": rendered["meters_per_pixel"], "voxel_size_m": max(mesh.extents)/40})
        cards.append({"size_xyz_m": np.round(mesh.extents, 4).tolist(), "views": panels})
        label = record["label"]
        references.append("body" if label == "rocket_body" else "pin" if label.startswith("insertion_pin_")
                          else "fin" if label.startswith("tail_fin_") else "unknown")
    if sorted(references) != ["body", "fin", "fin", "fin", "pin", "pin", "pin"]:
        raise ValueError("Unexpected archive inventory")
    return cards, references, receipts


def local(cards, views):
    # Use the known assembly inventory for both ranking and model prompts.
    body = max(cards, key=lambda rid: np.prod(cards[rid]["size_xyz_m"]))
    def plate_score(rid):
        row = cards[rid]
        if not views:
            x, y, z = sorted(row["size_xyz_m"])
            return y / x  # Broad, thin parts have two substantial extents.
        variation = []
        for name in ("front", "left"):
            widths = np.array([s.count("#") for s in row["views"][name] if "#" in s])
            # A fin tapers along its height. A straight insertion pin is prismatic.
            variation.append(float(widths.std() / widths.mean()) if widths.size else 0.)
        return max(variation)
    order = sorted((rid for rid in cards if rid != body), key=lambda rid: (-plate_score(rid), rid))
    return {rid: "body" if rid == body else "fin" if rid in order[:3] else "pin" for rid in cards}


def trial(recording, local_only):
    cards, references, receipts = observe()
    results = []
    for seed in (47, 193):
        ids = list(range(7))
        random.Random(seed).shuffle(ids)
        objects = {f"O{i + 1}": cards[k] for i, k in enumerate(ids)}
        for with_views in (False, True):
            condition = "size_views" if with_views else "size"
            rows = {key: row if with_views else {"size_xyz_m": row["size_xyz_m"]} for key, row in objects.items()}
            state = {"task": "Classify the seven detached solids of an upright toy rocket model. The inventory "
                     "contains one body, three docking insertion pins, and three tail fins. Each part is "
                     "individually centered; world position is withheld. Z is up. Dimensions are in metres.",
                     "objects": rows}
            if with_views:
                state["legend"] = "Six orthographic voxel silhouettes per solid share scale within each solid. # covers material; . is background."
            questions = {rid: {"type": "choice", "criteria": OPTIONS, "instructions":
                               f"Which category best describes objects.{rid}, given the available geometry?"}
                         for rid in rows}
            predicted = {"local": local(rows, with_views)}
            cost = {}
            if not local_only:
                key = f"split7/{seed}/{condition}"
                answers = recording.ask(key, "choice", state, questions)
                if set(answers) != set(rows) or any(v["choice"] not in OPTIONS for v in answers.values()):
                    raise ValueError("Malformed category choices")
                predicted["jev"] = {rid: value["choice"] for rid, value in answers.items()}
                receipt = recording.records[key]["receipt"]
                cost = {"gateway_seconds": receipt["seconds"], "tokens": receipt["usage"]["total_tokens"]}
            truth = dict(zip(objects, [references[k] for k in ids]))
            results.append({"seed": seed, "condition": condition, "truth": truth, "predictions": predicted,
                            "correct": {k: sum(truth[rid] == v[rid] for rid in rows) for k,v in predicted.items()},
                            **cost})
    return {"archived_glb_sha256": sha256(GLB.read_bytes()).hexdigest(),
            "source_sha256": json.loads(PARTS.read_text(encoding="utf8"))["source_sha256"],
            "captures": receipts, "observations": cards, "cases": results}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("record", "replay", "local"))
    parser.add_argument("--trace", type=Path, default=HERE/"part-views-trace.json")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.out and args.trace.resolve() == args.out.resolve():
        parser.error("Use distinct report and trace paths")
    report = trial(Recording(args.trace, args.mode), args.mode == "local")
    if args.out:
        save(args.out, report)
    for row in report["cases"]:
        print(row["seed"], row["condition"], row["correct"])
