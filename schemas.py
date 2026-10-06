"""Pydantic output schemas for DeltaV Equipment Module Class specifications.

The core models follow the project specification. A few *optional* fields were
added (``action_type``, ``qualifier``, ``from_steps``/``to_steps``,
``code_summary``, ``set_name``) because the FHX export carries that information
and it is useful in a spec document. All additions default to ``None`` / empty,
so any JSON matching the original specification still validates.
"""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field


class NamedSetValue(BaseModel):
    """The named set (enumeration) a parameter uses and its current value."""

    set_name: str
    named_value: str


class BitStringFlag(BaseModel):
    """One flag of an option bitstring parameter."""

    flag_name: str
    value: bool


class ModuleParameter(BaseModel):
    """One row of a DeltaV parameter table."""

    parameter_name: str
    parameter_value: str = ""
    linked: bool = False
    parameter_category: str = ""
    connection_type: str = "Internal"
    parameter_type: str = ""
    protected: bool = False
    named_set: Optional[NamedSetValue] = None
    bitstring_flags: Optional[list[BitStringFlag]] = None
    bitstring_set_name: Optional[str] = None


class AlarmParameter(BaseModel):
    """An alarm parameter (e.g. FAIL_ALM, MODULE_ALM)."""

    name: str
    linked: bool = True
    limit: float = 0.0
    priority: str = ""
    enabled: bool = True
    inverted: bool = False
    parameter_path: str = ""
    alarm_type: str = ""
    shelving_timeout: str = ""
    functional_classification: str = ""
    limit_path: str = ""
    p1_parameter_path: str = ""
    p2_parameter_path: str = ""


class StepAction(BaseModel):
    """An action inside an SFC step."""

    action_id: str
    description: str = ""
    action_expression: str = ""
    delay_expression: str = ""
    confirm_expression: str = ""
    confirm_timeout: str = ""
    action_type: Optional[str] = None
    qualifier: Optional[str] = None
    code_summary: Optional[str] = None


class SFCStep(BaseModel):
    """A step of a Sequential Function Chart."""

    name: str
    description: str = ""
    is_start_step: bool = False
    actions: list[StepAction] = Field(default_factory=list)


class SFCTransition(BaseModel):
    """A transition of a Sequential Function Chart."""

    name: str
    description: str = ""
    expression: str = ""
    is_termination: bool = False
    from_steps: list[str] = Field(default_factory=list)
    to_steps: list[str] = Field(default_factory=list)
    code_summary: Optional[str] = None


class CommandBlock(BaseModel):
    """A command composite (SFC) of a command-driven equipment module."""

    name: str
    state_name: str = ""
    maximum_time: float = 0.0
    enabled: bool = True
    description: str = ""
    steps: list[SFCStep] = Field(default_factory=list)
    transitions: list[SFCTransition] = Field(default_factory=list)


class FunctionBlock(BaseModel):
    """A function block or composite block contained in the module."""

    name: str
    path: str = ""
    definition_name: str = ""
    object_type: str = "Function Block"
    scan_multiplier: int = 1
    description: str = ""
    parameters: list[ModuleParameter] = Field(default_factory=list)
    expression_code: Optional[str] = None
    code_summary: Optional[str] = None


class ModuleBlock(BaseModel):
    """An embedded module block (e.g. a valve control module)."""

    name: str
    path: str = ""
    class_name: str = ""
    ownership_type: str = ""
    description: str = ""
    parameters: list[ModuleParameter] = Field(default_factory=list)


class HistoryRecorder(BaseModel):
    """A continuous-historian collection point configured on the module."""

    value_recorded: str
    enabled: bool = True
    display_rep: str = ""
    data_char: str = ""
    period: int = 0
    deviation: int = 0
    at_least: int = 0
    compression: bool = False


class ModuleHeader(BaseModel):
    """Top-level module metadata."""

    name: str
    description: str = ""
    path: str = ""
    algorithm_type: str = ""
    execution_period: str = ""
    detail_graphic: str = ""
    faceplate_graphic: str = ""
    signature_policy: str = ""
    history_recorders: list[HistoryRecorder] = Field(default_factory=list)


class EquipmentModuleClass(BaseModel):
    """The complete parsed equipment module class."""

    header: ModuleHeader
    parameters: list[ModuleParameter] = Field(default_factory=list)
    alarm_parameters: list[AlarmParameter] = Field(default_factory=list)
    function_blocks: list[FunctionBlock] = Field(default_factory=list)
    module_blocks: list[ModuleBlock] = Field(default_factory=list)
    command_blocks: list[CommandBlock] = Field(default_factory=list)
    command_table: list[dict] = Field(default_factory=list)


# --- Wrapper models used as LLM targets for batched sections -----------------


class ParameterBatch(BaseModel):
    """A batch of parameter-table rows (LLM extraction target)."""

    parameters: list[ModuleParameter]


class AlarmBatch(BaseModel):
    """A batch of alarm parameters (LLM extraction target)."""

    alarms: list[AlarmParameter]


class CodeSummary(BaseModel):
    """Plain-English summary of an embedded Structured Text expression."""

    summary: str = Field(description="1-4 sentence plain-English description of what the code does.")


# Maps a Stage-1 section kind to the Pydantic model the LLM must produce.
SECTION_SCHEMAS: dict[str, type[BaseModel]] = {
    "header": ModuleHeader,
    "parameters": ParameterBatch,
    "alarms": AlarmBatch,
    "function_block": FunctionBlock,
    "module_block": ModuleBlock,
    "command_block": CommandBlock,
}
