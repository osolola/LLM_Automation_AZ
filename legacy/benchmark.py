"""Multi-model benchmark for Stage 2 LLM extraction.

Each model extracts every Stage 1 section from its FHX source text. The results
are scored on:

* **Field accuracy**: % of ground-truth fields reproduced exactly (after
  normalization). Ground truth is the Stage 1 parser output by default (it
  matches the DeltaV printout field-for-field on the sample file) or a
  manually verified JSON passed with ``--ground-truth``.
* **Consensus accuracy**: agreement with the per-field majority vote across
  models (useful when no ground truth exists for a new EM class).
* **Schema compliance**: % of sections whose *first* response validated.
* **Retry rate**: retries per section; **failure rate**: sections that never validated.
* **Latency**: mean seconds per section and total per file.
* **Code summarization**: summaries are written to CSV with an empty
  ``reviewer_score`` column for manual review (flagged, not auto-scored).

Outputs ``results/benchmark_results.csv`` (one row per model),
``results/benchmark_sections.csv`` (one row per model x section) and
``results/code_summaries_<model>.csv``.

Examples::

    python benchmark.py
    python benchmark.py --models qwen3-32b,mistral --max-sections 10
    python benchmark.py --kinds parameters,command_block --summary-sample 5
"""

from __future__ import annotations

import argparse
import logging
from collections import Counter
from pathlib import Path
from typing import Any, Optional

import pandas as pd

from config import INPUT_DIR, MODELS, RESULTS_DIR, fetch_available_models
from fhx_parser import parse_fhx_file
from pipeline import iter_code_items
from schemas import EquipmentModuleClass
from utils import flatten, safe_filename, setup_logging, write_json

logger = logging.getLogger(__name__)

# LLM-only or narrative fields excluded from accuracy scoring.
SKIP_FIELDS: frozenset[str] = frozenset({"code_summary"})


# =============================================================================
# Ground truth
# =============================================================================


def _by_key(items: list[dict[str, Any]], key: str) -> dict[str, dict[str, Any]]:
    return {str(i.get(key)): i for i in items}


def expected_for_section(section: dict[str, Any], gt: Optional[dict[str, Any]]) -> dict[str, Any]:
    """Return the expected output for a section.

    Args:
        section: Stage 1 section.
        gt: Manually verified module (EquipmentModuleClass shape) or ``None``
            to use the Stage 1 parser output.

    Returns:
        Expected section output in the section schema's shape.
    """
    if gt is None:
        return section["parsed"]
    kind, owner = section["kind"], section["owner"]
    blocks = _by_key(gt["function_blocks"] + gt["module_blocks"], "name")
    if kind == "header":
        return gt["header"]
    if kind == "alarms":
        return {"alarms": gt["alarm_parameters"]}
    if kind == "parameters":
        pool = gt["parameters"] if owner == "" else blocks.get(owner, {}).get("parameters", [])
        by_name = _by_key(pool, "parameter_name")
        return {"parameters": [by_name.get(p["parameter_name"], p) for p in section["parsed"]["parameters"]]}
    if kind in ("function_block", "module_block"):
        block = dict(blocks.get(section["parsed"]["name"], section["parsed"]))
        block["parameters"] = []
        return block
    if kind == "command_block":
        return _by_key(gt["command_blocks"], "name").get(section["parsed"]["name"], section["parsed"])
    return section["parsed"]


def score_fields(expected: dict[str, Any], actual: Optional[dict[str, Any]]) -> tuple[int, int, list[str]]:
    """Compare two section outputs field by field.

    Args:
        expected: Ground-truth section output.
        actual: Model output (``None`` if the model failed).

    Returns:
        ``(correct, total, mismatched_paths)``.
    """
    exp = flatten(expected, skip_keys=SKIP_FIELDS)
    act = flatten(actual or {}, skip_keys=SKIP_FIELDS)
    wrong = [k for k, v in exp.items() if act.get(k, None if v != "" else "") != v]
    return len(exp) - len(wrong), len(exp), wrong


def consensus(outputs: list[Optional[dict[str, Any]]]) -> dict[str, Any]:
    """Per-field majority vote across models.

    Args:
        outputs: One section output per model (``None`` for failures).

    Returns:
        Flat ``path -> majority value``.
    """
    flats = [flatten(o, skip_keys=SKIP_FIELDS) for o in outputs if o]
    votes: dict[str, Counter] = {}
    for flat in flats:
        for k, v in flat.items():
            votes.setdefault(k, Counter())[repr(v)] += 1
    result: dict[str, Any] = {}
    for k, counter in votes.items():
        value_repr, count = counter.most_common(1)[0]
        if count > len(flats) / 2:
            result[k] = value_repr
    return result


# =============================================================================
# Benchmark
# =============================================================================


