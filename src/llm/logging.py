"""Audit trail: one JSON file per model call (CLAUDE.md rule 6). The API key is never written."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

DEFAULT_LOG_DIR = Path("logs/calls")


def log_call(record: dict, log_dir: Path = DEFAULT_LOG_DIR) -> Path:
    """Write ``record`` to ``<log_dir>/<utc_iso>_<prompt_hash>.json`` and return the path."""
    log_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(UTC)
    record = {"timestamp": ts.isoformat(), **record}
    path = log_dir / f"{ts.strftime('%Y%m%dT%H%M%S%fZ')}_{record['prompt_hash']}.json"
    path.write_text(json.dumps(record, indent=2, default=str), encoding="utf-8")
    return path
