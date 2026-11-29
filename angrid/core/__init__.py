"""Shared core types and validation helpers."""

from .errors import WorldError
from .validation import finite_number

__all__ = ["WorldError", "finite_number"]
