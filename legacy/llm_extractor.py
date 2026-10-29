"""Stage 2: LLM-based schema mapping and ST-code summarization.

The LLM receives one Stage 1 *section* at a time (module header, a batch of
parameters, one function block, one SFC command...) - never the whole file.

Two jobs:

* :meth:`LLMExtractor.extract_section` - map a section's compact FHX source
  text onto its Pydantic schema. Used by ``--mode llm`` and by the benchmark.
* :meth:`LLMExtractor.summarize_code` - describe embedded Structured Text
  (SFC actions, transitions, CALC/CND expressions) in plain English for the
  spec document. Used by ``--mode hybrid`` (default) and ``--mode llm``.

Every response is validated against Pydantic. Invalid output is retried up to
:data:`config.MAX_RETRIES` times with the validation error fed back.
Models without native structured output fall back to prompt-based JSON.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Optional

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from pydantic import BaseModel, ValidationError

from config import (
    GENAI_BASE_URL,
    MAX_OUTPUT_TOKENS,
    MAX_RETRIES,
    MODELS,
    REQUEST_TIMEOUT_S,
    SYSTEM_PARAMETER_DEFAULTS,
    TEMPERATURE,
    ModelConfig,
    assert_on_prem,
    get_api_key,
    resolve_model_id,
)
from schemas import SECTION_SCHEMAS, CodeSummary
from utils import extract_json, strip_reasoning

logger = logging.getLogger(__name__)

STRUCTURED_OUTPUT_METHOD: str = "function_calling"  # or "json_schema" / "json_mode"

FHX_MAPPING_RULES = """\
You convert Emerson DeltaV FHX configuration exports into a structured specification.

FHX syntax: blocks are `KEYWORD ATTR=value { PROP=value ... child blocks }`.
`T`/`F` mean True/False. Strings are double-quoted.

Mapping rules (apply exactly):
- Parameter rows come from `ATTRIBUTE NAME=x TYPE=t {...}` (declaration) plus
  `ATTRIBUTE_INSTANCE NAME=x { VALUE {...} }` (value). Some built-in parameters
  only have an ATTRIBUTE_INSTANCE.
- parameter_category = GROUP of the ATTRIBUTE ("" if none).
- connection_type: CONNECTION=INPUT -> "Input", OUTPUT -> "Output",
  INTERNAL_SOURCE -> "Internal read only", INTERNAL_SINK -> "Internal write only", absent -> "Internal".
- parameter_type from TYPE: BOOLEAN "Boolean", FLOAT "Floating point", UNICODE_STRING "String",
  ENUMERATION_VALUE "Named Set", UINT8/16/32 "8/16/32 bit unsigned integer",
  INT8/16/32 "8/16/32 bit signed integer", INTERNAL_REFERENCE "Internal reference".
  A VALUE with ENUM_SET is "Option bitstring".
- protected = true only when the ATTRIBUTE has CONFIGURABLE=F.
- linked = false for parameter rows.
- VALUE { CV=v } -> parameter_value v (T/F become "True"/"False").
- VALUE { SET=s STRING_VALUE=v } -> parameter_value "", named_set {set_name: s, named_value: v}.
- VALUE { ENUM_SET=s OPTIONn=T ... } -> parameter_value "", bitstring_set_name s,
  bitstring_flags = one {flag_name: "OPTIONn", value: true} per OPTIONn=T, in ascending n.
- VALUE { TYPE=EXPRESSION EXPRESSION="code" } -> parameter_value = the code verbatim, type "Expression".
- VALUE { REF=path } -> parameter_value = path.
- Alarms: VALUE { PRIORITY_NAME ENAB INV ATYP ALMATTR LIMATTR PARAM1 PARAM2 SUPPTIMEOUT ... }:
  priority=PRIORITY_NAME, enabled=ENAB, inverted=INV, alarm_type=ATYP, parameter_path=ALMATTR,
  limit_path=LIMATTR, p1_parameter_path=PARAM1, p2_parameter_path=PARAM2, limit=0 unless LIMIT given,
  linked = EXPOSE (default true), shelving_timeout = SUPPTIMEOUT minutes formatted
  "<days> Days <hours> Hours <minutes> Minutes", functional_classification "Not classified" when 0.
- In a parameter batch, an alarm instance becomes a row with parameter_type "Alarm",
  parameter_value = PRIORITY_NAME, linked = EXPOSE (default true), other fields default.
