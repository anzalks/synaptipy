#!/usr/bin/env python3
"""
SynaptiPy modular runner for generating paper tables.

Downloads NWB files from the Allen Institute Cell Types Database,
runs SynaptiPy, eFEL, and IPFX, and generates Extended Data Tables 1 & 2
(Active and Passive properties) to fully reproduce the benchmarks.
Also plots raw traces for manual verification.

Usage:
    python scripts/generate_paper_tables.py
"""

import argparse
import json
import logging
import platform
import subprocess
import sys
import warnings
from datetime import datetime, timezone
from importlib import metadata
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import pearsonr, shapiro, spearmanr
from scipy.stats import t as student_t

# Fix for xarray/allensdk with NumPy 2.0+
if not hasattr(np, "unicode_"):
    np.unicode_ = np.str_
if not hasattr(np, "VisibleDeprecationWarning"):
    np.VisibleDeprecationWarning = UserWarning

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))

from synaptipy.core.analysis.batch_engine import BatchAnalysisEngine  # noqa: E402
from synaptipy.core.data_model import Channel, Recording  # noqa: E402
from synaptipy.infrastructure.file_readers.neo_source_handle import NeoSourceHandle  # noqa: E402

CACHE_DIR = REPO_ROOT / "paper" / "data" / "allen_cache"
OUT_DIR = REPO_ROOT / "paper" / "analysis_results"
PLOTS_DIR = REPO_ROOT / "paper" / "raw_nwb_plots"
DEFAULT_MANIFEST = REPO_ROOT / "paper" / "data_manifest.json"

OUT_DIR.mkdir(parents=True, exist_ok=True)
CACHE_DIR.mkdir(parents=True, exist_ok=True)
PLOTS_DIR.mkdir(parents=True, exist_ok=True)

# Patch numpy 2.0 breaking changes inside allensdk before heavy use
if not hasattr(np, "unicode_"):
    np.unicode_ = np.str_
if not hasattr(np, "VisibleDeprecationWarning"):
    np.VisibleDeprecationWarning = DeprecationWarning

# Created lazily in main(). This lets --help and --check-only run without
# installing the heavy paper-only AllenSDK/IPFX/eFEL stack.
ctc = None

TARGET_N = 10

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger(__name__)


# -- Reproduction Metadata ----------------------------------------------------


def load_data_manifest(path: Path) -> dict:
    """Load and validate the paper dataset manifest."""
    manifest = json.loads(path.read_text(encoding="utf-8"))
    cells = manifest.get("cells", [])
    if not cells:
        raise ValueError(f"No cells listed in data manifest: {path}")
    missing = [c for c in cells if "cell_id" not in c]
    if missing:
        raise ValueError(f"Every manifest cell entry must include cell_id: {path}")
    return manifest


def _git_commit() -> str:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        return result.stdout.strip() if result.returncode == 0 else "unknown"
    except Exception:
        return "unknown"


def _package_version(name: str) -> str:
    if name == "synaptipy":
        try:
            import synaptipy

            return str(synaptipy.__version__)
        except Exception:
            pass
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return "not-installed"


def write_run_provenance(manifest: dict, args: argparse.Namespace, downloaded_cells: list) -> None:
    """Write a machine-readable provenance sidecar for regenerated paper tables."""
    payload = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "git_commit": _git_commit(),
        "python": sys.version,
        "platform": platform.platform(),
        "arguments": {
            "manifest": str(args.manifest),
            "force": bool(args.force),
            "skip_plots": bool(args.skip_plots),
            "no_paper_update": bool(args.no_paper_update),
            "cache_dir": str(args.cache_dir),
            "output_dir": str(args.output_dir),
            "plots_dir": str(args.plots_dir),
        },
        "manifest": manifest,
        "downloaded_cell_ids": [int(cell_id) for cell_id, *_ in downloaded_cells],
        "versions": {
            "synaptipy": _package_version("synaptipy"),
            "numpy": np.__version__,
            "pandas": pd.__version__,
            "scipy": _package_version("scipy"),
            "matplotlib": _package_version("matplotlib"),
            "allensdk": _package_version("allensdk"),
            "efel": _package_version("efel"),
            "ipfx": _package_version("ipfx"),
        },
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "paper_tables_provenance.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")


# -- Stats Helpers ------------------------------------------------------------


def corr_summary(x: np.ndarray, y: np.ndarray) -> dict:
    mask = ~(np.isnan(x) | np.isnan(y))
    x, y = x[mask], y[mask]
    n = len(x)
    if n < 3:
        return dict(
            n=n,
            r=np.nan,
            p=np.nan,
            rho=np.nan,
            p_rho=np.nan,
            shapiro_w=np.nan,
            shapiro_p=np.nan,
            bias=np.nan,
            loa_upper=np.nan,
            loa_lower=np.nan,
        )
    r, p = pearsonr(x, y)
    rho, p_rho = spearmanr(x, y)
    diff = y - x
    mean_diff = float(np.mean(diff))
    std_diff = float(np.std(diff, ddof=1))
    if n >= 3 and std_diff > 1e-12:
        shapiro_w, shapiro_p = shapiro(diff[:5000])
    else:
        shapiro_w, shapiro_p = np.nan, np.nan
    return dict(
        n=n,
        r=round(float(r), 4),
        p=float(p),
        rho=round(float(rho), 4),
        p_rho=float(p_rho),
        shapiro_w=round(float(shapiro_w), 4) if not np.isnan(shapiro_w) else np.nan,
        shapiro_p=float(shapiro_p) if not np.isnan(shapiro_p) else np.nan,
        bias=round(mean_diff, 3),
        loa_upper=round(mean_diff + 1.96 * std_diff, 3),
        loa_lower=round(mean_diff - 1.96 * std_diff, 3),
    )


def detect_sustained_step(
    i: np.ndarray,
    t: np.ndarray,
    polarity: str = "negative",
    min_duration_s: float = 0.2,
    threshold_pa: float = 10.0,
):
    """Detect the primary sustained Long Square current step, ignoring brief pre-sweep test pulses.

    Returns (s_idx, e_idx, s_t, e_t, step_amp_pa) or None if no sustained step is found.
    """
    if len(i) < 20 or len(t) != len(i):
        return None

    n_pre = max(5, int(0.01 * len(i)))
    n_post = max(5, int(0.05 * len(i)))
    pre_post = np.concatenate([i[:n_pre], i[len(i) - n_post :]])
    baseline_i = float(np.median(pre_post))

    if polarity == "negative":
        active = (i - baseline_i) < -abs(threshold_pa)
    else:
        active = (i - baseline_i) > abs(threshold_pa)

    if not np.any(active):
        return None

    padded = np.concatenate(([False], active, [False]))
    edges = np.diff(padded.astype(int))
    starts = np.where(edges == 1)[0]
    ends = np.where(edges == -1)[0] - 1

    best = None
    best_dur = 0.0
    for s_idx, e_idx in zip(starts, ends):
        if e_idx <= s_idx:
            continue
        dur = float(t[e_idx] - t[s_idx])
        if dur > best_dur:
            best_dur = dur
            best = (int(s_idx), int(e_idx), dur)

    if best is None or best_dur < min(min_duration_s, 0.05):
        return None
    if best_dur < min_duration_s and float(t[-1] - t[0]) > 1.0:
        return None

    s_idx, e_idx, _ = best
    s_t = float(t[s_idx])
    e_t = float(t[e_idx])

    margin = max(1, int(0.05 * (e_idx - s_idx)))
    step_slice = i[s_idx + margin : max(s_idx + margin + 1, e_idx - margin)]
    base_start_idx = int(np.searchsorted(t, max(0.0, s_t - 0.2)))
    base_end_idx = max(base_start_idx + 1, int(np.searchsorted(t, max(0.0, s_t - 0.005))))
    pre_step_base = float(np.mean(i[base_start_idx:base_end_idx]))
    step_amp = float(np.mean(step_slice)) - pre_step_base

    return s_idx, e_idx, s_t, e_t, step_amp


def bland_altman_summary(x: np.ndarray, y: np.ndarray) -> dict:
    """Return Bland-Altman agreement statistics (x=reference, y=SynaptiPy)."""
    mask = ~(np.isnan(x) | np.isnan(y))
    x, y = x[mask], y[mask]
    n = len(x)
    if n < 3:
        return dict(n=n, bias=np.nan, loa_upper=np.nan, loa_lower=np.nan)
    diff = y - x
    mean_diff = float(np.mean(diff))
    std_diff = float(np.std(diff, ddof=1))
    return dict(
        n=n,
        bias=round(mean_diff, 3),
        loa_upper=round(mean_diff + 1.96 * std_diff, 3),
        loa_lower=round(mean_diff - 1.96 * std_diff, 3),
    )


def fmt_p(p: float) -> str:
    if np.isnan(p):
        return "N/A"
    if p < 1e-16:
        return "< 1e-16"
    if p < 0.0001:
        return f"{p:.2e}"
    return f"{p:.4f}"


def fmt_p_rel(symbol: str, p: float) -> str:
    """Format 'symbol = val' or 'symbol < 1e-16' without '= <'."""
    if np.isnan(p):
        return f"{symbol} = N/A"
    if p < 1e-16:
        return f"{symbol} < 1e-16"
    return f"{symbol} = {fmt_p(p)}"


def _fmt_signed(val: float, decimals: int) -> str:
    """Format signed float while rendering rounded zero without a '+' or '-' sign."""
    rounded = round(float(val), decimals)
    if rounded == 0:
        return f"{0.0:.{decimals}f}"
    if rounded > 0:
        return f"+{rounded:.{decimals}f}"
    return f"-{abs(rounded):.{decimals}f}"


