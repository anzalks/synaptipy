"""Clean, illustrative vector schematic for Figure 1A.

Designed with minimal, well-contained labels and rich vector iconography
(patch-clamp soma/pipette, folded file icons, noisy-to-clean filter stages,
biophysical waveform tiles, desktop GUI window, JSON config node, and
multi-file batch/NWB/CSV icons) so zero text ever clips or spills over.
"""

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.patches import Circle, Ellipse, FancyArrowPatch, FancyBboxPatch, Polygon, Rectangle

# Accessible, high-contrast scientific palette
INK = "#162A3D"
MUTED = "#556B7D"
CARD_BG = "#F8FAFC"
CARD_EDGE = "#CBD5E1"

BLUE = "#1565C0"
BLUE_SOFT = "#E8F1FB"
BLUE_LINE = "#90CAF9"

TEAL = "#00796B"
TEAL_SOFT = "#E4F4F1"
TEAL_LINE = "#80CBC4"

PURPLE = "#5E35B1"
PURPLE_SOFT = "#EFEBF9"
PURPLE_LINE = "#B39DDB"

AMBER = "#C65D00"
AMBER_SOFT = "#FFF3E4"
AMBER_LINE = "#FFCC80"

CRIMSON = "#C62828"


def _rbox(ax, x, y, w, h, fc=CARD_BG, ec=CARD_EDGE, lw=1.0, r=1.4, zorder=2):
    patch = FancyBboxPatch(
        (x, y),
        w,
        h,
        boxstyle=f"round,pad=0.0,rounding_size={r}",
        facecolor=fc,
        edgecolor=ec,
        linewidth=lw,
        zorder=zorder,
    )
    ax.add_patch(patch)
    return patch


def _stage_header(ax, x, y, w, h, color, num_str, title, scale):
    _rbox(ax, x, y, w, h, fc=color, ec="none", lw=0.0, r=1.0, zorder=3)
    cx = x + 2.15
    cy = y + h / 2.0
    ax.add_patch(Circle((cx, cy), radius=1.15, facecolor="white", edgecolor="none", zorder=4))
    ax.text(cx, cy, num_str, fontsize=5.3 * scale, color=color, weight="bold", ha="center", va="center", zorder=5)
    ax.text(
        x + w / 2.0 + 1.35,
        cy,
        title,
        fontsize=5.45 * scale,
        color="white",
        weight="bold",
        ha="center",
        va="center",
        zorder=5,
    )


def _arrow(ax, p0, p1, color=INK, lw=1.5, rad=0.0, ms=9.5):
    ax.add_patch(
        FancyArrowPatch(
            p0,
            p1,
            connectionstyle=f"arc3,rad={rad}",
            arrowstyle="-|>",
            mutation_scale=ms,
            linewidth=lw,
            color=color,
            shrinkA=0,
            shrinkB=0,
            zorder=6,
        )
    )


def _file_icon(ax, x, y, w, h, label, color, soft_bg, scale):
    """Draw a folded-corner document icon with a short centered format tag."""
    fold = min(w, h) * 0.26
    body = Polygon(
        [(x, y), (x + w, y), (x + w, y + h - fold), (x + w - fold, y + h), (x, y + h)],
        closed=True,
        facecolor="white",
        edgecolor=color,
        linewidth=0.85,
        zorder=3.5,
    )
    flap = Polygon(
        [(x + w - fold, y + h), (x + w - fold, y + h - fold), (x + w, y + h - fold)],
        closed=True,
        facecolor=soft_bg,
        edgecolor=color,
        linewidth=0.7,
        zorder=3.8,
    )
    ax.add_patch(body)
    ax.add_patch(flap)
    ax.add_patch(Rectangle((x + 0.35, y + 0.45), w - 0.7, h * 0.42, facecolor=soft_bg, edgecolor="none", zorder=3.6))
    ax.text(
        x + w / 2.0,
        y + h * 0.27,
        label,
        fontsize=4.7 * scale,
        color=color,
        weight="bold",
        ha="center",
        va="center",
        zorder=5,
    )


