"""Programmatic generator for Extended Data Figure 1-1.

Renders a publication-grade vector scientific methodological illustration
(Nature Methods / eNeuro editorial illustration aesthetic) explaining how
SynaptiPy's @AnalysisRegistry decorator maps declarative parameter schemas
(`ui_params`, `plots`) into interactive Qt controls, synchronised plot
overlays, and shared headless batch execution via JSON serialisation.

Before rendering, the script programmatically registers a minimal plugin and
verifies widget synthesis (`ParameterWidgetGenerator`) and GUI-to-batch
numerical parity (`BatchAnalysisEngine`) against the live SynaptiPy codebase.
"""

import os
import sys
from pathlib import Path
from typing import Any, Dict, Tuple

import matplotlib
import numpy as np
from matplotlib.patches import Circle, Ellipse, FancyArrowPatch, FancyBboxPatch, Polygon, Rectangle

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

sys.path.append(str(Path(__file__).resolve().parent.parent))
from plot_utils import (  # noqa: E402
    ENEURO_TWO_COL_IN,
    PANEL_LABEL_SIZE,
    darken_hex_for_label,
    resolve_live_software_plot_styles,
    set_paper_styles,
)

REPO_ROOT = Path(__file__).resolve().parent.parent.parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))

from PySide6 import QtWidgets  # noqa: E402

QtWidgets.QMessageBox.information = lambda *a, **k: QtWidgets.QMessageBox.StandardButton.Ok
QtWidgets.QMessageBox.warning = lambda *a, **k: QtWidgets.QMessageBox.StandardButton.Ok
QtWidgets.QMessageBox.critical = lambda *a, **k: QtWidgets.QMessageBox.StandardButton.Ok

import synaptipy.core.analysis  # noqa: E402, F401
from synaptipy.application.gui.analysis_tabs.metadata_driven import MetadataDrivenAnalysisTab  # noqa: E402
from synaptipy.application.plugin_drafts.server import get_plugin_context  # noqa: E402
from synaptipy.application.plugin_drafts.worker import validate as validate_plugin_worker  # noqa: E402
from synaptipy.core.analysis.batch_engine import BatchAnalysisEngine  # noqa: E402
from synaptipy.core.analysis.registry import AnalysisRegistry  # noqa: E402
from synaptipy.infrastructure.file_readers.neo_adapter import NeoAdapter  # noqa: E402

# Muted 4-tone Nature Methods / eLife print-editorial scientific palette
INK = "#1E2630"
CHARCOAL = "#36414C"
MUTED = "#5E6B78"
GUTTER = "#94A3B2"
HAIRLINE = "#CFD8E2"
PANEL_MIST = "#F8FAFC"
SURFACE = "#F3F6FA"

# 1. Slate Blue: Declarative ui_params & generated GUI controls
SLATE = "#26547C"
SLATE_MID = "#5B88B2"
SLATE_SOFT = "#E7F0F8"

# 2. Warm Coral: Interactive plot overlays & 2-way region sync
CORAL = "#C04A3A"
CORAL_MID = "#DF8A7E"
CORAL_SOFT = "#FCEEEB"

# 3. Botanical Sage Teal: Pure-Python computational kernel (GUI == Batch)
SAGE = "#237467"
SAGE_MID = "#66A99E"
SAGE_SOFT = "#E5F4F1"

# 4. Warm Ochre: Multi-format recordings & structured FAIR exports
OCHRE = "#9E6B1E"
OCHRE_MID = "#CFA55A"
OCHRE_SOFT = "#FBF3E4"

_OFFSCREEN_WIDGET_KEEPALIVE: list = []


def verify_live_architecture_contract() -> None:
    """Programmatically verify @AnalysisRegistry widget synthesis and GUI-to-batch parity."""

    @AnalysisRegistry.register(
        "rms_noise_supp_check",
        label="RMS Noise",
        ui_params=[
            {"name": "t0", "label": "Start (s):", "type": "float", "default": 0.00, "min": 0.0, "max": 0.5},
            {"name": "t1", "label": "End (s):", "type": "float", "default": 0.05, "min": 0.0, "max": 0.5},
            {"name": "mode", "label": "Detrend:", "type": "choice", "choices": ["linear", "mean"], "default": "linear"},
            {"name": "ptp", "label": "Peak-to-peak", "type": "bool", "default": True},
        ],
        plots=[{"type": "interactive_region", "data": ["t0", "t1"]}],
    )
    def _rms_kernel(data: np.ndarray, time_arr: np.ndarray, sampling_rate: float, **params) -> Dict[str, Any]:
        seg = np.asarray(data, dtype=float)[
            (time_arr >= float(params.get("t0", 0.0))) & (time_arr <= float(params.get("t1", 0.05)))
        ]
        if seg.size == 0:
            return {"rms_mv": float("nan")}
        trend = np.linspace(seg[0], seg[-1], seg.size) if params.get("mode") == "linear" else float(np.mean(seg))
        res = seg - trend
        out: Dict[str, Any] = {"rms_mv": float(np.sqrt(np.mean(res**2)))}
        if params.get("ptp", True):
            out["ptp_mv"] = float(np.ptp(res))
        return out

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
    adapter = NeoAdapter()
    tab = MetadataDrivenAnalysisTab("rms_noise_supp_check", neo_adapter=adapter)
    widgets = tab.param_generator.widgets
    expected = {
        "t0": QtWidgets.QDoubleSpinBox,
        "t1": QtWidgets.QDoubleSpinBox,
        "mode": QtWidgets.QComboBox,
        "ptp": QtWidgets.QCheckBox,
    }
    for name, cls in expected.items():
        if not isinstance(widgets.get(name), cls):
            raise AssertionError(f"Widget synthesis check failed for '{name}': expected {cls.__name__}")

    gui_params = tab.param_generator.gather_params()
    abf_path = REPO_ROOT / "examples" / "data" / "step_current_spiking.abf"
    rec = adapter.read_recording(abf_path)
    ch = next(iter(rec.channels.values()))
    gui_val = _rms_kernel(ch.get_data(17), ch.get_relative_time_vector(17), ch.sampling_rate, **gui_params)["rms_mv"]

    batch_df = BatchAnalysisEngine(max_workers=1).run_batch(
        [abf_path], [{"analysis": "rms_noise_supp_check", "scope": "all_trials", "params": dict(gui_params)}]
    )
    batch_df = batch_df.sort_values("trial_index").reset_index(drop=True)
    batch_val = float(batch_df.loc[17, "rms_mv"])
    if abs(gui_val - batch_val) > 1e-12:
        raise AssertionError(f"Parity check failed: GUI={gui_val} vs Batch={batch_val}")

    from synaptipy.application.headless.workspace import HeadlessWorkspace

    ws = HeadlessWorkspace(allowed_roots=[abf_path.parent], require_explicit_plugin_trust=False)
    rec_info = ws.open_recording(abf_path)
    ch_id = next(iter(rec.channels.keys()))
    hl_res = ws.run_analysis(
        rec_info["recording_id"],
        "rms_noise_supp_check",
        ch_id,
        scope="specific_trial",
        trial_index=17,
        params=dict(gui_params),
    )
    hl_val = float(hl_res["metrics"]["rms_mv"])
    if abs(gui_val - hl_val) > 1e-12:
        raise AssertionError(f"HeadlessWorkspace parity check failed: GUI={gui_val} vs Headless={hl_val}")
    ws.close_all()

    tab.hide()
    _OFFSCREEN_WIDGET_KEEPALIVE.append(tab)
    app.processEvents()
    _verify_mcp_draft_validator_contract()


