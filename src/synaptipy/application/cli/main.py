# -*- coding: utf-8 -*-
"""Headless command-line entry point for reproducible Synaptipy batch runs."""

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from synaptipy import __version__
from synaptipy.application.headless.execution import list_executable_analyses
from synaptipy.application.headless.loader import physical_path
from synaptipy.application.headless.settings import read_headless_settings, recommended_low_end_limits
from synaptipy.application.plugin_manager import PluginManager
from synaptipy.core.analysis.batch_engine import BatchAnalysisEngine
from synaptipy.core.analysis.registry import AnalysisRegistry
from synaptipy.infrastructure.exporters.csv_exporter import CSVExporter, sanitize_dataframe_for_csv


def _load_pipeline(path: Path) -> list:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(payload, dict):
        payload = payload.get("pipeline")
    if not isinstance(payload, list) or not payload:
        raise ValueError("Pipeline JSON must be a non-empty list or an object with a non-empty 'pipeline' list.")
    for index, task in enumerate(payload):
        if not isinstance(task, dict) or "analysis" not in task:
            raise ValueError(f"Pipeline task {index} must be an object containing an 'analysis' key.")
    return payload


def _resolve_max_ram_gb(explicit_max_ram_gb: Optional[float]) -> float:
    """Resolve explicit CLI RAM limit, persisted headless setting, or low-end hardware default."""
    if explicit_max_ram_gb is not None:
        return float(explicit_max_ram_gb)
    settings = read_headless_settings()
    perf = settings.get("performance")
    if isinstance(perf, dict):
        persisted = perf.get("max_ram_allocation_gb")
        if persisted is not None:
            try:
                val = float(persisted)
                if val > 0:
                    return val
            except (TypeError, ValueError):
                pass
    return float(recommended_low_end_limits()["default_max_ram_gb"])


def _write_provenance(
    output_path: Path,
    args: argparse.Namespace,
    pipeline: list,
    max_ram_gb: Optional[float] = None,
) -> None:
    resolved_ram = max_ram_gb if max_ram_gb is not None else getattr(args, "max_ram_gb", None)
    provenance = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "synaptipy_version": __version__,
        "command": "synaptipy-batch run",
        "input_files": [str(Path(p)) for p in args.files],
        "pipeline_file": str(args.pipeline),
        "pipeline": pipeline,
        "channel_filter": args.channel,
        "max_workers": args.max_workers,
        "parallelize_sweeps": bool(getattr(args, "parallelize_sweeps", False)),
        "max_ram_gb": resolved_ram,
        "random_seed": getattr(args, "random_seed", None),
        "cross_file_average": args.cross_file_average,
    }
    path = output_path.with_name(output_path.stem + "_provenance.json")
    path.write_text(json.dumps(provenance, indent=2), encoding="utf-8")


