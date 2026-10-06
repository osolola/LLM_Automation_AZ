# DeltaV Parsing Agent

LLM-assisted pipeline that converts Emerson DeltaV **FHX** configuration exports into structured,
tabular specification documents (JSON, Excel, CSV). Built for the Purdue Data Mine × AstraZeneca
"Transforming DeltaV" corporate partners project.

> **NDA data.** `.fhx` files and every derived output are AstraZeneca-confidential. The only network
> destination the code allows is Purdue GenAI Studio (`genai.rcac.purdue.edu`, on-prem). See
> [Data handling](#data-handling).

## Quick start

```bash
pip install -r requirements.txt
# 1. Put your GenAI Studio key in .env  ->  GENAI_API_KEY=sk-...
# 2. Check which model IDs exist on GenAI Studio and how ours resolve
python config.py
# 3. Deterministic parse only (no key needed) - good first check
python pipeline.py --mode parser
# 4. Parser + LLM plain-English summaries of the embedded ST code (default mode)
python pipeline.py --model qwen3-32b
# 5. Compare all four models
python benchmark.py
```

Put `.fhx` files in `input/`. Results go to `output/` (pipeline) and `results/` (benchmark).

## What an FHX file really looks like

The project brief describes the file as parameter tables with `Named Set` lines. That is the
layout of the **DeltaV printout** (the PDF report DeltaV generates for a class). The `.fhx` export itself is
**UTF-16LE text made of nested keyword blocks**:

```text
MODULE_CLASS NAME="_EM-EXAMPLE-CL" CATEGORY="Library/Equipment Module Classes/EXAMPLE_AREA"
{
  DESCRIPTION="Example Class Equipment Module"
  PERIOD=1
  FUNCTION_BLOCK NAME="COMMAND_00000" DEFINITION="__56A64F7B_09B67B18__" { ... }
  MODULE_BLOCK NAME="VALVE_1" MODULE="_VALVE_CLASS" { OWNERSHIP=OWNED }
  ATTRIBUTE NAME="A_COMMAND" TYPE=ENUMERATION_VALUE { GROUP="Operating" ... }
  COMMAND_DRIVEN_ALGORITHM { COMMAND_SET="EM_EXAMPLE" ... }
  ATTRIBUTE_INSTANCE NAME="A_COMMAND" { VALUE { SET="EM_EXAMPLE" STRING_VALUE="Undefined" } }
  ATTRIBUTE_INSTANCE NAME="MONITOR/HM01/T_EXPRESSION" { EXPOSE=T }
}
```

The parser converts this into the printout's tabular view. The main mapping rules, each checked
against the printout:

| Printout column | FHX source |
|---|---|
| Parameter Category | `GROUP` on the `ATTRIBUTE` |
| Connection Type | `CONNECTION`: `INTERNAL_SOURCE` → *Internal read only*, `INTERNAL_SINK` → *Internal write only*, `INPUT`/`OUTPUT`, absent → *Internal* |
| Parameter Type | `TYPE`: `UINT32` → *32 bit unsigned integer*, `INT16` → *16 bit signed integer*, `ENUMERATION_VALUE` → *Named Set*, … |
| Protected | `CONFIGURABLE=F` (not `READONLY`) |
| Parameter Value | `ATTRIBUTE_INSTANCE … VALUE { CV=… }` |
| Named Set / Named Value | `VALUE { SET=… STRING_VALUE=… }` |
| Option bitstring flags | `VALUE { ENUM_SET="$set" OPTIONn=T }` (only the set bits are exported) |
| Command table state | `COMMAND_0000N` → entry `VALUE=N` of the `COMMAND_SET` enumeration |
| Alarm shelving timeout | `SUPPTIMEOUT` in minutes (1438560 → *999 Days 0 Hours 0 Minutes*) |

Other details of the format that the parser handles:

- Long strings are split into adjacent literals (`"...Trans"` newline `"ition..."`) and must be joined.
- `""` inside a string is an escaped quote.
- `/* ... */` comments can appear anywhere, including after numbers (`time=1457516213/* "09-Mar-2016" */`) and around whole commented-out blocks.
- Contained blocks are configured through path-scoped overrides (`MONITOR/HM01/T_EXPRESSION`) layered on the definition's defaults. An override that only sets flags such as `EXPOSE=T` keeps the inherited value.
- The export includes the definitions the module depends on (composite templates, sub-module classes such as valves, enumeration sets). The main module is the one that no other module embeds.

## Architecture

```text
input/*.fhx
   │
   ▼  Stage 1: fhx_parser.py (deterministic, ~0.1 s)
   │    tokenizer → generic FhxNode tree → DeltaV semantics
   │    → full EquipmentModuleClass dict + 82 LLM-sized "sections"
   │
   ▼  Stage 2: llm_extractor.py (GenAI Studio via LangChain ChatOpenAI)
   │    • extract_section(): section FHX text → Pydantic schema (llm mode / benchmark)
   │    • summarize_code(): embedded Structured Text → plain English (hybrid + llm modes)
   │    native structured output → falls back to prompt-based JSON
   │    Pydantic validation, ≤3 retries with the validation error fed back
   │
   ▼  pipeline.py: assemble → EquipmentModuleClass.model_validate → export
        output/<module>_<mode>[_<model>].json
        output/<module>_<mode>[_<model>]_spec.xlsx   (12 sheets, printout style)
        output/<module>_<mode>[_<model>]_csv/        (one CSV per sheet)
        output/<module>_<mode>[_<model>]_report.md   (completeness + LLM stats)
        output/<module>_<mode>[_<model>]_llm_log.json
```

| File | Purpose |
|---|---|
| `config.py` | API settings, `MODELS` registry, `list_available_models()`, on-prem guard, built-in parameter defaults |
| `fhx_parser.py` | Stage 1 parser. `python fhx_parser.py input/x.fhx [--module NAME]` writes `output/<module>_stage1.json` |
| `schemas.py` | Pydantic schemas (the spec's models plus optional extras, see below) |
| `llm_extractor.py` | Stage 2 LLM calls, retries, JSON fallback |
| `pipeline.py` | Orchestrator and exporters |
| `benchmark.py` | Multi-model comparison |
| `utils.py` | Encoding detection, JSON extraction, `<think>` stripping, field flattening |

### Pipeline modes

| Mode | What the LLM does | Needs key |
|---|---|---|
| `parser` | Nothing. Deterministic output only | No |
| `hybrid` (default) | Writes plain-English summaries of every SFC action, transition and CALC/CND expression | Yes |
| `llm` | Maps every section onto the schema from raw FHX text, then summarizes. A section that fails validation 4 times falls back to Stage 1 output and is listed in the report | Yes |

`hybrid` is the recommended production mode: the structure is deterministic and verified, and the
LLM is used where it adds value (explaining ST code). `llm` mode exists so the benchmark can measure
how well each model handles the mapping itself.

Useful flags: `--input FILE_OR_DIR`, `--model NAME_OR_ID`, `--max-sections N` (llm mode, quick
tests), `--summary-limit N`.

### Sections sent to the LLM

The LLM never sees the whole file. Stage 1 creates one section per unit (82 for the sample file):
the header, the alarms, parameter batches of 25 (module, each block, the valve module block),
one per function block (metadata only), one per module block, and one per SFC command (steps,
actions, transitions and the command-set enumeration). Each section carries a compact FHX
rendering with graphics and layout removed (the largest is about 8.7k characters), plus the
deterministic result that the benchmark uses as ground truth.

### Schema additions

The schemas follow the project specification, plus these optional fields (all default to
`None` or empty, so spec-conformant JSON still validates):
`ModuleParameter.bitstring_set_name`; `AlarmParameter.limit_path/p1_parameter_path/p2_parameter_path`;
`StepAction.action_type/qualifier/code_summary`;
`SFCTransition.is_termination/from_steps/to_steps/code_summary`;
`CommandBlock.description`; `FunctionBlock.description/code_summary`; `ModuleBlock.description`.
Nested function blocks (e.g. `MONITOR/HM01`) are flattened into `function_blocks` with their full path as the name.

## Validation on the sample EM class

The Stage 1 output for the sample command-driven EM class provided by the project sponsor was compared field by field with its DeltaV printout:

- **Module parameter table: every parameter row matched, 0 mismatches** across value, category, connection type, parameter type and protected.
- Header, history recorders, all alarms (priority, path, type, shelving timeout) and the command table match.
- All SFC commands (steps, actions, transitions), all function blocks including nested hold-monitor, OAR, sentinel and cancel-wait composites, and the embedded valve module block were extracted.
- The parser also handles the embedded FBD control-module class (`--module <NAME>`) and warns, without crashing, on truncated files.

## Benchmarking

```bash
python benchmark.py                                   # all models, all sections
python benchmark.py --models qwen3-32b,mistral --max-sections 10
python benchmark.py --kinds command_block --summary-sample 5
python benchmark.py --ground-truth verified/MY_EM_CLASS.json   # manually verified file
```

| Metric | Definition |
|---|---|
| Field accuracy | % of ground-truth leaf fields reproduced exactly, after normalization (T/True/Yes, numeric strings). List items are matched by name, not position |
| Consensus accuracy | Agreement with the per-field majority vote across models (needs ≥ 2 models). Useful for new EM classes with no verified ground truth |
| Schema compliance | % of sections whose **first** response passed Pydantic validation |
| Retry rate | Retries per section, and % of sections that needed any |
| Latency | Mean seconds per section; total seconds per file |
| Code summarization | Flagged **MANUAL REVIEW**. Summaries are written to `results/code_summaries_<model>.csv` with an empty `reviewer_score_1to5` column |

The default ground truth is the Stage 1 output, which matches the printout as described above. For a
new EM class without a printout, either verify the parser JSON by hand and pass it with
`--ground-truth`, or rely on consensus accuracy.

Outputs: `results/benchmark_results.csv` (one row per model, including per-section-kind accuracy),
`results/benchmark_sections.csv` (one row per model × section, with mismatched field paths),
`results/raw_outputs_<model>.json`, and a formatted console report.

## Models

`config.MODELS` maps friendly names to GenAI Studio IDs: `deepseek-r1-32b`, `llama4`,
`qwen3-32b` and `mistral`. The default IDs are best guesses. At run time each name is resolved
against the live `/api/models` list using regex fallbacks (for example `llama4` falls back to
`llama3.3`). Run `python config.py` to see what each name resolves to, and edit `MODELS` if
needed. Per model:

- `structured_output`: try LangChain `with_structured_output` (tool calling) first. If the
  server rejects it, the extractor switches to prompt-based JSON for that model.
- `reasoning`: the model emits `<think>` blocks (DeepSeek-R1, Qwen3); these are stripped before JSON parsing.

## Adapting to other EM classes

The tree parser is generic and does not depend on module names. Things to check on a new class:

1. **Bitstring flag names.** FHX stores only `OPTIONn=T` for set bits, and the flag names live in
   DeltaV system sets that are not exported. Until `KNOWN_OPTION_SETS` in `config.py` is filled
   in from DeltaV Books Online, flags are reported as `OPTIONn`. The sample printout was not
   enough to pin down the bit-to-name order with confidence.
2. **Built-in parameters.** DeltaV adds parameters such as `BLOCK_ERR`, `STATE` and `EXEC_TIME`
   without an `ATTRIBUTE` declaration. Their category, type and protected flag come from
   `SYSTEM_PARAMETER_DEFAULTS` (taken from the sample printout). Unknown ones get a type
   inferred from their value; they are listed in the report and in `type_inferred_parameters`
   in the Stage 1 JSON.
3. **Values not stored in FHX.** The printout's command *Maximum Time* and *Scan Multiplier* are
   not in the export, so the DeltaV defaults (0 and 1) are used.
4. **Several root modules in one file.** Use `--module NAME` with `fhx_parser.py`. The pipeline
   picks the equipment module class that no other module embeds.

## Data handling

- `config.assert_on_prem()` refuses any base URL other than `genai.rcac.purdue.edu`.
- API keys are read from `.env` with python-dotenv and are never hard-coded. `.env` is git-ignored.
- Logs go to the console and to local `output/*.log` / `results/*.log` files. They record section
  IDs, timings and validation errors, but not FHX content. HTTP client loggers are set to WARNING.
- `.gitignore` excludes `input/`, `output/`, `results/` and `*.fhx`. Do not commit customer data.
- LLM code summaries are drafts. A DeltaV engineer must review them before they go into a
  controlled (GxP) specification.
