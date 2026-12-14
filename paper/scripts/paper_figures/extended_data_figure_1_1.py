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
from plot_utils import ENEURO_TWO_COL_IN, PANEL_LABEL_SIZE, set_paper_styles  # noqa: E402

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
        seg = data[(time_arr >= float(params.get("t0", 0.0))) & (time_arr <= float(params.get("t1", 0.05)))]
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
    abf_path = REPO_ROOT / "examples" / "data" / "2023_04_11_0021.abf"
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

    tab.close()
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
    """Draw a miniature pyramidal soma + recording micropipette scientific emblem."""
    # Apical and basal dendrites
    ax.plot([x, x], [y + 0.9 * scale, y + 2.3 * scale], color=OCHRE, linewidth=0.75, zorder=4.2)
    ax.plot([x, x - 0.7 * scale], [y + 1.8 * scale, y + 2.4 * scale], color=OCHRE, linewidth=0.55, zorder=4.2)
    ax.plot([x, x + 0.7 * scale], [y + 1.7 * scale, y + 2.3 * scale], color=OCHRE, linewidth=0.55, zorder=4.2)
    ax.plot(
        [x - 0.55 * scale, x - 1.15 * scale],
        [y - 0.6 * scale, y - 1.25 * scale],
        color=OCHRE,
        linewidth=0.55,
        zorder=4.2,
    )
    ax.plot(
        [x + 0.55 * scale, x + 1.15 * scale],
        [y - 0.6 * scale, y - 1.25 * scale],
        color=OCHRE,
        linewidth=0.55,
        zorder=4.2,
    )
    soma = Polygon(
        [(x - 0.85 * scale, y - 0.7 * scale), (x + 0.85 * scale, y - 0.7 * scale), (x, y + 1.05 * scale)],
        closed=True,
        facecolor=OCHRE_SOFT,
        edgecolor=OCHRE,
        linewidth=0.7,
        zorder=4.4,
    )
    ax.add_patch(soma)
    # Glass patch pipette approaching soma from upper-left
    pip = Polygon(
        [
            (x - 2.1 * scale, y + 1.9 * scale),
            (x - 1.65 * scale, y + 2.25 * scale),
            (x - 0.22 * scale, y + 0.25 * scale),
            (x - 0.38 * scale, y + 0.05 * scale),
        ],
        closed=True,
        facecolor="white",
        edgecolor=CHARCOAL,
        linewidth=0.55,
        zorder=4.6,
    )
    ax.add_patch(pip)


def _draw_spinbox_icon(ax, x: float, y: float, w: float, h: float, text: str) -> None:
    """Draw a tactile technical illustration of a numeric spinbox control."""
    _soft_card(ax, x, y, w, h, fc="white", ec=SLATE_MID, lw=0.7, r=0.35, zorder=3.2)
    bx = x + w - 2.15
    ax.add_patch(Rectangle((bx, y + 0.08), 2.07, h - 0.16, facecolor=SURFACE, edgecolor="none", zorder=3.3))
    ax.plot([bx, bx], [y, y + h], color=HAIRLINE, linewidth=0.55, zorder=3.5)
    ax.plot([bx, x + w], [y + h / 2.0, y + h / 2.0], color=HAIRLINE, linewidth=0.55, zorder=3.5)
    ax.text(x + 0.85, y + h / 2.0, text, fontsize=5.2, family="monospace", color=INK, va="center", zorder=4)
    cx = (bx + x + w) / 2.0
    uy, dy = y + h * 0.73, y + h * 0.27
    ax.add_patch(Polygon([(cx - 0.42, uy - 0.26), (cx + 0.42, uy - 0.26), (cx, uy + 0.34)], facecolor=SLATE, zorder=4))
    ax.add_patch(Polygon([(cx - 0.42, dy + 0.26), (cx + 0.42, dy + 0.26), (cx, dy - 0.34)], facecolor=SLATE, zorder=4))


def _draw_combo_icon(ax, x: float, y: float, w: float, h: float, text: str, show_menu: bool = False) -> None:
    """Draw a tactile technical illustration of a dropdown selector (optionally unfolded)."""
    _soft_card(ax, x, y, w, h, fc="white", ec=SLATE_MID, lw=0.7, r=0.35, zorder=4.0)
    bx = x + w - 2.15
    ax.add_patch(Rectangle((bx, y + 0.08), 2.07, h - 0.16, facecolor=SURFACE, edgecolor="none", zorder=4.1))
    ax.plot([bx, bx], [y, y + h], color=HAIRLINE, linewidth=0.55, zorder=4.2)
    ax.text(x + 0.85, y + h / 2.0, text, fontsize=5.2, family="monospace", color=INK, va="center", zorder=4.5)
    cx, cy = (bx + x + w) / 2.0, y + h / 2.0
    ax.add_patch(
        Polygon([(cx - 0.46, cy + 0.26), (cx + 0.46, cy + 0.26), (cx, cy - 0.36)], facecolor=SLATE, zorder=4.5)
    )
    if show_menu:
        mh = 3.7
        _soft_card(ax, x, y - mh - 0.15, w - 0.4, mh, fc="white", ec=HAIRLINE, lw=0.55, r=0.3, zorder=3.2)
        ax.add_patch(Rectangle((x + 0.2, y - 1.95), w - 0.8, 1.65, facecolor=SLATE_SOFT, edgecolor="none", zorder=3.3))
        ax.plot([x + 0.65, x + 0.95, x + 1.45], [y - 1.12, y - 1.38, y - 0.85], color=SLATE, linewidth=0.75, zorder=3.9)
        ax.text(
            x + 1.85,
            y - 1.1,
            "linear",
            fontsize=4.55,
            family="monospace",
            fontweight="bold",
            color=SLATE,
            va="center",
            zorder=3.8,
        )
        ax.text(x + 1.85, y - 2.9, "mean", fontsize=4.55, family="monospace", color=MUTED, va="center", zorder=3.8)


def _draw_checkbox_icon(ax, x: float, y: float, s: float, label: str, fs: float = 5.4) -> None:
    """Draw a pleasant filled-slate boolean checkbox control with crisp white checkmark."""
    _soft_card(ax, x, y, s, s, fc=SLATE, ec=SLATE, lw=0.65, r=0.32, zorder=3.5)
    ax.plot(
        [x + 0.38, x + s * 0.44, x + s - 0.34],
        [y + s * 0.50, y + 0.36, y + s - 0.36],
        color="white",
        linewidth=0.95,
        zorder=4.2,
    )
    ax.text(x + s + 0.95, y + s / 2.0, label, fontsize=fs, color=INK, va="center", zorder=4)


