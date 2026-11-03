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

## System architecture

```text
┌──────────────────────────── USER LAYER ────────────────────────────┐
│  Browser: upload page (src/api/static/index.html)                   │
│  Terminal: `dds` command line (src/cli.py)                          │
└───────────────┬─────────────────────────────────────┬──────────────┘
                │ HTTP (localhost:8000)               │ direct call
┌───────────────▼──────────── SERVICE LAYER ──────────▼──────────────┐
│  FastAPI app (src/api/routes.py)                                    │
│   POST /upload · GET /jobs/{id} (progress) · /pdf · /docx · /flags  │
│   one background worker = one job at a time; MOCK_MODE for the UI   │
└───────────────────────────────┬────────────────────────────────────┘
                                │ run_pipeline()   (src/pipeline.py)
┌───────────────────────────────▼──── PIPELINE LAYER ────────────────┐
│ 1 CHUNK    src/ingest/    splitter -> classify -> strip noise      │
│ 2 EXTRACT  src/extract/   parallel model calls -> snap to source   │
│ 3 VERIFY   src/verify/    verbatim, provenance, coverage, oracle   │
│ 4 GENERATE src/generate/  bullets + source tags + prose checks     │
│ 5 REVIEW   src/review/    code rules -> second-model questions     │
│ 6 ASSEMBLE src/report/ + src/assemble/   PDF + Word                │
└───────┬───────────────────────────────┬────────────────────────────┘
        │ prompts / JSON                │ files
┌───────▼───────── MODEL LAYER ───┐ ┌───▼──────── STORAGE (all local) ─┐
│ src/llm/client.py                │ │ data/input     uploaded .fhx     │
│  retries, rate-limit backoff     │ │ data/chunks    labelled pieces   │
│  constrained JSON, reasoning     │ │ data/extracted verified JSON     │
│  stripped, response cache        │ │ data/generated draft + flags     │
│       │                          │ │ data/output    PDF + Word        │
└───────┼──────────────────────────┘ │ logs/calls     audit trail       │
        ▼                            │ logs/cache     response cache    │
  Purdue GenAI Studio (on-prem)      └──────────────────────────────────┘
  gpt-oss:120b: extract, logic, write
  gemma4:26b-a4b: review
```

**Data flow.** The `.fhx` is saved to `data/input/` and cut into chunks (`index.json` records each chunk's source lines).
A model returns JSON for each chunk, and code checks it against that chunk. The verified JSON is the only input to the
writing stage. The bullets, the review questions and the verified JSON are assembled into the PDF and Word file.

**Cross-cutting parts**

| Part | Where | What it does |
|---|---|---|
| Contracts | `src/schemas/`, `contracts/*.json` | Typed JSON shapes between stages, shared with the web and Python teams |
| Configuration | `.env`, `src/config.py` | API key, model names, timeouts; no models or keys in code |
| Audit trail | `logs/calls/` | One JSON file per model call: prompt, response, model, tokens, time |
| Safety guard | `src/config.py` | The client refuses any host other than `genai.rcac.purdue.edu` |
| Eval | `eval/` | The answer key and the bake-off that compares models |
| Legacy | `legacy/`, `src/ingest/fhx_parser.py` | The Python team's original parser, kept for reference |

**Design principles**

| Principle | How it shows up |
|---|---|
| Code owns exactness, models own language | Stages 1, 3 and 6 are pure code; 2, 4 and 5 use models |
| Nothing unverified reaches the document | Stage 3 stops the run; stage 4 never sees raw data |
| Every claim is traceable | Each sentence carries a source tag back to a chunk and line |
| Models are swappable | One client; models are set in `.env` |
| Output is always a draft | Flags are phrased as questions; the PDF is stamped DRAFT |

**Deployment.** Everything runs on the local machine (`uv run dds serve`). The only network call is to Purdue GenAI Studio.
The app has no login, so keep it on localhost or an internal network.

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
