# DECISIONS

One dated entry per architectural decision: what, why, what was rejected.

## 2026-10-20: Use Purdue GenAI Studio as the model endpoint
Claude is not approved for Purdue use, so the pipeline runtime calls GenAI Studio
(`genai.rcac.purdue.edu`, Ollama + Open WebUI). Models are set in `.env`; swapping one is a config change.

## 2026-10-20: Restructure the Python team's parser into src/; keep it as chunker and oracle
The existing flat-file "DeltaV Parsing Agent" is migrated into the CLAUDE.md layout. `fhx_parser.py` moves to
`src/ingest/` and becomes the chunker base and, later, an independent oracle that checks LLM extraction. It never
writes the document. The Excel/CSV exporters duplicate `fhx2dds`, so `pipeline.py`, `benchmark.py`,
`llm_extractor.py`, `schemas.py` and `config.py` move to `legacy/` until their ideas are ported (Steps 3, 5, 9).
Rejected: building a second chunker from scratch (the tokenizer already handles `""`, comments and split literals);
keeping LangChain (dropped in favour of httpx for per-call logging and transport control).

## 2026-10-20: Step 1, chunker built on our own offset-preserving splitter
`src/ingest/splitter.py` walks the text tracking string state (`""` is a literal quote) and `/* */` or `(* *)` comments,
and keeps source offsets and line numbers; the legacy tokenizer drops both. Verified on the real export: 24 top-level
blocks, 4828/4828 braces, 282 ATTRIBUTE and 397 ATTRIBUTE_INSTANCE inside the class. Findings that change the design:
- `COMMAND_0000N` and `MONITOR` in the class are ~200-char stubs. Their SFC steps and the `FAIL_EXPRESSION` live in the
  top-level `FUNCTION_BLOCK_DEFINITION` they point at, so each sub-chunk is the child block **plus its resolved
  definition**. Extra derived chunks (all exact subsets of the source): `HEADER`, `FAIL_EXPRESSION`, `ALARMS`,
  `HISTORY`, `ATTRIBUTE_LIST`. The 8 child blocks are still exactly the 8 named in CLAUDE.md.
- Each chunk records the source line of every chunk line (`lines` in index.json), so provenance line numbers are filled
  in by code and survive noise stripping. Models never produce line numbers.
- Rejected: reusing the legacy tokenizer for chunking (no offsets); adding `""`-unescaping to the stored chunks
  (chunks stay byte-faithful, the verifier accepts either spelling).

## 2026-10-20: Step 2, schemas
As specified, plus: `Action.delay_expression` (the source says what each action waits for before it starts, which the prose
needs), `FailLogicBranch.reached_via` (the enclosing conditions, see the finding below), `ReviewFlag.category/source`
(Appendix A needs a category and the deterministic flags must be told apart from model flags), `Sentence.paragraph`,
`SpecDraft.status` (always "DRAFT - for engineer review", CLAUDE.md rule 9). `Provenance` line fields are optional
because code fills them.

## 2026-10-20: Finding, FAIL_EXPRESSION is more nested than CLAUDE.md 4.5 says
CLAUDE.md describes six sequential `else` checks. The source nests branches 4 to 6 under `IF (A_COMMAND != UNDEFINED)`:
branch 4 (`ACT_IDX > '/ACT_MAX.CV'`) is inside it, branch 5 (`PREV_CMD != A_TARGET`, then the command-enabled test) is in the ELSE
of branch 4, and branch 6 is the ELSE of `A_COMMAND != UNDEFINED`, so it is reached only when no command is selected. The six
branches and their order match CLAUDE.md; `reached_via` records the nesting and the answer key checks it. Ask the mentor
whether the description in CLAUDE.md 4.5 should be corrected. The logic also lives inside the MONITOR composite
definition (`FUNCTION_BLOCK FAIL_EXPRESSION` of type CALC), not in the class body; provenance paths use `MODULE_CLASS/FAIL_EXPRESSION/BRANCH_n`.