def _draw_callout_badge(
    ax, x_right: float, x_dot: float, y: float, label: str, color: str, tint: str, glyph: str
) -> None:
    """Draw an illustrated anatomical callout pill + glyph + dot-leader (pill ---•)."""
    ax.plot([x_right + 0.35, x_dot], [y, y], color=color, linewidth=0.65, zorder=4)
    ax.add_patch(Circle((x_dot, y), radius=0.35, facecolor=color, edgecolor="white", linewidth=0.4, zorder=5))

    # Mini circular emblem on the left of the callout label
    gx = 1.65
    ax.add_patch(Circle((gx, y), radius=1.15, facecolor=tint, edgecolor=color, linewidth=0.6, zorder=4.2))
    if glyph == "REG":
        ax.add_patch(
            Rectangle(
                (gx - 0.52, y - 0.48),
                1.04,
                0.96,
                facecolor="white",
                edgecolor=color,
                linewidth=0.55,
                linestyle="--",
                zorder=4.8,
            )
        )
    else:
        fs_g = 5.4 if glyph == "f" else 4.5
        st_g = "italic" if glyph == "f" else "normal"
        ax.text(
            gx,
            y,
            glyph,
            fontsize=fs_g,
            fontstyle=st_g,
            fontweight="bold",
            color=color,
            ha="center",
            va="center",
            zorder=4.8,
        )
    ax.text(
        x_right,
        y,
        label,
        fontsize=5.15,
        color=color,
        fontweight="bold",
        ha="right",
        va="center",
        linespacing=1.15,
        zorder=5,
    )


def _draw_folded_doc(
    ax, x: float, y: float, w: float, h: float, fold: float = 1.75, fc: str = "white", ec: str = SLATE
) -> None:
    """Draw a vector folded-corner specification sheet."""
    body = Polygon(
        [(x, y), (x + w, y), (x + w, y + h - fold), (x + w - fold, y + h), (x, y + h)],
        closed=True,
        facecolor=fc,
        edgecolor=ec,
        linewidth=0.7,
        zorder=3,
    )
    flap = Polygon(
        [(x + w - fold, y + h), (x + w - fold, y + h - fold), (x + w, y + h - fold)],
        closed=True,
        facecolor=SLATE_SOFT,
        edgecolor=ec,
        linewidth=0.6,
        zorder=3.5,
    )
    ax.add_patch(body)
    ax.add_patch(flap)


PANEL_1_1_XLIM = (0.2, 99.8)
PANEL_1_1_A_YLIM = (0.6, 36.0)
PANEL_1_1_B_YLIM = (0.6, 38.8)
PANEL_1_1_C_YLIM = (0.8, 34.2)


