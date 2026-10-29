"""Constants used by the deterministic FHX parser (moved from the legacy flat config)."""

from __future__ import annotations

# --- Chunking --------------------------------------------------------------

PARAMETER_BATCH_SIZE: int = 25        # parameter rows per LLM call
MAX_SECTION_CHARS: int = 24_000       # sections longer than this are split / truncated for the LLM
MIN_CODE_CHARS_TO_SUMMARIZE: int = 60  # skip LLM summaries for trivial one-liners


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
