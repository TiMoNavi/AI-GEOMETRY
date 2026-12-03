"""Rank point candidates using a per-field trained ReLU distance regressor."""

from math import isfinite

import numpy as np


def rank_points(field, points, threshold_m, limit=8):
    """Propose the greatest signed clearances and verify each selected point."""
    xyz = np.asarray(points, dtype=float)
    if xyz.shape == (0,):
        xyz = xyz.reshape(0, 3)
    if xyz.ndim != 2 or xyz.shape[1] != 3 or not np.isfinite(xyz).all() or len(xyz) > 8192:
        raise ValueError("ranking requires at most 8192 finite asset-local candidate points")
    if type(limit) is not int or not 0 <= limit <= 64:
        raise ValueError("ranking limit must be an integer between 0 and 64")
    if not isfinite(threshold_m):
        raise ValueError("threshold_m must be finite")

    rng = np.random.default_rng(548)
    shape = field.signs.shape
    size = field.signs.size
    sample = rng.choice(size, size=min(1024, size), replace=False)
    train_xyz = np.column_stack(np.unravel_index(sample, shape)) * (2 / field.resolution) - 1
    intervals = field.intervals.reshape(-1, 2)[sample]
    scale = float(field.pitch * field.resolution / 2)
    labels = (intervals[:, 0] * .5 + intervals[:, 1] * .5) / scale
    directions = rng.normal(size=(3, 48))
    directions /= np.linalg.norm(directions, axis=0)
    biases = rng.uniform(-1, 1, 48)

    def features(coords):
        hidden = np.maximum(0, coords @ directions + biases)
        return np.column_stack((np.ones(len(coords)), coords, hidden))

    # Random hidden units and a fitted linear readout keep retraining small.
    train = features(train_xyz)
    gram = train.T @ train
    gram.flat[::len(gram) + 1] += 1e-4
    weights = np.linalg.solve(gram, train.T @ labels)
    with np.errstate(over="ignore"):
        coords = (xyz - np.asarray(field.origin, dtype=float)) / scale - 1
    # Saturate distant extrapolations; only the verifier uses the original point.
    predictions = features(np.clip(coords, -4, 4)) @ weights * scale
    order = np.argsort(-predictions, kind="stable").tolist()
    selected = order[:limit]
    proof = field.query(xyz[selected], threshold_m)
    certified = [{"index": i, "predicted_distance_m": float(predictions[i]), **row}
                 for i, row in zip(selected, proof["results"], strict=True)]
    return {"predicted_order": order, "selected_indices": selected, "certified": certified,
            "candidate_count": len(xyz), "complete": len(selected) == len(xyz),
            "threshold_m": threshold_m, "coordinate_space": "asset_local",
            "model": {"kind": "relu_random_features_ridge", "hidden_units": 48, "seed": 548,
                      "training_grid_vertices": len(sample)}}
