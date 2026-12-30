# src/synaptipy/shared/plot_exporter.py
# -*- coding: utf-8 -*-
"""
Plot Exporter Utility.
Handles export of plots to various formats (SVG, PDF, PNG, JPG) using
Matplotlib (for vector quality) or PyQtGraph (for raster WYSIWYG).
"""

import json
import logging
import re as _re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import numpy as np
import pyqtgraph as pg
import pyqtgraph.exporters
import pyqtgraph.exporters.SVGExporter  # noqa: F401 - ensure submodule is loaded for Qt 6.11 patch

from synaptipy.core.data_model import Recording
from synaptipy.shared.plot_customization import get_average_pen, get_force_opaque_trials, get_single_trial_pen

log = logging.getLogger(__name__)

_SVG_TOKEN_RE = _re.compile(r"[MmLlHhVvCcQqSsTtZz]|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")


def _strip_svg_closepath_tokens(node: Any) -> List[Tuple[Any, Set[int]]]:  # noqa: C901
    """Normalize ``<path d="...">`` tokens into ``[Cmd]x,y`` and record ``Z``/``z`` boundaries.

    ``pyqtgraph.exporters.SVGExporter.correctCoordinates`` splits ``d`` on single
    spaces and requires every token to have the form ``[CmdLetter]x,y`` with no
    standalone command letters and no ``Z``/``z`` closepath tokens (neither
    standalone ``Z`` nor attached ``400Z``).
    """
    recorded: List[Tuple[Any, Set[int]]] = []
    if not hasattr(node, "getElementsByTagName"):
        return recorded

    arity_map = {"M": 2, "L": 2, "T": 2, "H": 1, "V": 1, "S": 4, "Q": 4, "C": 6}
    for path_el in node.getElementsByTagName("path"):
        raw_d = path_el.getAttribute("d").strip()
        if not raw_d:
            continue
        lex_tokens = _SVG_TOKEN_RE.findall(raw_d)
        if not lex_tokens:
            continue

        coord_tokens: List[str] = []
        close_after: Set[int] = set()
        cur_x, cur_y = 0.0, 0.0
        sub_x, sub_y = 0.0, 0.0
        cmd = "M"
        idx = 0
        parse_ok = True
        while idx < len(lex_tokens):
            tok = lex_tokens[idx]
            if len(tok) == 1 and tok.isalpha():
                cmd = tok
                idx += 1
                if cmd in ("Z", "z"):
                    if coord_tokens:
                        close_after.add(len(coord_tokens) - 1)
                    cur_x, cur_y = sub_x, sub_y
                continue

            up = cmd.upper()
            is_rel = cmd.islower()
            need = arity_map.get(up, 0)
            if need == 0 or idx + need > len(lex_tokens):
                parse_ok = False
                break
            try:
                nums = [float(lex_tokens[idx + k]) for k in range(need)]
            except ValueError:
                parse_ok = False
                break
            idx += need

            if up in ("M", "L", "T"):
                nx = (cur_x + nums[0]) if is_rel else nums[0]
                ny = (cur_y + nums[1]) if is_rel else nums[1]
                coord_tokens.append(f"{up}{nx},{ny}")
                cur_x, cur_y = nx, ny
                if up == "M":
                    sub_x, sub_y = nx, ny
                    cmd = "l" if is_rel else "L"
            elif up == "H":
                nx = (cur_x + nums[0]) if is_rel else nums[0]
                coord_tokens.append(f"L{nx},{cur_y}")
                cur_x = nx
            elif up == "V":
                ny = (cur_y + nums[0]) if is_rel else nums[0]
                coord_tokens.append(f"L{cur_x},{ny}")
                cur_y = ny
            elif up in ("S", "Q"):
                x1 = (cur_x + nums[0]) if is_rel else nums[0]
                y1 = (cur_y + nums[1]) if is_rel else nums[1]
                nx = (cur_x + nums[2]) if is_rel else nums[2]
                ny = (cur_y + nums[3]) if is_rel else nums[3]
                coord_tokens.append(f"{up}{x1},{y1}")
                coord_tokens.append(f"{nx},{ny}")
                cur_x, cur_y = nx, ny
            elif up == "C":
                x1 = (cur_x + nums[0]) if is_rel else nums[0]
                y1 = (cur_y + nums[1]) if is_rel else nums[1]
                x2 = (cur_x + nums[2]) if is_rel else nums[2]
                y2 = (cur_y + nums[3]) if is_rel else nums[3]
                nx = (cur_x + nums[4]) if is_rel else nums[4]
                ny = (cur_y + nums[5]) if is_rel else nums[5]
                coord_tokens.append(f"C{x1},{y1}")
                coord_tokens.append(f"{x2},{y2}")
                coord_tokens.append(f"{nx},{ny}")
                cur_x, cur_y = nx, ny

        if parse_ok and coord_tokens:
            new_d = " ".join(coord_tokens)
            if close_after or new_d != raw_d:
                path_el.setAttribute("d", new_d)
                recorded.append((path_el, close_after))
    return recorded


def _restore_svg_closepath_tokens(recorded: List[Tuple[Any, Set[int]]]) -> None:
    """Re-insert ``Z`` closepath commands at their original subpath boundaries."""
    for path_el, close_after in recorded:
        if not close_after:
            continue
        transformed = path_el.getAttribute("d").strip().split()
        rebuilt: List[str] = []
        for idx, tok in enumerate(transformed):
            rebuilt.append(tok)
            if idx in close_after:
                rebuilt.append("Z")
        path_el.setAttribute("d", " ".join(rebuilt))


