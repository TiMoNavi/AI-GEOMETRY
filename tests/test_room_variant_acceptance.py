import json
from hashlib import sha256

import pytest

from experiments.contest.room_variant_acceptance import CASES, prepare, score


def test_seeded_blind_variants_and_frozen_scoring(tmp_path):
    run = tmp_path / "run"
    prepare(run, 127)
    key = json.loads((run / "reference/key.json").read_bytes())
    assert len(key["roles"]["walls"]) == 3
    assert {p.name for p in (run / "public").iterdir()} == {"task.json", *(f"{c}.angrid" for c in CASES)}
    assert sum(key["cases"][c]["passes"] for c in CASES[1:]) == 2
    assert any(c["wall_overlap"] and not c["contained"] for c in key["cases"].values())

    prediction = tmp_path / "prediction.json"
    expected = {k: key[k] for k in ("roles", "cases", "gate_xy_m", "best")}
    expected["gate_xy_m"].reverse()
    expected["roles"]["walls"].reverse()
    prediction.write_text(json.dumps(expected), encoding="utf8")
    frozen = sha256(prediction.read_bytes()).hexdigest()
    report = score(run, prediction, frozen)
    assert report["passed"] and report["correct"] == report["total"] == 35
    prediction.write_text("{}", encoding="utf8")
    with pytest.raises(ValueError, match="frozen"):
        score(run, prediction, frozen)
    report = score(run, prediction, sha256(prediction.read_bytes()).hexdigest())
    assert not report["passed"] and report["correct"] == 0

    again = tmp_path / "again"
    prepare(again, 127)
    repeated = json.loads((again / "reference/key.json").read_bytes())
    assert repeated["scene_digests"] == key["scene_digests"]
    assert repeated["cases"] == key["cases"]
    (run / "public" / "v1.angrid").write_bytes(b"changed")
    with pytest.raises(ValueError, match="project changed"):
        score(run, prediction, sha256(prediction.read_bytes()).hexdigest())
