"""PhaseClass: the typed contract for a DeltaV batch phase class (the sibling of EquipmentModule).

A phase has no enumeration of commands. Its behaviour is five SFC logics (run, hold, stop, abort, restart) plus a fail
monitor, so it reuses the equipment module's Step / Action / Transition / FailLogicBranch / Alarm / HistorySetting types.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, TypeAdapter

from src.schemas.module import Alarm, EquipmentModule, FailLogicBranch, HistorySetting, Step, Transition
from src.schemas.source import Provenance, Strict


class PhaseMetadata(Strict):
    name: str
    category: str
    description: str
    partners: int                      # PARTNERS= in the export (the number of phase partners)
    electronic_signature_policy: str
    last_modified_by: str
    last_modified_at: str
    provenance: Provenance


class PhaseParameter(Strict):
    name: str
    type: str                          # BATCH_PARAMETER_REAL, UNICODE_STRING, ...
    direction: str                     # INPUT | OUTPUT | ...
    group: str
    description: str | None
    provenance: Provenance


class SfcLogic(Strict):
    """One of the phase's state logics: a function block whose definition is a Sequential Function Chart."""

    name: str                          # RUN_LOGIC | HOLD_LOGIC | STOP_LOGIC | ABORT_LOGIC | RESTART_LOGIC
    description: str
    definition: str                    # the composite it is an instance of, e.g. C_H_SBRX_PBRX
    steps: list[Step]
    transitions: list[Transition]
    provenance: Provenance


class HoldCondition(Strict):
    slot: str                          # HM_01 .. HM_16
    description: str | None            # from the CND_DESC block; 'Not Used' for spare slots
    expression: str
    configured: bool                   # False when the condition is the constant FALSE
    provenance: Provenance


class SentinelLink(Strict):
    slot: str                          # SM_01 ..
    monitored: str                     # SM_DESC_nn reference, e.g. /EM_AGIT
    condition_ref: str                 # SM_CND_nn reference, e.g. //#EM_AGIT#/FAILURE
    failed_ref: str | None             # SM_FAIL_nn reference, if present
    configured: bool                   # False when the reference points at the #DUMMY# placeholder
    provenance: Provenance


class PhaseReference(Strict):
    """A phase class named in the logic (e.g. ``'^/CLASS.CV' = "PH-PROD-INOC"``). The export has no partner list."""

    name: str
    referenced_in: list[str]           # block paths such as HOLD_LOGIC/T0040
    provenance: Provenance


class PhaseClass(Strict):
    kind: Literal["phase"] = "phase"
    metadata: PhaseMetadata
    parameters: list[PhaseParameter]
    logics: list[SfcLogic]
    fail_logic: list[FailLogicBranch]
    hold_conditions: list[HoldCondition]
    sentinels: list[SentinelLink]
    phase_references: list[PhaseReference]
    alarms: list[Alarm]
    history: list[HistorySetting]


ModuleSpec = Annotated[EquipmentModule | PhaseClass, Field(discriminator="kind")]
_SPEC = TypeAdapter(ModuleSpec)


def load_spec(text: str) -> EquipmentModule | PhaseClass:
    """Parse extracted JSON of either kind. JSON written before ``kind`` existed is an equipment module."""
    import json

    data = json.loads(text)
    data.setdefault("kind", "em")
    return _SPEC.validate_python(data)