# ── Allen Helpers ─────────────────────────────────────────────────────────────


def get_stimulus_name(ephys_data, sn):
    meta = ephys_data.get_sweep_metadata(sn)
    name = meta.get("aibs_stimulus_name") or meta.get("stimulus_name") or b"Unknown"
    if isinstance(name, bytes):
        name = name.decode("utf-8", errors="ignore")
    return name


def get_valid_sweeps(ephys_data, cell_id):
    """Return sweep numbers whose stimulus type contains 'Square' or 'Ramp'."""
    if ctc is None:
        raise RuntimeError("Allen CellTypesCache is not initialised. Run through main(), not this helper directly.")
    out = []
    # Fetch sweep metadata
    sweeps_meta = ctc.get_ephys_sweeps(cell_id)
    valid_sweep_nums = {s["sweep_number"] for s in sweeps_meta}

    for sn in ephys_data.get_sweep_numbers():
        if sn not in valid_sweep_nums:
            continue
        name = get_stimulus_name(ephys_data, sn)
        if any(p in name for p in ["Square", "Ramp"]):
            out.append(sn)
    return out


# ── Plotting Helper ───────────────────────────────────────────────────────────


def plot_cell_summaries(downloaded_cells):  # noqa: C901
    log.info("Generating overlaid summary plots for each cell...")

    import matplotlib.pyplot as plt

    from synaptipy.infrastructure.file_readers.neo_adapter import NeoAdapter

    adapter = NeoAdapter()

    for cell_id, structure, ephys_data, nwb_path in downloaded_cells:
        sweeps = get_valid_sweeps(ephys_data, cell_id)

        # Load the recording once for speed
        syn_rec = adapter.read_recording(nwb_path)
        ch_v = syn_rec.channels.get("0")
        ch_i = syn_rec.channels.get("1")
        if not ch_v or not ch_i:
            continue

        # Map sweep names to trial index
        sweep_to_trial = {}
        trial_iter = ch_v._trial_names if hasattr(ch_v, "_trial_names") else range(len(ch_v.data_trials))
        for idx, t_name in enumerate(trial_iter):
            seg_name = getattr(syn_rec.source_handle._block.segments[idx], "name", f"Sweep_{idx}")
            if seg_name.startswith("Sweep_"):
                s_num = int(seg_name.split("_")[-1])
                sweep_to_trial[s_num] = idx

        # Group sweeps by protocol
        protocols = {}
        for sn in sweeps:
            protocol = get_stimulus_name(ephys_data, sn)
            if protocol not in protocols:
                protocols[protocol] = []
            protocols[protocol].append(sn)

        for protocol, p_sweeps in protocols.items():
            fig, axs = plt.subplots(2, 2, figsize=(14, 10))
            ax_act, ax_pass = axs[0, 0], axs[0, 1]
            ax_act_i, ax_pass_i = axs[1, 0], axs[1, 1]

            # Paper-style spine removal
            for ax in [ax_act, ax_pass, ax_act_i, ax_pass_i]:
                ax.spines["top"].set_visible(False)
                ax.spines["right"].set_visible(False)

            from synaptipy.shared.constants import TRIAL_COLOR

            rgb_color = tuple(c / 255.0 for c in TRIAL_COLOR)
            colors = [rgb_color] * len(p_sweeps)

            for sn, c in zip(p_sweeps, colors):
                t_idx = sweep_to_trial.get(sn)
                if t_idx is None:
                    continue

                # Fetch directly from memory arrays and downsample by 10 for performance
                v = ch_v.data_trials[t_idx][::10]
                i = ch_i.data_trials[t_idx][::10]
                sr = ch_v.sampling_rate / 10.0
                t = np.arange(len(v)) / sr

                if any(i < -15):
                    ax_pass.plot(t, v, color=c, linewidth=0.8, alpha=0.7, rasterized=True)
                    ax_pass_i.plot(t, i, color=c, linewidth=0.8, alpha=0.7, rasterized=True)
                if any(i > 15):
                    ax_act.plot(t, v, color=c, linewidth=0.8, alpha=0.7, rasterized=True)
                    ax_act_i.plot(t, i, color=c, linewidth=0.8, alpha=0.7, rasterized=True)

            # Panel A: Active Sweeps (Voltage)
            ax_act.text(
                -0.05, 1.15, "A", transform=ax_act.transAxes, fontsize=18, fontweight="bold", va="top", ha="right"
            )
            ax_act.set_title("Active Sweeps", loc="left", fontsize=14)
            ax_act.set_ylabel("Membrane Potential (mV)", fontsize=12)

            # Panel B: Passive Sweeps (Voltage)
            ax_pass.text(
                -0.05, 1.15, "B", transform=ax_pass.transAxes, fontsize=18, fontweight="bold", va="top", ha="right"
            )
            ax_pass.set_title("Passive Sweeps", loc="left", fontsize=14)

            # Panel C: Active Protocol (Current)
            ax_act_i.text(
                -0.05, 1.15, "C", transform=ax_act_i.transAxes, fontsize=18, fontweight="bold", va="top", ha="right"
            )
            ax_act_i.set_title("Active Protocol", loc="left", fontsize=14)
            ax_act_i.set_ylabel("Injected Current (pA)", fontsize=12)
            ax_act_i.set_xlabel("Time (s)", fontsize=12)

            # Panel D: Passive Protocol (Current)
            ax_pass_i.text(
                -0.05, 1.15, "D", transform=ax_pass_i.transAxes, fontsize=18, fontweight="bold", va="top", ha="right"
            )
            ax_pass_i.set_title("Passive Protocol", loc="left", fontsize=14)
            ax_pass_i.set_xlabel("Time (s)", fontsize=12)

            # Add tight layout and subtle sub-titles
            fig.suptitle(f"Cell {cell_id} | {protocol}", fontsize=16, y=0.98)
            plt.tight_layout(rect=[0.05, 0.03, 1, 0.92])

            clean_proto = protocol.replace(" ", "_").lower()
            plot_filename = PLOTS_DIR / f"cell_{cell_id}_{clean_proto}_summary.png"
            plt.savefig(plot_filename, dpi=300, bbox_inches="tight")
            plt.close(fig)


# -- Runners ------------------------------------------------------------------


class SynaptiPyRunner:
    @staticmethod
    def run_spikes(  # noqa: C901
        syn_rec,
        sweep_name: str,
        s_t: float = None,
        e_t: float = None,
        stim_amp: float = None,
    ) -> dict:
        import neo
        import quantities as pq

        spk_params = {
            "threshold": -20.0,
            "refractory_period": 0.002,
            "dvdt_threshold": 20.0,
            "sigma_ms": 0.0,
        }
        train_params = {"spike_threshold": -20.0, "analysis_end_s": 0.0}
        excit_params = {"threshold": -20.0}

        if s_t is not None and e_t is not None and e_t > s_t:
            spk_params["stim_onset_s"] = float(s_t)
            spk_params["stim_end_s"] = float(e_t)
            train_params["analysis_start_s"] = float(s_t)
            train_params["analysis_end_s"] = float(e_t)
            excit_params["analysis_start_s"] = float(s_t)
            excit_params["analysis_end_s"] = float(e_t)
        if stim_amp is not None:
            excit_params["current_steps"] = [float(stim_amp)]

        pipeline = [
            {
                "analysis": "spike_detection",
                "scope": "all_trials",
                "params": spk_params,
            },
            {
                "analysis": "train_dynamics",
                "scope": "average",
                "params": train_params,
            },
            {
                "analysis": "excitability_analysis",
                "scope": "all_trials",
                "params": excit_params,
            },
        ]

        ch_0 = syn_rec.channels.get("0")
        if not ch_0:
            return {}

        trial_idx = -1
        trial_iter = ch_0._trial_names if hasattr(ch_0, "_trial_names") else range(len(ch_0.data_trials))
        for i, t_name in enumerate(trial_iter):
            if getattr(syn_rec.source_handle._block.segments[i], "name", f"Sweep_{i}") == sweep_name:
                trial_idx = i
                break

        if trial_idx == -1:
            return {}

        v = ch_0.data_trials[trial_idx]
        sr = ch_0.sampling_rate

        blk = neo.Block()
        seg = neo.Segment(name=sweep_name)
        blk.segments.append(seg)
        anasig = neo.AnalogSignal(v, units="mV", sampling_rate=sr * pq.Hz, name="Voltage")
        seg.analogsignals.append(anasig)

        ch = Channel(id="CH_0", name="Voltage", units="mV", sampling_rate=float(sr), data_trials=[v])

        recording = Recording(source_file=syn_rec.source_file)
        recording.channels = {"CH_0": ch}
        recording.source_handle = NeoSourceHandle(source_path=syn_rec.source_file, block=blk)

        engine = BatchAnalysisEngine(max_workers=1)
        df = engine.run_batch([recording], pipeline)
        if df.empty:
            return {}
        row_dict = {}
        for row in df.to_dict("records"):
            for k, val in row.items():
                if val is not None:
                    if isinstance(val, float) and np.isnan(val):
                        continue
                    row_dict[k] = val
        return row_dict

    @staticmethod
    def run_passive(syn_rec, sweep_name: str, i: np.ndarray, t: np.ndarray) -> dict:  # noqa: C901
        import neo
        import quantities as pq

        ch_0 = syn_rec.channels.get("0")
        if not ch_0:
            return {}

        trial_idx = -1
        trial_iter = ch_0._trial_names if hasattr(ch_0, "_trial_names") else range(len(ch_0.data_trials))
        for idx, t_name in enumerate(trial_iter):
            if getattr(syn_rec.source_handle._block.segments[idx], "name", f"Sweep_{idx}") == sweep_name:
                trial_idx = idx
                break

        if trial_idx == -1:
            return {}

        v = ch_0.data_trials[trial_idx]
        sr = ch_0.sampling_rate

        step_info = detect_sustained_step(i, t, polarity="negative", min_duration_s=0.2, threshold_pa=10.0)
        if step_info is None:
            return {}
        _, _, s_t, e_t, amp = step_info
        base_start = max(0.0, s_t - 0.2)
        base_end = max(base_start + 0.005, s_t - 0.005)
        step_dur = max(0.05, e_t - s_t)
        ss_win = min(0.1, step_dur * 0.2)

        blk = neo.Block()
        seg = neo.Segment(name=sweep_name)
        blk.segments.append(seg)
        anasig = neo.AnalogSignal(v, units="mV", sampling_rate=sr * pq.Hz, name="Voltage")
        seg.analogsignals.append(anasig)

        ch = Channel(id="CH_0", name="Voltage", units="mV", sampling_rate=float(sr), data_trials=[v])

        recording = Recording(source_file=syn_rec.source_file)
        recording.channels = {"CH_0": ch}
        recording.source_handle = NeoSourceHandle(source_path=syn_rec.source_file, block=blk)

        pipeline = [
            {
                "analysis": "rmp_analysis",
                "scope": "all_trials",
                "params": {"baseline_start": base_start, "baseline_end": base_end},
            },
            {
                "analysis": "rin_analysis",
                "scope": "all_trials",
                "params": {
                    "baseline_start": base_start,
                    "baseline_end": base_end,
                    "response_start": s_t,
                    "response_end": e_t,
                    "current_amplitude": float(amp),
                    "auto_detect_pulse": False,
                },
            },
            {
                "analysis": "tau_analysis",
                "scope": "all_trials",
                "params": {
                    "stim_start_time": s_t,
                    "fit_duration": min(0.10, max(0.02, step_dur * 0.25)),
                    "pct_of_peak": 0.9,
                    "model": "mono",
                },
            },
            {
                "analysis": "sag_ratio_analysis",
                "scope": "all_trials",
                "params": {
                    "baseline_start": base_start,
                    "baseline_end": base_end,
                    "peak_window_start": s_t,
                    "peak_window_end": e_t - 0.005,
                    "ss_window_start": e_t - ss_win,
                    "ss_window_end": e_t - 0.005,
                },
            },
        ]

        engine = BatchAnalysisEngine(max_workers=1)
        df = engine.run_batch([recording], pipeline)
        if df.empty:
            return {}
        row_dict = {}
        for row in df.to_dict("records"):
            for k, val in row.items():
                if val is not None:
                    if isinstance(val, float) and np.isnan(val):
                        continue
                    row_dict[k] = val
        return row_dict


