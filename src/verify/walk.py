"""Walk any extracted spec (EM or phase) and yield every object that carries a provenance, with its field path."""

from __future__ import annotations

from collections.abc import Iterator

from src.schemas.source import Provenance, Strict


def iter_objects(model: Strict, path: str = "") -> Iterator[tuple[str, Strict]]:
    """Yield ``(field_path, object)`` for ``model`` and every nested object that has a ``provenance`` field.

    Paths read ``commands[0].steps[1].actions[2]``; the top-level object itself is skipped (it has no provenance).
    Parents come before their children, in field order, so the walk is deterministic.
    """
    for name, value in model:
        if name == "provenance":
            continue
        items = [(f"{path}{name}[{i}]", v) for i, v in enumerate(value)] if isinstance(value, list) else [(f"{path}{name}", value)]
        for p, v in items:
            if isinstance(v, Strict):
                if "provenance" in type(v).model_fields:
                    yield p, v
                yield from iter_objects(v, p + ".")


def iter_provenance(model: Strict) -> Iterator[tuple[str, Provenance]]:
    for path, obj in iter_objects(model):
        yield path, obj.provenance