def draw_panel_a_anatomy(ax) -> None:
    """Draw Panel A: anatomical dissection of a plugin & visual schema-to-widget synthesis."""
    ax.set_xlim(*PANEL_1_1_XLIM)
    ax.set_ylim(*PANEL_1_1_A_YLIM)
    ax.set_aspect("equal")
    ax.axis("off")

    # Subtle background mist zones grouping left & right halves symmetrically across [0.2, 99.8]
    _soft_card(ax, 0.2, 0.6, 49.2, 35.4, fc=PANEL_MIST, ec="#E3E9F0", lw=0.6, r=1.0, zorder=0.5, clip_on=False)
    _soft_card(ax, 50.6, 0.6, 49.2, 35.4, fc=PANEL_MIST, ec="#E3E9F0", lw=0.6, r=1.0, zorder=0.5, clip_on=False)

    ax.text(1.6, 33.5, "Declarative plugin anatomy", fontsize=7.1, fontweight="bold", color=INK, va="center")

    ax.text(52.2, 33.5, "Automatic schema-to-widget synthesis", fontsize=7.1, fontweight="bold", color=INK, va="center")

    # --- Left half: Illustrated script editor card + semantic tints + callout badges ---
    sx, sy, sw, sh = 16.0, 1.6, 32.7, 29.8
    _soft_card(ax, sx, sy, sw, sh, fc="white", ec=HAIRLINE, lw=0.7, r=0.7, zorder=1.5)
    # Editor top filename bar
    ax.add_patch(Rectangle((sx + 0.1, sy + sh - 2.5), sw - 0.2, 2.4, facecolor=SURFACE, edgecolor="none", zorder=1.7))
    ax.plot([sx, sx + sw], [sy + sh - 2.5, sy + sh - 2.5], color=HAIRLINE, linewidth=0.55, zorder=1.9)
    for dx, dc in ((1.1, "#E29587"), (2.1, "#E6C786"), (3.1, "#8CC0B4")):
        ax.add_patch(Circle((sx + dx, sy + sh - 1.3), radius=0.32, facecolor=dc, edgecolor="none", zorder=2.2))
    ax.text(
        sx + 4.3,
        sy + sh - 1.3,
        "~/.synaptipy/plugins/rms_noise.py",
        fontsize=4.55,
        family="monospace",
        color=MUTED,
        va="center",
        zorder=2.2,
    )

    # Line-number gutter
    ax.add_patch(Rectangle((sx + 0.1, sy + 0.1), 2.3, sh - 2.6, facecolor="#FAFBFD", edgecolor="none", zorder=1.6))
    ax.plot([sx + 2.4, sx + 2.4], [sy, sy + sh - 2.5], color="#EDF1F5", linewidth=0.5, zorder=1.8)

    # Semantic highlight bands inside editor body
    _soft_card(ax, sx + 2.7, 24.4, sw - 3.1, 2.1, fc=SURFACE, ec="none", lw=0.0, r=0.35, zorder=1.8)
    _soft_card(ax, sx + 2.7, 13.0, sw - 3.1, 10.9, fc=SLATE_SOFT, ec="none", lw=0.0, r=0.4, zorder=1.8)
    _soft_card(ax, sx + 2.7, 8.3, sw - 3.1, 4.2, fc=CORAL_SOFT, ec="none", lw=0.0, r=0.4, zorder=1.8)
    _soft_card(ax, sx + 2.7, 2.3, sw - 3.1, 5.4, fc=SAGE_SOFT, ec="none", lw=0.0, r=0.4, zorder=1.8)

    blueprint_lines = [
        ("@AnalysisRegistry.register(", INK, "bold", 27.6),
        (' "rms_noise", label="RMS Noise",', CHARCOAL, "normal", 25.4),
        (" ui_params=[", SLATE, "bold", 22.8),
        ('  {"name": "t0", "type": "float",', INK, "normal", 20.7),
        ('   "min": 0.0, "max": 0.5},', MUTED, "normal", 18.7),
        ('  {"name": "mode", "type": "choice",', INK, "normal", 16.7),
        ('   "choices": ["linear", "mean"]},', MUTED, "normal", 14.8),
        ('  {"name": "ptp", "type": "bool"}],', INK, "normal", 13.5),
        (' plots=[{"type": "interactive_region",', CORAL, "bold", 11.2),
        ('         "data": ["t0", "t1"]}])', MUTED, "normal", 9.2),
        ("def rms_noise(V, t, fs, **params):", SAGE, "bold", 6.1),
        (' return {"rms_mv": float(...)}', CHARCOAL, "normal", 3.7),
    ]
    for idx, (txt, col, wt, yy) in enumerate(blueprint_lines, start=1):
        ax.text(
            sx + 1.25,
            yy,
            f"{idx:2d}",
            fontsize=3.9,
            family="monospace",
            color=GUTTER,
            ha="center",
            va="center",
            zorder=2.5,
        )
        ax.text(sx + 2.9, yy, txt, fontsize=4.35, family="monospace", fontweight=wt, color=col, va="center", zorder=3)

    # Illustrated anatomical callouts with mini glyphs in left margin
    _draw_callout_badge(ax, 14.3, 16.3, 25.4, "Registry ID &\nGUI tab label", CHARCOAL, SURFACE, "ID")
    _draw_callout_badge(ax, 14.3, 16.3, 18.4, "Typed widget\nschema", SLATE, SLATE_SOFT, "UI")
    _draw_callout_badge(ax, 14.3, 16.3, 10.3, "Interactive plot\nbinding", CORAL, CORAL_SOFT, "REG")
    _draw_callout_badge(ax, 14.3, 16.3, 5.0, "Pure-Python\narray kernel", SAGE, SAGE_SOFT, "f")

    # --- Right half: 4 illustrated schema chips -> tactile vector controls ---
    for div_y in (24.0, 15.6, 9.5):
        ax.plot([52.2, 98.4], [div_y, div_y], color="#E4EAF0", linewidth=0.55, zorder=1)

    # Row 1: Bounded numeric spinbox + visual slider track
    _soft_card(ax, 52.2, 25.4, 20.6, 5.4, fc="white", ec=SLATE_MID, lw=0.55, r=0.5, zorder=2)
    ax.text(
        53.1,
        29.1,
        'type: "float" | "int"',
        fontsize=4.95,
        family="monospace",
        fontweight="bold",
        color=SLATE,
        va="center",
        zorder=3,
    )
    ax.text(
        53.1, 26.8, "min, max, step, default", fontsize=4.85, fontstyle="italic", color=MUTED, va="center", zorder=3
    )
    _arrow(ax, (73.3, 28.2), (76.8, 28.2), color=SLATE, lw=0.8)
    _draw_spinbox_icon(ax, 77.6, 27.6, 12.2, 2.9, "0.05 s")
    # Bounded range slider visual underneath spinbox
    ax.plot([78.0, 89.4], [25.6, 25.6], color=HAIRLINE, linewidth=1.2, solid_capstyle="round", zorder=3)
    ax.plot([78.0, 81.4], [25.6, 25.6], color=SLATE, linewidth=1.4, solid_capstyle="round", zorder=3.5)
    ax.add_patch(Circle((81.4, 25.6), radius=0.48, facecolor="white", edgecolor=SLATE, linewidth=0.9, zorder=4))
    ax.text(90.8, 29.0, "SpinBox", fontsize=5.1, fontweight="bold", color=SLATE, va="center")
    ax.text(90.8, 25.6, "[0.0, 0.5]", fontsize=4.65, family="monospace", color=MUTED, va="center")

    # Row 2: Choice dropdown with highlighted open menu
    _soft_card(ax, 52.2, 17.5, 20.6, 5.2, fc="white", ec=SLATE_MID, lw=0.55, r=0.5, zorder=2)
    ax.text(
        53.1,
        21.1,
        'type: "choice"',
        fontsize=4.95,
        family="monospace",
        fontweight="bold",
        color=SLATE,
        va="center",
        zorder=3,
    )
    ax.text(
        53.1, 18.8, 'choices: ["linear", "mean"]', fontsize=4.75, fontstyle="italic", color=MUTED, va="center", zorder=3
    )
    _arrow(ax, (73.3, 20.8), (76.8, 20.8), color=SLATE, lw=0.8)
    _draw_combo_icon(ax, 77.6, 20.1, 12.2, 2.75, "linear", show_menu=True)
    ax.text(90.8, 21.4, "ComboBox", fontsize=5.1, fontweight="bold", color=SLATE, va="center")

    # Row 3: Boolean toggle checkbox
    _soft_card(ax, 52.2, 10.4, 20.6, 4.3, fc="white", ec=SLATE_MID, lw=0.55, r=0.5, zorder=2)
    ax.text(
        53.1,
        13.3,
        'type: "bool"',
        fontsize=4.95,
        family="monospace",
        fontweight="bold",
        color=SLATE,
        va="center",
        zorder=3,
    )
    ax.text(53.1, 11.4, "default: True | False", fontsize=4.85, fontstyle="italic", color=MUTED, va="center", zorder=3)
    _arrow(ax, (73.3, 12.5), (76.8, 12.5), color=SLATE, lw=0.8)
    _draw_checkbox_icon(ax, 77.6, 11.4, 2.2, "Peak-to-peak", fs=5.25)
    ax.text(90.8, 12.5, "CheckBox", fontsize=5.1, fontweight="bold", color=SLATE, va="center")

    # Row 4: Mini chart card with draggable region handles & cursor pointer
    _soft_card(ax, 52.2, 2.2, 20.6, 6.2, fc="white", ec=CORAL_MID, lw=0.55, r=0.5, zorder=2)
    ax.text(
        53.1,
        6.4,
        'plots: [{"type": ...}]',
        fontsize=4.95,
        family="monospace",
        fontweight="bold",
        color=CORAL,
        va="center",
        zorder=3,
    )
    ax.text(
        53.1, 4.0, "interactive_region, hlines", fontsize=4.85, fontstyle="italic", color=MUTED, va="center", zorder=3
    )
    _arrow(ax, (73.3, 5.3), (76.8, 5.3), color=CORAL, lw=0.8)

    _soft_card(ax, 77.6, 1.8, 20.8, 6.9, fc="white", ec=HAIRLINE, lw=0.6, r=0.45, zorder=2)
    tw = np.linspace(0.0, 1.0, 180)
    vw = _idealized_ap_burst(tw)
    ax.add_patch(Rectangle((78.7, 2.2), 4.5, 6.1, facecolor=CORAL_SOFT, edgecolor="none", zorder=2.3))
    for hx in (78.7, 83.2):
        ax.plot([hx, hx], [2.2, 8.3], color=CORAL, linestyle="--", linewidth=0.65, zorder=3.5)
        ax.add_patch(Circle((hx, 5.2), radius=0.38, facecolor="white", edgecolor=CORAL, linewidth=0.7, zorder=4))
    ax.plot(78.3 + 18.8 * tw, 3.3 + 4.3 * vw, color=INK, linewidth=0.8, zorder=3.2)
    _arrow(ax, (79.0, 7.6), (82.9, 7.6), color=CORAL, lw=0.55, both=True, ms=4.3)
    _draw_cursor_pointer(ax, 83.35, 4.9, scale=0.85, zorder=6)
    ax.text(
        97.7,
        2.55,
        "Draggable region",
        fontsize=4.65,
        fontstyle="italic",
        color=CORAL,
        ha="right",
        va="center",
        zorder=5,
    )


