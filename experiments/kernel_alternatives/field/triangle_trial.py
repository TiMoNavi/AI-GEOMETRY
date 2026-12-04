"""Real archived sphere, sampled with the same triangle distance used for fallback."""
from hashlib import sha256
from math import ceil
from time import perf_counter
import json
import numpy as np
import trimesh
from threadpoolctl import threadpool_limits
from vtkmodules.util.numpy_support import numpy_to_vtk, numpy_to_vtkIdTypeArray, vtk_to_numpy
from vtkmodules.vtkCommonCore import vtkDoubleArray, vtkPoints, vtkSMPTools, vtkVersion
from vtkmodules.vtkCommonDataModel import vtkCellArray, vtkPolyData
from vtkmodules.vtkFiltersCore import vtkImplicitPolyDataDistance

from cases import CUBE, DOMAIN, HERE, Z_UP
from bench import Field, THRESHOLD, runtimes


def mesh_oracle(mesh):
    points = vtkPoints()
    points.SetData(numpy_to_vtk(np.ascontiguousarray(mesh.vertices), deep=True))
    cells = vtkCellArray()
    cells.SetData(3, numpy_to_vtkIdTypeArray(np.ascontiguousarray(mesh.faces.reshape(-1), dtype=np.int64), deep=True))
    data = vtkPolyData()
    data.SetPoints(points)
    data.SetPolys(cells)
    fun = vtkImplicitPolyDataDistance()
    fun.SetInput(data)

    def distance(arr, unused=None):
        arr = np.ascontiguousarray(arr)
        values = vtkDoubleArray()
        fun.FunctionValue(numpy_to_vtk(arr), values)
        return vtk_to_numpy(values).copy()
    return distance


def run():
    file = CUBE.with_name("A-sphere.glb")
    mesh = trimesh.load_scene(file, process=False).to_mesh()
    mesh.apply_transform(Z_UP)
    mesh.apply_translation(-mesh.bounds.mean(axis=0))
    mesh.merge_vertices()
    assert mesh.is_watertight and mesh.is_winding_consistent and mesh.volume > 0
    start = perf_counter()
    direct = mesh_oracle(mesh)
    direct(np.array([[0., 0., 0.]]))
    index_ms = (perf_counter()-start)*1000
    rng = np.random.default_rng(42422)
    selected = rng.integers(0,len(mesh.faces),512)
    edge = mesh.triangles_center[selected] + mesh.face_normals[selected] * rng.uniform(-.002, .004, (512,1))
    samples = {"uniform":rng.uniform(-DOMAIN, DOMAIN, (512, 3)), "near_triangle_1mm":edge}
    verify = np.vstack([arr[::32] for arr in samples.values()])
    unsigned = np.concatenate([trimesh.proximity.closest_point_naive(mesh, p[None])[1] for p in verify])
    independent = np.where(mesh.contains(verify), -unsigned, unsigned)
    max_disagreement = float(np.max(np.abs(direct(verify) - independent)))
    assert max_disagreement < 1e-9
    results = {"mesh_sha256":sha256(file.read_bytes()).hexdigest(), "vertices":len(mesh.vertices),
               "triangles":len(mesh.faces), "vtk":vtkVersion.GetVTKVersion(), "vtk_backend":vtkSMPTools.GetBackend(),
               "independent_points":len(verify),"max_oracle_disagreement_m":max_disagreement,
               "vtk_index_build_ms":index_ms,"pitches":{}}
    for cells in (16, 32):
        start = perf_counter()
        field = Field(None, cells, direct)
        build_ms = (perf_counter()-start)*1000
        row = dict(build_ms=build_ms, bytes=field.values.nbytes, pitch_m=field.spacing, probes={})
        results["pitches"][str(cells)] = row
        for label, pts in samples.items():
            truth = direct(pts)
            interp = field.interpolated(pts)
            lo,hi = field.interval(pts)
            assert (lo <= truth).all() and (hi >= truth).all()
            decision = truth >= THRESHOLD
            assert np.array_equal(field.decide(pts, None, direct), decision)
            times = runtimes([("direct",lambda: direct(pts) >= THRESHOLD),
                              ("interp",lambda: field.interpolated(pts) >= THRESHOLD),
                              ("safe_then_mesh",lambda: field.decide(pts, None, direct))], 21, 1)
            save = times["direct"]["p50_ms"] - times["safe_then_mesh"]["p50_ms"]
            row["probes"][label] = dict(n=len(pts), truth_positive=int(decision.sum()),
                interp_false_pass=int(np.count_nonzero((interp >= THRESHOLD)&~decision)),
                interp_false_fail=int(np.count_nonzero((interp < THRESHOLD)&decision)),
                p95_error_m=float(np.quantile(np.abs(truth - interp),.95)),
                fallback_count=int(np.sum((lo < THRESHOLD)&(hi >= THRESHOLD))),
                certified_wrong=0, times=times, break_even_batches=ceil(build_ms/save) if save > 0 else None)
            print(cells,label,build_ms,row["probes"][label]["break_even_batches"],flush=True)
    (HERE/"triangle_results.json").write_text(json.dumps(results,indent=2,allow_nan=False)+"\n",encoding="utf8")


if __name__ == "__main__":
    vtkSMPTools.SetBackend("Sequential")
    vtkSMPTools.Initialize(1)
    with threadpool_limits(1):
        run()