def _draw_import_card(ax, scale):
    """Stage 1: Neuron + patch pipette illustration, file icons, multi-sweep trace."""
    x0, y0, w, h = 1.3, 23.0, 21.6, 39.5
    _rbox(ax, x0, y0, w, h, fc=CARD_BG, ec=BLUE_LINE, lw=0.9)
    _stage_header(ax, x0 + 0.8, y0 + h - 4.7, w - 1.6, 3.8, BLUE, "1", "IMPORT", scale)

    # Mini patch-clamp neuron soma + glass recording pipette illustration
    soma_x, soma_y = 4.4, 53.0
    # Apical + basal dendrites
    ax.plot([soma_x, soma_x], [soma_y + 1.2, soma_y + 3.3], color=BLUE, lw=1.1, zorder=3.8)
    ax.plot([soma_x, soma_x - 1.0], [soma_y + 2.6, soma_y + 3.5], color=BLUE, lw=0.8, zorder=3.8)
    ax.plot([soma_x, soma_x + 1.0], [soma_y + 2.5, soma_y + 3.4], color=BLUE, lw=0.8, zorder=3.8)
    ax.plot([soma_x - 0.75, soma_x - 1.65], [soma_y - 0.8, soma_y - 1.85], color=BLUE, lw=0.8, zorder=3.8)
    ax.plot([soma_x + 0.75, soma_x + 1.65], [soma_y - 0.8, soma_y - 1.85], color=BLUE, lw=0.8, zorder=3.8)
    soma = Polygon(
        [(soma_x - 1.25, soma_y - 1.0), (soma_x + 1.25, soma_y - 1.0), (soma_x, soma_y + 1.5)],
        closed=True,
        facecolor=BLUE_SOFT,
        edgecolor=BLUE,
        linewidth=0.95,
        zorder=4,
    )
    ax.add_patch(soma)
    # Glass patch pipette approaching soma from top-left (well clear of card border)
    pipette = Polygon(
        [(2.35, 55.6), (2.95, 56.1), (soma_x - 0.28, soma_y + 0.35), (soma_x - 0.48, soma_y + 0.1)],
        closed=True,
        facecolor="white",
        edgecolor=INK,
        linewidth=0.75,
        zorder=4.5,
    )
    ax.add_patch(pipette)

    # 3 crisp file-type document icons with generous horizontal padding
    _file_icon(ax, 7.2, 50.2, 4.75, 5.6, "ABF", BLUE, BLUE_SOFT, scale * 0.78)
    _file_icon(ax, 12.35, 50.2, 4.75, 5.6, "NWB", BLUE, BLUE_SOFT, scale * 0.73)
    _file_icon(ax, 17.5, 50.2, 4.65, 5.6, "+30", MUTED, "#EDF2F7", scale * 0.78)

    # Clean waveform canvas (purely visual multi-sweep traces)
    _rbox(ax, 2.5, 28.4, 19.2, 20.2, fc="white", ec="#DCE5EC", lw=0.75, r=0.9, zorder=3)
    t = np.linspace(0.0, 1.0, 360)
    in_step = (t >= 0.18) & (t <= 0.78)
    t_s = np.clip(t - 0.18, 0.0, None)
    t_off = np.clip(t - 0.78, 0.0, None)

    # Hyperpolarizing sag sweep
    v_sag = np.where(in_step, -3.2 * (1.0 - np.exp(-t_s / 0.04)) + 1.1 * (1.0 - np.exp(-t_s / 0.18)), 0.0)
    v_sag[t > 0.78] = -2.1 * np.exp(-t_off[t > 0.78] / 0.05) + 0.45 * np.exp(-t_off[t > 0.78] / 0.1)
    ax.plot(3.4 + 17.4 * t, 36.6 + v_sag, color="#7BA7D7", lw=1.0, zorder=3.8)

    # Passive subthreshold sweep
    v_sub = np.where(in_step, -1.4 * (1.0 - np.exp(-t_s / 0.05)), 0.0)
    v_sub[t > 0.78] = -1.4 * np.exp(-t_off[t > 0.78] / 0.05)
    ax.plot(3.4 + 17.4 * t, 37.0 + v_sub, color="#A3C4E6", lw=0.9, zorder=3.7)

    # Suprathreshold spiking sweep
    v_spk = np.where(in_step, 1.6 * (1.0 - np.exp(-t_s / 0.04)), 0.0)
    v_spk[t > 0.78] = 1.2 * np.exp(-t_off[t > 0.78] / 0.05)
    for st in (0.27, 0.41, 0.56, 0.71):
        v_spk += 8.2 * np.exp(-(((t - st) / 0.011) ** 2))
        v_spk -= 1.6 * np.exp(-(((t - (st + 0.024)) / 0.02) ** 2))
    ax.plot(3.4 + 17.4 * t, 37.4 + v_spk, color=BLUE, lw=1.2, zorder=4.2)

    # Step command bar underneath
    i_step = np.where(in_step, 1.0, 0.0)
    ax.plot(3.4 + 17.4 * t, 30.2 + 1.1 * i_step, color=AMBER, lw=0.95, zorder=4)

    ax.text(
        x0 + w / 2.0,
        25.5,
        "Multi-Format I/O",
        fontsize=5.0 * scale,
        color=INK,
        weight="bold",
        ha="center",
        va="center",
        zorder=5,
    )