def _verify_mcp_draft_validator_contract() -> None:
    """Programmatically verify MCP context schema and synthetic-signal draft validation worker."""
    ctx = get_plugin_context("two-window step voltage difference")
    if "declarations" not in ctx or "test_case_example" not in ctx:
        raise AssertionError("MCP get_plugin_context missing required plugin schema keys")

    draft_src = "\n".join(
        [
            "import numpy as np",
            "from synaptipy.core.analysis.registry import AnalysisRegistry",
            "",
            "@AnalysisRegistry.register(",
            '    "mcp_supp_fig_delta_v",',
            '    label="Step Delta V",',
            '    supported_channel_units=("mV",),',
            "    ui_params=[",
            '        {"name": "baseline_start", "label": "Base t0 (s):", "type": "float",',
            '         "default": 0.1, "min": 0.0, "max": 1.0},',
            '        {"name": "baseline_end", "label": "Base t1 (s):", "type": "float",',
            '         "default": 0.2, "min": 0.0, "max": 1.0},',
            '        {"name": "response_start", "label": "Resp t0 (s):", "type": "float",',
            '         "default": 0.6, "min": 0.0, "max": 1.0},',
            '        {"name": "response_end", "label": "Resp t1 (s):", "type": "float",',
            '         "default": 0.7, "min": 0.0, "max": 1.0},',
            "    ],",
            '    plots=[{"type": "hlines", "data": ["Baseline_mV", "Response_mV"]}],',
            ")",
            "def run_step_delta_v(data, time, sampling_rate, **kwargs):",
            '    b0, b1 = float(kwargs.get("baseline_start", 0.1)), float(kwargs.get("baseline_end", 0.2))',
            '    r0, r1 = float(kwargs.get("response_start", 0.6)), float(kwargs.get("response_end", 0.7))',
            "    base = float(np.mean(data[(time >= b0) & (time < b1)]))",
            "    resp = float(np.mean(data[(time >= r0) & (time < r1)]))",
            '    return {"Baseline_mV": base, "Response_mV": resp, "Delta_mV": resp - base}',
        ]
    )
    cases = [
        {
            "name": "Step +6 mV",
            "units": "mV",
            "sampling_rate": 1000,
            "sample_count": 1000,
            "sweeps": [{"initial": -65.0, "steps": [{"start_s": 0.5, "end_s": 0.8, "value": -59.0}]}],
            "params": {"baseline_start": 0.1, "baseline_end": 0.2, "response_start": 0.6, "response_end": 0.7},
            "expected": {"Delta_mV": 6.0},
            "atol": 1e-8,
        },
        {
            "name": "Null 0 mV",
            "units": "mV",
            "sampling_rate": 1000,
            "sample_count": 1000,
            "sweeps": [{"initial": -65.0, "steps": [{"start_s": 0.5, "end_s": 0.8, "value": -59.0}]}],
            "params": {"baseline_start": 0.1, "baseline_end": 0.2, "response_start": 0.1, "response_end": 0.2},
            "expected": {"Delta_mV": 0.0},
            "atol": 1e-8,
        },
    ]
    report = validate_plugin_worker("mcp_supp_fig_delta_v", draft_src, cases)
    if not report.get("passed"):
        raise AssertionError(f"MCP worker contract check failed: {report}")


def _soft_card(
    ax,
    x: float,
    y: float,
    w: float,
    h: float,
    fc: str = "white",
    ec: str = HAIRLINE,
    lw: float = 0.65,
    r: float = 0.75,
    zorder: float = 2.0,
    clip_on: bool = True,
) -> None:
    """Draw a gently chamfered editorial card (no heavy borders or drop shadows)."""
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
    color: str = INK,
    lw: float = 0.8,
    ls: str = "-",
    rad: float = 0.0,
    both: bool = False,
    ms: float = 6.2,
) -> None:
    """Draw a fine editorial arrow (single- or double-headed)."""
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


def _idealized_ap_burst(t: np.ndarray) -> np.ndarray:
    """Generate a smooth textbook current-clamp AP burst waveform."""
    in_step = (t >= 0.24) & (t <= 0.78)
    ts = np.maximum(t - 0.24, 0.0)
    toff = np.maximum(t - 0.78, 0.0)
    v = np.where(in_step, 0.22 * (1.0 - np.exp(-ts / 0.035)), 0.0)
    v = np.where(t > 0.78, 0.22 * np.exp(-toff / 0.045), v)
    for spk_t in (0.35, 0.51, 0.67):
        v += 0.82 * np.exp(-(((t - spk_t) / 0.011) ** 2))
        v -= 0.16 * np.exp(-(((t - (spk_t + 0.022)) / 0.018) ** 2))
    return v


def _idealized_subthreshold(t: np.ndarray, amp: float = -0.18) -> np.ndarray:
    """Generate a smooth hyperpolarizing or subthreshold passive response."""
    in_step = (t >= 0.24) & (t <= 0.78)
    ts = np.maximum(t - 0.24, 0.0)
    toff = np.maximum(t - 0.78, 0.0)
    v = np.where(in_step, amp * (1.0 - np.exp(-ts / 0.045)) - 0.22 * amp * (1.0 - np.exp(-ts / 0.18)), 0.0)
    v = np.where(t > 0.78, 0.78 * amp * np.exp(-toff / 0.05), v)
    return v


def _draw_cursor_pointer(ax, tip_x: float, tip_y: float, scale: float = 1.0, zorder: float = 7.0) -> None:
    """Draw a delicate vector mouse cursor arrow nudging an interactive plot handle."""
    pts = [
        (tip_x, tip_y),
        (tip_x + 0.35 * scale, tip_y - 1.55 * scale),
        (tip_x + 0.75 * scale, tip_y - 1.15 * scale),
        (tip_x + 1.15 * scale, tip_y - 1.75 * scale),
        (tip_x + 1.40 * scale, tip_y - 1.58 * scale),
        (tip_x + 1.00 * scale, tip_y - 0.98 * scale),
        (tip_x + 1.48 * scale, tip_y - 0.88 * scale),
    ]
    ax.add_patch(Polygon(pts, closed=True, facecolor="white", edgecolor=INK, linewidth=0.55, zorder=zorder))


def _draw_neuron_pipette_glyph(ax, x: float, y: float, scale: float = 1.0) -> None:
    """Draw a miniature BioRender tissue-colored pyramidal soma + dendrites + patch micropipette emblem."""
    ax.plot([x, x], [y + 0.85 * scale, y + 2.25 * scale], color="#8F4738", linewidth=0.75, zorder=4.2)
    ax.plot([x, x - 0.65 * scale], [y + 1.80 * scale, y + 2.38 * scale], color="#8F4738", linewidth=0.52, zorder=4.2)
    ax.plot([x, x + 0.65 * scale], [y + 1.70 * scale, y + 2.28 * scale], color="#8F4738", linewidth=0.52, zorder=4.2)
    ax.plot(
        [x - 0.50 * scale, x - 1.15 * scale],
        [y - 0.52 * scale, y - 1.18 * scale],
        color="#8F4738",
        linewidth=0.52,
        zorder=4.2,
    )
    ax.plot(
        [x + 0.50 * scale, x + 1.15 * scale],
        [y - 0.52 * scale, y - 1.18 * scale],
        color="#8F4738",
        linewidth=0.52,
        zorder=4.2,
    )
    soma = Polygon(
        [(x - 0.68 * scale, y - 0.62 * scale), (x + 0.68 * scale, y - 0.62 * scale), (x, y + 0.98 * scale)],
        closed=True,
        facecolor="#F3C5B8",
        edgecolor="#8F4738",
        linewidth=0.65,
        joinstyle="round",
        zorder=4.4,
    )
    ax.add_patch(soma)
    pip = Polygon(
        [
            (x - 1.95 * scale, y + 1.80 * scale),
            (x - 1.55 * scale, y + 2.12 * scale),
            (x - 0.20 * scale, y + 0.22 * scale),
            (x - 0.35 * scale, y + 0.04 * scale),
        ],
        closed=True,
        facecolor="white",
        edgecolor=CHARCOAL,
        linewidth=0.52,
        zorder=4.6,
    )
    ax.add_patch(pip)


def _draw_spinbox_icon(ax, x: float, y: float, w: float, h: float, text: str) -> None:
    """Draw a clean white technical illustration of a numeric spinbox control."""
    _soft_card(ax, x, y, w, h, fc="white", ec="#94A3B8", lw=0.60, r=0.16, zorder=3.2)
    bx = x + w - 2.15
    ax.plot([bx, bx], [y, y + h], color=HAIRLINE, linewidth=0.55, zorder=3.5)
    ax.plot([bx, x + w], [y + h / 2.0, y + h / 2.0], color=HAIRLINE, linewidth=0.55, zorder=3.5)
    ax.text(x + 0.85, y + h / 2.0, text, fontsize=5.2, family="monospace", color=INK, va="center", zorder=4)
    cx = (bx + x + w) / 2.0
    uy, dy = y + h * 0.73, y + h * 0.27
    ax.add_patch(
        Polygon([(cx - 0.40, uy - 0.24), (cx + 0.40, uy - 0.24), (cx, uy + 0.32)], facecolor=CHARCOAL, zorder=4)
    )
    ax.add_patch(
        Polygon([(cx - 0.40, dy + 0.24), (cx + 0.40, dy + 0.24), (cx, dy - 0.32)], facecolor=CHARCOAL, zorder=4)
    )