- Module header: description=DESCRIPTION, path=CATEGORY + "/" + NAME, execution_period = PERIOD + " sec",
  detail_graphic=DETAIL_DISPLAY, faceplate_graphic=INSTRUMENT_AREA_DISPLAY,
  signature_policy=ELECTRONIC_SIGNATURE_POLICY, algorithm_type: COMMAND_DRIVEN_ALGORITHM "Command Driven",
  STATE_DRIVEN_ALGORITHM "State Driven", FBD_ALGORITHM "FBD", SFC_ALGORITHM "SFC".
  history_recorders: one per HISTORY_DATA_POINT, value_recorded = "<instance NAME>.<FIELD>",
  display_rep/data_char title-cased (AUTOMATIC -> "Automatic"), period=SAMPLE_PERIOD_SECONDS,
  deviation=DEVIATION_LIMIT_FOR_COMPRESSION, at_least=RECORD_AT_LEAST_EVERY_MINUTES, compression=COMPRESSION_ENABLED.
- Commands (SFC composites): state_name = the COMMAND_SET enumeration ENTRY whose VALUE equals the
  trailing number of the command name (COMMAND_00002 -> VALUE=2). enabled = ENABLED CV. maximum_time = 0.
  is_start_step = (step NAME == INITIAL_STEP). action_expression=EXPRESSION verbatim,
  delay_expression = DELAY_EXPRESSION or DELAY_TIME, confirm_expression=CONFIRM_EXPRESSION,
  confirm_timeout=CONFIRM_TIME_OUT, action_type title-cased (ASSIGN -> "Assign"), qualifier=QUALIFIER.
  Transitions: expression verbatim, is_termination=TERMINATION, from_steps from STEP_TRANSITION_CONNECTION,
  to_steps from TRANSITION_STEP_CONNECTION.
- Function/module blocks: definition_name=DEFINITION, class_name=MODULE, ownership OWNED -> "Private",
  scan_multiplier 1 unless given. Their parameters are extracted separately: return "parameters": [].