def _run_batch(args: argparse.Namespace) -> int:  # noqa: C901
    try:
        pipeline = _load_pipeline(args.pipeline)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(f"Invalid pipeline file '{args.pipeline}': {exc}", file=sys.stderr)
        return 2

    files = [Path(p) for p in args.files]
    missing = [path for path in files if not physical_path(path).exists()]
    if missing:
        for path in missing:
            print(f"Input file not found: {path}", file=sys.stderr)
        return 2
    non_files = [path for path in files if not physical_path(path).is_file()]
    if non_files:
        for path in non_files:
            print(f"Input path is not a file: {path}", file=sys.stderr)
        return 2

    resolved_max_ram_gb = _resolve_max_ram_gb(getattr(args, "max_ram_gb", None))
    allow_pickle = bool(getattr(args, "allow_unsafe_pickle", False))
    trust_plugins = bool(getattr(args, "trust_user_plugins", False))
    prev_pickle_env = os.environ.get("SYNAPTIPY_ALLOW_UNSAFE_PICKLE")
    if allow_pickle:
        os.environ["SYNAPTIPY_ALLOW_UNSAFE_PICKLE"] = "1"
    try:
        engine = BatchAnalysisEngine(
            max_workers=args.max_workers,
            max_ram_allocation_gb=resolved_max_ram_gb,
            random_seed=getattr(args, "random_seed", None),
            parallelize_sweeps=bool(getattr(args, "parallelize_sweeps", False)),
            require_explicit_plugin_trust=not trust_plugins,
        )
        df = engine.run_batch(
            files,
            pipeline,
            channel_filter=args.channel,
            cross_file_average=args.cross_file_average,
        )
    finally:
        if allow_pickle:
            if prev_pickle_env is None:
                os.environ.pop("SYNAPTIPY_ALLOW_UNSAFE_PICKLE", None)
            else:
                os.environ["SYNAPTIPY_ALLOW_UNSAFE_PICKLE"] = prev_pickle_env

    raw_records = df.to_dict(orient="records") if not df.empty else []
    private_cols = [col for col in df.columns if str(col).startswith("_")]
    export_df = df.drop(columns=private_cols) if private_cols else df
    export_df = sanitize_dataframe_for_csv(export_df)

    layout = str(getattr(args, "format", "wide") or "wide").strip().lower()
    agg_prism = not bool(getattr(args, "no_aggregate_prism", False))

    args.output.parent.mkdir(parents=True, exist_ok=True)
    if raw_records:
        csv_exp = CSVExporter()
        csv_exp.export_results(
            raw_records,
            args.output,
            layout=layout,
            aggregate_by_file=agg_prism,
        )
    else:
        export_df.to_csv(args.output, index=False)
    _write_provenance(args.output, args, pipeline, max_ram_gb=resolved_max_ram_gb)

    if export_df.empty:
        print(f"Batch run produced 0 result rows (wrote empty output to {args.output}).", file=sys.stderr)
        return 1
    if "error" in export_df.columns:
        err_col = export_df["error"]
        non_empty_errs = err_col.notna() & (err_col.astype(str).str.strip() != "")
        if bool(non_empty_errs.all()):
            print(f"All {len(export_df)} batch result row(s) failed (see {args.output}).", file=sys.stderr)
            return 1

    print(f"Wrote {len(export_df)} rows to {args.output}")
    return 0


def _list_analyses() -> int:
    seen: set[str] = set()
    for entry in list_executable_analyses():
        seen.add(entry["name"])
        print(entry["name"])
    for prep_name in sorted(AnalysisRegistry.list_preprocessing()):
        if prep_name not in seen:
            print(prep_name)
    return 0


def _bootstrap_plugins_for_cli(*, trust_user_plugins: bool = False) -> None:
    """Load approved optional plugins matching the GUI SHA-256 trust store.

    Unacknowledged user plugins in ``~/.synaptipy/plugins/`` are blocked by
    default unless previously approved in the GUI or ``--trust-user-plugins``
    was explicitly supplied.
    """
    for failure in PluginManager.load_plugins(require_explicit_trust=not trust_user_plugins):
        print(f"Plugin not loaded: {failure.path.name}: {failure.reason}", file=sys.stderr)


