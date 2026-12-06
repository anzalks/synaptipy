# tests/gui/test_preprocessing_reset.py
"""
Tests for preprocessing reset in analysis tabs.

Verifies that the 'Reset Preprocessing' button in analysis tabs:
1. Clears the pipeline and internal preprocessing state
2. Resets the PreprocessingWidget UI controls (combos back to "None")
3. Notifies the parent AnalyserTab to propagate reset globally
4. Re-plots with raw data
"""

from unittest.mock import MagicMock

import pytest

from synaptipy.application.gui.analysis_tabs.metadata_driven import MetadataDrivenAnalysisTab
from synaptipy.application.gui.widgets.preprocessing import PreprocessingWidget
from synaptipy.core.analysis.registry import AnalysisRegistry

# --- Fixtures ---


def _dummy_func(data, time, fs, **kwargs):
    return {"result": "ok"}


@pytest.fixture
def registered_dummy():
    """Register a dummy analysis for the duration of the test."""
    decorator = AnalysisRegistry.register(
        "test_preproc_reset",
        label="Preprocessing Reset Test",
        ui_params=[
            {"name": "p1", "type": "float", "default": 1.0, "label": "P1"},
        ],
    )
    decorator(_dummy_func)
    yield
    # Cleanup: remove from registry to avoid leaking to other tests
    AnalysisRegistry._registry.pop("test_preproc_reset", None)
    AnalysisRegistry._metadata.pop("test_preproc_reset", None)
    AnalysisRegistry._original_metadata.pop("test_preproc_reset", None)


# --- PreprocessingWidget tests ---


class TestPreprocessingWidgetReset:
    """Tests for the PreprocessingWidget reset_ui method."""

    def test_reset_ui_clears_combos(self, qtbot):
        """reset_ui() should set both combo boxes back to index 0 ('None')."""
        widget = PreprocessingWidget()
        qtbot.addWidget(widget)

        # Set combos to non-default values
        widget.baseline_type_combo.setCurrentIndex(2)  # "Mean"
        widget.filter_type_combo.setCurrentIndex(1)  # "Lowpass"
        assert widget.baseline_type_combo.currentIndex() != 0
        assert widget.filter_type_combo.currentIndex() != 0

        widget.reset_ui()

        assert widget.baseline_type_combo.currentIndex() == 0
        assert widget.filter_type_combo.currentIndex() == 0

    def test_reset_button_emits_signal(self, qtbot):
        """Clicking 'Reset Preprocessing' should emit preprocessing_reset_requested."""
        widget = PreprocessingWidget()
        qtbot.addWidget(widget)

        with qtbot.waitSignal(widget.preprocessing_reset_requested, timeout=1000):
            widget.reset_btn.click()


# --- BaseAnalysisTab preprocessing reset tests ---


class TestAnalysisTabPreprocessingReset:
    """Tests for preprocessing reset in analysis sub-tabs."""

    def test_reset_clears_pipeline(self, qtbot, registered_dummy, monkeypatch):
        """_handle_preprocessing_reset clears pipeline and settings."""
        neo_adapter = MagicMock()
        monkeypatch.setattr(
            "synaptipy.application.gui.analysis_tabs.base.BaseAnalysisTab._setup_plot_area", MagicMock()
        )
        tab = MetadataDrivenAnalysisTab("test_preproc_reset", neo_adapter)
        qtbot.addWidget(tab)

        # Simulate active preprocessing
        tab._active_preprocessing_settings = {"baseline": {"type": "baseline", "method": "mean"}}
        tab._preprocessed_data = {"some": "data"}
        tab.pipeline.add_step({"type": "baseline", "method": "mean"})
        assert len(tab.pipeline._steps) > 0

        tab._handle_preprocessing_reset()

        assert tab._active_preprocessing_settings is None
        assert tab._preprocessed_data is None
        assert len(tab.pipeline._steps) == 0

    def test_reset_resets_widget_ui(self, qtbot, registered_dummy, monkeypatch):
        """_handle_preprocessing_reset resets the PreprocessingWidget combos."""
        neo_adapter = MagicMock()
        monkeypatch.setattr(
            "synaptipy.application.gui.analysis_tabs.base.BaseAnalysisTab._setup_plot_area", MagicMock()
        )
        tab = MetadataDrivenAnalysisTab("test_preproc_reset", neo_adapter)
        qtbot.addWidget(tab)

        # Set combos to non-default
        tab.preprocessing_widget.baseline_type_combo.setCurrentIndex(2)
        tab.preprocessing_widget.filter_type_combo.setCurrentIndex(1)

        tab._handle_preprocessing_reset()

        assert tab.preprocessing_widget.baseline_type_combo.currentIndex() == 0
        assert tab.preprocessing_widget.filter_type_combo.currentIndex() == 0

    def test_reset_signal_connected(self, qtbot, registered_dummy, monkeypatch):
        """The reset signal from PreprocessingWidget should be connected."""
        neo_adapter = MagicMock()
        monkeypatch.setattr(
            "synaptipy.application.gui.analysis_tabs.base.BaseAnalysisTab._setup_plot_area", MagicMock()
        )
        tab = MetadataDrivenAnalysisTab("test_preproc_reset", neo_adapter)
        qtbot.addWidget(tab)

        # Simulate active preprocessing state
        tab._active_preprocessing_settings = {"baseline": {"type": "baseline", "method": "mean"}}
        tab.pipeline.add_step({"type": "baseline", "method": "mean"})

        # Click the reset button — it should trigger _handle_preprocessing_reset
        tab.preprocessing_widget.reset_btn.click()

        # Verify the reset happened (signal was connected and handler ran)
        assert tab._active_preprocessing_settings is None
        assert len(tab.pipeline._steps) == 0

    def test_apply_global_preprocessing_none_resets_widget(self, qtbot, registered_dummy, monkeypatch):
        """apply_global_preprocessing(None) should reset widget UI too."""
        neo_adapter = MagicMock()
        monkeypatch.setattr(
            "synaptipy.application.gui.analysis_tabs.base.BaseAnalysisTab._setup_plot_area", MagicMock()
        )
        tab = MetadataDrivenAnalysisTab("test_preproc_reset", neo_adapter)
        qtbot.addWidget(tab)

        # Set widget combos to non-default
        tab.preprocessing_widget.baseline_type_combo.setCurrentIndex(3)
        tab.preprocessing_widget.filter_type_combo.setCurrentIndex(2)

        tab.apply_global_preprocessing(None)

        assert tab._active_preprocessing_settings is None
        assert tab.preprocessing_widget.baseline_type_combo.currentIndex() == 0
        assert tab.preprocessing_widget.filter_type_combo.currentIndex() == 0