class EFELRunner:
    @staticmethod
    def run_sweep_spikes(v: np.ndarray, t: np.ndarray, s_t: float = None, e_t: float = None) -> dict:
        import efel

        efel.reset()
        set_double = getattr(efel, "set_double_setting", efel.setDoubleSetting)
        set_double("DerivativeThreshold", 20.0)
        if len(t) > 1:
            dt_ms = float((t[1] - t[0]) * 1000.0)
            if dt_ms > 0:
                # Cap resampling no finer than 0.02 ms (50 kHz) to avoid single-bit 200 kHz ADC
                # quantization spikes while preserving full 10 kHz hardware-filtered upstroke kinetics.
                set_double("interp_step", max(dt_ms, 0.02))

        stim_start_ms = float((s_t if s_t is not None else t[0]) * 1000.0)
        stim_end_ms = float((e_t if e_t is not None else t[-1]) * 1000.0)
        trace = {"T": t * 1000.0, "V": v, "stim_start": [stim_start_ms], "stim_end": [stim_end_ms]}
        want = [
            "peak_voltage",
            "AP_duration_half_width",
            "AP_rise_rate",
            "AP_fall_rate",
            "AP_rise_time",
            "AP_fall_time",
            "AP_begin_voltage",
            "AP_amplitude",
            "fast_AHP",
            "ADP_peak_amplitude",
            "Spikecount_stimint",
            "mean_frequency",
            "adaptation_index2",
            "ISI_CV",
            "time_to_first_spike",
            "time_to_second_spike",
            "min_voltage_between_spikes",
            "AP_peak_upstroke",
            "AP_peak_downstroke",
        ]
        res = efel.get_feature_values([trace], want)
        r = res[0] if res else {}
        pv = r.get("peak_voltage")
        out = {"n_spikes": len(pv) if pv is not None else 0}
        for k in want:
            vals = r.get(k)
            out[k] = float(np.mean(vals)) if (vals is not None and len(vals) > 0) else np.nan
        stim_dur_s = max(1e-6, (stim_end_ms - stim_start_ms) / 1000.0)
        sc_stim = r.get("Spikecount_stimint")
        if sc_stim is not None and len(sc_stim) > 0:
            out["stim_window_rate_hz"] = float(sc_stim[0]) / stim_dur_s
        else:
            out["stim_window_rate_hz"] = float(out["n_spikes"]) / stim_dur_s if out["n_spikes"] > 0 else np.nan
        return out

    @staticmethod
    def run_sweep_passive(v: np.ndarray, i: np.ndarray, t: np.ndarray) -> dict:  # noqa: C901
        import efel

        step_info = detect_sustained_step(i, t, polarity="negative", min_duration_s=0.2, threshold_pa=10.0)
        if step_info is None:
            return {}
        _, _, s_t, e_t, stim_amp = step_info

        efel.reset()
        set_double = getattr(efel, "set_double_setting", efel.setDoubleSetting)
        set_double("DerivativeThreshold", 20.0)
        if len(t) > 1:
            dt_ms = float((t[1] - t[0]) * 1000.0)
            if dt_ms > 0:
                # Cap resampling no finer than 0.02 ms (50 kHz) to avoid single-bit 200 kHz ADC
                # quantization spikes while preserving full 10 kHz hardware-filtered upstroke kinetics.
                set_double("interp_step", max(dt_ms, 0.02))

        trace = {
            "T": t * 1000.0,
            "V": v,
            "stim_start": [s_t * 1000.0],
            "stim_end": [e_t * 1000.0],
            "stimulus_current": [stim_amp],
        }

        want = [
            "voltage_base",
            "ohmic_input_resistance",
            "ohmic_input_resistance_vb_ssse",
            "time_constant",
            "decay_time_constant_after_stim",
            "sag_amplitude",
            "sag_ratio1",
            "sag_ratio2",
        ]
        res = efel.get_feature_values([trace], want)
        r = res[0] if res else {}

        out = {}
        for k in want:
            vals = r.get(k)
            out[k] = float(np.mean(vals)) if (vals is not None and len(vals) > 0) else np.nan
        return out


class IPFXRunner:
    @staticmethod
    def run_sweep_spikes(
        v: np.ndarray,
        t: np.ndarray,
        i: np.ndarray = None,
        s_t: float = None,
        e_t: float = None,
    ) -> dict:
        from ipfx.feature_extractor import SpikeFeatureExtractor

        start_s = float(s_t) if s_t is not None else float(t[0])
        end_s = float(e_t) if e_t is not None else float(t[-1])
        stim_arr = i if i is not None else np.zeros_like(v)

        ext = SpikeFeatureExtractor(start=start_s, end=end_s, filter=9.9)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            result = ext.process(t, v, stim_arr)
        if result is None or result.empty:
            return {"n_spikes": 0}

        def _col_mean(col):
            if col in result.columns:
                return float(result[col].mean())
            return np.nan

        slow_trough = _col_mean("slow_trough_v")
        thresh_mean = float(result["threshold_v"].mean())
        mahp = thresh_mean - slow_trough if not np.isnan(slow_trough) else np.nan
        stim_dur = max(1e-6, end_s - start_s)

        out = {
            "n_spikes": len(result),
            "peak_v": float(result["peak_v"].mean()),
            "width_ms": float(result["width"].mean()) * 1000.0,
            "upstroke": float(result["upstroke"].mean()),
            "downstroke": float(result["downstroke"].mean()),
            "threshold_v": thresh_mean,
            "amplitude": float((result["peak_v"] - result["threshold_v"]).mean()),
            "fast_ahp": float((result["threshold_v"] - result["fast_trough_v"]).mean()),
            "mahp": mahp,
            "adp_amp": float((result["adp_v"] - result["fast_trough_v"]).mean()),
            "avg_rate": float(len(result)) / stim_dur,
            "first_isi": (
                float((result["peak_t"].iloc[1] - result["peak_t"].iloc[0]) * 1000.0) if len(result) > 1 else np.nan
            ),
            "peak_t": float(result["peak_t"].iloc[0] - start_s) * 1000.0 if len(result) > 0 else np.nan,
            "upstroke_downstroke_ratio": (
                float(result["upstroke_downstroke_ratio"].mean()) if "upstroke_downstroke_ratio" in result else np.nan
            ),
            "trough_v": float(result["fast_trough_v"].mean()) if "fast_trough_v" in result else np.nan,
            "adaptation": np.nan,
        }

        try:
            from ipfx.feature_extractor import SpikeTrainFeatureExtractor

            train_ext = SpikeTrainFeatureExtractor(start=start_s, end=end_s)
            train_res = train_ext.process(t, v, stim_arr, result)
            if train_res:
                if "adapt" in train_res and train_res["adapt"] is not None:
                    out["adaptation"] = float(train_res["adapt"])
                if "avg_rate" in train_res and train_res["avg_rate"] is not None:
                    out["avg_rate"] = float(train_res["avg_rate"])
        except Exception:
            pass

        return out

    @staticmethod
    def run_sweep_passive(v: np.ndarray, i: np.ndarray, t: np.ndarray) -> dict:  # noqa: C901
        import ipfx.subthresh_features as subT

        step_info = detect_sustained_step(i, t, polarity="negative", min_duration_s=0.2, threshold_pa=10.0)
        if step_info is None:
            return {}
        _, _, start_t, end_t, stim_amp = step_info

        out = {}
        baseline_int = min(0.2, start_t * 0.8)

        try:
            out["v_baseline"] = float(subT.baseline_voltage(t, v, start_t, baseline_interval=baseline_int))
        except Exception:
            pass

        try:
            # IPFX subT.sag returns the dimensionless sag fraction (V_peak - V_ss) / (V_peak - V_base)
            sag_frac = float(subT.sag(t, v, i, start_t, end_t, baseline_interval=baseline_int))
            out["sag"] = sag_frac
            if not np.isnan(sag_frac):
                out["sag_pct"] = sag_frac * 100.0
                out["sag_ratio"] = 1.0 - sag_frac
        except Exception:
            out["sag"] = np.nan

        try:
            v_def, _ = subT.voltage_deflection(t, v, i, start_t, end_t)
            v_def_val = float(v_def) - out.get("v_baseline", 0.0)
            out["v_deflect"] = v_def_val
            if stim_amp != 0:
                out["peak_rin"] = abs(v_def_val / stim_amp) * 1000.0
        except Exception:
            pass

        try:
            out["input_resistance"] = float(
                subT.input_resistance([t], [i], [v], start_t, end_t, baseline_interval=baseline_int)
            )
        except Exception:
            out["input_resistance"] = np.nan

        try:
            tau = subT.time_constant(t, v, i, start_t, end_t, min_snr=0.0, baseline_interval=baseline_int)
        except TypeError:
            tau = subT.time_constant(t, v, i, start_t, end_t, min_snr=0.0)

        out["tau"] = float(tau) * 1000.0
        return out