def _draw_gui_wireframe(ax) -> None:
    """Draw left stage of Panel B: pleasant vector desktop GUI illustration."""
    wx, wy, ww, wh = 1.4, 5.2, 32.6, 28.6
    tab_y, tab_h = wy + wh - 3.1, 3.1
    _soft_card(ax, wx, wy, ww, wh - tab_h + 0.4, fc="white", ec=CHARCOAL, lw=0.75, r=0.55, zorder=2)

    tabs = [
        (wx, 7.5, "Intrinsic", False),
        (wx + 7.5, 6.3, "Spikes", False),
        (wx + 13.8, 7.2, "Synaptic", False),
        (wx + 21.0, 11.6, "+ RMS Noise", True),
    ]
    for tx, tw_i, tlabel, active in tabs:
        fc = "white" if active else SURFACE
        tc = SLATE if active else MUTED
        wt = "bold" if active else "normal"
        ax.add_patch(Rectangle((tx, tab_y), tw_i, tab_h, facecolor=fc, edgecolor=CHARCOAL, linewidth=0.6, zorder=2.5))
        if active:
            ax.plot([tx + 0.15, tx + tw_i - 0.15], [tab_y, tab_y], color="white", linewidth=1.2, zorder=2.8)
            ax.plot([tx, tx + tw_i], [tab_y + tab_h, tab_y + tab_h], color=SLATE, linewidth=1.5, zorder=3)
        ax.text(
            tx + tw_i / 2.0,
            tab_y + tab_h / 2.0,
            tlabel,
            fontsize=4.85,
            fontweight=wt,
            color=tc,
            ha="center",
            va="center",
            zorder=3.5,
        )

    # Left control sidebar card
    _soft_card(ax, wx + 0.8, wy + 0.9, 11.0, wh - tab_h - 1.8, fc=PANEL_MIST, ec=HAIRLINE, lw=0.55, r=0.45, zorder=2.3)
    ax.text(
        wx + 1.4, 27.6, "t0", fontsize=4.65, family="monospace", fontweight="bold", color=SLATE, va="center", zorder=3
    )
    _draw_spinbox_icon(ax, wx + 3.7, 26.4, 7.4, 2.3, "0.00")
    ax.text(
        wx + 1.4, 24.1, "t1", fontsize=4.65, family="monospace", fontweight="bold", color=SLATE, va="center", zorder=3
    )
    _draw_spinbox_icon(ax, wx + 3.7, 22.9, 7.4, 2.3, "0.05")
    ax.text(
        wx + 1.4, 20.6, "mode", fontsize=4.4, family="monospace", fontweight="bold", color=SLATE, va="center", zorder=3
    )
    _draw_combo_icon(ax, wx + 4.6, 19.4, 6.5, 2.3, "lin")
    _draw_checkbox_icon(ax, wx + 1.5, 16.0, 1.75, "Peak-to-peak", fs=4.45)

    # Tactile Save JSON button
    _soft_card(ax, wx + 1.4, 7.2, 9.8, 3.0, fc=SLATE_SOFT, ec=SLATE, lw=0.7, r=0.4, zorder=3)
    ax.text(
        wx + 5.8, 8.7, "Save JSON", fontsize=4.75, fontweight="bold", color=SLATE, ha="center", va="center", zorder=4
    )
    ax.add_patch(Polygon([(wx + 9.7, 9.1), (wx + 9.7, 8.3), (wx + 10.35, 8.7)], facecolor=SLATE, zorder=4.2))

    # Right interactive waveform plot canvas with subtle grid, ghost sweep, and mini scale bar
    cx, cy, cw, ch_h = wx + 12.5, wy + 1.3, 19.2, wh - tab_h - 2.8
    _soft_card(ax, cx, cy, cw, ch_h, fc="white", ec=HAIRLINE, lw=0.55, r=0.35, zorder=2.3)
    for gx in np.linspace(cx + 3.2, cx + cw - 2.0, 5):
        ax.plot([gx, gx], [cy + 0.3, cy + ch_h - 0.3], color="#F1F5F9", linewidth=0.45, zorder=2.35)
    for gy in np.linspace(cy + 3.2, cy + ch_h - 3.0, 4):
        ax.plot([cx + 0.3, cx + cw - 0.3], [gy, gy], color="#F1F5F9", linewidth=0.45, zorder=2.35)

    t = np.linspace(0.0, 1.0, 260)
    v = _idealized_ap_burst(t)
    v_sub = _idealized_subthreshold(t, amp=-0.16)

    rx0, rx1 = cx + 1.0, cx + 5.1
    ax.add_patch(Rectangle((rx0, cy + 0.6), rx1 - rx0, ch_h - 2.4, facecolor=CORAL_SOFT, edgecolor="none", zorder=2.4))
    for rx in (rx0, rx1):
        ax.plot([rx, rx], [cy + 0.6, cy + ch_h - 1.8], color=CORAL, linestyle="--", linewidth=0.65, zorder=3.5)
        ax.add_patch(
            Circle((rx, cy + ch_h * 0.48), radius=0.38, facecolor="white", edgecolor=CORAL, linewidth=0.7, zorder=4)
        )

    # Ghost subthreshold sweep + dashed mean overlay + crisp primary AP burst
    ax.plot(cx + 1.0 + (cw - 2.0) * t, cy + 4.4 + 13.2 * v_sub, color="#CBD5E1", linewidth=0.6, zorder=2.9)
    ax.plot([cx + 0.6, cx + cw - 0.6], [cy + 4.4, cy + 4.4], color=CORAL, linestyle=":", linewidth=0.7, zorder=3.1)
    ax.plot(cx + 1.0 + (cw - 2.0) * t, cy + 4.4 + 13.5 * v, color=INK, linewidth=0.9, zorder=3.4)
    _draw_cursor_pointer(ax, rx1 + 0.15, cy + ch_h * 0.45, scale=0.78, zorder=5.5)

    # Mini electrophysiology L-scale bar inside plot corner
    sbx, sby = cx + cw - 3.6, cy + 1.25
    ax.plot([sbx, sbx + 2.3], [sby, sby], color=CHARCOAL, linewidth=0.85, zorder=4)
    ax.plot([sbx, sbx], [sby, sby + 2.2], color=CHARCOAL, linewidth=0.85, zorder=4)

    # Bidirectional sync arc cleanly above window
    _arrow(ax, (wx + 11.4, 27.6), (rx0 + 2.0, 27.2), color=CORAL, lw=0.7, rad=-0.30, both=True, ms=4.8)
    ax.text(
        17.1,
        29.4,
        "2-way sync",
        fontsize=4.7,
        fontweight="bold",
        fontstyle="italic",
        color=CORAL,
        ha="center",
        va="center",
        zorder=5,
    )

    ax.text(
        wx + ww / 2.0,
        2.3,
        "Interactive tuning on representative sweep",
        fontsize=5.35,
        fontstyle="italic",
        color=MUTED,
        ha="center",
    )


