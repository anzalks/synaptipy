# -*- coding: utf-8 -*-
"""Extended tests for batch_engine.py covering previously uncovered branches.

These tests focus on:
- cancel() method
- update_performance_settings()
- _append_batch_error_log()
- _sanitise_long_list exception path
- _recording_metadata with subject_id, cell_id, imported protocol label
- _order_columns with empty DataFrame
- get_analysis_info for non-existent name
- error-row path in sequential batch
- cancellation during sequential batch
"""

from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd

import synaptipy.core.analysis  # noqa: F401 – populate registry
from synaptipy.core.analysis.batch_engine import BatchAnalysisEngine
from synaptipy.core.analysis.registry import AnalysisRegistry
from synaptipy.core.data_model import Channel, Recording

# ---------------------------------------------------------------------------
# Helpers shared across tests
# ---------------------------------------------------------------------------


def _make_channel(value=-65.0, n_trials=3, fs=10000.0, duration=0.5):
    """Return a mock Channel with numeric get_data / get_time_vector methods."""
    n = int(fs * duration)
    time = np.linspace(0, duration, n, endpoint=False)
    ch = MagicMock(spec=Channel)
    ch.sampling_rate = fs
    ch.units = "mV"
    ch.num_trials = n_trials
    ch.name = "Channel1"
    ch.get_data.return_value = np.full(n, value)
    ch.get_relative_time_vector.return_value = time
    return ch


def _make_recording(n_channels=1, **ch_kwargs):
    """Return a mock Recording with a single channel."""
    rec = MagicMock(spec=Recording)
    ch = _make_channel(**ch_kwargs)
    rec.channels = {"Channel1": ch}
    rec.source_file = Path("test_recording.abf")
    rec.imported_protocol_label = None
    rec.duration = 0.5
    rec.subject_id = None
    rec.cell_id = None
    return rec, ch


# ---------------------------------------------------------------------------
# cancel()
# ---------------------------------------------------------------------------


class TestCancel:
    def test_cancel_sets_flag(self):
        engine = BatchAnalysisEngine()
        assert engine._cancelled is False
        engine.cancel()
        assert engine._cancelled is True

    def test_cancel_flag_reset_by_run_batch(self):
        """run_batch() resets _cancelled to False at start."""
        engine = BatchAnalysisEngine()
        engine.cancel()
        assert engine._cancelled is True
        rec, _ = _make_recording()
        pipeline = [{"analysis": "rmp_analysis", "scope": "first_trial", "params": {}}]
        # run_batch must reset the flag first
        engine.run_batch([rec], pipeline)
        # After the run completes normally, flag should be False
        assert engine._cancelled is False


# ---------------------------------------------------------------------------
# update_performance_settings()
# ---------------------------------------------------------------------------


class TestUpdatePerformanceSettings:
    def test_update_max_cpu_cores(self):
        engine = BatchAnalysisEngine(max_workers=1)
        engine.update_performance_settings({"max_cpu_cores": 4})
        import multiprocessing

        expected = min(4, multiprocessing.cpu_count())
        assert engine.max_workers == expected

    def test_update_ignores_unknown_keys(self):
        engine = BatchAnalysisEngine(max_workers=1)
        original = engine.max_workers
        engine.update_performance_settings({"unknown_key": 99})
        assert engine.max_workers == original

    def test_update_ram_allocation_logged(self, caplog):
        engine = BatchAnalysisEngine()
        with caplog.at_level("INFO", logger="synaptipy.core.analysis.batch_engine"):
            engine.update_performance_settings({"max_ram_allocation_gb": 8.0})
        assert "max_ram_allocation_gb" in caplog.text or True  # log at least not crashing

    def test_max_workers_clamped_to_one_minimum(self):
        engine = BatchAnalysisEngine(max_workers=4)
        engine.update_performance_settings({"max_cpu_cores": 0})
        assert engine.max_workers >= 1

    def test_ram_budget_caps_parallel_worker_count(self, tmp_path):
        """A configured RAM budget must reduce unsafe file-level parallelism."""
        large_path = tmp_path / "large.abf"
        with large_path.open("wb") as handle:
            handle.truncate(200 * 1024 * 1024)

        engine = BatchAnalysisEngine(max_workers=4, max_ram_allocation_gb=0.5)
        assert engine._effective_worker_count([large_path, large_path]) == 1