# -- Builders -----------------------------------------------------------------


def build_table1(downloaded_cells: list) -> pd.DataFrame:
    log.info("Building Table 1 (Active Properties)...")
    rows = []

    from synaptipy.infrastructure.file_readers.neo_adapter import NeoAdapter

    adapter = NeoAdapter()

    for cell_id, structure, ephys_data, nwb_path in downloaded_cells:
        sweeps = get_valid_sweeps(ephys_data, cell_id)
        syn_rec = adapter.read_recording(nwb_path)

        for sn in sweeps:
            protocol = get_stimulus_name(ephys_data, sn).lower()
            if "long square" not in protocol:
                continue

            sweep = ephys_data.get_sweep(sn)
            v = sweep["response"] * 1e3
            i = sweep["stimulus"] * 1e12
            sr = sweep["sampling_rate"]
            t = np.arange(len(v)) / sr

            step_info = detect_sustained_step(i, t, polarity="positive", min_duration_s=0.2, threshold_pa=10.0)
            if step_info is None:
                continue
            _, _, s_t, e_t, stim_amp = step_info
            if stim_amp <= 120:
                continue

            syn_r = SynaptiPyRunner.run_spikes(syn_rec, f"Sweep_{sn}", s_t=s_t, e_t=e_t, stim_amp=stim_amp)
            if not syn_r or syn_r.get("spike_count", 0) == 0:
                continue

            efel_r = EFELRunner.run_sweep_spikes(v, t, s_t=s_t, e_t=e_t)
            ipfx_r = IPFXRunner.run_sweep_spikes(v, t, i=i, s_t=s_t, e_t=e_t)
            if efel_r.get("n_spikes", 0) == 0 or ipfx_r.get("n_spikes", 0) == 0:
                continue

            syn_first_isi = float(syn_r.get("first_isi_ms", np.nan))
            syn_sfa = float(syn_r.get("adaptation_index", np.nan))
            t1 = efel_r.get("time_to_first_spike", np.nan)
            t2 = efel_r.get("time_to_second_spike", np.nan)
            efel_first_isi = (t2 - t1) if (not np.isnan(t1) and not np.isnan(t2)) else np.nan

            syn_delay_ms = syn_r.get("first_spike_delay_ms", np.nan)
            if np.isnan(syn_delay_ms) and not np.isnan(syn_r.get("first_spike_latency_s", np.nan)):
                syn_delay_ms = float(syn_r["first_spike_latency_s"]) * 1000.0

            rows.append(
                {
                    "cell_id": cell_id,
                    "trial": sn,
                    "syn_peak_mV": float(syn_r.get("absolute_peak_mv_mean", np.nan)),
                    "efel_peak_mV": efel_r.get("peak_voltage", np.nan),
                    "ipfx_peak_mV": ipfx_r.get("peak_v", np.nan),
                    "syn_thr_mV": float(syn_r.get("ap_threshold_mean", np.nan)),
                    "efel_thr_mV": efel_r.get("AP_begin_voltage", np.nan),
                    "ipfx_thr_mV": ipfx_r.get("threshold_v", np.nan),
                    "syn_amp_mV": float(syn_r.get("amplitude_mean", np.nan)),
                    "efel_amp_mV": efel_r.get("AP_amplitude", np.nan),
                    "ipfx_amp_mV": ipfx_r.get("amplitude", np.nan),
                    "syn_hw_ms": float(syn_r.get("half_width_mean", np.nan)),
                    "efel_hw_ms": efel_r.get("AP_duration_half_width", np.nan),
                    "ipfx_hw_ms": ipfx_r.get("width_ms", np.nan),
                    "syn_rise_time_ms": float(syn_r.get("rise_time_10_90_mean", np.nan)),
                    "efel_rise_time_ms": efel_r.get("AP_rise_time", np.nan),
                    "ipfx_rise_time_ms": np.nan,
                    "syn_decay_time_ms": float(syn_r.get("decay_time_90_10_mean", np.nan)),
                    "efel_decay_time_ms": efel_r.get("AP_fall_time", np.nan),
                    "ipfx_decay_time_ms": np.nan,
                    "syn_maxdvdt": syn_r.get("max_dvdt_mean", np.nan),
                    "efel_maxdvdt": efel_r.get("AP_peak_upstroke", np.nan),
                    "ipfx_maxdvdt": ipfx_r.get("upstroke", np.nan),
                    "syn_mindvdt": syn_r.get("min_dvdt_mean", np.nan),
                    "efel_mindvdt": efel_r.get("AP_peak_downstroke", np.nan),
                    "ipfx_mindvdt": ipfx_r.get("downstroke", np.nan),
                    "syn_ap_delay": float(syn_delay_ms) if not np.isnan(syn_delay_ms) else np.nan,
                    "efel_ap_delay": efel_r.get("time_to_first_spike", np.nan),
                    "ipfx_ap_delay": ipfx_r.get("peak_t", np.nan),
                    "syn_upstroke_downstroke_ratio": syn_r.get("upstroke_downstroke_ratio_mean", np.nan),
                    "efel_upstroke_downstroke_ratio": (
                        abs(efel_r.get("AP_peak_upstroke", np.nan) / efel_r.get("AP_peak_downstroke", np.nan))
                        if not np.isnan(efel_r.get("AP_peak_downstroke", np.nan))
                        and efel_r.get("AP_peak_downstroke", np.nan) != 0
                        else np.nan
                    ),
                    "ipfx_upstroke_downstroke_ratio": ipfx_r.get("upstroke_downstroke_ratio", np.nan),
                    "syn_trough_v": syn_r.get("trough_v_mean", np.nan),
                    "efel_trough_v": efel_r.get("min_voltage_between_spikes", np.nan),
                    "ipfx_trough_v": ipfx_r.get("trough_v", np.nan),
                    "syn_phase_plane_area": syn_r.get("phase_plane_area_mean", np.nan),
                    "efel_phase_plane_area": np.nan,
                    "ipfx_phase_plane_area": np.nan,
                    "syn_fahp_mV": syn_r.get("fahp_depth_mean", np.nan),
                    "efel_fahp_mV": efel_r.get("fast_AHP", np.nan),
                    "ipfx_fahp_mV": ipfx_r.get("fast_ahp", np.nan),
                    "syn_mahp_mV": float(syn_r.get("mahp_depth_mean", np.nan)),
                    "efel_mahp_mV": np.nan,
                    "ipfx_mahp_mV": ipfx_r.get("mahp", np.nan),
                    "syn_ahp_dur_ms": float(syn_r.get("ahp_duration_half_mean", np.nan)),
                    "efel_ahp_dur_ms": np.nan,
                    "ipfx_ahp_dur_ms": np.nan,
                    "syn_adp_mV": float(syn_r.get("adp_amplitude_mean", np.nan)),
                    "efel_adp_mV": efel_r.get("ADP_peak_amplitude", np.nan),
                    "ipfx_adp_mV": ipfx_r.get("adp_amp", np.nan),
                    "syn_rate_hz": float(syn_r.get("window_frequency_hz", syn_r.get("mean_freq_hz", np.nan))),
                    "syn_inst_rate_hz": float(syn_r.get("mean_freq_hz", np.nan)),
                    "efel_rate_hz": efel_r.get("stim_window_rate_hz", np.nan),
                    "efel_mean_freq_last_spike_hz": efel_r.get("mean_frequency", np.nan),
                    "ipfx_rate_hz": ipfx_r.get("avg_rate", np.nan),
                    "syn_max_freq_hz": float(syn_r.get("max_freq_hz", np.nan)),
                    "efel_max_freq_hz": np.nan,
                    "ipfx_max_freq_hz": np.nan,
                    "syn_first_isi_ms": syn_first_isi,
                    "efel_first_isi_ms": efel_first_isi,
                    "ipfx_first_isi_ms": ipfx_r.get("first_isi", np.nan),
                    "syn_sfa": syn_sfa,
                    "efel_sfa": efel_r.get("adaptation_index2", np.nan),
                    "ipfx_sfa": ipfx_r.get("adaptation", np.nan),
                    "syn_cv_isi": float(syn_r.get("cv", np.nan)),
                    "efel_cv_isi": efel_r.get("ISI_CV", np.nan),
                    "ipfx_cv_isi": np.nan,
                    "syn_broadening": float(syn_r.get("spike_broadening_index", np.nan)),
                    "efel_broadening": np.nan,
                    "ipfx_broadening": np.nan,
                    "syn_rheobase_pa": float(syn_r.get("rheobase_pa", np.nan)),
                    "efel_rheobase_pa": np.nan,
                    "ipfx_rheobase_pa": np.nan,
                    "syn_fi_gain": float(syn_r.get("fi_slope", np.nan)),
                    "efel_fi_gain": np.nan,
                    "ipfx_fi_gain": np.nan,
                }
            )

    df = pd.DataFrame(rows)
    df.to_csv(OUT_DIR / "benchmark_comparison.csv", index=False)
    log.info(f"Table 1 built. {len(df)} sweeps extracted.")
    return df


