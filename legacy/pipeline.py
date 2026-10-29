"""End-to-end pipeline: FHX -> Stage 1 parser -> Stage 2 LLM -> validated spec exports.

Modes:

* ``parser`` - deterministic Stage 1 only. No API key or network needed.
* ``hybrid`` (default) - Stage 1 structure + LLM plain-English summaries of
  every embedded Structured Text expression.
* ``llm`` - the LLM maps every section onto the schema itself (Stage 1 output
  is used as fallback when a section fails validation after all retries), then
  summarizes code. This is the mode the benchmark measures.

Examples::

    python pipeline.py --mode parser
    python pipeline.py --model qwen3-32b
    python pipeline.py --input input/MY_EM_CLASS.fhx --mode llm --model llama4
"""

from __future__ import annotations

import argparse
import hashlib
import logging
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import pandas as pd

from config import DEFAULT_MODEL, INPUT_DIR, MIN_CODE_CHARS_TO_SUMMARIZE, OUTPUT_DIR, fetch_available_models
from fhx_parser import parse_fhx_file
from schemas import EquipmentModuleClass
from utils import flatten, safe_filename, setup_logging, timer, write_json

logger = logging.getLogger(__name__)

MODES: tuple[str, ...] = ("parser", "hybrid", "llm")


@dataclass
class PipelineRun:
    """Everything produced by one pipeline run on one FHX file."""

    source_file: str
    mode: str
    model: Optional[str]
    module: EquipmentModuleClass
    stage1: dict[str, Any]
    section_results: list[dict[str, Any]] = field(default_factory=list)
    summary_results: list[dict[str, Any]] = field(default_factory=list)
    seconds: float = 0.0
    output_files: list[Path] = field(default_factory=list)


# =============================================================================
# Assembly
# =============================================================================


