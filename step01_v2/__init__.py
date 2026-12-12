"""Opt-in, offline experimental spatial compiler; no production entry point."""
from .compiler import SpatialIrError, compile_slice, replay_slice

__all__ = ["SpatialIrError", "compile_slice", "replay_slice"]
