#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Empirical scaling benchmark for Synaptipy's BatchAnalysisEngine.

Generates the multi-worker batch scaling data for **Figure 3A–B**
(``paper/analysis_results/benchmark_results_{os}.csv``) in the Synaptipy
manuscript.  To regenerate the benchmark data::

    python paper/scripts/generate_benchmarks.py

Two recording types are benchmarked separately:

  Dataset A  step_current_spiking.abf          spike_detection, all_trials, threshold=-20 mV
             Single channel (IN0), 20 trials x 10 000 samples @ 20 kHz (0.5 s/trial).
  Dataset B  optical_evoked_multichannel.abf   event_detection_threshold, all_trials,
             threshold=2.0 mV.  Four channels, 3 trials x 342 000 samples @ 20 kHz (17.1 s/trial).

10 copies of each file are written to a temporary directory.
Wall-clock time is measured for max_workers in [1, 2, 4, 6, 8] with 3 timed
repeats per configuration; both mean +/- SEM and median wall-clock time are reported.

Results are written to ``paper/analysis_results/benchmark_results_{os}.csv``
by default.

Usage::

    python paper/scripts/generate_benchmarks.py [--output-dir PATH]

Note on worker counts for Apple M-series (2 efficiency + 6 performance cores):
max_workers=6 typically gives the best throughput for CPU-bound tasks because
it saturates the six high-performance cores without spilling onto the slower
efficiency cores. max_workers=8 can be slower when the two efficiency cores
lag behind and become the straggler that sets the total completion time.

Note on "ideal linear speedup": if N independent workers each process exactly
1/N of the files with zero coordination overhead, the total wall-clock time
would be T1/N, where T1 is the single-worker time. This is plotted as a
dashed reference line. In practice, measured throughput falls below this line
for two reasons:
  1. Process-spawn import cost: each worker process must re-import numpy,
     scipy, and neo before doing any work. On macOS (spawn context) this takes
     roughly 1-2 s per worker and is paid once at startup, not per file.
  2. Shared resources: all workers read from the same SSD and share memory
     bandwidth. For analyses whose per-file compute time is short relative to
     the spawn cost (e.g. rmp_analysis at ~35 ms/file), the overhead dominates
     and adding workers increases total time. For heavier pipelines (spike
     detection at ~300-800 ms/file), the spawn cost amortises over many files
     and parallel throughput approaches the ideal line.
