"""Settings loaded from ``.env``. Models are configuration, never code."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_DIR / ".env")


@dataclass(frozen=True)
class Settings:
    base_url: str
    api_key: str = ""
    model_extract: str = ""
    model_generate: str = ""
    model_logic: str = ""
    model_review: str = ""
    timeout_s: float = 300.0  # per HTTP call; shared GPUs can be slow to load a large model
    max_concurrency: int = 3  # parallel model calls; GenAI Studio rate-limits, so keep this small
    cache: bool = False       # reuse identical earlier calls (temperature 0); load_settings turns it on


def load_settings() -> Settings:
    """Build :class:`Settings` from the environment.

    Raises:
        RuntimeError: If ``GENAI_API_KEY`` is missing or still the placeholder.
    """
    key = os.getenv("GENAI_API_KEY", "").strip()
    if not key or key.startswith("<"):
        raise RuntimeError(
            "GENAI_API_KEY is not set. Copy .env.example to .env and put your Purdue "
            f"GenAI Studio key in {PROJECT_DIR / '.env'}."
        )
    return Settings(
        base_url=os.getenv("GENAI_BASE_URL", "https://genai.rcac.purdue.edu").rstrip("/"),
        api_key=key,
        model_extract=os.getenv("GENAI_MODEL_EXTRACT", ""),
        model_generate=os.getenv("GENAI_MODEL_GENERATE", ""),
        model_logic=os.getenv("GENAI_MODEL_LOGIC", ""),
        model_review=os.getenv("GENAI_MODEL_REVIEW", ""),
        timeout_s=float(os.getenv("GENAI_TIMEOUT_S", "300")),
        max_concurrency=max(1, int(os.getenv("GENAI_MAX_CONCURRENCY", "3"))),
        cache=os.getenv("GENAI_CACHE", "1").strip().lower() not in ("0", "false", "no"),
    )


# Only Purdue-hosted endpoints may receive FHX content (NDA data).
ALLOWED_API_HOSTS: tuple[str, ...] = ("genai.rcac.purdue.edu",)


def assert_on_prem(url: str, allowed: tuple[str, ...] = ALLOWED_API_HOSTS) -> None:
    """Refuse to send data anywhere except Purdue GenAI Studio.

    Raises:
        RuntimeError: If the host of ``url`` is not in ``allowed``.
    """
    from urllib.parse import urlparse

    host = urlparse(url).hostname or ""
    if host not in allowed:
        raise RuntimeError(f"Refusing to send NDA data to non-Purdue host: {host!r}")
