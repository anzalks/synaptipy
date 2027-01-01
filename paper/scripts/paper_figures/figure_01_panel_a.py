"""Programmatic vector scientific illustration for Figure 1A.

Every electrophysiological waveform, curve fit, derivative trajectory, and
measurement landmark in Figure 1A is computed mathematically from real
patch-clamp recordings (`examples/data/step_current_spiking.abf`) or biophysical
differential equations paired with SciPy filtering and least-squares fitting:
  - Multi-Modality Inputs (left): organic pear-shaped pyramidal neuron with
    whole-cell micropipette and 470 nm optical fiber; staggered dual-column
    silicon probe with spatially decaying extracellular spike waveforms;
    optical/generic time-series transients; direct format cards (ABF, WinWCP,
    NWB v1/2, HEKA/CSV); dedicated Neo I/O Adapter card (+30 vendor formats);
    and Unified Data Model (`Recording -> Channel -> Trial [1..n]`).
  - SynaptiPy Analytical Core (center): zero-phase `sosfiltfilt` DSP strip
    (50 Hz notch + low-pass + baseline detrend); 2x2 biophysical feature tiles
    with fitted landmarks (Passive RC + Ih ODE with least-squares tau_m fit and
    Sag double-arrow; real cortical AP with Thr, FWHM HW, Peak, fAHP, and true
    numerical dV/dt-vs-Vm phase-plane loop; bi-exponential sPSCs with threshold
    and tau_decay fit; Opto paired-pulse facilitation with residual-decay tail
    and A1/A2 bars); and @AnalysisRegistry plugin widget synthesis.
  - Dual-Mode Execution & Export (right): Interactive GUI Mode workspace with
    real overlaid sweeps, Trial QC inclusion/exclusion, and draggable region,
    coupled via `pipeline.json` to parallel Headless Batch workers exporting
    Tidy CSV matrices and NWB 2.x archives.
"""

import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

