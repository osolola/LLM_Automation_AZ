# DeltaV FHX to DDS pipeline (LLM Automation team)

Turns a DeltaV `.fhx` export into draft sections 6.1.5 to 6.1.7 of a Detailed Design Specification (.docx): command
descriptions, failure and alarm behavior, an operation overview, and review flags for an engineer. **Output is a draft for engineer review, never
approved or final.** The tables of sections 6.1.1 to 6.1.4 come from `fhx2dds` (the Python team) and are not rebuilt here.

> **NDA data.** `.fhx` files and everything derived from them are AstraZeneca-confidential. `data/`, `logs/`, `*.fhx` are git-ignored.
> The only network destination the code allows is Purdue GenAI Studio (`genai.rcac.purdue.edu`).

## Quick start
```bash
brew install uv            # or see https://docs.astral.sh/uv/
uv sync
cp .env.example .env       # then put your GenAI Studio key in GENAI_API_KEY
mkdir -p data/input && cp /path/to/_EM-CIPDRN-CL.fhx data/input/
uv run dds ping            # which models/transports/constrained output/tool calling work
uv run dds run --input data/input/_EM-CIPDRN-CL.fhx --class _EM-CIPDRN-CL
uv run pytest              # golden tests skip themselves if the FHX is absent
```

## Stages (each is also its own command)
| Stage | Command | Who does the work |
|---|---|---|
| 1 chunk | `dds chunk` | code: offset-preserving splitter, noise stripping, name index |
| 2 extract | `dds extract` | LLM, one chunk per call, transcription only |
| 3 verify | `dds verify` | code only: verbatim, provenance, answer-key coverage, diff against a code-built oracle |
| 4 generate | `dds generate` | LLM, from the verified JSON only; every sentence carries a provenance tag |
| 5 review | `dds review` | code flags first, then a model from a different family |
| 6 assemble | `dds assemble` | code: python-docx |

Also: `dds schema` (JSON Schema contracts), `dds openapi`, `dds bakeoff`, and an API (`uvicorn src.api:app`; `MOCK_MODE=true` for the web team).

## Layout
`src/ingest` chunker, `src/schemas` contracts, `src/llm` client/retry/reasoning/logging, `src/extract`, `src/verify`, `src/generate`,
`src/review`, `src/assemble`, `src/api`, `src/pipeline.py`; `eval/` answer key, metrics, bake-off; `contracts/` JSON Schema + OpenAPI;
`legacy/` the original flat-file parser tooling (Excel/CSV exporters, LangChain extractor), kept for reference until its ideas are ported.
`src/ingest/fhx_parser.py` is that team's parser, still importable.

Read `DECISIONS.md` for what was decided, what was found in the real export, and what is still unverified.
