"""Plot section time and face fetches as the number of requested planes grows."""

import json
from pathlib import Path

import matplotlib as mpl
mpl.use("Agg")
import matplotlib.pyplot as plt
import numpy as np


HERE = Path(__file__).resolve().parent


def draw(report, output):
    mpl.rcParams.update({"font.sans-serif": ["Microsoft YaHei", "Noto Sans CJK SC", "SimHei", "DejaVu Sans"],
                         "axes.unicode_minus": False, "font.size": 10})
    fig, axes = plt.subplots(2, 2, figsize=(9, 5.8), sharex=True, sharey="row", layout="constrained")
    sizes = np.asarray(report["batch_sizes"])
    positions = np.arange(len(sizes))
    for col, (pitch, data) in enumerate(report["pitches"].items()):
        axes[0, col].set_title(f"八叉树格宽 {float(pitch):.2f} m")
        for method, label, color, marker in (("current", "现有索引截面", "#246083", "o"),
                                             ("axis_filter", "批量轴向筛选", "#a95724", "s")):
            rows = [data["cases"][str(k)][method] for k in sizes]
            for ax, values in ((axes[0, col], [r["median_total_ms"] / 1000 for r in rows]),
                               (axes[1, col], [r["indexed_face_reads"] / 1000 for r in rows])):
                ax.plot(positions, values, label=label, color=color, marker=marker, linewidth=1.8)
        axes[1, col].set_xlabel("同批截面数")
        for ax in axes[:, col]:
            ax.set_xticks(positions, sizes)
            ax.set_ylim(bottom=0)
            ax.grid(axis="y", alpha=.25)
            ax.spines[["right", "top"]].set_visible(False)
    axes[0, 0].set_ylabel("准备与查询耗时（秒）")
    axes[1, 0].set_ylabel("索引面读取（千次）")
    axes[0, 0].legend(loc="upper left", frameon=False)
    fig.suptitle("同一真题球的平行截面，五轮配对计时中位数", fontsize=14)
    fig.savefig(output, dpi=160)
    plt.close(fig)


if __name__ == "__main__":
    draw(json.loads((HERE / "sections-crossover.json").read_text(encoding="utf-8")), HERE / "sections.png")