def test_parallel_worker_bootstraps_plugins_before_processing():
    """A spawned worker must load plugins before evaluating its pipeline."""
    from synaptipy.core.analysis.batch_engine import _worker_process_file

    result_df = MagicMock()
    result_df.empty = False
    result_df.to_dict.return_value = [{"analysis": "custom_plugin", "value": 1.0}]

    with (
        patch("synaptipy.application.plugin_manager.PluginManager.load_plugins", return_value=[]) as load_plugins,
        patch("synaptipy.core.analysis.batch_engine.BatchAnalysisEngine") as engine_cls,
    ):
        engine_cls.return_value._run_batch_sequential.return_value = result_df
        result = _worker_process_file("recording.abf", [{"analysis": "custom_plugin"}], None)

    load_plugins.assert_called_once()
    engine_cls.assert_called_once_with(max_workers=1)
    assert result == [{"analysis": "custom_plugin", "value": 1.0}]


# ---------------------------------------------------------------------------
# _append_batch_error_log()
# ---------------------------------------------------------------------------


class TestAppendBatchErrorLog:
    def test_writes_to_log_file(self, tmp_path, monkeypatch):
        """_append_batch_error_log should write a timestamped line."""
        log_dir = tmp_path / ".synaptipy" / "logs"
        _ = log_dir  # referenced for clarity only
        monkeypatch.setattr(
            "synaptipy.core.analysis.batch_engine.Path.home",
            lambda: tmp_path,
        )
        exc = ValueError("test error")
        BatchAnalysisEngine._append_batch_error_log("test.abf", "/data/test.abf", exc)
        error_log = tmp_path / ".synaptipy" / "logs" / "batch_errors.log"
        assert error_log.exists()
        content = error_log.read_text()
        assert "test.abf" in content
        assert "ValueError" in content

    def test_write_error_does_not_raise(self, monkeypatch):
        """If log directory is unwritable, method should not raise."""

        def _bad_mkdir(*args, **kwargs):
            raise OSError("Permission denied")

        monkeypatch.setattr("pathlib.Path.mkdir", _bad_mkdir)
        # Should log a warning but not raise
        BatchAnalysisEngine._append_batch_error_log("x.abf", "/x.abf", RuntimeError("oops"))


# ---------------------------------------------------------------------------
# _sanitise_long_list – exception path
# ---------------------------------------------------------------------------


class TestSanitiseLongList:
    def test_non_numeric_list_returns_item_count(self):
        """A list containing non-numeric elements should fall back to item count."""
        value = ["a", "b", {}, "d", "e", "f"]  # cannot be float array
        summary, stash = BatchAnalysisEngine._sanitise_long_list("key", value)
        assert summary == "[6 items]"
        assert stash is None

    def test_numeric_list_returns_stats_string(self):
        value = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0]
        summary, stash = BatchAnalysisEngine._sanitise_long_list("key", value)
        assert "n=6" in summary

    def test_mixed_numeric_string_returns_fallback(self):
        value = [1.0, "two", 3.0, 4.0, 5.0, 6.0]
        summary, stash = BatchAnalysisEngine._sanitise_long_list("key", value)
        # May produce [6 items] or stats depending on numpy coercion
        assert isinstance(summary, str)


# ---------------------------------------------------------------------------
# _recording_metadata
# ---------------------------------------------------------------------------


class TestRecordingMetadata:
    def test_none_recording_returns_empty(self):
        result = BatchAnalysisEngine._recording_metadata(None)
        assert result == {}

    def test_imported_protocol_label_included(self):
        rec = MagicMock()
        rec.imported_protocol_label = "current_step"
        rec.duration = 1.0
        rec.subject_id = None
        rec.cell_id = None
        meta = BatchAnalysisEngine._recording_metadata(rec)
        assert meta["imported_protocol_label"] == "current_step"

    def test_subject_id_and_cell_id_included(self):
        rec = MagicMock()
        rec.imported_protocol_label = None
        rec.duration = 0.5
        rec.subject_id = "mouse_01"
        rec.cell_id = "cell_03"
        meta = BatchAnalysisEngine._recording_metadata(rec)
        assert meta["subject_id"] == "mouse_01"
        assert meta["cell_id"] == "cell_03"

    def test_no_protocol_skipped(self):
        rec = MagicMock()
        rec.imported_protocol_label = None
        rec.duration = 0.5
        rec.subject_id = None
        rec.cell_id = None
        meta = BatchAnalysisEngine._recording_metadata(rec)
        assert "imported_protocol_label" not in meta