def build_table2(downloaded_cells: list) -> pd.DataFrame:
    log.info("Building Table 2 (Passive Properties)...")
    rows = []

    from synaptipy.infrastructure.file_readers.neo_adapter import NeoAdapter

    adapter = NeoAdapter()

    for cell_id, structure, ephys_data, nwb_path in downloaded_cells:
        sweeps = get_valid_sweeps(ephys_data, cell_id)
        syn_rec = adapter.read_recording(nwb_path)

        for sn in sweeps:
            protocol = get_stimulus_name(ephys_data, sn).lower()
            if "long square" not in protocol:
                continue

            sweep = ephys_data.get_sweep(sn)
            v = sweep["response"] * 1e3
            i = sweep["stimulus"] * 1e12
            sr = sweep["sampling_rate"]
            t = np.arange(len(v)) / sr

            step_info = detect_sustained_step(i, t, polarity="negative", min_duration_s=0.2, threshold_pa=10.0)
            if step_info is None or step_info[4] >= -15.0:
                continue

            syn_r = SynaptiPyRunner.run_passive(syn_rec, f"Sweep_{sn}", i, t)
            efel_r = EFELRunner.run_sweep_passive(v, i, t)
            ipfx_r = IPFXRunner.run_sweep_passive(v, i, t)

            efel_rin = efel_r.get("ohmic_input_resistance", np.nan)
            efel_rin_ssse = efel_r.get("ohmic_input_resistance_vb_ssse", np.nan)
            efel_sag_r1 = efel_r.get("sag_ratio1", np.nan)
            efel_sag_r2 = efel_r.get("sag_ratio2", np.nan)
            rows.append(
                {
                    "cell_id": cell_id,
                    "trial": sn,
                    "syn_rmp_mV": float(syn_r.get("rmp_mv", np.nan)),
                    "efel_rmp_mV": efel_r.get("voltage_base", np.nan),
                    "ipfx_rmp_mV": ipfx_r.get("v_baseline", np.nan),
                    # Steady-state Rin: terminal 20% of full step (rin_steady_state_mohm) vs eFEL vb_ssse;
                    # IPFX subthresh_features has no steady-state Rin function (subT.input_resistance uses min peak).
                    "syn_rin_mohm": syn_r.get("rin_steady_state_mohm", syn_r.get("rin_mohm", np.nan)),
                    "efel_rin_mohm": efel_rin_ssse * 1000.0 if not np.isnan(efel_rin_ssse) else np.nan,
                    "efel_ohmic_rin_mohm": efel_rin * 1000.0 if not np.isnan(efel_rin) else np.nan,
                    "ipfx_rin_mohm": np.nan,
                    # Peak Rin: IPFX voltage_deflection('min') / input_resistance; eFEL has no peak sag-trough Rin.
                    "syn_rin_peak_mohm": syn_r.get("rin_peak_mohm", np.nan),
                    "efel_rin_peak_mohm": np.nan,
                    "ipfx_rin_peak_mohm": ipfx_r.get("peak_rin", np.nan),
                    "syn_tau_ms": syn_r.get("tau_ms", np.nan),
                    "efel_tau_ms": efel_r.get("time_constant", np.nan),
                    "ipfx_tau_ms": ipfx_r.get("tau", np.nan),
                    "syn_tau_decay_ms": syn_r.get("tau_decay_after_stimulus_ms", np.nan),
                    "efel_tau_decay_ms": efel_r.get("decay_time_constant_after_stim", np.nan),
                    "ipfx_tau_decay_ms": np.nan,
                    # eFEL sag_ratio2 = (V_ss - V_base) / (V_peak - V_base) matches SynaptiPy sag_ratio
                    "syn_sag_ratio": syn_r.get("sag_ratio", np.nan),
                    "efel_sag_ratio": efel_sag_r2,
                    "ipfx_sag_ratio": ipfx_r.get("sag_ratio", np.nan),
                    # eFEL sag_ratio1 = (V_ss - V_peak) / (V_base - V_peak) matches SynaptiPy sag_percentage / 100
                    "syn_sag_pct": syn_r.get("sag_percentage", np.nan),
                    "efel_sag_pct": efel_sag_r1 * 100.0 if not np.isnan(efel_sag_r1) else np.nan,
                    "ipfx_sag_pct": ipfx_r.get("sag_pct", np.nan),
                    "syn_rebound_mv": syn_r.get("rebound_depolarization_amplitude_mv", np.nan),
                    "efel_rebound_mv": np.nan,
                    "ipfx_rebound_mv": np.nan,
                }
            )

    df = pd.DataFrame(rows)
    df.to_csv(OUT_DIR / "passive_properties.csv", index=False)
    log.info(f"Table 2 built. {len(df)} sweeps extracted.")
    return df


# -- Render Markdown & Hierarchical Repeated-Measures Statistics --------------


def _repeated_measures_loa_sd(sub: pd.DataFrame, diff: np.ndarray) -> float:
    """One-way random-effects variance-component SD across and within cells (Bland and Altman, 2007)."""
    n_sweeps = len(diff)
    if "cell_id" not in sub.columns or n_sweeps < 3:
        return float(np.std(diff, ddof=1)) if n_sweeps >= 2 else np.nan
    work = sub.assign(_diff=diff)
    counts = work.groupby("cell_id")["_diff"].count().to_numpy(dtype=float)
    means = work.groupby("cell_id")["_diff"].mean().to_numpy(dtype=float)
    k = len(counts)
    if k < 2 or n_sweeps <= k:
        return float(np.std(diff, ddof=1))
    grand_mean = float(np.mean(diff))
    ss_w = float(sum(((g["_diff"].to_numpy() - g["_diff"].mean()) ** 2).sum() for _, g in work.groupby("cell_id")))
    ms_w = ss_w / (n_sweeps - k)
    ss_b = float(np.sum(counts * (means - grand_mean) ** 2))
    ms_b = ss_b / (k - 1)
    m0 = (n_sweeps**2 - float(np.sum(counts**2))) / ((k - 1) * n_sweeps)
    sigma2_total = ms_w + max(0.0, (ms_b - ms_w) / m0)
    return float(np.sqrt(sigma2_total))


def _cell_level_inference(sub: pd.DataFrame, ref_col: str, syn_col: str) -> tuple:
    """Compute per-cell mean (r_cell, p_cell, bias_ci_low, bias_ci_high) across N independent cells."""
    if "cell_id" not in sub.columns:
        return np.nan, np.nan, np.nan, np.nan
    cell_df = sub.groupby("cell_id")[[ref_col, syn_col]].mean(numeric_only=True).dropna()
    n_cells = len(cell_df)
    cell_diff = cell_df[syn_col] - cell_df[ref_col]
    if n_cells >= 2:
        se_cell = float(cell_diff.std(ddof=1) / np.sqrt(n_cells))
        t_crit = float(student_t.ppf(0.975, df=n_cells - 1))
        ci_low = float(cell_diff.mean()) - t_crit * se_cell
        ci_high = float(cell_diff.mean()) + t_crit * se_cell
    else:
        ci_low, ci_high = np.nan, np.nan

    if n_cells < 3:
        return np.nan, np.nan, ci_low, ci_high
    xv = cell_df[ref_col].to_numpy(dtype=float)
    yv = cell_df[syn_col].to_numpy(dtype=float)
    if np.allclose(xv, yv, rtol=1e-12, atol=1e-12):
        return 1.0, 0.0, ci_low, ci_high
    if np.std(xv) < 1e-12 or np.std(yv) < 1e-12:
        return np.nan, np.nan, ci_low, ci_high
    r_cell, p_cell = pearsonr(xv, yv)
    return float(r_cell), float(p_cell), ci_low, ci_high


