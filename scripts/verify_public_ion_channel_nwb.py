#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Offline / on-demand verification helper for public CC-BY voltage-clamp recordings
(e.g., Blue Brain Channelpedia or DANDI NWB / ABF ion-channel step files).

Not executed during network-isolated GitHub Actions CI runs.

Usage
-----
    python scripts/verify_public_ion_channel_nwb.py --file /path/to/kv_channel.nwb
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict

from synaptipy.core.analysis.batch_engine import BatchAnalysisEngine
from synaptipy.infrastructure.exporters.csv_exporter import CSVExporter
from synaptipy.infrastructure.file_readers.neo_adapter import NeoAdapter


def verify_recording_file(file_path: Path, output_dir: Path, fixed_e_rev_mv: float = -85.0) -> Dict[str, Any]:
    """Load *file_path* via NeoAdapter, run ``ion_activation``, and export summary + curve CSVs."""
    adapter = NeoAdapter()
    protocols = adapter.get_file_protocols(file_path)
    rec = adapter.read_recording(file_path, protocol=protocols[0] if protocols else None)

    vc_channels = [
        cid
        for cid, ch in rec.channels.items()
        if str(getattr(ch, "units", "")).strip().lower() in ("pa", "na", "ua", "a", "picoampere", "amperes")
    ]
    if not vc_channels:
        raise ValueError(f"No current-recording voltage-clamp channels found in {file_path.name}.")

    engine = BatchAnalysisEngine(neo_adapter=adapter, max_workers=1)
    df = engine.run_batch(
        [rec],
        [
            {
                "analysis": "ion_activation",
                "scope": "channel_set",
                "params": {
                    "measure_mode": "abs_peak",
                    "e_rev_mode": "fixed_nernst",
                    "fixed_e_rev_mv": float(fixed_e_rev_mv),
                },
            }
        ],
        channel_filter=[vc_channels[0]],
    )
    if df.empty:
        raise RuntimeError(f"BatchAnalysisEngine produced no rows for {file_path.name}.")

    output_dir.mkdir(parents=True, exist_ok=True)
    csv_out = output_dir / f"{file_path.stem}_ion_activation.csv"
    rows = df.to_dict("records")
    CSVExporter().export_analysis_results(rows, csv_out)
    row0 = rows[0]
    return {
        "file": file_path.name,
        "protocols_detected": protocols,
        "channel_analyzed": row0.get("channel"),
        "trial_count": row0.get("trial_count"),
        "v_cmd_source_used": row0.get("v_cmd_source_used"),
        "g_max": row0.get("g_max"),
        "v_half_mv": row0.get("v_half_mv"),
        "slope_k_mv": row0.get("slope_k_mv"),
        "boltzmann_r2": row0.get("boltzmann_r2"),
        "summary_csv": str(csv_out),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify voltage-clamp ion-channel analysis on an NWB/ABF/HEKA file.")
    parser.add_argument("--file", type=Path, required=True, help="Path to voltage-clamp recording (.nwb, .abf, .dat).")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("build/ion_channel_verification"),
        help="Directory for exported CSV verification artifacts.",
    )
    parser.add_argument("--e-rev-mv", type=float, default=-85.0, help="Fallback Nernst reversal potential (mV).")
    args = parser.parse_args()

    if not args.file.exists():
        print(f"File not found: {args.file}", file=sys.stderr)
        return 1

    summary = verify_recording_file(args.file, args.output_dir, fixed_e_rev_mv=args.e_rev_mv)
    print(json.dumps(summary, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
