#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Reproducible multi-vendor file-format and Neo schema compliance verifier for SynaptiPy.

Downloads SHA-256-pinned public electrophysiology recordings defined in
``paper/external_format_manifest.json`` (from ``NeuralEnsemble/ephy_testing_data``,
``delvendahl/miniML``, and ``ZeitgeberH/patchview``) into
``paper/data/external_format_cache/``, then verifies every file end to end:

1. ``NeoAdapter.read_recording(...)`` (including multi-series HEKA protocol splitting)
2. ``neo.test.tools.assert_neo_object_is_compliant(block)``
3. ``BatchAnalysisEngine.run_batch(...)``
4. ``CSVExporter`` (CSV, multi-sheet ``.xlsx``, clean ``.json``), ``TraceExporter`` (``.npz``),
   and ``NWBExporter`` + ``pynwb.validate(...)``
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import sys
import tempfile
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Dict, List

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))

from neo.test.tools import assert_neo_object_is_compliant  # noqa: E402
from pynwb import NWBHDF5IO, validate  # noqa: E402

import synaptipy  # noqa: E402
from synaptipy.core.analysis.batch_engine import BatchAnalysisEngine  # noqa: E402
from synaptipy.infrastructure.exporters.csv_exporter import CSVExporter  # noqa: E402
from synaptipy.infrastructure.exporters.nwb_exporter import NWBExporter  # noqa: E402
from synaptipy.infrastructure.exporters.trace_exporter import TraceExporter  # noqa: E402
from synaptipy.infrastructure.file_readers.neo_adapter import NeoAdapter  # noqa: E402