class TestPreprocessingWidgetTopologyAndComb:
    """Tests for Bessel/Gaussian topologies, Harmonic Comb GUI parity, and batch/core fixes."""

    def test_lowpass_bessel_and_gaussian_topologies_emit_and_reset(self, qtbot):
        """Selecting Bessel or Gaussian updates Order state, emits filter_type, and resets cleanly."""
        widget = PreprocessingWidget()
        qtbot.addWidget(widget)

        widget.filter_type_combo.setCurrentText("Lowpass")
        topo_combo = widget.page_lowpass.topology_combo
        order_edit = widget.page_lowpass.inputs["order"]
        assert topo_combo is not None
        assert order_edit.isEnabled()

        topo_combo.setCurrentText("Gaussian")
        assert not order_edit.isEnabled()

        captured = []
        widget.preprocessing_requested.connect(captured.append)
        widget.apply_filter_btn.click()
        assert len(captured) == 1
        assert captured[0]["method"] == "lowpass"
        assert captured[0]["filter_type"] == "gaussian"

        topo_combo.setCurrentText("Bessel")
        assert order_edit.isEnabled()
        widget.apply_filter_btn.click()
        assert captured[-1]["filter_type"] == "bessel"
        assert isinstance(captured[-1]["order"], int)

        widget.reset_ui()
        assert topo_combo.currentText() == "Butterworth"
        assert widget.filter_type_combo.currentIndex() == 0

    def test_harmonic_comb_filter_emits_comb_method(self, qtbot):
        """Selecting 'Harmonic Comb' emits method='comb' compatible with SignalProcessingPipeline & Batch."""
        widget = PreprocessingWidget()
        qtbot.addWidget(widget)

        widget.filter_type_combo.setCurrentText("Harmonic Comb")
        captured = []
        widget.preprocessing_requested.connect(captured.append)
        widget.apply_filter_btn.click()

        assert len(captured) == 1
        assert captured[0] == {"type": "filter", "method": "comb", "freq": 50.0, "q_factor": 30.0}

    def test_gaussian_bandpass_and_comb_pipeline_parity(self):
        """bandpass_filter(filter_type='gaussian') and comb pipeline execute without error."""
        import numpy as np

        from synaptipy.core.analysis.batch_engine import BatchAnalysisEngine
        from synaptipy.core.processing_pipeline import SignalProcessingPipeline
        from synaptipy.core.signal_processor import bandpass_filter

        fs = 10_000.0
        t = np.arange(0.0, 1.0, 1.0 / fs)
        # 20 Hz in-band signal + 50/150 Hz mains harmonics + 2000 Hz HF noise
        sig = (
            np.sin(2 * np.pi * 20.0 * t)
            + 0.5 * np.sin(2 * np.pi * 50.0 * t)
            + 0.5 * np.sin(2 * np.pi * 150.0 * t)
            + 0.5 * np.sin(2 * np.pi * 2000.0 * t)
        )
        bp = bandpass_filter(sig, lowcut=5.0, highcut=200.0, fs=fs, filter_type="gaussian")
        assert bp.shape == sig.shape
        assert np.std(bp) < np.std(sig)

        pipe = SignalProcessingPipeline()
        pipe.add_step({"type": "filter", "method": "comb", "freq": 50.0, "q_factor": 30.0})
        cleaned = pipe.process(sig, fs=fs, time_vector=t)
        assert np.std(cleaned) < np.std(sig)

        # Worker capping and auto mode
        eng_explicit = BatchAnalysisEngine(max_workers=8)
        assert eng_explicit._effective_worker_count(["a.abf", "b.abf"]) == 2
        eng_auto = BatchAnalysisEngine(max_workers="auto")
        assert eng_auto._effective_worker_count(["single.abf"]) == 1

    def test_blind_extended_data_scrubber(self):
        """scrub_text removes author, ORCID, affiliation, and GitHub handle leaks."""
        from scripts.build_blind_extended_data import FORBIDDEN_TOKENS, scrub_text

        sample = (
            'authors = [{name = "Anzal K. Shahul", email = "anzal.ks@gmail.com"}]\n'
            'orcid: "https://orcid.org/0009-0006-9932-7944"\n'
            'Homepage = "https://github.com/anzalks/synaptipy"\n'
            'Docs = "https://synaptipy.readthedocs.io/en/latest/"\n'
            "University of Strasbourg, France\n"
        )
        scrubbed = scrub_text(sample).lower()
        for tok in FORBIDDEN_TOKENS:
            assert tok not in scrubbed
        assert "readthedocs.io" not in scrubbed