def _draw_combo_icon(ax, x: float, y: float, w: float, h: float, text: str, show_menu: bool = False) -> None:
    """Draw a clean white technical illustration of a dropdown selector."""
    _soft_card(ax, x, y, w, h, fc="white", ec="#94A3B8", lw=0.60, r=0.16, zorder=4.0)
    bx = x + w - 2.15
    ax.plot([bx, bx], [y, y + h], color=HAIRLINE, linewidth=0.55, zorder=4.2)
    ax.text(x + 0.85, y + h / 2.0, text, fontsize=5.2, family="monospace", color=INK, va="center", zorder=4.5)
    cx, cy = (bx + x + w) / 2.0, y + h / 2.0
    ax.add_patch(
        Polygon([(cx - 0.42, cy + 0.24), (cx + 0.42, cy + 0.24), (cx, cy - 0.34)], facecolor=CHARCOAL, zorder=4.5)
    )
    if show_menu:
        mh = 3.7
        _soft_card(ax, x, y - mh - 0.15, w - 0.4, mh, fc="white", ec="#94A3B8", lw=0.52, r=0.16, zorder=3.2)
        ax.plot([x + 0.2, x + w - 0.6], [y - 2.05, y - 2.05], color=HAIRLINE, linewidth=0.45, zorder=3.4)
        ax.plot(
            [x + 0.65, x + 0.95, x + 1.45], [y - 1.12, y - 1.38, y - 0.85], color=CHARCOAL, linewidth=0.75, zorder=3.9
        )
        ax.text(
            x + 1.85,
            y - 1.1,
            "linear",
            fontsize=4.55,
            family="monospace",
            fontweight="bold",
            color=INK,
            va="center",
            zorder=3.8,
        )
        ax.text(x + 1.85, y - 2.9, "mean", fontsize=4.55, family="monospace", color=MUTED, va="center", zorder=3.8)


def _draw_checkbox_icon(ax, x: float, y: float, s: float, label: str, fs: float = 5.4) -> None:
    """Draw a clean white boolean checkbox control with dark checkmark."""
    _soft_card(ax, x, y, s, s, fc="white", ec=CHARCOAL, lw=0.60, r=0.16, zorder=3.5)
    ax.plot(
        [x + 0.38, x + s * 0.44, x + s - 0.34],
        [y + s * 0.50, y + 0.36, y + s - 0.36],
        color=INK,
        linewidth=0.90,
        zorder=4.2,
    )
    ax.text(x + s + 0.95, y + s / 2.0, label, fontsize=fs, color=INK, va="center", zorder=4)


def _draw_callout_bracket(ax, x_right: float, x_brk: float, y0_b: float, y1_b: float, label: str, color: str) -> None:
    """Draw an editorial manuscript bracket callout (`label --- [`) with zero circular icon badges."""
    ym = 0.5 * (y0_b + y1_b)
    ax.plot([x_brk + 0.55, x_brk, x_brk, x_brk + 0.55], [y1_b, y1_b, y0_b, y0_b], color=color, linewidth=0.70, zorder=4)
    ax.plot([x_right + 0.35, x_brk], [ym, ym], color=color, linewidth=0.60, zorder=4)
    ax.text(
        x_right,
        ym,
        label,
        fontsize=5.0,
        color=INK,
        fontweight="bold",
        ha="right",
        va="center",
        linespacing=1.15,
        zorder=5,
    )


def _draw_folded_doc(
    ax, x: float, y: float, w: float, h: float, fold: float = 1.75, fc: str = "white", ec: str = CHARCOAL
) -> None:
    """Draw a vector folded-corner specification sheet on pure white."""
    body = Polygon(
        [(x, y), (x + w, y), (x + w, y + h - fold), (x + w - fold, y + h), (x, y + h)],
        closed=True,
        facecolor=fc,
        edgecolor=ec,
        linewidth=0.65,
        zorder=3,
    )
    flap = Polygon(
        [(x + w - fold, y + h), (x + w - fold, y + h - fold), (x + w, y + h - fold)],
        closed=True,
        facecolor="white",
        edgecolor=ec,
        linewidth=0.55,
        zorder=3.5,
    )
    ax.add_patch(body)
    ax.add_patch(flap)


PANEL_1_1_XLIM = (0.2, 99.8)
PANEL_1_1_A_YLIM = (0.6, 36.0)
PANEL_1_1_B_YLIM = (0.6, 36.0)
PANEL_1_1_C_YLIM = (0.8, 34.2)


def _bezier_leader(
    ax,
    p0: Tuple[float, float],
    p1: Tuple[float, float],
    color: str = CHARCOAL,
    lw: float = 0.72,
    zorder: float = 4.5,
) -> None:
    """Draw a smooth S-curve connector with a small origin dot and terminal arrowhead."""
    from matplotlib.patches import PathPatch
    from matplotlib.path import Path as MplPath

    xm = 0.5 * (p0[0] + p1[0])
    verts = [p0, (xm, p0[1]), (xm, p1[1]), (p1[0] - 0.55, p1[1])]
    codes = [MplPath.MOVETO, MplPath.CURVE4, MplPath.CURVE4, MplPath.CURVE4]
    ax.add_patch(Circle(p0, radius=0.34, facecolor=color, edgecolor="none", zorder=zorder + 0.2))
    ax.add_patch(PathPatch(MplPath(verts, codes), facecolor="none", edgecolor=color, linewidth=lw, zorder=zorder))
    _arrow(ax, (p1[0] - 0.85, p1[1]), p1, color=color, lw=lw, ms=5.2)