def _draw_condition_card(ax, scale):
    """Stage 2: Visual noisy-drifted waveform -> clean zero-phase conditioned waveform."""
    x0, y0, w, h = 25.3, 23.0, 21.6, 39.5
    _rbox(ax, x0, y0, w, h, fc=CARD_BG, ec=TEAL_LINE, lw=0.9)
    _stage_header(ax, x0 + 0.8, y0 + h - 4.7, w - 1.6, 3.8, TEAL, "2", "FILTER", scale)

    # Top mini-box: Raw noisy + drifted trace with stimulus artifact spike
    _rbox(ax, 26.5, 46.8, 19.2, 9.4, fc="white", ec="#DCE5EC", lw=0.75, r=0.8, zorder=3)
    t = np.linspace(0.0, 1.0, 300)
    rng = np.random.default_rng(7)
    dt = np.maximum(t - 0.36, 0.0)
    psc = np.where(t >= 0.36, -4.5 * (1.0 - np.exp(-dt / 0.02)) * np.exp(-dt / 0.14), 0.0)
    artifact = 3.6 * np.exp(-(((t - 0.33) / 0.005) ** 2)) - 2.4 * np.exp(-(((t - 0.338) / 0.005) ** 2))
    noisy = psc + artifact + 1.8 * (t - 0.3) + 0.65 * np.sin(2 * np.pi * 15 * t) + rng.normal(0, 0.32, t.size)
    ax.plot(27.3 + 17.6 * t, 51.5 + noisy * 0.66, color="#8FA3B3", lw=0.8, zorder=4)
    ax.text(27.4, 54.4, "Raw", fontsize=4.5 * scale, color=MUTED, weight="bold", va="center", zorder=5)

    # Filter badge with generous vertical clearance above and below so arrows never touch the pill
    ax.plot([36.1, 36.1], [46.7, 45.2], color=TEAL, lw=1.2, zorder=4)
    _rbox(ax, 27.9, 42.1, 16.4, 3.0, fc=TEAL_SOFT, ec=TEAL_LINE, lw=0.75, r=0.7, zorder=4.5)
    ax.text(
        36.1,
        43.6,
        "Bessel / Comb",
        fontsize=4.5 * scale,
        color=TEAL,
        weight="bold",
        ha="center",
        va="center",
        zorder=5,
    )
    _arrow(ax, (36.1, 42.0), (36.1, 39.7), color=TEAL, lw=1.2, ms=5.8)

    # Bottom mini-box: Clean zero-overshoot trace with shaded epoch & baseline
    _rbox(ax, 26.5, 28.4, 19.2, 11.1, fc="white", ec="#DCE5EC", lw=0.75, r=0.8, zorder=3)
    ax.add_patch(Rectangle((32.5, 29.0), 9.8, 9.9, facecolor=TEAL_SOFT, edgecolor="none", alpha=0.85, zorder=3.2))
    ax.plot([27.3, 44.9], [36.2, 36.2], color=CRIMSON, lw=0.75, ls=(0, (2.2, 1.8)), zorder=3.8)
    ax.plot(27.3 + 17.6 * t, 36.2 + psc * 1.08, color=TEAL, lw=1.3, zorder=4.3)
    ax.text(27.4, 38.0, "Clean", fontsize=4.5 * scale, color=TEAL, weight="bold", va="center", zorder=5)

    ax.text(
        x0 + w / 2.0,
        25.5,
        "Zero-Phase DSP",
        fontsize=5.0 * scale,
        color=INK,
        weight="bold",
        ha="center",
        va="center",
        zorder=5,
    )


