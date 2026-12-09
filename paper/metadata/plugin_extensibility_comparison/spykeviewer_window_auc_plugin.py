# -*- coding: utf-8 -*-
"""Documented reference implementation in Spyke Viewer 0.4.2 (Pröpper & Obermayer, 2013).

Spyke Viewer uses ``spykeutils.plugin.analysis_plugin.AnalysisPlugin`` paired with
``gui_data`` (wrapping ``guidata``) so class-level ``FloatItem`` attributes auto-render
a parameter dialog in the GUI and serialize to ``.cfg`` files for ``spykeplugin`` CLI
execution. Plotting requires explicit Matplotlib calls inside ``start()`` because the
plugin API does not declare overlays onto a live sweep canvas.

Note: Spyke Viewer 0.4.2 targets legacy Python 2.7 / PyQt4 / guidata < 1.7 and is
included here as a static API and line-count reference per Comment #21.
"""

import matplotlib.pyplot as plt
import numpy as np
import quantities as pq
from spykeutils.plugin import analysis_plugin, gui_data


class WindowDeflectionAUCPlugin(analysis_plugin.AnalysisPlugin):
    baseline_end_s = gui_data.FloatItem("Baseline End (s)", default=0.04, min=0.0, max=10.0)
    window_start_s = gui_data.FloatItem("Window Start (s)", default=0.05, min=0.0, max=10.0)
    window_end_s = gui_data.FloatItem("Window End (s)", default=0.45, min=0.0, max=10.0)
    show_plot = gui_data.BoolItem("Show Plot Window", default=True)

    def get_name(self):
        return "Window Deflection AUC"

    def start(self, current, selections):
        results = []
        for sig in current.analog_signals():
            t_arr = sig.times.rescale(pq.s).magnitude
            v_arr = sig.rescale(pq.mV).magnitude.ravel()
            base_mask = (t_arr >= t_arr[0]) & (t_arr <= self.baseline_end_s)
            win_mask = (t_arr >= self.window_start_s) & (t_arr <= self.window_end_s)
            if not np.any(base_mask) or np.sum(win_mask) < 2:
                continue
            base_mv = float(np.mean(v_arr[base_mask]))
            t_win, v_win = t_arr[win_mask], v_arr[win_mask]
            auc_mv_s = float(np.trapz(v_win - base_mv, t_win))
            pk_rel = int(np.argmax(np.abs(v_win - base_mv)))
            pk_def = float(v_win[pk_rel] - base_mv)
            results.append((base_mv, auc_mv_s, pk_def))
            if self.show_plot:
                fig, ax = plt.subplots()
                ax.plot(t_arr, v_arr)
                ax.axhline(base_mv, linestyle="--")
                ax.axvspan(self.window_start_s, self.window_end_s, alpha=0.2)
                ax.plot(t_win[pk_rel], v_win[pk_rel], "ro")
                plt.show()
        return results
