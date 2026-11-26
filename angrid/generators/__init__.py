"""Deterministic, unit-aware model generators with stable part identities."""

from .chair import (
    CHAIR_GENERATOR_VERSION,
    CHAIR_INPUT_SCHEMA,
    ChairParameters,
    connected_component_count,
    generate_chair,
    generate_chair_asset,
    iter_voxels,
    read_chair_asset,
    validate_chair_asset,
    write_chair_asset,
)

__all__ = [
    "CHAIR_GENERATOR_VERSION",
    "CHAIR_INPUT_SCHEMA",
    "ChairParameters",
    "connected_component_count",
    "generate_chair",
    "generate_chair_asset",
    "iter_voxels",
    "read_chair_asset",
    "validate_chair_asset",
    "write_chair_asset",
]