def _draw_analyze_card(ax, scale):
    """Stage 3: Four clean visual waveform tiles + compact Plugin API badge."""
    x0, y0, w, h = 49.3, 23.0, 26.0, 39.5
    _rbox(ax, x0, y0, w, h, fc=CARD_BG, ec=PURPLE_LINE, lw=0.9)
    _stage_header(ax, x0 + 0.8, y0 + h - 4.7, w - 1.6, 3.8, PURPLE, "3", "ANALYZE", scale)

    tiles = [
        (50.6, 43.8, 11.2, 12.2, "Passive", PURPLE),
        (62.8, 43.8, 11.2, 12.2, "Spikes", BLUE),
        (50.6, 30.0, 11.2, 12.2, "Synaptic", TEAL),
        (62.8, 30.0, 11.2, 12.2, "Evoked", AMBER),
    ]
    for tx, ty, tw, th, label, col in tiles:
        _rbox(ax, tx, ty, tw, th, fc="white", ec="#DCE5EC", lw=0.75, r=0.8, zorder=3)
        ax.text(
            tx + tw / 2.0,
            ty + th - 1.65,
            label,
            fontsize=4.7 * scale,
            color=col,
            weight="bold",
            ha="center",
            va="center",
            zorder=5,
        )

    t = np.linspace(0.0, 1.0, 160)
    # Tile 1: Passive exponential tau curve fit
    v_p = np.where((t >= 0.18) & (t <= 0.82), -5.0 * (1.0 - np.exp(-np.maximum(t - 0.18, 0) / 0.15)), 0.0)
    v_p[t > 0.82] = -5.0 * np.exp(-np.maximum(t[t > 0.82] - 0.82, 0) / 0.15)
    ax.plot(51.4 + 9.6 * t, 50.6 + v_p, color="#B0BEC5", lw=0.95, zorder=3.8)
    tf = t[(t >= 0.18) & (t <= 0.68)]
    ax.plot(51.4 + 9.6 * tf, 50.6 - 5.0 * (1.0 - np.exp(-(tf - 0.18) / 0.15)), color=CRIMSON, lw=1.3, zorder=4.4)

    # Tile 2: Action potential + phase-plane loop (clear vertical margin under "Spikes" label)
    ap = 5.1 * np.exp(-(((t - 0.35) / 0.05) ** 2)) - 1.2 * np.exp(-(((t - 0.46) / 0.08) ** 2))
    ax.plot(63.5 + 4.8 * t, 45.6 + ap, color=BLUE, lw=1.1, zorder=4.2)
    ax.scatter([63.5 + 4.8 * 0.35], [45.6 + 5.1], s=7.5 * scale, color=CRIMSON, zorder=5)
    th_ang = np.linspace(0, 2 * np.pi, 90)
    ax.plot(
        71.0 + 1.85 * np.cos(th_ang) + 0.35 * np.sin(2 * th_ang),
        47.9 + 2.35 * np.sin(th_ang) * np.exp(0.22 * np.cos(th_ang)),
        color=PURPLE,
        lw=1.0,
        zorder=4.2,
    )

    # Tile 3: Synaptic events + red peak markers
    syn = np.zeros_like(t)
    for et, amp in ((0.20, 4.8), (0.50, 3.3), (0.75, 5.2)):
        de = np.maximum(t - et, 0.0)
        syn -= np.where(t >= et, amp * (1.0 - np.exp(-de / 0.02)) * np.exp(-de / 0.09), 0.0)
    ax.plot(51.4 + 9.6 * t, 37.8 + syn, color=TEAL, lw=1.05, zorder=4.2)
    ax.scatter(
        [51.4 + 9.6 * 0.23, 51.4 + 9.6 * 0.53, 51.4 + 9.6 * 0.78],
        [34.2, 35.2, 33.8],
        s=7.5 * scale,
        color=CRIMSON,
        zorder=5,
    )

    # Tile 4: Evoked paired-pulse facilitation + blue optical pulses
    ev = np.zeros_like(t)
    for st, amp in ((0.25, 3.1), (0.62, 5.4)):
        ds = np.maximum(t - st, 0.0)
        ev += np.where(t >= st, amp * (1.0 - np.exp(-ds / 0.03)) * np.exp(-ds / 0.11), 0.0)
        sx = 63.5 + 9.6 * st
        ax.add_patch(Rectangle((sx - 0.25, 31.0), 0.5, 7.6, facecolor="#B3E5FC", edgecolor="none", zorder=3.4))
    ax.plot(63.5 + 9.6 * t, 31.8 + ev, color=AMBER, lw=1.15, zorder=4.3)

    # Wide, uncluttered bottom pill (centered label with ample horizontal padding)
    _rbox(ax, 51.3, 24.2, 22.0, 4.1, fc=PURPLE_SOFT, ec=PURPLE_LINE, lw=0.8, r=0.9, zorder=4)
    ax.text(
        62.3,
        26.25,
        "Registry + Plugins",
        fontsize=4.8 * scale,
        color=PURPLE,
        weight="bold",
        ha="center",
        va="center",
        zorder=5,
    )


