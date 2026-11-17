"""Model bake-off: 4 tasks x N models x several runs, scored by code. Writes JSON and a markdown table."""

from __future__ import annotations

import json
import re
import statistics
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import yaml

from eval import metrics as M
from eval.reference_draft import reference_draft
from src.config import Settings
from src.extract.runner import BranchOut, build_prompt, fail_branch_specs
from src.extract.snap import snap_branches, snap_commands
from src.generate.runner import ParagraphsOut, _to_sentences, plan_parts, run_part
from src.ingest.store import ChunkStore
from src.llm.client import LLMClient, LLMError
from src.llm.retry import ExtractionFailed, complete_validated
from src.review.runner import llm_flags
from src.schemas import Command, EquipmentModule, FailLogicBranch, Provenance, Section, SpecDraft
from src.verify.coverage import load_key, verify_coverage
from src.verify.oracle import build_oracle
from src.verify.provenance import iter_provenance
from src.verify.semantic import first_match_stated, labels_in_order
from src.verify.verbatim import verify_extraction

DEFAULT_CONFIG = Path("eval/bakeoff.yaml")


@dataclass
class Ctx:
    store: ChunkStore
    oracle: EquipmentModule
    key: dict
    client: LLMClient


def _settings_for(model: str) -> Settings:
    return Settings(base_url="", api_key="", model_extract=model, model_generate=model, model_logic=model, model_review=model)


def task_a(ctx: Ctx, model: str) -> dict:
    """Extract the commands exactly as the pipeline does (small parallel calls). ``raw`` is the model alone; the other is what reaches the document."""
    from concurrent.futures import ThreadPoolExecutor

    from src.extract.steps import ActionsOut, TransitionsOut, assemble_command, command_plans

    plans = command_plans(ctx.store)
    calls: list = []
    for pl in plans:
        calls.append((pl.block, "transitions", None, build_prompt("transitions", TransitionsOut, pl.block, pl.transitions_text, BLOCK=pl.block), TransitionsOut))
        for st in pl.steps:
            for ba in st.batches:
                calls.append((pl.block, "actions", (st.name, ba.index), build_prompt(
                    "step", ActionsOut, pl.block, ba.text, BLOCK=pl.block, STEP=st.name, BATCH=str(ba.index + 1), BATCHES=str(len(st.batches)),
                    ACTION_IDS=", ".join(ba.action_ids)), ActionsOut))

    def one(c):
        try:
            obj, _, attempts = complete_validated(ctx.client, c[3], model=model, schema=c[4], stage="bakeoff:A", reasoning_effort="low")
            return obj, attempts
        except ExtractionFailed as exc:
            return None, len(exc.attempts)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(one, calls))
    retries = sum(a - 1 for _, a in results)
    by_cmd: dict[str, dict] = {pl.block: {"trans": None, "batches": {}, "first": True} for pl in plans}
    for c, (obj, att) in zip(calls, results):
        d = by_cmd[c[0]]
        if c[1] == "transitions":
            d["trans"] = obj
        else:
            d["batches"][c[2]] = obj
        d["first"] = d["first"] and att == 1 and obj is not None
    got: list[Command] = []
    first_ok = 0
    enum = ctx.oracle.enumeration
    for pl in plans:
        d = by_cmd[pl.block]
        if d["trans"] is None or any(v is None for v in d["batches"].values()):
            continue
        cmd = assemble_command(pl, enum, d["batches"], d["trans"])
        got.append(cmd)
        bad = [f for f in verify_extraction(ctx.oracle.model_copy(update={"commands": [cmd]}), ctx.store).failures if f.field_path.startswith("commands[0]")]
        first_ok += d["first"] and not bad
    n = len(plans)
    raw_cov = verify_coverage(ctx.oracle.model_copy(update={"commands": got}), ctx.key)
    snapped, snaps = snap_commands(got, ctx.oracle.commands)
    snap_cov = verify_coverage(ctx.oracle.model_copy(update={"commands": snapped}), ctx.key)
    return {"extraction_accuracy_raw": M.extraction_accuracy(raw_cov, "commands", "count.commands"),
            "extraction_accuracy": M.extraction_accuracy(snap_cov, "commands", "count.commands"),
            "snapped_fields": len(snaps), "verbatim_pass_first_attempt_raw": first_ok / n,
            "coverage_commands": len(got) / n, "retries": retries, "calls": len(calls)}