- Copy code and expressions verbatim. Never invent values that are not in the source; use "" instead.
- Leave code_summary fields null.
"""

SUMMARY_SYSTEM = """\
You document Emerson DeltaV control logic for a pharmaceutical functional specification.
Given a Structured Text (ST) expression, write a concise plain-English description
(1-4 sentences) of what it does: conditions checked, parameters written, and the purpose.
Refer to parameters by name (e.g. HOLD_REQ, VALVE_1/SP_D). Do not speculate beyond the code.
"""


@dataclass
class LLMCallResult:
    """Outcome of one schema-constrained LLM call (including retries).

    Attributes:
        output: Validated Pydantic object, or ``None`` if every attempt failed.
        attempts: Number of model calls made.
        first_try_valid: Whether the first response validated without retry.
        used_native: Whether native structured output produced the result.
        seconds: Wall time across all attempts.
        output_tokens: Completion tokens reported by the API (0 if unknown).
        errors: Validation / API error messages, one per failed attempt.
    """

    output: Optional[BaseModel] = None
    attempts: int = 0
    first_try_valid: bool = False
    used_native: bool = False
    seconds: float = 0.0
    output_tokens: int = 0
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """True when a valid output was produced."""
        return self.output is not None

    @property
    def retries(self) -> int:
        """Number of retries after the first attempt."""
        return max(0, self.attempts - 1)


def _usage_tokens(msg: Any) -> int:
    meta = getattr(msg, "usage_metadata", None) or {}
    if meta.get("output_tokens"):
        return int(meta["output_tokens"])
    usage = (getattr(msg, "response_metadata", None) or {}).get("token_usage") or {}
    return int(usage.get("completion_tokens") or 0)


class LLMExtractor:
    """Schema-constrained extraction against one GenAI Studio model."""

    def __init__(self, model_name: str, available_models: Optional[list[str]] = None) -> None:
        """Create a client for ``model_name``.

        Args:
            model_name: Friendly name from :data:`config.MODELS` or a raw model ID.
            available_models: Live model IDs used to resolve the friendly name.
        """
        assert_on_prem(GENAI_BASE_URL)
        self.model_name = model_name
        self.cfg: ModelConfig = MODELS.get(model_name, ModelConfig(model_id=model_name))
        self.model_id = resolve_model_id(model_name, available_models)
        self._native_ok = self.cfg.structured_output
        self.llm = ChatOpenAI(
            model=self.model_id,
            api_key=get_api_key(),
            base_url=GENAI_BASE_URL,
            temperature=TEMPERATURE,
            timeout=REQUEST_TIMEOUT_S,
            max_retries=2,  # transport-level retries (timeouts, 5xx)
            max_tokens=MAX_OUTPUT_TOKENS,
        )
        logger.info("LLM extractor ready: %s -> %s (native structured output: %s)", model_name, self.model_id, self._native_ok)

    # ---- low-level calls ---------------------------------------------------

    def _call_native(self, schema: type[BaseModel], messages: list[BaseMessage]) -> tuple[BaseModel, int]:
        runnable = self.llm.with_structured_output(schema, method=STRUCTURED_OUTPUT_METHOD, include_raw=True)
        result = runnable.invoke(messages)
        tokens = _usage_tokens(result.get("raw"))
        if result.get("parsing_error") is not None or result.get("parsed") is None:
            raise ValueError(f"Structured output did not validate: {result.get('parsing_error')}")
        parsed = result["parsed"]
        if not isinstance(parsed, schema):
            parsed = schema.model_validate(parsed)
        return parsed, tokens

    def _call_json(self, schema: type[BaseModel], messages: list[BaseMessage]) -> tuple[BaseModel, int, str]:
        schema_json = json.dumps(schema.model_json_schema(), separators=(",", ":"))
        instruction = (
            "\n\nRespond with ONLY a JSON object (no prose, no markdown) that validates "
            f"against this JSON Schema:\n{schema_json}"
        )
        msgs = list(messages)
        msgs[0] = SystemMessage(content=str(messages[0].content) + instruction)
        reply = self.llm.invoke(msgs)
        text = strip_reasoning(str(reply.content))
        data = extract_json(text)
        return schema.model_validate(data), _usage_tokens(reply), text

    # ---- public API ----------------------------------------------------------

    def call(self, schema: type[BaseModel], system: str, user: str) -> LLMCallResult:
        """Call the model and validate its output, retrying on validation errors.

        Args:
            schema: Pydantic model the output must satisfy.
            system: System prompt.
            user: User prompt (the section content).

        Returns:
            An :class:`LLMCallResult`.
        """
        res = LLMCallResult()
        messages: list[BaseMessage] = [SystemMessage(content=system), HumanMessage(content=user)]
        start = time.perf_counter()
        while res.attempts < MAX_RETRIES + 1:
            res.attempts += 1
            raw_text = ""
            try:
                if self._native_ok:
                    try:
                        res.output, tokens = self._call_native(schema, messages)
                        res.used_native = True
                    except (ValidationError, ValueError):
                        raise
                    except Exception as exc:  # tool calling unsupported by this model/server
                        logger.warning("%s: native structured output unavailable (%s); using JSON prompting",
                                       self.model_id, type(exc).__name__)
                        self._native_ok = False
                        res.output, tokens, raw_text = self._call_json(schema, messages)
                else:
                    res.output, tokens, raw_text = self._call_json(schema, messages)
                res.output_tokens += tokens
                res.first_try_valid = res.attempts == 1
                break
            except (ValidationError, ValueError) as exc:
                err = str(exc)[:1500]
                res.errors.append(err)
                logger.info("%s: attempt %d invalid output (%s)", self.model_id, res.attempts, err.splitlines()[0][:160])
                if raw_text:
                    messages.append(AIMessage(content=raw_text[:4000]))
                messages.append(
                    HumanMessage(content=f"Your previous output was invalid:\n{err}\nReturn corrected JSON only.")
                )
            except Exception as exc:  # API / network error after transport retries
                res.errors.append(f"{type(exc).__name__}: {exc}"[:1500])
                logger.error("%s: API error on attempt %d: %s", self.model_id, res.attempts, type(exc).__name__)
        res.seconds = time.perf_counter() - start
        return res

    def extract_section(self, section: dict[str, Any]) -> LLMCallResult:
        """Map one Stage 1 section onto its schema.

        Args:
            section: A section dict from :func:`fhx_parser.parse_fhx_file`.

        Returns:
            The validated result (``output`` is ``None`` if all attempts failed).
        """
        schema = SECTION_SCHEMAS[section["kind"]]
        hints = ""
        if section["kind"] == "parameters":
            known = {
                p["parameter_name"]: SYSTEM_PARAMETER_DEFAULTS[p["parameter_name"]]
                for p in section["parsed"]["parameters"]
                if p["parameter_name"] in SYSTEM_PARAMETER_DEFAULTS and section["owner"] == ""
            }
            if known:
                hints = "\nBuilt-in DeltaV parameters in this batch (category, type, protected):\n" + "\n".join(
                    f"- {k}: {v[0]}, {v[1]}, {v[2]}" for k, v in known.items()
                )
        user = (
            f"Section: {section['title']}\nTarget schema: {schema.__name__}\n"
            f"{hints}\n\nFHX source:\n```\n{section['source_text']}\n```"
        )
        return self.call(schema, FHX_MAPPING_RULES, user)

    def summarize_code(self, code: str, context: str) -> LLMCallResult:
        """Summarize an embedded Structured Text expression in plain English.

        Args:
            code: The ST code.
            context: Where the code lives (e.g. ``COMMAND_00000 / S0010 / A0010: Clear OAR``).

        Returns:
            Result whose ``output`` is a :class:`schemas.CodeSummary`.
        """
        user = f"Location: {context}\n\nStructured Text:\n```\n{code}\n```"
        return self.call(CodeSummary, SUMMARY_SYSTEM, user)
