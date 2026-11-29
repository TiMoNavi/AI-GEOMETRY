# AnGrid generators

This package contains deterministic tools that create geometry asset candidates independently of a world snapshot.

## generate_chair_asset

Call the generate_chair_asset(args) function with the JSON fields in CHAIR_INPUT_SCHEMA. Dimensions use metres and must align to the requested voxel size. A non-aligned size raises an error instead of silently rounding the requested geometry.

The version-1 chair has one object ID and six stable part IDs. Each part contains an exact axis-aligned box in metres and its lossless half-open occupancy runs [y, z, x_start, x_end]. Part runs have disjoint occupied cells. These are asset-local coordinates, so they do not imply a new world.entities format or add an entity to an existing v1 world.

The default chair occupies 1,216 cells at 25 mm and 9,728 cells at 12.5 mm. Its bounds are 0.40 × 0.40 × 0.80 m and its volume is 0.019 m³ at either resolution. The asset reference is a SHA-256 content identifier. Save or restore the complete manifest with the write_chair_asset and read_chair_asset functions.

The shared session registers `generate_chair_asset` as an asset write. Call `read_geometry_asset` to inspect its x-run manifest. To place it in the scene, pass the candidate reference to `instantiate_geometry_asset`. The session converts the candidate into a six-part native octree asset, stores its content reference and commits the instance as a world edit. [Session integration](../application/session.py) · [Native geometry conversion](../geometry/assets/native_geometry.py)