def draw_panel_a_anatomy(ax) -> None:
    """Draw Panel A: plain-language Python plugin anatomy directly mapped to GUI controls & plot overlays."""
    ax.set_xlim(*PANEL_1_1_XLIM)
    ax.set_ylim(*PANEL_1_1_A_YLIM)
    ax.set_aspect("equal")
    ax.axis("off")

    _soft_card(ax, 0.2, 0.6, 99.6, 35.4, fc="white", ec="#CBD5E1", lw=0.60, r=0.25, zorder=0.5, clip_on=False)

    ax.text(1.8, 33.6, "Your Python plugin", fontsize=7.0, fontweight="bold", color=INK, va="center")
    ax.text(
        56.6,
        33.6,
        "Generated GUI controls & plot overlays",
        fontsize=7.0,
        fontweight="bold",
        color=INK,
        va="center",
    )

    # --- Left half: Clean white Python plugin listing + plain-language bracket callouts ---
    sx, sy, sw, sh = 17.2, 1.8, 33.0, 29.6
    _soft_card(ax, sx, sy, sw, sh, fc="white", ec="#94A3B8", lw=0.60, r=0.20, zorder=1.5)

    # Tiny vector file glyph + filename (no Unix dotfile path, no horizontal underline divider)
    fx, fy = sx + 1.0, sy + sh - 1.95
    ax.add_patch(
        Polygon(
            [(fx, fy), (fx + 1.15, fy), (fx + 1.15, fy + 1.05), (fx + 0.82, fy + 1.38), (fx, fy + 1.38)],
            closed=True,
            facecolor="white",
            edgecolor=MUTED,
            linewidth=0.45,
            zorder=2.2,
        )
    )
    ax.text(
        sx + 2.75,
        sy + sh - 1.25,
        "rms_noise.py",
        fontsize=4.65,
        family="monospace",
        fontweight="bold",
        color=CHARCOAL,
        va="center",
        zorder=2.2,
    )

    ax.plot([sx + 2.35, sx + 2.35], [sy + 0.4, sy + sh - 2.6], color="#E2E8F0", linewidth=0.50, zorder=1.8)

    st = resolve_live_software_plot_styles()
    reg_col = st["interactive_region_color"]
    for y_b0, y_b1, b_col in (
        (24.7, 28.2, CHARCOAL),
        (12.8, 23.3, SLATE),
        (8.4, 11.6, reg_col),
        (3.0, 6.6, SAGE),
    ):
        ax.plot([sx + 2.60, sx + 2.60], [y_b0, y_b1], color=b_col, linewidth=1.35, solid_capstyle="butt", zorder=2.4)

    blueprint_lines = [
        ("@AnalysisRegistry.register(", INK, "bold", 27.5),
        (' "rms_noise", label="RMS Noise",', CHARCOAL, "normal", 25.4),
        (" ui_params=[", SLATE, "bold", 22.8),
        ('  {"name": "t0", "type": "float",', INK, "normal", 20.8),
        ('   "min": 0.0, "max": 0.5},', MUTED, "normal", 18.9),
        ('  {"name": "mode", "type": "choice",', INK, "normal", 16.9),
        ('   "choices": ["linear", "mean"]},', MUTED, "normal", 15.0),
        ('  {"name": "ptp", "type": "bool"}],', INK, "normal", 13.3),
        (' plots=[{"type": "interactive_region",', reg_col, "bold", 10.9),
        ('         "data": ["t0", "t1"]}])', MUTED, "normal", 9.0),
        ("def rms_noise(V, t, fs, **params):", SAGE, "bold", 5.9),
        (' return {"rms_mv": float(...)}', CHARCOAL, "normal", 3.6),
    ]
    for idx, (txt, col, wt, yy) in enumerate(blueprint_lines, start=1):
        ax.text(
            sx + 1.22,
            yy,
            f"{idx:2d}",
            fontsize=3.85,
            family="monospace",
            color=GUTTER,
            ha="center",
            va="center",
            zorder=2.5,
        )
        ax.text(sx + 2.98, yy, txt, fontsize=4.30, family="monospace", fontweight=wt, color=col, va="center", zorder=3)

    _draw_callout_bracket(ax, 15.3, 16.3, 24.7, 28.2, "GUI tab &\nmenu name", CHARCOAL)
    _draw_callout_bracket(ax, 15.3, 16.3, 12.8, 23.3, "Buttons &\ninput fields", SLATE)
    _draw_callout_bracket(ax, 15.3, 16.3, 8.4, 11.6, "Overlay plot\nvalues & windows", reg_col)
    _draw_callout_bracket(ax, 15.3, 16.3, 3.0, 6.6, "Your Python\ncode", SAGE)

    # --- Direct 1-to-1 smooth connectors from code lines to generated UI controls (no duplicate schema cards) ---
    x_port = sx + sw + 0.15
    x_ctrl = 56.8
    _bezier_leader(ax, (x_port, 20.8), (x_ctrl - 0.6, 28.0), color=SLATE, lw=0.72)
    _bezier_leader(ax, (x_port, 16.9), (x_ctrl - 0.6, 21.0), color=SLATE, lw=0.72)
    _bezier_leader(ax, (x_port, 13.3), (x_ctrl - 0.6, 12.6), color=SLATE, lw=0.72)
    _bezier_leader(ax, (x_port, 10.0), (x_ctrl - 0.6, 5.6), color=reg_col, lw=0.72)

    for div_y in (24.1, 15.2, 9.7):
        ax.plot([56.6, 98.2], [div_y, div_y], color="#E4EAF0", linewidth=0.50, zorder=1)

    # 1. Number input
    _draw_spinbox_icon(ax, x_ctrl, 27.4, 15.6, 2.9, "0.05 s")
    ax.plot(
        [x_ctrl + 0.4, x_ctrl + 11.8], [25.4, 25.4], color=HAIRLINE, linewidth=1.1, solid_capstyle="round", zorder=3
    )
    ax.plot([x_ctrl + 0.4, x_ctrl + 4.2], [25.4, 25.4], color=SLATE, linewidth=1.3, solid_capstyle="round", zorder=3.5)
    ax.add_patch(
        Circle((x_ctrl + 4.2, 25.4), radius=0.44, facecolor="white", edgecolor=SLATE, linewidth=0.85, zorder=4)
    )
    ax.text(x_ctrl + 12.5, 25.4, "0–0.5", fontsize=4.1, family="monospace", color=MUTED, va="center")
    ax.text(75.2, 28.8, "Number input", fontsize=5.2, fontweight="bold", color=INK, va="center")
    ax.text(75.2, 26.2, "numeric value & bounds", fontsize=4.5, fontstyle="italic", color=MUTED, va="center")

    # 2. Dropdown menu
    _draw_combo_icon(ax, x_ctrl, 20.0, 15.6, 2.75, "linear", show_menu=True)
    ax.text(75.2, 21.3, "Dropdown menu", fontsize=5.2, fontweight="bold", color=INK, va="center")
    ax.text(75.2, 18.7, "selectable option list", fontsize=4.5, fontstyle="italic", color=MUTED, va="center")

    # 3. Checkbox / toggle
    _draw_checkbox_icon(ax, x_ctrl + 0.2, 11.5, 2.2, "Peak-to-peak", fs=5.15)
    ax.text(75.2, 13.3, "Checkbox / toggle", fontsize=5.2, fontweight="bold", color=INK, va="center")
    ax.text(75.2, 11.1, "on / off option", fontsize=4.5, fontstyle="italic", color=MUTED, va="center")

    # 4. Plot overlay (live software single_trial trace + interactive_region + baseline_overlay)
    _soft_card(ax, x_ctrl, 1.8, 16.6, 7.1, fc="white", ec=HAIRLINE, lw=0.55, r=0.18, zorder=2)
    tw = np.linspace(0.0, 1.0, 180)
    vw = _idealized_ap_burst(tw)
    ax.add_patch(Rectangle((x_ctrl + 1.0, 2.2), 3.9, 6.3, facecolor=reg_col, alpha=0.14, edgecolor="none", zorder=2.3))
    for hx in (x_ctrl + 1.0, x_ctrl + 4.9):
        ax.plot([hx, hx], [2.2, 8.5], color=reg_col, linestyle="--", linewidth=0.65, zorder=3.5)
        ax.add_patch(Circle((hx, 5.3), radius=0.36, facecolor="white", edgecolor=reg_col, linewidth=0.7, zorder=4))
    ax.plot(
        [x_ctrl + 0.6, x_ctrl + 16.0],
        [3.35, 3.35],
        color=st["baseline_overlay_color"],
        linestyle="--",
        linewidth=0.75,
        zorder=3.1,
    )
    ax.plot(x_ctrl + 0.6 + 15.2 * tw, 3.35 + 4.35 * vw, color=st["single_trial_color"], linewidth=0.85, zorder=3.2)
    _arrow(ax, (x_ctrl + 1.25, 7.8), (x_ctrl + 4.65, 7.8), color=reg_col, lw=0.55, both=True, ms=4.2)
    _draw_cursor_pointer(ax, x_ctrl + 5.05, 5.0, scale=0.82, zorder=6)
    ax.text(75.2, 6.7, "Plot overlay", fontsize=5.2, fontweight="bold", color=INK, va="center")
    ax.text(
        75.2,
        4.1,
        "draggable windows &\noverlay values on trace",
        fontsize=4.45,
        fontstyle="italic",
        color=MUTED,
        va="center",
        linespacing=1.18,
    )


def _draw_plugin_stage_b(ax) -> None:
    """Draw Column 1 of Panel B (Option B1): Your Python plugin card."""
    px, py, pw, ph = 1.8, 3.2, 20.4, 27.6
    _soft_card(ax, px, py, pw, ph, fc="white", ec=CHARCOAL, lw=0.60, r=0.22, zorder=2.0)
    ax.text(
        px + pw / 2.0,
        py + ph - 2.2,
        "Your Python plugin",
        fontsize=5.15,
        fontweight="bold",
        color=INK,
        ha="center",
        va="center",
    )

    cx, cy, cw, ch = px + 1.4, py + 5.8, pw - 2.8, 17.6
    _soft_card(ax, cx, cy, cw, ch, fc="white", ec=HAIRLINE, lw=0.52, r=0.18, zorder=2.5)
    ax.text(
        cx + 1.0,
        cy + ch - 1.7,
        "rms_noise.py",
        fontsize=4.15,
        family="monospace",
        fontweight="bold",
        color=CHARCOAL,
        va="center",
    )

    st = resolve_live_software_plot_styles()
    for y0_s, y1_s, col_s, lbl_s in (
        (cy + 10.6, cy + 13.8, SLATE, "inputs (t0, t1, mode)"),
        (cy + 6.6, cy + 9.4, st["interactive_region_color"], "plot window & markers"),
        (cy + 1.8, cy + 5.4, SAGE, "def rms_noise(V, t):"),
    ):
        ax.plot([cx + 1.0, cx + 1.0], [y0_s, y1_s], color=col_s, linewidth=1.35, solid_capstyle="butt", zorder=3.2)
        ax.text(
            cx + 1.85,
            0.5 * (y0_s + y1_s),
            lbl_s,
            fontsize=3.85,
            family="monospace" if "def " in lbl_s else "sans-serif",
            fontweight="bold" if "def " in lbl_s else "normal",
            color=INK if "def " in lbl_s else CHARCOAL,
            va="center",
            zorder=3.5,
        )

    _draw_vector_check(ax, px + 2.2, py + 2.9, color=SAGE, lw=0.85)
    ax.text(px + 3.5, py + 2.9, "Written once · user-enabled", fontsize=3.95, color=CHARCOAL, va="center")


