"""The composites and module classes an export carries alongside the class being documented, listed by code.

An FHX export of one class also contains every library definition that class uses: composite function blocks, control
module classes, templates. This lists them with what the file says about each (category, description, how many
parameters it declares) and which one pulls it in, so an engineer can see what the class depends on. Nothing here is
interpreted; it is a table of what the export contains.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from src.ingest.splitter import children, read_props, split_blocks
from src.ingest.store import ChunkStore

_REF = re.compile(r'(?:DEFINITION|MODULE)="([^"]+)"')
_KIND = {"FUNCTION_BLOCK_DEFINITION": "Composite", "MODULE_CLASS": "Module class", "BATCH_EQUIPMENT_PHASE_CLASS": "Phase class",
         "FUNCTION_BLOCK_TEMPLATE": "Template"}


@dataclass(frozen=True)
class LinkedRow:
    name: str
    kind: str            # Composite | Module class | Phase class | Template
    category: str
    description: str
    parameters: int      # ATTRIBUTE blocks the definition declares
    used_by: str         # the documented class, another library item, or "not referenced"


def linked_rows(store: ChunkStore) -> list[LinkedRow]:
    """Every library block in the export (templates are counted but not listed), in source order."""
    lib = [e for e in store.entries if e.role == "library"]
    target = next(e for e in store.entries if e.role == "target")
    refs = {e.name: set(_REF.findall(store.text(e))) for e in [target, *lib]}
    direct = refs[target.name]
    rows: list[LinkedRow] = []
    for e in lib:
        if e.keyword == "FUNCTION_BLOCK_TEMPLATE":
            continue
        text = store.text(e)
        (blk, *_) = split_blocks(text)
        props = read_props(blk, text)
        n_attr = sum(1 for k in children(blk, text) if k.keyword == "ATTRIBUTE")
        if e.name in direct:
            used = f"the {'phase' if store.kind == 'phase' else 'class'}"
        else:
            via = sorted(o.name for o in lib if o.name != e.name and e.name in refs[o.name])
            used = f"via {via[0]}" if via else "not referenced"
        rows.append(LinkedRow(e.name, _KIND.get(e.keyword, e.keyword), blk.attrs.get("CATEGORY", ""), props.get("DESCRIPTION", ""), n_attr, used))
    return rows


def template_count(store: ChunkStore) -> int:
    return sum(1 for e in store.entries if e.role == "library" and e.keyword == "FUNCTION_BLOCK_TEMPLATE")
