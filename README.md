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
cp .env.example .env       # put your GenAI Studio key in GENAI_API_KEY
mkdir -p data/input && cp /path/to/*.fhx data/input/
uv run dds ping            # which models/transports/constrained output/tool calling work
uv run dds inspect --input data/input/PH-SEED-XFR.fhx          # what is in a file, and whether it can be documented
uv run dds run --input data/input/PH-SEED-XFR.fhx --class PH-SEED-XFR         # a model reads it, code checks it (minutes)
GENAI_MODEL_EXTRACT_ENABLED=0 uv run dds run --input ... --class ...          # code-only: seconds, no key
uv run dds serve --open    # upload page with the chat panel
uv run pytest              # golden tests skip themselves for any FHX that is absent
```
Works for **equipment module classes** and **batch phase classes**. Any other kind of export (a lone control module class,
a recipe) stops at the chunk stage with a plain message; `dds inspect` lists what it holds.

## System architecture

```text
┌──────────────────────────── USER LAYER ────────────────────────────┐
│  Browser: upload page + chat panel (src/api/static/index.html)      │
│  Terminal: `dds` command line (src/cli.py)                          │
└───────────────┬─────────────────────────────────────┬──────────────┘
                │ HTTP (localhost:8000)               │ direct call
┌───────────────▼──────────── SERVICE LAYER ──────────▼──────────────┐
│  FastAPI app (src/api/routes.py)                                    │
│   POST /upload · GET /jobs/{id} · /pdf · /docx · /flags · /inspect  │
│   POST /jobs/{id}/chat (any uploaded document) · /modules/.../chat   │
│   one background worker = one job at a time; MOCK_MODE for the UI   │
└───────────────────────────────┬────────────────────────────────────┘
                                │ run_pipeline()   (src/pipeline.py)
┌───────────────────────────────▼──────── PIPELINE LAYER ───────────┐
│ 1 CHUNK    src/ingest/    detect kind (EM | phase) -> split -> strip│
│ 2 READ     src/extract/   MODEL: many small parallel calls -> snap  │
│ 3 VERIFY   src/verify/    CODE reads the file independently; the two│
│                           must agree (verbatim, provenance, diff)    │
│ 4 EXPLAIN  src/generate/template.py   bullets from fixed templates  │
│ 5 REVIEW   src/review/    code rules (second-model review optional) │
│ 6 ASSEMBLE src/report/ + src/assemble/   PDF + Word + chat facts    │
└───────┬───────────────────────────────┬────────────────────────────┘
        │ reading, chat, switches       │ files
┌───────▼───────── MODEL LAYER ───┐ ┌───▼──────── STORAGE (all local) ─┐
│ src/llm/client.py                │ │ data/input     uploaded .fhx     │
│  retries, rate-limit backoff     │ │ data/chunks    labelled pieces   │
│  constrained JSON, reasoning     │ │ data/extracted verified JSON     │
│  stripped, response cache        │ │ data/generated draft, flags,     │
│ src/chat/  facts -> BM25 -> prompt│ │                chat facts       │
│       │                          │ │ data/output    PDF + Word        │
└───────┼──────────────────────────┘ │ logs/calls     audit trail       │
        ▼                            │ logs/cache     response cache    │
  Purdue GenAI Studio (on-prem)      └──────────────────────────────────┘
  gpt-oss:120b: read the file, chat; optional review
```

**Data flow.** The `.fhx` is saved to `data/input/`, its kind is detected (equipment module or phase class) and it is cut into chunks
(`index.json` records each chunk's source lines). A model reads the chunks into JSON (`EquipmentModule` or `PhaseClass`) with many small
parallel calls: transcription only, code finds every structure it can. Code then reads the same chunks independently and the model's JSON
is checked against that reading and against the chunk text; if they disagree the run stops and says where, so nothing unverified is
explained or shipped. The explanation bullets are written from the verified JSON by fixed templates, and the PDF and Word file are
assembled by code, so the same verified data always gives the same bytes. The **chat panel** searches facts built from that verified JSON
(BM25, in code), shows the best few to a model, then checks the answer against the facts it cited.
Code-only mode (`GENAI_MODEL_EXTRACT_ENABLED=0`) skips the model reader: it takes seconds and needs no key, but there is then no second reader.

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
| Code owns exactness, models own language | A model reads and transcribes; code splits the work, snaps near-copies to the source, verifies everything and writes the document |
| Nothing unverified reaches the document | Stage 3 stops the run; the explanation is written from the verified JSON only |
| Every claim is traceable | Each sentence carries a source tag back to a chunk and line; chat answers cite FHX lines and report sections |
| Models are swappable | One client; models are set in `.env` |
| Output is always a draft | Flags are phrased as questions; the PDF is stamped DRAFT |

**Deployment.** Everything runs on the local machine (`uv run dds serve`). The only network call is to Purdue GenAI Studio.
The app has no login, so keep it on localhost or an internal network. The only network calls are to Purdue GenAI Studio (the model reader and the chat); code-only mode sends nothing anywhere.

## Stages (each is also its own command)
| Stage | Command | Who does the work |
|---|---|---|
| 1 chunk | `dds chunk`, `dds inspect` | code: detects the kind, offset-preserving splitter, noise stripping, name index |
| 2 read | `dds extract` | LLM, many small parallel calls, transcription only; near-copies snapped to the source by code (`src/extract/runner.py` equipment module, `phase_runner.py` phase) |
| 3 verify | `dds verify` | code only: verbatim, provenance, answer-key coverage (CIP only), diff against the independent code reading (`src/verify/oracle.py`, `oracle_phase.py`) |
| 4 explain | `dds generate` | code: fixed sentence templates over the verified JSON (`GENAI_LLM_PROSE=1` for a model-written version) |
| 5 review | `dds review` | code flags (a different-family model optional: `GENAI_MODEL_REVIEW_ENABLED=1`) |
| 6 assemble | `dds assemble` | code: ReportLab PDF (diagrams, colour key, trends) and python-docx |
| chat | `POST /jobs/{id}/chat`, `dds ask` | about the file you uploaded, any type: code picks facts or passages, a model words the answer, code checks it |

Also: `dds run` (all stages), `dds schema` (JSON Schema contracts), `dds openapi`, `dds bakeoff`, `scripts/time_all.py` (times every file through a running server),
and an API (`uvicorn src.api:app`; `MOCK_MODE=true` for the web team).

## Layout
`src/ingest` chunker, detect, inspect, SFC walker, `src/schemas` contracts (EM and phase), `src/chat` retrieval and answer checking, `src/report` PDF builders for both kinds, `src/llm` client/retry/reasoning/logging, `src/extract`, `src/verify`, `src/generate`,
`src/review`, `src/assemble`, `src/api`, `src/pipeline.py`; `eval/` answer key, metrics, bake-off; `contracts/` JSON Schema + OpenAPI;
`legacy/` the original flat-file parser tooling (Excel/CSV exporters, LangChain extractor), kept for reference until its ideas are ported.
`src/ingest/fhx_parser.py` is that team's parser, still importable.

Read `DECISIONS.md` for what was decided, what was found in the real export, and what is still unverified.