def benchmark_model(
    model_name: str,
    sections: list[dict[str, Any]],
    gt: Optional[dict[str, Any]],
    available: Optional[list[str]],
    stage1_module: dict[str, Any],
    summary_sample: int,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], dict[str, Optional[dict[str, Any]]]]:
    """Run all sections (and a code-summary sample) through one model.

    Args:
        model_name: Friendly model name.
        sections: Sections to extract.
        gt: Verified ground-truth module or ``None``.
        available: Live model IDs for resolution.
        stage1_module: Parser output (source of code items to summarize).
        summary_sample: Number of distinct code items to summarize.

    Returns:
        ``(summary_row, section_rows, summary_rows, outputs_by_section)``.
    """
    from llm_extractor import LLMExtractor

    extractor = LLMExtractor(model_name, available)
    rows: list[dict[str, Any]] = []
    outputs: dict[str, Optional[dict[str, Any]]] = {}
    for idx, sec in enumerate(sections, start=1):
        res = extractor.extract_section(sec)
        out = res.output.model_dump() if res.ok else None  # type: ignore[union-attr]
        outputs[sec["section_id"]] = out
        correct, total, wrong = score_fields(expected_for_section(sec, gt), out)
        rows.append({
            "model": model_name, "model_id": extractor.model_id, "section_id": sec["section_id"],
            "kind": sec["kind"], "source_chars": sec["source_chars"], "valid": res.ok,
            "first_try_valid": res.first_try_valid, "attempts": res.attempts, "retries": res.retries,
            "native_structured": res.used_native, "seconds": round(res.seconds, 2),
            "output_tokens": res.output_tokens, "fields_correct": correct, "fields_total": total,
            "field_accuracy": round(100 * correct / total, 2) if total else 100.0,
            "sample_mismatches": "; ".join(wrong[:5]),
            "last_error": (res.errors[-1][:300] if res.errors else ""),
        })
        logger.info("%s [%d/%d] %s: acc %.1f%% valid=%s %.1fs", model_name, idx, len(sections),
                    sec["section_id"], rows[-1]["field_accuracy"], res.ok, res.seconds)

    summaries: list[dict[str, Any]] = []
    seen: set[str] = set()
    for context, code, _ in iter_code_items(stage1_module):
        if len(summaries) >= summary_sample:
            break
        if code in seen:
            continue
        seen.add(code)
        res = extractor.summarize_code(code, context)
        summaries.append({
            "model": model_name, "context": context, "code": code,
            "summary": res.output.summary if res.ok else "",  # type: ignore[union-attr]
            "valid": res.ok, "seconds": round(res.seconds, 2), "reviewer_score_1to5": "", "reviewer_notes": "",
        })

    df = pd.DataFrame(rows)
    n = len(df)
    summary = {
        "model": model_name,
        "model_id": extractor.model_id,
        "sections": n,
        "field_accuracy_pct": round(100 * df["fields_correct"].sum() / max(1, df["fields_total"].sum()), 2),
        "schema_compliance_pct": round(100 * df["first_try_valid"].mean(), 2) if n else 0.0,
        "valid_after_retries_pct": round(100 * df["valid"].mean(), 2) if n else 0.0,
        "retry_rate": round(df["retries"].sum() / n, 3) if n else 0.0,
        "sections_needing_retry_pct": round(100 * (df["retries"] > 0).mean(), 2) if n else 0.0,
        "mean_latency_s_per_section": round(df["seconds"].mean(), 2) if n else 0.0,
        "total_latency_s_per_file": round(df["seconds"].sum(), 1),
        "output_tokens": int(df["output_tokens"].sum()),
        "native_structured_output": bool(df["native_structured"].any()) if n else False,
        "code_summaries": len(summaries),
        "code_summaries_valid": sum(s["valid"] for s in summaries),
        "code_summary_quality": "MANUAL REVIEW" if summaries else "n/a",
    }
    for kind, grp in df.groupby("kind"):
        summary[f"acc_{kind}_pct"] = round(100 * grp["fields_correct"].sum() / max(1, grp["fields_total"].sum()), 2)
    return summary, rows, summaries, outputs