def _draw_saved_settings_stage_b(ax) -> None:
    """Draw Column 2 of Panel B (Option B1): Format-agnostic Saved settings preset."""
    _arrow(ax, (22.6, 17.0), (26.4, 17.0), color=CHARCOAL, lw=0.80)

    sx, sy, sw, sh = 26.8, 3.2, 20.6, 27.6
    _soft_card(ax, sx, sy, sw, sh, fc="white", ec=CHARCOAL, lw=0.60, r=0.22, zorder=2.0)
    ax.text(
        sx + sw / 2.0,
        sy + sh - 2.2,
        "Saved settings",
        fontsize=5.15,
        fontweight="bold",
        color=INK,
        ha="center",
        va="center",
    )

    dx, dy, dw, dh = sx + 1.8, sy + 5.8, sw - 3.6, 17.6
    _draw_folded_doc(ax, dx, dy, dw, dh, fold=1.7, fc="white", ec="#94A3B8")

    # Miniature vector slider/preset glyph (format-agnostic: no "{ }" or ".json")
    gx, gy = dx + 1.1, dy + dh - 2.4
    for k_s, k_pos in enumerate((0.65, 0.30)):
        yy_s = gy - k_s * 0.85
        ax.plot([gx, gx + 1.8], [yy_s, yy_s], color=CHARCOAL, linewidth=0.55, zorder=3.8)
        ax.add_patch(
            Circle(
                (gx + 1.8 * k_pos, yy_s), radius=0.22, facecolor="white", edgecolor=SLATE, linewidth=0.55, zorder=4.0
            )
        )
    ax.text(dx + 3.5, gy - 0.42, "Analysis preset", fontsize=4.15, fontweight="bold", color=INK, va="center", zorder=4)

    rows = [
        ("plugin:", "RMS Noise", INK),
        ("window:", "0.00 – 0.05 s", CHARCOAL),
        ("mode:", "linear", CHARCOAL),
        ("ptp:", "on", SAGE),
    ]
    for idx_r, (k_lbl, v_lbl, v_col) in enumerate(rows):
        ry_i = dy + 11.4 - idx_r * 2.95
        ax.text(dx + 1.1, ry_i, k_lbl, fontsize=3.85, color=MUTED, va="center", zorder=4)
        ax.text(
            dx + 6.3,
            ry_i,
            v_lbl,
            fontsize=3.95,
            family="monospace",
            fontweight="bold",
            color=v_col,
            va="center",
            zorder=4,
        )

    ax.text(
        sx + sw / 2.0,
        sy + 2.9,
        "Reusable parameter preset",
        fontsize=4.05,
        fontstyle="italic",
        color=MUTED,
        ha="center",
        va="center",
    )


