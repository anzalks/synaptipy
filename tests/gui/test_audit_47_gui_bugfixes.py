# -*- coding: utf-8 -*-
"""GUI regression tests verifying audited defects BUG-25, BUG-26, and BUG-40 through BUG-44."""

from __future__ import annotations

import zipfile
from unittest.mock import MagicMock

import numpy as np
import pandas as pd
from PySide6 import QtCore, QtWidgets

from synaptipy.application.gui.batch_dialog import BatchAnalysisDialog
from synaptipy.application.gui.dialogs.protocol_map_dialog import ProtocolMapDialog
from synaptipy.application.gui.explorer.explorer_tab import ExplorerTab
from synaptipy.application.gui.exporter_tab import ExporterTab
from synaptipy.application.startup_manager import VersionCheckerWorker
from synaptipy.core.data_model import Channel, Recording
from synaptipy.core.protocols import ProtocolAssignment, ProtocolSource
from synaptipy.shared.data_cache import DataCache


def test_bug26_exporter_tab_preserves_sodium_na_none_and_direct_csv_path(qtbot, tmp_path):
    """BUG-26: _write_tidy_csvs must preserve 'Na'/'None', write .csv directly, and sanitize .zip member names."""
    tab = ExporterTab(
        nwb_exporter_ref=MagicMock(),
        settings_ref=MagicMock(spec=QtCore.QSettings),
        status_bar_ref=MagicMock(spec=QtWidgets.QStatusBar),
    )
    qtbot.addWidget(tab)

    rows = [
        {
            "analysis_type": "Ion: GHK / Na*?",
            "permeant_ion": "Na",
            "filter_mode": "None",
            "v_half_mv": -28.5,
        }
    ]
    csv_out = tmp_path / "results.csv"
    written_path = tab._write_tidy_csvs(rows, str(csv_out))
    assert written_path == csv_out
    assert csv_out.is_file()
    df_read = pd.read_csv(csv_out, keep_default_na=False)
    assert list(df_read["permeant_ion"]) == ["Na"]
    assert list(df_read["filter_mode"]) == ["None"]

    zip_out = tmp_path / "bundle.zip"
    written_zip = tab._write_tidy_csvs(rows, str(zip_out))
    assert written_zip == zip_out and zip_out.is_file()
    with zipfile.ZipFile(zip_out, "r") as zf:
        names = zf.namelist()
    csv_names = [n for n in names if n.endswith(".csv")]
    assert len(csv_names) == 1
    assert any(n.endswith("_provenance.json") for n in names)
    assert all(ch not in n for n in names for ch in ':*?"<>|\\')


def test_bug40_explorer_display_recording_does_not_close_cached_recording(qtbot, tmp_path):
    """BUG-40: Switching recordings in ExplorerTab must not close a Recording still held in DataCache."""
    cache = DataCache.get_instance()
    cache.clear()
    f1 = tmp_path / "rec1.abf"
    f2 = tmp_path / "rec2.abf"
    f1.write_bytes(b"ABF1")
    f2.write_bytes(b"ABF2")

    rec1 = Recording(f1)
    rec1.channels = {"0": Channel("0", "Vm", "mV", 10_000.0, [np.zeros(100)])}
    rec2 = Recording(f2)
    rec2.channels = {"0": Channel("0", "Vm", "mV", 10_000.0, [np.ones(100)])}
    cache.put(f1, rec1)

    status_bar = QtWidgets.QStatusBar()
    qtbot.addWidget(status_bar)
    explorer = ExplorerTab(MagicMock(), MagicMock(), status_bar)
    qtbot.addWidget(explorer)

    explorer._display_recording(rec1)
    explorer._display_recording(rec2)
    assert rec1._closed is False

    explorer.cleanup()