def _draw_batch_and_outputs(ax) -> None:
    """Draw middle & right stages of Panel B: JSON state, multi-file cohort, Sage shared kernel, outputs."""
    # Lower path: Save JSON -> folded pipeline.json specification sheet
    _arrow(ax, (12.6, 8.7), (39.0, 8.7), color=SLATE, lw=0.8)
    ax.text(36.65, 10.1, "serialise", fontsize=4.35, fontweight="bold", fontstyle="italic", color=SLATE, ha="center")

    _draw_folded_doc(ax, 39.3, 4.7, 12.0, 11.0, fold=1.55, fc="white", ec=SLATE)
    ax.add_patch(
        Rectangle((39.85, 12.9), 2.0, 1.55, facecolor=SLATE_SOFT, edgecolor=SLATE_MID, linewidth=0.45, zorder=3.8)
    )
    ax.text(
        40.85,
        13.68,
        "{ }",
        fontsize=4.05,
        family="monospace",
        fontweight="bold",
        color=SLATE,
        ha="center",
        va="center",
        zorder=4.2,
    )
    ax.text(
        42.15, 13.68, "pipeline.json", fontsize=4.25, fontweight="bold", color=SLATE, ha="left", va="center", zorder=4
    )
    ax.text(
        40.0,
        10.9,
        '"rms_noise"',
        fontsize=4.3,
        family="monospace",
        fontweight="bold",
        color=SAGE,
        va="center",
        zorder=4,
    )
    ax.text(40.0, 8.8, "t0: 0.00", fontsize=4.3, family="monospace", color=CHARCOAL, va="center", zorder=4)
    ax.text(40.0, 6.8, "t1: 0.05", fontsize=4.3, family="monospace", color=CHARCOAL, va="center", zorder=4)

    # Multi-recording cohort stack + neuron/pipette emblem + format tabs (x = 53.6..65.8)
    _arrow(ax, (51.5, 9.8), (53.4, 9.8), color=SLATE, lw=0.8)
    fmt_badges = [("NWB", 1.3, OCHRE_SOFT), ("WCP", 0.65, "#F5EFE4"), ("ABF", 0.0, "white")]
    for fmt_lbl, off, c_fc in fmt_badges:
        rx, ry = 53.7 + off, 5.0 + off
        _soft_card(ax, rx, ry, 10.6, 10.3, fc=c_fc, ec=OCHRE, lw=0.65, r=0.4, zorder=3.0 + (1.3 - off))

    # Format mini-pills + neuron-pipette emblem + multi-sweep traces on front card
    for idx, tag in enumerate(("ABF", "WCP", "NWB")):
        bx = 54.25 + idx * 3.2
        ax.add_patch(
            Rectangle((bx, 13.2), 2.9, 1.5, facecolor=OCHRE_SOFT, edgecolor=OCHRE_MID, linewidth=0.45, zorder=4.8)
        )
        ax.text(bx + 1.45, 13.95, tag, fontsize=3.9, fontweight="bold", color=OCHRE, ha="center", va="center", zorder=5)

    _draw_neuron_pipette_glyph(ax, 55.6, 9.9, scale=0.83)
    tm = np.linspace(0.0, 1.0, 110)
    ax.plot(57.2 + 6.4 * tm, 9.1 + 3.3 * _idealized_ap_burst(tm), color=INK, linewidth=0.7, zorder=4.8)
    ax.plot(57.2 + 6.4 * tm, 8.4 + 2.5 * _idealized_subthreshold(tm), color=OCHRE_MID, linewidth=0.55, zorder=4.6)
    ax.text(59.0, 6.1, "N files × n sweeps", fontsize=4.3, fontstyle="italic", color=OCHRE, ha="center", zorder=4.9)
    ax.text(59.5, 2.3, "BatchAnalysisEngine", fontsize=5.35, fontweight="bold", color=INK, ha="center")

    # Parallel non-crossing upper lanes between GUI and Shared Kernel
    _arrow(ax, (66.7, 26.0), (34.3, 27.1), color=CORAL, lw=0.7, ls="--", rad=0.04)
    ax.text(
        50.5,
        28.6,
        "metrics & plot overlays",
        fontsize=4.85,
        fontweight="bold",
        fontstyle="italic",
        color=CORAL,
        ha="center",
    )

    _arrow(ax, (34.3, 23.2), (66.7, 22.1), color=SAGE, lw=0.85)
    ax.text(
        50.5, 20.6, "live preview (single / averaged sweep)", fontsize=4.8, fontstyle="italic", color=SAGE, ha="center"
    )

    # Parallel worker arrows from BatchAnalysisEngine into Shared Kernel
    _arrow(ax, (65.9, 11.4), (66.9, 18.0), color=SAGE, lw=0.85, rad=-0.12)
    ax.text(65.6, 17.8, "workers", fontsize=4.25, fontstyle="italic", color=SAGE, ha="right")

    # Central Shared Python Kernel (Botanical Sage computational core)
    kx, ky, kw, kh = 67.0, 14.8, 17.2, 12.6
    _soft_card(ax, kx, ky, kw, kh, fc=SAGE_SOFT, ec=SAGE, lw=1.0, r=0.75, zorder=3.5)
    ax.add_patch(
        Circle((kx + 2.1, ky + kh - 2.2), radius=1.1, facecolor="white", edgecolor=SAGE, linewidth=0.65, zorder=4)
    )
    ax.text(
        kx + 2.1,
        ky + kh - 2.2,
        "f",
        fontsize=5.6,
        fontstyle="italic",
        fontweight="bold",
        color=SAGE,
        ha="center",
        va="center",
        zorder=4.5,
    )
    ax.text(
        kx + 3.7, ky + kh - 2.2, "Shared Kernel", fontsize=5.35, fontweight="bold", color=SAGE, va="center", zorder=4.5
    )

    # White inner code pill + vector check mark
    _soft_card(ax, kx + 0.85, ky + 4.3, kw - 1.7, 3.5, fc="white", ec=SAGE_MID, lw=0.55, r=0.4, zorder=3.8)
    ax.text(
        kx + kw / 2.0,
        ky + 6.05,
        "rms_noise(V, t, ...)",
        fontsize=4.1,
        family="monospace",
        fontweight="bold",
        color=INK,
        ha="center",
        va="center",
        zorder=4.2,
    )
    ck_x, ck_y = kx + 1.15, ky + 2.1
    ax.plot([ck_x, ck_x + 0.36, ck_x + 0.90], [ck_y, ck_y - 0.34, ck_y + 0.40], color=SAGE, linewidth=0.9, zorder=4.4)
    ax.text(
        kx + 2.35,
        ky + 2.1,
        "1 code path (GUI = Batch)",
        fontsize=4.05,
        fontweight="bold",
        color=SAGE,
        ha="left",
        va="center",
        zorder=4.2,
    )

    # Output 1 (Top-Right): Illustrated Zebra-Striped Tidy CSV Data Table
    _arrow(ax, (84.5, 23.0), (86.7, 26.8), color=OCHRE, lw=0.8)
    tx, ty, tw_o, th_o = 87.0, 22.0, 12.2, 11.0
    _soft_card(ax, tx, ty, tw_o, th_o, fc="white", ec=OCHRE, lw=0.7, r=0.45, zorder=3)
    ax.add_patch(
        Rectangle((tx + 0.1, ty + th_o - 2.5), tw_o - 0.2, 2.4, facecolor=OCHRE_SOFT, edgecolor="none", zorder=3.1)
    )
    ax.plot([tx, tx + tw_o], [ty + th_o - 2.5, ty + th_o - 2.5], color=OCHRE_MID, linewidth=0.55, zorder=3.3)
    ax.text(
        tx + tw_o / 2.0,
        ty + th_o - 1.3,
        "Tidy CSV table",
        fontsize=4.8,
        fontweight="bold",
        color=OCHRE,
        ha="center",
        va="center",
        zorder=4,
    )

    ax.add_patch(Rectangle((tx + 0.15, ty + 4.3), tw_o - 0.3, 2.0, facecolor=PANEL_MIST, edgecolor="none", zorder=3.1))
    ax.add_patch(Rectangle((tx + 0.15, ty + 0.3), tw_o - 0.3, 2.0, facecolor=PANEL_MIST, edgecolor="none", zorder=3.1))
    for ry in (ty + 2.3, ty + 4.3, ty + 6.3):
        ax.plot([tx, tx + tw_o], [ry, ry], color=HAIRLINE, linewidth=0.45, zorder=3.3)
    for cx_l in (tx + 4.4, tx + 7.8):
        ax.plot([cx_l, cx_l], [ty, ty + th_o - 2.5], color=HAIRLINE, linewidth=0.45, zorder=3.3)

    headers_and_rows = [
        ("file", "swp", "rms", True),
        ("cell1", "17", "0.08", False),
        ("cell1", "18", "0.10", False),
        ("cell2", "01", "0.09", False),
    ]
    for idx, (c0, c1, c2, is_hdr) in enumerate(headers_and_rows):
        yy = ty + 7.4 - idx * 2.05
        wt = "bold" if is_hdr else "normal"
        col_r = SAGE if (not is_hdr and c1 == "18") else (INK if is_hdr else CHARCOAL)
        ax.text(
            tx + 2.2,
            yy,
            c0,
            fontsize=3.95,
            family="monospace",
            fontweight=wt,
            color=MUTED if not is_hdr else INK,
            ha="center",
            va="center",
            zorder=4,
        )
        ax.text(
            tx + 6.1,
            yy,
            c1,
            fontsize=3.95,
            family="monospace",
            fontweight=wt,
            color=MUTED if not is_hdr else INK,
            ha="center",
            va="center",
            zorder=4,
        )
        ax.text(
            tx + 10.0,
            yy,
            c2,
            fontsize=3.95,
            family="monospace",
            fontweight="bold" if c1 == "18" else wt,
            color=col_r,
            ha="center",
            va="center",
            zorder=4,
        )

    # Output 2 (Bottom-Right): Illustrated NWB 2.x Layered HDF5 Container
    _arrow(ax, (84.5, 18.8), (86.7, 13.8), color=OCHRE, lw=0.8)
    nx, ny, nw, nh = 87.0, 5.6, 12.2, 11.8
    _soft_card(ax, nx, ny, nw, nh, fc="white", ec=OCHRE, lw=0.7, r=0.45, zorder=3)
    ax.add_patch(
        Rectangle((nx + 0.1, ny + nh - 3.3), nw - 0.2, 3.2, facecolor=OCHRE_SOFT, edgecolor="none", zorder=3.1)
    )
    ax.plot([nx, nx + nw], [ny + nh - 3.3, ny + nh - 3.3], color=OCHRE_MID, linewidth=0.55, zorder=3.2)

    ax.add_patch(
        Rectangle((nx + 1.0, ny + 9.3), 2.1, 1.4, facecolor="white", edgecolor=OCHRE, linewidth=0.55, zorder=3.5)
    )
    ax.add_patch(
        Ellipse((nx + 2.05, ny + 10.7), 2.1, 0.65, facecolor=OCHRE_SOFT, edgecolor=OCHRE, linewidth=0.55, zorder=3.8)
    )
    ax.add_patch(
        Ellipse((nx + 2.05, ny + 9.3), 2.1, 0.65, facecolor="white", edgecolor=OCHRE, linewidth=0.55, zorder=3.4)
    )
    ax.text(nx + 3.9, ny + 10.0, "NWB 2.x", fontsize=4.8, fontweight="bold", color=OCHRE, va="center", zorder=4)

    ax.plot([nx + 1.4, nx + 1.4, nx + 2.55], [ny + 7.6, ny + 5.7, ny + 5.7], color=CHARCOAL, linewidth=0.55, zorder=3.6)
    ax.plot([nx + 1.4, nx + 1.4, nx + 2.55], [ny + 5.7, ny + 2.5, ny + 2.5], color=CHARCOAL, linewidth=0.55, zorder=3.6)
    ax.text(
        nx + 2.8, ny + 5.7, "/acquisition", fontsize=3.95, family="monospace", color=CHARCOAL, va="center", zorder=4
    )
    ts_mini = np.linspace(0.0, 1.0, 50)
    ax.plot(
        nx + 3.0 + 5.3 * ts_mini,
        ny + 3.9 + 1.0 * _idealized_ap_burst(ts_mini),
        color=SLATE_MID,
        linewidth=0.5,
        zorder=4,
    )
    ax.text(
        nx + 2.8,
        ny + 2.3,
        "/processing",
        fontsize=3.95,
        family="monospace",
        fontweight="bold",
        color=SAGE,
        va="center",
        zorder=4,
    )


