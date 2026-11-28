"""Discover enclosed empty patches from one progressively refined B002 octree.

Run from the repository root: python -m experiments.observation.octree_slice_observation
"""

from pathlib import Path

import numpy as np
from scipy.ndimage import label

from angrid.geometry.assets.adaptive import IndexedAsset
from angrid.importers import import_model
from angrid.geometry.editing.refinement import refine_region
from angrid.geometry.queries.recursive_observation import observe_cells
from angrid.geometry.assets.voxel_assets import _decode_morton


def tree_input(asset):
    tree = asset["parts"][0]["octree"]
    # Simulate the indexed occupancy-only interface. The experiment has neither source
    # bytes nor even triangle candidate IDs once the converter returns.
    nodes = {(n["depth"], n["morton"]): {k: n[k] for k in ("state", "child_mask") if k in n}
             for n in tree["nodes"]}
    header = {k: tree[k] for k in ("origin_m", "root_size_m", "max_depth", "default_leaf_state")}
    return IndexedAsset({"asset_ref": asset["asset_ref"], "parts": [{"part_id": "part", "octree": header}]},
                        lambda part, depth, morton: nodes.get((depth, morton)))


def raster(observation):
    root = observation["cells"][0]
    depth = observation["target_depth"]
    side = 1 << depth
    pixels = np.zeros((side, side), dtype=np.uint8)
    states = {"empty": 1, "solid": 2, "boundary": 3, "unknown": 4}
    for cell in observation["cells"]:
        if cell["state"] == "mixed":
            continue
        x, y, _ = _decode_morton(cell["morton"], cell["depth"])
        size = 1 << (depth-cell["depth"])
        pixels[x*size:(x+1)*size, y*size:(y+1)*size] = states[cell["state"]]
    if not observation["complete"] or not np.all(pixels):
        raise ValueError("slice exceeds this experiment's observation budget")
    labels, count = label(pixels == states["empty"])  # Four-neighbour connectivity.
    exterior = set(np.r_[labels[0, :], labels[-1, :], labels[:, 0], labels[:, -1]])
    components = [np.argwhere(labels == i) for i in range(1, count + 1) if i not in exterior]
    pitch = root["size_m"] / side
    centers = [np.mean((xy + .5)*pitch + root["origin_m"][:2], axis=0) for xy in components]
    return pixels, pitch, centers, components


def slice_record(asset, z):
    indexed = tree_input(asset)
    depth = indexed["parts"][0]["octree"]["max_depth"]
    obs = observe_cells(indexed, "part", levels=depth, slice_m=z, max_nodes=4096)
    pixels, pitch, centers, components = raster(obs)
    print(f"pitch {pitch:.2f} m, depths 0..{depth}, {obs['returned_nodes']} returned cells, "
          f"{obs['node_reads']} explicit reads, {len(components)} enclosed empty patches; "
          f"counts {[len(c) for c in components]}, cell-centroids {[c.round(4).tolist() for c in centers]}")
    return obs, pixels, pitch, centers, components


def refine(asset, source, region, target):
    region = [list(map(float, endpoint)) for endpoint in region]
    refined, report = refine_region(asset, source, "B002", region, target_cell_size_m=target,
                                    max_child_tests=30_000, max_triangle_tests=180_000)
    assert report["input_asset_ref"] == asset["asset_ref"] and report["asset_ref"] == refined["asset_ref"]
    print(f"refine {asset['asset_ref'][7:19]} -> {refined['asset_ref'][7:19]} target={target}; "
          f"ROI={np.round(region,4).tolist()}; {report['splits']} splits, "
          f"{report['visited_nodes']} visits, {report['child_tests_charged']} child tests, "
          f"{report['triangle_tests_charged']} triangle tests; {report['stop_reason']}")
    if not report["met_surface_resolution"]:
        raise ValueError(f"the refinement exceeded its budget: {report['stop_reason']}")
    return refined


def probe_column(asset, point_xy, z):
    # Follow the upright column by observing a YZ slice and retaining the cells on
    # this X,Y ray. Adjacent equal states form one interval regardless of depth.
    indexed = tree_input(asset)
    tree = indexed["parts"][0]["octree"]
    obs = observe_cells(indexed, "part", levels=tree["max_depth"], axis="x", slice_m=float(point_xy[0]), max_nodes=4096)
    assert obs["complete"]
    intervals = []
    for cell in obs["cells"]:
        bounds = cell["bounds_m"]
        if cell["state"] == "mixed" or not bounds["min"][1] <= point_xy[1] < bounds["max"][1]:
            continue
        intervals.append((bounds["min"][2], bounds["max"][2], cell["state"]))
    merged = []
    for lo, hi, state in sorted(intervals):
        if merged and merged[-1][2] == state and np.isclose(merged[-1][1], lo, rtol=0, atol=1e-12):
            merged[-1] = (merged[-1][0], hi, state)
        else:
            merged.append((lo, hi, state))
    mid = next(i for i,(lo,hi,state) in enumerate(merged) if lo <= z < hi)
    floor_band = None
    if mid >= 2 and [m[2] for m in merged[mid-2:mid+1]] == ["solid","boundary","empty"]:
        floor_band = merged[mid-1][:2]
    open_to_top = mid == len(merged)-1 and merged[mid][2] == "empty"
    print(f"vertical {np.round(point_xy,4).tolist()}: {[([round(lo,3),round(hi,3)],s) for lo,hi,s in merged]}, "
          f"open_to_root_top={open_to_top}, floor_band_m={floor_band}")
    return open_to_top, floor_band