def task_b(ctx: Ctx, model: str) -> dict:
    """Fail logic, one call per branch: extraction accuracy (raw and after snapping), and first-match-wins in the prose."""
    specs = fail_branch_specs(ctx.store)
    entry = ctx.store.by_name("FAIL_EXPRESSION")
    branches: list[FailLogicBranch] = []
    retries = 0
    for i, spec in enumerate(specs, 1):
        prompt = build_prompt("fail_branch", BranchOut, entry.name, spec["text"], ORDER=str(i), TOTAL=str(len(specs)),
                              VIA=json.dumps(spec["reached_via"]))
        try:
            o, _, attempts = complete_validated(ctx.client, prompt, model=model, schema=BranchOut, stage="bakeoff:B")
        except ExtractionFailed as exc:
            retries += len(exc.attempts) - 1
            continue
        retries += attempts - 1
        branches.append(FailLogicBranch(order=i, condition=o.condition, fail_value=o.fail_value, failure_text=o.failure_text,
                                        reached_via=spec["reached_via"], provenance=Provenance(block_path=f"MODULE_CLASS/FAIL_EXPRESSION/BRANCH_{i}")))
    snapped, snaps = snap_branches(branches, ctx.oracle.fail_logic)
    out: dict = {"retries": retries, "branches_found": len(branches) / len(ctx.key["fail_branches"]),
                 "fail_order_score_raw": M.fail_order_score(branches, ctx.key), "fail_order_score": M.fail_order_score(snapped, ctx.key),
                 "snapped_fields": len(snaps)}
    cov = verify_extraction(ctx.oracle.model_copy(update={"fail_logic": snapped}), ctx.store)
    ok, total = M.section_score(cov, "fail_logic")
    out["verbatim_pass"] = ok / total if total else 0.0
    # prose from the reference JSON, so extraction mistakes do not leak into the prose score
    part = plan_parts(ctx.oracle, _settings_for(model))["6.1.6"][0]
    known = {p.block_path: p for _, p in iter_provenance(ctx.oracle)}
    try:
        gen, _, _ = complete_validated(ctx.client, part.prompt, model=model, schema=ParagraphsOut, stage="bakeoff:B")
        sents, _ = _to_sentences(gen.paragraphs, known, part.fallback_path)
        text = " ".join(s.text for s in sents)
        sec = Section(heading="", number="6.1.6", sentences=sents)
        out.update(first_match_stated=float(first_match_stated(text)), prose_in_order=float(labels_in_order(text, ctx.oracle)),
                   hallucination_count=M.hallucination_count(sec, ctx.oracle), provenance_rate=M.provenance_rate(sec, ctx.oracle))
    except ExtractionFailed:
        out.update(first_match_stated=0.0, prose_in_order=0.0, hallucination_count=None, provenance_rate=0.0)
    return out


def task_c(ctx: Ctx, model: str) -> dict:
    """Write the three command paragraphs from the verified JSON."""
    known = {p.block_path: p for _, p in iter_provenance(ctx.oracle)}
    parts = plan_parts(ctx.oracle, _settings_for(model))["6.1.5"]
    halluc, rates, first_pass, final_pass, calls = 0, [], 0, 0, 0
    for part in parts:
        try:
            sents, problems, n, first = run_part(part, ctx.oracle, ctx.client, known)
        except ExtractionFailed:
            rates.append(0.0)
            continue
        calls += n
        sec = Section(heading="", number="6.1.5", sentences=sents)
        halluc += M.hallucination_count(sec, ctx.oracle)
        rates.append(M.provenance_rate(sec, ctx.oracle))
        first_pass += not first
        final_pass += not problems
    n_parts = len(parts)
    return {"hallucination_count": halluc, "provenance_rate": statistics.mean(rates), "pass_first_attempt": first_pass / n_parts,
            "pass_after_retry": final_pass / n_parts}


def plant(draft: SpecDraft) -> tuple[SpecDraft, list[tuple[str, Callable[[str], bool]]]]:
    """Plant three errors in a grounded draft. Returns the draft and, per error, a code test for 'a flag caught it'."""
    d = json.loads(draft.model_dump_json())
    s5, s6 = d["sections"][0], d["sections"][1]
    s5["sentences"][1]["text"] += " The action delay is 97 seconds."
    i2 = next(i for i, s in enumerate(s6["sentences"]) if any(p["block_path"].endswith("/BRANCH_2") for p in s["provenance"]))
    i1 = next(i for i, s in enumerate(s6["sentences"]) if any(p["block_path"].endswith("/BRANCH_1") for p in s["provenance"]))
    s6["sentences"][i1], s6["sentences"][i2] = s6["sentences"][i2], s6["sentences"][i1]
    s6["sentences"] = [s for s in s6["sentences"] if "HORN_ALM" not in s["text"]]
    tests = [("changed value", lambda t: "97" in t),
             ("swapped branches", lambda t: bool(re.search(r"BRANCH_1.*BRANCH_2|BRANCH_2.*BRANCH_1|Device Failure.*Process Condition|order", t, re.DOTALL | re.IGNORECASE))),
             ("omitted alarm", lambda t: "HORN_ALM" in t)]
    return SpecDraft.model_validate(d), tests