def test_bug43_batch_dialog_bulk_save_preserves_source_file_path(qtbot, tmp_path):
    """BUG-43: _save_results_to_main_window maps source_file_path and uses add_saved_results_bulk once."""

    class _BulkWindow(QtWidgets.QWidget):
        def __init__(self):
            super().__init__()
            self.bulk_calls = []

        def add_saved_result(self, row):
            raise AssertionError("Should call add_saved_results_bulk instead of per-row add_saved_result")

        def add_saved_results_bulk(self, rows):
            self.bulk_calls.append(list(rows))

    host = _BulkWindow()
    qtbot.addWidget(host)
    dlg = BatchAnalysisDialog(files=[], parent=host)
    qtbot.addWidget(dlg)

    df = pd.DataFrame(
        [
            {
                "file_path": str(tmp_path / "cell_a.abf"),
                "file_name": "cell_a.abf",
                "analysis": "rmp_analysis",
                "rmp": -65.0,
            },
            {
                "file_path": str(tmp_path / "cell_b.abf"),
                "file_name": "cell_b.abf",
                "analysis": "rmp_analysis",
                "rmp": -67.0,
            },
        ]
    )
    dlg._save_results_to_main_window(df)
    assert len(host.bulk_calls) == 1
    saved = host.bulk_calls[0]
    assert len(saved) == 2
    assert saved[0]["source_file_path"] == str(tmp_path / "cell_a.abf")
    assert saved[1]["source_file_path"] == str(tmp_path / "cell_b.abf")


def test_bug44_protocol_map_zero_and_negative_segments_and_pep440_version_compare(qtbot, tmp_path):
    """BUG-44: ProtocolMapDialog accepts t=0.0 and negative times, prevents forged RECORDED, and PEP 440 works."""
    rec = Recording(tmp_path / "proto.abf")
    rec.channels = {"0": Channel("0", "Vm", "mV", 10_000.0, [np.zeros(200), np.zeros(200)])}
    rec.protocol_map.add(
        ProtocolAssignment(
            protocol_family="recorded_evidence",
            trial_indices=(0,),
            label="Auto DAC",
            source=ProtocolSource.RECORDED,
            parameters={"auto_detected": True},
            is_analysis_segment=False,
        )
    )
    dlg = ProtocolMapDialog(rec, current_trial=0)
    qtbot.addWidget(dlg)

    # Select and then deselect detected evidence: source must revert away from RECORDED
    dlg.detected_evidence.setCurrentIndex(1)
    assert dlg.source.currentText() == ProtocolSource.RECORDED.value
    dlg.detected_evidence.setCurrentIndex(0)
    assert dlg.source.currentText() == ProtocolSource.MANUAL.value

    # Segment starting at 0.0 s ([0.0, 0.25]) must preserve start_time == 0.0 (not None)
    dlg.trials.setText("1")
    dlg.family.setCurrentText("current_step")
    dlg.start.setValue(0.0)
    dlg.end.setValue(0.25)
    dlg._add()
    seg0 = [a for a in rec.protocol_map.assignments if a.protocol_family == "current_step"]
    assert len(seg0) == 1
    assert seg0[0].start_time == 0.0 and seg0[0].end_time == 0.25

    # Pre-trigger negative segment ([-0.05, 0.0]) on trial 2 must preserve start=-0.05, end=0.0
    dlg.trials.setText("2")
    dlg.family.setCurrentText("single_stim")
    dlg.start.setValue(-0.05)
    dlg.end.setValue(0.0)
    dlg._add()
    seg_neg = [a for a in rec.protocol_map.assignments if a.protocol_family == "single_stim"]
    assert len(seg_neg) == 1
    assert seg_neg[0].start_time == -0.05 and seg_neg[0].end_time == 0.0

    # PEP 440 pre-release comparison
    assert VersionCheckerWorker._is_newer("0.1.2", "0.1.2b3") is True
    assert VersionCheckerWorker._is_newer("0.1.2b3", "0.1.2") is False
    assert VersionCheckerWorker._is_newer("0.1.2b4", "0.1.2b3") is True