def _draw_parallel_modes_stage_b(ax) -> None:
    """Draw Column 3 of Panel B (Option B1): Clean parallel fork to Interactive GUI and Automated batch."""
    # Symmetric fork from Saved settings (x=47.8, y=17.0) to top (y=24.3) and bottom (y=9.7)
    ax.plot([47.8, 50.6], [17.0, 17.0], color=CHARCOAL, linewidth=0.80, zorder=4)
    ax.plot([50.6, 50.6], [9.7, 24.3], color=CHARCOAL, linewidth=0.80, zorder=4)
    _arrow(ax, (50.6, 24.3), (53.8, 24.3), color=CHARCOAL, lw=0.80)
    _arrow(ax, (50.6, 9.7), (53.8, 9.7), color=CHARCOAL, lw=0.80)
    ax.text(
        52.1,
        25.9,
        "tune /\nsave",
        fontsize=3.65,
        fontstyle="italic",
        color=MUTED,
        ha="center",
        va="center",
        linespacing=1.05,
    )
    ax.text(52.1, 11.2, "apply", fontsize=3.65, fontstyle="italic", color=MUTED, ha="center", va="center")

    # --- Top branch: Interactive GUI ---
    gx, gy, gw, gh = 54.2, 17.8, 44.0, 13.0
    _soft_card(ax, gx, gy, gw, gh, fc="white", ec=CHARCOAL, lw=0.60, r=0.22, zorder=2.0)
    ax.text(gx + 1.4, gy + gh - 1.85, "Interactive GUI", fontsize=5.15, fontweight="bold", color=INK, va="center")
    ax.text(
        gx + gw - 1.4,
        gy + gh - 1.85,
        "single or overlaid sweeps",
        fontsize=4.05,
        fontstyle="italic",
        color=MUTED,
        ha="right",
        va="center",
    )

    # Mini controls inside GUI branch (format-agnostic "Save settings" button)
    _soft_card(ax, gx + 1.3, gy + 1.1, 14.2, 8.3, fc="white", ec=HAIRLINE, lw=0.50, r=0.16, zorder=2.4)
    ax.text(
        gx + 2.0, gy + 7.7, "t0", fontsize=3.9, family="monospace", fontweight="bold", color=INK, va="center", zorder=3
    )
    _draw_spinbox_icon(ax, gx + 4.3, gy + 6.75, 10.4, 1.9, "0.00 s")
    ax.text(
        gx + 2.0, gy + 5.2, "t1", fontsize=3.9, family="monospace", fontweight="bold", color=INK, va="center", zorder=3
    )
    _draw_spinbox_icon(ax, gx + 4.3, gy + 4.25, 10.4, 1.9, "0.05 s")
    _soft_card(ax, gx + 2.0, gy + 1.65, 12.7, 2.0, fc="white", ec=CHARCOAL, lw=0.55, r=0.15, zorder=3)
    ax.text(
        gx + 8.35,
        gy + 2.65,
        "Save settings",
        fontsize=3.95,
        fontweight="bold",
        color=INK,
        ha="center",
        va="center",
        zorder=4,
    )

    # Mini live waveform plot inside GUI branch (connected to live software colors)
    st = resolve_live_software_plot_styles()
    reg_col = st["interactive_region_color"]
    px, py_p, pw_p, ph_p = gx + 16.5, gy + 1.1, 26.2, 8.3
    _soft_card(ax, px, py_p, pw_p, ph_p, fc="white", ec=HAIRLINE, lw=0.52, r=0.18, zorder=2.4)
    t_g = np.linspace(0.0, 1.0, 220)
    v_g = _idealized_ap_burst(t_g)
    v_sub = _idealized_subthreshold(t_g, amp=-0.16)
    rx0, rx1 = px + 1.6, px + 6.6
    ax.add_patch(
        Rectangle((rx0, py_p + 0.5), rx1 - rx0, ph_p - 1.0, facecolor=reg_col, alpha=0.14, edgecolor="none", zorder=2.5)
    )
    for rx_i in (rx0, rx1):
        ax.plot(
            [rx_i, rx_i], [py_p + 0.5, py_p + ph_p - 0.5], color=reg_col, linestyle="--", linewidth=0.60, zorder=3.5
        )
        ax.add_patch(
            Circle(
                (rx_i, py_p + ph_p * 0.5), radius=0.32, facecolor="white", edgecolor=reg_col, linewidth=0.65, zorder=4
            )
        )
    ax.plot(
        px + 1.2 + (pw_p - 2.4) * t_g,
        py_p + 2.1 + 5.2 * v_sub,
        color=st["single_trial_color"],
        alpha=0.30,
        linewidth=0.55,
        zorder=2.9,
    )
    ax.plot(
        [px + 0.8, px + pw_p - 0.8],
        [py_p + 2.1, py_p + 2.1],
        color=st["baseline_overlay_color"],
        linestyle="--",
        linewidth=0.65,
        zorder=3.1,
    )
    ax.plot(
        px + 1.2 + (pw_p - 2.4) * t_g,
        py_p + 2.1 + 5.4 * v_g,
        color=st["single_trial_color"],
        linewidth=0.88,
        zorder=3.4,
    )
    _draw_cursor_pointer(ax, rx1 + 0.15, py_p + ph_p * 0.46, scale=0.68, zorder=5.5)
    sbx, sby = px + pw_p - 3.2, py_p + 0.9
    ax.plot([sbx, sbx + 1.9], [sby, sby], color=CHARCOAL, linewidth=0.75, zorder=4)
    ax.plot([sbx, sbx], [sby, sby + 1.7], color=CHARCOAL, linewidth=0.75, zorder=4)

    # --- Bottom branch: Headless batch, CLI & MCP -> Summary table & NWB ---
    bx, by, bw, bh = 54.2, 3.2, 44.0, 13.0
    _soft_card(ax, bx, by, bw, bh, fc="white", ec=CHARCOAL, lw=0.60, r=0.22, zorder=2.0)
    ax.text(
        bx + 1.4,
        by + bh - 1.85,
        "Headless batch, CLI & MCP",
        fontsize=5.0,
        fontweight="bold",
        color=INK,
        va="center",
    )
    ax.text(
        bx + bw - 1.4,
        by + bh - 1.85,
        "scripts & automated export",
        fontsize=4.0,
        fontstyle="italic",
        color=MUTED,
        ha="right",
        va="center",
    )

    # Stacked multi-format recording deck inside Automated batch
    for off, ec_c in ((0.9, HAIRLINE), (0.45, HAIRLINE), (0.0, "#94A3B8")):
        _soft_card(
            ax,
            bx + 1.4 + off,
            by + 1.1 + off * 0.65,
            16.6,
            7.7,
            fc="white",
            ec=ec_c,
            lw=0.52,
            r=0.16,
            zorder=2.6 + (0.9 - off),
        )

    for idx_t, tag in enumerate(("ABF", "WCP", "NWB")):
        tx_b = bx + 2.1 + idx_t * 3.5
        ax.add_patch(
            Rectangle((tx_b, by + 6.8), 3.1, 1.4, facecolor="white", edgecolor="#94A3B8", linewidth=0.42, zorder=4.2)
        )
        ax.text(
            tx_b + 1.55,
            by + 7.5,
            tag,
            fontsize=3.65,
            fontweight="bold",
            color=CHARCOAL,
            ha="center",
            va="center",
            zorder=4.5,
        )

    _draw_neuron_pipette_glyph(ax, bx + 3.8, by + 4.3, scale=0.72)
    tm = np.linspace(0.0, 1.0, 100)
    ax.plot(
        bx + 5.7 + 10.6 * tm,
        by + 3.7 + 2.5 * _idealized_ap_burst(tm),
        color=st["single_trial_color"],
        linewidth=0.72,
        zorder=4.2,
    )
    ax.text(
        bx + 9.7,
        by + 2.0,
        "N files × n sweeps",
        fontsize=3.85,
        fontstyle="italic",
        color=MUTED,
        ha="center",
        zorder=4.4,
    )

    _arrow(ax, (bx + 19.3, by + 5.2), (bx + 22.1, by + 5.2), color=CHARCOAL, lw=0.75)

    # Compact Summary table + NWB export visual on right of Automated batch
    ex, ey, ew, eh = bx + 22.6, by + 1.1, 20.1, 8.3
    _soft_card(ax, ex, ey, ew, eh, fc="white", ec=HAIRLINE, lw=0.52, r=0.16, zorder=2.6)
    ax.text(
        ex + 1.0,
        ey + eh - 1.35,
        "Tables, traces & NWB",
        fontsize=4.05,
        fontweight="bold",
        color=INK,
        va="center",
        zorder=4,
    )

    # Left mini CSV rows
    tbl_x, tbl_y, tbl_w, tbl_h = ex + 0.9, ey + 0.85, 10.8, 5.1
    ax.add_patch(
        Rectangle((tbl_x, tbl_y), tbl_w, tbl_h, facecolor="white", edgecolor=HAIRLINE, linewidth=0.45, zorder=3.0)
    )
    ax.plot([tbl_x, tbl_x + tbl_w], [tbl_y + 3.4, tbl_y + 3.4], color=HAIRLINE, linewidth=0.42, zorder=3.2)
    ax.plot([tbl_x, tbl_x + tbl_w], [tbl_y + 1.7, tbl_y + 1.7], color=HAIRLINE, linewidth=0.42, zorder=3.2)
    ax.plot([tbl_x + 5.6, tbl_x + 5.6], [tbl_y, tbl_y + tbl_h], color=HAIRLINE, linewidth=0.42, zorder=3.2)
    for r_i, (c_name, c_val, is_h) in enumerate(
        (("file", "rms", True), ("cell1", "0.08", False), ("cell2", "0.10", False))
    ):
        ry_t = tbl_y + 4.25 - r_i * 1.7
        ax.text(
            tbl_x + 2.8,
            ry_t,
            c_name,
            fontsize=3.55,
            family="monospace",
            fontweight="bold" if is_h else "normal",
            color=INK if is_h else MUTED,
            ha="center",
            va="center",
            zorder=4,
        )
        ax.text(
            tbl_x + 8.2,
            ry_t,
            c_val,
            fontsize=3.55,
            family="monospace",
            fontweight="bold",
            color=SAGE if c_val == "0.10" else INK,
            ha="center",
            va="center",
            zorder=4,
        )

    # Right mini NWB 2.x cylinder archive
    nx_c, ny_c = ex + 15.8, ey + 3.8
    ax.add_patch(
        Rectangle((nx_c - 1.3, ny_c - 1.2), 2.6, 2.2, facecolor="white", edgecolor=CHARCOAL, linewidth=0.50, zorder=3.4)
    )
    ax.add_patch(
        Ellipse((nx_c, ny_c + 1.0), 2.6, 0.72, facecolor="white", edgecolor=CHARCOAL, linewidth=0.50, zorder=3.7)
    )
    ax.add_patch(
        Ellipse((nx_c, ny_c - 1.2), 2.6, 0.72, facecolor="white", edgecolor=CHARCOAL, linewidth=0.50, zorder=3.3)
    )
    ax.text(nx_c, ny_c - 0.15, "NWB", fontsize=3.45, fontweight="bold", color=INK, ha="center", va="center", zorder=4)
    ax.text(
        nx_c, ey + 1.25, "NWB 2.x", fontsize=3.65, fontweight="bold", color=CHARCOAL, ha="center", va="center", zorder=4
    )


def _draw_vector_check(ax, x: float, y: float, color: str = SAGE, lw: float = 0.85) -> None:
    """Draw a crisp platform-independent vector checkmark."""
    ax.plot([x, x + 0.34, x + 0.86], [y, y - 0.32, y + 0.38], color=color, linewidth=lw, zorder=4.8)


def _draw_assistant_header_block(ax, x: float, y: float, w: float, h: float) -> None:
    """Draw a clean white vendor-neutral MCP-compatible coding assistant header block."""
    _soft_card(ax, x, y, w, h, fc="white", ec=HAIRLINE, lw=0.55, r=0.18, zorder=3.0)
    gx, gy = x + 1.5, y + h / 2.0
    _soft_card(ax, gx - 0.8, gy - 0.65, 1.6, 1.3, fc="white", ec=CHARCOAL, lw=0.55, r=0.15, zorder=4.0)
    ax.plot([gx - 0.35, gx - 0.02, gx - 0.35], [gy + 0.28, gy, gy - 0.28], color=CHARCOAL, linewidth=0.65, zorder=4.4)
    ax.plot([gx + 0.10, gx + 0.44], [gy - 0.28, gy - 0.28], color=CHARCOAL, linewidth=0.65, zorder=4.4)
    ax.text(
        x + 3.0,
        gy,
        "Local MCP-compatible assistant",
        fontsize=4.15,
        fontweight="bold",
        color=INK,
        ha="left",
        va="center",
        zorder=4.5,
    )


