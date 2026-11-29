"""Read normalized, asset-local binary64 triangles by their immutable source face IDs."""

from numbers import Integral

from ..core.errors import SurfaceIndexUnavailable, WorldError
from ..core.geometry_reads import current_geometry_reads


def write_faces(db, part_key, expected_count, triangles):
    import numpy as np

    points = np.asarray(triangles, dtype="<f8", order="C")
    if points.shape != (expected_count, 3, 3) or not np.isfinite(points).all():
        raise WorldError("surface index requires one finite triangle per recorded face")
    db.execute("DELETE FROM surface_face_sets WHERE part=?", (part_key,))
    db.execute("INSERT INTO surface_face_sets VALUES (?,?)", (part_key, expected_count))
    db.executemany("INSERT INTO surface_faces VALUES (?,?,?)",
                   ((part_key, i, triangle.tobytes()) for i, triangle in enumerate(points)))


def read_faces(db, part_key, expected_count, face_ids):
    import numpy as np

    if face_ids is not None:
        if isinstance(face_ids, (str, bytes, bytearray)):
            raise WorldError("face_ids must be an iterable of integers")
        try:
            requested = list(face_ids)
        except TypeError as error:
            raise WorldError("face_ids must be an iterable of integers") from error
        if any(isinstance(i, bool) or not isinstance(i, Integral) or not 0 <= i < expected_count
               for i in requested):
            raise WorldError("surface face ID outside the recorded part")
        requested = list(map(int, requested))

    published = db.execute("SELECT face_count FROM surface_face_sets WHERE part=?", (part_key,)).fetchone()
    if published != (expected_count,):
        raise SurfaceIndexUnavailable("stored surface face index is unavailable or incomplete")
    select = "SELECT face_id,vertices FROM surface_faces WHERE part=?"
    reads = current_geometry_reads.get()
    def checked_rows(cursor):
        for index, body in cursor:
            if reads is not None:
                reads.indexed_surface_face_reads += 1
                reads.indexed_surface_face_bytes += len(body)
            if len(body) != 72:
                raise SurfaceIndexUnavailable("invalid indexed triangle size")
            yield index, body

    if face_ids is None:
        packed = bytearray()
        rows = db.execute(select + " ORDER BY face_id", (part_key,))
        for expected_id, (index, body) in enumerate(checked_rows(rows)):
            if expected_id != index:
                raise SurfaceIndexUnavailable(f"missing indexed triangle {expected_id}")
            packed.extend(body)
        if len(packed) != expected_count * 72:
            raise SurfaceIndexUnavailable("stored surface face count differs from the recorded part")
    else:
        unique = sorted(set(requested))
        found = {}
        # Also works with SQLite's older default of 999 variables per query.
        for start in range(0, len(unique), 512):
            ids = unique[start:start + 512]
            marks = ",".join("?" for _ in ids)
            rows = db.execute(select + f" AND face_id IN ({marks})", [part_key, *ids])
            found.update(checked_rows(rows))
        try:
            packed = b"".join(found[index] for index in requested)
        except KeyError as error:
            raise SurfaceIndexUnavailable(f"missing indexed triangle {error.args[0]}") from error
    return np.frombuffer(packed, dtype="<f8").reshape((-1, 3, 3))