## 2026-10-20: Finding, "configured monitor" means "enabled by command logic"
The HOLD command assigns FALSE to every HM/SM slot except HM_01, so "referenced by command logic" would make all 32
slots configured. Definition used: a slot is configured when some command assigns it TRUE. That gives exactly HM_01 and SM_01
(both enabled by CLOSED and CIP), matching CLAUDE.md 4.7. Sentinel slots have no description in the class file.

## 2026-10-20: Other findings from the real export, for the mentor
- Every command has an extra `T0010` transition and an `EXIT` action in each step, and HOLD has `T0010`, `T0020` and `END`;
  CLAUDE.md 4.4 lists only the `END` transitions. All three commands default to `ENABLED=T` in the definition, even though HOLD's
  last step "enables" CLOSED and CIP.
- CLOSED `S0000/A0020`'s confirm expression wraps across two lines in the source (CLAUDE.md shows it on one line).

## 2026-10-20: Step 3, LLM client
httpx (LangChain dropped). OpenAI-compatible path first, Ollama-native on 404, remembered per session. Constrained output
is requested via `response_format`; if the server rejects it the schema is appended to the prompt and `constrained=False`.
Reasoning is stripped before parsing and logged separately. Every call writes `logs/calls/<utc>_<hash>.json` without the key.
No API key was available when this was built, so `dds ping` has **not** been run against GenAI Studio. The four open questions in
CLAUDE.md section 6 are still open. Tested only against a mock transport.

## 2026-10-20: Step 4 and 5, extraction and verification
Extraction is LLM-only (one chunk per call, prompts in `src/extract/prompts`). Verification is pure code: verbatim substring
checks (accepting `"` or the FHX-escaped `""`), provenance resolution, counts and values against `eval/answer_key.yaml`, and a
diff against `src/verify/oracle.py`. The oracle is built from the chunks with the new splitter, not from the legacy
`FhxModuleExtractor`; it never writes the document and exists to check the LLM and to supply test fixtures. Deliberate
exception to "no normalization": logic conditions the source wraps over several lines are compared with whitespace collapsed
(`condition`, `fail_value`, `failure_text`, `reached_via`), characters still exact. The suite catches planted errors (one character
changed in an expression, a quote changed, swapped fail branches, extra configured monitor, missing alarm, bad provenance).
Not yet done: running a real model through extraction. The tests use a scripted model that answers from the oracle, so they prove
the plumbing and the verifiers, not extraction quality.

## 2026-10-20: Step 6, generation
Input is the verified module JSON only (a test fails if `src/generate` imports `src.ingest`). Three commands are written in
separate calls, 6.1.6 in three (fail logic, alarms, monitors), 6.1.7 in one. After each call `verify_prose` runs plus
section checks (first-match-wins stated, branches in evaluation order, every alarm and configured monitor named). One retry with the
specific problems; a second failure keeps the text, sets `needs_review` and adds a flag. Section numbers follow BUILD_PLAN
(6.1.7 = Operation Overview; review flags go to Appendix A), not CLAUDE.md 1.2 where 6.1.7 is Review Flags.

## 2026-10-20: Step 7, review
Code flags run first and appear in every run: `DUP-<A>-<B>` (identical expression and description in two commands, with a note when only
operator message text differs; fires on CLOSED/CIP), `SLOTS-UNUSED`, `EMPTY-<display>`, `UNREF-<command>` (note: this also fires for HOLD, which no
other command enables; kept because the plan lists it, phrased as a question). `draft_flags` also re-checks the draft in code (tags and numbers not in
the module, branch order by provenance, first-match-wins, alarms and commands covered), which is how the planted errors (a changed value, two swapped
branches) are caught without a model. The model reviewer must be a different family from the generator (`ReviewerFamilyError`, override
`--allow-same-family` for experiments only). A flag whose summary asserts a defect is rejected by the schema and sent back to the model.
Not measured: how well any real model reviews. The planted-error score for models comes from the bake-off (task D).