def _draw_mcp_draft_stage(ax) -> None:
    """Draw Stage 1 (Left) of Panel C on pure white."""
    _soft_card(ax, 1.4, 2.8, 28.3, 26.8, fc="white", ec="#94A3B8", lw=0.60, r=0.22, zorder=2.0)
    ax.text(2.4, 27.6, "1. Plain-language prompt", fontsize=5.05, fontweight="bold", color=INK, va="center", zorder=4)

    _draw_assistant_header_block(ax, 2.3, 23.0, 26.5, 2.9)

    _soft_card(ax, 2.3, 7.6, 26.5, 14.5, fc="white", ec=HAIRLINE, lw=0.50, r=0.18, zorder=2.5)
    ax.text(3.2, 20.1, "Researcher prompt:", fontsize=4.05, fontweight="bold", color=CHARCOAL, va="center", zorder=4)
    prompt_lines = [
        '"Draft a Synaptipy plugin that',
        " subtracts mean baseline voltage",
        " from a response window (mV, s)",
        " with 2 draggable windows, and",
        ' test -65 to -59 mV (+6.0 mV)."',
    ]
    for idx, line in enumerate(prompt_lines):
        ax.text(3.1, 17.7 - idx * 2.15, line, fontsize=4.05, fontstyle="italic", color=INK, va="center", zorder=4)

    _soft_card(ax, 2.3, 3.8, 26.5, 2.7, fc="white", ec=HAIRLINE, lw=0.48, r=0.16, zorder=2.6)
    ax.text(
        15.55,
        5.15,
        "synaptipy-mcp: headless analysis & drafting",
        fontsize=3.5,
        family="monospace",
        color=CHARCOAL,
        ha="center",
        va="center",
        zorder=4,
    )


def _draw_docker_validator_stage(ax) -> None:
    """Draw Stage 2 (Centre) of Panel C on pure white with plain-language headings."""
    _arrow(ax, (30.0, 15.6), (32.8, 15.6), color=CHARCOAL, lw=0.80)
    ax.text(31.4, 17.3, "auto", fontsize=3.9, fontstyle="italic", color=MUTED, ha="center")

    dx, dy, dw, dh = 33.1, 2.8, 33.4, 26.8
    _soft_card(ax, dx, dy, dw, dh, fc="white", ec="#94A3B8", lw=0.60, r=0.22, zorder=2.0)
    ax.text(
        dx + 1.1,
        dy + dh - 2.0,
        "2. Automatic synthetic-trace test",
        fontsize=4.7,
        fontweight="bold",
        color=INK,
        va="center",
        zorder=4,
    )
    ax.text(
        dx + dw - 1.0,
        dy + dh - 2.0,
        "offline · no data shared",
        fontsize=3.55,
        fontstyle="italic",
        color=MUTED,
        ha="right",
        va="center",
        zorder=4,
    )

    px, py, pw, ph = dx + 1.2, dy + 11.6, dw - 2.4, 12.0
    _soft_card(ax, px, py, pw, ph, fc="white", ec=HAIRLINE, lw=0.52, r=0.18, zorder=2.5)
    ts = np.linspace(0.0, 1.0, 240)
    vs = np.where((ts >= 0.42) & (ts < 0.72), -59.0, -65.0)
    plot_w = pw - 8.2
    tx_map = px + 1.4 + plot_w * ts
    vy_map = py + 2.8 + (vs + 65.0) / 6.0 * 5.6

    st = resolve_live_software_plot_styles()
    bx0 = px + 1.4 + plot_w * 0.10
    bx1 = px + 1.4 + plot_w * 0.24
    rx0 = px + 1.4 + plot_w * 0.50
    rx1 = px + 1.4 + plot_w * 0.64
    ax.add_patch(
        Rectangle(
            (bx0, py + 1.0),
            bx1 - bx0,
            ph - 2.4,
            facecolor=st["baseline_overlay_color"],
            alpha=0.14,
            edgecolor="none",
            zorder=2.7,
        )
    )
    ax.add_patch(
        Rectangle(
            (rx0, py + 1.0),
            rx1 - rx0,
            ph - 2.4,
            facecolor=st["trace_overlay_color"],
            alpha=0.16,
            edgecolor="none",
            zorder=2.7,
        )
    )
    ax.plot(
        [bx0, bx1], [py + 2.8, py + 2.8], color=st["baseline_overlay_color"], linestyle="--", linewidth=0.75, zorder=3.4
    )
    ax.plot([rx0, rx1], [py + 8.4, py + 8.4], color=st["hv_line_color"], linestyle="--", linewidth=0.75, zorder=3.4)
    ax.plot(tx_map, vy_map, color=st["single_trial_color"], linewidth=0.98, zorder=3.6)

    brk_x = px + 1.4 + plot_w + 0.8
    ax.plot(
        [rx1, brk_x + 0.3],
        [py + 8.4, py + 8.4],
        color=st["hv_line_color"],
        alpha=0.55,
        linestyle=":",
        linewidth=0.55,
        zorder=3.2,
    )
    ax.plot(
        [px + 1.4 + plot_w, brk_x + 0.3],
        [py + 2.8, py + 2.8],
        color=st["baseline_overlay_color"],
        alpha=0.55,
        linestyle=":",
        linewidth=0.55,
        zorder=3.2,
    )
    _arrow(ax, (brk_x, py + 2.8), (brk_x, py + 8.4), color=st["hv_line_color"], lw=0.65, both=True, ms=4.2)
    ax.text(
        brk_x + 0.65,
        py + 6.1,
        "+6.0 mV",
        fontsize=4.05,
        fontweight="bold",
        color=darken_hex_for_label(st["hv_line_color"]),
        va="center",
        zorder=4,
    )
    ax.text(
        bx0,
        py + ph - 1.5,
        "Base (-65 mV)",
        fontsize=3.8,
        color=darken_hex_for_label(st["baseline_overlay_color"]),
        va="center",
        zorder=4,
    )
    ax.text(
        rx0 - 0.8,
        py + ph - 1.5,
        "Resp (-59 mV)",
        fontsize=3.8,
        color=darken_hex_for_label(st["hv_line_color"]),
        va="center",
        zorder=4,
    )

    sbx, sby = px + pw - 3.3, py + 1.2
    ax.plot([sbx, sbx + 2.0], [sby, sby], color=CHARCOAL, linewidth=0.8, zorder=4)
    ax.plot([sbx, sbx], [sby, sby + 1.8], color=CHARCOAL, linewidth=0.8, zorder=4)

    _soft_card(ax, px, dy + 1.1, pw, 9.5, fc="white", ec=HAIRLINE, lw=0.52, r=0.18, zorder=2.5)
    checks = [
        ("Expected +6.00 mV = GUI & Batch (+6.00 mV)", dy + 8.3),
        ("Null control: 0.00 mV when windows overlap", dy + 5.7),
        ("Channel unit check: ΔF/F trace rejected", dy + 3.1),
    ]
    for label, cy_i in checks:
        _draw_vector_check(ax, px + 1.0, cy_i, color=SAGE, lw=0.9)
        ax.text(px + 2.35, cy_i, label, fontsize=4.05, color=INK, va="center", zorder=4)