def _run_export_traces(args: argparse.Namespace) -> int:
    """Headless CLI handler for exporting raw or trial-averaged waveforms to CSV/TSV/MAT/NPZ."""
    from synaptipy.infrastructure.exporters.trace_exporter import TraceExporter
    from synaptipy.infrastructure.file_readers.neo_adapter import NeoAdapter

    src = Path(args.file)
    if not physical_path(src).exists():
        print(f"Input file not found: {src}", file=sys.stderr)
        return 2
    rec = NeoAdapter().read_recording(src)
    try:
        res = TraceExporter.export_traces(
            rec,
            args.output,
            fmt=str(getattr(args, "format", "auto") or "auto"),
            mode=str(getattr(args, "mode", "raw") or "raw"),
            channel_ids=getattr(args, "channel", None),
            split_by_sweep=bool(getattr(args, "split_sweeps", False)),
            include_commands=not bool(getattr(args, "no_commands", False)),
        )
    finally:
        if hasattr(rec, "close"):
            rec.close()
    print(f"Exported {res['sweeps_exported']} sweep(s) ({res['format']}) to {res['files_written'][0]}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Headless Synaptipy batch analysis CLI.")
    parser.add_argument("--version", action="version", version=f"synaptipy {__version__}")
    parser.add_argument(
        "--trust-user-plugins",
        action="store_true",
        help="Load unacknowledged user plugins from ~/.synaptipy/plugins/ without prior GUI approval.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    run_parser = subparsers.add_parser("run", help="Run a JSON analysis pipeline on one or more recordings.")
    run_parser.add_argument("files", nargs="+", help="Recording files to analyse.")
    run_parser.add_argument("--pipeline", required=True, type=Path, help="JSON file containing a pipeline list.")
    run_parser.add_argument("--output", required=True, type=Path, help="Destination output path.")
    run_parser.add_argument(
        "--format",
        choices=("wide", "tidy", "prism", "xlsx", "json"),
        default="wide",
        help="Tabular export layout: wide (RFC 4180 CSV), tidy, prism, xlsx (multi-sheet), or json.",
    )
    run_parser.add_argument(
        "--no-aggregate-prism",
        action="store_true",
        help="Export individual sweep rows in Prism layout instead of averaging per recording/cell.",
    )
    run_parser.add_argument("--channel", action="append", help="Channel name or ID to include. Repeatable.")
    run_parser.add_argument(
        "--max-workers", type=int, default=1, help="Number of worker processes (-1 for all CPU cores)."
    )
    run_parser.add_argument(
        "--parallelize-sweeps",
        action="store_true",
        help="Parallelize per-trial analyses across sweeps when file count is smaller than --max-workers.",
    )
    run_parser.add_argument(
        "--max-ram-gb",
        type=float,
        default=None,
        help="Optional memory budget in GB capping concurrent workers and sweep chunk sizes.",
    )
    run_parser.add_argument(
        "--random-seed",
        type=int,
        default=None,
        help="Optional integer base seed propagated per (recording, sweep) for stochastic custom plugins.",
    )
    run_parser.add_argument(
        "--cross-file-average", action="store_true", help="Pool trials across files before analysis."
    )
    run_parser.add_argument(
        "--trust-user-plugins",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Load unacknowledged user plugins from ~/.synaptipy/plugins/ without prior GUI approval.",
    )
    run_parser.add_argument(
        "--allow-unsafe-pickle",
        action="store_true",
        help="Allow loading trusted local .pkl/.pickle recordings via Neo PickleIO for this run.",
    )
    run_parser.set_defaults(func=_run_batch)

    list_parser = subparsers.add_parser("list-analyses", help="Print registered analysis names.")
    list_parser.add_argument(
        "--trust-user-plugins",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Include unacknowledged user plugins from ~/.synaptipy/plugins/ without prior GUI approval.",
    )
    list_parser.set_defaults(func=lambda _args: _list_analyses())

    traces_parser = subparsers.add_parser(
        "export-traces", help="Export raw or trial-averaged waveforms to CSV, TSV, MAT, or NPZ."
    )
    traces_parser.add_argument("file", help="Source recording path.")
    traces_parser.add_argument("--output", required=True, type=Path, help="Destination trace file path.")
    traces_parser.add_argument(
        "--format",
        choices=("auto", "csv", "tsv", "mat", "npz"),
        default="auto",
        help="Trace output format (auto-detected from --output suffix by default).",
    )
    traces_parser.add_argument(
        "--mode",
        choices=("raw", "averaged"),
        default="raw",
        help="Export individual sweeps (raw) or trial-averaged waveforms (averaged).",
    )
    traces_parser.add_argument("--channel", action="append", help="Channel name or ID to include. Repeatable.")
    traces_parser.add_argument("--split-sweeps", action="store_true", help="Write one CSV/TSV file per sweep.")
    traces_parser.add_argument("--no-commands", action="store_true", help="Omit paired stimulus command columns.")
    traces_parser.set_defaults(func=_run_export_traces)
    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _bootstrap_plugins_for_cli(trust_user_plugins=bool(getattr(args, "trust_user_plugins", False)))
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
