import numpy as np
import pytest
import trimesh

from experiments.paper_backends.learned import rank_points
from experiments.paper_backends.surface import build_distance_field


@pytest.fixture(scope="module")
def field():
    return build_distance_field(trimesh.creation.box().triangles, resolution=4)


def test_prediction_orders_held_out_points_and_verification_matches_solid(field):
    points = np.random.default_rng(15).uniform(-.9, .9, (30, 3))
    points[:3] = [[0, 0, 0], [.625, 0, 0], [.5, 0, 0]]
    q = np.abs(points) - .5
    actual = np.linalg.norm(np.maximum(q, 0), axis=1) + np.minimum(q.max(axis=1), 0)
    reply = rank_points(field, points, .125, len(points))
    assert reply["complete"] and reply["model"]["training_grid_vertices"] == 125
    order = reply["predicted_order"]
    assert sorted(order) == list(range(len(points)))
    assert np.mean(actual[order[:8]]) > np.mean(actual[order[-8:]])
    for row in reply["certified"]:
        assert row["meets_threshold"] == (actual[row["index"]] >= .125)
    partial = rank_points(field, points, .125, 4)
    assert not partial["complete"]
    assert partial["selected_indices"] == order[:4]
    assert partial["certified"] == reply["certified"][:4]


def test_tied_points_preserve_input_order_and_zero_budget_has_no_decisions(field):
    points = [[0, 0, 0]] * 4
    reply = rank_points(field, points, 0, 0)
    assert reply["predicted_order"] == [0, 1, 2, 3]
    assert reply["certified"] == [] and not reply["complete"]
    assert rank_points(field, [], 0)["complete"]
    with pytest.raises(ValueError, match="ranking limit"):
        rank_points(field, points, 0, 65)