"""

import argparse
import csv
import multiprocessing
import shutil
import sys
import tempfile
import time
from pathlib import Path

multiprocessing.freeze_support()

# ---------------------------------------------------------------------------
# Locate repository root; add src/ to import path for editable checkouts.
# ---------------------------------------------------------------------------
_SCRIPT_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _SCRIPT_DIR.parent.parent
_SRC_DIR = _REPO_ROOT / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from synaptipy.core.analysis.batch_engine import BatchAnalysisEngine  # noqa: E402

# ---------------------------------------------------------------------------
# Source recordings and analysis pipelines
# ---------------------------------------------------------------------------
_ABF_SPIKING = _REPO_ROOT / "examples" / "data" / "step_current_spiking.abf"
_ABF_OPTICAL = _REPO_ROOT / "examples" / "data" / "optical_evoked_multichannel.abf"

# spike_detection on every individual trial (1 channel, 20 trials x 10 000 samples @ 20 kHz)
_PIPELINE_SPIKING = [
    {
        "analysis": "spike_detection",
        "scope": "all_trials",
        "params": {
            "threshold": -20.0,
            "refractory_period": 0.002,
        },
    }
]

# threshold-based event detection on the primary voltage channel (IN0, mV)
_PIPELINE_OPTICAL = [
    {
        "analysis": "event_detection_threshold",
        "scope": "all_trials",
        "params": {
            "threshold": 2.0,
            "direction": "positive",
            "refractory_period": 0.005,
        },
    }
]

_N_FILES = 10
# [1, 2, 4, 6, 8] — 6 covers performance-core saturation on Apple M-series
_WORKER_COUNTS = [1, 2, 4, 6, 8]
_N_REPEATS = 3
_OS_TAG = {"darwin": "macos", "win32": "windows"}.get(sys.platform, sys.platform)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _build_file_list(source: Path, tmp_dir: Path) -> list:
    """Copy *source* _N_FILES times into *tmp_dir* and return their paths."""
    if not source.exists():
        raise FileNotFoundError(
            f"Source recording not found: {source}\n" "Ensure examples/data/ is present in the repository."
        )
    file_list = []
    stem = source.stem
    suffix = source.suffix
    for i in range(_N_FILES):
        dest = tmp_dir / f"{stem}_bench_{i:04d}{suffix}"
        shutil.copy2(source, dest)
        file_list.append(dest)
    return file_list


def _timed_run(file_list: list, pipeline: list, max_workers: int) -> dict:
    """Run one batch pass and return elapsed wall-clock and internal breakdown seconds."""
    engine = BatchAnalysisEngine(max_workers=max_workers)
    t0 = time.perf_counter()
    df = engine.run_batch(file_list, pipeline)
    wall_time = time.perf_counter() - t0

    io_and_overhead_time_s = 0.0
    active_compute_time_s = 0.0

    if not df.empty and "compute_time_s" in df.columns:
        df_files = df.drop_duplicates(subset=["file_path"])
        total_compute_s = float(df_files["compute_time_s"].sum())
        active_compute_time_s = total_compute_s / max_workers

        io_and_overhead_time_s = wall_time - active_compute_time_s
        if io_and_overhead_time_s < 0:
            io_and_overhead_time_s = 0.0
            active_compute_time_s = wall_time

    return {
        "wall_time": wall_time,
        "io_and_overhead_time_s": io_and_overhead_time_s,
        "active_compute_time_s": active_compute_time_s,
    }


def _run_dataset(label: str, file_list: list, pipeline: list) -> list:
    """Benchmark one dataset across all worker counts; return result dicts."""
    results = []
    for workers in _WORKER_COUNTS:
        print(f"  [{label}] max_workers={workers} ...", end=" ", flush=True)
        times = []
        io_times = []
        compute_times = []
        for rep in range(_N_REPEATS):
            elapsed = _timed_run(file_list, pipeline, max_workers=workers)
            times.append(elapsed["wall_time"])
            io_times.append(elapsed["io_and_overhead_time_s"])
            compute_times.append(elapsed["active_compute_time_s"])
            print(f"rep{rep + 1}={elapsed['wall_time']:.1f}s", end=" ", flush=True)
        import numpy as np

        mean_time = float(np.mean(times))
        median_time = float(np.median(times))
        sem_time = float(np.std(times, ddof=1) / np.sqrt(len(times))) if len(times) > 1 else 0.0

        mean_io = float(np.mean(io_times))
        sem_io = float(np.std(io_times, ddof=1) / np.sqrt(len(io_times))) if len(io_times) > 1 else 0.0

        mean_compute = float(np.mean(compute_times))
        sem_compute = (
            float(np.std(compute_times, ddof=1) / np.sqrt(len(compute_times))) if len(compute_times) > 1 else 0.0
        )

        print(f"-> mean={mean_time:.2f}s +/- {sem_time:.3f}s (median={median_time:.2f}s)")
        results.append(
            {
                "dataset": label,
                "max_workers": workers,
                "mean_time_s": round(mean_time, 3),
                "median_time_s": round(median_time, 3),
                "sem_time_s": round(sem_time, 3),
                "mean_io_s": round(mean_io, 3),
                "sem_io_s": round(sem_io, 3),
                "mean_compute_s": round(mean_compute, 3),
                "sem_compute_s": round(sem_compute, 3),
                "n_files": _N_FILES,
                "n_repeats": _N_REPEATS,
            }
        )
    return results


def _save_csv(results: list, output_path: Path) -> None:
    """Write combined results to a CSV file."""
    fieldnames = [
        "dataset",
        "max_workers",
        "mean_time_s",
        "median_time_s",
        "sem_time_s",
        "mean_io_s",
        "sem_io_s",
        "mean_compute_s",
        "sem_compute_s",
        "n_files",
        "n_repeats",
    ]
    with open(output_path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(results)
    print(f"Saved CSV : {output_path}")


def _save_plot(results: list, output_path: Path) -> None:
    """Export a 2x2 benchmark figure: raw time and speedup S=T1/TW per dataset."""
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        print("WARNING: matplotlib not available — skipping plot export.")
        return

    datasets = list(dict.fromkeys(r["dataset"] for r in results))
    colors = {
        "step_current_spiking spike_detection": "#1565C0",
        "optical_evoked_multichannel event_detection": "#B71C1C",
    }
    markers = {
        "step_current_spiking spike_detection": "o",
        "optical_evoked_multichannel event_detection": "s",
    }
    panel_labels = ["A", "B", "C", "D"]

    fig, axes = plt.subplots(2, 2, figsize=(12, 9))

    for row_idx, label in enumerate(datasets):
        rows = [r for r in results if r["dataset"] == label]
        workers = [r["max_workers"] for r in rows]
        times = [r["mean_time_s"] for r in rows]
        err_lo = [r["sem_time_s"] for r in rows]
        err_hi = [r["sem_time_s"] for r in rows]

        color = colors.get(label, "#424242")
        marker = markers.get(label, "o")

        # Left column: raw execution time
        ax_time = axes[row_idx, 0]
        ax_time.errorbar(
            workers,
            times,
            yerr=[err_lo, err_hi],
            fmt=marker + "-",
            color=color,
            ecolor="#BDBDBD",
            capsize=5,
            linewidth=2,
            markersize=7,
            label="Mean wall-clock time (+/- SEM)",
        )
        baseline = times[0]
        ideal_time = [baseline / w for w in workers]
        ax_time.plot(workers, ideal_time, "--", color="#9E9E9E", linewidth=1, label="Ideal T\u2081/N")
        ax_time.set_xlabel("CPU Cores (max_workers)", fontsize=11)
        ax_time.set_ylabel("Elapsed Time (s)", fontsize=11)
        ax_time.set_title(f"({panel_labels[row_idx * 2]}) {label} — Execution Time", fontsize=12)
        ax_time.set_xticks(workers)
        ax_time.legend(fontsize=9)
        ax_time.grid(True, alpha=0.3)

        # Right column: speedup S = T1 / TW
        ax_speedup = axes[row_idx, 1]
        speedup = [baseline / t for t in times]
        ax_speedup.plot(
            workers,
            speedup,
            marker + "-",
            color=color,
            linewidth=2,
            markersize=7,
            label="Measured speedup",
        )
        ax_speedup.plot(
            workers,
            [float(w) for w in workers],
            "k--",
            linewidth=1,
            label="Ideal linear S = W",
        )
        ax_speedup.set_xlabel("CPU Cores (max_workers)", fontsize=11)
        ax_speedup.set_ylabel("Speedup (S = T\u2081 / T_W)", fontsize=11)
        ax_speedup.set_title(f"({panel_labels[row_idx * 2 + 1]}) {label} — Speedup", fontsize=12)
        ax_speedup.set_xticks(workers)
        ax_speedup.legend(fontsize=9)
        ax_speedup.grid(True, alpha=0.3)

    fig.suptitle(
        f"BatchAnalysisEngine Scaling — {_N_FILES} files, {_N_REPEATS} repeats "
        f"(Apple M-series, 6P+2E cores, 32 GB RAM)",
        fontsize=11,
    )
    fig.tight_layout()
    fig.savefig(output_path, dpi=150)
    plt.close(fig)
    print(f"Saved plot: {output_path}")


def main(output_dir: Path) -> None:
    """Run benchmarks for both datasets and write results."""
    output_dir.mkdir(parents=True, exist_ok=True)

    print(f"Hardware: {multiprocessing.cpu_count()} logical CPUs visible to Python")
    print(f"n_files={_N_FILES}, n_repeats={_N_REPEATS}, workers={_WORKER_COUNTS}\n")

    all_results = []

    with tempfile.TemporaryDirectory(prefix="synaptipy_bench_") as tmp:
        tmp_path = Path(tmp)

        print(f"Building {_N_FILES}-file dataset from: {_ABF_SPIKING.name}")
        files_spiking = _build_file_list(_ABF_SPIKING, tmp_path)
        print(f"Building {_N_FILES}-file dataset from: {_ABF_OPTICAL.name}")
        files_optical = _build_file_list(_ABF_OPTICAL, tmp_path)

        print("\n--- Dataset A: spike detection (step_current_spiking) ---")
        all_results += _run_dataset("step_current_spiking spike_detection", files_spiking, _PIPELINE_SPIKING)

        print("\n--- Dataset B: event detection threshold (optical_evoked_multichannel) ---")
        all_results += _run_dataset("optical_evoked_multichannel event_detection", files_optical, _PIPELINE_OPTICAL)

    _save_csv(all_results, output_dir / f"benchmark_results_{_OS_TAG}.csv")
    pass

    print("\nSummary:")
    print(
        f"  {'Dataset':<28}  {'Workers':>7}  {'Mean (s)':>10}  "
        f"{'Median (s)':>10}  {'I/O (s)':>7}  {'Compute (s)':>11}"
    )
    for r in all_results:
        print(
            f"  {r['dataset']:<28}  {r['max_workers']:>7}  "
            f"{r['mean_time_s']:>10.3f}  {r.get('median_time_s', r['mean_time_s']):>10.3f}  "
            f"{r.get('mean_io_s', 0):>7.3f}  {r.get('mean_compute_s', 0):>11.3f}"
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Synaptipy BatchAnalysisEngine scaling benchmark")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=_REPO_ROOT / "paper" / "analysis_results",
        help="Output directory for CSV results (default: paper/analysis_results/)",
    )
    args = parser.parse_args()
    main(args.output_dir)