def _ensure_cached_file(cache_dir: Path, filename: str, url: str, expected_sha256: str, offline: bool) -> Path:
    """Return local cached path after verifying its SHA-256 digest (downloading if missing)."""
    dest = cache_dir / filename
    if not dest.is_file():
        if offline:
            raise FileNotFoundError(f"Cached file missing in offline mode: {dest}")
        cache_dir.mkdir(parents=True, exist_ok=True)
        req = urllib.request.Request(url, headers={"User-Agent": f"SynaptiPy-FormatAudit/{synaptipy.__version__}"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            dest.write_bytes(resp.read())

    digest = hashlib.sha256(dest.read_bytes()).hexdigest()
    if expected_sha256 and digest != expected_sha256:
        raise ValueError(f"SHA-256 mismatch for '{filename}': expected {expected_sha256}, got {digest}")
    return dest


def _verify_all_exports(rec, row_records: List[Dict[str, Any]], entry: Dict[str, Any], tmp: Path, tag: str) -> None:
    """Exercise CSV, multi-sheet XLSX, clean JSON, NPZ waveform trace, and pynwb-validated NWB 2.x export."""
    csv_exporter = CSVExporter()
    if not csv_exporter.export_analysis_results(row_records, tmp / f"res_{tag}.csv"):
        raise RuntimeError(f"CSV export failed for {entry['filename']}")
    if not csv_exporter.export_results(row_records, tmp / f"res_{tag}.xlsx", layout="xlsx"):
        raise RuntimeError(f"Multi-sheet XLSX export failed for {entry['filename']}")
    if not csv_exporter.export_results(row_records, tmp / f"res_{tag}.json", layout="json"):
        raise RuntimeError(f"Clean JSON export failed for {entry['filename']}")

    trace_info = TraceExporter.export_traces(rec, tmp / f"traces_{tag}.npz", fmt="npz", trial_indices=[0])
    if not trace_info.get("files_written"):
        raise RuntimeError(f"Waveform trace NPZ export failed for {entry['filename']}")

    nwb_out = tmp / f"res_{tag}.nwb"
    meta = {
        "session_description": f"Format verification: {entry['format']}",
        "identifier": str(uuid.uuid4()),
        "session_start_time": datetime.datetime.now(datetime.timezone.utc),
        "subject_id": entry["id"],
        "species": "Mus musculus",
        "device_name": "Electrophysiology Amplifier",
        "device_description": entry["format"],
    }
    NWBExporter().export(rec, nwb_out, meta, analysis_results=row_records)
    with NWBHDF5IO(str(nwb_out), "r") as io:
        val_errs = validate(io=io)
        if val_errs:
            raise RuntimeError(f"NWB 2.x validation failed for {entry['filename']}: {val_errs}")


def run_verification(manifest_path: Path, offline: bool = False) -> List[Dict[str, Any]]:
    """Verify all entries in *manifest_path* and return per-entry summary records."""
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    cache_dir = REPO_ROOT / manifest["cache_directory"]
    adapter = NeoAdapter()
    engine = BatchAnalysisEngine(max_workers=1)
    results: List[Dict[str, Any]] = []

    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp = Path(tmp_dir)
        for item_idx, entry in enumerate(manifest["files"]):
            fpath = _ensure_cached_file(cache_dir, entry["filename"], entry["url"], entry["sha256"], offline)
            for comp in entry.get("companion_files", []):
                _ensure_cached_file(cache_dir, comp["filename"], comp["url"], comp["sha256"], offline)

            max_ch = entry.get("max_channels")
            for proto_idx, proto in enumerate(entry.get("protocols", [None])):
                whitelist = None
                if max_ch is not None:
                    probe_rec = adapter.read_recording(fpath, protocol=proto)
                    whitelist = list(probe_rec.channels.keys())[: int(max_ch)]

                rec = adapter.read_recording(fpath, protocol=proto, channel_whitelist=whitelist)
                blk = getattr(rec.source_handle, "_block", None)
                assert blk is not None, f"Missing Neo Block on source_handle for {entry['filename']}"
                assert_neo_object_is_compliant(blk)

                ch0 = next(iter(rec.channels.values()))
                pipeline: List[Dict[str, Any]] = [
                    {
                        "analysis": "rmp_analysis",
                        "scope": "first_trial",
                        "params": {"baseline_start": 0.0, "baseline_end": 0.02},
                    }
                ]
                if "v" in (ch0.units or "").lower() and ch0.sampling_rate >= 5000.0:
                    pipeline.append(
                        {"analysis": "spike_detection", "scope": "first_trial", "params": {"threshold": -20.0}}
                    )

                df = engine.run_batch([rec], pipeline)
                if df.empty:
                    raise RuntimeError(f"BatchAnalysisEngine returned empty table for {entry['filename']} ({proto})")

                _verify_all_exports(rec, df.to_dict("records"), entry, tmp, f"{item_idx}_{proto_idx}")

                results.append(
                    {
                        "id": entry["id"],
                        "format": entry["format"],
                        "extension": entry["extension"],
                        "filename": entry["filename"],
                        "protocol": proto,
                        "synaptipy_version": synaptipy.__version__,
                        "neo_compliant": True,
                        "tabular_exports_valid": True,
                        "trace_export_valid": True,
                        "nwb_valid": True,
                        "channels_loaded": len(rec.channels),
                        "primary_channel": ch0.name,
                        "units": ch0.units,
                        "sampling_rate_hz": round(float(ch0.sampling_rate), 3),
                        "num_trials": ch0.num_trials,
                        "has_command_waveform": bool(ch0.current_data_trials),
                        "recording_temperature_c": rec.recording_temperature,
                        "source_citation": entry["citation"],
                    }
                )
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify public multi-vendor electrophysiology formats in SynaptiPy.")
    parser.add_argument(
        "--manifest",
        type=Path,
        default=REPO_ROOT / "paper" / "external_format_manifest.json",
        help="Path to external format manifest JSON.",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Require all files to exist in local cache without network downloads.",
    )
    args = parser.parse_args()

    records = run_verification(args.manifest, offline=args.offline)
    out_dir = REPO_ROOT / "paper" / "analysis_results"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_json = out_dir / "external_format_verification.json"
    out_json.write_text(json.dumps(records, indent=2) + "\n", encoding="utf-8")
    for r in records:
        print(
            f"[PASS] {r['format']} ({r['filename']}, protocol={r['protocol']}): "
            f"{r['num_trials']} sweep(s), {r['units']} @ {r['sampling_rate_hz']} Hz | "
            f"Neo compliant + NWB 2.x valid"
        )
    print(f"\nVerified {len(records)} multi-vendor dataset runs -> {out_json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
