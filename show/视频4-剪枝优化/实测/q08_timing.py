"""Time the two archived Q08 solvers on the moved chair and the door leaf."""

from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import platform
import runpy
from statistics import median
import sys
from time import perf_counter_ns

import shapely
from shapely.geometry import box

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from experiments.contest.contest_door_sweep import EMPTY_WORLD, Session, call, prepare_layout, read_json

BASELINE = ROOT / "competition/solidworks-ai-baseline/运行记录"


def main():
    baseline_sweep = runpy.run_path(str(BASELINE / "工具/check_door_sweep.py"))["sweep"]
    baseline_data = json.loads(
        (BASELINE / "第二批/窗口A-题08/产物/Task_08_sweep_report.json").read_text(encoding="utf-8")
    )
    lower, upper = baseline_data["states"]["chair_moved_to_specified_position"]["footprint_xz_m"]
    chair = box(*lower, *upper)
    baseline_clearance = baseline_data["handle_vertical_range_m"][0] - baseline_data["chair_top_y_m"]

    samples = []
    with closing(Session(read_json(EMPTY_WORLD))) as session:
        call(session, "history_read")
        start = perf_counter_ns()
        layout = prepare_layout(session, True)
        preparation_ms = (perf_counter_ns() - start) / 1e6
        assert layout["source_sha256"].lower() == baseline_data["source_sha256"].lower()
        assert baseline_clearance > 0 and layout["handle_to_chair_z_gap_m"] > 0
        args = dict(layout["sweep_input"])
        args["moving"] = [part for part in args["moving"] if part["part_id"] == "C011"]
        assert len(args["moving"]) == 1 and args["angle_range_deg"] == [0, 90]

        methods = ["baseline_shapely_2d", "angrid_source_3d"]
        for round_index in range(6):
            order = methods if round_index % 2 == 0 else methods[::-1]
            for method in order:
                if method == "baseline_shapely_2d":
                    start = perf_counter_ns()
                    result = baseline_sweep(chair)
                    elapsed_ms = (perf_counter_ns() - start) / 1e6
                    angles = result["overlap_interval_deg"]
                    assert result["samples_checked"] == 1801
                else:
                    start = perf_counter_ns()
                    result = call(session, "motion-check-rotation", **args)
                    elapsed_ms = (perf_counter_ns() - start) / 1e6
                    assert result["complete"] and not result["unresolved_intervals_deg"]
                    span, = result["overlap_intervals_deg"]
                    assert not span["include_start"] and not span["include_end"]
                    angles = [span["start_deg"], span["end_deg"]]
                assert [round(angle, 1) for angle in angles] == [20.9, 77.2]
                samples.append({"round": round_index, "method": method, "elapsed_ms": elapsed_ms,
                                "boundary_angles_deg": angles})

    summary = {}
    for method in methods:
        times = [sample["elapsed_ms"] for sample in samples if sample["method"] == method]
        summary[method] = {"first_ms": times[0], "warm_median_ms": median(times[1:]),
                           "warm_min_ms": min(times[1:]), "warm_max_ms": max(times[1:])}
    report = {
        "recorded_utc": datetime.now(timezone.utc).isoformat(),
        "environment": {"platform": platform.platform(), "cpu": platform.processor(),
                        "python": platform.python_version(), "shapely": shapely.__version__},
        "input_sha256": layout["source_sha256"],
        "task": "Q08 moved chair, leaf C011 against complete chair C040, opening from closed 0 to 90 degrees.",
        "timed_scope": "One in-process solver call after geometry preparation. No startup, CAD UI, export or disk I/O from the benchmark driver in the timed interval.",
        "rounds": "Round 0 is the first call after preparation. Rounds 1 through 5 reuse the session and alternate solver order.",
        "baseline_method": "Archived Python/Shapely script with measured and rounded geometry constants. Tests 1801 planar poses, then bisects its first and last contact brackets. Gaps between samples can remain untested.",
        "angrid_method": "AnGrid registry call over source triangles. Checks continuous coverage, including boundary-only contact at entry and exit.",
        "baseline_geometry_preparation_ms": None,
        "baseline_geometry_preparation_note": "The archived script takes premeasured values. The original measurement time is unavailable.",
        "angrid_prepare_layout_ms": preparation_ms,
        "angrid_prepare_layout_scope": "Official GLB import, room and hinge measurements, chair placement, static relation and independent seat/door section check.",
        "handle_vertical_clearance_m": {"baseline": baseline_clearance, "angrid": layout["handle_to_chair_z_gap_m"]},
        "samples_in_execution_order": samples,
        "summary": summary,
    }
    Path(__file__).with_suffix(".json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