def assemble_module(sections: list[dict[str, Any]], outputs: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Merge per-section outputs into one EquipmentModuleClass-shaped dict.

    Args:
        sections: Stage 1 sections (defines order and ownership).
        outputs: ``section_id -> section output`` (LLM output or Stage 1 fallback).

    Returns:
        Module dict ready for :class:`schemas.EquipmentModuleClass` validation.
    """
    module: dict[str, Any] = {
        "header": {}, "parameters": [], "alarm_parameters": [], "function_blocks": [],
        "module_blocks": [], "command_blocks": [], "command_table": [],
    }
    owned_params: dict[str, list[dict[str, Any]]] = {}
    for sec in sections:
        out = outputs[sec["section_id"]]
        kind = sec["kind"]
        if kind == "header":
            module["header"] = out
        elif kind == "parameters":
            owned_params.setdefault(sec["owner"], []).extend(out.get("parameters", []))
        elif kind == "alarms":
            module["alarm_parameters"].extend(out.get("alarms", []))
        elif kind == "function_block":
            module["function_blocks"].append(out)
        elif kind == "module_block":
            module["module_blocks"].append(out)
        elif kind == "command_block":
            module["command_blocks"].append(out)
    module["parameters"] = owned_params.pop("", [])
    for block in module["function_blocks"] + module["module_blocks"]:
        block["parameters"] = owned_params.pop(block.get("name", ""), [])
    for owner in owned_params:
        logger.warning("Parameters for unknown owner %s dropped", owner)
    module["command_table"] = [
        {"command": c.get("name", ""), "state_name": c.get("state_name", ""),
         "maximum_time": c.get("maximum_time", 0.0), "enabled": c.get("enabled", True)}
        for c in module["command_blocks"]
    ]
    return module


def iter_code_items(module: dict[str, Any]) -> list[tuple[str, str, dict[str, Any]]]:
    """List every non-trivial embedded ST expression.

    Args:
        module: Module dict.

    Returns:
        ``(context, code, target)`` tuples; ``target`` is the action / transition /
        function-block dict whose ``code_summary`` describes the code.
    """
    items: list[tuple[str, str, dict[str, Any]]] = []

    for cmd in module["command_blocks"]:
        label = f"{cmd['name']} ({cmd.get('state_name', '')})"
        for step in cmd["steps"]:
            for act in step["actions"]:
                code = "\n".join(
                    x for x in (act.get("action_expression", ""),
                                f"(* Confirm: *) {act['confirm_expression']}" if act.get("confirm_expression") else "")
                    if x
                )
                items.append((f"{label} / step {step['name']} '{step.get('description', '')}' / action {act['action_id']} '{act.get('description', '')}'", code, act))
        for tr in cmd["transitions"]:
            items.append((f"{label} / transition {tr['name']} '{tr.get('description', '')}'", tr.get("expression", ""), tr))
    for fb in module["function_blocks"]:
        if fb.get("expression_code"):
            items.append((f"Function block {fb['name']} ({fb.get('definition_name', '')}) '{fb.get('description', '')}'", fb["expression_code"], fb))
    return [i for i in items if len(i[1].strip()) >= MIN_CODE_CHARS_TO_SUMMARIZE]


def summarize_code(extractor: Any, module: dict[str, Any], limit: Optional[int] = None) -> list[dict[str, Any]]:
    """Fill ``code_summary`` fields using the LLM (identical code is summarized once).

    Args:
        extractor: An :class:`llm_extractor.LLMExtractor`.
        module: Module dict, updated in place.
        limit: Maximum number of distinct code items to summarize.

    Returns:
        One result record per distinct code item.
    """
    cache: dict[str, dict[str, Any]] = {}
    for context, code, target in iter_code_items(module):
        key = hashlib.sha1(code.encode("utf-8")).hexdigest()
        if key not in cache:
            if limit is not None and len(cache) >= limit:
                continue
            res = extractor.summarize_code(code, context)
            cache[key] = {
                "context": context, "code": code, "ok": res.ok,
                "summary": res.output.summary if res.ok else "",  # type: ignore[union-attr]
                "attempts": res.attempts, "first_try_valid": res.first_try_valid,
                "seconds": round(res.seconds, 2), "errors": res.errors,
            }
            logger.info("Summarized %s (%.1fs)", context[:80], res.seconds)
        if cache[key]["summary"]:
            target["code_summary"] = cache[key]["summary"]
    return list(cache.values())


# =============================================================================
# Run
# =============================================================================


def run_pipeline(
    fhx_path: Path,
    mode: str = "hybrid",
    model_name: Optional[str] = DEFAULT_MODEL,
    out_dir: Path = OUTPUT_DIR,
    max_sections: Optional[int] = None,
    summary_limit: Optional[int] = None,
    available_models: Optional[list[str]] = None,
    write_outputs: bool = True,
) -> PipelineRun:
    """Run the full pipeline on one FHX file.

    Args:
        fhx_path: Input ``.fhx`` file.
        mode: ``parser``, ``hybrid`` or ``llm``.
        model_name: Friendly model name or raw GenAI Studio ID (ignored in parser mode).
        out_dir: Output directory.
        max_sections: In ``llm`` mode, only send the first N sections to the LLM
            (the rest use Stage 1 output) - for quick tests.
        summary_limit: Maximum distinct code items to summarize.
        available_models: Live model list for ID resolution (fetched if ``None``).
        write_outputs: Write JSON/Excel/CSV/report files.

    Returns:
        A :class:`PipelineRun`.
    """
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}")
    with timer() as t_total:
        logger.info("Stage 1: parsing %s", fhx_path.name)
        stage1 = parse_fhx_file(fhx_path)
        module_dict: dict[str, Any] = stage1["module"]
        section_results: list[dict[str, Any]] = []
        summary_results: list[dict[str, Any]] = []
        extractor = None

        if mode != "parser":
            from llm_extractor import LLMExtractor

            if available_models is None:
                try:
                    available_models = fetch_available_models()
                except Exception as exc:  # resolution is best-effort
                    logger.warning("Could not list GenAI Studio models (%s); using configured IDs", exc)
            extractor = LLMExtractor(model_name or DEFAULT_MODEL, available_models)

        if mode == "llm" and extractor is not None:
            outputs: dict[str, dict[str, Any]] = {}
            for idx, sec in enumerate(stage1["sections"]):
                if max_sections is not None and idx >= max_sections:
                    outputs[sec["section_id"]] = sec["parsed"]
                    continue
                res = extractor.extract_section(sec)
                fallback = not res.ok
                outputs[sec["section_id"]] = sec["parsed"] if fallback else res.output.model_dump()  # type: ignore[union-attr]
                section_results.append({
                    "section_id": sec["section_id"], "kind": sec["kind"], "ok": res.ok, "fallback": fallback,
                    "attempts": res.attempts, "first_try_valid": res.first_try_valid, "native": res.used_native,
                    "seconds": round(res.seconds, 2), "output_tokens": res.output_tokens, "errors": res.errors,
                })
                logger.info("[%d/%d] %s: %s in %.1fs (%d attempt(s))", idx + 1, len(stage1["sections"]),
                            sec["section_id"], "ok" if res.ok else "FALLBACK", res.seconds, res.attempts)
            module_dict = assemble_module(stage1["sections"], outputs)

        if extractor is not None:
            logger.info("Stage 2: summarizing embedded ST code")
            summary_results = summarize_code(extractor, module_dict, summary_limit)

        module = EquipmentModuleClass.model_validate(module_dict)

    run = PipelineRun(
        source_file=fhx_path.name, mode=mode, model=extractor.model_id if extractor else None,
        module=module, stage1=stage1, section_results=section_results,
        summary_results=summary_results, seconds=t_total["seconds"],
    )
    if write_outputs:
        export_all(run, out_dir)
    return run


# =============================================================================
# Exports
# =============================================================================


def _yn(value: Any) -> Any:
    return "True" if value is True else "False" if value is False else value


def parameter_rows(params: list[dict[str, Any]], owner: str = "") -> list[dict[str, Any]]:
    """Flatten parameters into printout-style rows (named sets and flags as indented sub-rows).

    Args:
        params: ModuleParameter dicts.
        owner: Owning block name (adds a ``Block`` column when non-empty).

    Returns:
        Row dicts.
    """
    rows: list[dict[str, Any]] = []
    for p in params:
        base = {"Block": owner} if owner else {}
        rows.append(base | {
            "Parameter Name": p["parameter_name"], "Parameter Value": p["parameter_value"],
            "Linked": _yn(p["linked"]), "Parameter Category": p["parameter_category"],
            "Connection Type": p["connection_type"], "Parameter Type": p["parameter_type"],
            "Protected": _yn(p["protected"]),
        })
        blank = {k: "" for k in rows[-1]}
        if p.get("named_set"):
            rows.append(blank | {"Parameter Name": "   Named Set", "Parameter Value": p["named_set"]["set_name"]})
            rows.append(blank | {"Parameter Name": "   Named Value", "Parameter Value": p["named_set"]["named_value"]})
        if p.get("bitstring_set_name"):
            rows.append(blank | {"Parameter Name": "   Option Set", "Parameter Value": p["bitstring_set_name"]})
        for flag in p.get("bitstring_flags") or []:
            rows.append(blank | {"Parameter Name": f"   {flag['flag_name']}", "Parameter Value": _yn(flag["value"])})
    return rows


def build_tables(module: EquipmentModuleClass) -> dict[str, pd.DataFrame]:
    """Build the spec tables (one DataFrame per Excel sheet / CSV file).

    Args:
        module: Validated module.

    Returns:
        ``sheet name -> DataFrame``.
    """
    m = module.model_dump()
    h = m["header"]
    header_rows = [
        ("Name", h["name"]), ("Description", h["description"]), ("Path", h["path"]),
        ("Algorithm Type", h["algorithm_type"]), ("Execution Period", h["execution_period"]),
        ("Detail Graphic Name", h["detail_graphic"]), ("Faceplate Graphic Name", h["faceplate_graphic"]),
        ("Signature Policy Assignment", h["signature_policy"]),
        ("Number of History Recorders", len(h["history_recorders"])),
    ]
    tables: dict[str, pd.DataFrame] = {
        "Module": pd.DataFrame(header_rows, columns=["Property", "Value"]),
        "History": pd.DataFrame([{
            "Value Recorded": r["value_recorded"], "Enabled": _yn(r["enabled"]), "Display Rep": r["display_rep"],
            "Data Char": r["data_char"], "Period": r["period"], "Deviation": r["deviation"],
            "AtLeast": r["at_least"], "Compr": _yn(r["compression"]),
        } for r in h["history_recorders"]]),
        "Parameters": pd.DataFrame(parameter_rows(m["parameters"])),
        "Alarms": pd.DataFrame([{
            "Name": a["name"], "Linked": _yn(a["linked"]), "Limit": a["limit"], "Priority": a["priority"],
            "Enabled": _yn(a["enabled"]), "Inverted": _yn(a["inverted"]), "Parameter Path": a["parameter_path"],
            "Limit Path": a["limit_path"], "Alarm Type": a["alarm_type"], "P1 Parameter Path": a["p1_parameter_path"],
            "P2 Parameter Path": a["p2_parameter_path"], "Alarm Shelving Timeout": a["shelving_timeout"],
            "Functional Classification": a["functional_classification"],
        } for a in m["alarm_parameters"]]),
        "Command Table": pd.DataFrame([{
            "Command Function Block": c["command"], "State Name": c["state_name"],
            "Maximum Time": c["maximum_time"], "Enabled": _yn(c["enabled"]),
        } for c in m["command_table"]]),
        "SFC Steps": pd.DataFrame([{
            "Command": c["name"], "State": c["state_name"], "Step": s["name"], "Step Description": s["description"],
            "Start Step?": "Yes" if s["is_start_step"] else "No", "Action": a["action_id"],
            "Action Description": a["description"], "Action Type": a["action_type"] or "",
            "Qualifier": a["qualifier"] or "", "Logic Summary": a["code_summary"] or "",
            "Action Expression": a["action_expression"], "Delay": a["delay_expression"],
            "Confirm Expression": a["confirm_expression"], "Confirm Timeout": a["confirm_timeout"],
        } for c in m["command_blocks"] for s in c["steps"] for a in s["actions"]]),
        "SFC Transitions": pd.DataFrame([{
            "Command": c["name"], "State": c["state_name"], "Transition": t["name"],
            "Description": t["description"], "From Step(s)": ", ".join(t["from_steps"]),
            "To Step(s)": ", ".join(t["to_steps"]) or ("(end)" if t["is_termination"] else ""),
            "Termination": _yn(t["is_termination"]), "Logic Summary": t["code_summary"] or "",
            "Expression": t["expression"],
        } for c in m["command_blocks"] for t in c["transitions"]]),
        "Function Blocks": pd.DataFrame([{
            "Name": f["name"], "Description": f["description"], "Definition Name": f["definition_name"],
            "Object Type": f["object_type"], "Scan Multiplier": f["scan_multiplier"],
            "Parameters": len(f["parameters"]), "Logic Summary": f["code_summary"] or "",
            "Expression Code": f["expression_code"] or "",
        } for f in m["function_blocks"]]),
        "FB Parameters": pd.DataFrame([r for f in m["function_blocks"] for r in parameter_rows(f["parameters"], f["name"])]),
        "Module Blocks": pd.DataFrame([{
            "Name": b["name"], "Description": b["description"], "Class Name": b["class_name"],
            "Ownership Type": b["ownership_type"], "Path": b["path"], "Parameters": len(b["parameters"]),
        } for b in m["module_blocks"]]),
        "MB Parameters": pd.DataFrame([r for b in m["module_blocks"] for r in parameter_rows(b["parameters"], b["name"])]),
    }
    return tables


def write_excel(tables: dict[str, pd.DataFrame], path: Path, title: str) -> None:
    """Write tables to a formatted Excel workbook (bold headers, frozen panes, wrapped code).

    Args:
        tables: Sheet name -> DataFrame.
        path: Destination ``.xlsx``.
        title: Module name (used in the header row of each sheet).
    """
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    header_fill = PatternFill("solid", fgColor="1F3864")
    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        for name, df in tables.items():
            df.to_excel(writer, sheet_name=name[:31], index=False, startrow=1)
            ws = writer.sheets[name[:31]]
            ws["A1"] = f"{title} - {name}"
            ws["A1"].font = Font(bold=True, size=12)
            for cell in ws[2]:
                cell.font = Font(bold=True, color="FFFFFF")
                cell.fill = header_fill
                cell.alignment = Alignment(wrap_text=True, vertical="top")
            ws.freeze_panes = "B3"
            for idx, col in enumerate(df.columns, start=1):
                longest = max([len(str(col))] + [len(str(v).split("\n")[0]) for v in df[col].head(200)])
                code_col = any(k in str(col) for k in ("Expression", "Code", "Summary", "Confirm"))
                ws.column_dimensions[get_column_letter(idx)].width = 60 if code_col else min(max(10, longest + 2), 45)
                if code_col:
                    for row in ws.iter_rows(min_row=3, min_col=idx, max_col=idx):
                        row[0].alignment = Alignment(wrap_text=True, vertical="top")


def completeness(module: EquipmentModuleClass) -> dict[str, Any]:
    """Measure how many schema fields are populated.

    Args:
        module: Validated module.

    Returns:
        Per-area and overall fill percentages.
    """
    data = module.model_dump()
    skip = frozenset({"code_summary", "named_set", "bitstring_flags", "bitstring_set_name", "expression_code",
                      "limit_path", "p1_parameter_path", "p2_parameter_path", "action_type", "qualifier"})
    result: dict[str, Any] = {}
    total = filled = 0
    for area in ("header", "parameters", "alarm_parameters", "function_blocks", "module_blocks", "command_blocks"):
        flat = flatten(data[area], area, skip)
        n = len(flat)
        f = sum(1 for v in flat.values() if v not in ("", None))
        result[area] = {"fields": n, "filled": f, "pct": round(100 * f / n, 1) if n else 100.0}
        total, filled = total + n, filled + f
    result["overall_pct"] = round(100 * filled / total, 1) if total else 100.0
    code_items = iter_code_items(data)
    result["code_items"] = len(code_items)
    result["code_items_summarized"] = sum(1 for _, _, target in code_items if target.get("code_summary"))
    return result


def write_report(run: PipelineRun, path: Path) -> None:
    """Write a Markdown summary report on extraction completeness and LLM behaviour.

    Args:
        run: Pipeline run.
        path: Destination ``.md`` file.
    """
    comp = completeness(run.module)
    st = run.stage1["stats"]
    lines = [
        f"# Extraction report: {run.module.header.name}",
        "",
        f"- Source file: `{run.source_file}`",
        f"- Generated: {datetime.now():%Y-%m-%d %H:%M}",
        f"- Mode: `{run.mode}`" + (f" | Model: `{run.model}`" if run.model else ""),
        f"- Runtime: {run.seconds:.1f} s",
        "",
        "## Contents",
        "",
        "| Item | Count |",
        "|---|---|",
    ] + [f"| {k.replace('_', ' ')} | {v} |" for k, v in st.items()] + [
        "",
        "## Field completeness",
        "",
        "| Area | Fields | Filled | % |",
        "|---|---|---|---|",
    ] + [
        f"| {k} | {v['fields']} | {v['filled']} | {v['pct']} |"
        for k, v in comp.items() if isinstance(v, dict)
    ] + [
        "",
        f"**Overall: {comp['overall_pct']}%** of core fields populated. Empty values are usually genuine "
        "(e.g. blank string parameters, unused OP/RP/TP slots).",
        "",
        f"Embedded ST code items: {comp['code_items']}, with plain-English summary: {comp['code_items_summarized']}.",
        "",
    ]
    if run.section_results:
        n = len(run.section_results)
        lines += [
            "## LLM section extraction",
            "",
            f"- Sections sent to LLM: {n}",
            f"- Valid on first try: {sum(r['first_try_valid'] for r in run.section_results)}",
            f"- Needed retries: {sum(1 for r in run.section_results if r['attempts'] > 1)}",
            f"- Fell back to Stage 1 output: {sum(r['fallback'] for r in run.section_results)}",
            "",
        ]
        failed = [r["section_id"] for r in run.section_results if r["fallback"]]
        if failed:
            lines += ["Fallback sections: " + ", ".join(f"`{s}`" for s in failed), ""]
    if run.stage1.get("system_parameters"):
        lines += [
            "## Built-in parameters",
            "",
            "These DeltaV system parameters have no ATTRIBUTE declaration in the FHX; category/type/protected "
            "come from `SYSTEM_PARAMETER_DEFAULTS` in config.py"
            + (" (or were inferred from the value: " + ", ".join(run.stage1["type_inferred_parameters"]) + ")"
               if run.stage1.get("type_inferred_parameters") else "") + ":",
            "",
            ", ".join(f"`{p}`" for p in run.stage1["system_parameters"]),
            "",
        ]
    if run.stage1.get("warnings"):
        lines += ["## Warnings", ""] + [f"- {w}" for w in run.stage1["warnings"]] + [""]
    lines += [
        "## Review notes",
        "",
        "- Option bitstring flags are listed as `OPTIONn` unless `KNOWN_OPTION_SETS` in config.py maps the set.",
        "- Command maximum time and scan multiplier are not stored in FHX; DeltaV defaults (0, 1) are shown.",
        "- LLM code summaries must be reviewed by a DeltaV engineer before use in a controlled document.",
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def export_all(run: PipelineRun, out_dir: Path) -> None:
    """Write JSON, Excel, per-sheet CSVs and the summary report.

    Args:
        run: Pipeline run (``output_files`` is filled in).
        out_dir: Output directory.
    """
    stem = safe_filename(run.module.header.name)
    suffix = f"_{run.mode}" + (f"_{safe_filename(run.model)}" if run.model else "")
    out_dir.mkdir(parents=True, exist_ok=True)

    json_path = out_dir / f"{stem}{suffix}.json"
    write_json(json_path, run.module.model_dump())
    tables = build_tables(run.module)
    xlsx_path = out_dir / f"{stem}{suffix}_spec.xlsx"
    write_excel(tables, xlsx_path, run.module.header.name)
    csv_dir = out_dir / f"{stem}{suffix}_csv"
    csv_dir.mkdir(exist_ok=True)
    for name, df in tables.items():
        df.to_csv(csv_dir / f"{safe_filename(name)}.csv", index=False, encoding="utf-8-sig")
    report_path = out_dir / f"{stem}{suffix}_report.md"
    write_report(run, report_path)
    run.output_files = [json_path, xlsx_path, csv_dir, report_path]
    if run.section_results or run.summary_results:
        log_path = out_dir / f"{stem}{suffix}_llm_log.json"
        write_json(log_path, {"sections": run.section_results, "summaries": run.summary_results})
        run.output_files.append(log_path)
    for p in run.output_files:
        logger.info("Wrote %s", p)


def main() -> None:
    """CLI entry point."""
    ap = argparse.ArgumentParser(description="DeltaV FHX -> specification pipeline")
    ap.add_argument("--input", type=Path, default=INPUT_DIR, help=".fhx file or directory (default: input/)")
    ap.add_argument("--mode", choices=MODES, default="hybrid")
    ap.add_argument("--model", default=DEFAULT_MODEL, help="Friendly name from config.MODELS or a raw model ID")
    ap.add_argument("--out", type=Path, default=OUTPUT_DIR)
    ap.add_argument("--max-sections", type=int, help="llm mode: only send the first N sections to the LLM")
    ap.add_argument("--summary-limit", type=int, help="Max distinct code items to summarize")
    args = ap.parse_args()
    setup_logging(args.out, name="pipeline")

    files = sorted(args.input.glob("*.fhx")) if args.input.is_dir() else [args.input]
    if not files:
        raise SystemExit(f"No .fhx files found in {args.input}")
    for fhx in files:
        try:
            run = run_pipeline(fhx, args.mode, args.model, args.out, args.max_sections, args.summary_limit)
        except Exception:
            logger.exception("Pipeline failed for %s", fhx.name)
            continue
        comp = completeness(run.module)
        print(f"\n{fhx.name}: {run.module.header.name} | mode={run.mode} | {run.seconds:.1f}s | "
              f"completeness {comp['overall_pct']}%")
        for p in run.output_files:
            print(f"  -> {p}")


if __name__ == "__main__":
    main()