def hierarchical_corr_summary(cmp_df: pd.DataFrame, ref_col: str, syn_col: str) -> dict:
    """Summarize paired sweep and cell-clustered agreement statistics for (ref_col, syn_col)."""
    if not ref_col or ref_col not in cmp_df.columns or syn_col not in cmp_df.columns:
        return {"n": 0, "n_cells": 0, "r": np.nan, "p": np.nan, "r_cell": np.nan, "p_cell": np.nan}
    cols = ["cell_id", ref_col, syn_col] if "cell_id" in cmp_df.columns else [ref_col, syn_col]
    sub = cmp_df[cols].dropna().copy()
    n_sweeps = len(sub)
    n_cells = int(sub["cell_id"].nunique()) if "cell_id" in sub.columns and n_sweeps > 0 else 0
    if n_sweeps < 3:
        return {"n": n_sweeps, "n_cells": n_cells, "r": np.nan, "p": np.nan, "r_cell": np.nan, "p_cell": np.nan}

    base = corr_summary(sub[ref_col].to_numpy(dtype=float), sub[syn_col].to_numpy(dtype=float))
    diff = sub[syn_col].to_numpy(dtype=float) - sub[ref_col].to_numpy(dtype=float)
    sd_rm = _repeated_measures_loa_sd(sub, diff)
    mean_diff = float(np.mean(diff))
    r_cell, p_cell, ci_low, ci_high = _cell_level_inference(sub, ref_col, syn_col)

    base.update(
        {
            "n_cells": n_cells,
            "r_cell": round(r_cell, 4) if not np.isnan(r_cell) else np.nan,
            "p_cell": p_cell,
            "bias_ci_lower": round(ci_low, 3) if not np.isnan(ci_low) else np.nan,
            "bias_ci_upper": round(ci_high, 3) if not np.isnan(ci_high) else np.nan,
            "rm_loa_lower": round(mean_diff - 1.96 * sd_rm, 3) if not np.isnan(sd_rm) else np.nan,
            "rm_loa_upper": round(mean_diff + 1.96 * sd_rm, 3) if not np.isnan(sd_rm) else np.nan,
        }
    )
    return base


def _format_stat_entry(vs: dict, unit: str = "") -> tuple:
    """Build (data_structure_desc, stat_value_str) for the eNeuro Statistical Table."""
    sw_w = vs.get("shapiro_w", np.nan)
    sw_p = vs.get("shapiro_p", np.nan)
    n = vs.get("n", 0)
    n_cells = vs.get("n_cells", 0)
    if not np.isnan(sw_p) and n >= 8:
        norm_label = "Normal paired differences" if sw_p > 0.05 else "Non-normal paired differences"
        sw_str = f"Shapiro-Wilk *W* = {sw_w:.4f} ({fmt_p_rel('*p*', sw_p)})"
    elif n >= 8:
        norm_label = "Zero-variance paired differences"
        sw_str = "Shapiro-Wilk N/A (exact identity)"
    else:
        norm_label = f"Small sample (*N* = {n_cells}, *n* = {n})"
        sw_str = "Shapiro-Wilk N/A"

    r_cell = vs.get("r_cell", np.nan)
    p_cell = vs.get("p_cell", np.nan)
    parts = []
    if not np.isnan(r_cell):
        parts.append(f"cell-mean *r* = {r_cell:.4f} ({fmt_p_rel('*p*_cell', p_cell)}, *N* = {n_cells} cells)")
    else:
        parts.append(f"cell-mean *r* = N/A (*N* = {n_cells} cell)")
    parts.append(f"sweep *r* = {vs['r']:.4f} (*n* = {n} sweeps)")
    if not np.isnan(vs.get("rho", np.nan)):
        parts.append(f"Spearman *rho* = {vs['rho']:.4f}")
    ci_l, ci_u = vs.get("bias_ci_lower", np.nan), vs.get("bias_ci_upper", np.nan)
    if not np.isnan(ci_l) and not np.isnan(ci_u):
        u_sfx = f" {unit}" if unit else ""
        parts.append(f"cell-cluster bias 95% CI [{_fmt_signed(ci_l, 2)}, {_fmt_signed(ci_u, 2)}]{u_sfx}")
    parts.append(sw_str)
    return norm_label, "; ".join(parts)