def _draw_vector_check(ax, x: float, y: float, color: str = SAGE, lw: float = 0.85) -> None:
    """Draw a crisp platform-independent vector checkmark."""
    ax.plot([x, x + 0.34, x + 0.86], [y, y - 0.32, y + 0.38], color=color, linewidth=lw, zorder=4.8)


def _draw_assistant_header_block(ax, x: float, y: float, w: float, h: float) -> None:
    """Draw a single vendor-neutral MCP-compatible coding assistant header block."""
    _soft_card(ax, x, y, w, h, fc=SLATE_SOFT, ec=SLATE_MID, lw=0.6, r=0.42, zorder=3.0)
    gx, gy = x + 1.5, y + h / 2.0
    _soft_card(ax, gx - 0.8, gy - 0.65, 1.6, 1.3, fc="white", ec=SLATE, lw=0.6, r=0.22, zorder=4.0)
    ax.plot([gx - 0.35, gx - 0.02, gx - 0.35], [gy + 0.28, gy, gy - 0.28], color=SLATE, linewidth=0.7, zorder=4.4)
    ax.plot([gx + 0.10, gx + 0.44], [gy - 0.28, gy - 0.28], color=SLATE, linewidth=0.7, zorder=4.4)
    ax.text(
        x + 3.0,
        gy,
        "Local MCP-compatible assistant",
        fontsize=4.15,
        fontweight="bold",
        color=SLATE,
        ha="left",
        va="center",
        zorder=4.5,
    )