def _draw_export_card(ax, scale):
    """Stage 4: Visual spreadsheet, NWB database cylinder, and provenance JSON icons."""
    x0, y0, w, h = 77.7, 23.0, 21.0, 39.5
    _rbox(ax, x0, y0, w, h, fc=CARD_BG, ec=AMBER_LINE, lw=0.9)
    _stage_header(ax, x0 + 0.8, y0 + h - 4.7, w - 1.6, 3.8, AMBER, "4", "EXPORT", scale)

    # Row 1: Visual spreadsheet grid icon + CSV label
    _rbox(ax, 78.9, 48.6, 18.6, 6.9, fc="white", ec="#DCE5EC", lw=0.75, r=0.8, zorder=3)
    gx, gy, gw, gh = 79.9, 49.8, 4.8, 4.5
    ax.add_patch(Rectangle((gx, gy), gw, gh, facecolor=BLUE_SOFT, edgecolor=BLUE, lw=0.8, zorder=4))
    ax.add_patch(Rectangle((gx, gy + gh - 1.2), gw, 1.2, facecolor=BLUE, edgecolor="none", zorder=4.2))
    ax.plot([gx, gx + gw], [gy + 1.65, gy + 1.65], color=BLUE_LINE, lw=0.6, zorder=4.3)
    ax.plot([gx + gw * 0.45, gx + gw * 0.45], [gy, gy + gh], color=BLUE_LINE, lw=0.6, zorder=4.3)
    ax.text(91.1, 52.05, "Tidy CSV", fontsize=4.9 * scale, color=INK, weight="bold", ha="center", va="center", zorder=5)

    # Row 2: Visual HDF5 / NWB cylinder database icon + NWB 2 label
    _rbox(ax, 78.9, 39.9, 18.6, 6.9, fc="white", ec="#DCE5EC", lw=0.75, r=0.8, zorder=3)
    cx, cy = 82.3, 41.8
    ax.add_patch(Rectangle((cx - 2.1, cy), 4.2, 2.9, facecolor=TEAL_SOFT, edgecolor=TEAL, lw=0.8, zorder=4))
    ax.add_patch(Ellipse((cx, cy), 4.2, 1.3, facecolor=TEAL_SOFT, edgecolor=TEAL, lw=0.8, zorder=3.9))
    ax.add_patch(Ellipse((cx, cy + 2.9), 4.2, 1.3, facecolor="#B2DFDB", edgecolor=TEAL, lw=0.8, zorder=4.3))
    ax.text(91.1, 43.35, "NWB 2.x", fontsize=4.9 * scale, color=INK, weight="bold", ha="center", va="center", zorder=5)

    # Row 3: Visual Provenance / Methods document icon + JSON label
    _rbox(ax, 78.9, 31.2, 18.6, 6.9, fc="white", ec="#DCE5EC", lw=0.75, r=0.8, zorder=3)
    _file_icon(ax, 80.2, 32.0, 4.2, 5.2, "{ }", PURPLE, PURPLE_SOFT, scale * 0.92)
    ax.text(
        91.1, 34.65, "Provenance", fontsize=4.75 * scale, color=INK, weight="bold", ha="center", va="center", zorder=5
    )

    ax.text(
        x0 + w / 2.0,
        25.5,
        "FAIR Outputs",
        fontsize=5.0 * scale,
        color=INK,
        weight="bold",
        ha="center",
        va="center",
        zorder=5,
    )