## 2026-10-20: Step 8, assembly
python-docx. Style follows BUILD_PLAN (Arial 10, shaded header row `BFBFBF`, black single borders); the human-written DDS actually uses grey `BFBFBF`
borders and Times New Roman defaults, so all style values sit in one dict (`STYLE` in `docx_builder.py`) if the mentor wants them matched.
`--provenance endnote` (default) puts a per-section traceability table at the end; `inline` keeps `[tags]` in the text. `--merge` appends to an
existing .docx after a page break, or falls back to standalone with a notice. Structure was checked by reading the .docx back; **the document has not
been opened in Word or rendered**, so page layout, column widths and field codes (Page N of M) are unconfirmed.

## 2026-10-20: Step 9, eval
`eval/answer_key.yaml` (typed from CLAUDE.md section 4, corrected where the file differs), `eval/metrics.py` (all scored by code), `eval/run_bakeoff.py`
(4 tasks, N models, `runs` per cell, JSON plus markdown). Task B scores `fail_order_score` and `first_match_stated` separately, as planned. Task D
scores planted-error recall with string tests on the model's flags (changed value "97", swapped branches, omitted HORN_ALM). The tests prove the
metrics separate a good scripted model from a bad one; **no real model has been benchmarked yet**, so there is no results table to paste here.
Run `uv run dds bakeoff` once `.env` has a key.

## 2026-10-20: Step 10, API
FastAPI, one worker thread (shared GPUs, simple queue), SSE at `/jobs/{id}/events`, `MOCK_MODE=true` serves `tests/fixtures/mock_spec_draft.json`
(an invented demo module, not AstraZeneca data) and progresses through the six stages by elapsed time. `contracts/openapi.json` via `dds openapi`.
No authentication and permissive CORS for localhost UIs only: keep it on an internal network. `POST /jobs` only accepts files inside `data/input/`.
`dds run` and the API share `src/pipeline.py`.

## 2026-10-20: Open items before anything is called done
1. No `.env`/API key was available, so nothing has run against GenAI Studio. Run `dds ping`, record the four unknowns from CLAUDE.md section 6
   here, then `dds run` and `dds bakeoff`.
2. The answer key and golden tests embed facts from the AstraZeneca export. Decide whether this repository may hold them (README says no customer data).
3. Second EM class (generalization test) not attempted; `verify_all` skips the answer-key check for any class other than the keyed one.
4. Verification mode (existing DDS vs current FHX) and retrieval over past sections are not started.

## 2026-10-22: First live run against GenAI Studio (key from `.env`, Purdue network)
`dds ping`: all four configured models answer on the **OpenAI-compatible path** (`/api/chat/completions`); no Ollama fallback needed. Constrained
JSON output works for `qwen3-coder`, `phi4` and `qwq:32b-fp16`; `gpt-oss:latest` returns an empty answer when constrained (200 OK, no error), so the
client now detects an empty constrained reply, falls back to a prompt-embedded schema and remembers it per model. Tool calling is accepted by all four.
33 models are listed. **`gpt-oss:120b` and `llama4:latest` did not answer within 150 to 240 s** (probably loading or queued on the shared GPUs);
the others answered in 10 to 100 s. Timeouts are now configurable (`GENAI_TIMEOUT_S`, default 300) and `dds ping` gives up per model.
Models used for the test run: extract `qwen3-coder:latest`, generate and logic `qwq:32b-fp16`, review `phi4:latest`. `gpt-oss:latest` (20B) was
tried for generation and is unreliable (empty or untagged output, long answers); it is not recommended.

Extraction (qwen3-coder, qwq for fail logic), checked by `dds verify`: every section parsed on the first attempt, but verification still fails
(19 of 1146 checks). Findings:
- **Optional schema fields were silently skipped.** With constrained decoding the model omitted every key not marked required, so all alarm
  `param1/param2` and every `confirm_expression`/`delay_expression` came back null (30 failures). Fix: transcribed-but-nullable fields are now
  required-but-nullable in the schema. This is a general rule for the Python and web teams' contracts too.