def run_benchmark(
    fhx_path: Path,
    model_names: list[str],
    ground_truth: Optional[Path] = None,
    max_sections: Optional[int] = None,
    kinds: Optional[list[str]] = None,
    summary_sample: int = 10,
    out_dir: Path = RESULTS_DIR,
) -> pd.DataFrame:
    """Benchmark several models on one FHX file.

    Args:
        fhx_path: Input file.
        model_names: Friendly model names.
        ground_truth: Optional manually verified module JSON.
        max_sections: Limit the number of sections (quick runs).
        kinds: Only benchmark these section kinds.
        summary_sample: Distinct code items to summarize per model.
        out_dir: Results directory.

    Returns:
        One row per model.
    """
    stage1 = parse_fhx_file(fhx_path)
    sections = [s for s in stage1["sections"] if not kinds or s["kind"] in kinds]
    if max_sections is not None:
        sections = sections[:max_sections]
    gt = None
    if ground_truth is not None:
        import json

        gt = EquipmentModuleClass.model_validate(json.loads(ground_truth.read_text(encoding="utf-8"))).model_dump()
        logger.info("Using manual ground truth %s", ground_truth)
    else:
        logger.info("Using Stage 1 parser output as ground truth")

    try:
        available = fetch_available_models()
    except Exception as exc:
        logger.warning("Could not list models (%s); using configured IDs", exc)
        available = None

    summaries: list[dict[str, Any]] = []
    all_rows: list[dict[str, Any]] = []
    all_outputs: dict[str, dict[str, Optional[dict[str, Any]]]] = {}
    out_dir.mkdir(parents=True, exist_ok=True)
    for name in model_names:
        logger.info("=== Benchmarking %s on %d sections ===", name, len(sections))
        try:
            summary, rows, code_rows, outputs = benchmark_model(
                name, sections, gt, available, stage1["module"], summary_sample
            )
        except Exception:
            logger.exception("Benchmark failed for %s", name)
            continue
        summaries.append(summary)
        all_rows.extend(rows)
        all_outputs[name] = outputs
        pd.DataFrame(code_rows).to_csv(out_dir / f"code_summaries_{safe_filename(name)}.csv", index=False, encoding="utf-8-sig")
        write_json(out_dir / f"raw_outputs_{safe_filename(name)}.json", outputs)

    if len(all_outputs) >= 2:
        for summary in summaries:
            correct = total = 0
            for sec in sections:
                vote = consensus([all_outputs[m].get(sec["section_id"]) for m in all_outputs])
                mine = {k: repr(v) for k, v in flatten(all_outputs[summary["model"]].get(sec["section_id"]) or {}, skip_keys=SKIP_FIELDS).items()}
                total += len(vote)
                correct += sum(1 for k, v in vote.items() if mine.get(k) == v)
            summary["consensus_accuracy_pct"] = round(100 * correct / total, 2) if total else 0.0

    results = pd.DataFrame(summaries)
    results.to_csv(out_dir / "benchmark_results.csv", index=False)
    pd.DataFrame(all_rows).to_csv(out_dir / "benchmark_sections.csv", index=False)
    print_report(results, fhx_path.name, len(sections), "manual" if gt else "Stage 1 parser")
    return results


def print_report(results: pd.DataFrame, file_name: str, n_sections: int, gt_label: str) -> None:
    """Print a formatted comparison table to the console.

    Args:
        results: One row per model.
        file_name: Benchmarked file.
        n_sections: Sections per model.
        gt_label: Ground-truth source description.
    """
    if results.empty:
        print("No benchmark results (all models failed - check GENAI_API_KEY and model IDs).")
        return
    cols = {
        "model": "Model", "field_accuracy_pct": "Field acc %", "consensus_accuracy_pct": "Consensus %",
        "schema_compliance_pct": "1st-try valid %", "valid_after_retries_pct": "Valid %",
        "retry_rate": "Retries/sect", "mean_latency_s_per_section": "s/section",
        "total_latency_s_per_file": "s/file", "code_summary_quality": "Summaries",
    }
    view = results[[c for c in cols if c in results.columns]].rename(columns=cols)
    width = 100
    print("\n" + "=" * width)
    print(f"BENCHMARK  {file_name}  |  {n_sections} sections/model  |  ground truth: {gt_label}")
    print("=" * width)
    print(view.to_string(index=False))
    acc_cols = [c for c in results.columns if c.startswith("acc_")]
    if acc_cols:
        print("\nField accuracy by section kind (%):")
        print(results[["model"] + acc_cols].rename(columns=lambda c: c.replace("acc_", "").replace("_pct", "")).to_string(index=False))
    best = results.sort_values(["field_accuracy_pct", "schema_compliance_pct"], ascending=False).iloc[0]
    print(f"\nBest field accuracy: {best['model']} ({best['field_accuracy_pct']}%)")
    print(f"Results: {RESULTS_DIR / 'benchmark_results.csv'}")
    print("Code summaries need manual scoring: results/code_summaries_<model>.csv (reviewer_score_1to5)")
    print("=" * width)


def main() -> None:
    """CLI entry point."""
    ap = argparse.ArgumentParser(description="Benchmark GenAI Studio models on FHX extraction")
    ap.add_argument("--input", type=Path, default=None, help=".fhx file (default: first file in input/)")
    ap.add_argument("--models", default="all", help="Comma-separated friendly names, or 'all'")
    ap.add_argument("--ground-truth", type=Path, help="Manually verified EquipmentModuleClass JSON")
    ap.add_argument("--max-sections", type=int)
    ap.add_argument("--kinds", help="Comma-separated section kinds (header,parameters,alarms,function_block,module_block,command_block)")
    ap.add_argument("--summary-sample", type=int, default=10)
    args = ap.parse_args()
    setup_logging(RESULTS_DIR, name="benchmark")

    fhx = args.input or next(iter(sorted(INPUT_DIR.glob("*.fhx"))), None)
    if fhx is None:
        raise SystemExit(f"No .fhx file given and none found in {INPUT_DIR}")
    models = list(MODELS) if args.models == "all" else [m.strip() for m in args.models.split(",")]
    kinds = [k.strip() for k in args.kinds.split(",")] if args.kinds else None
    run_benchmark(fhx, models, args.ground_truth, args.max_sections, kinds, args.summary_sample)


if __name__ == "__main__":
    main()