def _draw_execution_bridge(ax, scale):
    """Bottom band: Pictorial GUI window <-> Shared JSON <-> Multi-core Batch stack."""
    _rbox(ax, 1.5, 2.2, 97.0, 15.8, fc="#F1F5F9", ec=CARD_EDGE, lw=0.95, r=1.4, zorder=2)

    # Left card: Mini Desktop GUI Window illustration
    _rbox(ax, 3.2, 3.8, 27.6, 12.6, fc="white", ec=TEAL_LINE, lw=0.9, r=1.0, zorder=3)
    wx, wy, ww, wh = 4.7, 5.4, 8.8, 9.2
    ax.add_patch(Rectangle((wx, wy), ww, wh, facecolor=CARD_BG, edgecolor=TEAL, lw=0.85, zorder=4))
    ax.add_patch(Rectangle((wx, wy + wh - 1.8), ww, 1.8, facecolor=TEAL, edgecolor="none", zorder=4.2))
    for dx, dc in ((1.0, "#FF8A80"), (2.1, "#FFD180"), (3.2, "#CCFF90")):
        ax.add_patch(Circle((wx + dx, wy + wh - 0.9), radius=0.32, facecolor=dc, edgecolor="none", zorder=4.5))
    ax.add_patch(Rectangle((wx + 0.6, wy + 0.7), 2.1, wh - 3.0, facecolor=TEAL_SOFT, edgecolor="none", zorder=4.1))
    tw = np.linspace(0, 1, 60)
    ax.plot(wx + 3.2 + 4.9 * tw, wy + 2.8 + 3.2 * np.exp(-(((tw - 0.45) / 0.12) ** 2)), color=TEAL, lw=1.0, zorder=4.4)
    ax.text(
        22.2, 11.4, "Interactive", fontsize=5.7 * scale, color=TEAL, weight="bold", ha="center", va="center", zorder=5
    )
    ax.text(22.2, 8.2, "GUI", fontsize=5.7 * scale, color=TEAL, weight="bold", ha="center", va="center", zorder=5)

    # Center card: Shared JSON Pipeline badge
    _rbox(ax, 36.4, 3.8, 26.2, 12.6, fc="white", ec=BLUE_LINE, lw=0.9, r=1.0, zorder=3)
    _rbox(ax, 39.2, 8.4, 20.6, 5.4, fc=BLUE_SOFT, ec=BLUE_LINE, lw=0.8, r=0.9, zorder=4)
    ax.text(
        49.5, 11.1, "pipeline.json", fontsize=5.6 * scale, color=BLUE, weight="bold", ha="center", va="center", zorder=5
    )
    ax.text(49.5, 5.9, "Shared Parameters", fontsize=5.0 * scale, color=MUTED, ha="center", va="center", zorder=5)

    # Right card: Stacked multi-file + parallel batch bars illustration
    _rbox(ax, 68.2, 3.8, 28.6, 12.6, fc="white", ec=PURPLE_LINE, lw=0.9, r=1.0, zorder=3)
    for k, off in enumerate((1.4, 0.7, 0.0)):
        ax.add_patch(
            Rectangle(
                (70.0 + off, 5.6 + off),
                7.2,
                7.2,
                facecolor="white" if k == 2 else PURPLE_SOFT,
                edgecolor=PURPLE,
                lw=0.8,
                zorder=3.8 + k * 0.2,
            )
        )
    for by, bw in ((10.6, 4.6), (8.8, 5.4), (7.0, 3.8)):
        ax.add_patch(Rectangle((71.0, by), bw, 0.95, facecolor=PURPLE, edgecolor="none", zorder=4.6))
    ax.text(
        87.2, 11.4, "Headless", fontsize=5.7 * scale, color=PURPLE, weight="bold", ha="center", va="center", zorder=5
    )
    ax.text(
        87.2, 8.2, "Batch & CLI", fontsize=5.7 * scale, color=PURPLE, weight="bold", ha="center", va="center", zorder=5
    )

    # Clean horizontal & vertical connectors
    _arrow(ax, (31.2, 10.1), (36.0, 10.1), color=TEAL, lw=1.5)
    _arrow(ax, (63.0, 10.1), (67.8, 10.1), color=PURPLE, lw=1.5)
    _arrow(ax, (36.0, 22.2), (17.5, 16.8), color=TEAL, lw=1.25, rad=0.08)
    _arrow(ax, (60.5, 22.2), (49.5, 16.8), color=PURPLE, lw=1.25, rad=-0.06)
    _arrow(ax, (64.5, 22.2), (81.5, 16.8), color=PURPLE, lw=1.25, rad=0.06)
    _arrow(ax, (88.1, 16.8), (88.1, 22.1), color=AMBER, lw=1.4)


