# Jev octree-region experiment

This experiment is isolated from the AnGrid application and MCP tool flow. It tests whether Jev can rank anonymous octree regions for four targets in the room sample: the whole chair, its backrest, its seat, and its legs.

## Data boundary

The source room is anonymized and merged into one mesh before voxelization. Jev receives only candidate-region bounds, occupancy state, and three orthographic ASCII projections of boundary voxels. It does not receive source node IDs, face ownership, or the private answer map.

The local scorer retains the `prepare()` face-owner map. `chair` uses the source chair mesh. Seat, backrest, and legs use the existing asset-local height bands around 0.515 m and 0.570 m. Octree ground truth is conservative: a region is positive when its stored surface references include a target source face.

## Run the offline upper bound

From the repository root:

```powershell
python -m experiments.jev_selection.run baseline --pitch 0.25 --depth 2
```

This compares a complete maximum-depth selection walk with a coarse candidate enumeration followed by an exact walk restricted to oracle-positive regions. Oracle numbers are an upper bound on region selection quality. They are not Jev results. The JSON also records build, enumeration, and traversal timings.

## Run Jev

Set `TYPESAFE_API_KEY` in the local shell, then run:

```powershell
$env:TYPESAFE_API_KEY = '...'
python -m experiments.jev_selection.run jev --pitch 0.25 --depth 2
```

The live run sends one `POST /v1/systemone` request to the official TypeSafe API. It batches a Noul question for each target-region pair and writes only model probabilities, token usage, request time, and evaluation metrics. The key is read from the environment and is never written to output. Review API pricing and usage in the TypeSafe account before running.

Threshold and top-k summaries report region precision/recall, target-face-reference recall, visited octree nodes, and estimated node-visit speedup. The estimated speedup includes the coarse selection pass and the subsequent restricted walk. It excludes Jev latency, which is reported separately. Any missed candidate remains a recall failure. These results do not establish a complete geometric measurement unless the selected regions cover all geometry required by that measurement.

## Scope

The default Jev request uses a 0.25 m voxel pitch and a depth-2 candidate grid. The offline baseline also includes 0.25 m and 0.10 m variants at depth 3. This experiment does not change AnGrid runtime behavior, dependencies, or tests. A useful live Jev result should be repeated with transformed samples and other target sizes before proposing an application integration.

## Offline result so far

The source chair faces were mapped privately to the candidate regions. These are oracle upper bounds, with selection-node visits plus the restricted full-depth walk compared against a full walk:

| Voxel pitch | Candidate depth | Candidate regions | Full walk visits | Oracle total visits | Node-visit reduction |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 0.25 m | 2 | 16 | 3,001 | 436 | 6.9× |
| 0.25 m | 3 | 76 | 3,001 | 294–368 | 8.2–10.2× |
| 0.10 m | 3 | 98 | 26,009 | 1,417–1,787 | 14.6–18.4× |

All oracle selections covered the target face references. The 0.10 m tree had 16,004 stored nodes and reached depth 6. In a serial local run, cold candidate enumeration and encoding took about 0.16 s, while the full octree walk took about 0.02 s. These measurements show potential work reduction for later geometry operations. They do not show a wall-clock speedup for this sample, and Jev latency is still unmeasured. No Jev API key was available during this run, so no live model answer is included.
