"""Provenance: where in the chunked source a fact came from."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, field_validator


class Strict(BaseModel):
    """Base for every schema: unknown fields are errors and instances are immutable."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class Provenance(Strict):
    """Pointer into a chunk file.

    ``block_path`` is ``<chunk id>/<child>/...``, e.g. ``COMMAND_00002/S0010/A0020``. The first
    segment is the chunk id from ``data/chunks/index.json``. Line numbers are 1-based source-file
    lines and are filled in by code, not by the model.
    """

    block_path: str
    chunk_file: str | None = None
    start_line: int | None = None
    end_line: int | None = None

    @field_validator("block_path")
    @classmethod
    def _non_empty(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("block_path must not be empty")
        return v
