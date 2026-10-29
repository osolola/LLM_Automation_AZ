"""Configuration: Purdue GenAI Studio API settings, model registry and paths.

Run ``python config.py`` to list the model IDs currently available on
GenAI Studio and see which ID each friendly model name resolves to.
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

PROJECT_DIR: Path = Path(__file__).resolve().parent
load_dotenv(PROJECT_DIR / ".env")

logger = logging.getLogger(__name__)

# --- API -------------------------------------------------------------------

GENAI_BASE_URL: str = "https://genai.rcac.purdue.edu/api"
GENAI_CHAT_COMPLETIONS_URL: str = f"{GENAI_BASE_URL}/chat/completions"
GENAI_MODELS_URL: str = f"{GENAI_BASE_URL}/models"

# Only Purdue-hosted endpoints may receive FHX content (NDA data).
ALLOWED_API_HOSTS: tuple[str, ...] = ("genai.rcac.purdue.edu",)

REQUEST_TIMEOUT_S: float = 600.0
MAX_RETRIES: int = 3          # validation retries per section
TEMPERATURE: float = 0.0
MAX_OUTPUT_TOKENS: int = 8192

# --- Paths -----------------------------------------------------------------

INPUT_DIR: Path = PROJECT_DIR / "input"
OUTPUT_DIR: Path = PROJECT_DIR / "output"
RESULTS_DIR: Path = PROJECT_DIR / "results"

# --- Chunking --------------------------------------------------------------

PARAMETER_BATCH_SIZE: int = 25        # parameter rows per LLM call
MAX_SECTION_CHARS: int = 24_000       # sections longer than this are split / truncated for the LLM
MIN_CODE_CHARS_TO_SUMMARIZE: int = 60  # skip LLM summaries for trivial one-liners


@dataclass(frozen=True)
class ModelConfig:
    """A model to benchmark.

    Attributes:
        model_id: Default GenAI Studio model ID (overridden by auto-resolution).
        match_patterns: Regexes tried in order against the live model list.
        structured_output: Try LangChain native structured output first.
        reasoning: Model emits ``<think>`` blocks that must be stripped.
    """

    model_id: str
    match_patterns: tuple[str, ...] = field(default_factory=tuple)
    structured_output: bool = True
    reasoning: bool = False


# Friendly name -> GenAI Studio model. IDs are best guesses; run
# ``python config.py`` to verify them against the live /api/models list.
MODELS: dict[str, ModelConfig] = {
    "deepseek-r1-32b": ModelConfig(
        model_id="deepseek-r1:32b",
        match_patterns=(r"^deepseek-r1:32b$", r"deepseek-r1.*32b", r"deepseek-r1"),
        structured_output=False,   # reasoning model; prompt-based JSON is more reliable
        reasoning=True,
    ),
    "llama4": ModelConfig(
        model_id="llama4:latest",
        match_patterns=(r"^llama4", r"llama-?4", r"llama3\.3", r"llama3"),
    ),
    "qwen3-32b": ModelConfig(
        model_id="qwen3:32b",
        match_patterns=(r"^qwen3:32b$", r"qwen3.*32b", r"qwen3"),
        reasoning=True,            # qwen3 may emit <think> blocks
    ),
    "mistral": ModelConfig(
        model_id="mistral:latest",
        match_patterns=(r"^mistral:latest$", r"mistral-small", r"mistral"),
    ),
}

DEFAULT_MODEL: str = "qwen3-32b"

# --- Option bitstring flag names ------------------------------------------
# FHX files store option bitstrings as ENUM_SET="$set" plus OPTIONn=T for set
# bits only; the flag names live in DeltaV system sets that are NOT exported.
# Fill these in from DeltaV Books Online to get named flags in the output, e.g.
#   "$module_error_opts": {0: "...", 1: "...", 2: "Algorithm Error"},
# Unmapped bits are reported as "OPTIONn".
KNOWN_OPTION_SETS: dict[str, dict[int, str]] = {}

# --- Built-in (system) parameters --------------------------------------------
# DeltaV adds these to SFC / command-driven modules without exporting an
# ATTRIBUTE declaration, so their category, type and protection are not in the
# FHX. Values below were verified against a DeltaV class printout.
# Format: name -> (parameter_category, parameter_type, protected)
SYSTEM_PARAMETER_DEFAULTS: dict[str, tuple[str, str, bool]] = {
    "ABNORM_ACTIVE": ("Alarm", "Boolean", True),
    "ACT_STEPS": ("Tuning", "String", True),
    "ACT_TRANS": ("Tuning", "String", True),
    "AUTO_ADVANCE": ("Tuning", "Boolean", False),
    "BAD_ACTIVE": ("Alarm", "Boolean", True),
    "BLOCK_ERR": ("Alarm", "Option bitstring", True),
    "COMMAND": ("Operating", "Named Set", True),
    "CONFIRM_FAIL": ("Operating", "Boolean", True),
    "ERROR": ("Operating", "Boolean", True),
    "EXEC_TIME": ("Misc", "32 bit signed integer", True),
    "INITIAL_STATE": ("Tuning", "Named Set", False),
    "MCOMMAND": ("Tuning", "Named Set", False),
    "MERROR": ("Operating", "Option bitstring", True),
    "MERROR_MASK": ("Tuning", "Option bitstring", False),
    "MSTATE": ("Operating", "Named Set", True),
    "MSTATUS": ("Operating", "Option bitstring", True),
    "MSTATUS_MASK": ("Tuning", "Option bitstring", False),
    "ONTIME": ("Misc", "Boolean", True),
    "RERROR": ("Operating", "Boolean", True),
    "STATE": ("Operating", "Named Set", True),
    "STATUS": ("Operating", "Option bitstring", True),
    "TIME": ("Operating", "Floating point", True),
    "VERSION": ("Operating", "32 bit unsigned integer", False),
}


def get_api_key() -> str:
    """Return the GenAI Studio API key from the environment.

    Raises:
        RuntimeError: If ``GENAI_API_KEY`` is missing or still the placeholder.
    """
    key = os.getenv("GENAI_API_KEY", "").strip()
    if not key or key.startswith("<"):
        raise RuntimeError(
            "GENAI_API_KEY is not set. Put your Purdue GenAI Studio key in "
            f"{PROJECT_DIR / '.env'} (GENAI_API_KEY=sk-...)."
        )
    return key


def assert_on_prem(url: str) -> None:
    """Refuse to send data anywhere except Purdue GenAI Studio.

    Args:
        url: The base URL about to be used for an API call.

    Raises:
        RuntimeError: If the host is not in :data:`ALLOWED_API_HOSTS`.
    """
    host = re.sub(r"^https?://", "", url).split("/")[0].split(":")[0]
    if host not in ALLOWED_API_HOSTS:
        raise RuntimeError(f"Refusing to send NDA data to non-Purdue host: {host}")


def fetch_available_models() -> list[str]:
    """Fetch the model IDs available on GenAI Studio.

    Returns:
        Sorted list of model IDs.
    """
    from openai import OpenAI

    assert_on_prem(GENAI_BASE_URL)
    client = OpenAI(api_key=get_api_key(), base_url=GENAI_BASE_URL, timeout=60)
    return sorted(m.id for m in client.models.list().data)


def resolve_model_id(friendly_name: str, available: list[str] | None) -> str:
    """Map a friendly model name to the closest available GenAI Studio ID.

    Args:
        friendly_name: Key of :data:`MODELS`, or a raw model ID.
        available: Live model IDs, or ``None`` to skip resolution.

    Returns:
        The resolved model ID (falls back to the configured default ID).
    """
    cfg = MODELS.get(friendly_name)
    if cfg is None:
        return friendly_name  # caller passed a raw model ID
    if not available:
        return cfg.model_id
    if cfg.model_id in available:
        return cfg.model_id
    for pattern in cfg.match_patterns:
        matches = [m for m in available if re.search(pattern, m, re.IGNORECASE)]
        if matches:
            return sorted(matches, key=len)[0]
    logger.warning("No live model matched %s; using default ID %s", friendly_name, cfg.model_id)
    return cfg.model_id


def list_available_models() -> list[str]:
    """Print all GenAI Studio model IDs and how each benchmark model resolves.

    Returns:
        The list of available model IDs.
    """
    available = fetch_available_models()
    print(f"{len(available)} models available at {GENAI_MODELS_URL}:")
    for model_id in available:
        print(f"  {model_id}")
    print("\nBenchmark model resolution:")
    for name, cfg in MODELS.items():
        resolved = resolve_model_id(name, available)
        status = "OK" if resolved in available else "NOT FOUND - edit MODELS in config.py"
        print(f"  {name:<18} -> {resolved:<30} [{status}]")
    return available


if __name__ == "__main__":
    list_available_models()