- **Long comment banners are not copied exactly.** The model shortens runs of `=` characters in `(* ... *)` comments inside message-setting
  expressions (4 verbatim failures). Prompt wording did not fix it, as the plan predicted. Open question: snap near-matches to the exact source
  span in code, or accept and flag. Not done.
- **Fail logic is unstable.** `qwq` returned 8, 5 and 6 branches on three runs, wrote `failure_text` as `"""x"""` (wrong escaping), and omits
  non-branch enclosing IFs from `reached_via`. This is the case the plan said to decompose (one call per branch). Not done yet.

Generation, fed the code-built reference JSON (so extraction errors do not leak in): with `qwq` all 7 parts passed every code check at once,
including first-match-wins and evaluation order. **Reading the text found a logic error no code check can catch:** CLOSED `S0000/A0020` waits for
`HOLD_REQ = FALSE` AND (valve `HOLD_REQ = FALSE` OR `_IGNORE = TRUE`); the prose says "or" throughout and the CIP paragraph drops the valve clause. The
verifier proves tokens and numbers exist, not that the connectives are right. The `phi4` reviewer raised one related question (`REV-4`) and two or three
weaker flags, so review helps but is not a substitute for an engineer. Also seen: a branch-5 failure text quoted with `"` instead of `'`, and
fragmented sentences in 6.1.7 when a model puts tags mid-sentence. A false `ORDER-6.1.6` flag from our own check (it compared repeated citations) was
found and fixed (regression test added).

`dds run` therefore stops at the verify stage on the real data today, which is the intended behavior.

## 2026-10-22: Model choice, from the bake-off (1 run per cell, so treat close calls as ties)
Files: `eval/results/2026-10-22_bakeoff.md` (task A, B partly) and `2026-10-22_1154_bakeoff.md` (C, D). Tasks B and most of C/D were first lost to
GenAI Studio rate limiting (HTTP 400 "Rate limit exceeded", caused partly by running two jobs at once); the client now waits and retries.
- **A, extract commands** (accuracy vs answer key, raw / after snapping, fields snapped): `qwen3.8:27b` 1.0 / 1.0 / 0 but ~200 s per command;
  `qwen3-coder` 1.0 / 1.0 / 5 and 54 s for all three; `devstral-small-2` 1.0 / 1.0 / 1; `qwen3:32b` 0.94 / 8 snaps; `gpt-oss:120b` 0.85 (omits values);
  `gemma4:26b-a4b` and `llama3.3:70b` 0.25. **Chosen: `qwen3-coder:latest`**: equal final accuracy to `qwen3.8:27b` once near-copies are snapped and
  everything is verified, at a quarter of the time. `qwen3.8:27b` stays the exact-but-slow alternative.
- **B, fail logic (one call per branch)**: `qwen3.8:27b` and `gpt-oss:120b` both scored 1.0 on order, first-match-wins and no invented tokens; the other five
  hit the rate limit and are unmeasured. **Chosen: `gpt-oss:120b`** (45 s vs 105 s).
- **C, prose**: `gpt-oss:120b` and `gemma4:26b-a4b` and `qwq` all 0 invented tokens and 100% tagged on the first attempt, in 48 s, 41 s and 496 s. `qwen3.8:27b`
  was lost to a network error on this machine. **Chosen: `gpt-oss:120b`** (the earlier `qwq` choice was 10x slower for the same score).
- **D, review (planted errors caught of 3)**: `gemma4:26b-a4b` 3/3 (11 s), `gpt-oss:120b` 2/3, `qwen3.8:27b` 2/3, `phi4` 1/3, `gemma3:27b` 0/3. **Chosen:
  `gemma4:26b-a4b`** (different family from the writer, as required). All models raised about 4 flags on the clean draft, i.e. some noise.
