"""Score a frozen Q09 submission on the verifier side, using private face ownership and the official IFC."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[2]
MODELS = ROOT / "competition/AI-Geometry-Models"
SUBMISSION = ROOT / "experiments/evidence/Q09-geometry-only-predictions.json"
FROZEN_SHA256 = "26db156aecbef558d63b2e1ad2f5ec309c8b2c204a02f9f5bf78a5cd0fbe28a2"
CLASSES = {"IFCSPACE": "room", "IFCWALL": "wall", "IFCSLAB": "floor", "IFCFURNITURE": "chair",
           "IFCDOOR": "door", "IFCWINDOW": "window"}
PART_TYPES = {"DoorFrameJamb": "door_jamb", "DoorFrameHead": "door_header", "DoorLeaf": "door_leaf",
              "DoorHandle": "door_handle", "WindowFrame": "window_frame", "WindowGlazing": "window_pane",
              "PictureFrameBorder": "picture_frame", "PictureInsert": "picture_panel",
              "DecorativePictureFrame": "picture"}


def check_prediction_digest(raw, expected):
    """Accept the frozen bytes or a uniform Windows checkout of an LF-frozen file."""
    checkout = sha256(raw).hexdigest()
    if checkout == expected:
        mode = "exact_bytes"
    else:
        lf = raw.replace(b"\r\n", b"\n")
        if lf.replace(b"\n", b"\r\n") != raw or b"\r" in lf or sha256(lf).hexdigest() != expected:
            raise ValueError("submitted prediction digest differs from its frozen digest")
        mode = "crlf_checkout_of_lf"
    return {"prediction_sha256": expected, "checkout_sha256": checkout, "digest_match": mode}


def reference(ifc):
    """Read the single-line IFC4 product and relationship records emitted by the official exporter."""
    objects, by_tag, relations = {}, {}, []
    for line in ifc.splitlines():
        row = re.match(r"#(\d+)=(IFC\w+)\((.*)\);$", line)
        if not row:
            continue
        ref, kind, arguments = row.groups()
        if kind.startswith("IFCREL"):
            relations.append((ref, kind, re.findall(r"#(\d+)", arguments)))
        if kind not in {*CLASSES, "IFCBUILDINGELEMENTPART", "IFCBUILDINGELEMENTPROXY"}:
            continue
        fields = re.findall(r"'(?:[^']|'')*'|\([^()]*\)|[^,]+", arguments)
        tag = fields[7].strip("'")
        if not (kind == "IFCSPACE" or re.fullmatch(r"C\d+(?:,C\d+)*", tag)):
            continue
        category = CLASSES.get(kind) or PART_TYPES[fields[4].strip("'")]
        objects[ref] = {"name": fields[2].strip("'"), "category": category, "tag": tag}
        if re.fullmatch(r"C\d+", tag):
            by_tag[tag] = ref

    links, walls, fills = {}, {}, []
    for ref, kind, args in relations:
        if kind == "IFCRELAGGREGATES":
            links.update({(child, args[0]): [f"#{ref} {kind}"] for child in args[1:]})
        elif kind == "IFCRELCONTAINEDINSPATIALSTRUCTURE":
            links.update({(member, args[-1]): [f"#{ref} {kind}"] for member in args[:-1]})
        elif kind == "IFCRELSPACEBOUNDARY":
            links[args[1], args[0]] = [f"#{ref} {kind}"]
        elif kind == "IFCRELVOIDSELEMENT":
            walls[args[1]] = (args[0], f"#{ref} {kind}")
        elif kind == "IFCRELFILLSELEMENT":
            fills.append((args[1], args[0], f"#{ref} {kind}"))
    for filled_by, void, fill_link in fills:
        wall, void_link = walls[void]
        links[filled_by, wall] = [fill_link, void_link]
    picture, = [r for r, obj in objects.items() if obj["category"] == "picture"]
    picture_wall, = [r for r, obj in objects.items() if obj["name"] == "Picture-frame wall"]
    links[picture, picture_wall] = ["IFCWALL.Name = Picture-frame wall"]
    return objects, by_tag, links


def verify(prediction, key, ifc):
    owners = [tuple(record) for record in key["face_owner"]]
    if prediction["anonymous_sha256"] != key["anonymous_sha256"] or prediction["face_count"] != len(owners):
        raise ValueError("private key and prediction refer to different anonymous inputs")
    if len(set(owners)) != len(owners):
        raise ValueError("duplicate source faces in private key")
    objects, tags, links = reference(ifc)
    official_faces = defaultdict(set)
    for index, (tag, _) in enumerate(owners):
        official_faces[tags[tag]].add(index)
    if set(official_faces) != set(tags.values()):
        raise ValueError("private key does not cover all IFC-tagged room parts")

    regions, groups = prediction["regions"], prediction["groups"]
    by_id = {r["id"]: r for r in [*groups, *regions]}
    if len(by_id) != len(groups) + len(regions):
        raise ValueError("duplicate prediction IDs")
    matched, rows, usage = {}, [], Counter()
    for region in regions:
        faces = region["face_ids"]
        if any(type(i) is not int or not 0 <= i < len(owners) for i in faces):
            raise ValueError("prediction contains an invalid face index")
        usage.update(faces)
        counts = Counter(owners[i][0] for i in faces)
        tag = counts.most_common(1)[0][0] if counts else None
        obj = tags.get(tag)
        exact = set(faces) == official_faces.get(obj) and len(faces) == len(set(faces))
        same_category = obj is not None and objects[obj]["category"] == region["category"]
        if exact:
            matched[region["id"]] = obj
        rows.append({"id": region["id"], "category": region["category"], "source_faces": dict(counts),
                     "exact_region": exact, "category_matches_owner": same_category})
    group_rows = []
    for group in groups:
        candidates = [r for r, obj in objects.items() if group["category"] == obj["category"]]
        if len(candidates) == 1:
            matched[group["id"]] = candidates[0]

    def ancestors(record):
        visited = {record["id"]}
        while record.get("host") is not None:
            record = by_id[record["host"]]
            if record["id"] in visited:
                raise ValueError("cyclic predicted hosts")
            visited.add(record["id"])
            yield record["id"]

    for group in groups:
        assigned = {i for r in regions if group["id"] in ancestors(r) for i in r["face_ids"]}
        obj = objects.get(matched.get(group["id"]), {})
        member_tags = set(tags) if obj.get("category") == "room" else set(obj.get("tag", "").split(","))
        expected = {i for i, (tag, _) in enumerate(owners) if tag in member_tags}
        group_rows.append({"id": group["id"], "category": group["category"], "assigned_faces": len(assigned),
                           "reference_faces": len(expected), "exact_members": bool(obj) and assigned == expected})

    host_rows = []
    for record in by_id.values():
        host = record.get("host")
        if host is None:
            continue
        child_ref, host_ref = matched.get(record["id"]), matched.get(host)
        evidence = links.get((child_ref, host_ref), [])
        alternatives = [objects[parent]["name"] for (child, parent) in links
                        if child == child_ref and parent in objects]
        host_rows.append({"id": record["id"], "host": host, "verified": bool(evidence),
                          "evidence": evidence, "reference_parents": alternatives})
    correct_regions = {matched[r["id"]] for r in rows if r["exact_region"] and r["category_matches_owner"]}
    required = {r for r, obj in objects.items() if obj["category"] in {"door", "window", "picture", "chair"}}
    correct_hosts = set()
    for row in host_rows:
        if not row["verified"]:
            continue
        child, parent = matched[row["id"]], matched[row["host"]]
        expected_host_type = "room" if objects[child]["category"] == "chair" else "wall"
        if child in required and objects[parent]["category"] == expected_host_type:
            correct_hosts.add(child)
    correct_groups = {matched[r["id"]] for r in group_rows if r["exact_members"]}
    reference_groups = {r for r, obj in objects.items() if obj["category"] in {"room", "door", "window", "picture"}}
    scores = {"exact_labeled_regions": [len(correct_regions), len(official_faces)],
              "groups_with_exact_members": [len(correct_groups & reference_groups), len(reference_groups)],
              "submitted_host_edges_with_evidence": [sum(r["verified"] for r in host_rows), len(host_rows)],
              "required_hosts_with_evidence": [len(required & correct_hosts), len(required)]}
    return {"scores": scores, "anonymous_sha256": key["anonymous_sha256"], "faces": len(owners),
            "unclaimed_faces": len(owners) - len(usage), "multiply_claimed_faces": sum(c > 1 for c in usage.values()),
            "reference_regions": len(official_faces), "regions": rows, "groups": group_rows, "hosts": host_rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("private_key", type=Path)
    parser.add_argument("--predictions", type=Path, default=SUBMISSION)
    parser.add_argument("--expected-prediction-sha256", default=FROZEN_SHA256)
    parser.add_argument("--ifc", type=Path, default=MODELS / "IFC/AI_Geometry_Input.ifc")
    parser.add_argument("--source", type=Path, default=MODELS / "GLTF/AI_Geometry_Input.glb")
    args = parser.parse_args()
    raw, ifc = args.predictions.read_bytes(), args.ifc.read_bytes()
    try:
        digest = check_prediction_digest(raw, args.expected_prediction_sha256)
    except ValueError as error:
        parser.error(str(error))
    key = json.loads(args.private_key.read_bytes())
    if key["source_sha256"] != sha256(args.source.read_bytes()).hexdigest():
        parser.error("private face map does not refer to the supplied source GLB")
    report = verify(json.loads(raw), key, ifc.decode("utf8"))
    print(json.dumps({**digest, "ifc_sha256": sha256(ifc).hexdigest(), **report}, indent=2))


if __name__ == "__main__":
    main()
