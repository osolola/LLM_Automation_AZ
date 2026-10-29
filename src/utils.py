"""Shared helpers: logging, file decoding, JSON extraction, value normalization."""

from __future__ import annotations

import json
import logging
import re
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, TypeVar

T = TypeVar("T")


def setup_logging(log_dir: Path | None = None, level: int = logging.INFO, name: str = "pipeline") -> None:
    """Configure console logging and, optionally, a local log file.

    Logs stay on the local machine. Never log FHX contents above DEBUG level.

    Args:
        log_dir: Directory for ``<name>.log``; ``None`` for console only.
        level: Logging level.
        name: Log file stem.
    """
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if log_dir is not None:
        log_dir.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(log_dir / f"{name}.log", encoding="utf-8"))
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        handlers=handlers,
        force=True,
    )
    # Third-party HTTP loggers would otherwise print request details.
    for noisy in ("httpx", "httpcore", "openai", "langchain"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def read_text_auto(path: Path) -> str:
    """Read a text file, detecting UTF-16 (DeltaV's default export), UTF-8 or cp1252.

    Args:
        path: File to read.

    Returns:
        Decoded text with ``\\r\\n`` normalized to ``\\n``.
    """
    raw = path.read_bytes()
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = raw.decode("utf-16")
    elif raw.startswith(b"\xef\xbb\xbf"):
        text = raw.decode("utf-8-sig")
    elif len(raw) > 1 and raw[1:2] == b"\x00":
        text = raw.decode("utf-16-le")  # BOM-less UTF-16
    else:
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("cp1252")
    return text.replace("\r\n", "\n").replace("\r", "\n")


_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def strip_reasoning(text: str) -> str:
    """Remove ``<think>...</think>`` blocks emitted by reasoning models.

    Args:
        text: Raw model output.

    Returns:
        The output without reasoning blocks (an unterminated block is dropped too).
    """
    text = _THINK_RE.sub("", text)
    if "<think>" in text.lower():
        text = text[: text.lower().index("<think>")]
    return text.strip()


def extract_json(text: str) -> Any:
    """Extract the first JSON object or array from free-form LLM output.

    Args:
        text: Model output that may contain prose, code fences or think blocks.

    Returns:
        The parsed JSON value.

    Raises:
        ValueError: If no valid JSON value can be found.
    """
    text = strip_reasoning(text)
    candidates = [m.group(1) for m in _FENCE_RE.finditer(text)] + [text]
    for cand in candidates:
        cand = cand.strip()
        try:
            return json.loads(cand)
        except json.JSONDecodeError:
            pass
        start = min((i for i in (cand.find("{"), cand.find("[")) if i >= 0), default=-1)
        if start < 0:
            continue
        try:
            value, _ = json.JSONDecoder().raw_decode(cand[start:])
            return value
        except json.JSONDecodeError:
            continue
    raise ValueError("No valid JSON found in model output")


@contextmanager
def timer() -> Iterator[dict[str, float]]:
    """Context manager that records elapsed wall time in ``result['seconds']``.

    Yields:
        A dict populated with ``seconds`` on exit.
    """
    result: dict[str, float] = {}
    start = time.perf_counter()
    try:
        yield result
    finally:
        result["seconds"] = time.perf_counter() - start


def chunked(items: list[T], size: int) -> list[list[T]]:
    """Split a list into consecutive chunks of at most ``size`` items.

    Args:
        items: The list to split.
        size: Maximum chunk length.

    Returns:
        List of chunks.
    """
    return [items[i : i + size] for i in range(0, len(items), size)]


def safe_filename(name: str) -> str:
    """Make a string safe to use as a file name on Windows and POSIX.

    Args:
        name: Arbitrary name.

    Returns:
        Sanitized name.
    """
    return re.sub(r'[<>:"/\\|?*\s]+', "_", name).strip("_") or "unnamed"


def normalize_value(value: Any) -> Any:
    """Normalize a scalar for field-level comparison between extractions.

    Booleans and boolean-like strings become ``bool``; numeric strings become
    ``float``; other strings are whitespace-collapsed and case-folded.

    Args:
        value: Any scalar.

    Returns:
        Normalized value.
    """
    if value is None:
        return ""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return float(value)
    s = re.sub(r"\s+", " ", str(value)).strip()
    low = s.lower()
    if low in ("true", "t", "yes"):
        return True
    if low in ("false", "f", "no"):
        return False
    try:
        return float(s)
    except ValueError:
        return low


# Keys used to align list items by identity instead of position.
_IDENTITY_KEYS: tuple[str, ...] = ("parameter_name", "name", "action_id", "flag_name", "value_recorded", "command")


def flatten(obj: Any, prefix: str = "", skip_keys: frozenset[str] = frozenset()) -> dict[str, Any]:
    """Flatten nested dicts/lists into ``path -> normalized scalar``.

    List items that are dicts are keyed by an identity field (e.g. the
    parameter name) so that two extractions in different orders still align.

    Args:
        obj: JSON-like value.
        prefix: Path prefix (used in recursion).
        skip_keys: Field names to omit (e.g. LLM-only summaries).

    Returns:
        Flat mapping of field paths to normalized values.
    """
    out: dict[str, Any] = {}
    if isinstance(obj, dict):
        for key, val in obj.items():
            if key in skip_keys:
                continue
            out.update(flatten(val, f"{prefix}.{key}" if prefix else key, skip_keys))
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            ident = str(idx)
            if isinstance(item, dict):
                for k in _IDENTITY_KEYS:
                    if item.get(k) not in (None, ""):
                        ident = str(item[k])
                        break
            out.update(flatten(item, f"{prefix}[{ident}]", skip_keys))
    else:
        out[prefix] = normalize_value(obj)
    return out


def write_json(path: Path, data: Any) -> None:
    """Write JSON with UTF-8 encoding and stable indentation.

    Args:
        path: Destination file.
        data: JSON-serializable value.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