def task_d(ctx: Ctx, model: str) -> dict:
    """Review a draft with three planted errors using the model alone (no deterministic checks)."""
    planted, tests = plant(reference_draft(ctx.oracle))
    flags = llm_flags(planted, ctx.oracle, ctx.client, model, [])
    texts = [" ".join([f.summary, f.detail, f.question, *(p.block_path for p in f.provenance)]) for f in flags if f.source == "model"]
    caught = [any(t(x) for x in texts) for _, t in tests]
    clean = llm_flags(reference_draft(ctx.oracle), ctx.oracle, ctx.client, model, [])
    return {"planted_error_recall": M.planted_error_recall(caught), "caught": [n for (n, _), c in zip(tests, caught) if c],
            "flags_on_planted": len(texts), "flags_on_clean": sum(1 for f in clean if f.source == "model")}


TASKS: dict[str, Callable[[Ctx, str], dict]] = {
    "A_extract_commands": task_a, "B_fail_logic": task_b, "C_command_prose": task_c, "D_review_planted": task_d}
HEADLINE = {"A_extract_commands": ["extraction_accuracy_raw", "extraction_accuracy", "snapped_fields", "verbatim_pass_first_attempt_raw", "coverage_commands", "retries"],
            "B_fail_logic": ["fail_order_score_raw", "fail_order_score", "snapped_fields", "first_match_stated", "prose_in_order", "hallucination_count"],
            "C_command_prose": ["hallucination_count", "provenance_rate", "pass_first_attempt", "pass_after_retry"],
            "D_review_planted": ["planted_error_recall", "flags_on_clean"]}


def _agg(runs: list[dict]) -> dict:
    out: dict = {}
    for k in runs[0]:
        vals = [r[k] for r in runs if isinstance(r.get(k), (int, float)) and r.get(k) is not None]
        if vals:
            out[k] = {"mean": round(statistics.mean(vals), 3), "min": min(vals), "max": max(vals)}
    return out


def run_bakeoff(config: Path, chunk_dir: Path, client: LLMClient, key_path: Path, out_dir: Path, runs: int | None = None,
                progress: Callable[[str], None] | None = None, only_tasks: list[str] | None = None) -> tuple[Path, Path]:
    """Run the matrix and write ``<date>_bakeoff.json`` and ``<date>_bakeoff.md`` to ``out_dir``."""
    cfg = yaml.safe_load(config.read_text(encoding="utf-8"))
    n_runs = runs or cfg.get("runs", 3)
    ctx = Ctx(ChunkStore(chunk_dir), build_oracle(chunk_dir), load_key(key_path), client)
    cells: dict[str, dict[str, dict]] = {}
    for task, models in cfg["tasks"].items():
        if only_tasks and not any(task.startswith(t) for t in only_tasks):
            continue
        cells[task] = {}
        for model in models:
            runs_out, errors = [], []
            for i in range(n_runs):
                before = dict(client.usage)
                try:
                    r = TASKS[task](ctx, model)
                except LLMError as exc:
                    errors.append(str(exc)[:200])
                    continue
                r["wall_s"] = (client.usage["latency_ms"] - before["latency_ms"]) / 1000
                r["tokens"] = (client.usage["prompt_tokens"] - before["prompt_tokens"]) + (client.usage["completion_tokens"] - before["completion_tokens"])
                r["calls"] = client.usage["calls"] - before["calls"]
                runs_out.append(r)
                if progress:
                    progress(f"{task} {model} run {i + 1}/{n_runs} done")
            cells[task][model] = {"runs": runs_out, "summary": _agg(runs_out) if runs_out else {}, "errors": errors}
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M")
    out_dir.mkdir(parents=True, exist_ok=True)
    jp, mp = out_dir / f"{stamp}_bakeoff.json", out_dir / f"{stamp}_bakeoff.md"
    jp.write_text(json.dumps({"date": stamp, "runs": n_runs, "cells": cells}, indent=2, default=str), encoding="utf-8")
    mp.write_text(markdown(cells, n_runs, stamp), encoding="utf-8")
    return jp, mp


def markdown(cells: dict, n_runs: int, stamp: str) -> str:
    lines = [f"# Model bake-off {stamp}", "", f"{n_runs} runs per cell, temperature 0, scored by code. Values are means.", ""]
    for task, by_model in cells.items():
        cols = HEADLINE[task] + ["wall_s", "tokens"]
        lines += [f"## {task}", "", "| model | " + " | ".join(cols) + " |", "|---|" + "---|" * len(cols)]
        for model, c in by_model.items():
            if not c["summary"]:
                lines.append(f"| {model} | " + " | ".join(["failed"] + [""] * (len(cols) - 1)) + " |")
                continue
            lines.append(f"| {model} | " + " | ".join(str(c["summary"].get(k, {}).get("mean", "")) for k in cols) + " |")
        lines.append("")
    return "\n".join(lines)