def _draw_mcp_draft_stage(ax) -> None:
    """Draw Stage 1 (Left) of Panel C: vendor-neutral MCP client + plain-English researcher prompt."""
    _soft_card(ax, 1.4, 2.8, 28.3, 26.8, fc="white", ec=SLATE_MID, lw=0.7, r=0.6, zorder=2.0)
    ax.text(2.4, 27.6, "1. Plain-language prompt", fontsize=5.05, fontweight="bold", color=SLATE, va="center", zorder=4)

    # Single vendor-neutral MCP assistant block
    _draw_assistant_header_block(ax, 2.3, 23.0, 26.5, 2.9)

    # Natural-language researcher prompt bubble
    _soft_card(ax, 2.3, 7.6, 26.5, 14.5, fc=PANEL_MIST, ec=HAIRLINE, lw=0.55, r=0.45, zorder=2.5)
    ax.text(3.2, 20.1, "Researcher prompt:", fontsize=4.05, fontweight="bold", color=CHARCOAL, va="center", zorder=4)
    prompt_lines = [
        '"Draft a Synaptipy plugin that',
        " subtracts mean baseline voltage",
        " from a response window (mV, s)",
        " with 2 draggable windows, and",
        ' test -65 to -59 mV (+6.0 mV)."',
    ]
    for idx, line in enumerate(prompt_lines):
        ax.text(
            3.1,
            17.7 - idx * 2.15,
            line,
            fontsize=4.05,
            fontstyle="italic",
            color=INK,
            va="center",
            zorder=4,
        )

    # Subtle 1-time local MCP link pill at bottom of prompt stage
    _soft_card(ax, 2.3, 3.8, 26.5, 2.7, fc=SLATE_SOFT, ec=SLATE_MID, lw=0.5, r=0.35, zorder=2.6)
    ax.text(
        15.55,
        5.15,
        "1-time MCP setup: synaptipy-mcp",
        fontsize=3.7,
        family="monospace",
        color=SLATE,
        ha="center",
        va="center",
        zorder=4,
    )


def _draw_docker_validator_stage(ax) -> None:
    """Draw Stage 2 (Centre) of Panel C: automated behind-the-scenes container validation."""
    _arrow(ax, (30.0, 15.6), (32.8, 15.6), color=SAGE, lw=0.85)
    ax.text(31.4, 17.3, "auto", fontsize=3.9, fontstyle="italic", color=SAGE, ha="center")

    dx, dy, dw, dh = 33.1, 2.8, 33.4, 26.8
    _soft_card(ax, dx, dy, dw, dh, fc=SAGE_SOFT, ec=SAGE, lw=0.9, r=0.7, zorder=2.0)
    ax.text(
        dx + 1.2,
        dy + dh - 2.0,
        "2. Automated sandbox check",
        fontsize=4.95,
        fontweight="bold",
        color=SAGE,
        va="center",
        zorder=4,
    )
    ax.text(
        dx + dw - 1.1,
        dy + dh - 2.0,
        "offline · no disk mounts",
        fontsize=3.7,
        fontstyle="italic",
        color=MUTED,
        ha="right",
        va="center",
        zorder=4,
    )

    # Inner synthetic waveform card with mathematically computed step (-65 mV -> -59 mV)
    px, py, pw, ph = dx + 1.2, dy + 11.6, dw - 2.4, 12.0
    _soft_card(ax, px, py, pw, ph, fc="white", ec=SAGE_MID, lw=0.55, r=0.45, zorder=2.5)
    ts = np.linspace(0.0, 1.0, 240)
    vs = np.where((ts >= 0.42) & (ts < 0.72), -59.0, -65.0)
    plot_w = pw - 8.2
    tx_map = px + 1.4 + plot_w * ts
    vy_map = py + 2.8 + (vs + 65.0) / 6.0 * 5.6

    # Shaded baseline [0.10, 0.24] and response [0.50, 0.64] test windows
    bx0 = px + 1.4 + plot_w * 0.10
    bx1 = px + 1.4 + plot_w * 0.24
    rx0 = px + 1.4 + plot_w * 0.50
    rx1 = px + 1.4 + plot_w * 0.64
    ax.add_patch(Rectangle((bx0, py + 1.0), bx1 - bx0, ph - 2.4, facecolor=SLATE_SOFT, edgecolor="none", zorder=2.7))
    ax.add_patch(Rectangle((rx0, py + 1.0), rx1 - rx0, ph - 2.4, facecolor=CORAL_SOFT, edgecolor="none", zorder=2.7))
    ax.plot([bx0, bx1], [py + 2.8, py + 2.8], color=SLATE, linestyle="--", linewidth=0.7, zorder=3.4)
    ax.plot([rx0, rx1], [py + 8.4, py + 8.4], color=CORAL, linestyle="--", linewidth=0.7, zorder=3.4)
    ax.plot(tx_map, vy_map, color=INK, linewidth=0.95, zorder=3.6)

    # Delta V bracket cleanly in right margin + L-scale bar
    brk_x = px + 1.4 + plot_w + 0.8
    ax.plot([rx1, brk_x + 0.3], [py + 8.4, py + 8.4], color=CORAL_MID, linestyle=":", linewidth=0.55, zorder=3.2)
    ax.plot(
        [px + 1.4 + plot_w, brk_x + 0.3],
        [py + 2.8, py + 2.8],
        color=CORAL_MID,
        linestyle=":",
        linewidth=0.55,
        zorder=3.2,
    )
    _arrow(ax, (brk_x, py + 2.8), (brk_x, py + 8.4), color=CORAL, lw=0.65, both=True, ms=4.2)
    ax.text(brk_x + 0.65, py + 6.1, "+6.0 mV", fontsize=4.05, fontweight="bold", color=CORAL, va="center", zorder=4)
    ax.text(bx0, py + ph - 1.5, "Base (-65 mV)", fontsize=3.8, color=SLATE, va="center", zorder=4)
    ax.text(rx0 - 0.8, py + ph - 1.5, "Resp (-59 mV)", fontsize=3.8, color=CORAL, va="center", zorder=4)

    sbx, sby = px + pw - 3.3, py + 1.2
    ax.plot([sbx, sbx + 2.0], [sby, sby], color=CHARCOAL, linewidth=0.8, zorder=4)
    ax.plot([sbx, sbx], [sby, sby + 1.8], color=CHARCOAL, linewidth=0.8, zorder=4)

    # Verification checklist pill inside container (plain user-readable outcomes)
    _soft_card(ax, px, dy + 1.1, pw, 9.5, fc="white", ec=SAGE_MID, lw=0.55, r=0.45, zorder=2.5)
    checks = [
        ("Expected +6.00 mV = GUI & Batch (+6.00 mV)", dy + 8.3),
        ("Null control: 0.00 mV when windows overlap", dy + 5.7),
        ("Unit guard: incompatible ΔF/F trace rejected", dy + 3.1),
    ]
    for label, cy_i in checks:
        _draw_vector_check(ax, px + 1.0, cy_i, color=SAGE, lw=0.9)
        ax.text(px + 2.35, cy_i, label, fontsize=4.05, color=INK, va="center", zorder=4)


