class WorldError(ValueError):
    """The world or requested operation violates the file format."""


class SurfaceIndexUnavailable(WorldError):
    """The stored asset has no complete indexed triangle evidence for this read."""
