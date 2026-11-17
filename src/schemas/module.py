"""EquipmentModule: the typed contract between extraction and everything downstream."""

from __future__ import annotations

from typing import Literal

from src.schemas.source import Provenance, Strict


class Action(Strict):
    id: str
    description: str
    qualifier: str
    expression: str
    # Required but nullable on purpose: a model must answer every transcribed field (null = not in the source).
    confirm_expression: str | None
    delay_expression: str | None
    provenance: Provenance


class Step(Strict):
    name: str
    description: str
    is_initial: bool
    actions: list[Action]
    provenance: Provenance


class Transition(Strict):
    name: str
    description: str
    expression: str
    provenance: Provenance


class Command(Strict):
    name: str  # HOLD | CLOSED | CIP for this class; other classes use other command names
    block: str  # COMMAND_000NN
    enum_value: int
    enabled_default: bool
    steps: list[Step]
    transitions: list[Transition]
    provenance: Provenance


class Alarm(Strict):
    parameter: str
    priority: str
    alarm_type: str
    enabled: bool
    alm_attr: str
    param1: str | None
    param2: str | None
    exposed: bool
    provenance: Provenance


class Monitor(Strict):
    slot: str  # HM_01..HM_16 / SM_01..SM_16
    kind: Literal["hold", "sentinel"]
    configured: bool
    description: str | None
    enabled_by: list[str]
    provenance: Provenance


class HistorySetting(Strict):
    parameter: str
    enabled: bool
    sample_period_seconds: int
    record_at_least_every_minutes: int
    compression_enabled: bool
    data_characteristic: str
    data_representation: str
    deviation_limit: float
    provenance: Provenance


class EmbeddedModule(Strict):
    name: str
    module_class: str
    description: str
    ownership: str
    provenance: Provenance


class ClassMetadata(Strict):
    name: str
    category: str
    description: str
    period: int
    type: str
    sub_type: str
    primary_control_display: str
    instrument_area_display: str
    detail_display: str
    nvm: bool
    electronic_signature_policy: str
    last_modified_by: str
    last_modified_at: str
    provenance: Provenance


class FailLogicBranch(Strict):
    order: int
    condition: str
    fail_value: str
    failure_text: str
    # Enclosing conditions, outermost first, each prefixed 'IF ' (branch sits in the THEN part) or
    # 'ELSE ' (branch sits in the ELSE part of that condition). Empty for the outermost IF.
    reached_via: list[str]
    provenance: Provenance


class EquipmentModule(Strict):
    kind: Literal["em"] = "em"
    metadata: ClassMetadata
    enumeration: dict[int, str]
    commands: list[Command]
    alarms: list[Alarm]
    monitors: list[Monitor]
    history: list[HistorySetting]
    embedded_modules: list[EmbeddedModule]
    fail_logic: list[FailLogicBranch]