def draw_panel_a(ax, font_scale=1.0):
    """Draw Figure 1A with illustrative iconography and minimal, well-contained labels."""
    ax.set_xlim(0.0, 100.0)
    ax.set_ylim(0.8, 64.8)
    ax.set_xticks([])
    ax.set_yticks([])
    ax.set_frame_on(False)
    ax.set_facecolor("white")
    ax.set_box_aspect(0.648)
    ax.set_anchor("N")

    _draw_import_card(ax, font_scale)
    _draw_condition_card(ax, font_scale)
    _draw_analyze_card(ax, font_scale)
    _draw_export_card(ax, font_scale)
    _draw_execution_bridge(ax, font_scale)

    # Bold stage-to-stage chevrons
    _arrow(ax, (23.1, 42.6), (25.1, 42.6), color=BLUE, lw=1.4, ms=8.0)
    _arrow(ax, (47.1, 42.6), (49.1, 42.6), color=TEAL, lw=1.4, ms=8.0)
    _arrow(ax, (75.5, 42.6), (77.5, 42.6), color=PURPLE, lw=1.4, ms=8.0)


def save_panel_a_svg(path=None):
    """Save standalone vector SVG with editable text."""
    if path is None:
        path = Path(__file__).resolve().parents[2] / "figures" / "figure_01_panel_a.svg"
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with plt.rc_context(
        {
            "svg.fonttype": "none",
            "font.family": "sans-serif",
            "font.sans-serif": ["Arial", "Helvetica", "DejaVu Sans"],
        }
    ):
        fig, ax = plt.subplots(figsize=(6.93, 4.22))
        fig.subplots_adjust(left=0.01, right=0.99, bottom=0.01, top=0.99)
        draw_panel_a(ax, font_scale=1.18)
        fig.savefig(path, format="svg", facecolor="white", bbox_inches="tight")
        plt.close(fig)
    return path


if __name__ == "__main__":
    print(f"Saved {save_panel_a_svg()}")