import matplotlib
import numpy as np
from matplotlib.patches import Arc, Circle, Ellipse, FancyArrowPatch, FancyBboxPatch, PathPatch, Polygon, Rectangle
from matplotlib.path import Path as MplPath
from scipy.interpolate import CubicSpline
from scipy.optimize import curve_fit
from scipy.signal import butter, iirnotch, sosfiltfilt, tf2sos

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))
if str(Path(__file__).resolve().parent.parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from plot_utils import darken_hex_for_label, resolve_live_software_plot_styles  # noqa: E402

import synaptipy.core.analysis  # noqa: E402, F401
from synaptipy.core.analysis.registry import AnalysisRegistry  # noqa: E402
from synaptipy.infrastructure.file_readers.neo_adapter import NeoAdapter  # noqa: E402

# Muted 4-tone Nature Methods / eNeuro print-editorial scientific palette
INK = "#1D242E"
CHARCOAL = "#343F4B"
MUTED = "#5B6875"
HAIRLINE = "#CBD5E1"
MIST = "#F7F9FC"
SURFACE = "#EEF3F8"

SLATE = "#24527A"
SLATE_MID = "#5E8BB4"
SLATE_SOFT = "#E7F0F8"

SAGE = "#217265"
SAGE_MID = "#62A69A"
SAGE_SOFT = "#E4F3F0"

CORAL = "#BF4738"
CORAL_MID = "#DF887C"
CORAL_SOFT = "#FCEEEB"

OCHRE = "#9B681C"
OCHRE_MID = "#CCA256"
OCHRE_SOFT = "#FBF3E3"


def _load_real_cortical_recording() -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Load canonical cortical whole-cell current-clamp sweeps from step_current_spiking.abf."""
    abf_path = REPO_ROOT / "examples" / "data" / "step_current_spiking.abf"
    rec = NeoAdapter().read_recording(abf_path)
    ch = next(iter(rec.channels.values()))
    t_s = ch.get_relative_time_vector(17)
    return t_s, ch.get_data(17), ch.get_data(0), ch.get_data(6)


def _extract_upsampled_real_ap(
    t_s: np.ndarray, v_mv: np.ndarray
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, Dict[str, Any]]:
    """Extract the first real cortical AP from Trial 18 via SynaptiPy's live spike_detection & phase_plane_analysis."""
    fs_hz = float(round(1.0 / float(t_s[1] - t_s[0])))
    spk_m = AnalysisRegistry.execute("spike_detection", v_mv, t_s, fs_hz).metrics
    pp_m = AnalysisRegistry.execute("phase_plane_analysis", v_mv, t_s, fs_hz).metrics

    t_thr_s = float(spk_m["_threshold_times"][0])
    v_thr = float(spk_m["_plot_threshold_voltages"][0])
    t_pk_s = float(spk_m["spike_times"][0])
    v_pk = float(spk_m["_plot_spike_voltages"][0])
    t_ahp_s = float(spk_m["_ahp_times"][0])
    v_ahp = float(spk_m["_plot_ahp_voltages"][0])

    t0_s = t_thr_s - 0.0020
    win_mask = (t_s >= t0_s - 0.0004) & (t_s <= t_thr_s + 0.0052)
    cs = CubicSpline(t_s[win_mask] - t0_s, v_mv[win_mask])
    t_fine = np.linspace(0.0, 0.0068, 1400)
    v_fine = cs(t_fine)
    dv_fine = cs(t_fine, 1) / 1000.0

    t_thr_rel = t_thr_s - t0_s
    t_pk_rel = t_pk_s - t0_s
    t_ahp_rel = t_ahp_s - t0_s
    v_half = 0.5 * (v_thr + v_pk)
    up_mask = (t_fine >= t_thr_rel) & (t_fine <= t_pk_rel)
    dn_mask = (t_fine >= t_pk_rel) & (t_fine <= t_ahp_rel)
    t_hw1 = float(np.interp(v_half, v_fine[up_mask], t_fine[up_mask]))
    t_hw2 = float(np.interp(v_half, v_fine[dn_mask][::-1], t_fine[dn_mask][::-1]))

    w_starts = spk_m.get("_event_window_starts_s") or [t_thr_s]
    w_ends = spk_m.get("_event_window_ends_s") or [t_ahp_s]
    dv_thr = float((pp_m.get("_thresh_marker_dvdt") or [20.0])[0])

    landmarks: Dict[str, Any] = {
        "t_thr": t_thr_rel,
        "v_thr": v_thr,
        "dv_thr": dv_thr,
        "t_pk": t_pk_rel,
        "v_pk": v_pk,
        "t_ahp": t_ahp_rel,
        "v_ahp": v_ahp,
        "v_half": float(v_half),
        "t_hw1": t_hw1,
        "t_hw2": t_hw2,
        "w_start_rel": max(0.0, float(w_starts[0]) - t0_s),
        "w_end_rel": min(float(t_fine[-1]), float(w_ends[0]) - t0_s),
        "idx_max_dv": int(np.argmax(dv_fine)),
        "idx_min_dv": int(np.argmin(dv_fine)),
    }
    return t_fine, v_fine, dv_fine, landmarks


def _simulate_rc_ih_steps() -> Tuple[np.ndarray, List[np.ndarray], np.ndarray, np.ndarray, float, float, float]:
    """Integrate biophysical passive membrane + HCN (Ih) ODE across 3 hyperpolarizing steps."""
    dt = 0.0005
    t = np.arange(0.0, 1.0, dt)
    v_rest, e_h, tau_m0, r_l, g_h_bar, tau_h = -65.0, -30.0, 0.022, 140.0, 0.36, 0.135

    def m_inf(v):
        return 1.0 / (1.0 + np.exp((v + 78.0) / 7.5))

    traces: List[np.ndarray] = []
    for i_na in (-0.035, -0.075, -0.120):
        v = np.full_like(t, v_rest)
        m = m_inf(v_rest)
        m_rest = m
        for k in range(1, t.size):
            i_ext = i_na if (0.16 <= t[k - 1] <= 0.78) else 0.0
            dv = (
                -(v[k - 1] - v_rest) - g_h_bar * (m * (v[k - 1] - e_h) - m_rest * (v_rest - e_h)) + r_l * i_ext
            ) / tau_m0
            dm = (m_inf(v[k - 1]) - m) / tau_h
            v[k] = v[k - 1] + dt * dv
            m = m + dt * dm
        traces.append(v)

    v_main = traces[-1]
    idx_nadir = int(np.argmin(v_main))
    fit_mask = (t >= 0.160) & (t <= t[idx_nadir] - 0.012)

    def exp_charge(ts, amp, tau_c):
        return v_rest + amp * (1.0 - np.exp(-(ts - 0.160) / tau_c))

    popt, _ = curve_fit(exp_charge, t[fit_mask], v_main[fit_mask], p0=[-16.0, 0.022])
    t_fit_plot = np.linspace(0.160, float(t[idx_nadir]), 120)
    v_fit_curve = exp_charge(t_fit_plot, *popt)
    v_ss = float(np.mean(v_main[(t >= 0.62) & (t <= 0.76)]))
    return t, traces, t_fit_plot, v_fit_curve, float(t[idx_nadir]), float(v_main[idx_nadir]), v_ss


def _card(
    ax,
    x: float,
    y: float,
    w: float,
    h: float,
    fc: str = "white",
    ec: str = HAIRLINE,
    lw: float = 0.65,
    r: float = 0.65,
    zorder: float = 2.0,
    clip_on: bool = True,
) -> None:
    ax.add_patch(
        FancyBboxPatch(
            (x, y),
            w,
            h,
            boxstyle=f"round,pad=0.0,rounding_size={r}",
            facecolor=fc,
            edgecolor=ec,
            linewidth=lw,
            zorder=zorder,
            clip_on=clip_on,
        )
    )


def _arrow(
    ax,
    p0: Tuple[float, float],
    p1: Tuple[float, float],
    color: str = CHARCOAL,
    lw: float = 0.85,
    ls: str = "-",
    rad: float = 0.0,
    both: bool = False,
    ms: float = 5.8,
) -> None:
    style = "<|-|>" if both else "-|>"
    ax.add_patch(
        FancyArrowPatch(
            p0,
            p1,
            connectionstyle=f"arc3,rad={rad}",
            arrowstyle=style,
            mutation_scale=ms,
            linewidth=lw,
            linestyle=ls,
            color=color,
            shrinkA=0,
            shrinkB=0,
            zorder=6,
        )
    )


def _map_xy(x_arr, y_arr, x0: float, x1: float, y0: float, y1: float, xmin=None, xmax=None, ymin=None, ymax=None):
    """Affinely map data coordinates into schematic box [x0..x1, y0..y1] identically for traces and fits."""
    xa, ya = np.asarray(x_arr, dtype=float), np.asarray(y_arr, dtype=float)
    xmin = float(np.min(xa)) if xmin is None else float(xmin)
    xmax = float(np.max(xa)) if xmax is None else float(xmax)
    ymin = float(np.min(ya)) if ymin is None else float(ymin)
    ymax = float(np.max(ya)) if ymax is None else float(ymax)
    mx = x0 + (x1 - x0) * (xa - xmin) / max(xmax - xmin, 1e-12)
    my = y0 + (y1 - y0) * (ya - ymin) / max(ymax - ymin, 1e-12)
    return mx, my


def _vector_check(ax, cx: float, cy: float, s: float, color: str = SAGE, lw: float = 0.8, zorder: float = 5.0) -> None:
    ax.plot(
        [cx - 0.42 * s, cx - 0.08 * s, cx + 0.46 * s],
        [cy + 0.02 * s, cy - 0.34 * s, cy + 0.38 * s],
        color=color,
        linewidth=lw,
        zorder=zorder,
    )


def _vector_cross(
    ax, cx: float, cy: float, s: float, color: str = CORAL, lw: float = 0.75, zorder: float = 5.0
) -> None:
    d = 0.34 * s
    ax.plot([cx - d, cx + d], [cy - d, cy + d], color=color, linewidth=lw, zorder=zorder)
    ax.plot([cx - d, cx + d], [cy + d, cy - d], color=color, linewidth=lw, zorder=zorder)


def _cursor_pointer(ax, tx: float, ty: float, s: float = 0.75, zorder: float = 6.5) -> None:
    pts = [
        (tx, ty),
        (tx + 0.35 * s, ty - 1.55 * s),
        (tx + 0.75 * s, ty - 1.15 * s),
        (tx + 1.15 * s, ty - 1.75 * s),
        (tx + 1.40 * s, ty - 1.58 * s),
        (tx + 1.00 * s, ty - 0.98 * s),
        (tx + 1.48 * s, ty - 0.88 * s),
    ]
    ax.add_patch(Polygon(pts, closed=True, facecolor="white", edgecolor=INK, linewidth=0.5, zorder=zorder))


def _bezier(
    ax,
    p0: Tuple[float, float],
    c0: Tuple[float, float],
    c1: Tuple[float, float],
    p1: Tuple[float, float],
    color: str,
    lw: float = 0.7,
    zorder: float = 3.4,
) -> None:
    """Draw a smooth cubic Bezier curve between p0 and p1."""
    verts = [p0, c0, c1, p1]
    codes = [MplPath.MOVETO, MplPath.CURVE4, MplPath.CURVE4, MplPath.CURVE4]
    ax.add_patch(
        PathPatch(
            MplPath(verts, codes), facecolor="none", edgecolor=color, linewidth=lw, capstyle="round", zorder=zorder
        )
    )


def _cubic_bezier_pts(p0, c0, c1, p1, n: int = 16) -> np.ndarray:
    t = np.linspace(0.0, 1.0, n)[:, None]
    a0, a1, a2, a3 = (np.asarray(pt, dtype=float) for pt in (p0, c0, c1, p1))
    return ((1.0 - t) ** 3) * a0 + 3.0 * ((1.0 - t) ** 2) * t * a1 + 3.0 * (1.0 - t) * (t**2) * a2 + (t**3) * a3


def _smin_poly(a: np.ndarray, b: np.ndarray, k: float) -> np.ndarray:
    h = np.maximum(k - np.abs(a - b), 0.0) / max(k, 1e-9)
    return np.minimum(a, b) - h * h * k * 0.25


def _sd_triangle_2d(px: np.ndarray, py: np.ndarray, p0: np.ndarray, p1: np.ndarray, p2: np.ndarray) -> np.ndarray:
    """Exact 2D signed distance to triangle (p0, p1, p2)."""
    e0, e1, e2 = p1 - p0, p2 - p1, p0 - p2
    v0x, v0y = px - p0[0], py - p0[1]
    v1x, v1y = px - p1[0], py - p1[1]
    v2x, v2y = px - p2[0], py - p2[1]
    t0 = np.clip((v0x * e0[0] + v0y * e0[1]) / (e0[0] ** 2 + e0[1] ** 2), 0.0, 1.0)
    t1 = np.clip((v1x * e1[0] + v1y * e1[1]) / (e1[0] ** 2 + e1[1] ** 2), 0.0, 1.0)
    t2 = np.clip((v2x * e2[0] + v2y * e2[1]) / (e2[0] ** 2 + e2[1] ** 2), 0.0, 1.0)
    d0 = (v0x - e0[0] * t0) ** 2 + (v0y - e0[1] * t0) ** 2
    d1 = (v1x - e1[0] * t1) ** 2 + (v1y - e1[1] * t1) ** 2
    d2 = (v2x - e2[0] * t2) ** 2 + (v2y - e2[1] * t2) ** 2
    s = np.sign(e0[0] * e2[1] - e0[1] * e2[0])
    c0 = s * (v0x * e0[1] - v0y * e0[0])
    c1 = s * (v1x * e1[1] - v1y * e1[0])
    c2 = s * (v2x * e2[1] - v2y * e2[0])
    return -np.sqrt(np.minimum(np.minimum(d0, d1), d2)) * np.sign(np.minimum(np.minimum(c0, c1), c2))


_PYRAMIDAL_LOCAL_CACHE: np.ndarray | None = None


def _biorender_pyramidal_outline(cx: float, cy: float, scale: float = 1.0) -> np.ndarray:
    """Return smooth unified 2D BioRender cortical pyramidal soma + tapered branching dendritic contour."""
    global _PYRAMIDAL_LOCAL_CACHE
    if _PYRAMIDAL_LOCAL_CACHE is None:
        xg = np.linspace(-2.55, 2.55, 320)
        yg = np.linspace(-2.65, 6.45, 480)
        gx_m, gy_m = np.meshgrid(xg, yg)
        p0, p1, p2 = np.array([-0.50, -0.34]), np.array([0.48, -0.35]), np.array([-0.03, 0.90])
        sdf = _sd_triangle_2d(gx_m, gy_m, p0, p1, p2) - 0.16
        branches = [
            ((-0.03, 0.72), (-0.08, 1.85), (0.06, 3.05), (-0.02, 4.22), 0.155, 0.068, 18, 0.16),
            ((-0.02, 4.16), (-0.22, 4.72), (-0.82, 5.38), (-1.56, 5.95), 0.066, 0.022, 16, 0.06),
            ((-0.54, 4.98), (-0.50, 5.45), (-0.36, 5.86), (-0.42, 6.26), 0.042, 0.020, 12, 0.05),
            ((-0.98, 5.44), (-1.34, 5.52), (-1.66, 5.44), (-1.94, 5.54), 0.036, 0.019, 10, 0.04),
            ((-0.02, 4.16), (0.18, 4.68), (0.74, 5.26), (1.42, 5.76), 0.064, 0.022, 16, 0.06),
            ((0.46, 4.88), (0.48, 5.34), (0.36, 5.76), (0.44, 6.12), 0.040, 0.020, 12, 0.05),
            ((0.92, 5.30), (1.24, 5.32), (1.52, 5.18), (1.78, 5.24), 0.034, 0.019, 10, 0.04),
            ((-0.03, 1.88), (-0.48, 2.22), (-0.98, 2.58), (-1.54, 3.04), 0.052, 0.020, 14, 0.06),
            ((-0.82, 2.45), (-1.00, 2.82), (-1.12, 3.14), (-1.24, 3.44), 0.034, 0.018, 10, 0.04),
            ((0.02, 2.68), (0.50, 3.02), (1.02, 3.36), (1.56, 3.80), 0.050, 0.020, 14, 0.06),
            ((0.86, 3.24), (1.06, 3.58), (1.16, 3.86), (1.28, 4.14), 0.032, 0.018, 10, 0.04),
            ((-0.48, -0.22), (-1.04, -0.32), (-1.66, -0.56), (-2.28, -0.92), 0.068, 0.020, 16, 0.10),
            ((-1.22, -0.41), (-1.54, -0.76), (-1.80, -1.14), (-2.06, -1.54), 0.042, 0.019, 12, 0.05),
            ((-1.42, -0.48), (-1.72, -0.28), (-1.98, -0.20), (-2.24, -0.22), 0.034, 0.018, 10, 0.04),
            ((-0.38, -0.40), (-0.76, -0.92), (-1.14, -1.54), (-1.52, -2.18), 0.062, 0.020, 15, 0.09),
            ((-0.86, -1.10), (-0.80, -1.54), (-0.72, -1.94), (-0.78, -2.34), 0.038, 0.018, 10, 0.04),
            ((0.46, -0.23), (1.02, -0.34), (1.62, -0.58), (2.22, -0.96), 0.068, 0.020, 16, 0.10),
            ((1.20, -0.43), (1.52, -0.80), (1.78, -1.18), (2.02, -1.58), 0.042, 0.019, 12, 0.05),
            ((1.38, -0.50), (1.68, -0.32), (1.94, -0.24), (2.20, -0.28), 0.034, 0.018, 10, 0.04),
            ((0.36, -0.41), (0.74, -0.90), (1.10, -1.48), (1.46, -2.10), 0.062, 0.020, 15, 0.09),
            ((0.82, -1.06), (0.78, -1.50), (0.72, -1.88), (0.78, -2.28), 0.038, 0.018, 10, 0.04),
        ]
        for bp0, bc0, bc1, bp1, r0, r1, ns, sk in branches:
            pts = _cubic_bezier_pts(bp0, bc0, bc1, bp1, n=ns)
            t_s = np.linspace(0.0, 1.0, ns)
            rads = r0 * ((1.0 - t_s) ** 0.85) + r1 * (1.0 - (1.0 - t_s) ** 0.85)
            d_branch = np.full_like(gx_m, 1e6)
            for k_i in range(ns - 1):
                a_pt, b_pt = pts[k_i], pts[k_i + 1]
                ra, rb = rads[k_i], rads[k_i + 1]
                abx, aby = b_pt[0] - a_pt[0], b_pt[1] - a_pt[1]
                denom = max(abx * abx + aby * aby, 1e-12)
                u = np.clip(((gx_m - a_pt[0]) * abx + (gy_m - a_pt[1]) * aby) / denom, 0.0, 1.0)
                d_seg = np.hypot(gx_m - (a_pt[0] + u * abx), gy_m - (a_pt[1] + u * aby)) - ((1.0 - u) * ra + u * rb)
                d_branch = np.minimum(d_branch, d_seg)
            sdf = _smin_poly(sdf, d_branch, sk)

        fig_tmp, ax_tmp = plt.subplots()
        cs = ax_tmp.contour(gx_m, gy_m, sdf, levels=[0.0])
        segs = cs.allsegs[0]
        plt.close(fig_tmp)
        _PYRAMIDAL_LOCAL_CACHE = max(segs, key=len)

    return np.column_stack([cx + scale * _PYRAMIDAL_LOCAL_CACHE[:, 0], cy + scale * _PYRAMIDAL_LOCAL_CACHE[:, 1]])


def _draw_smooth_light_cone(
    ax,
    src: np.ndarray,
    dst: np.ndarray,
    r0: float,
    tan_na: float,
    color: str,
    peak_alpha: float = 0.30,
    n_layers: int = 24,
    zorder: float = 2.4,
) -> None:
    """Draw a coaxial, aperture-matched vector light cone that fades smoothly around dst with no hard cut edge."""
    vec = dst - src
    dist = float(np.hypot(vec[0], vec[1]))
    u = vec / max(dist, 1e-9)
    n = np.array([-u[1], u[0]])
    p_l0 = src - r0 * n
    p_r0 = src + r0 * n
    phis = np.linspace(0.0, np.pi, 18)
    layer_alpha = peak_alpha / float(n_layers)

    for k_l in range(n_layers):
        frac = k_l / float(max(n_layers - 1, 1))
        s_end = dist * (0.46 + 0.58 * frac)
        r_end = r0 + s_end * tan_na
        c_end = src + s_end * u
        cap_pts = c_end + np.outer(np.cos(phis), r_end * n) + np.outer(np.sin(phis), 0.46 * r_end * u)
        verts = np.vstack([p_l0, p_r0, cap_pts])
        ax.add_patch(Polygon(verts, closed=True, facecolor=color, edgecolor="none", alpha=layer_alpha, zorder=zorder))


def _draw_patched_neuron_tile(ax, mx: float, y0: float, mw: float) -> None:
    """Draw BioRender tissue-colored cortical pyramidal neuron with glass pipette and coaxial 470 nm optical fiber."""
    nx, ny, sc = mx + 3.16, y0 + 5.08, 0.84

    # 1. Coaxial optical fiber cannula (ferrule sleeve + bare silica core) + smooth 470 nm illumination cone
    f_src = np.array([mx + 5.36, y0 + 11.08])
    f_dst = np.array([nx + 0.05, ny + 0.28])
    f_vec = f_dst - f_src
    f_u = f_vec / float(np.hypot(f_vec[0], f_vec[1]))
    f_n = np.array([-f_u[1], f_u[0]])

    r_core, l_core = 0.145, 0.52
    r_ferr, l_ferr = 0.27, 1.42
    c_junction = f_src - l_core * f_u
    c_back = f_src - l_ferr * f_u

    _draw_smooth_light_cone(
        ax, f_src, f_dst, r0=r_core, tan_na=0.125, color="#3B82F6", peak_alpha=0.30, n_layers=24, zorder=2.4
    )

    ax.add_patch(
        Polygon(
            [f_src - r_core * f_n, f_src + r_core * f_n, c_junction + r_core * f_n, c_junction - r_core * f_n],
            closed=True,
            facecolor="#E2E8F0",
            edgecolor="#334155",
            linewidth=0.38,
            zorder=4.12,
        )
    )
    ax.add_patch(
        Polygon(
            [c_junction - r_ferr * f_n, c_junction + r_ferr * f_n, c_back + r_ferr * f_n, c_back - r_ferr * f_n],
            closed=True,
            facecolor=CHARCOAL,
            edgecolor=INK,
            linewidth=0.44,
            zorder=4.18,
        )
    )
    f_face_l, f_face_r = f_src - r_core * f_n, f_src + r_core * f_n
    ax.plot(
        [f_face_l[0], f_face_r[0]],
        [f_face_l[1], f_face_r[1]],
        color="#2563EB",
        linewidth=0.95,
        solid_capstyle="butt",
        zorder=4.25,
    )

    # 2. Unified seamless BioRender warm-tissue pyramidal soma + tapered 2D dendritic arbor (no myelinated tail)
    poly = _biorender_pyramidal_outline(nx, ny, scale=sc)
    ax.add_patch(
        Polygon(
            poly,
            closed=True,
            facecolor="#F3C5B8",
            edgecolor="#8F4738",
            linewidth=0.62,
            joinstyle="round",
            zorder=3.8,
        )
    )
    ax.add_patch(
        Ellipse(
            (nx - 0.16 * sc, ny + 0.12 * sc),
            0.28 * sc,
            0.68 * sc,
            angle=-14.0,
            facecolor="#FCEBE6",
            edgecolor="none",
            alpha=0.82,
            zorder=3.88,
        )
    )
    ax.add_patch(
        Ellipse(
            (nx + 0.03 * sc, ny + 0.01 * sc),
            0.36 * sc,
            0.44 * sc,
            facecolor="#D88B77",
            edgecolor="#A65A47",
            linewidth=0.38,
            zorder=3.95,
        )
    )
    ax.add_patch(
        Circle(
            (nx + 0.06 * sc, ny + 0.03 * sc),
            radius=0.075 * sc,
            facecolor="#9E4F3D",
            edgecolor="none",
            zorder=4.0,
        )
    )

    # 3. Borosilicate glass micropipette + internal electrolyte + Ag/AgCl wire
    p_back_top = np.array([mx + 0.86, y0 + 9.05])
    p_back_bot = np.array([mx + 0.50, y0 + 8.60])
    p_tip_top = np.array([nx - 0.34 * sc, ny + 0.15 * sc])
    p_tip_bot = np.array([nx - 0.42 * sc, ny + 0.02 * sc])
    ax.add_patch(
        Polygon(
            [p_back_bot, p_back_top, p_tip_top, p_tip_bot],
            closed=True,
            facecolor="#F8FCFF",
            edgecolor=INK,
            linewidth=0.50,
            zorder=4.3,
        )
    )
    lumen_top = p_back_top + 0.22 * (p_tip_top - p_back_top)
    lumen_bot = p_back_bot + 0.22 * (p_tip_bot - p_back_bot)
    ax.add_patch(
        Polygon(
            [lumen_bot, lumen_top, p_tip_top, p_tip_bot],
            closed=True,
            facecolor="#E0F2FE",
            edgecolor="none",
            zorder=4.32,
        )
    )
    ax.plot(
        [p_back_bot[0] - 0.04, p_back_top[0] + 0.04],
        [p_back_bot[1] - 0.03, p_back_top[1] + 0.03],
        color=CHARCOAL,
        linewidth=1.20,
        solid_capstyle="round",
        zorder=4.5,
    )
    c_start, c_tip = 0.5 * (p_back_top + p_back_bot), 0.5 * (p_tip_top + p_tip_bot)
    c_end = c_start + 0.78 * (c_tip - c_start)
    ax.plot([c_start[0], c_end[0]], [c_start[1], c_end[1]], color="#475569", linewidth=0.50, zorder=4.45)


def _draw_silicon_probe_tile(ax, mx: float, y0: float, mw: float) -> None:
    """Draw multi-site Neuropixels silicon probe in cortical tissue + depth EAPs."""
    for bg_x, bg_y, bg_s in ((mx + 4.35, y0 + 8.75, 0.50), (mx + 4.85, y0 + 5.15, 0.44)):
        tri = Polygon(
            [(bg_x - bg_s, bg_y - 0.65 * bg_s), (bg_x + bg_s, bg_y - 0.65 * bg_s), (bg_x, bg_y + 1.15 * bg_s)],
            closed=True,
            facecolor="#EDF2F7",
            edgecolor="#CBD5E1",
            linewidth=0.35,
            zorder=2.4,
        )
        ax.add_patch(tri)
        ax.plot([bg_x, bg_x], [bg_y + 1.15 * bg_s, bg_y + 2.35 * bg_s], color="#CBD5E1", linewidth=0.4, zorder=2.4)

    px_c = mx + 1.65
    shank_top, shank_shoulder, shank_tip = y0 + 11.55, y0 + 4.95, y0 + 2.75
    ax.add_patch(
        Polygon(
            [
                (px_c - 0.72, shank_top),
                (px_c + 0.72, shank_top),
                (px_c + 0.62, shank_shoulder),
                (px_c, shank_tip),
                (px_c - 0.62, shank_shoulder),
            ],
            closed=True,
            facecolor="#E2E8F0",
            edgecolor="#475569",
            linewidth=0.60,
            zorder=3.4,
        )
    )
    ax.add_patch(
        Polygon(
            [
                (px_c + 0.20, shank_top - 0.06),
                (px_c + 0.68, shank_top - 0.06),
                (px_c + 0.58, shank_shoulder),
                (px_c, shank_tip),
            ],
            closed=True,
            facecolor="#CBD5E1",
            edgecolor="none",
            alpha=0.55,
            zorder=3.45,
        )
    )
    for tx_off in (-0.28, -0.09, 0.09, 0.28):
        ax.plot(
            [px_c + tx_off, px_c + tx_off],
            [shank_shoulder + 0.5, shank_top - 0.15],
            color="#94A3B8",
            linewidth=0.28,
            zorder=3.5,
        )

    pad_coords = [
        (px_c - 0.27, y0 + 10.55),
        (px_c + 0.25, y0 + 9.75),
        (px_c - 0.27, y0 + 8.95),
        (px_c + 0.25, y0 + 8.15),
        (px_c - 0.27, y0 + 7.35),
        (px_c + 0.25, y0 + 6.55),
        (px_c - 0.27, y0 + 5.75),
        (px_c + 0.25, y0 + 4.95),
    ]
    for sx_p, sy_p in pad_coords:
        ax.add_patch(
            Rectangle((sx_p - 0.18, sy_p - 0.18), 0.36, 0.36, facecolor="#B45309", edgecolor="none", zorder=3.8)
        )
        ax.add_patch(
            Rectangle((sx_p - 0.11, sy_p - 0.11), 0.22, 0.22, facecolor="#FCD34D", edgecolor="none", zorder=3.9)
        )

    for arc_r in (0.75, 1.25):
        ax.add_patch(
            Arc(
                (px_c + 0.55, y0 + 8.15),
                arc_r,
                arc_r * 1.35,
                angle=0.0,
                theta1=-65.0,
                theta2=65.0,
                edgecolor=SLATE_MID,
                linestyle=":",
                linewidth=0.48,
                zorder=3.2,
            )
        )

    tp = np.linspace(0.0, 1.0, 110)
    rng = np.random.default_rng(21)
    eap = (
        0.16 * np.exp(-(((tp - 0.33) / 0.040) ** 2))
        - 1.05 * np.exp(-(((tp - 0.43) / 0.040) ** 2))
        + 0.38 * np.exp(-(((tp - 0.53) / 0.072) ** 2))
    )
    for cy_p, gain in ((y0 + 10.35, 0.30), (y0 + 8.45, 1.00), (y0 + 6.55, 0.60), (y0 + 4.65, 0.22)):
        tr = gain * eap + rng.normal(0.0, 0.042, tp.size)
        ax.plot(
            px_c + 0.95 + (mw - 2.95) * tp,
            cy_p + 0.95 * tr,
            color=INK if gain > 0.8 else CHARCOAL,
            linewidth=0.72 if gain > 0.8 else 0.52,
            zorder=3.7,
        )


def _draw_optical_timeseries_tile(ax, mx: float, y0: float, mw: float) -> None:
    """Draw microscope objective, BioRender emerald-GCaMP pyramidal neuron, and dF/F0 optical transients."""
    ox_c = mx + 1.55
    ax.add_patch(
        Rectangle((ox_c - 0.70, y0 + 10.75), 1.40, 0.85, facecolor=CHARCOAL, edgecolor=INK, linewidth=0.45, zorder=4.0)
    )
    ax.add_patch(
        Rectangle((ox_c - 0.76, y0 + 10.45), 1.52, 0.32, facecolor=SAGE_MID, edgecolor=INK, linewidth=0.4, zorder=4.1)
    )
    ax.add_patch(
        Polygon(
            [(ox_c - 0.66, y0 + 10.45), (ox_c + 0.66, y0 + 10.45), (ox_c + 0.40, y0 + 9.75), (ox_c - 0.40, y0 + 9.75)],
            closed=True,
            facecolor="#546270",
            edgecolor=INK,
            linewidth=0.45,
            zorder=4.0,
        )
    )
    ax.add_patch(
        Ellipse((ox_c, y0 + 9.73), 0.78, 0.24, facecolor="#BCEAF2", edgecolor=SAGE, linewidth=0.45, zorder=4.15)
    )

    gx_c, gy_c, gsc = mx + 1.55, y0 + 4.55, 0.46
    _draw_smooth_light_cone(
        ax,
        np.array([ox_c, y0 + 9.68]),
        np.array([gx_c, gy_c + 0.10]),
        r0=0.35,
        tan_na=0.105,
        color="#34D399",
        peak_alpha=0.26,
        n_layers=22,
        zorder=2.4,
    )

    # BioRender emerald-mint GCaMP pyramidal neuron
    poly_g = _biorender_pyramidal_outline(gx_c, gy_c, scale=gsc)
    ax.add_patch(
        Polygon(
            poly_g, closed=True, facecolor="#A7E8CC", edgecolor="#1D7A5B", linewidth=0.56, joinstyle="round", zorder=3.8
        )
    )
    ax.add_patch(
        Ellipse(
            (gx_c + 0.03 * gsc, gy_c + 0.01 * gsc),
            0.38 * gsc,
            0.46 * gsc,
            facecolor="#5BB895",
            edgecolor="#2D8B6A",
            linewidth=0.32,
            zorder=3.95,
        )
    )

    tg = np.linspace(0.0, 1.0, 140)
    rng = np.random.default_rng(14)
    dff = rng.normal(0.0, 0.028, tg.size)
    for t_on, amp in ((0.10, 0.92), (0.44, 0.58), (0.68, 1.16)):
        dt_g = np.maximum(tg - t_on, 0.0)
        dff += np.where(tg >= t_on, amp * (1.0 - np.exp(-dt_g / 0.025)) * np.exp(-dt_g / 0.145), 0.0)

    tx0, tx1, ty_base = mx + 2.95, mx + mw - 0.42, y0 + 3.85
    xs_g = tx0 + (tx1 - tx0) * tg
    ys_g = ty_base + 4.25 * dff
    ax.plot([tx0, tx1], [ty_base, ty_base], color=HAIRLINE, linestyle=":", linewidth=0.5, zorder=3.1)
    ax.plot(xs_g, ys_g, color=SAGE, linewidth=0.80, zorder=3.8)

    ax.plot([tx0 + 0.15, tx0 + 1.05], [y0 + 9.45, y0 + 9.45], color=CHARCOAL, linewidth=0.65, zorder=4)
    ax.plot([tx0 + 0.15, tx0 + 0.15], [y0 + 9.45, y0 + 10.65], color=CHARCOAL, linewidth=0.65, zorder=4)
    ax.text(tx0 + 1.22, y0 + 10.10, "ΔF/F", fontsize=3.1, fontweight="bold", color=SAGE, va="center", zorder=4)


def _draw_nwb_card_visual(ax, vx0: float, vy0: float, col: str, soft: str) -> None:
    """Draw crisp line-art cylindrical HDF5 archive branching into white neurodata hierarchy nodes."""
    cx_i, drum_w = vx0 + 1.55, 2.30
    drum_r = drum_w / 2.0
    y_bot_d, y_top_d = vy0 + 0.72, vy0 + 3.42
    ax.add_patch(Ellipse((cx_i, y_bot_d), drum_w, 0.70, facecolor="white", edgecolor="none", zorder=2.9))
    ax.add_patch(
        Rectangle((cx_i - drum_r, y_bot_d), drum_w, y_top_d - y_bot_d, facecolor="white", edgecolor="none", zorder=3.0)
    )
    ax.plot([cx_i - drum_r, cx_i - drum_r], [y_bot_d, y_top_d], color=CHARCOAL, linewidth=0.55, zorder=3.3)
    ax.plot([cx_i + drum_r, cx_i + drum_r], [y_bot_d, y_top_d], color=CHARCOAL, linewidth=0.55, zorder=3.3)
    for sy_tier, lw_t in ((y_bot_d, 0.55), (vy0 + 1.62, 0.45), (vy0 + 2.52, 0.45)):
        ax.add_patch(
            Arc(
                (cx_i, sy_tier),
                drum_w,
                0.70,
                angle=0.0,
                theta1=180.0,
                theta2=360.0,
                edgecolor=CHARCOAL,
                linewidth=lw_t,
                zorder=3.3,
            )
        )
    ax.add_patch(
        Ellipse((cx_i, y_top_d), drum_w, 0.70, facecolor="white", edgecolor=CHARCOAL, linewidth=0.55, zorder=3.4)
    )

    rx_root, ry_root = cx_i + 1.55, vy0 + 2.15
    ax.add_patch(Circle((rx_root, ry_root), radius=0.22, facecolor=CHARCOAL, zorder=3.8))
    for ny_off, n_lbl, n_col in (
        (1.30, "icephys", SLATE),
        (0.0, "stim", OCHRE),
        (-1.30, "ophys", SAGE),
    ):
        ty_n = ry_root + ny_off
        _bezier(
            ax,
            (rx_root + 0.22, ry_root),
            (rx_root + 0.72, ry_root),
            (rx_root + 0.62, ty_n),
            (rx_root + 1.12, ty_n),
            "#94A3B8",
            0.50,
            3.4,
        )
        _card(ax, rx_root + 1.15, ty_n - 0.50, 3.18, 1.00, fc="white", ec=HAIRLINE, lw=0.45, r=0.14, zorder=3.5)
        ax.text(
            rx_root + 2.74,
            ty_n,
            n_lbl,
            fontsize=2.65,
            family="monospace",
            fontweight="bold",
            color=n_col,
            ha="center",
            va="center",
            zorder=3.9,
        )


def _draw_heka_csv_card_visual(ax, vx0: float, vx1: float, vy0: float, vy1: float) -> None:
    """Draw HEKA PatchMaster Series->Sweep tree alongside a clean white tabular CSV matrix."""
    tx_l = vx0 + 0.25
    ax.add_patch(Circle((tx_l + 0.35, vy1 - 0.85), radius=0.22, facecolor=CHARCOAL, zorder=3.7))
    for b_idx, by_off in enumerate((vy0 + 2.35, vy0 + 0.95)):
        ax.plot(
            [tx_l + 0.35, tx_l + 0.35, tx_l + 1.05],
            [vy1 - 1.08, by_off, by_off],
            color="#94A3B8",
            linewidth=0.50,
            zorder=3.4,
        )
        _card(ax, tx_l + 1.08, by_off - 0.45, 1.95, 0.90, fc="white", ec=HAIRLINE, lw=0.45, r=0.14, zorder=3.5)
        ax.text(
            tx_l + 2.05,
            by_off,
            f"Ser{b_idx + 1}",
            fontsize=2.55,
            family="monospace",
            fontweight="bold",
            color=CHARCOAL,
            ha="center",
            va="center",
            zorder=3.9,
        )

    gx0, gx1 = vx0 + 3.65, vx1 - 0.15
    gw_t, gh_t = gx1 - gx0, vy1 - vy0 - 0.35
    _card(ax, gx0, vy0 + 0.18, gw_t, gh_t, fc="white", ec="#94A3B8", lw=0.48, r=0.16, zorder=3.2)
    for ry_t in (vy0 + 1.15, vy0 + 2.05, vy0 + 2.95):
        ax.plot([gx0, gx1], [ry_t, ry_t], color=HAIRLINE, linewidth=0.38, zorder=3.4)
    for cx_t in (gx0 + gw_t * 0.34, gx0 + gw_t * 0.68):
        ax.plot([cx_t, cx_t], [vy0 + 0.18, vy0 + gh_t + 0.12], color=HAIRLINE, linewidth=0.38, zorder=3.4)
    for c_idx, h_txt in enumerate(("t", "Vm", "Im")):
        ax.text(
            gx0 + gw_t * (0.17 + 0.34 * c_idx),
            vy0 + gh_t - 0.38,
            h_txt,
            fontsize=2.55,
            family="monospace",
            fontweight="bold",
            color=INK,
            ha="center",
            va="center",
            zorder=3.8,
        )
    for r_y in (vy0 + 2.48, vy0 + 1.60, vy0 + 0.68):
        for c_idx, bar_c in enumerate(("#B8C4D0", SLATE_MID, OCHRE_MID)):
            bx_c = gx0 + gw_t * (0.08 + 0.34 * c_idx)
            ax.plot(
                [bx_c, bx_c + gw_t * 0.18], [r_y, r_y], color=bar_c, linewidth=1.05, solid_capstyle="round", zorder=3.6
            )


def _draw_format_card_visual(
    ax,
    fx: float,
    fy: float,
    fw: float,
    col: str,
    soft: str,
    kind: str,
    t_seg: np.ndarray,
    v_spk_seg: np.ndarray,
    v_hyp_seg: np.ndarray,
    v_sub_seg: np.ndarray,
) -> None:
    """Draw clean white-background multimodal data & structure miniature spanning the format card viewport."""
    vx0, vx1, vy0, vy1 = fx + 0.55, fx + fw - 0.55, fy + 2.15, fy + 6.45
    ts = np.linspace(0.0, 1.0, 100)

    if kind == "abf":
        st = resolve_live_software_plot_styles()
        _card(ax, vx0, vy0, vx1 - vx0, vy1 - vy0, fc="white", ec=HAIRLINE, lw=0.45, r=0.18, zorder=2.7)
        vmin_s, vmax_s = -86.0, 46.0
        for tr_v, tr_a, tr_lw in ((v_hyp_seg, 0.35, 0.50), (v_sub_seg, 0.58, 0.55), (v_spk_seg, 1.0, 0.72)):
            sx_s, sy_s = _map_xy(t_seg, tr_v, vx0 + 0.45, vx1 - 0.45, vy0 + 1.35, vy1 - 0.35, ymin=vmin_s, ymax=vmax_s)
            ax.plot(sx_s, sy_s, color=st["single_trial_color"], alpha=tr_a, linewidth=tr_lw, zorder=3.4)
        for st_lv, st_a in ((0.20, 0.38), (0.52, 0.65), (0.88, 0.95)):
            step_y = np.where((ts >= 0.18) & (ts <= 0.82), vy0 + 0.32 + 0.65 * st_lv, vy0 + 0.46)
            ax.plot(
                vx0 + 0.45 + (vx1 - vx0 - 0.90) * ts,
                step_y,
                color=st["trace_overlay_color"],
                alpha=st_a,
                linewidth=0.48,
                zorder=3.3,
            )
    elif kind == "wcp":
        st = resolve_live_software_plot_styles()
        for d_idx, off in enumerate((0.46, 0.23, 0.0)):
            _card(
                ax,
                vx0 + off,
                vy0 + off * 0.7,
                vx1 - vx0 - 0.46,
                vy1 - vy0 - 0.32,
                fc="white",
                ec=HAIRLINE if d_idx < 2 else "#94A3B8",
                lw=0.45,
                r=0.18,
                zorder=2.6 + 0.2 * d_idx,
            )
        dt_w = np.maximum(ts - 0.20, 0.0)
        mean_psc = np.where(ts >= 0.20, -(np.exp(-dt_w / 0.24) - np.exp(-dt_w / 0.028)), 0.0)
        rng = np.random.default_rng(7)
        for sc in (0.68, 0.92, 1.24):
            tr_w = sc * mean_psc + rng.normal(0.0, 0.035, ts.size)
            wx_i, wy_i = _map_xy(ts, tr_w, vx0 + 0.45, vx1 - 0.90, vy0 + 0.45, vy1 - 0.72, ymin=-1.15, ymax=0.22)
            ax.plot(wx_i, wy_i, color=st["single_trial_color"], alpha=0.35, linewidth=0.45, zorder=3.2)
        wx_m, wy_m = _map_xy(ts, mean_psc, vx0 + 0.45, vx1 - 0.90, vy0 + 0.45, vy1 - 0.72, ymin=-1.15, ymax=0.22)
        ax.plot(wx_m, wy_m, color=st["single_trial_color"], linewidth=0.82, zorder=3.6)
        ax.plot(wx_m[26:], wy_m[26:], color=st["event_fit_color"], linestyle="--", linewidth=0.72, zorder=3.8)
    elif kind == "nwb":
        _draw_nwb_card_visual(ax, vx0, vy0, col, soft)
    else:
        _draw_heka_csv_card_visual(ax, vx0, vx1, vy0, vy1)


def _draw_neo_adapter_card(ax, fs: float) -> None:
    """Draw Neo I/O Adapter card with clean white multimodal stream multiplexer (no pastel fill)."""
    _card(ax, 1.65, 16.8, 20.4, 11.8, fc="white", ec=HAIRLINE, lw=0.58, r=0.20, zorder=2.5)

    hx_n, hy_n = 6.95, 22.7
    ts_m = np.linspace(0.0, 1.0, 40)
    stream_specs = [
        (25.55, SLATE, 0.38 * np.where((ts_m >= 0.25) & (ts_m <= 0.75), 1.0, -0.5)),
        (22.70, OCHRE, -0.55 * np.exp(-(((ts_m - 0.48) / 0.10) ** 2))),
        (19.85, SAGE, 0.35 * np.sin(2.0 * np.pi * 2.0 * ts_m)),
    ]
    for py_in, s_col, s_wave in stream_specs:
        _card(ax, 2.55, py_in - 0.85, 2.05, 1.70, fc="white", ec=HAIRLINE, lw=0.48, r=0.15, zorder=3.4)
        ax.plot(2.75 + 1.65 * ts_m, py_in + s_wave, color=s_col, linewidth=0.58, zorder=3.6)
        _bezier(ax, (4.65, py_in), (5.45, py_in), (5.35, hy_n), (hx_n - 1.15, hy_n), "#94A3B8", 0.58, 3.3)

    ax.add_patch(Circle((hx_n, hy_n), radius=1.10, facecolor="white", edgecolor=CHARCOAL, linewidth=0.65, zorder=3.7))
    ax.text(hx_n, hy_n, "Neo", fontsize=3.15 * fs, fontweight="bold", color=INK, ha="center", va="center", zorder=4.2)

    ax.text(
        9.05,
        25.85,
        "Neo I/O Adapter",
        fontsize=4.35 * fs,
        fontweight="bold",
        color=INK,
        ha="left",
        va="center",
        zorder=4,
    )
    ax.text(
        9.05,
        23.15,
        "+30 vendor formats",
        fontsize=3.75 * fs,
        fontweight="bold",
        color=CHARCOAL,
        ha="left",
        va="center",
        zorder=4,
    )
    ax.text(
        9.05,
        20.30,
        "Spike2, AxoGraph, Intan,",
        fontsize=3.35 * fs,
        fontstyle="italic",
        color=MUTED,
        ha="left",
        va="center",
        zorder=4,
    )
    ax.text(
        9.05,
        18.55,
        "Blackrock, Plexon, EDF...",
        fontsize=3.35 * fs,
        fontstyle="italic",
        color=MUTED,
        ha="left",
        va="center",
        zorder=4,
    )


def _draw_unified_data_model_card(ax, t_abf: np.ndarray, v_spk_abf: np.ndarray, fs: float) -> None:
    """Draw Unified Data Model card with crisp white container nodes and stacked sweep deck."""
    _card(ax, 1.65, 4.2, 20.4, 11.4, fc="white", ec=HAIRLINE, lw=0.58, r=0.20, zorder=2.2)
    ax.text(
        11.85,
        14.15,
        "Unified Data Model",
        fontsize=4.35 * fs,
        fontweight="bold",
        color=INK,
        ha="center",
        va="center",
        zorder=4,
    )

    _card(ax, 2.35, 10.95, 17.5, 2.05, fc="white", ec="#94A3B8", lw=0.50, r=0.16, zorder=3.2)
    ax.add_patch(Circle((3.15, 11.98), radius=0.26, facecolor=SLATE, zorder=3.6))
    ax.text(
        3.85,
        11.98,
        "Recording",
        fontsize=3.65 * fs,
        family="monospace",
        fontweight="bold",
        color=INK,
        va="center",
        zorder=4,
    )
    ax.text(
        19.35,
        11.98,
        "metadata, protocol",
        fontsize=3.15 * fs,
        fontstyle="italic",
        color=MUTED,
        ha="right",
        va="center",
        zorder=4,
    )

    _bezier(ax, (3.15, 10.92), (3.15, 9.45), (3.45, 9.40), (3.95, 9.40), "#94A3B8", 0.58, 3.1)

    _card(ax, 3.95, 8.38, 16.75, 2.05, fc="white", ec="#94A3B8", lw=0.50, r=0.16, zorder=3.2)
    ax.add_patch(Circle((4.75, 9.40), radius=0.26, facecolor=CHARCOAL, zorder=3.6))
    ax.text(
        5.45,
        9.40,
        "Channel",
        fontsize=3.65 * fs,
        family="monospace",
        fontweight="bold",
        color=INK,
        va="center",
        zorder=4,
    )
    ax.text(
        20.20,
        9.40,
        "mV | pA | ΔF/F, fs",
        fontsize=3.10 * fs,
        fontstyle="italic",
        color=MUTED,
        ha="right",
        va="center",
        zorder=4,
    )

    _bezier(ax, (4.75, 8.35), (4.75, 6.45), (5.05, 6.35), (5.55, 6.35), "#94A3B8", 0.58, 3.1)

    for d_k, d_off in enumerate((0.38, 0.19, 0.0)):
        _card(
            ax,
            5.55 + d_off,
            5.10 + d_off * 0.65,
            15.45 - 0.40,
            2.15,
            fc="white",
            ec="#94A3B8" if d_k == 2 else HAIRLINE,
            lw=0.52 if d_k == 2 else 0.38,
            r=0.16,
            zorder=3.0 + 0.2 * d_k,
        )
    ax.add_patch(Circle((6.35, 6.18), radius=0.26, facecolor=SAGE, zorder=3.8))
    ax.text(
        7.05,
        6.18,
        "Trial [1..n]",
        fontsize=3.65 * fs,
        family="monospace",
        fontweight="bold",
        color=INK,
        va="center",
        zorder=4,
    )
    m_sp = (t_abf >= 0.060) & (t_abf <= 0.260)
    sp_x, sp_y = _map_xy(t_abf[m_sp][::4], v_spk_abf[m_sp][::4], 15.65, 20.05, 5.45, 6.95)
    ax.plot(sp_x, sp_y, color=resolve_live_software_plot_styles()["single_trial_color"], linewidth=0.60, zorder=4.0)


def _draw_left_column(
    ax, t_abf: np.ndarray, v_spk_abf: np.ndarray, v_hyp_abf: np.ndarray, v_sub_abf: np.ndarray, fs: float
) -> None:
    """Column 1: Multi-Modality Inputs, 2x2 Data Formats, Neo Multiplexer, and Unified Data Model on crisp white."""
    x0, y0, w, h = 0.6, 2.6, 22.6, 66.8
    _card(ax, x0, y0, w, h, fc="white", ec="#94A3B8", lw=0.65, r=0.25, zorder=1, clip_on=False)
    ax.text(
        x0 + w / 2.0,
        66.85,
        "Multi-Modality Inputs",
        fontsize=6.05 * fs,
        fontweight="bold",
        color=INK,
        ha="center",
        va="center",
    )

    mw, mh, mg, mx0, my0 = 6.50, 13.4, 0.45, 1.65, 50.6
    modalities = ("Patch-Clamp", "Silicon Probe", "Optical / Aux")
    for idx_m, mt in enumerate(modalities):
        mx = mx0 + idx_m * (mw + mg)
        _card(ax, mx, my0, mw, mh, fc="white", ec=HAIRLINE, lw=0.55, r=0.20, zorder=2.2)
        ax.text(
            mx + mw / 2.0,
            my0 + 1.10,
            mt,
            fontsize=3.10 * fs,
            fontweight="bold",
            color=CHARCOAL,
            ha="center",
            va="center",
            zorder=4,
        )

    _draw_patched_neuron_tile(ax, mx0, my0, mw)
    _draw_silicon_probe_tile(ax, mx0 + mw + mg, my0, mw)
    _draw_optical_timeseries_tile(ax, mx0 + 2 * (mw + mg), my0, mw)

    fw, fh, fgx, fgy = 9.95, 8.95, 0.50, 0.85
    fx_l, fx_r, fy_b, fy_t = 1.65, 1.65 + fw + fgx, 30.0, 30.0 + fh + fgy
    m_abf = (t_abf >= 0.055) & (t_abf <= 0.340)
    direct_formats = [
        (fx_l, fy_t, "Axon ABF", ".abf", "episodic V / I", SLATE, "white", "abf"),
        (fx_r, fy_t, "WinWCP", ".wcp", "synaptic trials", SLATE, "white", "wcp"),
        (fx_l, fy_b, "NWB v1/2", ".nwb", "neurodata HDF5", SAGE, "white", "nwb"),
        (fx_r, fy_b, "HEKA / CSV", ".dat", "trees & tables", OCHRE, "white", "heka"),
    ]
    for fx, fy, ftitle, fext, fsub, col, soft, kind in direct_formats:
        _card(ax, fx, fy, fw, fh, fc="white", ec=HAIRLINE, lw=0.55, r=0.20, zorder=2.4)
        ax.text(
            fx + 0.60,
            fy + fh - 1.25,
            ftitle,
            fontsize=3.55 * fs,
            fontweight="bold",
            color=INK,
            ha="left",
            va="center",
            zorder=4,
        )
        _card(ax, fx + fw - 2.35, fy + fh - 1.85, 1.80, 1.20, fc="white", ec="#94A3B8", lw=0.40, r=0.14, zorder=2.8)
        ax.text(
            fx + fw - 1.45,
            fy + fh - 1.25,
            fext,
            fontsize=2.65 * fs,
            family="monospace",
            fontweight="bold",
            color=CHARCOAL,
            ha="center",
            va="center",
            zorder=4,
        )
        _draw_format_card_visual(
            ax,
            fx,
            fy,
            fw,
            col,
            soft,
            kind,
            t_abf[m_abf][::3],
            v_spk_abf[m_abf][::3],
            v_hyp_abf[m_abf][::3],
            v_sub_abf[m_abf][::3],
        )
        ax.text(
            fx + fw / 2.0,
            fy + 1.05,
            fsub,
            fontsize=3.20 * fs,
            fontstyle="italic",
            color=MUTED,
            ha="center",
            va="center",
            zorder=4,
        )

    _draw_neo_adapter_card(ax, fs)
    _draw_unified_data_model_card(ax, t_abf, v_spk_abf, fs)


def _draw_dsp_strip(ax, fs: float, y_base: float = 54.4) -> None:
    """Draw top conditioning strip inside Center Column using real sosfiltfilt zero-phase filtering."""
    _card(ax, 27.0, y_base, 33.4, 9.0, fc="white", ec=HAIRLINE, lw=0.55, r=0.20, zorder=2.2)
    ax.text(
        28.0,
        y_base + 7.6,
        "Zero-Phase DSP & Subtraction",
        fontsize=4.1 * fs,
        fontweight="bold",
        color=INK,
        va="center",
        zorder=4,
    )
    ax.text(
        59.4,
        y_base + 7.6,
        "Bessel / Comb / Ref. Sub.",
        fontsize=3.5 * fs,
        fontstyle="italic",
        color=MUTED,
        ha="right",
        va="center",
        zorder=4,
    )

    fs_dsp = 5000.0
    t_d = np.arange(0.0, 0.16, 1.0 / fs_dsp)
    rng = np.random.default_rng(12)
    dt_e = np.maximum(t_d - 0.052, 0.0)
    true_epsc = np.where(t_d >= 0.052, -46.0 * (np.exp(-dt_e / 0.020) - np.exp(-dt_e / 0.0020)), 0.0)
    raw_epsc = (
        true_epsc + 16.0 * (t_d / 0.16 - 0.32) + 7.5 * np.sin(2 * np.pi * 50.0 * t_d) + rng.normal(0.0, 1.25, t_d.size)
    )

    b_n, a_n = iirnotch(50.0, 10.0, fs_dsp)
    sos_lp = butter(4, 200.0, btype="low", fs=fs_dsp, output="sos")
    filt_epsc = sosfiltfilt(sos_lp, sosfiltfilt(tf2sos(b_n, a_n), raw_epsc))
    filt_epsc = filt_epsc - np.linspace(np.mean(filt_epsc[:60]), np.mean(filt_epsc[-60:]), filt_epsc.size)

    ymin_d, ymax_d = -42.0, 16.0
    rx_d, ry_d = _map_xy(t_d, raw_epsc, 28.0, 38.6, y_base + 1.7, y_base + 6.4, ymin=ymin_d, ymax=ymax_d)
    cx_d, cy_d = _map_xy(t_d, filt_epsc, 47.6, 59.2, y_base + 1.7, y_base + 6.4, ymin=ymin_d, ymax=ymax_d)
    _, y_zero_d = _map_xy([0.0], [0.0], 47.6, 59.2, y_base + 1.7, y_base + 6.4, ymin=ymin_d, ymax=ymax_d)

    ax.plot(rx_d, ry_d, color="#8A99A6", linewidth=0.6, zorder=3.2)
    ax.text(
        33.3,
        y_base + 0.65,
        "raw + 50 Hz + drift",
        fontsize=3.45 * fs,
        fontstyle="italic",
        color=MUTED,
        ha="center",
        zorder=4,
    )

    st = resolve_live_software_plot_styles()
    _card(ax, 39.8, y_base + 1.8, 6.2, 4.2, fc="white", ec="#94A3B8", lw=0.50, r=0.16, zorder=3)
    fb = np.linspace(0, 1, 80)
    bode = (1.0 / (1.0 + (fb / 0.62) ** 6)) * (1.0 - 0.65 * np.exp(-(((fb - 0.25) / 0.035) ** 2)))
    ax.plot(40.4 + 5.0 * fb, y_base + 2.4 + 2.6 * bode, color=st["baseline_overlay_color"], linewidth=0.8, zorder=3.6)
    _arrow(ax, (38.8, y_base + 3.9), (39.6, y_base + 3.9), color=CHARCOAL, lw=0.65, ms=4.2)
    _arrow(ax, (46.2, y_base + 3.9), (47.3, y_base + 3.9), color=CHARCOAL, lw=0.65, ms=4.2)

    ax.plot(
        [47.6, 59.2],
        [float(y_zero_d[0]), float(y_zero_d[0])],
        color=st["baseline_overlay_color"],
        linestyle="--",
        linewidth=0.6,
        zorder=3.1,
    )
    ax.plot(cx_d, cy_d, color=st["single_trial_color"], linewidth=0.95, zorder=3.6)
    ax.text(
        53.4,
        y_base + 0.65,
        "clean + min-var RMS",
        fontsize=3.45 * fs,
        fontstyle="italic",
        color=MUTED,
        ha="center",
        zorder=4,
    )


def _draw_passive_and_spike_tiles(
    ax,
    x_left: float,
    x_right: float,
    y_top: float,
    tw: float,
    th: float,
    t_ap: np.ndarray,
    v_ap: np.ndarray,
    dv_ap: np.ndarray,
    lm_ap: Dict[str, Any],
    fs: float,
) -> None:
    """Draw top row of biophysical tiles: Passive (RC + Ih ODE + tau_m fit) and Spikes (real AP + phase plane)."""
    import matplotlib.colors as mcolors

    st = resolve_live_software_plot_styles()
    # Tile 1: Passive Properties (live single_trial trace + selection_windows + overlay_fit + rin_ss_color)
    _card(ax, x_left, y_top, tw, th, fc="white", ec=HAIRLINE, lw=0.55, r=0.20, zorder=2.4)
    ax.text(
        x_left + tw / 2.0,
        y_top + th - 1.25,
        "Passive (Rin, Tau, Sag)",
        fontsize=4.25 * fs,
        fontweight="bold",
        color=INK,
        ha="center",
        va="center",
        zorder=4,
    )

    t_p, tr_p, t_fit_p, v_fit_p, t_nad, v_nad, v_ss_p = _simulate_rc_ih_steps()
    px0_1, px1_1, py0_1, py1_1 = x_left + 1.0, x_left + tw - 1.4, y_top + 2.8, y_top + th - 2.6
    vmin_p, vmax_p = float(np.min(tr_p[-1])) - 1.2, float(np.max(tr_p[-1])) + 1.0

    ss_mx, _ = _map_xy([0.62, 0.76], [v_ss_p, v_ss_p], px0_1, px1_1, py0_1, py1_1, 0.0, 1.0, vmin_p, vmax_p)
    ax.add_patch(
        Rectangle(
            (float(ss_mx[0]), py0_1),
            float(ss_mx[1] - ss_mx[0]),
            py1_1 - py0_1,
            facecolor=st["selection_window_color"],
            alpha=st["selection_window_alpha"] * 0.55,
            edgecolor="none",
            zorder=2.6,
        )
    )

    for tr_v, alpha_s, lw_s in zip(tr_p, (0.30, 0.55, 1.0), (0.55, 0.65, 0.85)):
        mx_t, my_t = _map_xy(t_p, tr_v, px0_1, px1_1, py0_1, py1_1, 0.0, 1.0, vmin_p, vmax_p)
        ax.plot(mx_t, my_t, color=st["single_trial_color"], alpha=alpha_s, linewidth=lw_s, zorder=3.2)

    mx_f, my_f = _map_xy(t_fit_p, v_fit_p, px0_1, px1_1, py0_1, py1_1, 0.0, 1.0, vmin_p, vmax_p)
    ax.plot(mx_f, my_f, color=st["event_fit_color"], linewidth=1.25, zorder=3.9)
    ax.text(
        float(mx_f[35]) - 0.5,
        float(my_f[35]) - 1.5,
        r"$\tau_m$",
        fontsize=3.9 * fs,
        fontweight="bold",
        color=darken_hex_for_label(st["event_fit_color"]),
        ha="right",
        va="center",
        zorder=4,
    )

    nad_x, nad_y = _map_xy([t_nad], [v_nad], px0_1, px1_1, py0_1, py1_1, 0.0, 1.0, vmin_p, vmax_p)
    _, ss_y = _map_xy([0.70], [v_ss_p], px0_1, px1_1, py0_1, py1_1, 0.0, 1.0, vmin_p, vmax_p)
    sag_x = px0_1 + (px1_1 - px0_1) * 0.83
    ax.plot(
        [float(nad_x[0]), sag_x + 0.3],
        [float(nad_y[0]), float(nad_y[0])],
        color=st["rin_ss_color"],
        alpha=0.55,
        linestyle=":",
        linewidth=0.55,
        zorder=3.3,
    )
    ax.plot(
        [float(ss_mx[1]), sag_x + 0.3],
        [float(ss_y[0]), float(ss_y[0])],
        color=st["rin_ss_color"],
        alpha=0.55,
        linestyle=":",
        linewidth=0.55,
        zorder=3.3,
    )
    _arrow(ax, (sag_x, float(nad_y[0])), (sag_x, float(ss_y[0])), color=st["rin_ss_color"], lw=0.65, both=True, ms=3.4)
    ax.text(
        sag_x + 0.35,
        0.5 * float(nad_y[0] + ss_y[0]),
        "Sag",
        fontsize=3.45 * fs,
        fontweight="bold",
        color=darken_hex_for_label(st["rin_ss_color"]),
        va="center",
        zorder=4,
    )

    ic_x, _ = _map_xy(t_p, np.zeros_like(t_p), px0_1, px1_1, y_top + 1.1, y_top + 2.0, 0.0, 1.0, -1.0, 0.2)
    ax.plot(
        ic_x,
        np.where((t_p >= 0.16) & (t_p <= 0.78), y_top + 1.15, y_top + 1.95),
        color=CHARCOAL,
        alpha=0.65,
        linewidth=0.65,
        zorder=3.3,
    )

    # Tile 2: Real Cortical AP + True Numerical Phase Plane (exact live spike_detection & popup_phase styles)
    _card(ax, x_right, y_top, tw, th, fc="white", ec=HAIRLINE, lw=0.55, r=0.20, zorder=2.4)
    ax.text(
        x_right + tw / 2.0,
        y_top + th - 1.25,
        "Spike Kinetics & dV/dt",
        fontsize=4.25 * fs,
        fontweight="bold",
        color=INK,
        ha="center",
        va="center",
        zorder=4,
    )

    ax0_2, ax1_2, ay0_2, ay1_2 = x_right + 0.85, x_right + 7.95, y_top + 2.5, y_top + th - 2.3
    tmin_a, tmax_a = float(t_ap[0]), float(t_ap[-1])
    vmin_a, vmax_a = float(np.min(v_ap)) - 2.0, float(np.max(v_ap)) + 2.0

    ap_mx, ap_my = _map_xy(t_ap, v_ap, ax0_2, ax1_2, ay0_2, ay1_2, tmin_a, tmax_a, vmin_a, vmax_a)
    ax.plot(ap_mx, ap_my, color=st["single_trial_color"], linewidth=0.9, zorder=3.4)

    ov_mask = (t_ap >= lm_ap["w_start_rel"]) & (t_ap <= lm_ap["w_end_rel"])
    if np.any(ov_mask):
        ax.plot(
            ap_mx[ov_mask],
            ap_my[ov_mask],
            color=st["trace_overlay_color"],
            alpha=st["trace_overlay_alpha"],
            linewidth=1.55,
            zorder=3.6,
        )

    pts_t = [lm_ap["t_thr"], lm_ap["t_pk"], lm_ap["t_ahp"], lm_ap["t_hw1"], lm_ap["t_hw2"]]
    pts_v = [lm_ap["v_thr"], lm_ap["v_pk"], lm_ap["v_ahp"], lm_ap["v_half"], lm_ap["v_half"]]
    lm_x, lm_y = _map_xy(pts_t, pts_v, ax0_2, ax1_2, ay0_2, ay1_2, tmin_a, tmax_a, vmin_a, vmax_a)

    ax.plot(
        [ax0_2, float(lm_x[0]) + 1.5],
        [float(lm_y[0]), float(lm_y[0])],
        color=st["thr_color"],
        linestyle=":",
        linewidth=0.55,
        zorder=3.1,
    )
    ax.scatter(
        [float(lm_x[0])],
        [float(lm_y[0])],
        s=9.5,
        facecolors=[st["thr_color"]],
        edgecolors=[st["marker_edge"]],
        marker=st["thr_symbol"],
        linewidths=0.45,
        zorder=4.3,
    )
    ax.text(
        ax0_2 + 0.1,
        float(lm_y[0]) + 0.55,
        "Thr",
        fontsize=3.35 * fs,
        fontweight="bold",
        color=darken_hex_for_label(st["thr_color"]),
        zorder=4,
    )

    ax.plot(
        [float(lm_x[3]), float(lm_x[4])],
        [float(lm_y[3]), float(lm_y[4])],
        color=st["baseline_overlay_color"],
        linewidth=1.05,
        solid_capstyle="butt",
        zorder=3.9,
    )
    ax.text(
        float(lm_x[4]) + 0.32,
        float(lm_y[4]),
        "HW",
        fontsize=3.35 * fs,
        fontweight="bold",
        color=darken_hex_for_label(st["baseline_overlay_color"]),
        va="center",
        zorder=4,
    )

    ax.scatter(
        [float(lm_x[1])],
        [float(lm_y[1])],
        s=11.0,
        facecolors=[mcolors.to_rgba(st["peak_color"], st["peak_alpha"])],
        edgecolors=[st["marker_edge"]],
        marker=st["peak_symbol"],
        linewidths=0.45,
        zorder=4.4,
    )
    ax.scatter(
        [float(lm_x[2])],
        [float(lm_y[2])],
        s=9.5,
        facecolors=[st["ahp_color"]],
        edgecolors=[st["marker_edge"]],
        marker=st["ahp_symbol"],
        linewidths=0.45,
        zorder=4.3,
    )
    ax.text(
        float(lm_x[2]),
        float(lm_y[2]) - 0.52,
        "AHP",
        fontsize=3.25 * fs,
        fontweight="bold",
        color=darken_hex_for_label(st["ahp_color"]),
        ha="center",
        va="top",
        zorder=4,
    )

    px0_2, px1_2, py0_2, py1_2 = x_right + 8.85, x_right + tw - 0.95, y_top + 2.75, y_top + th - 2.45
    dv_min, dv_max = float(np.min(dv_ap)) * 1.12, float(np.max(dv_ap)) * 1.06
    pp_x, pp_y = _map_xy(v_ap, dv_ap, px0_2, px1_2, py0_2, py1_2, vmin_a, vmax_a, dv_min, dv_max)
    _, zero_dv_y = _map_xy([0.0], [0.0], px0_2, px1_2, py0_2, py1_2, vmin_a, vmax_a, dv_min, dv_max)

    ax.plot(
        [px0_2 - 0.2, px1_2 + 0.2],
        [float(zero_dv_y[0]), float(zero_dv_y[0])],
        color=HAIRLINE,
        linewidth=0.5,
        zorder=2.8,
    )
    ax.plot([px0_2, px0_2], [py0_2 - 0.15, py1_2 + 0.1], color=HAIRLINE, linewidth=0.5, zorder=2.8)
    ax.plot(pp_x, pp_y, color=st["phase_loop_color"], linewidth=0.88, zorder=3.6)

    imax = lm_ap["idx_max_dv"]
    thr_pp_x, thr_pp_y = _map_xy(
        [lm_ap["v_thr"]], [lm_ap["dv_thr"]], px0_2, px1_2, py0_2, py1_2, vmin_a, vmax_a, dv_min, dv_max
    )
    ax.scatter(
        [float(thr_pp_x[0])],
        [float(thr_pp_y[0])],
        s=9.0,
        facecolors=[st["phase_thr_color"]],
        edgecolors=[st["popup_edge_color"]],
        marker="o",
        linewidths=0.45,
        zorder=4.3,
    )
    ax.scatter(
        [float(pp_x[imax])],
        [float(pp_y[imax])],
        s=9.5,
        facecolors=[st["phase_max_color"]],
        edgecolors=[st["popup_edge_color"]],
        marker="D",
        linewidths=0.45,
        zorder=4.3,
    )
    ax.text(
        0.5 * (px0_2 + px1_2),
        y_top + 1.25,
        "dV/dt vs Vm",
        fontsize=3.4 * fs,
        fontstyle="italic",
        color=MUTED,
        ha="center",
        zorder=4,
    )


def _draw_synaptic_and_evoked_tiles(
    ax, x_left: float, x_right: float, y_bot: float, tw: float, th: float, fs: float
) -> None:
    """Draw bottom row of biophysical tiles: sPSC detection/decay fit and Opto paired-pulse facilitation."""
    # Tile 3: Spontaneous Synaptic Events
    _card(ax, x_left, y_bot, tw, th, fc="white", ec=HAIRLINE, lw=0.55, r=0.20, zorder=2.4)
    ax.text(
        x_left + tw / 2.0,
        y_bot + th - 1.25,
        "Synaptic Events (sPSC)",
        fontsize=4.25 * fs,
        fontweight="bold",
        color=INK,
        ha="center",
        va="center",
        zorder=4,
    )

    t_s = np.linspace(0.0, 0.12, 360)
    rng_s = np.random.default_rng(33)
    noise_s = rng_s.normal(0.0, 1.35, t_s.size)
    rms_s = float(np.std(noise_s))
    spsc = noise_s.copy()
    events = [(0.012, 34.0, 0.0007, 0.0065), (0.045, 23.0, 0.0007, 0.0060), (0.074, 42.0, 0.0007, 0.0085)]
    for t_on, g_amp, tr_r, tr_d in events:
        dt_s = np.maximum(t_s - t_on, 0.0)
        tpk_a = (tr_r * tr_d / (tr_d - tr_r)) * np.log(tr_d / tr_r)
        norm = float(np.exp(-tpk_a / tr_d) - np.exp(-tpk_a / tr_r))
        spsc += np.where(t_s >= t_on, -g_amp * (np.exp(-dt_s / tr_d) - np.exp(-dt_s / tr_r)) / norm, 0.0)

    sx0_3, sx1_3, sy0_3, sy1_3 = x_left + 1.0, x_left + tw - 1.0, y_bot + 2.7, y_bot + th - 2.5
    smin, smax = float(np.min(spsc)) - 3.5, 6.5
    pk_indices = [
        int(
            np.where((t_s >= t_on) & (t_s <= t_on + 0.012))[0][
                int(np.argmin(spsc[(t_s >= t_on) & (t_s <= t_on + 0.012)]))
            ]
        )
        for t_on, _, _, _ in events
    ]

    i3 = pk_indices[2]
    t3_pk, v3_pk = float(t_s[i3]), float(spsc[i3])
    dec_mask = (t_s >= t3_pk) & (t_s <= t3_pk + 0.034)

    def psc_decay(ts, tau_d_fit):
        return v3_pk * np.exp(-(ts - t3_pk) / tau_d_fit)

    popt_d, _ = curve_fit(psc_decay, t_s[dec_mask], spsc[dec_mask], p0=[0.008])
    v_dec_fit = psc_decay(t_s[dec_mask], *popt_d)

    tr_sx, tr_sy = _map_xy(t_s, spsc, sx0_3, sx1_3, sy0_3, sy1_3, 0.0, 0.12, smin, smax)
    _, base_sy = _map_xy([0.0], [0.0], sx0_3, sx1_3, sy0_3, sy1_3, 0.0, 0.12, smin, smax)
    _, thr_sy = _map_xy([0.0], [-4.5 * rms_s], sx0_3, sx1_3, sy0_3, sy1_3, 0.0, 0.12, smin, smax)
    pks_mx, pks_my = _map_xy(t_s[pk_indices], spsc[pk_indices], sx0_3, sx1_3, sy0_3, sy1_3, 0.0, 0.12, smin, smax)
    dec_mx, dec_my = _map_xy(t_s[dec_mask], v_dec_fit, sx0_3, sx1_3, sy0_3, sy1_3, 0.0, 0.12, smin, smax)

    import matplotlib.colors as mcolors

    st = resolve_live_software_plot_styles()
    ax.plot(
        [sx0_3, sx1_3],
        [float(base_sy[0]), float(base_sy[0])],
        color=st["baseline_overlay_color"],
        linestyle="--",
        linewidth=0.55,
        zorder=2.8,
    )
    ax.plot(
        [sx0_3, sx1_3],
        [float(thr_sy[0]), float(thr_sy[0])],
        color=st["hv_line_color"],
        alpha=st["hv_line_alpha"],
        linestyle="--",
        linewidth=0.55,
        zorder=3.0,
    )
    ax.text(
        sx0_3 + (sx1_3 - sx0_3) * 0.28,
        float(thr_sy[0]) - 1.25,
        "thr",
        fontsize=3.3 * fs,
        fontweight="bold",
        color=darken_hex_for_label(st["hv_line_color"]),
        ha="center",
        zorder=4,
    )
    ax.plot(tr_sx, tr_sy, color=st["single_trial_color"], linewidth=0.75, zorder=3.4)
    ax.plot(dec_mx, dec_my, color=st["event_fit_color"], linewidth=1.20, zorder=3.9)
    ax.scatter(
        pks_mx,
        pks_my,
        s=10.5,
        facecolors=[mcolors.to_rgba(st["peak_color"], st["peak_alpha"])],
        edgecolors=[st["marker_edge"]],
        marker=st["event_marker_symbol"],
        linewidths=0.45,
        zorder=4.2,
    )
    ax.text(
        float(dec_mx[len(dec_mx) // 2]) + 0.85,
        float(dec_my[len(dec_my) // 2]) - 1.4,
        r"$\tau_{\mathrm{dec}}$",
        fontsize=3.55 * fs,
        fontweight="bold",
        color=darken_hex_for_label(st["event_fit_color"]),
        zorder=4,
    )
    ax.text(
        x_left + tw - 1.0,
        y_bot + 1.45,
        "template & decay fit",
        fontsize=3.4 * fs,
        fontstyle="italic",
        color=MUTED,
        ha="right",
        zorder=4,
    )

    # Tile 4: Evoked & Opto Paired-Pulse Facilitation
    _card(ax, x_right, y_bot, tw, th, fc="white", ec=HAIRLINE, lw=0.55, r=0.20, zorder=2.4)
    ax.text(
        x_right + tw / 2.0,
        y_bot + th - 1.25,
        "Evoked & Opto (PPR)",
        fontsize=4.25 * fs,
        fontweight="bold",
        color=INK,
        ha="center",
        va="center",
        zorder=4,
    )

    t_e = np.linspace(0.0, 0.10, 300)
    st1, st2, pw_opt, lat, tr_e, td_e = 0.016, 0.052, 0.003, 0.0025, 0.0022, 0.019
    tpk_off = (tr_e * td_e / (td_e - tr_e)) * np.log(td_e / tr_e)
    enorm = float(np.exp(-tpk_off / td_e) - np.exp(-tpk_off / tr_e))
    d1, d2 = np.maximum(t_e - (st1 + lat), 0.0), np.maximum(t_e - (st2 + lat), 0.0)
    e1 = np.where(t_e >= st1 + lat, 1.0 * (np.exp(-d1 / td_e) - np.exp(-d1 / tr_e)) / enorm, 0.0)
    e2 = np.where(t_e >= st2 + lat, 1.62 * (np.exp(-d2 / td_e) - np.exp(-d2 / tr_e)) / enorm, 0.0)
    evk_mean = e1 + e2

    ex0_4, ex1_4, ey0_4, ey1_4, emin, emax = (
        x_right + 1.0,
        x_right + tw - 1.0,
        y_bot + 2.9,
        y_bot + th - 2.5,
        -0.12,
        2.05,
    )
    for st_i in (st1, st2):
        bx_p, _ = _map_xy([st_i, st_i + pw_opt], [0.0, 0.0], ex0_4, ex1_4, ey0_4, ey1_4, 0.0, 0.10, emin, emax)
        ax.add_patch(
            Rectangle(
                (float(bx_p[0]), y_bot + 2.7),
                float(bx_p[1] - bx_p[0]),
                (th - 5.1),
                facecolor="#B9E0FA",
                alpha=0.85,
                zorder=2.6,
            )
        )

    ttl_v = np.where(((t_e >= st1) & (t_e <= st1 + pw_opt)) | ((t_e >= st2) & (t_e <= st2 + pw_opt)), 1.0, 0.0)
    ttl_x, _ = _map_xy(t_e, ttl_v, ex0_4, ex1_4, y_bot + 1.15, y_bot + 1.95, 0.0, 0.10, 0.0, 1.0)
    ax.plot(ttl_x, y_bot + 1.15 + 0.75 * ttl_v, color=st["selection_window_color"], linewidth=0.6, zorder=3.3)

    for sc_tr in (0.83, 1.15):
        tx_i, ty_i = _map_xy(t_e, evk_mean * sc_tr, ex0_4, ex1_4, ey0_4, ey1_4, 0.0, 0.10, emin, emax)
        ax.plot(tx_i, ty_i, color=st["single_trial_color"], alpha=0.25, linewidth=0.5, zorder=2.9)

    _, ezero_y = _map_xy([0.0], [0.0], ex0_4, ex1_4, ey0_4, ey1_4, 0.0, 0.10, emin, emax)
    ax.plot(
        [ex0_4, ex1_4],
        [float(ezero_y[0]), float(ezero_y[0])],
        color=st["baseline_overlay_color"],
        linestyle="--",
        linewidth=0.5,
        zorder=2.8,
    )
    mx_e, my_e = _map_xy(t_e, evk_mean, ex0_4, ex1_4, ey0_4, ey1_4, 0.0, 0.10, emin, emax)
    ax.plot(mx_e, my_e, color=st["single_trial_color"], linewidth=0.95, zorder=3.6)

    m_tail = t_e >= st2 + lat
    tail_x, tail_y = _map_xy(t_e[m_tail], e1[m_tail], ex0_4, ex1_4, ey0_4, ey1_4, 0.0, 0.10, emin, emax)
    ax.plot(tail_x, tail_y, color=st["event_fit_color"], linestyle="--", linewidth=0.80, zorder=3.8)

    idx_p1, idx_p2 = int(np.argmax(e1)), int(np.argmax(evk_mean))
    p1_x, p1_y, p2_x, p2_y = float(mx_e[idx_p1]), float(my_e[idx_p1]), float(mx_e[idx_p2]), float(my_e[idx_p2])
    _, p2_base_y = _map_xy([t_e[idx_p2]], [e1[idx_p2]], ex0_4, ex1_4, ey0_4, ey1_4, 0.0, 0.10, emin, emax)
    ax.scatter(
        [p1_x, p2_x],
        [p1_y, p2_y],
        s=9.5,
        facecolors=[mcolors.to_rgba(st["peak_color"], st["peak_alpha"])],
        edgecolors=[st["marker_edge"]],
        marker=st["ppr_marker_symbol"],
        linewidths=0.45,
        zorder=4.2,
    )

    _arrow(ax, (p1_x, float(ezero_y[0])), (p1_x, p1_y), color=CHARCOAL, lw=0.55, both=True, ms=3.2)
    _arrow(ax, (p2_x, float(p2_base_y[0])), (p2_x, p2_y), color=st["event_fit_color"], lw=0.6, both=True, ms=3.2)
    ax.text(
        p1_x + 0.4,
        p1_y + 0.35,
        "A1",
        fontsize=3.4 * fs,
        fontweight="bold",
        color=CHARCOAL,
        ha="left",
        va="bottom",
        zorder=4,
    )
    ax.text(
        p2_x + 0.45,
        p2_y + 0.2,
        "A2",
        fontsize=3.4 * fs,
        fontweight="bold",
        color=darken_hex_for_label(st["event_fit_color"]),
        ha="left",
        va="bottom",
        zorder=4,
    )
    ax.text(
        x_right + tw - 0.9,
        y_bot + th - 4.8,
        "A2 / A1",
        fontsize=3.35 * fs,
        fontstyle="italic",
        color=darken_hex_for_label(st["event_fit_color"]),
        ha="right",
        zorder=4,
    )


def _draw_excitability_and_ion_channel_tiles(
    ax, x_left: float, x_right: float, y_row: float, tw: float, th: float, fs: float
) -> None:
    """Draw 3rd row of biophysical tiles: Excitability (F-I & Bursts) and Ion Channels (Boltzmann G-V & h_inf)."""
    from synaptipy.core.analysis.ion_channels import boltzmann_activation, boltzmann_inactivation

    # Tile 5: Excitability (F-I Gain & Burst Brackets)
    _card(ax, x_left, y_row, tw, th, fc="white", ec=HAIRLINE, lw=0.55, r=0.20, zorder=2.4)
    ax.text(
        x_left + tw / 2.0,
        y_row + th - 1.25,
        "Excitability (F-I, Bursts)",
        fontsize=4.2 * fs,
        fontweight="bold",
        color=INK,
        ha="center",
        va="center",
        zorder=4,
    )

    i_steps = np.array([-40.0, 0.0, 40.0, 80.0, 120.0, 160.0, 200.0])
    f_hz = np.array([0.0, 0.0, 0.0, 8.5, 19.0, 29.2, 38.5])
    fx0, fx1, fy0, fy1 = x_left + 1.2, x_left + tw - 1.2, y_row + 2.6, y_row + th - 2.6
    ax.plot([fx0, fx1], [fy0, fy0], color=HAIRLINE, linewidth=0.5, zorder=2.8)
    ax.plot([fx0, fx0], [fy0, fy1], color=HAIRLINE, linewidth=0.5, zorder=2.8)

    i_fit = np.linspace(48.0, 205.0, 80)
    slope_fi, ic_fi = np.polyfit(i_steps[3:], f_hz[3:], 1)
    f_fit = np.maximum(0.0, slope_fi * i_fit + ic_fi)
    mx_fi_l, my_fi_l = _map_xy(i_fit, f_fit, fx0, fx1, fy0, fy1, -50.0, 215.0, -2.0, 44.0)
    mx_fi_p, my_fi_p = _map_xy(i_steps, f_hz, fx0, fx1, fy0, fy1, -50.0, 215.0, -2.0, 44.0)
    rheo_x, rheo_y = _map_xy([-ic_fi / slope_fi], [0.0], fx0, fx1, fy0, fy1, -50.0, 215.0, -2.0, 44.0)

    st = resolve_live_software_plot_styles()
    ax.plot(mx_fi_l, my_fi_l, color=st["popup_fit_color"], linestyle="--", linewidth=0.95, zorder=3.4)
    ax.scatter(
        mx_fi_p,
        my_fi_p,
        s=8.5,
        facecolor=st["popup_scatter_color"],
        edgecolor=st["popup_edge_color"],
        linewidth=0.55,
        zorder=4.0,
    )
    ax.scatter(rheo_x, rheo_y, s=11.0, color=st["popup_fit_color"], zorder=4.2)
    ax.text(
        float(rheo_x[0]),
        fy0 - 1.15,
        "rheobase",
        fontsize=3.2 * fs,
        fontstyle="italic",
        color=darken_hex_for_label(st["popup_fit_color"]),
        ha="center",
        zorder=4,
    )
    ax.text(
        fx1 - 0.2,
        fy0 + 1.4,
        "dF / dI",
        fontsize=3.35 * fs,
        fontweight="bold",
        color=darken_hex_for_label(st["popup_scatter_color"]),
        ha="right",
        zorder=4,
    )

    # Tile 6: Ion Channels (live ion_inactivation popup_xy extra_series & fill_between styles)
    _card(ax, x_right, y_row, tw, th, fc="white", ec=HAIRLINE, lw=0.55, r=0.20, zorder=2.4)
    ax.text(
        x_right + tw / 2.0,
        y_row + th - 1.25,
        r"Ion Channels ($G$–$V$, $h_\infty$)",
        fontsize=4.2 * fs,
        fontweight="bold",
        color=INK,
        ha="center",
        va="center",
        zorder=4,
    )

    v_grid = np.linspace(-95.0, 25.0, 240)
    m_curve = boltzmann_activation(v_grid, 1.0, -28.0, 7.5)
    h_curve = boltzmann_inactivation(v_grid, -54.0, 6.2, 0.04)
    win_curve = m_curve * h_curve

    ix0, ix1, iy0, iy1 = x_right + 1.1, x_right + tw - 1.1, y_row + 2.6, y_row + th - 2.6
    ax.plot([ix0, ix1], [iy0, iy0], color=HAIRLINE, linewidth=0.5, zorder=2.8)
    mx_v, my_m = _map_xy(v_grid, m_curve, ix0, ix1, iy0, iy1, -95.0, 25.0, 0.0, 1.06)
    _, my_h = _map_xy(v_grid, h_curve, ix0, ix1, iy0, iy1, -95.0, 25.0, 0.0, 1.06)
    _, my_w = _map_xy(v_grid, win_curve * 2.4, ix0, ix1, iy0, iy1, -95.0, 25.0, 0.0, 1.06)
    _, my_z = _map_xy(v_grid, np.zeros_like(v_grid), ix0, ix1, iy0, iy1, -95.0, 25.0, 0.0, 1.06)

    poly_pts = np.vstack([np.column_stack([mx_v, my_w]), np.column_stack([mx_v[::-1], my_z[::-1]])])
    ax.add_patch(Polygon(poly_pts, closed=True, facecolor=st["ion_win_fill_rgba"], edgecolor="none", zorder=2.9))
    ax.plot(mx_v, my_w, color=st["ion_win_color"], linewidth=0.75, zorder=3.3)
    ax.plot(mx_v, my_h, color=st["popup_fit_color"], linewidth=0.90, zorder=3.5)
    ax.plot(mx_v, my_m, color=st["ion_act_color"], linewidth=0.95, linestyle="--", zorder=3.6)

    v_pts = np.linspace(-80.0, 10.0, 7)
    g_pts = boltzmann_activation(v_pts, 1.0, -28.0, 7.5)
    px_g, py_g = _map_xy(v_pts, g_pts, ix0, ix1, iy0, iy1, -95.0, 25.0, 0.0, 1.06)
    v50_x, v50_y = _map_xy([-28.0], [0.5], ix0, ix1, iy0, iy1, -95.0, 25.0, 0.0, 1.06)
    ax.scatter(
        px_g,
        py_g,
        s=7.0,
        facecolor=st["popup_scatter_color"],
        edgecolor=st["popup_edge_color"],
        linewidth=0.5,
        zorder=3.9,
    )
    ax.scatter(
        v50_x, v50_y, s=10.5, color=st["ion_win_color"], edgecolor=st["popup_edge_color"], linewidth=0.45, zorder=4.2
    )

    ax.text(
        ix0 + 0.35,
        iy1 - 2.65,
        r"$h_\infty$",
        fontsize=3.35 * fs,
        fontweight="bold",
        color=darken_hex_for_label(st["popup_fit_color"]),
        zorder=4,
    )
    ax.text(
        ix1 - 0.25,
        iy1 - 3.35,
        r"$G/G_{\max}$",
        fontsize=3.2 * fs,
        fontweight="bold",
        color=darken_hex_for_label(st["ion_act_color"]),
        ha="right",
        zorder=4,
    )
    ax.text(
        float(v50_x[0]) + 0.65,
        float(v50_y[0]) - 0.45,
        r"$V_{1/2}$",
        fontsize=3.25 * fs,
        fontweight="bold",
        color=darken_hex_for_label(st["ion_win_color"]),
        va="top",
        zorder=4,
    )
    ax.text(
        x_right + tw / 2.0,
        y_row + 1.15,
        "Boltzmann, GHK & unitary",
        fontsize=3.25 * fs,
        fontstyle="italic",
        color=MUTED,
        ha="center",
        zorder=4,
    )


def _draw_center_column(
    ax, t_ap: np.ndarray, v_ap: np.ndarray, dv_ap: np.ndarray, lm_ap: Dict[str, Any], fs: float
) -> None:
    """Column 2: SynaptiPy Analytical Core (DSP, 3x2 Biophysical Grid, @AnalysisRegistry) on pure white."""
    x0, y0, w, h = 25.6, 2.6, 36.2, 66.8
    _card(ax, x0, y0, w, h, fc="white", ec="#94A3B8", lw=0.65, r=0.25, zorder=1, clip_on=False)
    ax.text(
        x0 + w / 2.0,
        66.8,
        "SynaptiPy Analytical Core",
        fontsize=6.15 * fs,
        fontweight="bold",
        color=INK,
        ha="center",
        va="center",
    )

    _draw_dsp_strip(ax, fs, y_base=54.4)

    tw, th, gx, gy = 16.1, 12.2, 1.2, 1.05
    x_left, x_right = 27.0, 27.0 + tw + gx
    y_r3 = 14.5
    y_r2 = y_r3 + th + gy
    y_r1 = y_r2 + th + gy
    _draw_passive_and_spike_tiles(ax, x_left, x_right, y_r1, tw, th, t_ap, v_ap, dv_ap, lm_ap, fs)
    _draw_synaptic_and_evoked_tiles(ax, x_left, x_right, y_r2, tw, th, fs)
    _draw_excitability_and_ion_channel_tiles(ax, x_left, x_right, y_r3, tw, th, fs)

    _card(ax, 27.0, 4.2, 33.4, 9.4, fc="white", ec="#94A3B8", lw=0.58, r=0.20, zorder=2.5)
    ax.text(
        43.7,
        11.9,
        "@AnalysisRegistry Extensibility",
        fontsize=4.55 * fs,
        fontweight="bold",
        color=INK,
        ha="center",
        va="center",
        zorder=4,
    )

    _card(ax, 28.1, 5.2, 10.6, 5.1, fc="white", ec=HAIRLINE, lw=0.50, r=0.16, zorder=3)
    ax.text(
        33.4,
        8.2,
        "@register(...)",
        fontsize=3.8 * fs,
        family="monospace",
        fontweight="bold",
        color=INK,
        ha="center",
        va="center",
        zorder=4,
    )
    ax.text(
        33.4,
        6.3,
        "inputs & overlays",
        fontsize=3.55 * fs,
        fontstyle="italic",
        color=MUTED,
        ha="center",
        va="center",
        zorder=4,
    )

    _arrow(ax, (39.0, 7.75), (41.0, 7.75), color=CHARCOAL, lw=0.70, ms=4.6)

    _card(ax, 41.3, 5.2, 18.0, 5.1, fc="white", ec=HAIRLINE, lw=0.50, r=0.16, zorder=3)
    ax.add_patch(Rectangle((42.1, 7.5), 6.2, 1.9, facecolor="white", edgecolor="#94A3B8", linewidth=0.45, zorder=3.4))
    ax.plot([46.9, 46.9], [7.5, 9.4], color=HAIRLINE, linewidth=0.45, zorder=3.5)
    ax.plot([46.9, 48.3], [8.45, 8.45], color=HAIRLINE, linewidth=0.4, zorder=3.5)
    ax.add_patch(Polygon([(47.35, 8.75), (47.85, 8.75), (47.6, 9.15)], facecolor=CHARCOAL, zorder=3.8))
    ax.add_patch(Polygon([(47.35, 8.15), (47.85, 8.15), (47.6, 7.75)], facecolor=CHARCOAL, zorder=3.8))
    ax.text(42.5, 8.45, "0.05 s", fontsize=3.5 * fs, family="monospace", color=INK, va="center", zorder=4)
    ax.add_patch(Rectangle((49.4, 7.6), 1.65, 1.65, facecolor="white", edgecolor=CHARCOAL, linewidth=0.50, zorder=3.5))
    _vector_check(ax, 50.22, 8.42, 0.9, color=CHARCOAL, lw=0.75, zorder=4)
    ax.text(51.6, 8.45, "Auto-GUI", fontsize=3.75 * fs, fontweight="bold", color=INK, va="center", zorder=4)
    ax.text(
        50.3,
        6.15,
        "+ Headless Batch & MCP",
        fontsize=3.5 * fs,
        fontstyle="italic",
        color=MUTED,
        ha="center",
        va="center",
        zorder=4,
    )


def _draw_gui_mode_box(
    ax, x0: float, w: float, t_abf: np.ndarray, v_spk: np.ndarray, v_hyp: np.ndarray, v_sub: np.ndarray, fs: float
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Draw top card of Column 3: Interactive GUI Mode miniature workspace on pure white."""
    ys = 7.0
    _card(ax, x0, 37.8 + ys, w, 24.6, fc="white", ec="#94A3B8", lw=0.65, r=0.25, zorder=1, clip_on=False)
    ax.text(
        x0 + w / 2.0,
        59.8 + ys,
        "Interactive GUI Mode",
        fontsize=6.1 * fs,
        fontweight="bold",
        color=INK,
        ha="center",
        va="center",
    )

    wx, wy, ww, wh, tab_h = 66.4, 39.2 + ys, 31.4, 17.2, 2.2
    _card(ax, wx, wy, ww, wh - tab_h + 0.3, fc="white", ec=CHARCOAL, lw=0.60, r=0.20, zorder=2.3)

    for tx_i, tw_i, tlbl, act in (
        (wx, 7.6, "Explorer", False),
        (wx + 7.6, 8.2, "Analyser", True),
        (wx + 15.8, 7.8, "Exporter", False),
    ):
        ax.add_patch(
            Rectangle(
                (tx_i, wy + wh - tab_h),
                tw_i,
                tab_h,
                facecolor="white",
                edgecolor=CHARCOAL if act else HAIRLINE,
                linewidth=0.5,
                zorder=2.6,
            )
        )
        if act:
            ax.plot(
                [tx_i + 0.15, tx_i + tw_i - 0.15],
                [wy + wh - tab_h, wy + wh - tab_h],
                color="white",
                linewidth=1.0,
                zorder=2.9,
            )
            ax.plot([tx_i, tx_i + tw_i], [wy + wh, wy + wh], color=INK, linewidth=1.1, zorder=3.0)
        ax.text(
            tx_i + tw_i / 2.0,
            wy + wh - tab_h / 2.0,
            tlbl,
            fontsize=3.9 * fs,
            fontweight="bold" if act else "normal",
            color=INK if act else MUTED,
            ha="center",
            va="center",
            zorder=3.2,
        )

    ax.add_patch(
        Rectangle(
            (wx + 0.6, wy + 0.6),
            9.2,
            wh - tab_h - 1.2,
            facecolor="white",
            edgecolor=HAIRLINE,
            linewidth=0.45,
            zorder=2.5,
        )
    )
    for sy_i, sv_txt in ((51.6 + ys, "20 V/s"), (49.1 + ys, "2.0 ms")):
        ax.add_patch(
            Rectangle((wx + 1.2, sy_i), 8.0, 1.9, facecolor="white", edgecolor="#94A3B8", linewidth=0.45, zorder=2.8)
        )
        ax.plot([wx + 7.7, wx + 7.7], [sy_i, sy_i + 1.9], color=HAIRLINE, linewidth=0.4, zorder=2.9)
        ax.plot([wx + 7.7, wx + 9.2], [sy_i + 0.95, sy_i + 0.95], color=HAIRLINE, linewidth=0.35, zorder=2.9)
        ax.add_patch(
            Polygon(
                [(wx + 8.2, sy_i + 1.22), (wx + 8.7, sy_i + 1.22), (wx + 8.45, sy_i + 1.62)],
                facecolor=CHARCOAL,
                zorder=3.2,
            )
        )
        ax.add_patch(
            Polygon(
                [(wx + 8.2, sy_i + 0.68), (wx + 8.7, sy_i + 0.68), (wx + 8.45, sy_i + 0.28)],
                facecolor=CHARCOAL,
                zorder=3.2,
            )
        )
        ax.text(
            wx + 1.6, sy_i + 0.95, sv_txt, fontsize=3.5 * fs, family="monospace", color=INK, va="center", zorder=3.2
        )

    for qy, qlbl, keep in ((46.2 + ys, "Swp 17", True), (43.8 + ys, "Swp 18", True), (41.4 + ys, "Swp 19", False)):
        col_q = SAGE if keep else CORAL
        ax.add_patch(
            Rectangle(
                (wx + 1.2, qy),
                1.5,
                1.5,
                facecolor="white",
                edgecolor=col_q,
                linewidth=0.48,
                zorder=2.9,
            )
        )
        if keep:
            _vector_check(ax, wx + 1.95, qy + 0.75, 0.85, color=SAGE, lw=0.7, zorder=3.5)
        else:
            _vector_cross(ax, wx + 1.95, qy + 0.75, 0.85, color=CORAL, lw=0.65, zorder=3.5)
        ax.text(
            wx + 3.2,
            qy + 0.75,
            qlbl,
            fontsize=3.55 * fs,
            family="monospace",
            color=CHARCOAL if keep else CORAL,
            va="center",
            zorder=3.5,
        )

    px, py, pw, ph = wx + 10.4, wy + 0.8, 20.3, wh - tab_h - 1.6
    ax.add_patch(Rectangle((px, py), pw, ph, facecolor="white", edgecolor=HAIRLINE, linewidth=0.45, zorder=2.5))
    for gx_i in np.linspace(px + 3.4, px + pw - 2.4, 4):
        ax.plot([gx_i, gx_i], [py + 0.2, py + ph - 0.2], color="#F1F5F9", linewidth=0.4, zorder=2.55)
    for gy_i in np.linspace(py + 2.6, py + ph - 2.4, 3):
        ax.plot([px + 0.2, px + pw - 0.2], [gy_i, gy_i], color="#F1F5F9", linewidth=0.4, zorder=2.55)

    import matplotlib.colors as mcolors

    st = resolve_live_software_plot_styles()
    m_gui = t_abf <= 0.43
    tg_r, v_spk_r, v_hyp_r, v_sub_r = t_abf[m_gui][::3], v_spk[m_gui][::3], v_hyp[m_gui][::3], v_sub[m_gui][::3]
    v_bad_r = v_sub_r + 14.5 - 3.5 * np.sin(2 * np.pi * 2.2 * tg_r)
    vmin_g, vmax_g = -86.0, 48.0
    gx0_p, gx1_p, gy0_p, gy1_p = px + 0.9, px + pw - 0.9, py + 1.0, py + ph - 1.2

    reg_x, _ = _map_xy([0.0, 0.055], [0.0, 0.0], gx0_p, gx1_p, gy0_p, gy1_p, 0.0, 0.43, vmin_g, vmax_g)
    rx0, rx1 = float(reg_x[0]), float(reg_x[1])
    ax.add_patch(
        Rectangle(
            (rx0, py + 0.5),
            rx1 - rx0,
            ph - 1.4,
            facecolor=st["interactive_region_color"],
            alpha=0.13,
            edgecolor="none",
            zorder=2.6,
        )
    )
    for rx in (rx0, rx1):
        ax.plot(
            [rx, rx],
            [py + 0.5, py + ph - 0.9],
            color=st["interactive_region_color"],
            linestyle="--",
            linewidth=0.6,
            zorder=3.3,
        )
        ax.add_patch(
            Circle(
                (rx, py + ph * 0.48),
                radius=0.30,
                facecolor="white",
                edgecolor=st["interactive_region_color"],
                linewidth=0.6,
                zorder=3.8,
            )
        )

    for v_bg_i in (v_hyp_r, v_sub_r):
        bx_g, by_g = _map_xy(tg_r, v_bg_i, gx0_p, gx1_p, gy0_p, gy1_p, 0.0, 0.43, vmin_g, vmax_g)
        ax.plot(bx_g, by_g, color=st["single_trial_color"], alpha=0.30, linewidth=0.52, zorder=2.8)

    bad_x, bad_y = _map_xy(tg_r, v_bad_r, gx0_p, gx1_p, gy0_p, gy1_p, 0.0, 0.43, vmin_g, vmax_g)
    ax.plot(bad_x, bad_y, color=CORAL_MID, linestyle="--", linewidth=0.50, zorder=2.9)

    _, hthr_y = _map_xy([0.0], [-20.0], gx0_p, gx1_p, gy0_p, gy1_p, 0.0, 0.43, vmin_g, vmax_g)
    ax.plot(
        [gx0_p, gx1_p],
        [float(hthr_y[0]), float(hthr_y[0])],
        color=st["spike_hline_color"],
        alpha=st["hv_line_alpha"],
        linestyle=st["spike_hline_ls"],
        linewidth=0.5,
        zorder=3.1,
    )

    spk_x, spk_y = _map_xy(tg_r, v_spk_r, gx0_p, gx1_p, gy0_p, gy1_p, 0.0, 0.43, vmin_g, vmax_g)
    ax.plot(spk_x, spk_y, color=st["single_trial_color"], linewidth=0.72, zorder=3.4)
    spk_hi = np.where(v_spk_r > -48.0, spk_y, np.nan)
    ax.plot(spk_x, spk_hi, color=st["trace_overlay_color"], alpha=st["trace_overlay_alpha"], linewidth=0.95, zorder=3.5)

    t_fg, v_fg = t_abf[m_gui], v_spk[m_gui]
    pk_idx_g = np.where((v_fg[1:-1] > v_fg[:-2]) & (v_fg[1:-1] >= v_fg[2:]) & (v_fg[1:-1] > 10.0))[0] + 1
    pk_gx, pk_gy = _map_xy(t_fg[pk_idx_g], v_fg[pk_idx_g], gx0_p, gx1_p, gy0_p, gy1_p, 0.0, 0.43, vmin_g, vmax_g)
    ax.scatter(
        pk_gx,
        pk_gy,
        s=5.0,
        facecolors=[mcolors.to_rgba(st["peak_color"], st["peak_alpha"])],
        edgecolors=[st["marker_edge"]],
        marker=st["peak_symbol"],
        linewidths=0.35,
        zorder=4.0,
    )

    _cursor_pointer(ax, rx1 + 0.15, py + ph * 0.45, s=0.65, zorder=5.2)
    ax.plot([px + pw - 3.2, px + pw - 1.1], [py + 1.0, py + 1.0], color=CHARCOAL, linewidth=0.8, zorder=4)
    ax.plot([px + pw - 3.2, px + pw - 3.2], [py + 1.0, py + 2.6], color=CHARCOAL, linewidth=0.8, zorder=4)
    return tg_r, v_spk_r, v_hyp_r


def _draw_right_column(
    ax, t_abf: np.ndarray, v_spk: np.ndarray, v_hyp: np.ndarray, v_sub: np.ndarray, fs: float
) -> None:
    """Column 3: Interactive GUI Mode <-> pipeline.json <-> Parallel Headless Batch & FAIR Export on pure white."""
    x0, w, vmin_g, vmax_g = 65.0, 34.2, -86.0, 48.0
    tg_r, v_spk_r, v_hyp_r = _draw_gui_mode_box(ax, x0, w, t_abf, v_spk, v_hyp, v_sub, fs)

    _card(ax, 68.0, 32.0, 28.2, 7.2, fc="white", ec="#94A3B8", lw=0.60, r=0.22, zorder=2.8)
    jx, jy = 69.2, 33.2
    jdoc = Polygon(
        [(jx, jy), (jx + 3.6, jy), (jx + 3.6, jy + 3.9), (jx + 2.7, jy + 4.8), (jx, jy + 4.8)],
        closed=True,
        facecolor="white",
        edgecolor=CHARCOAL,
        linewidth=0.52,
        zorder=3.2,
    )
    ax.add_patch(jdoc)
    for k_sl, sl_pos in enumerate((0.68, 0.32, 0.55)):
        yy_sl = jy + 3.35 - k_sl * 1.05
        ax.plot([jx + 0.65, jx + 2.85], [yy_sl, yy_sl], color=CHARCOAL, linewidth=0.45, zorder=3.5)
        ax.add_patch(
            Circle(
                (jx + 0.65 + 2.20 * sl_pos, yy_sl),
                radius=0.22,
                facecolor="white",
                edgecolor=SLATE,
                linewidth=0.48,
                zorder=3.7,
            )
        )
    ax.text(
        74.0,
        36.8,
        "Saved settings",
        fontsize=4.9 * fs,
        fontweight="bold",
        color=INK,
        ha="left",
        va="center",
        zorder=4,
    )
    ax.text(
        74.0,
        34.1,
        "parameter preset  (GUI = Headless)",
        fontsize=3.85 * fs,
        fontstyle="italic",
        color=MUTED,
        ha="left",
        va="center",
        zorder=4,
    )

    _arrow(ax, (82.1, 44.5), (82.1, 39.6), color=CHARCOAL, lw=0.75, ms=5.0)
    ax.text(83.2, 42.1, "save", fontsize=3.8 * fs, fontstyle="italic", color=MUTED, va="center")
    _arrow(ax, (82.1, 31.7), (82.1, 28.4), color=CHARCOAL, lw=0.75, ms=5.0)
    ax.text(83.2, 30.1, "load", fontsize=3.8 * fs, fontstyle="italic", color=MUTED, va="center")

    _card(ax, x0, 2.6, w, 25.4, fc="white", ec="#94A3B8", lw=0.65, r=0.25, zorder=1, clip_on=False)
    ax.text(
        x0 + w / 2.0,
        26.1,
        "Headless Batch & Export",
        fontsize=5.95 * fs,
        fontweight="bold",
        color=INK,
        ha="center",
        va="center",
    )
    for rx_tag, rw_tag, r_lbl in (
        (66.8, 9.2, "Batch CLI"),
        (77.1, 9.8, "Python API"),
        (88.0, 9.6, "Local MCP"),
    ):
        _card(ax, rx_tag, 22.45, rw_tag, 1.65, fc="white", ec=HAIRLINE, lw=0.45, r=0.14, zorder=2.8)
        ax.text(
            rx_tag + rw_tag / 2.0,
            23.27,
            r_lbl,
            fontsize=3.25 * fs,
            fontweight="bold",
            color=CHARCOAL,
            ha="center",
            va="center",
            zorder=3.6,
        )

    for k, off in enumerate((1.1, 0.55, 0.0)):
        _card(
            ax,
            66.5 + off,
            4.2 + off,
            12.2,
            15.2,
            fc="white",
            ec="#94A3B8" if k == 2 else HAIRLINE,
            lw=0.55 if k == 2 else 0.42,
            r=0.20,
            zorder=2.4 + k * 0.2,
        )

    ax.text(
        72.6,
        17.8,
        "N cells × n sweeps",
        fontsize=3.9 * fs,
        fontweight="bold",
        color=INK,
        ha="center",
        va="center",
        zorder=4,
    )
    st_r = resolve_live_software_plot_styles()
    cb_x, cb_y = _map_xy(tg_r, v_spk_r, 67.3, 77.9, 12.1, 16.5, 0.0, 0.43, vmin_g, vmax_g)
    ch_x, ch_y = _map_xy(tg_r, v_hyp_r, 67.3, 77.9, 12.1, 16.5, 0.0, 0.43, vmin_g, vmax_g)
    ax.plot(ch_x, ch_y, color=st_r["single_trial_color"], alpha=0.38, linewidth=0.5, zorder=3.4)
    ax.plot(cb_x, cb_y, color=st_r["single_trial_color"], linewidth=0.65, zorder=3.6)

    for wy_b, fill_w in ((8.8, 7.6), (7.1, 8.8), (5.4, 6.2)):
        ax.add_patch(
            Rectangle((67.5, wy_b), 9.8, 1.05, facecolor="white", edgecolor=HAIRLINE, linewidth=0.4, zorder=3.5)
        )
        ax.add_patch(Rectangle((67.5, wy_b), fill_w, 1.05, facecolor=SLATE, edgecolor="none", zorder=3.7))
    ax.text(
        72.6, 10.4, "parallel CPU workers", fontsize=3.55 * fs, fontstyle="italic", color=MUTED, ha="center", zorder=4
    )

    _arrow(ax, (80.2, 14.8), (82.5, 16.4), color=CHARCOAL, lw=0.75, ms=5.0)
    _arrow(ax, (80.2, 10.0), (82.5, 8.4), color=CHARCOAL, lw=0.75, ms=5.0)

    tx, ty, tw_o, th_o = 82.8, 13.6, 15.0, 8.2
    _card(ax, tx, ty, tw_o, th_o, fc="white", ec=HAIRLINE, lw=0.55, r=0.20, zorder=2.8)
    ax.text(
        tx + tw_o / 2.0,
        ty + th_o - 1.0,
        "Tables & Traces",
        fontsize=4.05 * fs,
        fontweight="bold",
        color=INK,
        ha="center",
        va="center",
        zorder=4,
    )
    gx0, gx1, gy0, gy1 = tx + 0.75, tx + tw_o - 0.75, ty + 0.55, ty + th_o - 2.05
    ax.add_patch(
        Rectangle((gx0, gy0), gx1 - gx0, gy1 - gy0, facecolor="white", edgecolor=HAIRLINE, linewidth=0.42, zorder=3.0)
    )
    row_h = (gy1 - gy0) / 3.0
    for r_k in (1, 2):
        ry = gy0 + r_k * row_h
        ax.plot([gx0, gx1], [ry, ry], color=HAIRLINE, linewidth=0.4, zorder=3.1)
    c1_x, c2_x = gx0 + 4.55, gx0 + 8.35
    for cx_l in (c1_x, c2_x):
        ax.plot([cx_l, cx_l], [gy0, gy1], color=HAIRLINE, linewidth=0.4, zorder=3.1)
    for r_idx, (c0, c1, c2) in enumerate((("cell1", "18", "0.10"), ("cell2", "04", "0.08"), ("cell3", "12", "0.11"))):
        yy = gy1 - (r_idx + 0.5) * row_h
        ax.text(
            0.5 * (gx0 + c1_x),
            yy,
            c0,
            fontsize=3.40 * fs,
            family="monospace",
            color=MUTED,
            ha="center",
            va="center",
            zorder=4,
        )
        ax.text(
            0.5 * (c1_x + c2_x),
            yy,
            c1,
            fontsize=3.40 * fs,
            family="monospace",
            color=MUTED,
            ha="center",
            va="center",
            zorder=4,
        )
        ax.text(
            0.5 * (c2_x + gx1),
            yy,
            c2,
            fontsize=3.40 * fs,
            family="monospace",
            fontweight="bold",
            color=INK,
            ha="center",
            va="center",
            zorder=4,
        )

    nx, ny, nw_o, nh_o = 82.8, 4.2, 15.0, 8.0
    _card(ax, nx, ny, nw_o, nh_o, fc="white", ec=HAIRLINE, lw=0.55, r=0.20, zorder=2.8)
    ax.add_patch(
        Rectangle(
            (nx + 1.0, ny + nh_o - 1.65), 1.7, 1.0, facecolor="white", edgecolor=CHARCOAL, linewidth=0.45, zorder=3.5
        )
    )
    ax.add_patch(
        Ellipse(
            (nx + 1.85, ny + nh_o - 0.65), 1.7, 0.48, facecolor="white", edgecolor=CHARCOAL, linewidth=0.45, zorder=3.7
        )
    )
    ax.text(
        nx + 3.3,
        ny + nh_o - 1.1,
        "NWB 2.x & Provenance",
        fontsize=3.95 * fs,
        fontweight="bold",
        color=INK,
        va="center",
        zorder=4,
    )
    ax.plot([nx + 1.4, nx + 1.4, nx + 2.6], [ny + 4.8, ny + 3.6, ny + 3.6], color=CHARCOAL, linewidth=0.5, zorder=3.5)
    ax.plot([nx + 1.4, nx + 1.4, nx + 2.6], [ny + 3.6, ny + 1.5, ny + 1.5], color=CHARCOAL, linewidth=0.5, zorder=3.5)
    ax.text(
        nx + 2.9,
        ny + 3.6,
        "/acquisition",
        fontsize=3.55 * fs,
        family="monospace",
        color=CHARCOAL,
        va="center",
        zorder=4,
    )
    ax.text(
        nx + 2.9,
        ny + 1.5,
        "/processing",
        fontsize=3.55 * fs,
        family="monospace",
        fontweight="bold",
        color=SAGE,
        va="center",
        zorder=4,
    )
    sp_nx, sp_ny = _map_xy(tg_r, v_spk_r, nx + 10.6, nx + 14.2, ny + 2.9, ny + 4.6, 0.0, 0.43, vmin_g, vmax_g)
    ax.plot(sp_nx, sp_ny, color=st_r["single_trial_color"], linewidth=0.50, zorder=4)


PANEL_A_XLIM = (0.60, 99.20)
PANEL_A_YLIM = (2.60, 69.40)


def draw_panel_a(ax, font_scale: float = 1.0) -> None:
    """Draw Figure 1A on *ax* with real cortical waveforms and fitted biophysical landmarks."""
    t_abf, v_spk, v_hyp, v_sub = _load_real_cortical_recording()
    t_ap, v_ap, dv_ap, lm_ap = _extract_upsampled_real_ap(t_abf, v_spk)

    ax.set_xlim(*PANEL_A_XLIM)
    ax.set_ylim(*PANEL_A_YLIM)
    ax.set_aspect("equal")
    ax.axis("off")

    _draw_left_column(ax, t_abf, v_spk, v_hyp, v_sub, font_scale)
    _draw_center_column(ax, t_ap, v_ap, dv_ap, lm_ap, font_scale)
    _draw_right_column(ax, t_abf, v_spk, v_hyp, v_sub, font_scale)

    _arrow(ax, (23.5, 36.0), (25.3, 36.0), color=CHARCOAL, lw=0.95, ms=6.0)
    _arrow(ax, (62.1, 56.0), (64.7, 56.0), color=CHARCOAL, lw=0.90, both=True, ms=5.8)
    _arrow(ax, (62.1, 15.3), (64.7, 15.3), color=CHARCOAL, lw=0.90, ms=5.8)


def save_panel_a_svg(path=None) -> Path:
    """Save standalone vector SVG of Figure 1A sized exactly to eNeuro two-column width (6.93 in)."""
    if path is None:
        path = REPO_ROOT / "paper" / "figures" / "figure_01_panel_a.svg"
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    w_fig = 6.93
    pad_in = 0.05
    w_content = w_fig - 2.0 * pad_in
    ar_a = (PANEL_A_XLIM[1] - PANEL_A_XLIM[0]) / (PANEL_A_YLIM[1] - PANEL_A_YLIM[0])
    h_content = w_content / ar_a
    h_fig = h_content + 2.0 * pad_in
    with plt.rc_context(
        {
            "svg.fonttype": "none",
            "font.family": "sans-serif",
            "font.sans-serif": ["Arial", "Helvetica", "DejaVu Sans"],
        }
    ):
        fig = plt.figure(figsize=(w_fig, h_fig), facecolor="white")
        ax = fig.add_axes([pad_in / w_fig, pad_in / h_fig, w_content / w_fig, h_content / h_fig])
        draw_panel_a(ax, font_scale=1.12)
        fig.savefig(path, format="svg", facecolor="white")
        plt.close(fig)
    return path


if __name__ == "__main__":
    print(f"Saved {save_panel_a_svg()}")