def _draw_gui_review_stage(ax) -> None:
    """Draw Stage 3 (Right) of Panel C: 1-click researcher approval in Help > Review Plugin Drafts."""
    _arrow(ax, (66.8, 15.6), (69.8, 15.6), color=SAGE, lw=0.85)
    ax.text(68.3, 17.3, "report", fontsize=3.9, fontstyle="italic", color=SAGE, ha="center")

    rx, ry, rw, rh = 70.1, 9.4, 28.5, 20.2
    _soft_card(ax, rx, ry, rw, rh, fc="white", ec=CHARCOAL, lw=0.75, r=0.55, zorder=2.5)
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

    # Dialog tabs: Definition | Source | Validation (active)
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
                facecolor="white" if act else SURFACE,
                edgecolor=HAIRLINE,
                linewidth=0.55,
                zorder=3.0,
            )
        )
        if act:
            ax.plot([tx_i, tx_i + tw_i], [ty + 2.2, ty + 2.2], color=SAGE, linewidth=1.3, zorder=3.5)
        ax.text(
            tx_i + tw_i / 2.0,
            ty + 1.1,
            tlbl,
            fontsize=4.05,
            fontweight="bold" if act else "normal",
            color=SAGE if act else MUTED,
            ha="center",
            va="center",
            zorder=4,
        )

    _soft_card(ax, rx + 1.1, ry + 4.8, rw - 2.2, 9.8, fc=PANEL_MIST, ec=HAIRLINE, lw=0.5, r=0.35, zorder=2.8)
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

    # Install Reviewed Revision button
    _soft_card(ax, rx + 3.8, ry + 1.0, rw - 7.6, 2.8, fc=SLATE_SOFT, ec=SLATE, lw=0.7, r=0.4, zorder=3.2)
    ax.text(
        rx + rw / 2.0,
        ry + 2.4,
        "Install Reviewed Revision",
        fontsize=4.35,
        fontweight="bold",
        color=SLATE,
        ha="center",
        va="center",
        zorder=4,
    )
    _draw_cursor_pointer(ax, rx + rw - 4.7, ry + 1.5, scale=0.72, zorder=6)

    # Ready in Analyser & Batch
    _arrow(ax, (rx + rw / 2.0, ry + 0.8), (rx + rw / 2.0, 6.8), color=OCHRE, lw=0.8)
    _soft_card(ax, rx + 1.1, 2.8, rw - 2.2, 3.8, fc=OCHRE_SOFT, ec=OCHRE, lw=0.65, r=0.45, zorder=2.8)
    _draw_vector_check(ax, rx + 2.0, 4.7, color=OCHRE, lw=0.85)
    ax.text(
        rx + 3.3,
        4.7,
        "Live in Analyser tab & Batch (A, B)",
        fontsize=4.05,
        fontweight="bold",
        color=OCHRE,
        va="center",
        zorder=4,
    )


def draw_panel_c_mcp_workflow(ax) -> None:
    """Draw Panel C: user-facing natural-language MCP drafting, automated synthetic validation, and GUI review."""
    ax.set_xlim(*PANEL_1_1_XLIM)
    ax.set_ylim(*PANEL_1_1_C_YLIM)
    ax.set_aspect("equal")
    ax.axis("off")

    _soft_card(ax, 0.2, 0.8, 99.6, 33.4, fc=PANEL_MIST, ec="#E3E9F0", lw=0.6, r=1.0, zorder=0.5, clip_on=False)
    ax.text(
        1.6,
        31.9,
        "Natural-language plugin drafting, automated synthetic validation and one-click approval",
        fontsize=7.1,
        fontweight="bold",
        color=INK,
        va="center",
    )

    _draw_mcp_draft_stage(ax)
    _draw_docker_validator_stage(ax)
    _draw_gui_review_stage(ax)


def draw_panel_b_lifecycle(ax) -> None:
    """Draw Panel B: illustrated end-to-end interactive and headless batch execution lifecycle."""
    ax.set_xlim(*PANEL_1_1_XLIM)
    ax.set_ylim(*PANEL_1_1_B_YLIM)
    ax.set_aspect("equal")
    ax.axis("off")

    _soft_card(ax, 0.2, 0.6, 99.6, 38.2, fc=PANEL_MIST, ec="#E3E9F0", lw=0.6, r=1.0, zorder=0.5, clip_on=False)

    ax.text(
        1.6,
        36.4,
        "Single-source interactive tuning and headless batch execution",
        fontsize=7.1,
        fontweight="bold",
        color=INK,
        va="center",
    )

    _draw_gui_wireframe(ax)
    _draw_batch_and_outputs(ax)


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