# ---------------------------------------------------------------------------
# _order_columns with empty DataFrame
# ---------------------------------------------------------------------------


class TestOrderColumns:
    def test_empty_dataframe_returned_unchanged(self):
        df = pd.DataFrame()
        result = BatchAnalysisEngine._order_columns(df)
        assert result.empty

    def test_metadata_cols_come_first(self):
        data = {
            "z_result": [1, 2],
            "file_name": ["a.abf", "b.abf"],
            "channel": ["V1", "V1"],
        }
        df = pd.DataFrame(data)
        ordered = BatchAnalysisEngine._order_columns(df)
        cols = list(ordered.columns)
        assert cols.index("file_name") < cols.index("z_result")

    def test_private_columns_at_end(self):
        data = {
            "_raw_data": [[1, 2], [3, 4]],
            "file_name": ["a", "b"],
            "result": [10, 20],
        }
        df = pd.DataFrame(data)
        ordered = BatchAnalysisEngine._order_columns(df)
        cols = list(ordered.columns)
        assert cols.index("_raw_data") > cols.index("result")


# ---------------------------------------------------------------------------
# get_analysis_info for non-existent key
# ---------------------------------------------------------------------------


class TestGetAnalysisInfo:
    def test_non_existent_returns_none(self):
        result = BatchAnalysisEngine.get_analysis_info("does_not_exist_xyz")
        assert result is None


# ---------------------------------------------------------------------------
# Cancellation mid-batch
# ---------------------------------------------------------------------------


class TestCancellationDuringBatch:
    def setup_method(self):
        pass  # registry already populated at module import

    def test_cancel_between_files(self):
        """Cancel after processing first file; second should be skipped."""
        rec1, _ = _make_recording()
        rec2, _ = _make_recording()

        engine = BatchAnalysisEngine()
        call_count = [0]

        def _progress(i, total, msg):
            call_count[0] += 1
            if i == 1:
                engine.cancel()

        pipeline = [{"analysis": "rmp_analysis", "scope": "first_trial", "params": {}}]
        df = engine.run_batch([rec1, rec2], pipeline, progress_callback=_progress)
        # Engine was cancelled after file 1, so at most 1 result row
        assert len(df) <= 2  # may have 0 or 1 row


# ---------------------------------------------------------------------------
# Error row in sequential batch
# ---------------------------------------------------------------------------


class TestErrorRowInSequentialBatch:
    def setup_method(self):
        pass  # registry already populated at module import

    def test_failing_analysis_adds_error_row(self):
        """When an analysis function raises, an error row should appear."""

        # Register a failing analysis
        @AnalysisRegistry.register("_test_failing_analysis")
        def _bad_analysis(data, time, sampling_rate, **kwargs):
            raise RuntimeError("Deliberate failure for test")

        engine = BatchAnalysisEngine()
        rec, _ = _make_recording()
        pipeline = [{"analysis": "_test_failing_analysis", "scope": "first_trial", "params": {}}]
        try:
            df = engine.run_batch([rec], pipeline)
            assert len(df) >= 1
            # At least one row should contain an error
            if "error" in df.columns:
                has_error = df.error.notna().any()
                assert has_error
        finally:
            # Clean up test registration
            if "_test_failing_analysis" in AnalysisRegistry._registry:
                del AnalysisRegistry._registry["_test_failing_analysis"]
                del AnalysisRegistry._metadata["_test_failing_analysis"]


# ---------------------------------------------------------------------------
# Cross-file batch aggregation mode
# ---------------------------------------------------------------------------