def _next_stat_letter(stat_letter_idx: list) -> str:
    idx = stat_letter_idx[0]
    stat_letter_idx[0] += 1
    if idx < 26:
        return chr(ord("a") + idx)
    return chr(ord("a") + (idx // 26) - 1) + chr(ord("a") + (idx % 26))


def _record_stat_cell(
    vs: dict, unit: str, stat_table_rows: list, stat_letter_idx: list, show_counts: bool = True
) -> str:
    if np.isnan(vs.get("r", np.nan)):
        return "N/A"
    letter = _next_stat_letter(stat_letter_idx)
    n = vs.get("n", 0)
    n_cells = vs.get("n_cells", 0)
    r_cell = vs.get("r_cell", np.nan)
    p_cell = vs.get("p_cell", np.nan)
    if not np.isnan(r_cell):
        cell_part = f"*r*_cell = {r_cell:.4f}, {fmt_p_rel('*p*_cell', p_cell)}"
    else:
        cell_part = "*r*_cell = N/A, *p*_cell = N/A"
    cnt_part = f"; *N* = {n_cells}, *n* = {n}" if show_counts else ""
    cell_text = f"{vs['r']:.4f} ({cell_part}{cnt_part})<sup>{letter}</sup>"

    data_desc, stat_val = _format_stat_entry(vs, unit=unit)
    test_name = (
        f"Cell-clustered Pearson (*N* = {n_cells}) + sweep Pearson/Spearman (*n* = {n})"
        if "Non-normal" in data_desc
        else f"Cell-clustered Pearson (*N* = {n_cells}) + sweep Pearson (*n* = {n})"
    )
    stat_table_rows.append({"letter": letter, "data_structure": data_desc, "test": test_name, "power": stat_val})
    return cell_text


def _fmt_bias_cell(vs: dict, unit: str) -> str:
    if np.isnan(vs.get("bias", np.nan)):
        return "N/A"
    u_sfx = f" {unit}" if unit else ""
    return f"{_fmt_signed(vs['bias'], 3)}{u_sfx}"


def _fmt_rm_loa_cell(vs: dict, unit: str) -> str:
    if np.isnan(vs.get("rm_loa_upper", np.nan)):
        return "N/A"
    u_sfx = f" {unit}" if unit else ""
    return f"[{_fmt_signed(vs['rm_loa_lower'], 2)}, {_fmt_signed(vs['rm_loa_upper'], 2)}]{u_sfx}"


def make_table1_md(cmp_df: pd.DataFrame, stat_table_rows: list, stat_letter_idx: list) -> str:
    metrics = [
        ("AP peak voltage (mV)", "syn_peak_mV", "efel_peak_mV", "ipfx_peak_mV", "mV"),
        ("AP threshold (mV)", "syn_thr_mV", "efel_thr_mV", "ipfx_thr_mV", "mV"),
        ("AP amplitude (mV)", "syn_amp_mV", "efel_amp_mV", "ipfx_amp_mV", "mV"),
        ("AP half-width (ms)", "syn_hw_ms", "efel_hw_ms", "ipfx_hw_ms", "ms"),
        ("Max dV/dt (V/s)", "syn_maxdvdt", "efel_maxdvdt", "ipfx_maxdvdt", "V/s"),
        ("Min dV/dt (V/s)", "syn_mindvdt", "efel_mindvdt", "ipfx_mindvdt", "V/s"),
        ("First-spike delay (ms)", "syn_ap_delay", "efel_ap_delay", "ipfx_ap_delay", "ms"),
        (
            "Upstroke/downstroke ratio",
            "syn_upstroke_downstroke_ratio",
            "efel_upstroke_downstroke_ratio",
            "ipfx_upstroke_downstroke_ratio",
            "",
        ),
        ("Fast AHP depth (mV)", "syn_fahp_mV", "efel_fahp_mV", "ipfx_fahp_mV", "mV"),
        ("ADP amplitude (mV)", "syn_adp_mV", "efel_adp_mV", "ipfx_adp_mV", "mV"),
        ("Mean firing frequency (Hz)", "syn_rate_hz", "efel_rate_hz", "ipfx_rate_hz", "Hz"),
        ("Spike-frequency adaptation", "syn_sfa", "efel_sfa", "ipfx_sfa", ""),
    ]
    md = (
        "**Table 1: Comparison of action potential and spike-train measurements across SynaptiPy, IPFX and eFEL.**\n\n"
        "| Metric | SynaptiPy vs IPFX (*r*_sweep; *r*_cell, *p*_cell; *N*, *n*) | Mean bias vs IPFX | RM-LoA vs IPFX | "
        "SynaptiPy vs eFEL (*r*_sweep; *r*_cell, *p*_cell; *N*, *n*) | Mean bias vs eFEL | RM-LoA vs eFEL |\n"
        "|--------|-------------------------------|-------------------|-------------|"
        "-------------------------------|-------------------|-------------|\n"
    )

    for label, s_col, e_col, i_col, unit in metrics:
        if s_col not in cmp_df.columns:
            continue
        vs_i = hierarchical_corr_summary(cmp_df, i_col, s_col)
        vs_e = hierarchical_corr_summary(cmp_df, e_col, s_col)
        fmt_ipfx = _record_stat_cell(vs_i, unit, stat_table_rows, stat_letter_idx, show_counts=True)
        fmt_efel = _record_stat_cell(vs_e, unit, stat_table_rows, stat_letter_idx, show_counts=True)
        md += (
            f"| {label} | {fmt_ipfx} | {_fmt_bias_cell(vs_i, unit)} | {_fmt_rm_loa_cell(vs_i, unit)} | "
            f"{fmt_efel} | {_fmt_bias_cell(vs_e, unit)} | {_fmt_rm_loa_cell(vs_e, unit)} |\n"
        )

    n_sweeps = len(cmp_df)
    n_cells = int(cmp_df["cell_id"].nunique()) if "cell_id" in cmp_df.columns and not cmp_df.empty else 0
    md += (
        f"\n*Pooled sweep Pearson r and cell-averaged Pearson r_cell with two-sided p_cell (df = N - 2) "
        f"across up to n = {n_sweeps} depolarising sweeps nested within N = {n_cells} cells (Materials and Methods; "
        f"95% bias confidence intervals and Spearman rho in the Statistical Table). Bias: mean signed difference "
        f"(SynaptiPy minus reference). RM-LoA: repeated-measures 95% Bland-Altman limits of agreement "
        f"(Bland and Altman, 2007). Superscripts refer to the Statistical Table. N/A indicates N < 3 cells "
        f"or no equivalent output.*"
    )
    return md


def make_table2_md(cmp_df: pd.DataFrame, stat_table_rows: list, stat_letter_idx: list) -> str:
    metrics = [
        ("Pre-step baseline potential (mV)", "syn_rmp_mV", "efel_rmp_mV", "ipfx_rmp_mV", "mV"),
        ("Steady-state input resistance (MΩ)", "syn_rin_mohm", "efel_rin_mohm", "ipfx_rin_mohm", "MΩ"),
        ("Peak input resistance (MΩ)", "syn_rin_peak_mohm", "efel_rin_peak_mohm", "ipfx_rin_peak_mohm", "MΩ"),
        ("Membrane time constant (ms)", "syn_tau_ms", "efel_tau_ms", "ipfx_tau_ms", "ms"),
        ("Sag percentage (%)", "syn_sag_pct", "efel_sag_pct", "ipfx_sag_pct", "%"),
    ]
    md = (
        "**Table 2: Comparison of subthreshold passive measurements on hyperpolarising steps "
        "across SynaptiPy, IPFX and eFEL.**\n\n"
        "| Metric | Valid (*N*, *n*) | "
        "SynaptiPy vs IPFX (*r*_sweep; *r*_cell, *p*_cell) | Mean bias vs IPFX | RM-LoA vs IPFX | "
        "SynaptiPy vs eFEL (*r*_sweep; *r*_cell, *p*_cell) | Mean bias vs eFEL | RM-LoA vs eFEL |\n"
        "|--------|-------------------------|-------------------------------|-------------------"
        "|-------------|-------------------------------|-------------------|-------------|\n"
    )

    for label, s_col, e_col, i_col, unit in metrics:
        if s_col not in cmp_df.columns:
            continue
        vs_i = hierarchical_corr_summary(cmp_df, i_col, s_col)
        vs_e = hierarchical_corr_summary(cmp_df, e_col, s_col)
        ref_vs = vs_i if vs_i.get("n", 0) > 0 else vs_e
        n_str = f"*N* = {ref_vs.get('n_cells', 0)}, *n* = {ref_vs.get('n', 0)}"
        fmt_ipfx = _record_stat_cell(vs_i, unit, stat_table_rows, stat_letter_idx, show_counts=False)
        fmt_efel = _record_stat_cell(vs_e, unit, stat_table_rows, stat_letter_idx, show_counts=False)
        md += (
            f"| {label} | {n_str} | "
            f"{fmt_ipfx} | {_fmt_bias_cell(vs_i, unit)} | {_fmt_rm_loa_cell(vs_i, unit)} | "
            f"{fmt_efel} | {_fmt_bias_cell(vs_e, unit)} | {_fmt_rm_loa_cell(vs_e, unit)} |\n"
        )

    n_sweeps = len(cmp_df)
    n_cells = int(cmp_df["cell_id"].nunique()) if "cell_id" in cmp_df.columns and not cmp_df.empty else 0
    md += (
        f"\n*Statistics and abbreviations as in Table 1 across n = {n_sweeps} hyperpolarising sweeps nested "
        f"within N = {n_cells} cells. Peak input resistance compares maximum hyperpolarising "
        f"deflection against IPFX (not reported by eFEL, N/A). Steady-state input resistance compares "
        f"terminal-20% step deflection against eFEL (not reported by IPFX, N/A). "
        f"Superscripts refer to the Statistical Table.*"
    )
    return md


def make_stat_table_md(stat_table_rows: list) -> str:
    md = "\n\n**Statistical Table**\n\n"
    md += "| Ref | Data structure | Type of test | Statistical value |\n"
    md += "|---|---|---|---|\n"
    for row in stat_table_rows:
        md += f"| {row['letter']} | {row['data_structure']} | {row['test']} | {row['power']} |\n"
    return md


def make_table3_md() -> str:
    """Generate clean Option 2 Markdown for Table 3 (versioned capability comparison)."""
    import synaptipy
    from synaptipy.infrastructure.file_readers.format_support import _VALIDATED

    ver = synaptipy.__version__
    n_exts = len(_VALIDATED)
    rows = [
        (
            f"**SynaptiPy (`v{ver}`)* **".replace("* **", "**\\*"),
            "Open-source (`AGPL-3.0`), Python 3.11–3.13 / PySide6",
            (
                "Protocol-aware all-sweep overlay, opt-in phase-locked waveform mean, single-sweep stepping, "
                "range/interleaved subset filter, trial exclusion and cross-file trace averaging "
                "(current- & voltage-clamp, extracellular and 1-D optical)"
            ),
            (
                "Unified Qt-free execution kernel across GUI, CLI, headless Python/35-tool MCP and parallel "
                "file/sweep `BatchAnalysisEngine` from saved parameter presets"
            ),
            (
                f"Validated across {n_exts} extensions (`.abf`, HEKA `.dat`/`.pul` series-split, `.wcp`, `.edr`, "
                "`.axgx`/`.axgd`, `.smr`, `.rhd`/`.rhs`, `.vhdr`, `.mat`, user-enabled `.pkl`/`.pickle`, "
                "NWB v1 protocol-split, NWB v2 `icephys`/`ophys` and `.csv`/`.tsv`/`.asc`/`.txt`), "
                "plus remaining Neo formats; "
                "exports 5 tabular layouts (CSV, tidy CSV, XLSX, Prism, JSON), waveform traces (CSV, TSV, MAT, NPZ), "
                "plots (TIFF, SVG, PDF) and DANDI-validated NWB 2.x"
            ),
            (
                "Single user-enabled `@AnalysisRegistry` function drives GUI controls, trace overlays "
                "and headless batch/MCP (includes `miniML` and `SpikeInterface` plugins); "
                "optional local plain-language plugin drafting "
                "with offline synthetic-trace test and in-app code review"
            ),
            "Windows, macOS (`arm64`/`x86_64`), Linux (`pip` and standalone installers bundling GUI, CLI and MCP)",
        ),
        (
            "**Clampfit (`pCLAMP 11.2`)**",
            "Proprietary commercial, native Windows desktop",
            "Multi-sweep overlay, sweep stepping and manual trace selection (current- & voltage-clamp)",
            "In-GUI recorded macros and sequential folder batch mode; no headless Python/CLI runner",
            "Native Axon `.abf` and `.atf` only (other formats require conversion); no NWB 2.x export",
            "Built-in formula/macro expressions; no Python plugin API",
            "Windows",
        ),
        (
            "**Stimfit (`v0.17.1`)**",
            "Open-source (`GPL-2.0`), C++ / wxWidgets / embedded Python",
            "Multi-sweep overlay, sweep stepping and trace selection (current- & voltage-clamp)",
            "Scriptable via embedded Python shell and `stfio` module",
            "Reads `.abf`, `.axgd`/`.axgx`, `.dat`, `.wcp` (via Biosig), `.cfs`, `.ibw` and `.hdf5`; no NWB 2.x export",
            "Custom Python functions via `stfio` shell; no auto-generated GUI parameter tab",
            "Linux, Windows; macOS via source build",
        ),
        (
            "**NeuroMatic (`v3.0c`, Igor Pro 8/9)**",
            "Open-source scripts (`GPL-3.0`), requires commercial Igor Pro",
            "Multi-sweep overlay, sweep stepping and group/set curation in Igor Pro panels (current- & voltage-clamp)",
            "In-GUI and scripted multi-file batch routines inside Igor Pro",
            "Reads `.abf`, `.axgd`/`.axgx`, `.dat` (via XOP), `.ibw`, `.hdf5` and `.mat`; no native NWB 2.x export",
            "Igor Pro user functions and custom panel code",
            "Windows, macOS (via Igor Pro)",
        ),
        (
            "**EasyElectrophysiology (`v2.6+`)**",
            "Commercial desktop GUI; earlier Python analysis core `GPL-2.0`",
            "Multi-sweep overlay, sweep stepping and trace selection (current- & voltage-clamp)",
            "Sequential in-GUI Batch Mode; no standalone headless CLI engine",
            "Reads `.abf`, `.axgd`/`.axgx`, `.dat`, `.wcp`, `.ibw`, `.smr` and `.csv` via Neo; no NWB 2.x export",
            "No end-user GUI plugin registry in desktop app (open-source core editable in Python)",
            "Windows, macOS installers; Python core cross-platform",
        ),
        (
            "**PatchView (`v0.3.7`)**\\*",
            "Open-source (`BSD-3`), Python 3.10 / PyQt5",
            (
                "Multi-sweep block overlay and tree-based sweep selection "
                "(no Prev/Next buttons or exclusion flag; current- & voltage-clamp)"
            ),
            "Interactive session workflow; no standalone headless multi-file CLI engine",
            (
                "Reads `.abf` and HEKA `.dat` (`.wcp` unsupported; generic NWB requires PatchView-specific metadata); "
                "NWB export from HEKA `.dat` only"
            ),
            "No declarative end-user plugin registry",
            "Windows, macOS, Linux (Python 3.10)",
        ),
        (
            "**SanPy (`v0.2.3.post13`)**\\*",
            "Open-source (`GPL-3.0`), Python `>= 3.8` / PyQt5",
            (
                "Single-sweep stepping, all-sweep dropdown and spike markers "
                "(current-clamp focus; no GUI sweep-subset filter)"
            ),
            "In-GUI folder table and headless Python scripting",
            (
                "Reads `.abf`, `.atf` and `.sanpy` natively (`.wcp` and `.nwb` require a custom Python loader); "
                "no NWB 2.x export"
            ),
            "Separate classes for headless per-spike stats and custom PyQt5 GUI widgets",
            "Windows, macOS, Linux",
        ),
        (
            "**Biophysical Essentials (`v1.0`)**",
            "Open-source (`MIT`), Python / Qt with internal database",
            "Multi-sweep inspection and protocol-structured trace review (current- & voltage-clamp)",
            "Database-backed multi-file batch analysis module",
            (
                "Reads HEKA, Axon `.abf` and Sutter formats; structured database/table export "
                "(no NWB 2.x export documented)"
            ),
            "Source-level Python module extension",
            "Windows, macOS, Linux",
        ),
        (
            "**Auto ANT (`v0.2.0`)**",
            "Open-source, Python GUI wrapping eFEL and IPFX",
            "Configuration and trace/feature preview GUI for current-clamp steps (current-clamp focus)",
            "Automated folder-level batch extraction across same-protocol `.abf` files",
            "Reads Axon `.abf` current-clamp recordings (no NWB 2.x export documented)",
            "Fixed eFEL/IPFX feature GUI; custom metrics require Python source edits",
            "Windows, macOS standalone apps; Python source cross-platform",
        ),
        (
            "**Spyke Viewer (`v0.4.2`)**",
            "Open-source (`BSD`), legacy Python 2.7 / PyQt4",
            "Dockable Neo object, channel and trial browser (extracellular focus)",
            "In-GUI multi-selection runs and headless CLI runner",
            "Multi-format loading via Neo `0.3` loaders; no NWB 2.x support (predates NWB 2.x)",
            "Single plugin class auto-generates parameter dialog and runs via CLI; separate Matplotlib plots",
            "Cross-platform legacy Python 2.7 / PyQt4 (unmaintained)",
        ),
    ]
    md = (
        "**Table 3: Versioned capability comparison across SynaptiPy and existing "
        "electrophysiology analysis packages.**\n\n"
        "| Package (Version) | Licence & Runtime | Sweep GUI & Trial Curation | Batch Processing | "
        "Multi-Format Loading & NWB 2.x Export | Custom Analysis Extension | Operating Systems |\n"
        "| :--- | :--- | :--- | :--- | :--- | :--- | :--- |\n"
    )
    for r in rows:
        md += "| " + " | ".join(r) + " |\n"
    md += (
        "\n***Batch Processing** distinguishes in-GUI multi-file runs from headless CLI, Python or MCP execution "
        "using GUI-saved settings. **Multi-Format Loading & NWB 2.x Export** denotes direct reading of at least "
        "two vendor formats or archival standards without external conversion; all listed packages export tabular "
        "or text summaries, and the column additionally notes standardised NWB 2.x export. "
        "\\*Evaluated firsthand on shared test recordings; remaining entries compiled from versioned manuals "
        f"and source repositories (additional file readers exposed upstream through Neo beyond SynaptiPy's "
        f"{n_exts} end-to-end validated extensions lack local validation fixtures).*"
    )
    return md


def main(argv=None):  # noqa: C901
    global CACHE_DIR, OUT_DIR, PLOTS_DIR, ctc

    parser = argparse.ArgumentParser(description="Generate SynaptiPy paper benchmark tables.")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST, help="Dataset manifest JSON.")
    parser.add_argument("--force", action="store_true", help="Regenerate CSV tables even if cached outputs exist.")
    parser.add_argument("--skip-plots", action="store_true", help="Skip raw per-cell verification plots.")
    parser.add_argument(
        "--no-paper-update", action="store_true", help="Do not rewrite the TABLES block in paper/paper.md."
    )
    parser.add_argument(
        "--check-only", action="store_true", help="Validate manifest and paths without downloading data."
    )
    parser.add_argument("--cache-dir", type=Path, default=CACHE_DIR, help="Allen NWB cache directory.")
    parser.add_argument("--output-dir", type=Path, default=OUT_DIR, help="Directory for generated CSV/JSON outputs.")
    parser.add_argument("--plots-dir", type=Path, default=PLOTS_DIR, help="Directory for raw verification plots.")
    args = parser.parse_args(argv)

    CACHE_DIR = args.cache_dir
    OUT_DIR = args.output_dir
    PLOTS_DIR = args.plots_dir

    manifest = load_data_manifest(args.manifest)
    manifest_cells = manifest["cells"]
    manifest_cell_targets = [(int(cell["cell_id"]), cell.get("structure", "unknown")) for cell in manifest_cells]

    print("=" * 60)
    print("SynaptiPy — generate_paper_tables.py (Unified Benchmark)")
    print(f"Targeting {len(manifest_cell_targets)} Allen Institute cells")
    print(f"Manifest: {args.manifest}")
    print("=" * 60)

    if args.check_only:
        missing_dirs = [p for p in [CACHE_DIR.parent, OUT_DIR.parent, PLOTS_DIR.parent] if not p.exists()]
        if missing_dirs:
            for path in missing_dirs:
                log.warning("Parent directory does not exist yet: %s", path)
        log.info("Manifest check passed for %d cells.", len(manifest_cell_targets))
        return 0

    t1_csv = OUT_DIR / "benchmark_comparison.csv"
    t2_csv = OUT_DIR / "passive_properties.csv"
    use_cached_only = (not args.force) and t1_csv.exists() and t2_csv.exists() and args.skip_plots

    downloaded_cells = []
    if not use_cached_only:
        from allensdk.core.cell_types_cache import CellTypesCache

        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        PLOTS_DIR.mkdir(parents=True, exist_ok=True)
        ctc = CellTypesCache(manifest_file=str(CACHE_DIR / "manifest.json"))

        log.info("Targeting %d manifest-listed high-quality cells...", len(manifest_cell_targets))

        for cell_id, structure in manifest_cell_targets:
            nwb_path = CACHE_DIR / f"cell_{cell_id}.nwb"

            try:
                if not nwb_path.exists():
                    log.info(
                        f"[Download {len(downloaded_cells) + 1}/{len(manifest_cell_targets)}] "
                        f"Fetching Cell {cell_id} ..."
                    )
                ephys_data = ctc.get_ephys_data(cell_id, file_name=str(nwb_path))
                downloaded_cells.append((cell_id, structure, ephys_data, nwb_path))
            except Exception as exc:
                log.warning(f"  Failed to download Cell {cell_id}: {exc}")

    log.info("Phase 2: Analysis")

    stat_table_rows = []
    stat_letter_idx = [0]

    if args.force or not t1_csv.exists():
        t1_df = build_table1(downloaded_cells)
    else:
        t1_df = pd.read_csv(t1_csv)
    t1_md = make_table1_md(t1_df, stat_table_rows, stat_letter_idx)

    if args.force or not t2_csv.exists():
        t2_df = build_table2(downloaded_cells)
    else:
        t2_df = pd.read_csv(t2_csv)
    t2_md = make_table2_md(t2_df, stat_table_rows, stat_letter_idx)

    stat_md = make_stat_table_md(stat_table_rows)
    t3_md = make_table3_md()

    if not args.skip_plots:
        plot_cell_summaries(downloaded_cells)

    if not use_cached_only:
        write_run_provenance(manifest, args, downloaded_cells)

    tables_snapshot_path = REPO_ROOT / "paper" / "new_tables.md"
    tables_snapshot_path.write_text(t1_md + "\n\n" + t2_md + "\n" + stat_md + "\n\n" + t3_md + "\n", encoding="utf-8")
    log.info("Wrote synchronized tables + Statistical Table + Table 3 snapshot to %s", tables_snapshot_path)

    if args.no_paper_update:
        log.info("Skipping paper.md table-block update (--no-paper-update).")
        return 0

    log.info("Phase 3: Updating Paper")
    paper_path = REPO_ROOT / "paper" / "paper.md"
    text = paper_path.read_text(encoding="utf-8")

    T1_START = "<!-- TABLES_START -->"
    T1_END = "<!-- TABLES_END -->"
    ST_START = "<!-- STAT_TABLE_START -->"
    ST_END = "<!-- STAT_TABLE_END -->"
    T3_START = "<!-- TABLE3_START -->"
    T3_END = "<!-- TABLE3_END -->"
    idx1s = text.find(T1_START)
    idx1e = text.find(T1_END)
    if idx1s == -1 or idx1e == -1:
        log.error("Could not find <!-- TABLES_START --> or <!-- TABLES_END --> markers in paper.md")
        return

    if ST_START in text and ST_END in text:
        text = text[: idx1s + len(T1_START)] + "\n\n" + t1_md + "\n\n" + t2_md + "\n\n" + text[idx1e:]
        idxs = text.find(ST_START)
        idxe = text.find(ST_END)
        new_text = text[: idxs + len(ST_START)] + "\n\n" + stat_md.strip() + "\n\n" + text[idxe:]
    else:
        new_text = (
            text[: idx1s + len(T1_START)] + "\n\n" + t1_md + "\n\n" + t2_md + "\n" + stat_md + "\n" + text[idx1e:]
        )

    if T3_START in new_text and T3_END in new_text:
        idx3s = new_text.find(T3_START)
        idx3e = new_text.find(T3_END)
        new_text = new_text[: idx3s + len(T3_START)] + "\n\n" + t3_md + "\n\n" + new_text[idx3e:]

    paper_path.write_text(new_text, encoding="utf-8")
    log.info(f"Success! Updated paper at {paper_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
