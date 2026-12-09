import logging
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pyqtgraph as pg
from PySide6 import QtCore, QtWidgets

log = logging.getLogger(__name__)
_ORIG_PG_TEXT_ITEM = pg.TextItem


def _make_cursor_text_item(
    text: str,
    fg_color: Any,
    bg_color: Any,
    target_plot: Any,
    pos_xy: Tuple[float, float],
) -> Any:
    """Create a draggable cursor readout label (falling back to ``pg.TextItem`` when mocked in unit tests)."""
    if pg.TextItem is not _ORIG_PG_TEXT_ITEM:
        item = pg.TextItem(text=text, color=fg_color, fill=pg.mkBrush(bg_color), anchor=(0.5, 1.2))
        target_plot.addItem(item, ignoreBounds=True)
        item.setPos(pos_xy[0], pos_xy[1])
        return item

    from synaptipy.shared.draggable_text_item import DraggableTextItem

    item = DraggableTextItem(text=text, color=fg_color, fill=pg.mkBrush(bg_color), anchor=(0.5, 1.2))
    item.setZValue(98)
    item.bind_leader(target_plot, pos_xy)
    item.set_default_pos(pos_xy[0], pos_xy[1], leader_target=pos_xy)
    target_plot.addItem(item, ignoreBounds=True)
    return item


def _extract_viewbox_pixel_size(vb: Any) -> Tuple[Optional[float], Optional[float]]:
    """Return ``(width_px, height_px)`` of *vb* when finite numeric dimensions exist."""
    if vb is None or not hasattr(vb, "sceneBoundingRect"):
        return None, None
    try:
        rect = vb.sceneBoundingRect()
        w = rect.width() if hasattr(rect, "width") else None
        h = rect.height() if hasattr(rect, "height") else None
        if (
            isinstance(w, (int, float, np.number))
            and isinstance(h, (int, float, np.number))
            and not isinstance(w, bool)
            and not isinstance(h, bool)
            and np.isfinite(float(w))
            and np.isfinite(float(h))
            and float(w) > 1.0
            and float(h) > 1.0
        ):
            return float(w), float(h)
    except Exception:
        pass
    return None, None