`.env`: EXTRACT `qwen3-coder:latest`, GENERATE and LOGIC `gpt-oss:120b`, REVIEW `gemma4:26b-a4b`. `:latest` is an alias RCAC can change; record the model id with every run
(it is in `model_versions` and the call logs). llama4 excluded (16k context). With these models a full run on the real export takes **6 min** (365 s: extract+verify ~245 s,
generate ~105 s, review ~5 s), passes verification, snaps 5 values and raises 8 questions (4 from code, 4 from the model).
Read of the output: the explanation is faithful but mostly restates each expression in English (it is told not to invent purpose); the code-raised review questions are concrete,
the model-raised ones are vague. Wrong and/or connectives are no longer seen in the CLOSED confirm condition in this run, but code cannot check that in general.

## 2026-10-27: PDF restructured to follow the fhx2dds layout; trends summary added
Asked for by the user after sharing the fhx2dds output (`DDS_Section6_EM-CIPDRN-CL.pdf/.docx`): same look (contents page with page numbers, "VF-306953-DDS-A2 Rev A"
header, "Page N of M" and "Generated <date> by dds-pipeline from <file>" footer, numbered 6.1.x sections with ruled tables), and the final summary should be trends in the data.
- Only one FHX (AstraZeneca export) is available and no `instances.csv`, so per-instance data (26 instances: unit assignments, per-instance displays, per-instance DEV1_ID/MY_TAG
  and history overrides) cannot be produced. 6.1.1 to 6.1.3 are kept for numbering compatibility but show the **class-level** content (the 16 device slots and the embedded module, the class
  general properties, the class defaults the instances override) and say plainly that instance values come from the instances file. Open ask to the Python team / mentor (CLAUDE.md section 9, #3).
- **6.1.4 Class Parameters is built by code, no model** (`src/report/classparams.py`) from the ATTRIBUTE and ATTRIBUTE_INSTANCE blocks. Checked row by row against the fhx2dds table: 282 of 282
  rows identical on all six columns (parameter, type, category, connection, class value, history/notes); the "115 parameter instances not listed" note also matches (instances with no class declaration).
  Mappings: READONLY=T Read-only, EDITABLE=F Not editable, CONFIGURABLE=F Not configurable, TYPE=EVENT shown as an Alarm with its type/priority/enabled/parameters, history data point as "History CV: s / min".
- 6.1.5 to 6.1.7 (command, failure/alarm, overview) follow 6.1.4, each with the structured tables from the verified extraction plus the model-written explanation paragraphs; review questions are Appendix A.
- **7. Summary: Trends in the Data** is computed entirely by code (`src/report/trends.py`) from the class parameter table and the verified extraction, so every figure is checkable: parameter mix by type/category/connection,
  numbered template families and 'Not Used' placeholders, protection flags, alarm priorities, history settings, how many actions only set operator messages, logic repeated between commands, most-written targets,
  monitor use and failure-value mix. It states patterns, not intent (the file does not say why). Rejected: having a model write the trend text, since the point of this section is figures an engineer can verify.
- The Word document is unchanged (still the earlier layout); only the PDF follows the fhx2dds layout.

## 2026-10-29: Explanations as bullets
Asked for: the model-written explanation (6.1.5 to 6.1.7) as bullet points rather than long sentences. Two changes: (1) the writing prompts now ask for short one-fact bullets
(about 25 words at most, one bullet per action, per confirm condition, per failure check, per alarm; no markdown in the text), and (2) the PDF and Word file render every sentence as its own bullet with
its source tag after it (more than three tags are shortened to two plus a count in the PDF). Result on the real export: 6.1.5 averages about 10 words per bullet (longest 25), 6.1.6 about 16, 6.1.7 about 15.
The automated prose checks caught the model writing step paths as '^/S0000/...' where the source has 'S0000/...' (no '^/'); the commands prompt now says so and all three sections pass.
Known loss: a bullet per failure check says less about nesting than the earlier paragraph did; the table above it still shows each check's full 'Reached via' path.
