"""Plot official interface geometry and the final Jev regions in object-local metres."""

import argparse
import json
from pathlib import Path

import matplotlib as mpl
mpl.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.collections import PolyCollection
from matplotlib.lines import Line2D
from matplotlib.patches import Patch, Rectangle
from matplotlib.ticker import MaxNLocator
import numpy as np
from shapely.geometry import Polygon
from shapely.ops import unary_union

from .fixture import build_fixture


DIRECTORY = Path(__file__).resolve().parent
SCENE, EDGE, TRUTH = "#e5e9eb", "#a5b0b5", "#056853"
SINGLE, THREE = "#a74607", "#326cba"
ROLES = {"rocket": "火箭底部插脚", "platform": "发射台凹槽"}


def _surface(ax, triangles, axes, facecolor, edgecolor, zorder):
    projected = triangles[:, :, axes]
    ax.add_collection(PolyCollection(projected, facecolors=facecolor, edgecolors="none",
                                     zorder=zorder, rasterized=True))
    polygons = [Polygon(tri) for tri in projected]
    outline = unary_union([p for p in polygons if p.area > 1e-12])
    pieces = [outline] if outline.geom_type == "Polygon" else outline.geoms
    for piece in pieces:
        if piece.geom_type == "Polygon":
            for ring in [piece.exterior, *piece.interiors]:
                ax.plot(*ring.xy, color=edgecolor, lw=.9, zorder=zorder + .1)


def _limits(ax, target_points, bounds, axes):
    # Frame the actual features and all selected cells; the body may extend outside this view.
    coordinates = np.concatenate([target_points, *bounds])[:, axes]
    lo, hi = coordinates.min(axis=0), coordinates.max(axis=0)
    midpoint = (lo + hi) / 2
    width = max(hi[0] - lo[0], (hi[1] - lo[1]) * 1.55, .1) * 1.23
    ax.set_xlim(midpoint[0] - width / 2, midpoint[0] + width / 2)
    ax.set_ylim(midpoint[1] - width / 3.1, midpoint[1] + width / 3.1)
    ax.set_aspect("equal", adjustable="box")
    ax.xaxis.set_major_locator(MaxNLocator(nbins=5))
    ax.yaxis.set_major_locator(MaxNLocator(nbins=4))


def draw(report, out):
    mpl.rcParams.update({"font.family": "sans-serif",
                         "font.sans-serif": ["Microsoft YaHei", "Noto Sans CJK SC", "SimHei", "DejaVu Sans"],
                         "axes.unicode_minus": False, "font.size": 10})
    fixture = build_fixture()
    panels = report["localization"]["original"]
    fig, axs = plt.subplots(2, 2, figsize=(10.6, 8.5))
    fig.subplots_adjust(left=.085, right=.97, top=.79, bottom=.116, wspace=.23, hspace=.48)
    fig.text(.08, .956, "递归三层后，选区覆盖了哪些接口？", size=19, weight="bold", va="top")
    fig.text(.08, .90, "第 10 题原姿态，仅显示接口和最终选区附近的几何。坐标单位为米。", color="#47565c")
    legend = [
        Patch(facecolor=TRUTH, label="真实接口表面"),
        Line2D([], [], color=SINGLE, lw=2, linestyle="--", label="Jev 单路径"),
        Line2D([], [], color=THREE, lw=2, label="Jev 每层保留 3 格"),
    ]
    fig.legend(handles=legend, loc="upper left", bbox_to_anchor=(.07, .87),
               ncol=3, frameon=False, handlelength=2.7)
    for col, (role, label) in enumerate(ROLES.items()):
        triangles = fixture.objects[fixture.role_ids[role]]
        targets = [triangles[sorted(ids)] for ids in fixture.features[role].values()]
        points = np.concatenate(targets).reshape(-1, 3)
        methods = panels[role]["methods"]
        bounds = {key: [np.asarray(c["bounds_m"]) for c in methods[key]["levels"][-1]["cells"]]
                  for key in ("jev_1", "jev_3")}
        for row, (view, axes) in enumerate([("俯视", (0, 1)), ("正视", (0, 2))]):
            ax = axs[row, col]
            _surface(ax, triangles, axes, SCENE, EDGE, 1)
            for group in targets:
                _surface(ax, group, axes, TRUTH, TRUTH, 2)
            for key, color, style in (("jev_3", THREE, "-"), ("jev_1", SINGLE, "--")):
                for box in bounds[key]:
                    low, high = box[:, axes]
                    ax.add_patch(Rectangle(low, *(high - low), fill=False, ec=color,
                                           lw=2.2, ls=style, zorder=3 if key == "jev_3" else 4))
            _limits(ax, points, bounds["jev_1"] + bounds["jev_3"], axes)
            ax.set_title(f"{label} · {view}", loc="left", size=12, weight="bold", pad=7)
            ax.set_xlabel("X (m)", labelpad=1)
            ax.set_ylabel(("Y" if row == 0 else "Z") + " (m)", labelpad=2)
            ax.tick_params(labelsize=8, length=3, color=EDGE)
            for spine in ax.spines.values():
                spine.set_color(EDGE)
    fig.text(.08, .045, "同一方向上的投影可能重叠。覆盖率由三维选格内的真实接口三角面面积计算。",
             color="#47565c")
    fig.savefig(out, dpi=175, facecolor="white")
    plt.close(fig)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, default=DIRECTORY / "results.json")
    parser.add_argument("--out", type=Path, default=DIRECTORY / "localization.png")
    args = parser.parse_args()
    draw(json.loads(args.results.read_text(encoding="utf-8")), args.out)