def _draw_gui_review_stage(ax) -> None:
    """Draw Stage 3 (Right) of Panel C on pure white."""
    _arrow(ax, (66.8, 15.6), (69.8, 15.6), color=CHARCOAL, lw=0.80)
    ax.text(68.3, 17.3, "report", fontsize=3.9, fontstyle="italic", color=MUTED, ha="center")

    rx, ry, rw, rh = 70.1, 9.4, 28.5, 20.2
    _soft_card(ax, rx, ry, rw, rh, fc="white", ec=CHARCOAL, lw=0.65, r=0.22, zorder=2.5)
    ax.text(
        rx + 1.2,
        ry + rh - 2.0,
        "3. Help > Review Plugin Drafts",
        fontsize=4.8,
        fontweight="bold",
        color=INK,
        va="center",
        zorder=4,
    )

    tab_specs = [
        (rx + 1.1, 8.2, "Definition", False),
        (rx + 9.5, 7.2, "Source", False),
        (rx + 16.9, 10.4, "Validation", True),
    ]
    ty = ry + rh - 5.2
    for tx_i, tw_i, tlbl, act in tab_specs:
        ax.add_patch(
            Rectangle(
                (tx_i, ty),
                tw_i,
                2.2,
                facecolor="white",
                edgecolor=CHARCOAL if act else HAIRLINE,
                linewidth=0.55,
                zorder=3.0,
            )
        )
        if act:
            ax.plot([tx_i, tx_i + tw_i], [ty + 2.2, ty + 2.2], color=INK, linewidth=1.2, zorder=3.5)
        ax.text(
            tx_i + tw_i / 2.0,
            ty + 1.1,
            tlbl,
            fontsize=4.05,
            fontweight="bold" if act else "normal",
            color=INK if act else MUTED,
            ha="center",
            va="center",
            zorder=4,
        )

    _soft_card(ax, rx + 1.1, ry + 4.8, rw - 2.2, 9.8, fc="white", ec=HAIRLINE, lw=0.50, r=0.18, zorder=2.8)
    ax.text(
        rx + 1.9,
        ry + 12.4,
        "Step Delta V  (2/2 tests passed)",
        fontsize=4.1,
        fontweight="bold",
        color=SAGE,
        va="center",
    )
    ax.text(
        rx + 1.9,
        ry + 9.9,
        "Expected: +6.00 mV | Actual: +6.00 mV",
        fontsize=3.65,
        family="monospace",
        color=INK,
        va="center",
    )
    ax.text(
        rx + 1.9,
        ry + 7.2,
        "Review summary & Python code to approve",
        fontsize=3.95,
        fontstyle="italic",
        color=MUTED,
        va="center",
    )

    _soft_card(ax, rx + 3.8, ry + 1.0, rw - 7.6, 2.8, fc="white", ec=CHARCOAL, lw=0.60, r=0.18, zorder=3.2)
    ax.text(
        rx + rw / 2.0,
        ry + 2.4,
        "Install Reviewed Revision",
        fontsize=4.35,
        fontweight="bold",
        color=INK,
        ha="center",
        va="center",
        zorder=4,
    )
    _draw_cursor_pointer(ax, rx + rw - 4.7, ry + 1.5, scale=0.72, zorder=6)

    _arrow(ax, (rx + rw / 2.0, ry + 0.8), (rx + rw / 2.0, 6.8), color=CHARCOAL, lw=0.75)
    _soft_card(ax, rx + 1.1, 2.8, rw - 2.2, 3.8, fc="white", ec="#94A3B8", lw=0.55, r=0.18, zorder=2.8)
    _draw_vector_check(ax, rx + 2.0, 4.7, color=SAGE, lw=0.85)
    ax.text(
        rx + 3.3,
        4.7,
        "Enabled in GUI, Batch & MCP (A, B)",
        fontsize=3.85,
        fontweight="bold",
        color=INK,
        va="center",
        zorder=4,
    )


def draw_panel_c_mcp_workflow(ax) -> None:
    """Draw Panel C on pure white with plain researcher-facing language."""
    ax.set_xlim(*PANEL_1_1_XLIM)
    ax.set_ylim(*PANEL_1_1_C_YLIM)
    ax.set_aspect("equal")
    ax.axis("off")

    _soft_card(ax, 0.2, 0.8, 99.6, 33.4, fc="white", ec="#CBD5E1", lw=0.60, r=0.25, zorder=0.5, clip_on=False)
    ax.text(
        1.8,
        31.9,
        "Plain-language plugin drafting, automatic synthetic-trace testing, and code review",
        fontsize=7.0,
        fontweight="bold",
        color=INK,
        va="center",
    )

    _draw_mcp_draft_stage(ax)
    _draw_docker_validator_stage(ax)
    _draw_gui_review_stage(ax)


def draw_panel_b_lifecycle(ax) -> None:
    """Draw Panel B (Option B1): Your Python plugin -> Saved settings -> (Interactive GUI | Automated batch)."""
    ax.set_xlim(*PANEL_1_1_XLIM)
    ax.set_ylim(*PANEL_1_1_B_YLIM)
    ax.set_aspect("equal")
    ax.axis("off")

    _soft_card(ax, 0.2, 0.6, 99.6, 35.4, fc="white", ec="#CBD5E1", lw=0.60, r=0.25, zorder=0.5, clip_on=False)

    ax.text(
        1.8,
        33.6,
        "Same plugin runs in the GUI and in headless workflows",
        fontsize=7.0,
        fontweight="bold",
        color=INK,
        va="center",
    )

    _draw_plugin_stage_b(ax)
    _draw_saved_settings_stage_b(ax)
    _draw_parallel_modes_stage_b(ax)


def _scale_axis_fonts(ax, factor: float) -> None:
    """Uniformly scale text sizes on *ax* after widening from legacy GridSpec margins to full 6.93 in page width."""
    for txt in ax.texts:
        txt.set_fontsize(txt.get_fontsize() * factor)


def build_extended_data_figure_1_1() -> None:
    """Verify codebase contract and export Extended Data Figure 1-1 at exact 6.93 in (4158 px @ 600 DPI) width."""
    verify_live_architecture_contract()
    set_paper_styles()

    w_fig_in = ENEURO_TWO_COL_IN
    pad_x_in = 0.05
    w_content_in = w_fig_in - 2.0 * pad_x_in
    data_w = PANEL_1_1_XLIM[1] - PANEL_1_1_XLIM[0]
    in_per_unit = w_content_in / data_w

    h_a_in = (PANEL_1_1_A_YLIM[1] - PANEL_1_1_A_YLIM[0]) * in_per_unit
    h_b_in = (PANEL_1_1_B_YLIM[1] - PANEL_1_1_B_YLIM[0]) * in_per_unit
    h_c_in = (PANEL_1_1_C_YLIM[1] - PANEL_1_1_C_YLIM[0]) * in_per_unit

    bot_pad_in = 0.05
    row_gap_in = 0.24
    top_pad_in = 0.21
    h_fig_in = bot_pad_in + h_c_in + row_gap_in + h_b_in + row_gap_in + h_a_in + top_pad_in

    y_c_in = bot_pad_in
    y_b_in = y_c_in + h_c_in + row_gap_in
    y_a_in = y_b_in + h_b_in + row_gap_in

    fig = plt.figure(figsize=(w_fig_in, h_fig_in), facecolor="white")

    def _place_label(letter: str, y_top_in: float) -> None:
        fig.text(
            pad_x_in / w_fig_in,
            (y_top_in + 0.032) / h_fig_in,
            letter,
            fontsize=PANEL_LABEL_SIZE,
            fontweight="bold",
            color="#000000",
            ha="left",
            va="bottom",
        )

    ax_a = fig.add_axes([pad_x_in / w_fig_in, y_a_in / h_fig_in, w_content_in / w_fig_in, h_a_in / h_fig_in])
    draw_panel_a_anatomy(ax_a)
    _scale_axis_fonts(ax_a, 1.15)
    _place_label("A", y_a_in + h_a_in)

    ax_b = fig.add_axes([pad_x_in / w_fig_in, y_b_in / h_fig_in, w_content_in / w_fig_in, h_b_in / h_fig_in])
    draw_panel_b_lifecycle(ax_b)
    _scale_axis_fonts(ax_b, 1.15)
    _place_label("B", y_b_in + h_b_in)

    ax_c = fig.add_axes([pad_x_in / w_fig_in, y_c_in / h_fig_in, w_content_in / w_fig_in, h_c_in / h_fig_in])
    draw_panel_c_mcp_workflow(ax_c)
    _scale_axis_fonts(ax_c, 1.15)
    _place_label("C", y_c_in + h_c_in)

    out_dir = REPO_ROOT / "paper" / "figures"
    out_dir.mkdir(parents=True, exist_ok=True)
    png_path = out_dir / "extended_data_figure_1_1.png"
    svg_path = out_dir / "extended_data_figure_1_1.svg"

    fig.savefig(png_path, dpi=600, facecolor="white")
    with plt.rc_context({"svg.fonttype": "none"}):
        fig.savefig(svg_path, facecolor="white")
    plt.close(fig)
    print(f"Saved {png_path} and {svg_path}")


if __name__ == "__main__":
    build_extended_data_figure_1_1()
    sys.stdout.flush()
    sys.stderr.flush()
    if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
        os._exit(0)
