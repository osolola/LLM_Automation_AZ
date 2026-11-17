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
    max_concurrency: int = 12  # most model calls in flight at once; the client backs off if the server rate-limits
    start_concurrency: int = 8  # how many to start with before growing toward the maximum
    reasoning_extract: str = "low"  # reasoning effort for copy-style extraction calls ('' = server default)
    cache: bool = False       # reuse identical earlier calls (temperature 0); load_settings turns it on
    llm_prose: bool = False   # write 6.1.5 to 6.1.7 with a model instead of code templates (output then varies run to run)
    model_review_enabled: bool = False  # add a second model's review questions (vague and varying), off by default
    model_extract_enabled: bool = True   # a model reads the file; code reads it independently and the two must agree (False = code-only)
    model_chat: str = ""      # model that answers engineers' questions in the chat panel (falls back to model_generate)

    @property
    def uses_model(self) -> bool:
        """True if a normal run calls a model at all. By default none does: code reads, writes and checks everything."""
        return self.llm_prose or self.model_review_enabled or self.model_extract_enabled

    @property
    def chat_model(self) -> str:
        return self.model_chat or self.model_generate or self.model_extract


def load_settings(*, require_key: bool = True) -> Settings:
    """Build :class:`Settings` from the environment.

    Raises:
        RuntimeError: If ``GENAI_API_KEY`` is missing or still the placeholder, and ``require_key`` is true. A run that
            uses no model (the default) passes ``require_key=False``.
    """
    key = os.getenv("GENAI_API_KEY", "").strip()
    if key.startswith("<"):
        key = ""
    if require_key and not key:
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
        max_concurrency=max(1, int(os.getenv("GENAI_MAX_CONCURRENCY", "12"))),
        start_concurrency=max(1, int(os.getenv("GENAI_START_CONCURRENCY", "8"))),
        reasoning_extract=os.getenv("GENAI_REASONING_EXTRACT", "low").strip().lower(),
        cache=os.getenv("GENAI_CACHE", "1").strip().lower() not in ("0", "false", "no"),
        llm_prose=os.getenv("GENAI_LLM_PROSE", "0").strip().lower() in ("1", "true", "yes"),
        model_review_enabled=os.getenv("GENAI_MODEL_REVIEW_ENABLED", "0").strip().lower() in ("1", "true", "yes"),
        model_extract_enabled=os.getenv("GENAI_MODEL_EXTRACT_ENABLED", "1").strip().lower() not in ("0", "false", "no"),
        model_chat=os.getenv("GENAI_MODEL_CHAT", ""),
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