def _install_qt611_svg_exporter_patch() -> None:
    """Wrap ``pyqtgraph.exporters.SVGExporter.correctCoordinates`` for Qt 6.11 ``Z`` tokens."""
    svg_mod = sys.modules.get("pyqtgraph.exporters.SVGExporter")
    if svg_mod is None or getattr(svg_mod, "_synaptipy_qt611_patched", False):
        return
    orig_correct = getattr(svg_mod, "correctCoordinates", None)
    if not callable(orig_correct):
        return

    def _patched_correct_coordinates(node: Any, defs: Any, item: Any, options: Any) -> Any:
        recorded = _strip_svg_closepath_tokens(node)
        result = orig_correct(node, defs, item, options)
        _restore_svg_closepath_tokens(recorded)
        return result

    svg_mod.correctCoordinates = _patched_correct_coordinates
    svg_mod._synaptipy_qt611_patched = True


_install_qt611_svg_exporter_patch()

# ---------------------------------------------------------------------------
# Hybrid-rendering DPI for PDF/SVG exports.
# Rasterized layers (dense traces, filled regions) are embedded at this DPI
# so they remain sharp in print while keeping axes/text as true vectors.
# ---------------------------------------------------------------------------
_RASTER_DPI = 300


def _slice_export_sweep(
    t_arr: np.ndarray,
    y_arr: np.ndarray,
    x_range: Optional[Tuple[float, float]],
) -> Tuple[np.ndarray, np.ndarray]:
    """Slice one monotonic sweep to *x_range* at full sample resolution (ds=1) with 1-sample padding."""
    seg_len = min(len(t_arr), len(y_arr))
    if x_range is None or seg_len <= 2:
        return t_arr[:seg_len], y_arr[:seg_len]
    x_left, x_right = float(x_range[0]), float(x_range[1])
    if x_left >= x_right:
        return t_arr[:seg_len], y_arr[:seg_len]
    t_view = t_arr[:seg_len]
    i0 = max(0, int(np.searchsorted(t_view, x_left, side="left")) - 1)
    i1 = min(seg_len, int(np.searchsorted(t_view, x_right, side="right")) + 1)
    return (t_view[:0], y_arr[:0]) if i1 <= i0 else (t_view[i0:i1], y_arr[i0:i1])


_SVG_MAX_VERTICES_PER_TRACE = 10_000