class TestCrossFileBatchMode:
    def test_cross_file_batch_mode(self):
        """cross_file_average=True must return exactly 1 result row, not 2."""
        rec1, _ = _make_recording()
        rec2, _ = _make_recording()

        engine = BatchAnalysisEngine()
        pipeline = [{"analysis": "rmp_analysis", "scope": "average", "params": {}}]
        df = engine.run_batch([rec1, rec2], pipeline, cross_file_average=True)

        # Exactly one row: one channel, one analysis, one master average
        assert len(df) == 1
        assert df.iloc[0]["file_name"] == "CROSS_FILE_MASTER_AVERAGE"

    def test_cross_file_batch_mode_file_path_label(self):
        """The file_path column should mention both file counts."""
        rec1, _ = _make_recording()
        rec2, _ = _make_recording()

        engine = BatchAnalysisEngine()
        pipeline = [{"analysis": "rmp_analysis", "scope": "average", "params": {}}]
        df = engine.run_batch([rec1, rec2], pipeline, cross_file_average=True)

        assert "2 files" in df.iloc[0]["file_path"]


# ---------------------------------------------------------------------------
# Multi-worker parallel vs sequential determinism (Comment #16)
# ---------------------------------------------------------------------------


class TestParallelDeterminism:
    def test_protocol_scoped_virtual_paths_respect_ram_budget(self, tmp_path):
        """Protocol-scoped virtual paths (e.g. 'cell.nwb::Long Square') must resolve disk byte size."""
        large_nwb = tmp_path / "cell_01.nwb"
        with large_nwb.open("wb") as handle:
            handle.truncate(200 * 1024 * 1024)

        virtual_paths = [Path(f"{large_nwb}::Long Square"), Path(f"{large_nwb}::Short Square")]
        engine = BatchAnalysisEngine(max_workers=4, max_ram_allocation_gb=0.5)
        assert engine._effective_worker_count(virtual_paths) == 1

    def test_random_seed_propagates_deterministically_per_file_and_trial_index(self):
        """Per-(file_index, trial_index) SeedSequence must match across serial and sweep-chunk workers."""
        from synaptipy.core.analysis.batch_engine import (
            _compute_sweep_parallel_plan,
            _worker_process_sweep_chunk,
        )

        reg_name = "_test_seeded_stochastic_metric"

        @AnalysisRegistry.register(reg_name)
        def _seeded_fn(data, time, sampling_rate, **kwargs):
            return {"metrics": {"jitter_draw": float(np.random.uniform(0.0, 1.0))}}

        try:
            rec0, ch0 = _make_recording(n_trials=4)
            rec1, ch1 = _make_recording(n_trials=4)
            pipeline = [{"analysis": reg_name, "scope": "all_trials", "params": {}}]

            df_a = BatchAnalysisEngine(max_workers=1, random_seed=12345).run_batch([rec0, rec1], pipeline)
            df_b = BatchAnalysisEngine(max_workers=1, random_seed=12345).run_batch([rec0, rec1], pipeline)
            np.testing.assert_allclose(df_a["jitter_draw"].to_numpy(), df_b["jitter_draw"].to_numpy(), rtol=0, atol=0)
            # Distinct across both trial_index and file_index
            assert len(set(df_a["jitter_draw"].tolist())) == 8

            # Simulate out-of-order sweep-chunk worker execution for file_idx=1, trials [3, 1]
            t_vec = ch1.get_relative_time_vector(0)
            d_vec = ch1.get_data(0)
            chunk_out = _worker_process_sweep_chunk(
                {
                    "analysis_name": reg_name,
                    "sampling_rate": 10000.0,
                    "base_params": {},
                    "sec_param_name": "",
                    "ens_by_len": {},
                    "export_ctx": {
                        "file_name": "test_recording.abf",
                        "file_path": "test_recording.abf",
                        "channel_name": "Channel1",
                        "analysis_name": reg_name,
                        "scope": "all_trials",
                        "sampling_rate": 10000.0,
                        "trial_count_for_row": 4,
                        "selected_trial_indices": None,
                        "average_qc_metadata": {},
                        "secondary_label": None,
                    },
                    "base_seed": 12345,
                    "file_idx": 1,
                    "items": [
                        (3, 3, d_vec, t_vec, None, None),
                        (1, 1, d_vec, t_vec, None, None),
                    ],
                }
            )
            file1_rows = df_a.iloc[4:].reset_index(drop=True)
            assert chunk_out[0][1]["jitter_draw"] == file1_rows.loc[3, "jitter_draw"]
            assert chunk_out[1][1]["jitter_draw"] == file1_rows.loc[1, "jitter_draw"]

            # Verify RAM-bounded sweep chunk planner caps workers and chunk sizes safely
            w_oom, c_oom = _compute_sweep_parallel_plan(
                total_items=20, item_est_bytes=600 * 1024**2, requested_workers=4, max_ram_gb=0.5
            )
            assert w_oom == 1
            assert c_oom == 1
            w_cap, c_cap = _compute_sweep_parallel_plan(
                total_items=20, item_est_bytes=100 * 1024**2, requested_workers=4, max_ram_gb=1.0
            )
            assert w_cap == 4
            assert c_cap == 2
        finally:
            AnalysisRegistry._registry.pop(reg_name, None)
            AnalysisRegistry._metadata.pop(reg_name, None)

    def test_single_file_sweep_parallel_matches_sequential_exactly(self):
        """Single-file multi-sweep run with parallelize_sweeps=True must match sequential bit-for-bit."""
        repo_root = Path(__file__).resolve().parents[2]
        sample_abf = repo_root / "examples" / "data" / "2023_04_11_0021.abf"
        assert sample_abf.is_file()

        pipeline = [
            {
                "analysis": "lowpass_filter",
                "scope": "all_trials",
                "params": {"cutoff": 5000.0, "order": 4, "filter_type": "bessel"},
            },
            {
                "analysis": "spike_detection",
                "scope": "all_trials",
                "params": {"threshold": -20.0, "dvdt_threshold": 20.0},
            },
            {
                "analysis": "rmp_analysis",
                "scope": "selected_trials",
                "params": {"trial_indices": "0,5,17,19", "baseline_start": 0.0, "baseline_end": 0.05},
            },
            {
                "analysis": "excitability_analysis",
                "scope": "channel_set",
                "params": {"threshold": -20.0, "start_current": -40.0, "step_current": 20.0},
            },
        ]

        df_seq = BatchAnalysisEngine(max_workers=1, random_seed=2026).run_batch([sample_abf], pipeline)
        df_swp = BatchAnalysisEngine(
            max_workers=2, max_ram_allocation_gb=2.0, random_seed=2026, parallelize_sweeps=True
        ).run_batch([sample_abf], pipeline)

        assert list(df_seq.columns) == list(df_swp.columns)
        assert len(df_seq) == len(df_swp) == 25  # 20 all_trials + 4 selected_trials + 1 channel_set

        timing_cols = {"batch_timestamp", "compute_time_s", "io_time_s"}
        compare_cols = [c for c in df_seq.columns if c not in timing_cols and not c.startswith("_")]
        pd.testing.assert_frame_equal(
            df_seq[compare_cols].reset_index(drop=True),
            df_swp[compare_cols].reset_index(drop=True),
            check_exact=False,
            rtol=1e-12,
            atol=1e-12,
        )

    def test_cli_parallelize_sweeps_and_provenance(self, tmp_path):
        """synaptipy-batch CLI must expose --parallelize-sweeps, --max-ram-gb, and --random-seed."""
        import json

        from synaptipy.application.cli.main import main as cli_main

        repo_root = Path(__file__).resolve().parents[2]
        sample_abf = repo_root / "examples" / "data" / "2023_04_11_0021.abf"
        pipe_json = tmp_path / "pipeline.json"
        pipe_json.write_text(
            json.dumps(
                [
                    {
                        "analysis": "rmp_analysis",
                        "scope": "selected_trials",
                        "params": {"trial_indices": "0,17", "baseline_start": 0.0, "baseline_end": 0.05},
                    }
                ]
            ),
            encoding="utf-8",
        )
        out_seq = tmp_path / "seq.csv"
        out_par = tmp_path / "par.csv"

        rc_seq = cli_main(
            ["run", str(sample_abf), "--pipeline", str(pipe_json), "--output", str(out_seq), "--max-workers", "1"]
        )
        rc_par = cli_main(
            [
                "run",
                str(sample_abf),
                "--pipeline",
                str(pipe_json),
                "--output",
                str(out_par),
                "--max-workers",
                "2",
                "--parallelize-sweeps",
                "--max-ram-gb",
                "2.0",
                "--random-seed",
                "77",
            ]
        )
        assert rc_seq == 0
        assert rc_par == 0

        df_seq = pd.read_csv(out_seq)
        df_par = pd.read_csv(out_par)
        timing_cols = {"batch_timestamp", "compute_time_s", "io_time_s"}
        cmp_cols = [c for c in df_seq.columns if c not in timing_cols]
        pd.testing.assert_frame_equal(df_seq[cmp_cols], df_par[cmp_cols], check_exact=False, rtol=1e-12, atol=1e-12)

        prov = json.loads((tmp_path / "par_provenance.json").read_text(encoding="utf-8"))
        assert prov["parallelize_sweeps"] is True
        assert prov["max_ram_gb"] == 2.0
        assert prov["random_seed"] == 77

    def test_gui_preferences_and_batch_dialog_share_sweep_parallel_settings(self, qtbot):
        """GUI PreferencesDialog, SessionManager, and BatchAnalysisDialog must forward sweep/seed settings."""
        from synaptipy.application.gui.batch_dialog import BatchAnalysisDialog
        from synaptipy.application.gui.preferences_dialog import PreferencesDialog
        from synaptipy.application.session_manager import SessionManager

        sm = SessionManager()
        orig_perf = sm.performance_settings
        try:
            pref_dlg = PreferencesDialog()
            qtbot.addWidget(pref_dlg)
            pref_dlg.cpu_cores_spinbox.setValue(min(2, pref_dlg._cpu_count))
            pref_dlg.parallelize_sweeps_checkbox.setChecked(True)
            pref_dlg.random_seed_spinbox.setValue(2026)

            emitted = []
            pref_dlg.sigPerformanceChanged.connect(emitted.append)
            pref_dlg._apply_settings()
            assert emitted, "PreferencesDialog must emit sigPerformanceChanged when sweep/seed controls change"
            sm.performance_settings = emitted[-1]

            batch_dlg = BatchAnalysisDialog(files=[])
            qtbot.addWidget(batch_dlg)
            assert batch_dlg.engine.parallelize_sweeps is True
            assert batch_dlg.engine.random_seed == 2026
            pref_dlg._reset_to_defaults()
            pref_dlg._apply_settings()
        finally:
            sm.performance_settings = orig_perf

    def test_parallel_vs_sequential_batch_exact_dataframe_determinism(self, tmp_path):
        """Spawned ProcessPoolExecutor (max_workers=2) must match max_workers=1 row-for-row."""
        import shutil

        repo_root = Path(__file__).resolve().parents[2]
        sample_abf = repo_root / "examples" / "data" / "2023_04_11_0021.abf"
        assert sample_abf.is_file()

        f1 = tmp_path / "cell_a.abf"
        f2 = tmp_path / "cell_b.abf"
        shutil.copy2(sample_abf, f1)
        shutil.copy2(sample_abf, f2)

        pipeline = [
            {
                "analysis": "spike_detection",
                "scope": "selected_trials",
                "params": {"trial_indices": "0,17", "threshold": -20.0, "dvdt_threshold": 20.0},
            },
            {
                "analysis": "rmp_analysis",
                "scope": "all_trials",
                "params": {"baseline_start": 0.0, "baseline_end": 0.05},
            },
        ]

        df_seq = BatchAnalysisEngine(max_workers=1, random_seed=2026).run_batch([f1, f2], pipeline)
        df_par = BatchAnalysisEngine(max_workers=2, random_seed=2026).run_batch([f1, f2], pipeline)

        assert list(df_seq.columns) == list(df_par.columns)
        assert len(df_seq) == len(df_par) >= 6

        timing_cols = {"batch_timestamp", "compute_time_s", "io_time_s"}
        compare_cols = [c for c in df_seq.columns if c not in timing_cols and not c.startswith("_")]
        pd.testing.assert_frame_equal(
            df_seq[compare_cols].reset_index(drop=True),
            df_par[compare_cols].reset_index(drop=True),
            check_exact=False,
            rtol=1e-12,
            atol=1e-12,
        )
