"""Check Analyser regions and units with the two-window plugin example."""

import copy
import sys
from unittest.mock import MagicMock

import numpy as np
import pytest
from PySide6 import QtCore

from synaptipy.application.gui.analysis_tabs.metadata_driven import MetadataDrivenAnalysisTab
from synaptipy.application.plugin_drafts.server import get_plugin_context
from synaptipy.application.plugin_manager import PluginManager
from synaptipy.core.analysis.registry import AnalysisRegistry
from synaptipy.core.data_model import Channel, Recording


def test_drag_response_window_onto_baseline(qtbot, tmp_path, monkeypatch):
    for attr in ("_registry", "_metadata", "_original_metadata", "_core_analyses"):
        monkeypatch.setattr(AnalysisRegistry, attr, copy.deepcopy(getattr(AnalysisRegistry, attr)))
    plugin = tmp_path / "two_window_voltage.py"
    plugin.write_text(get_plugin_context("two-window voltage")["example"]["source"], encoding="utf-8")
    assert PluginManager._load_single_plugin(plugin) is None
    monkeypatch.delitem(sys.modules, "synaptipy_plugin_two_window_voltage")

    recording = Recording(tmp_path / "synthetic.abf")
    signal = np.full(1000, -65.0)
    signal[500:800] = -59.0
    recording.channels = {
        "voltage": Channel("voltage", "Voltage", "mV", 1000, [signal]),
        "optical": Channel("optical", "Optical", "ΔF/F", 50, [np.zeros(50)]),
    }
    tab = MetadataDrivenAnalysisTab("two_window_voltage", neo_adapter=MagicMock())
    qtbot.addWidget(tab)
    tab._analysis_items = [{"path": recording.source_file, "target_type": "Current Trial", "trial_index": 0}]
    tab._selected_item_index = 0
    tab._on_item_load_success(recording)
    tab.signal_channel_combobox.setCurrentIndex(tab.signal_channel_combobox.findData("voltage"))
    tab._plot_selected_data()

    def measure():
        tab._trigger_analysis()
        return tab._last_analysis_result["metrics"]["Delta_mV"]

    assert measure() == pytest.approx(6)
    baseline = tab._interactive_regions["baseline_start"]
    response = tab._interactive_regions["response_start"]
    assert baseline is not response
    # Deliver the drag to pyqtgraph's region body so its normal finish signal drives the controls.
    for starting, x in [(True, 0.65), (False, 0.15)]:
        event = MagicMock()
        event.button.return_value = QtCore.Qt.MouseButton.LeftButton
        event.isStart.return_value = starting
        event.isFinish.return_value = not starting
        event.buttonDownPos.return_value = QtCore.QPointF(0.65, 0)
        event.pos.return_value = QtCore.QPointF(x, 0)
        response.mouseDragEvent(event)
    params = tab._gather_analysis_parameters()
    assert response.getRegion() == pytest.approx(baseline.getRegion())
    assert params["response_start"] == params["baseline_start"] == pytest.approx(0.1)
    assert params["response_end"] == params["baseline_end"] == pytest.approx(0.2)
    assert measure() == pytest.approx(0)

    tab.signal_channel_combobox.setCurrentIndex(tab.signal_channel_combobox.findData("optical"))
    tab._plot_selected_data()
    tab._trigger_analysis()
    assert "requires a channel in mV, not ΔF/F" in tab.analysis_message_label.text()
    assert tab.results_table.rowCount() == 0


def test_desktop_review_installs_the_displayed_snapshot(qtbot, monkeypatch, tmp_path):
    from synaptipy.application import plugin_manager
    from synaptipy.application.gui.dialogs.plugin_draft_dialog import PluginDraftDialog
    from synaptipy.application.plugin_drafts import sandbox, store
    from synaptipy.application.plugin_drafts.server import SYNTHETIC_TEST
    from synaptipy.application.plugin_drafts.worker import validate

    monkeypatch.setattr(store, "DRAFT_DIR", tmp_path / "drafts")
    monkeypatch.setattr(plugin_manager, "PLUGIN_DIR", tmp_path / "plugins")
    source = get_plugin_context("two-window voltage")["example"]["source"]
    draft = store.save_draft("two_window_voltage", "Response minus baseline", source, [SYNTHETIC_TEST])
    dialog = PluginDraftDialog(None, plugins_enabled=True)
    qtbot.addWidget(dialog)
    assert dialog.pages["Source"].toPlainText() == source
    assert "Response minus baseline" in dialog.pages["Definition"].toPlainText()
    assert not dialog.install_button.isEnabled()

    def run_fixture(payload):
        with monkeypatch.context() as registry:
            for attr in ("_registry", "_metadata", "_original_metadata", "_core_analyses"):
                registry.setattr(AnalysisRegistry, attr, copy.deepcopy(getattr(AnalysisRegistry, attr)))
            try:
                return validate(**payload)
            finally:
                sys.modules.pop("synaptipy_plugin_two_window_voltage", None)

    monkeypatch.setattr(sandbox, "run_worker", run_fixture)
    assert store.validate_draft(**draft)["passed"]
    dialog._refresh()
    assert draft["revision"] in dialog.pages["Validation"].toPlainText()
    assert dialog.install_button.isEnabled()
    dialog.install_button.click()
    assert dialog.installed_path.read_bytes() == source.encode("utf-8")