def _monotonic_window_bounds(
    x_arr: np.ndarray,
    y_arr: np.ndarray,
    click_x: float,
    click_y: float,
    sx: float,
    sy: float,
    x_range: float,
) -> Tuple[int, int]:
    """Return exact triangle-inequality ``(lo, hi)`` bounds when *x_arr* is sorted ascending."""
    n = len(x_arr)
    if n <= 512 or not (np.isfinite(x_arr[0]) and np.isfinite(x_arr[-1]) and x_arr[0] <= x_arr[-1]):
        return 0, n
    stride = max(1, n // 256)
    coarse = x_arr[::stride]
    if not (np.all(np.isfinite(coarse)) and np.all(np.diff(coarse) >= 0.0)):
        return 0, n
    idx0 = int(np.clip(np.searchsorted(x_arr, click_x), 0, n - 1))
    if idx0 > 0 and abs(x_arr[idx0 - 1] - click_x) < abs(x_arr[idx0] - click_x):
        idx0 -= 1
    if not (np.isfinite(x_arr[idx0]) and np.isfinite(y_arr[idx0])):
        return 0, n
    r_bound = float(np.hypot((x_arr[idx0] - click_x) * sx, (y_arr[idx0] - click_y) * sy))
    dx_max = (r_bound / sx) if sx > 0 else abs(float(x_range))
    lo = max(0, int(np.searchsorted(x_arr, click_x - dx_max, side="left")) - 1)
    hi = min(n, int(np.searchsorted(x_arr, click_x + dx_max, side="right")) + 1)
    return lo, hi


def find_nearest_2d_point(
    x_data: Any,
    y_data: Any,
    click_x: float,
    click_y: float,
    x_range: float,
    y_range: float,
    px_width: Optional[float] = None,
    px_height: Optional[float] = None,
) -> Optional[Tuple[int, float, float, float]]:
    """Return ``(best_idx, pt_x, pt_y, dist_sq)`` minimizing 2-D screen-space distance.

    Scales ``(dx, dy)`` into isotropic screen-pixel units when ``px_width`` and
    ``px_height`` are available, falling back to viewport-normalised ``[0, 1]^2``
    coordinates otherwise.
    """
    x_arr = np.asarray(x_data, dtype=float)
    y_arr = np.asarray(y_data, dtype=float)
    n = len(x_arr)
    if n == 0 or len(y_arr) != n or x_range == 0 or y_range == 0:
        return None

    if px_width is not None and px_height is not None and px_width > 1.0 and px_height > 1.0:
        sx = float(px_width) / abs(float(x_range))
        sy = float(px_height) / abs(float(y_range))
    else:
        sx = 1.0 / abs(float(x_range))
        sy = 1.0 / abs(float(y_range))

    lo, hi = _monotonic_window_bounds(x_arr, y_arr, click_x, click_y, sx, sy, x_range)
    dx = (x_arr[lo:hi] - click_x) * sx
    dy = (y_arr[lo:hi] - click_y) * sy
    d2 = dx * dx + dy * dy
    valid = np.isfinite(d2)
    if not np.any(valid):
        if lo == 0 and hi == n:
            return None
        lo, hi = 0, n
        dx = (x_arr - click_x) * sx
        dy = (y_arr - click_y) * sy
        d2 = dx * dx + dy * dy
        valid = np.isfinite(d2)
        if not np.any(valid):
            return None

    safe_d2 = np.where(valid, d2, np.inf)
    rel_idx = int(np.argmin(safe_d2))
    best_idx = lo + rel_idx
    return best_idx, float(x_arr[best_idx]), float(y_arr[best_idx]), float(safe_d2[rel_idx])


class CursorToolManager(QtCore.QObject):
    """
    Decoupled manager for persistent interactive cursors and delta-mode measurements
    on any pyqtgraph widget (PlotWidget or GraphicsLayoutWidget).
    """

    cursor_added = QtCore.Signal(float, float)

    def __init__(self, widget: QtWidgets.QWidget, scene: pg.GraphicsScene, parent=None):
        super().__init__(parent)
        self.widget = widget
        self.scene = scene

        self._cursor_mode_enabled = False
        self._delta_mode_enabled = False

        self._cursor_history: List[Dict[str, Any]] = []
        self._delta_anchor: Optional[Dict[str, Any]] = None
        self._delta_pair_counter = 0

        # Bind event
        self.scene.sigMouseClicked.connect(self._on_mouse_clicked)

    def set_cursor_enabled(self, enabled: bool):
        self._cursor_mode_enabled = enabled

    def set_delta_mode_enabled(self, enabled: bool):
        self._delta_mode_enabled = enabled
        if not enabled and self._delta_anchor:
            plot = self._delta_anchor.get("plot")
            if plot:
                plot.removeItem(self._delta_anchor["marker"])
                plot.removeItem(self._delta_anchor["text"])
            self._delta_anchor = None

    def _get_all_plots(self) -> List[pg.PlotItem]:
        if isinstance(self.widget, pg.PlotWidget):
            return [self.widget.getPlotItem()]

        plots = []
        for item in self.scene.items():
            if isinstance(item, pg.PlotItem):
                plots.append(item)
        return plots

    def _find_nearest_point(
        self,
        click_x: float,
        click_y: float,
        x_range: float,
        y_range: float,
        items: List,
        px_width: Optional[float] = None,
        px_height: Optional[float] = None,
    ):
        """Return (best_x, best_y) nearest to the click in screen-pixel or normalised 2-D space."""
        best_x = None
        best_y = None
        min_dist = float("inf")
        for item in items:
            if callable(getattr(item, "isVisible", None)) and item.isVisible() is False:
                continue
            if getattr(item, "_synaptipy_role", None) in ("cursor_connector", "annotation_leader", "bracket"):
                continue
            xData = getattr(item, "xData", None)
            yData = getattr(item, "yData", None)
            if xData is None or yData is None or len(xData) == 0 or len(xData) != len(yData):
                continue
            candidate = find_nearest_2d_point(
                xData,
                yData,
                click_x,
                click_y,
                x_range,
                y_range,
                px_width=px_width,
                px_height=px_height,
            )
            if candidate is None:
                continue
            _, pt_x, pt_y, dist_sq = candidate
            if dist_sq < min_dist:
                min_dist = dist_sq
                best_x = pt_x
                best_y = pt_y
        return best_x, best_y

    def _resolve_clicked_plot(self, pos) -> Optional[pg.PlotItem]:
        """Return the first PlotItem whose bounding rect contains *pos*."""
        for plot in self._get_all_plots():
            if plot.getViewBox() and plot.sceneBoundingRect().contains(pos):
                return plot
        return None

    def _on_mouse_clicked(self, event):
        if not self._cursor_mode_enabled:
            return
        if event.button() != QtCore.Qt.MouseButton.LeftButton:
            return
        if getattr(event, "isAccepted", lambda: False)() is True:
            return

        pos = event.scenePos()
        clicked_plot = self._resolve_clicked_plot(pos)
        if not clicked_plot:
            return

        vb = clicked_plot.getViewBox()
        if not vb:
            return

        mouse_point = vb.mapSceneToView(pos)
        click_x = mouse_point.x()
        click_y = mouse_point.y()

        view_rect = vb.viewRange()
        x_range = view_rect[0][1] - view_rect[0][0]
        y_range = view_rect[1][1] - view_rect[1][0]
        if x_range == 0 or y_range == 0:
            return

        px_w, px_h = _extract_viewbox_pixel_size(vb)
        best_x, best_y = self._find_nearest_point(
            click_x,
            click_y,
            x_range,
            y_range,
            clicked_plot.listDataItems(),
            px_width=px_w,
            px_height=px_h,
        )
        if best_x is None:
            return

        if self._delta_mode_enabled:
            self.handle_delta_click(best_x, best_y, clicked_plot)
        else:
            self.add_cursor_box(best_x, best_y, clicked_plot)

    @staticmethod
    def _resolve_cursor_colors():
        """Return ``(bg_qcolor, fg_color_str)`` with legible contrast over OS accent fill."""
        try:
            from synaptipy.shared.zoom_theme import get_system_accent_color

            bg_color = pg.mkColor(get_system_accent_color())
        except ImportError:
            bg_color = pg.mkColor(0, 120, 215)

        luminance = (0.299 * bg_color.red() + 0.587 * bg_color.green() + 0.114 * bg_color.blue()) / 255.0
        fg_color = "#111111" if luminance > 0.62 else "white"
        if bg_color.alpha() == 255:
            bg_color.setAlpha(205)
        return bg_color, fg_color

    def handle_delta_click(self, x_val: float, y_val: float, target_plot: pg.PlotItem):
        bg_color, fg_color = self._resolve_cursor_colors()

        pair_id = self._delta_pair_counter + 1

        if not self._delta_anchor:
            marker = pg.ScatterPlotItem(x=[x_val], y=[y_val], size=10, pen=pg.mkPen(None), brush=pg.mkBrush(bg_color))
            target_plot.addItem(marker, ignoreBounds=True)

            text_item = _make_cursor_text_item(
                f"[Pair {pair_id} Start] X: {x_val:.4g}\nY: {y_val:.4g}",
                fg_color,
                bg_color,
                target_plot,
                (x_val, y_val),
            )

            self._delta_anchor = {"x": x_val, "y": y_val, "marker": marker, "text": text_item, "plot": target_plot}
        else:
            x1 = self._delta_anchor["x"]
            y1 = self._delta_anchor["y"]
            marker1 = self._delta_anchor["marker"]
            text1 = self._delta_anchor["text"]
            plot1 = self._delta_anchor["plot"]

            if target_plot != plot1:
                plot1.removeItem(marker1)
                plot1.removeItem(text1)
                self._delta_anchor = None
                self.handle_delta_click(x_val, y_val, target_plot)
                return

            marker2 = pg.ScatterPlotItem(x=[x_val], y=[y_val], size=10, pen=pg.mkPen(None), brush=pg.mkBrush(bg_color))
            target_plot.addItem(marker2, ignoreBounds=True)

            text2 = _make_cursor_text_item(
                f"[Pair {pair_id} End] X: {x_val:.4g}\nY: {y_val:.4g}",
                fg_color,
                bg_color,
                target_plot,
                (x_val, y_val),
            )

            line = pg.PlotDataItem([x1, x_val], [y1, y_val], pen=pg.mkPen(bg_color, style=QtCore.Qt.DashLine))
            line._synaptipy_role = "cursor_connector"
            target_plot.addItem(line, ignoreBounds=True)

            dx = x_val - x1
            dy = y_val - y1

            mid_x = (x1 + x_val) / 2
            mid_y = (y1 + y_val) / 2
            mid_text = _make_cursor_text_item(
                f"[Pair {pair_id}]\nΔX: {dx:.4g}\nΔY: {dy:.4g}",
                fg_color,
                bg_color,
                target_plot,
                (mid_x, mid_y),
            )

            self._cursor_history.append(
                {
                    "type": "delta",
                    "items": [marker1, text1, marker2, text2, line, mid_text],
                    "plot": target_plot,
                    "data": (x1, y1, x_val, y_val, dx, dy, pair_id),
                }
            )

            self._delta_pair_counter += 1
            self._delta_anchor = None
            self.cursor_added.emit(x_val, y_val)

    def add_cursor_box(self, x_val: float, y_val: float, target_plot: pg.PlotItem):
        bg_color, fg_color = self._resolve_cursor_colors()

        marker = pg.ScatterPlotItem(x=[x_val], y=[y_val], size=10, pen=pg.mkPen(None), brush=pg.mkBrush(bg_color))
        target_plot.addItem(marker, ignoreBounds=True)

        text_item = _make_cursor_text_item(
            f"X: {x_val:.4g}\nY: {y_val:.4g}",
            fg_color,
            bg_color,
            target_plot,
            (x_val, y_val),
        )

        self._cursor_history.append(
            {"type": "single", "items": [marker, text_item], "plot": target_plot, "data": (x_val, y_val)}
        )
        self.cursor_added.emit(x_val, y_val)

    def undo_last_cursor(self):
        self.undo()

    def undo(self):
        if self._delta_anchor:
            plot = self._delta_anchor.get("plot")
            if plot:
                plot.removeItem(self._delta_anchor["marker"])
                plot.removeItem(self._delta_anchor["text"])
            self._delta_anchor = None
            return

        if self._cursor_history:
            last = self._cursor_history.pop()
            plot = last.get("plot")
            if plot:
                for item in last["items"]:
                    plot.removeItem(item)
            if last["type"] == "delta":
                self._delta_pair_counter = max(0, self._delta_pair_counter - 1)

    def clear_all_cursors(self):
        self.clear()

    def clear(self):
        if self._delta_anchor:
            plot = self._delta_anchor.get("plot")
            if plot:
                plot.removeItem(self._delta_anchor["marker"])
                plot.removeItem(self._delta_anchor["text"])
            self._delta_anchor = None

        for entry in self._cursor_history:
            plot = entry.get("plot")
            if plot:
                for item in entry["items"]:
                    plot.removeItem(item)
        self._cursor_history.clear()
        self._delta_pair_counter = 0

    def get_cursor_history(self):
        """Return a copy of the cursor history list."""
        return self._cursor_history.copy()

    def get_history(self):
        """Public alias for get_cursor_history()."""
        return self.get_cursor_history()