def _peak_decimate_to_budget(
    x_arr: np.ndarray,
    y_arr: np.ndarray,
    max_vertices: int,
) -> Tuple[np.ndarray, np.ndarray]:
    """Return exact arrays when ``<= max_vertices``, else peak-preserving min-max envelope within budget."""
    n_pts = min(len(x_arr), len(y_arr))
    if max_vertices <= 0 or n_pts <= max_vertices:
        return x_arr[:n_pts], y_arr[:n_pts]
    n_bins = max(16, max_vertices // 2)
    edges = np.linspace(0, n_pts, n_bins + 1, dtype=int)
    picked: List[int] = [0]
    for b_idx in range(n_bins):
        i0, i1 = int(edges[b_idx]), int(edges[b_idx + 1])
        if i1 <= i0:
            continue
        seg = y_arr[i0:i1]
        if np.all(np.isnan(seg)):
            continue
        lo = i0 + int(np.nanargmin(seg))
        hi = i0 + int(np.nanargmax(seg))
        first_i, second_i = (lo, hi) if lo <= hi else (hi, lo)
        if first_i != picked[-1]:
            picked.append(first_i)
        if second_i != picked[-1]:
            picked.append(second_i)
    if picked[-1] != n_pts - 1:
        picked.append(n_pts - 1)
    idx_vec = np.asarray(picked, dtype=int)
    return x_arr[idx_vec], y_arr[idx_vec]


def _cap_nan_segmented_xy(
    x_arr: np.ndarray,
    y_arr: np.ndarray,
    max_vertices: int,
) -> Tuple[np.ndarray, np.ndarray]:
    """Apply peak-preserving vertex cap to a 1-D trace (preserving any NaN segment breaks)."""
    n_pts = min(len(x_arr), len(y_arr))
    if n_pts <= max_vertices:
        return x_arr[:n_pts], y_arr[:n_pts]
    xv = np.asarray(x_arr[:n_pts], dtype=float)
    yv = np.asarray(y_arr[:n_pts], dtype=float)
    finite = np.isfinite(xv) & np.isfinite(yv)
    if np.all(finite):
        return _peak_decimate_to_budget(xv, yv, max_vertices)
    edges = np.flatnonzero(np.diff(np.concatenate(([False], finite, [False])).astype(int)))
    bounds = edges.reshape(-1, 2)
    if len(bounds) == 0:
        return xv[:0], yv[:0]
    seg_budget = max(64, max_vertices // len(bounds))
    capped = [_peak_decimate_to_budget(xv[s:e], yv[s:e], seg_budget) for s, e in bounds]
    return _concat_export_nan_sweeps(capped, None)


def _concat_export_nan_sweeps(
    sweeps: List[Tuple[np.ndarray, np.ndarray]],
    x_range: Optional[Tuple[float, float]],
    max_vertices_per_sweep: Optional[int] = None,
) -> Tuple[np.ndarray, np.ndarray]:
    """Concatenate visible sweeps with single NaN separators (optionally capped per sweep for SVG)."""
    sliced = [
        (t_s, y_s) for t_s, y_s in (_slice_export_sweep(t_sw, y_sw, x_range) for t_sw, y_sw in sweeps) if len(y_s) > 0
    ]
    if max_vertices_per_sweep is not None and max_vertices_per_sweep > 0:
        sliced = [_peak_decimate_to_budget(t_s, y_s, max_vertices_per_sweep) for t_s, y_s in sliced]
    if not sliced:
        return np.empty(0, dtype=np.float64), np.empty(0, dtype=np.float64)
    lengths = [min(len(t_s), len(y_s)) for t_s, y_s in sliced]
    total = sum(lengths) + max(0, len(sliced) - 1)
    x_out = np.full(total, np.nan, dtype=np.float64)
    y_out = np.full(total, np.nan, dtype=np.float64)
    pos = 0
    for (t_s, y_s), seg_len in zip(sliced, lengths):
        x_out[pos : pos + seg_len] = t_s[:seg_len]
        y_out[pos : pos + seg_len] = y_s[:seg_len]
        pos += seg_len + 1
    return x_out, y_out


def _resolve_export_plot_items(target_item: Any) -> List[Any]:
    """Return visible PlotItem instances contained within *target_item*."""
    if isinstance(target_item, pg.PlotItem):
        return [target_item]
    if hasattr(target_item, "getPlotItem"):
        pi = target_item.getPlotItem()
        return [pi] if pi is not None else []
    ci_items = getattr(target_item, "items", None)
    if isinstance(ci_items, dict):
        return [it for it in ci_items.keys() if isinstance(it, pg.PlotItem) and it.isVisible()]
    return []


def _restore_promoted_item_opts(
    item: Any,
    orig_auto: bool,
    orig_ds: int,
    orig_method: str,
    orig_clip: bool,
    orig_xy: Optional[Tuple[Any, Any, Any]],
) -> None:
    """Restore original downsampling, clip-to-view, and raw vertex arrays on *item*."""
    if orig_xy is not None:
        item.setData(x=orig_xy[0], y=orig_xy[1], connect=orig_xy[2])
    if hasattr(item, "setDownsampling"):
        if orig_auto:
            item.setDownsampling(auto=True, method=orig_method)
        else:
            item.setDownsampling(ds=orig_ds, auto=False, method=orig_method)
    if hasattr(item, "setClipToView"):
        item.setClipToView(orig_clip)


def _promote_one_plot_data_item(
    item: Any,
    x_range: Optional[Tuple[float, float]],
    max_vertices_per_trace: Optional[int] = None,
) -> Optional[Callable[[], None]]:
    """Temporarily replace screen LoD/downsampling on *item* with export-grade data, returning a restorer."""
    raw_sweeps = getattr(item, "_synaptipy_raw_sweeps", None)
    if isinstance(raw_sweeps, list) and raw_sweeps:
        orig_x, orig_y = item.xData, item.yData
        orig_connect = (getattr(item, "opts", {}) or {}).get("connect", "finite")
        full_x, full_y = _concat_export_nan_sweeps(raw_sweeps, x_range, max_vertices_per_trace)
        item.setData(x=full_x, y=full_y, connect="finite")
        return lambda: item.setData(x=orig_x, y=orig_y, connect=orig_connect)

    opts = getattr(item, "opts", {}) or {}
    orig_auto = bool(opts.get("autoDownsample", False))
    orig_ds = int(opts.get("downsample", 1) or 1)
    orig_method = str(opts.get("downsampleMethod", "peak") or "peak")
    orig_clip = bool(opts.get("clipToView", False))
    x_cur, y_cur = getattr(item, "xData", None), getattr(item, "yData", None)
    needs_svg_cap = bool(
        max_vertices_per_trace
        and x_cur is not None
        and y_cur is not None
        and min(len(x_cur), len(y_cur)) > max_vertices_per_trace
    )
    if not (orig_auto or orig_ds > 1 or orig_clip or needs_svg_cap):
        return None
    if hasattr(item, "setClipToView"):
        item.setClipToView(False)
    if hasattr(item, "setDownsampling"):
        item.setDownsampling(ds=1, auto=False, method=orig_method)
    orig_xy: Optional[Tuple[Any, Any, Any]] = None
    if needs_svg_cap:
        orig_conn = opts.get("connect", "finite")
        orig_xy = (x_cur, y_cur, orig_conn)
        cx, cy = _cap_nan_segmented_xy(x_cur, y_cur, int(max_vertices_per_trace))
        item.setData(x=cx, y=cy, connect=orig_conn)
    return lambda: _restore_promoted_item_opts(item, orig_auto, orig_ds, orig_method, orig_clip, orig_xy)


def _temporarily_promote_full_res_items(
    target_item: Any,
    max_vertices_per_trace: Optional[int] = None,
) -> List[Callable[[], None]]:
    """Disable screen decimation across visible PlotDataItems (with optional SVG vertex budget)."""
    restorers: List[Callable[[], None]] = []
    for plot_item in _resolve_export_plot_items(target_item):
        try:
            x_rng = tuple(plot_item.getViewBox().viewRange()[0])
        except (AttributeError, IndexError, TypeError, ValueError):
            x_rng = None
        data_items = (
            plot_item.listDataItems()
            if hasattr(plot_item, "listDataItems")
            else [it for it in getattr(plot_item, "items", []) if isinstance(it, pg.PlotDataItem)]
        )
        for d_item in data_items:
            if hasattr(d_item, "isVisible") and not d_item.isVisible():
                continue
            try:
                restore_fn = _promote_one_plot_data_item(d_item, x_rng, max_vertices_per_trace)
                if restore_fn is not None:
                    restorers.append(restore_fn)
            except (AttributeError, RuntimeError, TypeError, ValueError):
                pass
    return restorers


def write_rgb_bytes_to_baseline_tiff(
    rgb_bytes: bytes,
    width: int,
    height: int,
    output_path: Path,
    dpi: int = 300,
) -> None:
    """Write lossless 24-bit RGB Baseline TIFF 6.0 with embedded DPI tags (zero external dependencies)."""
    import struct

    n_tags = 11
    ifd_offset = 8
    after_ifd = ifd_offset + 2 + n_tags * 12 + 4
    bps_offset = after_ifd
    xres_offset = bps_offset + 6
    yres_offset = xres_offset + 8
    pixel_offset = yres_offset + 8
    byte_count = len(rgb_bytes)
    dpi_num = max(72, int(dpi))

    entries = [
        struct.pack("<HHII", 256, 4, 1, int(width)),
        struct.pack("<HHII", 257, 4, 1, int(height)),
        struct.pack("<HHII", 258, 3, 3, bps_offset),
        struct.pack("<HHII", 259, 3, 1, 1),
        struct.pack("<HHII", 262, 3, 1, 2),
        struct.pack("<HHII", 273, 4, 1, pixel_offset),
        struct.pack("<HHII", 277, 3, 1, 3),
        struct.pack("<HHII", 278, 4, 1, int(height)),
        struct.pack("<HHII", 279, 4, 1, byte_count),
        struct.pack("<HHII", 282, 5, 1, xres_offset),
        struct.pack("<HHII", 283, 5, 1, yres_offset),
    ]
    # Replace ResolutionUnit inline or add tag 296 (Inch=2) -> 12 tags total
    n_tags = 12
    after_ifd = ifd_offset + 2 + n_tags * 12 + 4
    bps_offset = after_ifd
    xres_offset = bps_offset + 6
    yres_offset = xres_offset + 8
    pixel_offset = yres_offset + 8
    entries = [
        struct.pack("<HHII", 256, 4, 1, int(width)),
        struct.pack("<HHII", 257, 4, 1, int(height)),
        struct.pack("<HHII", 258, 3, 3, bps_offset),
        struct.pack("<HHII", 259, 3, 1, 1),
        struct.pack("<HHII", 262, 3, 1, 2),
        struct.pack("<HHII", 273, 4, 1, pixel_offset),
        struct.pack("<HHII", 277, 3, 1, 3),
        struct.pack("<HHII", 278, 4, 1, int(height)),
        struct.pack("<HHII", 279, 4, 1, byte_count),
        struct.pack("<HHII", 282, 5, 1, xres_offset),
        struct.pack("<HHII", 283, 5, 1, yres_offset),
        struct.pack("<HHII", 296, 3, 1, 2),
    ]
    header = struct.pack("<2sHI", b"II", 42, ifd_offset)
    ifd = struct.pack("<H", n_tags) + b"".join(entries) + struct.pack("<I", 0)
    aux = struct.pack("<HHH", 8, 8, 8) + struct.pack("<II", dpi_num, 1) + struct.pack("<II", dpi_num, 1)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, "wb") as fh:
        fh.write(header)
        fh.write(ifd)
        fh.write(aux)
        fh.write(rgb_bytes)


def _extract_item_export_traces(item: Any) -> List[Tuple[np.ndarray, np.ndarray]]:
    """Extract full-resolution (x, y) sweep array pairs from *item* (splitting batched raw sweeps individually)."""
    raw_sweeps = getattr(item, "_synaptipy_raw_sweeps", None)
    if isinstance(raw_sweeps, list) and raw_sweeps:
        traces: List[Tuple[np.ndarray, np.ndarray]] = []
        for pair in raw_sweeps:
            if not (isinstance(pair, tuple) and len(pair) == 2 and pair[0] is not None and pair[1] is not None):
                continue
            m_len = min(len(pair[0]), len(pair[1]))
            if m_len > 0:
                traces.append((np.asarray(pair[0][:m_len], dtype=float), np.asarray(pair[1][:m_len], dtype=float)))
        if traces:
            return traces

    raw_xy = getattr(item, "_synaptipy_raw_xy", None)
    if isinstance(raw_xy, tuple) and len(raw_xy) == 2 and raw_xy[0] is not None and raw_xy[1] is not None:
        x_raw, y_raw = raw_xy
    elif getattr(item, "xData", None) is not None and getattr(item, "yData", None) is not None:
        x_raw, y_raw = item.xData, item.yData
    else:
        x_raw, y_raw = item.getData()
    if x_raw is None or y_raw is None or len(x_raw) == 0 or len(y_raw) == 0:
        return []
    min_len = min(len(x_raw), len(y_raw))
    return [(np.asarray(x_raw[:min_len], dtype=float), np.asarray(y_raw[:min_len], dtype=float))]


class PlotExporter:
    """
    Handles logic for exporting plots from the ExplorerTab (or similar).
    """

    def __init__(
        self,
        recording: Recording,
        plot_canvas_widget: Any,
        plot_canvas_wrapper: Any = None,
        config: Dict[str, Any] = None,
    ):
        """
        Args:
            recording: Current Recording object.
            plot_canvas_widget: The actual pg.GraphicsLayoutWidget (raster) or pg.PlotWidget.
            plot_canvas_wrapper: The wrapper (ExplorerPlotCanvas) for get_plot(). Optional.
            config: Configuration dict.
        """
        self.recording = recording
        self.widget = plot_canvas_widget
        self.wrapper = plot_canvas_wrapper
        self.config = config or {}

    def export(self, filename: str, fmt: str, dpi: int) -> bool:
        """
        Export the plot to the specified file.
        Returns True if successful, False otherwise.
        """
        fmt = str(fmt).lower().lstrip(".")
        try:
            Path(filename).parent.mkdir(parents=True, exist_ok=True)
            if fmt in ["pdf"]:
                exported = self._save_via_matplotlib(filename, fmt, dpi)
            else:
                exported = self._save_via_pyqtgraph(filename, fmt, dpi)
            if exported:
                self._write_provenance_sidecar(filename, fmt, dpi)
            return exported
        except Exception as e:
            log.error(f"Export failed: {e}")
            raise e

    def _write_provenance_sidecar(self, filename: str, fmt: str, dpi: int) -> None:
        """Write machine-readable context beside every exported figure."""
        output = Path(filename)
        source_file = getattr(self.recording, "source_file", None) if self.recording is not None else None
        recording_metadata = getattr(self.recording, "metadata", {}) if self.recording is not None else {}
        provenance = {
            "schema_version": 1,
            "created_utc": datetime.now(timezone.utc).isoformat(),
            "figure_file": output.name,
            "format": fmt.lower(),
            "dpi": int(dpi),
            "source_file": str(source_file) if source_file is not None else None,
            "recording_metadata": recording_metadata,
            "analysis_context": self.config,
        }
        sidecar = output.with_suffix(output.suffix + ".provenance.json")
        sidecar.write_text(json.dumps(provenance, indent=2, default=str), encoding="utf-8")

    @staticmethod
    def _set_exporter_white_background(exporter: Any) -> None:
        """Set an opaque white background parameter on a PyQtGraph exporter if supported."""
        try:
            exporter.parameters()["background"] = pg.mkColor("w")
        except Exception:
            pass

    def _save_via_pyqtgraph(self, filename: str, fmt: str, dpi: int) -> bool:
        """Save raster images using pyqtgraph (WYSIWYG).

        Explicitly sets an opaque white background before grabbing the widget so
        that macOS Dark Mode or transparent Qt themes do not bleed a dark canvas
        colour through semi-transparent shaded regions in the exported PNG.
        The original background is restored immediately after the capture.
        """
        # Use the central layout item (.ci) if avail, else the widget itself
        if isinstance(self.widget, pg.PlotItem):
            target_item = self.widget
        elif hasattr(self.widget, "getPlotItem"):
            target_item = self.widget.getPlotItem()
        else:
            target_item = getattr(self.widget, "ci", self.widget)

        # --- Force opaque white background for PNG export ---
        # Issue 2 fix: prevents OS dark-mode from compositing a dark canvas
        # through transparent Qt backgrounds, which makes alpha shading appear
        # muddy / over-dark in image viewers (Preview, Finder Quick Look, etc.)
        original_bg = None
        try:
            if hasattr(self.widget, "backgroundBrush"):
                original_bg = self.widget.backgroundBrush()
            if hasattr(self.widget, "setBackground"):
                self.widget.setBackground("w")  # solid white
        except Exception:
            pass  # non-fatal - proceed with whatever background exists

        svg_cap = _SVG_MAX_VERTICES_PER_TRACE if fmt == "svg" else None
        restorers = _temporarily_promote_full_res_items(target_item, max_vertices_per_trace=svg_cap)
        try:
            if fmt == "svg":
                exporter = pg.exporters.SVGExporter(target_item)
                self._set_exporter_white_background(exporter)
                exporter.export(filename)
                log.info(f"Exported SVG plot to {filename}")
                return True
            return self._export_raster_via_image_exporter(target_item, filename, fmt, dpi)
        finally:
            for restore_cb in reversed(restorers):
                try:
                    restore_cb()
                except (AttributeError, RuntimeError, TypeError, ValueError):
                    pass
            # Restore original background
            try:
                if original_bg is not None and hasattr(self.widget, "setBackground"):
                    self.widget.setBackground(original_bg)
            except Exception:
                pass

    def _export_raster_via_image_exporter(self, target_item: Any, filename: str, fmt: str, dpi: int) -> bool:
        """Render *target_item* to QImage and save PNG, quality-95 JPG, or lossless TIFF with DPI metadata."""
        from PySide6 import QtGui

        exporter = pg.exporters.ImageExporter(target_item)
        self._set_exporter_white_background(exporter)
        eff_dpi = max(72, int(dpi or 300))
        scale_factor = max(0.5, float(eff_dpi) / 96.0)
        raw_w = float(target_item.width()) if hasattr(target_item, "width") else 0.0
        base_w = raw_w if raw_w > 0 else 800.0
        exporter.parameters()["width"] = max(64, int(base_w * scale_factor))

        qimg = exporter.export(toBytes=True)
        dpm = int(round(eff_dpi * 39.3700787))
        qimg.setDotsPerMeterX(dpm)
        qimg.setDotsPerMeterY(dpm)

        out_p = Path(filename)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        if fmt in ("jpg", "jpeg"):
            ok = bool(qimg.save(str(out_p), "JPG", 95))
        elif fmt in ("tif", "tiff"):
            writer = QtGui.QImageWriter(str(out_p), b"tiff")
            writer.setCompression(1)
            ok = bool(writer.write(qimg)) and out_p.is_file() and out_p.stat().st_size > 0
            if not ok:
                rgb_img = qimg.convertToFormat(QtGui.QImage.Format.Format_RGB888)
                w, h = rgb_img.width(), rgb_img.height()
                bpl = rgb_img.bytesPerLine()
                ptr = bytes(rgb_img.constBits())
                packed = b"".join(ptr[r * bpl : r * bpl + w * 3] for r in range(h))
                write_rgb_bytes_to_baseline_tiff(packed, w, h, out_p, dpi=eff_dpi)
                ok = True
        else:
            ok = bool(qimg.save(str(out_p), fmt.upper()))
        log.info("Exported %s plot to %s (ok=%s)", fmt.upper(), filename, ok)
        return ok

    def _save_via_matplotlib(self, filename: str, fmt: str, dpi: int) -> bool:  # noqa: C901
        """
        Save vector plots using Matplotlib for publication quality.

        Hybrid rendering strategy (Issue 1b + Issue 2):
        - Axes, tick labels, and text are rendered as **true vectors** (crisp at any zoom).
        - Dense raw-data lines and filled/shaded regions use ``rasterized=True`` so they
          are embedded as a single high-DPI bitmap layer inside the PDF/SVG.  This prevents:
            * PDF file bloat (one vector path per sample point),
            * Alpha-compositing stitching artefacts in Acrobat / Preview,
            * Viewer crashes on high-density recordings (>100 k points per line).
        - The raster DPI used for embedded bitmaps is ``_RASTER_DPI`` (300 dpi) regardless
          of the ``dpi`` argument so that the embedded layer is always print-quality.

        PNG alpha-stacking / Dark Mode fix (Issue 2):
        - Each call creates a *fresh* Figure + Axes (no state bleed between exports).
        - ``fig.savefig`` always uses ``facecolor='white', transparent=False`` so that
          macOS Dark Mode or any OS-level theme cannot composite a dark canvas colour
          through the transparent PNG background.
        - Every Axes face is also explicitly set to white (``ax.set_facecolor('white')``).

        Extracts data directly from pyqtgraph PlotDataItems to match screen appearance.
        """
        import matplotlib

        if "matplotlib.pyplot" not in sys.modules:
            try:
                matplotlib.use("Agg")
            except Exception:
                pass
        import matplotlib.pyplot as plt

        rc_overrides = {"pdf.fonttype": 42, "ps.fonttype": 42} if fmt == "pdf" else {}

        # 1. Setup Figure - accept ExplorerPlotCanvas wrapper, PlotWidget, PlotItem, or GraphicsLayoutWidget
        plots_to_export = []

        if self.wrapper and self.recording and hasattr(self.recording, "channels"):
            for cid in self.recording.channels.keys():
                plot_item = self.wrapper.get_plot(cid)
                if plot_item and plot_item.isVisible():
                    plots_to_export.append((cid, plot_item))
        elif isinstance(self.widget, pg.PlotItem):
            plots_to_export.append(("Analysis", self.widget))
        elif hasattr(self.widget, "getPlotItem"):
            plot_item = self.widget.getPlotItem()
            if plot_item is not None:
                plots_to_export.append(("Analysis", plot_item))
        elif hasattr(self.widget, "ci") and hasattr(self.widget.ci, "items"):
            for item in self.widget.ci.items.keys():
                if isinstance(item, pg.PlotItem) and item.isVisible():
                    plots_to_export.append(("Plot", item))
        else:
            log.warning("Widget cannot be resolved to PlotItem(s). Cannot export vector.")
            return False

        if not plots_to_export:
            log.warning("No visible plots to export.")
            return False

        n_plots = len(plots_to_export)
        try:
            screen_width = float(self.widget.width())
            screen_height = float(self.widget.height())
        except Exception:
            screen_width, screen_height = 0.0, 0.0

        if screen_width > 0 and screen_height > 0:
            aspect_ratio = screen_width / screen_height
            fig_width = 12.0
            fig_height = max(2.5, min(36.0, fig_width / aspect_ratio))
        else:
            fig_width = 10.0
            fig_height = 3.0 * n_plots

        export_dpi = max(72, int(dpi or _RASTER_DPI))
        share_x = n_plots > 1 and bool(self.wrapper)

        fig, axes = plt.subplots(
            n_plots,
            1,
            sharex=share_x,
            figsize=(fig_width, fig_height),
            dpi=export_dpi,
            facecolor="white",
        )
        if n_plots == 1:
            axes = [axes]

        import PySide6.QtCore as QtCore
        import PySide6.QtGui as QtGui

        from synaptipy.shared.plot_customization import get_grid_pen, is_grid_enabled

        avg_pen = get_average_pen()
        trial_pen = get_single_trial_pen()
        grid_on = is_grid_enabled()
        grid_pen = get_grid_pen()
        grid_alpha = (
            (grid_pen.color().alpha() / 255.0) if (grid_pen is not None and hasattr(grid_pen, "color")) else 0.3
        )

        def pen_to_mpl(pen):
            c = pen.color()
            w = max(0.5, float(pen.widthF() or pen.width() or 1.0))
            st = pen.style()
            ls = "--" if st == QtCore.Qt.PenStyle.DashLine else (":" if st == QtCore.Qt.PenStyle.DotLine else "-")
            return (c.redF(), c.greenF(), c.blueF()), c.alphaF(), w, ls

        def brush_to_mpl(brush):
            if brush is None:
                return (0.2, 0.4, 0.8), 0.3
            c = pg.mkBrush(brush).color()
            return (c.redF(), c.greenF(), c.blueF()), c.alphaF()

        pg_sym_map = {"o": "o", "s": "s", "t": "^", "t1": "v", "d": "D", "+": "+", "x": "x", "star": "*"}

        avg_color, avg_alpha, avg_w, _ = pen_to_mpl(avg_pen)
        trial_color, trial_alpha, trial_w, _ = pen_to_mpl(trial_pen)

        if get_force_opaque_trials():
            trial_alpha = 1.0

        use_rasterized = fmt in ("pdf", "svg")

        def _axis_label_text(pi: pg.PlotItem, side: str) -> str:
            try:
                ax_item = pi.getAxis(side)
                if ax_item is None:
                    return ""
                txt = (getattr(ax_item, "labelText", "") or "").strip()
                units = (getattr(ax_item, "labelUnits", "") or "").strip()
                if txt and units and f"({units})" not in txt and f"[{units}]" not in txt:
                    return f"{txt} ({units})"
                return txt
            except Exception:
                return ""

        for i, (label, plot_item) in enumerate(plots_to_export):
            ax = axes[i]
            ax.set_facecolor("white")

            vb = plot_item.getViewBox()
            x_range = vb.viewRange()[0]
            y_range = vb.viewRange()[1]

            # 2a. PlotDataItems (skip hidden pooled sweeps, prefer full-resolution raw data)
            plotted_items = (
                plot_item.listDataItems()
                if hasattr(plot_item, "listDataItems")
                else [it for it in plot_item.items if isinstance(it, pg.PlotDataItem)]
            )

            for item in plotted_items:
                try:
                    if hasattr(item, "isVisible") and not item.isVisible():
                        continue
                    item_traces = _extract_item_export_traces(item)
                    if not item_traces:
                        continue

                    opts = getattr(item, "opts", {}) or {}
                    item_name = str(opts.get("name") or (item.name() if hasattr(item, "name") else "") or "")
                    is_average = "average" in item_name.lower() or "avg" in item_name.lower()

                    item_pen = opts.get("pen")
                    symbol = opts.get("symbol")

                    # Symbol-only PlotDataItem (e.g. popup scatter points / Phase Plane markers)
                    if item_pen is None and symbol is not None:
                        sym_brush = opts.get("symbolBrush")
                        mc, ma = brush_to_mpl(sym_brush)
                        ms = float(opts.get("symbolSize", 8))
                        for x_data, y_data in item_traces:
                            ax.scatter(
                                x_data,
                                y_data,
                                s=ms * ms * 0.6,
                                color=[(*mc, max(0.2, ma))],
                                marker=pg_sym_map.get(str(symbol), "o"),
                                edgecolors="#222222",
                                linewidths=0.6,
                                zorder=15,
                            )
                        continue

                    ls = "-"
                    lw = avg_w if is_average else trial_w
                    if item_pen is not None:
                        qpen = item_pen if isinstance(item_pen, QtGui.QPen) else pg.mkPen(item_pen)
                        if qpen.style() == QtCore.Qt.PenStyle.NoPen:
                            mp_color, mp_alpha = None, 0.0
                        else:
                            mp_color, mp_alpha, lw, ls = pen_to_mpl(qpen)
                    else:
                        mp_color, mp_alpha = (avg_color, avg_alpha) if is_average else (trial_color, trial_alpha)

                    if mp_color is not None and mp_alpha > 0:
                        eff_alpha = 1.0 if (not is_average and get_force_opaque_trials()) else mp_alpha
                        eff_lw = max(0.6, lw * 0.85)
                        eff_z = 10 if is_average else 2
                        for x_data, y_data in item_traces:
                            ax.plot(
                                x_data,
                                y_data,
                                color=mp_color,
                                alpha=eff_alpha,
                                linewidth=eff_lw,
                                linestyle=ls,
                                zorder=eff_z,
                                rasterized=(False if (is_average or len(x_data) < 2000) else use_rasterized),
                            )

                    if symbol is not None:
                        sym_brush = opts.get("symbolBrush")
                        mc, ma = brush_to_mpl(sym_brush) if sym_brush is not None else (mp_color or (0, 0, 0), 1.0)
                        ms = float(opts.get("symbolSize", 7))
                        for x_data, y_data in item_traces:
                            ax.scatter(
                                x_data,
                                y_data,
                                s=ms * ms * 0.55,
                                color=[(*mc, max(0.25, ma))],
                                marker=pg_sym_map.get(str(symbol), "o"),
                                edgecolors="#222222",
                                linewidths=0.5,
                                zorder=14,
                            )
                except Exception as e:
                    log.warning(f"Failed to extract data from PlotDataItem: {e}")

            # 2b. Analysis overlays: curves, scatters, lines, regions, fills, text
            for item in getattr(plot_item, "items", []):
                try:
                    if isinstance(item, pg.PlotDataItem):
                        continue
                    if hasattr(item, "isVisible") and not item.isVisible():
                        continue

                    if isinstance(item, pg.FillBetweenItem):
                        curves = getattr(item, "curves", None)
                        if curves and len(curves) >= 2:
                            x1, y1 = curves[0].getData()
                            x2, y2 = curves[1].getData()
                            if x1 is not None and y1 is not None and y2 is not None and len(x1) == len(y1) == len(y2):
                                raw_brush = getattr(item, "brush", None)
                                if callable(raw_brush):
                                    raw_brush = raw_brush()
                                fc, fa = brush_to_mpl(raw_brush)
                                ax.fill_between(x1, y1, y2, color=fc, alpha=fa, zorder=3, rasterized=use_rasterized)

                    elif isinstance(item, pg.PlotCurveItem):
                        xc, yc = item.getData()
                        if xc is not None and yc is not None and len(xc) >= 2:
                            qpen = pg.mkPen(item.opts.get("pen"))
                            if qpen.style() != QtCore.Qt.PenStyle.NoPen:
                                cc, ca, cw, cls = pen_to_mpl(qpen)
                                ax.plot(
                                    xc,
                                    yc,
                                    color=cc,
                                    alpha=ca,
                                    linewidth=max(0.8, cw * 0.85),
                                    linestyle=cls,
                                    zorder=12,
                                )

                    elif isinstance(item, pg.ScatterPlotItem):
                        xs, ys = item.getData()
                        if xs is not None and ys is not None and len(xs) > 0:
                            fc, fa = brush_to_mpl(item.opts.get("brush"))
                            sz = float(item.opts.get("size", 9))
                            sym = pg_sym_map.get(str(item.opts.get("symbol", "o")), "o")
                            ax.scatter(
                                xs,
                                ys,
                                s=sz * sz * 0.6,
                                color=[(*fc, max(0.3, fa))],
                                marker=sym,
                                edgecolors="#222222",
                                linewidths=0.6,
                                zorder=16,
                            )

                    elif isinstance(item, pg.InfiniteLine):
                        pos_val = float(item.value())
                        qpen = pg.mkPen(item.pen)
                        lc, la, lw, lls = pen_to_mpl(qpen)
                        if abs(float(item.angle) - 90.0) < 1e-3:
                            ax.axvline(pos_val, color=lc, alpha=la, linewidth=lw, linestyle=lls, zorder=11)
                        elif abs(float(item.angle)) < 1e-3:
                            ax.axhline(pos_val, color=lc, alpha=la, linewidth=lw, linestyle=lls, zorder=11)

                    elif isinstance(item, pg.LinearRegionItem):
                        r0, r1 = item.getRegion()
                        raw_brush = getattr(item, "brush", None)
                        if callable(raw_brush):
                            raw_brush = raw_brush()
                        rc, ra = brush_to_mpl(raw_brush)
                        if getattr(item, "orientation", "vertical") == "horizontal":
                            ax.axhspan(r0, r1, color=rc, alpha=ra, zorder=1)
                        else:
                            ax.axvspan(r0, r1, color=rc, alpha=ra, zorder=1)

                    elif isinstance(item, pg.TextItem):
                        txt = item.toPlainText().strip()
                        if txt:
                            pos = item.pos()
                            ax.text(
                                float(pos.x()),
                                float(pos.y()),
                                txt,
                                fontsize=8.5,
                                color="#111111",
                                bbox={
                                    "boxstyle": "round,pad=0.25",
                                    "facecolor": "white",
                                    "edgecolor": "#666666",
                                    "alpha": 0.88,
                                },
                                zorder=20,
                            )
                except Exception as exc:
                    log.debug("Skipped overlay item during Matplotlib export: %s", exc)

            ax.set_xlim(x_range)
            ax.set_ylim(y_range)

            # Axis labels & title: preserve PlotItem labels first, fall back to Recording channel metadata
            y_lbl = _axis_label_text(plot_item, "left")
            has_rec_chan = (
                self.wrapper
                and self.recording
                and hasattr(self.recording, "channels")
                and label in self.recording.channels
            )
            if not y_lbl and has_rec_chan:
                chan = self.recording.channels[label]
                y_lbl = f"{chan.get_primary_data_label()} ({chan.units})"
            ax.set_ylabel(y_lbl or label)

            x_lbl = _axis_label_text(plot_item, "bottom")
            if x_lbl and (not share_x or i == n_plots - 1):
                ax.set_xlabel(x_lbl)

            try:
                title_txt = (plot_item.titleLabel.text or "").strip() if getattr(plot_item, "titleLabel", None) else ""
                if title_txt:
                    ax.set_title(title_txt, fontsize=10)
            except Exception:
                pass

            ax.spines["right"].set_visible(False)
            ax.spines["top"].set_visible(False)
            if grid_on and grid_pen is not None:
                ax.grid(True, alpha=grid_alpha)
            else:
                ax.grid(False)

        if not axes[-1].get_xlabel():
            bot_lbl = _axis_label_text(plots_to_export[-1][1], "bottom")
            axes[-1].set_xlabel(bot_lbl or "Time (s)")

        plt.tight_layout()

        with matplotlib.rc_context(rc_overrides):
            fig.savefig(
                filename,
                format=fmt,
                dpi=export_dpi,
                facecolor="white",
                transparent=False,
            )
        plt.close(fig)
        log.info(f"Exported vector plot to {filename} (hybrid rendering, dpi={export_dpi})")
        return True
