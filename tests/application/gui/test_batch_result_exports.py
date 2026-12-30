"""File-level checks for batch-result exports."""

import json
import zipfile
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest
from PySide6 import QtWidgets

from synaptipy.application.gui.batch_dialog import BatchAnalysisDialog


@pytest.fixture
def batch_dialog_stub():
    """Supply only the dialog state consumed by the export routines."""
    return SimpleNamespace(
        result_df=pd.DataFrame(
            {
                "file_name": ["recording.abf"],
                "amplitude": [42.0],
                "trace": [np.array([1.0, 2.0])],
                "_raw_trace": [np.array([1.0, 2.0])],
                "plot_payload": [{"kind": "internal"}],
            }
        ),
        files=["recording.abf"],
        pipeline_steps=[{"analysis": "Amplitude"}],
    )


@pytest.mark.parametrize("suffix", [".csv", ".xlsx", ".json"])
def test_batch_results_export_to_selected_format(batch_dialog_stub, tmp_path, suffix):
    """Batch exports create pure RFC 4180 CSV (+ provenance), multi-sheet Excel, and clean JSON outputs."""
    output_path = tmp_path / f"batch_results{suffix}"
    with (
        patch.object(QtWidgets.QFileDialog, "getSaveFileName", return_value=(str(output_path), "")),
        patch.object(QtWidgets.QMessageBox, "information"),
        patch.object(QtWidgets.QMessageBox, "critical") as critical,
    ):
        BatchAnalysisDialog._on_export(batch_dialog_stub)

    critical.assert_not_called()
    assert output_path.is_file()
    if suffix == ".csv":
        raw_text = output_path.read_text(encoding="utf-8")
        assert not raw_text.lstrip().startswith("#")
        parsed = pd.read_csv(output_path)
        assert "file_name" in parsed.columns
        assert "amplitude" in parsed.columns
        assert "_raw_trace" not in parsed.columns
        assert "plot_payload" not in parsed.columns
        prov_path = tmp_path / "batch_results_provenance.json"
        assert prov_path.is_file()
        prov = json.loads(prov_path.read_text(encoding="utf-8"))
        assert prov["analysis_config"]["files_processed"] == 1
    elif suffix == ".xlsx":
        with zipfile.ZipFile(output_path) as archive:
            workbook_xml = archive.read("xl/workbook.xml").decode("utf-8")
            worksheet = archive.read("xl/worksheets/sheet1.xml").decode("utf-8")
        assert 'name="Summary"' in workbook_xml
        assert 'name="Provenance"' in workbook_xml
        assert "file_name" in worksheet
        assert "amplitude" in worksheet
        assert "_raw_trace" not in worksheet
        assert "plot_payload" not in worksheet
    else:
        payload = json.loads(output_path.read_text(encoding="utf-8"))
        assert payload[0]["trace"] == [1.0, 2.0]
        assert "_raw_trace" not in payload[0]
        assert "plot_payload" not in payload[0]


def test_batch_csv_export_writes_reproducibility_provenance_sidecar(tmp_path):
    """Batch CSV export keeps CSV pure RFC 4180 while writing reproducibility metadata to _provenance.json."""
    output_path = tmp_path / "batch_results.csv"
    dialog_stub = SimpleNamespace(
        result_df=pd.DataFrame({"selected_trial_indices": ["0,2"], "amplitude": [42.0]}),
        files=["one.abf", "two.abf"],
        pipeline_steps=[{"analysis": "Amplitude"}],
    )
    with (
        patch.object(QtWidgets.QFileDialog, "getSaveFileName", return_value=(str(output_path), "Wide CSV (*.csv)")),
        patch.object(QtWidgets.QMessageBox, "information"),
        patch.object(QtWidgets.QMessageBox, "critical") as critical,
    ):
        BatchAnalysisDialog._on_export(dialog_stub)

    critical.assert_not_called()
    content = output_path.read_text(encoding="utf-8")
    assert not content.startswith("#")
    parsed = pd.read_csv(output_path, dtype=str)
    assert parsed["selected_trial_indices"].iloc[0] == "0,2"
    assert float(parsed["amplitude"].iloc[0]) == pytest.approx(42.0)
    prov = json.loads((tmp_path / "batch_results_provenance.json").read_text(encoding="utf-8"))
    assert prov["analysis_config"]["files_processed"] == 2
    assert prov["analysis_config"]["pipeline"] == [{"analysis": "Amplitude"}]
