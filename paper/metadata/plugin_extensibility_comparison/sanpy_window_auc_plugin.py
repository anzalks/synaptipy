# -*- coding: utf-8 -*-
"""Equivalent custom analysis in SanPy 0.2.3.post13 (Comment #21 comparison).

SanPy splits extensions across two base classes:
1. ``baseUserAnalysis``: headless stat hook invoked at the end of ``bAnalysis.spikeDetect()``
   (writes per-spike entries into ``ba.spikeDict``, without GUI parameter spinboxes).
2. ``sanpyPlugin(QtWidgets.QWidget)``: interactive GUI window requiring explicit PyQt5
   widgets, layouts, and signal-slot callbacks for user-adjustable parameters.
"""

import numpy as np
import pyqtgraph as pg
from PyQt5 import QtWidgets
from sanpy.interface.plugins import sanpyPlugin
from sanpy.user_analysis.baseUserAnalysis import baseUserAnalysis


def _compute_auc_metrics(t_arr: np.ndarray, v_arr: np.ndarray, base_end: float, w_start: float, w_end: float):
    base_mask = (t_arr >= t_arr[0]) & (t_arr <= base_end)
    win_mask = (t_arr >= w_start) & (t_arr <= w_end)
    if not np.any(base_mask) or np.sum(win_mask) < 2:
        return np.nan, np.nan, np.nan, np.nan, np.nan
    base_mv = float(np.mean(v_arr[base_mask]))
    t_win, v_win = t_arr[win_mask], v_arr[win_mask]
    auc_fn = getattr(np, "trapezoid", getattr(np, "trapz", None))
    auc_mv_s = float(auc_fn(v_win - base_mv, t_win))
    pk_rel = int(np.argmax(np.abs(v_win - base_mv)))
    return base_mv, auc_mv_s, float(v_win[pk_rel] - base_mv), float(t_win[pk_rel]), float(v_win[pk_rel])


class windowDeflectionUserAnalysis(baseUserAnalysis):
    """Part 1: Headless per-spike stat hook (no GUI parameter editor)."""

    def defineUserStats(self):
        self.addUserStat("Window AUC (mV*s)", "user_window_auc_mv_s")
        self.addUserStat("Peak Deflection (mV)", "user_peak_deflection_mv")

    def run(self, baseline_end_s: float = 0.04, window_start_s: float = 0.05, window_end_s: float = 0.45):
        sweep_cache = {}
        for spike_idx in range(self.ba.numSpikes):
            sw = int(self.getSpikeValue(spike_idx, "sweep"))
            if sw not in sweep_cache:
                self.ba.fileLoader.setSweep(sw)
                sweep_cache[sw] = _compute_auc_metrics(
                    self.getSweepX(), self.getSweepY(), baseline_end_s, window_start_s, window_end_s
                )
            _, auc_val, pk_def, _, _ = sweep_cache[sw]
            self.setSpikeValue(spike_idx, "user_window_auc_mv_s", auc_val)
            self.setSpikeValue(spike_idx, "user_peak_deflection_mv", pk_def)
        return sweep_cache


class windowDeflectionGuiPlugin(sanpyPlugin):
    """Part 2: Interactive PyQt5 plugin window with parameter spinboxes and trace overlay."""

    myHumanName = "Window Deflection AUC"

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        layout = self.getVBoxLayout()
        ctrl_row = QtWidgets.QHBoxLayout()
        self.base_spin = QtWidgets.QDoubleSpinBox()
        self.base_spin.setRange(0.0, 10.0)
        self.base_spin.setValue(0.04)
        self.start_spin = QtWidgets.QDoubleSpinBox()
        self.start_spin.setRange(0.0, 10.0)
        self.start_spin.setValue(0.05)
        self.end_spin = QtWidgets.QDoubleSpinBox()
        self.end_spin.setRange(0.0, 10.0)
        self.end_spin.setValue(0.45)
        for lbl, sp in (
            ("Base End (s):", self.base_spin),
            ("Start (s):", self.start_spin),
            ("End (s):", self.end_spin),
        ):
            ctrl_row.addWidget(QtWidgets.QLabel(lbl))
            ctrl_row.addWidget(sp)
            sp.valueChanged.connect(self.replot)
        layout.addLayout(ctrl_row)
        self.result_label = QtWidgets.QLabel("")
        layout.addWidget(self.result_label)
        self.plot_widget = pg.PlotWidget()
        layout.addWidget(self.plot_widget)
        self.last_metrics = {}
        self.replot()

    def replot(self):
        if self.ba is None:
            return
        t_arr, v_arr = self.getSweep("x"), self.getSweep("y")
        base_mv, auc_val, pk_def, pk_t, pk_v = _compute_auc_metrics(
            t_arr, v_arr, self.base_spin.value(), self.start_spin.value(), self.end_spin.value()
        )
        self.last_metrics = {"baseline_mv": base_mv, "auc_mv_s": auc_val, "peak_deflection_mv": pk_def}
        self.result_label.setText(f"AUC = {auc_val:.6f} mV*s | Peak Deflection = {pk_def:.4f} mV")
        self.plot_widget.clear()
        self.plot_widget.plot(t_arr, v_arr)
        self.plot_widget.addItem(pg.InfiniteLine(pos=base_mv, angle=0))
        self.plot_widget.plot([pk_t], [pk_v], pen=None, symbol="o")
