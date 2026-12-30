# src/synaptipy/application/gui/dialogs/export_manager.py
# -*- coding: utf-8 -*-
"""
Export manager for analysis tabs.

Encapsulates popup-plot creation and plot-to-file saving so that
``BaseAnalysisTab`` can delegate all export logic here (Phase 4 of the
Composition-over-Inheritance refactor).
"""

import csv
import logging
from pathlib import Path
from typing import Any, Optional, Tuple

import pyqtgraph as pg
from PySide6 import QtCore, QtWidgets

from synaptipy.application.gui.dialogs.plot_export_dialog import PlotExportDialog
from synaptipy.shared.plot_exporter import PlotExporter

log = logging.getLogger(__name__)


class ExportManager(QtCore.QObject):
    """Handles popup plot creation and saving plots to files.

    This object is intended to be owned by a ``BaseAnalysisTab`` instance.
    It has no knowledge of analysis data - it only manages Qt windows and
    file I/O.

    Args:
        parent: The owning widget (``BaseAnalysisTab``).
    """

    def __init__(self, parent: Optional[QtWidgets.QWidget] = None) -> None:
        """Initialise the ExportManager."""
        super().__init__(parent)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def create_popup_plot(
        self,
        title: str,
        x_label: Optional[str] = None,
        y_label: Optional[str] = None,
        parent_widget: Optional[QtWidgets.QWidget] = None,
    ) -> Tuple[QtWidgets.QMainWindow, pg.PlotWidget]:
        """Create a standalone popup window containing a PlotWidget.

        The caller is responsible for appending the returned QMainWindow
        to its own popup-window registry (e.g. ``self._popup_windows``).

        Args:
            title: Window title string.
            x_label: Optional X-axis label.
            y_label: Optional Y-axis label.
            parent_widget: Qt parent for the window.

        Returns:
            ``(popup_window, plot_widget)`` tuple.
        """
        from synaptipy.shared.plot_factory import SynaptipyPlotFactory
        from synaptipy.shared.styling import style_button

        popup = QtWidgets.QMainWindow(parent_widget)
        popup.setWindowTitle(title)
        popup.resize(600, 440)
        popup.setAttribute(QtCore.Qt.WidgetAttribute.WA_DeleteOnClose, False)

        central_widget = QtWidgets.QWidget()
        popup.setCentralWidget(central_widget)
        layout = QtWidgets.QVBoxLayout(central_widget)

        plot_widget = SynaptipyPlotFactory.create_plot_widget(parent=central_widget)
        if x_label:
            plot_widget.setLabel("bottom", x_label)
        if y_label:
            plot_widget.setLabel("left", y_label)
        layout.addWidget(plot_widget, stretch=1)

        btn_layout = QtWidgets.QHBoxLayout()
        btn_layout.addStretch()

        reset_btn = QtWidgets.QPushButton("Reset View")
        reset_btn.setToolTip("Reset zoom and pan to fit all data in this popup.")
        style_button(reset_btn)
        reset_btn.clicked.connect(lambda: plot_widget.autoRange())
        btn_layout.addWidget(reset_btn)

        save_plot_btn = QtWidgets.QPushButton("Save Plot")
        save_plot_btn.setToolTip("Save this plot as an image or vector file (PNG, TIFF, JPG, SVG, PDF).")
        style_button(save_plot_btn)
        save_plot_btn.clicked.connect(lambda: self._save_popup_plot(plot_widget, title, popup))
        btn_layout.addWidget(save_plot_btn)

        export_btn = QtWidgets.QPushButton("Export Data")
        export_btn.setToolTip("Export the plotted data values as a CSV file.")
        style_button(export_btn)
        export_btn.clicked.connect(lambda: self._export_popup_data(plot_widget, title, popup))
        btn_layout.addWidget(export_btn)

        btn_layout.addStretch()
        layout.addLayout(btn_layout)

        popup.show()
        return popup, plot_widget

    def save_plot(
        self,
        plot_widget,
        tab_name: str,
        recording,
        parent_widget: Optional[QtWidgets.QWidget] = None,
    ) -> bool:
        """Open format/DPI dialogs then save *plot_widget* to a file.

        Args:
            plot_widget: pyqtgraph PlotItem or PlotWidget to export.
            tab_name: Used to generate the default filename suggestion.
            recording: Current recording object (may be None).
            parent_widget: Parent for dialogs.
        """
        try:
            default_name = tab_name.lower().replace("tab", "").replace(" ", "_") + "_plot"

            dialog = PlotExportDialog(parent_widget)
            if not dialog.exec():
                log.debug("[ExportManager] Save plot cancelled")
                return False

            settings = dialog.get_settings()
            fmt = settings["format"]
            dpi = settings["dpi"]

            filename, _ = QtWidgets.QFileDialog.getSaveFileName(
                parent_widget,
                "Save Plot",
                str(Path.home() / f"{default_name}.{fmt}"),
                f"Images (*.{fmt})",
            )
            if not filename:
                return False

            exporter = PlotExporter(recording=recording, plot_canvas_widget=plot_widget)
            success = exporter.export(filename, fmt, dpi)

            if success:
                log.debug("[ExportManager] Plot saved to %s", filename)
                return True
            log.warning("[ExportManager] PlotExporter.export() returned False")
            QtWidgets.QMessageBox.warning(parent_widget, "Save Error", f"Could not export plot to '{filename}'.")
            return False

        except Exception as exc:
            log.error("[ExportManager] Failed to save plot: %s", exc)
            QtWidgets.QMessageBox.critical(parent_widget, "Save Error", f"Failed to save plot:\n{exc}")
            return False

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _resolve_parent_recording(self) -> Any:
        """Resolve the active Recording from the parent tab or SessionManager for popup provenance."""
        parent = self.parent()
        while parent is not None:
            for attr in ("_selected_item_recording", "current_recording"):
                rec = getattr(parent, attr, None)
                if rec is not None:
                    return rec
            parent = parent.parent() if callable(getattr(parent, "parent", None)) else None
        try:
            from synaptipy.application.session_manager import SessionManager

            return SessionManager().current_recording
        except Exception:
            return None

    def _save_popup_plot(
        self,
        plot_widget: pg.PlotWidget,
        title: str,
        popup: QtWidgets.QMainWindow,
    ) -> None:
        """Save popup plot to file with full recording provenance."""
        try:
            dialog = PlotExportDialog(popup)
            if not dialog.exec():
                return

            cfg = dialog.get_settings()
            fmt = cfg["format"]
            dpi = cfg["dpi"]

            safe_title = title.lower().replace(" ", "_")
            filename, _ = QtWidgets.QFileDialog.getSaveFileName(
                popup,
                "Save Plot",
                str(Path.home() / f"{safe_title}.{fmt}"),
                f"Images (*.{fmt})",
            )
            if filename:
                rec = self._resolve_parent_recording()
                exporter = PlotExporter(
                    recording=rec,
                    plot_canvas_widget=plot_widget,
                    config={"plot_mode": "Popup", "popup_title": title},
                )
                exporter.export(filename, fmt, dpi)

        except Exception as exc:
            log.error("[ExportManager] Popup plot save error: %s", exc)
            QtWidgets.QMessageBox.critical(popup, "Save Error", str(exc))

    @staticmethod
    def _split_finite_trace_segments(
        x_arr: Any,
        y_arr: Any,
    ) -> list[tuple[Any, Any]]:
        """Split a trace at NaN separators into clean contiguous finite segments."""
        import numpy as np

        xv = np.asarray(x_arr, dtype=float)
        yv = np.asarray(y_arr, dtype=float)
        n_m = min(len(xv), len(yv))
        if n_m == 0:
            return []
        xv, yv = xv[:n_m], yv[:n_m]
        fin = np.isfinite(xv) & np.isfinite(yv)
        if np.all(fin):
            return [(xv, yv)]
        edges = np.flatnonzero(np.diff(np.concatenate(([False], fin, [False])).astype(int)))
        return [(xv[s:e], yv[s:e]) for s, e in edges.reshape(-1, 2) if e > s]

    @classmethod
    def _collect_popup_export_series(cls, plot_widget: pg.PlotWidget) -> list[tuple[str, Any, Any]]:
        """Collect full-resolution, NaN-free series from *plot_widget* items."""
        from synaptipy.infrastructure.exporters.csv_exporter import neutralize_csv_formula_cell
        from synaptipy.shared.plot_exporter import _extract_item_export_traces

        series_rows: list[tuple[str, Any, Any]] = []
        for item in plot_widget.getPlotItem().items:
            if not hasattr(item, "getData"):
                continue
            traces = _extract_item_export_traces(item)
            if not traces:
                continue
            raw_lbl = item.name() if callable(getattr(item, "name", None)) else None
            if not raw_lbl:
                raw_lbl = (getattr(item, "opts", {}) or {}).get("name")
            base_lbl = str(raw_lbl).strip() if raw_lbl else f"series_{len(series_rows) + 1}"
            sub_segs: list[tuple[Any, Any]] = []
            for tx, ty in traces:
                sub_segs.extend(cls._split_finite_trace_segments(tx, ty))
            for s_idx, (sx, sy) in enumerate(sub_segs):
                lbl = f"{base_lbl}_trial_{s_idx}" if len(sub_segs) > 1 else base_lbl
                series_rows.append((str(neutralize_csv_formula_cell(lbl)), sx, sy))
        return series_rows

    def _export_popup_data(
        self,
        plot_widget: pg.PlotWidget,
        title: str,
        popup: QtWidgets.QMainWindow,
    ) -> None:
        """Export full-resolution popup plot data to RFC 4180 CSV + provenance sidecar."""
        try:
            from synaptipy.infrastructure.exporters.csv_exporter import CSVExporter, _round_sig

            safe_title = title.lower().replace(" ", "_")
            filename, _ = QtWidgets.QFileDialog.getSaveFileName(
                popup,
                "Export Data",
                str(Path.home() / f"{safe_title}_data.csv"),
                "CSV Files (*.csv)",
            )
            if not filename:
                return

            series_rows = self._collect_popup_export_series(plot_widget)
            x_axis_lbl = str(plot_widget.getPlotItem().getAxis("bottom").labelText or "").lower()
            x_sig = 10 if ("time" in x_axis_lbl or "dwell" in x_axis_lbl) else 6

            out_p = Path(filename)
            out_p.parent.mkdir(parents=True, exist_ok=True)
            with open(out_p, "w", newline="", encoding="utf-8") as fh:
                writer = csv.writer(fh)
                if len(series_rows) > 1:
                    writer.writerow(["series", "x", "y"])
                    for lbl, xs, ys in series_rows:
                        for x, y in zip(xs, ys):
                            writer.writerow([lbl, _round_sig(float(x), x_sig), _round_sig(float(y), 6)])
                else:
                    writer.writerow(["x", "y"])
                    for _lbl, xs, ys in series_rows:
                        for x, y in zip(xs, ys):
                            writer.writerow([_round_sig(float(x), x_sig), _round_sig(float(y), 6)])

            rec = self._resolve_parent_recording()
            src_name = getattr(getattr(rec, "source_file", None), "name", "") if rec is not None else ""
            CSVExporter()._write_provenance(
                csv_path=out_p,
                results=[{"source_file_name": src_name, "analysis_type": title}],
                analysis_config={"export_source": "popup_plot_data", "popup_title": title},
            )

        except Exception as exc:
            log.error("[ExportManager] Popup data export error: %s", exc)
            QtWidgets.QMessageBox.critical(popup, "Export Error", str(exc))
