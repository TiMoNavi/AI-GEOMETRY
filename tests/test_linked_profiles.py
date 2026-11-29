"""Indexed linked edits retain independent instances, rollback failures and detect stale poses."""

from contextlib import closing
from copy import deepcopy
from unittest.mock import patch

from angrid.application.documents import EMPTY_WORLD
from angrid.application.session import Session
from angrid.core.errors import WorldError
from angrid.core.world import read_json


def test_linked_update_is_atomic_and_keeps_original_instances(tmp_path):
    path = tmp_path/"linked.angrid"

    def invoke(name, **args):
        return session.invoke(name, args, expected_revision=session.revision)

    def edit(**args):
        return invoke("geometry-edit-linked-profiles", owner_id="left", base_version=session.world["version"], **args)

    with closing(Session(read_json(EMPTY_WORLD), db_path=path)) as session:
        ref = invoke("geometry-create-plate", width_m=.2, depth_m=.15, thickness_m=.025)["result"]["asset_ref"]
        members = [dict(role=name, entity_id=name, asset_ref=ref) for name in ("left", "right")]
        result = invoke("model-instantiate-geometry-assets", base_version=0, instances=[
            dict(entity_id=name, asset_ref=ref, translation_m=[.4*i, 0, 0]) for i, name in enumerate(("left", "right"))])
        assert result["status"] == "ok"
        binding = dict(reference_width_m=1., axis_u=[1, 0, 0], axis_v=[0, 1, 0], stretches=["left", "right"])
        before = deepcopy(session.world)
        original_put = session._store.put_asset
        def fail_on_second(*args, **kwargs):
            if fail_on_second.called:
                raise WorldError("simulated second index failure")
            fail_on_second.called = True
            return original_put(*args, **kwargs)
        fail_on_second.called = False
        initial_counts = [session._store.db.execute("select count(*) from "+t).fetchone()[0]
                          for t in ("assets", "geometry_blobs")]
        with patch.object(session._store, "put_asset", side_effect=fail_on_second):
            failed = edit(binding=binding, members=members, width_m=1.1)
        assert failed["status"] == "failed" and session.world == before
        assert initial_counts == [session._store.db.execute("select count(*) from "+t).fetchone()[0]
                                  for t in ("assets", "geometry_blobs")]
        result = edit(binding=binding, members=members, width_m=1.1)
        assert result["status"] == "ok", result.get("error")
        assert result["result"]["geometry_reads"]["source_blob_reads"] == 0
    with closing(Session.from_record(None, db_path=path)) as session:
        same = edit(width_m=1.1)
        assert same["status"] == "ok"
        assert same["result"]["geometry_reads"]["indexed_surface_face_reads"] == 0
        assert not same["result"]["step"]["geometry_edit"]["rebuilt_entities"]
        result = invoke("translate", base_version=session.world["version"], ids=["right"], delta=[0, .2, 0], unit="m")
        assert result["status"] == "ok"
        before = deepcopy(session.world)
        stale = edit(width_m=1.2)
        assert stale["status"] == "failed" and "rebind" in stale["error"]
        assert session.world == before