def run():
    source_path = "GLTF/AI_Geometry_Input.glb"
    base, source = import_model(source_path, voxel_size_m=.2, part_ids=["B002"])
    coarse = tree_input(base)
    depth = coarse["parts"][0]["octree"]["max_depth"]
    survey = observe_cells(coarse, "part", levels=depth, max_nodes=4096)
    assert survey["complete"]
    occupied = [cell for cell in survey["cells"] if cell["state"] in ("solid", "boundary")]
    lo = np.min([c["bounds_m"]["min"] for c in occupied], axis=0)
    hi = np.max([c["bounds_m"]["max"] for c in occupied], axis=0)
    top_leaf = max((c for c in occupied if c["state"] == "boundary"), key=lambda c: c["bounds_m"]["max"][2])
    roof_band = [top_leaf["bounds_m"][k][2] for k in ("min", "max")]
    z = float((lo[2]+hi[2])/2)
    print(f"Coarse whole tree: {survey['returned_nodes']} cells across {len(survey['level_summary'])} levels. "
          f"Exterior occupancy z spans [{lo[2]:.3f}, {hi[2]:.3f}] m; upper boundary band {roof_band}; "
          f"observing midpoint z={z:.4f} m.")
    records = [slice_record(base, z)]
    region = [[*lo[:2], z], [*hi[:2], z]]
    current = base
    for target in (.1,.05):
        current = refine(current, source, region, target)
        records.append(slice_record(current, z))
    obs, pixels, pitch, centers, components = records[-1]
    origin = np.array(obs["cells"][0]["origin_m"][:2])
    columns = []
    for center, component in zip(centers, components):
        cell_centers = (component + .5)*pitch + origin
        xy = cell_centers[np.argmin(np.linalg.norm(cell_centers-center,axis=1))]
        column = [[*xy, lo[2]], [*xy, hi[2]]]
        current = refine(current, source, column, pitch)
        columns.append(probe_column(current, xy, z))
    print("Independent full-import control")
    for target in (.1,.05):
        independent, _ = import_model(source_path, voxel_size_m=target, part_ids=["B002"])
        slice_record(independent, z)
    return lo, hi, z, records, columns


def plot(path, low, high, z, records, columns):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.colors import ListedColormap
    from matplotlib.patches import Patch

    plt.rcParams.update({"font.family": ["Microsoft YaHei", "DejaVu Sans"], "axes.unicode_minus": False})
    colors = ["#ffffff", "#f7fafb", "#3e5360", "#a4b8c1", "#b999b5", "#da862e"]
    fig, axes = plt.subplots(1, 3, sharex=True, sharey=True, figsize=(12, 4.7))
    fig.subplots_adjust(left=.065, right=.985, bottom=.25, top=.77, wspace=.08)
    fig.text(.065, .93, "从八叉树切片寻找 B002 的内侧空区", fontsize=17, weight="bold")
    fig.text(.065, .855, f"取粗树占据高度中点 z = {z:.3f} m。"
             "在同一棵树上，只对切片相交的边界格补入源面证据，连续局部细化两次。", fontsize=10)
    for ax, (obs, pixels, pitch, _, components) in zip(axes, records):
        display = pixels.copy()
        for xy in components:
            display[tuple(xy.T)] = 5
        root = obs["cells"][0]["bounds_m"]
        extent = (root["min"][0], root["max"][0], root["min"][1], root["max"][1])
        ax.imshow(display.T, origin="lower", interpolation="nearest", extent=extent, cmap=ListedColormap(colors),
                  vmin=-.5, vmax=5.5, aspect="equal")
        ax.set(xlim=(low[0]-.1, high[0]+.1), ylim=(low[1]-.1, high[1]+.1), xlabel="局部 X (m)")
        ax.set_title(f"{pitch*1000:.0f} mm 格宽 · {len(components)} 处候选", fontsize=11)
    axes[0].set_ylabel("局部 Y (m)")
    fig.legend(handles=[Patch(facecolor=colors[i], edgecolor="#50606b", label=name)
                        for i, name in [(1,"已知空"), (2,"实格"), (3,"边界格"), (5,"封闭空区候选")]],
               loc="lower center", bbox_to_anchor=(.5,.085), ncol=4, frameon=False)
    floors = [band for is_open, band in columns if is_open and band is not None]
    caption = f"橙色为空格在该切片内的四邻接封闭区域。沿候选内部竖线复查，{len(floors)}/{len(columns)} 条向上为空至树顶，下方有实格。"
    if floors:
        caption += f"槽底边界格落在 z = {min(b[0] for b in floors):.2f} 至 {max(b[1] for b in floors):.2f} m。"
    fig.text(.065, .035, caption, fontsize=9)
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=165)
    plt.close(fig)


if __name__ == "__main__":
    plot(Path(".angrid/previews/B002-octree-observation.png"), *run())
