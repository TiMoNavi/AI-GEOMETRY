"""Render the measured final octree cells against the three official platform pockets."""

import argparse
import json
from pathlib import Path

import matplotlib as mpl
mpl.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.patches import Patch, Rectangle
from matplotlib.ticker import MaxNLocator
import numpy as np

from experiments.jev_recursive.figure import EDGE, SCENE, SINGLE, THREE, TRUTH, _surface
from experiments.jev_recursive.fixture import build_fixture
from .run import platform_pose


HERE = Path(__file__).resolve().parent
METHODS = {"choice": "Jev Choice", "noul": "逐格 Jev Noul", "rule": "本地规则"}
POSES = {"original": "原", "yaw90": "转90°", "yaw45": "转45°"}


def draw(report, out):
    mpl.rcParams.update({
        "font.family": "sans-serif", "axes.unicode_minus": False, "font.size": 10,
        "font.sans-serif": ["Microsoft YaHei", "Noto Sans CJK SC", "SimHei", "DejaVu Sans"],
    })
    sample = build_fixture()
    poses = [key for key in POSES if key in report["poses"]]
    height = 2.4 + 3.25 * len(poses)
    fig, axes = plt.subplots(len(poses), 3, figsize=(11.5, height), squeeze=False)
    fig.subplots_adjust(left=.073, right=.985, top=1 - 1.75 / height, bottom=.91 / height,
                        wspace=.25, hspace=.4)
    pose_names = " / ".join(POSES[key] for key in poses)
    fig.text(.07, 1 - .32 / height, f"发射台三层选区 · {pose_names}", size=18,
             weight="bold", va="top")
    fig.legend(handles=[
        Patch(fc=TRUTH, label="真实凹槽"),
        Line2D([], [], marker="o", color="none", markerfacecolor="white",
               markeredgecolor="#263641", markersize=5, label="凹槽中心"),
        Line2D([], [], color=THREE, lw=2, label="格内有槽面"),
        Line2D([], [], color=SINGLE, ls="--", lw=2, label="格内无槽面"),
    ], loc="upper left", bbox_to_anchor=(.062, 1 - .78 / height), ncol=4, frameon=False)

    for y, pose in enumerate(poses):
        posed = platform_pose(sample, pose)
        triangles = posed.objects[posed.role_ids["platform"]]
        markers = np.array(list(posed.centers["platform"].values()))
        methods = report["poses"][pose]["methods"]
        # Use the same metric scale across methods for this pose.
        points = [triangles.reshape(-1, 3)]
        for method in METHODS:
            cells = methods[method]["levels"][-1]["cells"]
            points.extend(np.asarray(cell["bounds_m"]) for cell in cells)
        xy = np.concatenate(points)[:, :2]
        low, high = xy.min(axis=0), xy.max(axis=0)
        midpoint = (low + high) / 2
        radius = max(high - low) * .56
        for x, (method, method_label) in enumerate(METHODS.items()):
            ax = axes[y, x]
            row = methods[method]
            score = row["metrics"]
            misses = {tuple(addr) for addr in score["false_positive_addresses"]}
            _surface(ax, triangles, (0, 1), SCENE, EDGE, 1)
            for ids in sample.features["platform"].values():
                _surface(ax, triangles[sorted(ids)], (0, 1), TRUTH, TRUTH, 2)
            for cell in row["levels"][-1]["cells"]:
                bounds = np.asarray(cell["bounds_m"])[:, :2]
                miss = tuple(cell["address"]) in misses
                ax.add_patch(Rectangle(bounds[0], *(bounds[1] - bounds[0]), fill=False,
                                       ec=SINGLE if miss else THREE, ls="--" if miss else "-",
                                       lw=1.9, zorder=4))
            ax.scatter(markers[:, 0], markers[:, 1], s=14, c="white", ec="#263641", lw=.7, zorder=5)
            ax.set_title(f"{POSES[pose]} · {method_label}", loc="left", fontsize=11, weight="bold")
            ax.text(.02, .02, f"中心 {score['centers_inside']}/3    槽面覆盖 {score['target_area_fraction']:.1%}",
                    transform=ax.transAxes, va="bottom", fontsize=9, color="#263641",
                    bbox={"facecolor": "white", "edgecolor": "none", "alpha": .9, "pad": 2}, zorder=6)
            ax.set_xlim(midpoint[0] - radius, midpoint[0] + radius)
            ax.set_ylim(midpoint[1] - radius, midpoint[1] + radius)
            ax.set_aspect("equal")
            ax.xaxis.set_major_locator(MaxNLocator(nbins=5))
            ax.yaxis.set_major_locator(MaxNLocator(nbins=5))
            if x == 0:
                ax.set_ylabel("Y (m)")
            if y == len(poses) - 1:
                ax.set_xlabel("X (m)")
            ax.tick_params(labelsize=8, length=3, color=EDGE)
            for spine in ax.spines.values():
                spine.set_color(EDGE)
    fig.text(.07, .38 / height, "图为对象局部坐标的俯视投影。槽面覆盖率与误选格由三维格内的真实槽壁、槽底面积判定。",
             color="#47565c")
    fig.savefig(out, dpi=175, facecolor="white")
    plt.close(fig)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, default=HERE / "results.json")
    parser.add_argument("--out", type=Path, default=HERE / "comparison.png")
    args = parser.parse_args()
    draw(json.loads(args.results.read_text(encoding="utf-8")), args.out)
