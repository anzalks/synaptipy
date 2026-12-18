# -*- coding: utf-8 -*-
"""
Comprehensive unit and integration tests for Synaptipy's unified Qt-free headless core.

This file is part of Synaptipy, licensed under the GNU Affero General Public License v3.0.
See the LICENSE file in the root of the repository for full license details.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import List, Optional
from unittest.mock import MagicMock

import numpy as np
import pytest

import synaptipy.application.headless.settings as settings_mod
from synaptipy.application.headless import (
    DEFAULT_LARGE_FILE_THRESHOLD_BYTES,
    HEADLESS_SETTINGS_FILE,
    HeadlessWorkspace,
    build_pipeline,
    downsample_trace_minmax,
    execute_recording_analysis,
    extract_per_event_rows,
    get_analysis_schema_dict,
    get_system_memory_gb,
    list_executable_analyses,
    load_recording_cached,
    normalize_preprocessing_slots,
    physical_path,
    read_headless_settings,
    recommended_low_end_limits,
    remap_window_sliced_metrics,
    render_trace_figure,
    resolve_plot_overlays,
    sanitize_public_metrics,
    should_lazy_load,
    steps_from_settings,
    validate_path_within_roots,
    write_headless_settings,
)
from synaptipy.core.analysis.registry import AnalysisRegistry
from synaptipy.core.data_model import Channel, Recording
from synaptipy.core.protocols import ProtocolAssignment
from synaptipy.shared.data_cache import DataCache
from synaptipy.shared.error_handling import (
    AnalysisError,
    AnalysisNotConfigured,
    ExportError,
    FileReadError,
    PlottingError,
    SynaptipyError,
    SynaptipyFileNotFoundError,
    UnitError,
)


def _make_spiking_recording(
    source_path: Path = Path("/tmp/synthetic_cc.abf"),
    num_trials: int = 3,
    fs: float = 10000.0,
    duration_s: float = 0.2,
    units: str = "mV",
    include_ttl: bool = False,
) -> Recording:
    """Create a deterministic current-clamp Recording with clear action potential spikes."""
    n_samples = int(fs * duration_s)
    t_vec = np.linspace(0.0, duration_s, n_samples, endpoint=False)
    trials: List[np.ndarray] = []
    cmd_trials: List[np.ndarray] = []

    for tr_idx in range(num_trials):
        trace = np.full(n_samples, -65.0, dtype=float)
        step_mask = (t_vec >= 0.05) & (t_vec < 0.15)
        step_amp_pa = -40.0 + 40.0 * tr_idx
        trace[step_mask] = -65.0 + 0.25 * step_amp_pa
        if tr_idx >= 1:
            for sp_t in (0.07, 0.10, 0.13):
                center = int(sp_t * fs)
                half = 8
                win = np.arange(-half, half + 1)
                spike_wave = 85.0 * np.exp(-0.5 * (win / 2.0) ** 2)
                trace[center - half : center + half + 1] = -55.0 + spike_wave
        trials.append(trace)
        cmd = np.zeros(n_samples, dtype=float)
        cmd[step_mask] = step_amp_pa
        cmd_trials.append(cmd)

    rec = Recording(source_file=source_path)
    rec.sampling_rate = fs
    rec.duration = duration_s
    ch = Channel(id="0", name="Vm", units=units, sampling_rate=fs, data_trials=trials)
    ch.current_data_trials = cmd_trials
    ch.current_units = "pA"
    ch.t_starts = [float(i) * duration_s for i in range(num_trials)]
    rec.channels["0"] = ch

    if include_ttl:
        ttl_trials: List[np.ndarray] = []
        for _ in range(num_trials):
            ttl = np.zeros(n_samples, dtype=float)
            ttl[int(0.05 * fs) : int(0.052 * fs)] = 5.0
            ttl_trials.append(ttl)
        rec.channels["1"] = Channel(id="1", name="TTL", units="V", sampling_rate=fs, data_trials=ttl_trials)

    return rec


def _write_csv_recording(path: Path, fs: float = 2000.0, duration_s: float = 0.2) -> Path:
    """Write a two-column ASCII/CSV signal file readable by NeoAdapter."""
    n_pts = int(fs * duration_s)
    t_arr = np.linspace(0.0, duration_s, n_pts, endpoint=False)
    v_arr = -65.0 + 2.0 * np.sin(2.0 * np.pi * 20.0 * t_arr)
    v_arr[int(0.08 * fs)] = 35.0
    data = np.column_stack((t_arr, v_arr))
    np.savetxt(path, data, delimiter=",", header="Time (s),Vm (mV)", comments="", fmt="%.6f")
    return path


# ---------------------------------------------------------------------------
# 1. Subprocess Qt-Free & Pyplot-Free Gate + Error Hierarchy
# ---------------------------------------------------------------------------


class TestQtFreeAndErrorHierarchy:
    def test_error_classes_inherit_synaptipy_error(self):
        err = AnalysisNotConfigured("missing stimulus channel")
        assert isinstance(err, SynaptipyError)
        assert "unconfigured" in (AnalysisNotConfigured.__doc__ or "").lower()

        fnf = SynaptipyFileNotFoundError("gone.abf")
        assert isinstance(fnf, SynaptipyError)
        assert isinstance(fnf, FileNotFoundError)
        assert isinstance(fnf, IOError)

    def test_subprocess_import_and_plot_stay_qt_and_pyplot_free(self, tmp_path):
        import synaptipy.application.headless as hl_pkg

        assert "HeadlessWorkspace" in dir(hl_pkg)
        with pytest.raises(AttributeError):
            _ = hl_pkg.nonexistent_headless_symbol_xyz

        settings_file = tmp_path / "headless_settings.json"
        settings_file.write_text(json.dumps({"enable_plugins": False}), encoding="utf-8")
        code = (
            "import os, sys, time, numpy as np\n"
            f"os.environ['SYNAPTIPY_HEADLESS_SETTINGS'] = {str(settings_file)!r}\n"
            "t0 = time.perf_counter()\n"
            "import synaptipy.application.headless as hl\n"
            "ws = hl.HeadlessWorkspace()\n"
            "st = ws.get_system_status()\n"
            "fmts = ws.list_supported_formats()\n"
            "assert st['plugins_bootstrapped'] is False\n"
            "assert 'abf' in fmts['extensions']\n"
            "assert 'neo' not in sys.modules\n"
            "assert 'pynwb' not in sys.modules\n"
            "assert 'pandas' not in sys.modules\n"
            "assert 'matplotlib' not in sys.modules\n"
            "assert (time.perf_counter() - t0) < 0.5\n"
            "from synaptipy.core.data_model import Channel, Recording\n"
            "limits = hl.recommended_low_end_limits(total_ram_gb=4.0, cpu_count=2)\n"
            "assert limits['is_low_end'] is True\n"
            "rec = Recording(hl.physical_path('/tmp/demo.abf'))\n"
            "rec.sampling_rate = 1000.0\n"
            "rec.channels['0'] = Channel('0', 'Vm', 'mV', 1000.0, [np.linspace(-65.0, -60.0, 200)])\n"
            "out = hl.execute_recording_analysis(rec, 'rmp_analysis', '0')\n"
            "png = hl.render_trace_figure(rec, '0', analysis_name='rmp_analysis', raw_metrics=out['raw_metrics'])\n"
            "assert png[:8] == b'\\x89PNG\\r\\n\\x1a\\n'\n"
            "assert 'PySide6' not in sys.modules\n"
            "assert 'pyqtgraph' not in sys.modules\n"
            "assert 'matplotlib.pyplot' not in sys.modules\n"
        )
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
        assert proc.returncode == 0, f"Subprocess failed:\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}"


# ---------------------------------------------------------------------------
# 2. Hardware Introspection & Headless Settings
# ---------------------------------------------------------------------------


class TestHeadlessSettings:
    def test_get_system_memory_gb_real_and_fallbacks(self, monkeypatch):
        real_gb = get_system_memory_gb()
        assert isinstance(real_gb, float)
        assert real_gb > 0.2

        assert isinstance(HEADLESS_SETTINGS_FILE, Path)

        monkeypatch.setattr(settings_mod, "_probe_posix_memory_bytes", lambda: 6 * (1024**3))
        assert get_system_memory_gb() == 6.0

        monkeypatch.setattr(settings_mod, "_probe_posix_memory_bytes", lambda: None)
        monkeypatch.setattr(settings_mod, "_probe_windows_memory_bytes", lambda: 8 * (1024**3))
        assert get_system_memory_gb() == 8.0

        monkeypatch.setattr(settings_mod, "_probe_windows_memory_bytes", lambda: None)
        monkeypatch.setattr(settings_mod, "_probe_darwin_sysctl_bytes", lambda: None)
        assert get_system_memory_gb() == 4.0

    def test_low_level_memory_probes_edge_cases(self, monkeypatch):
        monkeypatch.setattr(settings_mod, "os", SimpleNamespace())
        assert settings_mod._probe_posix_memory_bytes() is None

        monkeypatch.setattr(
            settings_mod,
            "os",
            SimpleNamespace(sysconf_names={}, sysconf=lambda _k: 0),
        )
        assert settings_mod._probe_posix_memory_bytes() is None

        def _raise_sysconf(_k):
            raise OSError("sysconf unavailable")

        monkeypatch.setattr(
            settings_mod,
            "os",
            SimpleNamespace(sysconf_names={"SC_PAGE_SIZE": 1, "SC_PHYS_PAGES": 2}, sysconf=_raise_sysconf),
        )
        assert settings_mod._probe_posix_memory_bytes() is None

        monkeypatch.setattr(
            settings_mod,
            "os",
            SimpleNamespace(sysconf_names={"SC_PAGE_SIZE": 1, "SC_PHYS_PAGES": 2}, sysconf=lambda _k: 0),
        )
        assert settings_mod._probe_posix_memory_bytes() is None

        darwin_val = settings_mod._probe_darwin_sysctl_bytes()
        if sys.platform == "darwin":
            assert darwin_val is None or darwin_val > 0
        monkeypatch.setattr(settings_mod.sys, "platform", "linux")
        assert settings_mod._probe_darwin_sysctl_bytes() is None
        monkeypatch.setattr(settings_mod.sys, "platform", "darwin")
        monkeypatch.setattr(settings_mod.ctypes, "CDLL", MagicMock(side_effect=OSError("no libc")))
        assert settings_mod._probe_darwin_sysctl_bytes() is None

        monkeypatch.setattr(settings_mod.ctypes, "windll", None, raising=False)
        assert settings_mod._probe_windows_memory_bytes() is None

        fake_kernel = MagicMock()

        def _fill_stat(ptr):
            ptr._obj.ullTotalPhys = 4 * (1024**3)
            return 1

        fake_kernel.GlobalMemoryStatusEx.side_effect = _fill_stat
        monkeypatch.setattr(
            settings_mod.ctypes,
            "windll",
            SimpleNamespace(kernel32=fake_kernel),
            raising=False,
        )
        assert settings_mod._probe_windows_memory_bytes() == 4 * (1024**3)

        fake_kernel.GlobalMemoryStatusEx.side_effect = lambda _ptr: 0
        assert settings_mod._probe_windows_memory_bytes() is None
        fake_kernel.GlobalMemoryStatusEx.side_effect = OSError("win32 failure")
        assert settings_mod._probe_windows_memory_bytes() is None

    def test_recommended_low_end_limits_tiers(self):
        low = recommended_low_end_limits(total_ram_gb=4.0, cpu_count=2)
        assert low == {
            "total_ram_gb": 4.0,
            "cpu_count": 2,
            "is_low_end": True,
            "lazy_threshold_bytes": 128 * 1024 * 1024,
            "max_cached_recordings": 3,
            "default_max_ram_gb": 1.6,
            "default_max_workers": 2,
        }

        tiny = recommended_low_end_limits(total_ram_gb=1.0, cpu_count=8)
        assert tiny["is_low_end"] is True
        assert tiny["default_max_ram_gb"] == 0.5
        assert tiny["default_max_workers"] == 2

        high = recommended_low_end_limits(total_ram_gb=16.0, cpu_count=8)
        assert high == {
            "total_ram_gb": 16.0,
            "cpu_count": 8,
            "is_low_end": False,
            "lazy_threshold_bytes": 500 * 1024 * 1024,
            "max_cached_recordings": 8,
            "default_max_ram_gb": 4.0,
            "default_max_workers": 4,
        }

    def test_read_and_write_headless_settings_deep_merge(self, tmp_path, monkeypatch):
        cfg_path = tmp_path / "nested" / "headless_settings.json"
        assert read_headless_settings(cfg_path) == {}

        first = write_headless_settings(
            {"enable_plugins": True, "performance": {"max_ram_allocation_gb": 1.5, "max_cpu_cores": 2}},
            path=cfg_path,
        )
        assert first["enable_plugins"] is True
        assert first["performance"]["max_ram_allocation_gb"] == 1.5

        second = write_headless_settings(
            {"performance": {"random_seed": 42}, "plugins": {"miniml": {"model": "/tmp/m.onnx"}}},
            path=cfg_path,
        )
        assert second["performance"] == {"max_ram_allocation_gb": 1.5, "max_cpu_cores": 2, "random_seed": 42}
        assert second["plugins"]["miniml"]["model"] == "/tmp/m.onnx"

        monkeypatch.setenv("SYNAPTIPY_HEADLESS_SETTINGS", str(cfg_path))
        assert read_headless_settings()["enable_plugins"] is True

        bad_path = tmp_path / "corrupt.json"
        bad_path.write_text("{not-json", encoding="utf-8")
        assert read_headless_settings(bad_path) == {}

        list_path = tmp_path / "list.json"
        list_path.write_text("[1, 2, 3]", encoding="utf-8")
        assert read_headless_settings(list_path) == {}

        with pytest.raises(TypeError):
            write_headless_settings(["invalid"], path=cfg_path)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# 3. Path Sandboxing & Recording Loader
# ---------------------------------------------------------------------------


class TestHeadlessLoader:
    def test_physical_path_and_root_sandboxing(self, tmp_path):
        root = tmp_path / "allowed"
        outside = tmp_path / "outside"
        root.mkdir()
        outside.mkdir()

        inside_file = root / "cell.nwb"
        inside_file.write_bytes(b"data")
        outside_file = outside / "secret.nwb"
        outside_file.write_bytes(b"secret")

        assert physical_path(f"{inside_file}::CurrentClamp") == inside_file
        assert DEFAULT_LARGE_FILE_THRESHOLD_BYTES == 500 * 1024 * 1024

        resolved = validate_path_within_roots(f"{inside_file}::Proto1", allowed_roots=[root], must_exist=True)
        assert resolved == inside_file.resolve()

        with pytest.raises(PermissionError):
            validate_path_within_roots(outside_file, allowed_roots=[root])

        with pytest.raises(PermissionError):
            validate_path_within_roots(inside_file, allowed_roots=[])

        symlink_escape = root / "escape_link.nwb"
        symlink_escape.symlink_to(outside_file)
        with pytest.raises(PermissionError):
            validate_path_within_roots(symlink_escape, allowed_roots=[root])

        with pytest.raises(SynaptipyFileNotFoundError):
            validate_path_within_roots(root / "missing.abf", allowed_roots=[root], must_exist=True)

    def test_should_lazy_load_and_cached_loading(self, tmp_path):
        csv_file = _write_csv_recording(tmp_path / "trace.csv")
        assert should_lazy_load(csv_file, lazy_load=True) is True
        assert should_lazy_load(csv_file, lazy_load=False, threshold_bytes=10_000_000) is False
        assert should_lazy_load(csv_file, lazy_load=False, threshold_bytes=32) is True
        assert should_lazy_load(tmp_path / "nonexistent.bin", lazy_load=False) is False

        DataCache.reset_instance()
        cache = DataCache(max_size=4)
        try:
            rec1, hit1 = load_recording_cached(csv_file, cache=cache, allowed_roots=[tmp_path])
            assert hit1 is False
            assert isinstance(rec1, Recording)
            assert len(rec1.channels) >= 1

            rec2, hit2 = load_recording_cached(csv_file, cache=cache, allowed_roots=[tmp_path])
            assert hit2 is True
            assert rec2 is rec1
        finally:
            cache.clear()
            DataCache.reset_instance()

    def test_load_recording_cached_error_branches(self, tmp_path):
        with pytest.raises(SynaptipyFileNotFoundError):
            load_recording_cached(tmp_path / "missing.csv")

        with pytest.raises(FileReadError):
            load_recording_cached(tmp_path)

        dummy_file = tmp_path / "dummy.abf"
        dummy_file.write_bytes(b"1234")

        bad_adapter = MagicMock()
        bad_adapter.read_recording.return_value = "wrong_type"
        with pytest.raises(FileReadError, match="invalid data type"):
            load_recording_cached(dummy_file, neo_adapter=bad_adapter)

        empty_rec = Recording(source_file=dummy_file)
        bad_adapter.read_recording.return_value = empty_rec
        with pytest.raises(FileReadError, match="No channels"):
            load_recording_cached(dummy_file, neo_adapter=bad_adapter)


# ---------------------------------------------------------------------------
# 4. Preprocessing Normalization & Pipeline Builder
# ---------------------------------------------------------------------------


class TestHeadlessPreprocessing:
    def test_normalize_preprocessing_slots(self):
        assert normalize_preprocessing_slots(None) is None
        assert normalize_preprocessing_slots({}) is None

        empty_slots = {
            "reference": {"method": "sweep_by_sweep"},
            "baseline": {"method": "none"},
            "filters": {"lowpass": {"method": "none"}},
        }
        assert normalize_preprocessing_slots(empty_slots) is None

        valid_slots = {
            "reference": {"mode": "Sweep_By_Sweep", "reference_file": "/tmp/blocker.abf"},
            "baseline": {"method": "mean", "start_t": 0.0, "end_t": 0.04},
            "filters": {
                "notch": {"method": "notch", "freq": 50.0, "q_factor": 30.0},
                "lowpass": {"method": "lowpass", "cutoff": 1000.0, "order": 4},
                "disabled": {"method": "none"},
            },
        }
        norm = normalize_preprocessing_slots(valid_slots)
        assert norm is not None
        assert norm["reference"]["method"] == "sweep_by_sweep"
        assert set(norm["filters"].keys()) == {"lowpass", "notch"}

    def test_steps_from_settings_and_build_pipeline(self):
        slot_cfg = {
            "baseline": {"method": "mean"},
            "artifact": {"onset_time": 0.05, "duration_ms": 1.0, "method": "linear"},
            "filters": {
                "notch": {"freq": 50.0, "q_factor": 30.0},
                "lowpass": {"cutoff": 500.0, "order": 4},
            },
        }
        steps = steps_from_settings(slot_cfg)
        assert [s["type"] for s in steps] == ["baseline", "artifact", "filter", "filter"]
        assert [s["method"] for s in steps[2:]] == ["lowpass", "notch"]

        inferred_steps = steps_from_settings(
            [
                {"method": "median"},
                {"method": "lowpass", "cutoff": 400.0},
                {"onset_time": 0.02, "duration_ms": 0.5},
                {"method": "none"},
                "ignored",  # type: ignore[list-item]
            ]
        )
        assert [s["type"] for s in inferred_steps] == ["baseline", "filter", "artifact"]

        single_step = steps_from_settings({"type": "baseline", "method": "mean"})
        assert len(single_step) == 1
        wrapped_steps = steps_from_settings({"steps": [{"type": "baseline", "method": "mean"}]})
        assert len(wrapped_steps) == 1

        pipe = build_pipeline({"baseline": {"method": "mean"}, "filters": {"lowpass": {"cutoff": 200.0}}})
        fs = 5000.0
        t = np.linspace(0.0, 0.2, int(0.2 * fs), endpoint=False)
        noisy = -60.0 + 0.5 * np.sin(2.0 * np.pi * 1200.0 * t)
        cleaned = pipe.process(noisy, fs, time_vector=t)
        assert abs(float(np.mean(cleaned))) < 0.05
        assert float(np.std(cleaned[100:-100])) < 0.1


# ---------------------------------------------------------------------------
# 5. Execution, Min-Max Decimation, Pagination, and Streaming Sweeps
# ---------------------------------------------------------------------------


class TestHeadlessExecution:
    def test_registry_listing_and_schema_json_safety(self):
        analyses = list_executable_analyses(include_plugins=True)
        names = {item["name"] for item in analyses}
        assert "rmp_analysis" in names
        assert "spike_detection" in names
        assert "passive_properties" not in names

        core_only = list_executable_analyses(include_plugins=False)
        assert all(not item["is_plugin"] for item in core_only)

        schema = get_analysis_schema_dict("spike_detection")
        serialized = json.dumps(schema, allow_nan=False)
        assert "spike_detection" in serialized
        assert isinstance(schema["ui_params"], list)
        assert isinstance(schema["protocol_requirements"], dict)

        with pytest.raises(KeyError):
            get_analysis_schema_dict("nonexistent_analysis_xyz")

    def test_downsample_trace_minmax_preserves_narrow_peaks(self):
        n_pts = 40_000
        t = np.linspace(0.0, 2.0, n_pts, endpoint=False)
        y = np.full(n_pts, -65.0, dtype=float)
        y[12_345] = 48.5
        y[27_891] = -142.0

        dec_y, dec_t = downsample_trace_minmax(y, t, max_points=200)
        assert dec_y.size <= 200
        assert np.all(np.diff(dec_t) > 0)
        assert dec_t[0] == pytest.approx(t[0])
        assert dec_t[-1] == pytest.approx(t[-1])
        assert float(np.max(dec_y)) == pytest.approx(48.5)
        assert float(np.min(dec_y)) == pytest.approx(-142.0)

        short_y, short_t = downsample_trace_minmax(y[:20], t[:20], max_points=100)
        assert short_y.size == 20
        assert np.array_equal(short_t, t[:20])

        y_nan = y.copy()
        y_nan[100:200] = np.nan
        nan_y, nan_t = downsample_trace_minmax(y_nan, t, max_points=120)
        assert nan_y.size <= 120
        assert np.all(np.isfinite(nan_y))
        assert np.all(np.isfinite(nan_t))

        with pytest.raises(ValueError):
            downsample_trace_minmax(np.zeros(10), np.zeros(9))

    def test_remap_window_sliced_metrics_and_result_obj(self):
        full_trace = np.linspace(-70.0, -60.0, 100)
        res_obj = SimpleNamespace(
            event_indices=np.array([5, 15]),
            artifact_mask=np.array([False, True, False, False]),
        )
        metrics = {
            "spike_indices": [2, 8],
            "event_indices": np.array([5, 15]),
            "threshold_indices": [1, 7],
            "artifact_mask": np.array([False, True, False, False]),
            "_artifact_cleaned_trace": np.array([-65.0, -65.0, -65.0, -65.0]),
            "_result_obj": res_obj,
        }
        remapped = remap_window_sliced_metrics(metrics, win_offset=20, full_trace=full_trace)
        assert list(remapped["spike_indices"]) == [22, 28]
        assert list(remapped["event_indices"]) == [25, 35]
        assert list(res_obj.event_indices) == [25, 35]
        assert remapped["artifact_mask"].shape == (100,)
        assert bool(remapped["artifact_mask"][21]) is True
        assert remapped["_artifact_cleaned_trace"].shape == (100,)
        assert remapped["_artifact_cleaned_trace"][21] == pytest.approx(-65.0)

    def test_extract_per_event_rows_and_sanitize_public_metrics(self):
        n_ev = 25
        metrics = {
            "event_count": n_ev,
            "mean_amplitude": float("nan"),
            "inf_val": float("inf"),
            "event_times": np.linspace(0.01, 0.25, n_ev),
            "event_amplitudes": np.linspace(-15.0, -40.0, n_ev),
            "event_peaks": np.linspace(-80.0, -105.0, n_ev),
            "event_aucs": np.linspace(0.1, 2.5, n_ev),
            "event_types": ["subthreshold"] * n_ev,
            "artifact_mask": np.array([i % 5 == 0 for i in range(40)], dtype=bool),
            "matrix_2d": np.zeros((3, 4)),
            "short_list": [1.0, 2.0, float("nan")],
            "_private_curve": np.ones(500),
            "plot_payload": {"hidden": True},
        }
        page1 = extract_per_event_rows(metrics, offset=0, limit=10)
        assert page1["total_events"] == 25
        assert len(page1["rows"]) == 10
        assert "Peak Time (s)" in page1["columns"]
        assert "Amplitude" in page1["columns"]
        assert page1["rows"][0]["event_index"] == 0
        assert page1["rows"][0]["event_type"] == "subthreshold"

        page3 = extract_per_event_rows(metrics, offset=20, limit=10)
        assert len(page3["rows"]) == 5
        assert page3["rows"][0]["event_index"] == 20

        pub = sanitize_public_metrics(metrics)
        assert "_private_curve" not in pub
        assert "plot_payload" not in pub
        assert pub["mean_amplitude"] is None
        assert pub["inf_val"] is None
        assert pub["short_list"] == [1.0, 2.0, None]
        assert pub["event_amplitudes"]["count"] == 25
        assert pub["artifact_mask"]["true_count"] == 8
        assert pub["matrix_2d"]["shape"] == [3, 4]
        json.dumps(pub, allow_nan=False)

    def test_execute_recording_analysis_scopes_and_safeguards(self):
        rec = _make_spiking_recording(include_ttl=True)

        single = execute_recording_analysis(rec, "spike_detection", "0", scope="single", trial_index=1)
        assert single["analysis_name"] == "spike_detection"
        assert single["total_events"] >= 3
        assert single["public_metrics"]["spike_count"] >= 3

        windowed = execute_recording_analysis(
            rec,
            "spike_detection",
            "0",
            scope="single",
            trial_index=1,
            time_window=(0.06, 0.11),
        )
        assert windowed["public_metrics"]["spike_count"] == 2
        assert int(np.min(windowed["raw_metrics"]["spike_indices"])) >= int(0.06 * rec.sampling_rate)

        avg = execute_recording_analysis(rec, "rmp_analysis", "0", scope="average", excluded_trials=[2])
        assert avg["qc_summary"]["qc_included_trial_count"] == 2
        assert avg["qc_summary"]["qc_excluded_trial_count"] == 1

        with pytest.raises(AnalysisError):
            execute_recording_analysis(rec, "rmp_analysis", "0", scope="single", trial_index=0, excluded_trials=[0])

        with pytest.raises(AnalysisError):
            execute_recording_analysis(rec, "rmp_analysis", "0", scope="average", excluded_trials=[0, 1, 2])

        all_tr = execute_recording_analysis(rec, "rmp_analysis", "0", scope="all_trials")
        assert all_tr["raw_metrics"]["trial_count_analyzed"] == 3

        multi = execute_recording_analysis(rec, "iv_curve_analysis", "0")
        assert multi["scope"] == "channel_set"
        assert "rin_mohm" in multi["public_metrics"] or "iv_r_squared" in multi["public_metrics"]

        with pytest.raises(ValueError, match="aggregator"):
            execute_recording_analysis(rec, "passive_properties", "0")

        with pytest.raises(UnitError, match="requires channel units"):
            execute_recording_analysis(rec, "ion_activation", "0")

        with pytest.raises(AnalysisNotConfigured, match="secondary channel"):
            execute_recording_analysis(rec, "optogenetic_sync", "0")

        with pytest.raises(AnalysisNotConfigured, match="was not found"):
            execute_recording_analysis(rec, "optogenetic_sync", "0", secondary_channel_id="missing_ttl")

        opto_res = execute_recording_analysis(
            rec,
            "optogenetic_sync",
            "0",
            scope="single",
            trial_index=1,
            secondary_channel_id="TTL",
            time_window=(0.02, 0.18),
        )
        assert opto_res["analysis_name"] == "optogenetic_sync"

        opto_avg = execute_recording_analysis(
            rec,
            "optogenetic_sync",
            "0",
            scope="average",
            secondary_channel_id="1",
        )
        assert opto_avg["scope"] == "average"

        rec.protocol_map.add(
            ProtocolAssignment(
                protocol_family="voltage_step",
                trial_indices=(0, 1, 2),
                source="manual",
                verified=True,
            )
        )
        with pytest.raises(AnalysisNotConfigured, match="Protocol incompatible"):
            execute_recording_analysis(rec, "rin_analysis", "0", scope="single", trial_index=0)

    def test_execution_edge_branches_and_multi_trial_secondary(self):
        from enum import Enum

        from synaptipy.application.headless import execution as exec_mod

        class _ColorEnum(Enum):
            RED = "red"

        assert exec_mod._json_safe(np.bool_(True)) is True
        assert exec_mod._json_safe(Path("/tmp/a.abf")) == str(Path("/tmp/a.abf"))
        assert exec_mod._json_safe(_ColorEnum.RED) == "red"
        assert isinstance(exec_mod._json_safe(object()), str)

        nan_arr = np.full(30, np.nan)
        t_arr = np.linspace(0.0, 1.0, 30)
        dy_all_nan, dt_all_nan = downsample_trace_minmax(nan_arr, t_arr, max_points=10)
        assert dy_all_nan.size == 10
        assert dt_all_nan.size == 10

        few_finite = np.full(30, np.nan)
        few_finite[3:8] = -60.0
        dy_few, _ = downsample_trace_minmax(few_finite, t_arr, max_points=10)
        assert dy_few.size == 5

        assert remap_window_sliced_metrics("invalid", 5) == "invalid"  # type: ignore[arg-type]
        assert extract_per_event_rows("invalid")["total_events"] == 0  # type: ignore[arg-type]
        assert extract_per_event_rows({})["total_events"] == 0
        assert extract_per_event_rows({"peak_times": ["bad"]})["total_events"] == 0
        assert sanitize_public_metrics("invalid") == {}  # type: ignore[arg-type]

        san = sanitize_public_metrics(
            {
                "scalar_0d": np.array(4.25),
                "nested": {"ok": 1, "_secret": 2},
                "labels": [f"s{i}" for i in range(20)],
            }
        )
        assert san["scalar_0d"] == 4.25
        assert san["nested"] == {"ok": 1}
        assert san["labels"]["count"] == 20

        rec = _make_spiking_recording(include_ttl=True)
        rec.metadata["abf_epochs"] = [{"type": "step", "level": 40.0}]
        pipe = build_pipeline({"baseline": {"method": "mean"}})

        s_pipe = execute_recording_analysis(rec, "rmp_analysis", "Vm", scope="single", trial_index=0, pipeline=pipe)
        assert s_pipe["channel_id"] == "0"
        loop_pipe = execute_recording_analysis(
            rec, "rmp_analysis", "0", scope="all_trials", excluded_trials=[0], pipeline=pipe
        )
        assert loop_pipe["raw_metrics"]["trial_count_analyzed"] == 2

        with pytest.raises(KeyError):
            execute_recording_analysis(rec, "unknown_fn_xyz", "0")
        with pytest.raises(KeyError):
            execute_recording_analysis(rec, "rmp_analysis", "missing_channel")
        with pytest.raises(IndexError):
            execute_recording_analysis(rec, "rmp_analysis", "0", scope="single", trial_index=99)
        with pytest.raises(IndexError):
            execute_recording_analysis(rec, "rmp_analysis", "0", scope="average", trial_indices=[0, 99])
        with pytest.raises(ValueError, match="Unsupported analysis scope"):
            execute_recording_analysis(rec, "rmp_analysis", "0", scope="invalid_scope")
        with pytest.raises(ValueError, match="time_window"):
            execute_recording_analysis(rec, "rmp_analysis", "0", time_window=(0.15, 0.05))
        with pytest.raises(AnalysisError, match="No samples fall"):
            execute_recording_analysis(rec, "rmp_analysis", "0", time_window=(5.0, 6.0))

        var_rec = Recording(source_file=Path("/tmp/var_len.abf"))
        var_rec.sampling_rate = 1000.0
        var_rec.channels["0"] = Channel("0", "Vm", "mV", 1000.0, [np.full(100, -60.0), np.full(150, -64.0)])
        var_avg = execute_recording_analysis(var_rec, "rmp_analysis", "0", scope="average")
        assert var_avg["qc_summary"]["qc_included_trial_count"] == 2

        bad_fs_rec = Recording(source_file=Path("/tmp/bad_fs.abf"))
        bad_fs_rec.channels["0"] = Channel("0", "Vm", "mV", 0.0, [np.zeros(20)])
        with pytest.raises(UnitError):
            execute_recording_analysis(bad_fs_rec, "rmp_analysis", "0")

        empty_ch_rec = Recording(source_file=Path("/tmp/empty_ch.abf"))
        empty_ch_rec.channels["0"] = Channel("0", "Vm", "mV", 1000.0, [])
        with pytest.raises(AnalysisError, match="no trials"):
            execute_recording_analysis(empty_ch_rec, "rmp_analysis", "0")

        mixed_rec = _make_spiking_recording()
        mixed_rec.protocol_map.add(ProtocolAssignment("signal_only", (0,), parameters={"group": "A"}, verified=True))
        mixed_rec.protocol_map.add(ProtocolAssignment("signal_only", (1,), parameters={"group": "B"}, verified=True))
        with pytest.raises(AnalysisNotConfigured, match="mixed-protocol"):
            execute_recording_analysis(mixed_rec, "rmp_analysis", "0", scope="average", trial_indices=[0, 1])

        AnalysisRegistry._core_analyses = set(AnalysisRegistry._registry.keys())
        try:

            @AnalysisRegistry.register(
                "tmp_multi_sec_plugin",
                expects_list=True,
                supported_channel_units=("mV",),
                requires_secondary_channel={"param_name": "ttl_list"},
                manual_stimulus_timing={"param": "mode", "manual_value": "manual"},
                ui_params=[{"name": "mode", "type": "choice", "default": "ttl"}],
            )
            def _run_multi_sec(data_list, time_list, fs, ttl_list=None, **kwargs):
                return {"n_sweeps": len(data_list), "n_ttl": len(ttl_list or [])}

            plug_res = execute_recording_analysis(
                rec,
                "tmp_multi_sec_plugin",
                "0",
                scope="channel_set",
                secondary_channel_id="1",
                pipeline=pipe,
                time_window=(0.02, 0.18),
            )
            assert plug_res["public_metrics"]["n_sweeps"] == 3
            assert plug_res["public_metrics"]["n_ttl"] == 3

            manual_res = execute_recording_analysis(
                rec, "tmp_multi_sec_plugin", "0", scope="channel_set", params={"mode": "manual"}
            )
            assert manual_res["public_metrics"]["n_sweeps"] == 3
        finally:
            AnalysisRegistry.unregister_plugins()

    def test_streaming_average_releases_lazy_sweeps(self):
        fs = 1000.0
        sweeps = [np.full(200, -60.0 - i, dtype=float) for i in range(5)]

        def _lazy_loader(idx: int) -> Optional[np.ndarray]:
            return sweeps[idx].copy() if 0 <= idx < len(sweeps) else None

        rec = Recording(source_file=Path("/tmp/lazy_stream.abf"))
        rec.sampling_rate = fs
        ch = Channel(id="0", name="Vm", units="mV", sampling_rate=fs, data_trials=[None] * 5, loader=_lazy_loader)
        ch.metadata["num_trials"] = 5
        rec.channels["0"] = ch

        res = execute_recording_analysis(rec, "rmp_analysis", "0", scope="average")
        assert res["qc_summary"]["qc_included_trial_count"] == 5
        assert all(slot is None for slot in ch.data_trials)


# ---------------------------------------------------------------------------
# 6. Overlay Resolution & Headless Agg Figure Rendering
# ---------------------------------------------------------------------------


class TestHeadlessPlotting:
    def test_resolve_plot_overlays_all_registry_types(self):
        AnalysisRegistry._core_analyses = set(AnalysisRegistry._registry.keys())
        custom_name = "test_overlay_showcase_tmp"

        @AnalysisRegistry.register(
            custom_name,
            ui_params=[
                {"name": "threshold", "type": "float", "default": -20.0},
                {"name": "baseline_start", "type": "float", "default": 0.01},
                {"name": "baseline_end", "type": "float", "default": 0.04},
                {"name": "response_start", "type": "float", "default": 0.06},
                {"name": "response_end", "type": "float", "default": 0.12},
                {"name": "win_a", "type": "float", "default": 0.02},
                {"name": "win_b", "type": "float", "default": 0.05},
            ],
            plots=[
                {"type": "hlines", "data": ["rmp_mv"], "styles": ["dash"]},
                {"type": "result_hlines", "keys": ["steady_mv"], "colors": {"steady_mv": "#2ca02c"}},
                {"type": "vlines", "data": "stim_times"},
                {"type": "threshold_line", "param": "threshold"},
                {"type": "interactive_region", "data": ["win_a", "win_b"], "color": (50, 100, 200)},
                {"type": "markers", "x": "peak_t", "y": "peak_v", "symbol": "t"},
                {"type": "event_markers"},
                {"type": "overlay_fit", "x": "fit_t", "y": "fit_y"},
                {"type": "trace_overlay", "start_time": 0.05, "end_time": 0.10},
                {"type": "fill_between", "x": "auc_t", "y1": "auc_y", "y2": -65.0},
                {"type": "brackets", "data": "bursts"},
                {"type": "trace", "show_spikes": True, "show_events": True},
            ],
        )
        def _dummy_overlay_analysis(data, time, fs, **kwargs):
            return {"rmp_mv": -65.0}

        try:
            t = np.linspace(0.0, 0.2, 200, endpoint=False)
            y = np.full(200, -65.0)
            y[80] = 30.0
            raw_metrics = {
                "rmp_mv": -65.0,
                "steady_mv": -60.0,
                "stim_times": [0.05, 0.10],
                "peak_t": [0.08],
                "peak_v": [30.0],
                "event_indices": [40, 80],
                "spike_indices": [80],
                "event_times": [0.04, 0.08],
                "fit_t": np.array([0.05, 0.06, np.nan, 0.08, 0.09]),
                "fit_y": np.array([-65.0, -62.0, np.nan, -61.0, -60.0]),
                "auc_t": [0.06, 0.07, 0.08],
                "auc_y": [-65.0, -50.0, -65.0],
                "bursts": [[0.07, 0.10, 0.13]],
            }
            overlays = resolve_plot_overlays(custom_name, raw_metrics, y, t)
            kinds = {spec["type"] for spec in overlays}
            assert {
                "hline",
                "vlines",
                "region",
                "markers",
                "event_markers",
                "overlay_fit",
                "trace_overlay",
                "fill_between",
                "bracket",
            }.issubset(kinds)
            json.dumps(overlays, allow_nan=False)
        finally:
            AnalysisRegistry.unregister_plugins()

    def test_render_trace_figure_png_svg_pdf_and_provenance(self, tmp_path, monkeypatch):
        monkeypatch.delitem(sys.modules, "matplotlib.pyplot", raising=False)
        rec = _make_spiking_recording()
        exec_res = execute_recording_analysis(rec, "spike_detection", "0", scope="single", trial_index=1)

        png_out = tmp_path / "figs" / "spike_trace.png"
        png_bytes = render_trace_figure(
            rec,
            "0",
            trial_index=1,
            analysis_name="spike_detection",
            raw_metrics=exec_res["raw_metrics"],
            start_s=0.04,
            end_s=0.16,
            output_path=png_out,
            dpi=120,
        )
        assert png_bytes[:8] == b"\x89PNG\r\n\x1a\n"
        assert png_out.exists()
        sidecar = png_out.with_suffix(".png.provenance.json")
        assert sidecar.exists()
        prov = json.loads(sidecar.read_text(encoding="utf-8"))
        assert prov["analysis_context"]["analysis_name"] == "spike_detection"

        svg_out = tmp_path / "figs" / "avg_trace.svg"
        avg_png = render_trace_figure(rec, "0", show_average=True, output_path=svg_out)
        assert avg_png[:8] == b"\x89PNG\r\n\x1a\n"
        assert svg_out.exists()
        assert svg_out.with_suffix(".svg.provenance.json").exists()

        pdf_out = tmp_path / "figs" / "avg_trace.pdf"
        render_trace_figure(rec, "0", show_average=True, output_path=pdf_out)
        assert pdf_out.exists()
        assert "matplotlib.pyplot" not in sys.modules

        with pytest.raises(ValueError):
            render_trace_figure(rec, "0", start_s=0.1, end_s=0.05)
        with pytest.raises(PlottingError):
            render_trace_figure(rec, "0", start_s=5.0, end_s=6.0)
        with pytest.raises(IndexError):
            render_trace_figure(rec, "0", trial_index=99)

        pipe = build_pipeline({"baseline": {"method": "mean"}})
        assert render_trace_figure(rec, "0", show_average=True, pipeline=pipe)[:4] == b"\x89PNG"
        assert render_trace_figure(rec, "0", trial_index=0, pipeline=pipe)[:4] == b"\x89PNG"

        empty_rec = Recording(source_file=Path("/tmp/empty_plot.abf"))
        empty_rec.channels["0"] = Channel("0", "Vm", "mV", 1000.0, [])
        with pytest.raises(PlottingError):
            render_trace_figure(empty_rec, "0")

    def test_overlay_helper_edge_branches(self):
        from synaptipy.application.headless import plotting as plot_mod

        assert plot_mod._normalize_mpl_color(None, "#000000") == "#000000"
        assert plot_mod._normalize_mpl_color((0.2, 0.4, 0.6)) == (0.2, 0.4, 0.6)
        assert plot_mod._normalize_mpl_color(("bad", "g", "b"), "#111111") == "#111111"
        assert plot_mod._normalize_mpl_color(999, "#222222") == "#222222"

        nested = {
            "metrics": {"a": 1.5},
            "plot_payload": {"b": 2.5},
            "_result_obj": SimpleNamespace(c=3.5),
            "auto_detected": True,
            "_used_baseline_start": 0.01,
            "_used_baseline_end": 0.03,
            "_used_response_start": 0.05,
            "_used_response_end": 0.09,
        }
        assert plot_mod._metric_lookup(nested, "a") == 1.5
        assert plot_mod._metric_lookup(nested, "b") == 2.5
        assert plot_mod._metric_lookup(nested, "c") == 3.5
        eff = plot_mod._effective_params_map("rin_analysis", nested, None)
        assert eff["baseline_start"] == 0.01
        assert eff["response_end"] == 0.09

        assert plot_mod._resolve_threshold_cfg({}, {"_plot_threshold_level": -35.0}, {})[0]["y"] == -35.0
        assert plot_mod._resolve_threshold_cfg({}, {"threshold": -28.0}, {})[0]["y"] == -28.0
        assert plot_mod._resolve_threshold_cfg({}, {}, {}) == []

        dense_t = np.linspace(0.0, 1.0, 2000)
        dense_y = np.sin(dense_t)
        ev_by_time = plot_mod._resolve_event_markers_cfg({"event_times": [0.25, 0.5]}, dense_y, dense_t)
        assert len(ev_by_time) == 1
        fit_sec = plot_mod._resolve_overlay_fit_cfg(
            {"x": "ft", "y": "fy", "role": "secondary_fit"}, {"ft": dense_t, "fy": dense_y}
        )
        assert fit_sec[0]["linestyle"] == "--"

        tr_multi = plot_mod._resolve_trace_overlay_cfg(
            {"start_time": "s_arr", "end_time": "e_arr", "role": "baseline_overlay"},
            {"s_arr": [0.0, 0.6], "e_arr": [0.55, 0.9]},
            dense_y,
            dense_t,
        )
        assert len(tr_multi) == 2

        multi_fill = plot_mod._resolve_fill_between_cfg(
            {"x": "fx", "y1": "fy1", "y2": "fy2"},
            {
                "fx": [[0.1, 0.2, 0.3], [0.5, 0.6, 0.7]],
                "fy1": [[1.0, 2.0, 1.0], [2.0, 3.0, 2.0]],
                "fy2": [[0.0, 0.0, 0.0], [0.5, 0.5, 0.5]],
            },
        )
        assert len(multi_fill) == 2

        cleaned = np.full(2000, -55.0)
        y_sel, _ = plot_mod._select_overlay_trace({"_artifact_cleaned_trace": cleaned}, dense_y, dense_t)
        assert float(y_sel[0]) == -55.0

        assert plot_mod._coerce_finite_floats(True) == []
        assert plot_mod._coerce_finite_floats(["bad"]) == []
        assert plot_mod._resolve_hlines_cfg({"data": "missing"}, {}) == []
        assert plot_mod._resolve_vlines_cfg({"data": "missing"}, {}) == []
        assert plot_mod._resolve_region_pair(0.5, 0.2, None, "r", "lbl") is None
        assert plot_mod._resolve_markers_cfg({"x": "mx", "y": "my"}, {}) == []
        assert plot_mod._resolve_markers_cfg({"x": "mx", "y": "my"}, {"mx": ["bad"], "my": [1.0]}) == []
        assert plot_mod._resolve_markers_cfg({"x": "mx", "y": "my"}, {"mx": [], "my": []}) == []
        assert plot_mod._resolve_markers_cfg({"x": "mx", "y": "my"}, {"mx": [np.nan], "my": [np.nan]}) == []
        assert plot_mod._resolve_event_markers_cfg({}, np.array([]), np.array([])) == []
        assert plot_mod._resolve_event_markers_cfg({"event_indices": ["bad"]}, dense_y, dense_t) == []
        assert plot_mod._resolve_trace_flags_cfg({}, {}, np.array([]), np.array([])) == []
        assert (
            plot_mod._resolve_trace_flags_cfg({"show_spikes": True}, {"spike_indices": ["bad"]}, dense_y, dense_t) == []
        )
        assert plot_mod._resolve_overlay_fit_cfg({"x": "ft", "y": "fy"}, {}) == []
        assert plot_mod._resolve_overlay_fit_cfg({"x": "ft", "y": "fy"}, {"ft": ["bad"], "fy": [1.0]}) == []
        assert plot_mod._resolve_overlay_fit_cfg({"x": "ft", "y": "fy"}, {"ft": [0.1], "fy": [1.0]}) == []
        assert (
            plot_mod._resolve_overlay_fit_cfg({"x": "ft", "y": "fy"}, {"ft": [np.nan, np.nan], "fy": [1.0, 2.0]}) == []
        )
        assert plot_mod._coerce_time_bounds_pairs(None, 1.0) == []
        assert plot_mod._coerce_time_bounds_pairs(["bad"], [1.0]) == []
        assert plot_mod._coerce_time_bounds_pairs("bad", 1.0) == []
        assert plot_mod._resolve_trace_overlay_cfg({}, {}, np.array([]), np.array([])) == []
        assert plot_mod._resolve_trace_overlay_cfg({"start_time": 10.0, "end_time": 11.0}, {}, dense_y, dense_t) == []
        assert plot_mod._prepare_single_fill(["bad"], [1.0], None) is None
        assert plot_mod._prepare_single_fill([0.1], [1.0], None) is None
        assert plot_mod._prepare_single_fill([0.1, 0.2], [1.0, 2.0], [0.0]) is None
        assert plot_mod._prepare_single_fill([0.1, 0.2], [np.nan, np.nan], "bad") is None
        assert plot_mod._resolve_fill_between_cfg({"x": "fx", "y1": "fy1"}, {}) == []
        assert plot_mod._resolve_brackets_cfg({"data": "b"}, {}, dense_y) == []


# ---------------------------------------------------------------------------
# 7. Thread-Safe LRU HeadlessWorkspace End-to-End Workflow
# ---------------------------------------------------------------------------


class TestHeadlessWorkspace:
    def test_workspace_lifecycle_lru_eviction_and_sandboxing(self, tmp_path, monkeypatch):
        monkeypatch.delitem(sys.modules, "matplotlib.pyplot", raising=False)
        allowed_dir = tmp_path / "data"
        outside_dir = tmp_path / "outside"
        allowed_dir.mkdir()
        outside_dir.mkdir()

        f1 = _write_csv_recording(allowed_dir / "rec1.csv")
        f2 = _write_csv_recording(allowed_dir / "rec2.csv")
        f3 = _write_csv_recording(allowed_dir / "rec3.csv")
        f_out = _write_csv_recording(outside_dir / "secret.csv")

        ws = HeadlessWorkspace(
            allowed_roots=[allowed_dir],
            max_cached_recordings=2,
            max_cached_runs=3,
            max_ram_gb=1.5,
            template_dir=allowed_dir / "templates",
            settings_path=allowed_dir / "settings.json",
        )

        status = ws.get_system_status()
        assert status["max_cached_recordings"] == 2
        assert status["max_ram_gb"] == 1.5
        assert status["pyplot_loaded"] is False

        formats = ws.list_supported_formats()
        assert "abf" in formats["extensions"]
        assert "nwb" in formats["extensions"]

        with pytest.raises(PermissionError):
            ws.open_recording(f_out)

        info1 = ws.open_recording(f1, recording_id="r1")
        assert info1["from_cache"] is False
        info1_cached = ws.open_recording(f1)
        assert info1_cached["from_cache"] is True

        rec1_obj = ws.get_recording("r1")
        close_spy = MagicMock(wraps=rec1_obj.close)
        rec1_obj.close = close_spy  # type: ignore[method-assign]

        ws.open_recording(f2, recording_id="r2")
        info3 = ws.open_recording(f3, recording_id="r3")
        assert info3["evicted_recording_ids"] == ["r1"]
        assert close_spy.called
        assert len(ws.list_open_recordings()) == 2

        updated = ws.update_recording_metadata(
            "r2",
            subject_id="Mouse_07",
            cell_id="Cell_B",
            recording_temperature=33.5,
            metadata_updates={"experimenter": "Tester"},
        )
        assert updated["subject_id"] == "Mouse_07"
        assert updated["cell_id"] == "Cell_B"
        assert updated["recording_temperature"] == 33.5
        assert updated["metadata"]["experimenter"] == "Tester"

        closed = ws.close_recording("r2")
        assert closed["closed"] is True
        assert ws.close_all() == 1
        assert ws.list_open_recordings() == []

    def test_workspace_qc_protocols_preprocessing_analysis_and_exports(self, tmp_path):
        csv_path = _write_csv_recording(tmp_path / "cell_spike.csv", fs=5000.0, duration_s=0.3)
        ws = HeadlessWorkspace(
            allowed_roots=[tmp_path],
            template_dir=tmp_path / "templates",
            settings_path=tmp_path / "settings.json",
        )

        opened = ws.open_recording(csv_path, recording_id="cell1")
        cid = opened["channels"][0]["id"]

        preview = ws.get_trace_preview("cell1", cid, max_points=80)
        assert preview["returned_points"] <= 80
        assert preview["stats"]["max"] >= 30.0

        qc = ws.assess_recording_qc("cell1", cid)
        assert qc["qc_included_trial_count"] == 1
        excl = ws.set_excluded_trials("cell1", [])
        assert excl["excluded_trials"] == []
        with pytest.raises(IndexError):
            ws.set_excluded_trials("cell1", [99])

        assigned = ws.assign_protocol("cell1", "signal_only", [0], start_time=0.0, end_time=0.3)
        aid = assigned["assignment"]["assignment_id"]
        assert len(ws.get_protocol_map("cell1")["protocol_map"]["assignments"]) == 1
        ws.clear_protocol_map("cell1", assignment_id=aid)
        assert ws.get_protocol_map("cell1")["protocol_map"]["assignments"] == []

        pre_list = ws.list_preprocessors()
        assert "lowpass" in pre_list["pipeline_step_types"]["filter"]
        cfg_pre = ws.configure_preprocessing("cell1", {"filters": {"lowpass": {"cutoff": 1500.0, "order": 4}}})
        assert cfg_pre["active"] is True
        preview_filt = ws.get_trace_preview("cell1", cid, apply_preprocessing=True, max_points=80)
        assert preview_filt["preprocessed"] is True
        assert ws.clear_preprocessing("cell1")["active"] is False

        assert len(ws.list_analyses(include_plugins=False)) > 5
        schema = ws.get_analysis_schema("spike_detection")
        assert schema["name"] == "spike_detection"

        run_out = ws.run_analysis("cell1", "spike_detection", cid, params={"threshold": -10.0})
        run_id = run_out["run_id"]
        assert run_out["total_events"] >= 1

        events = ws.get_detected_events(run_id, offset=0, limit=10)
        assert events["total_events"] >= 1
        assert len(events["rows"]) >= 1

        fig_path = tmp_path / "exports" / "cell1_spikes.png"
        png_bytes = ws.render_plot("cell1", cid, run_id=run_id, output_path=fig_path)
        assert png_bytes[:8] == b"\x89PNG\r\n\x1a\n"
        assert fig_path.exists()
        assert fig_path.with_suffix(".png.provenance.json").exists()

        csv_export_path = tmp_path / "exports" / "results.csv"
        csv_res = ws.export_results_csv(csv_export_path, run_ids=[run_id])
        assert csv_res["exported"] is True
        assert csv_export_path.exists()
        assert Path(csv_res["provenance_path"]).exists()

        nwb_path = tmp_path / "exports" / "cell1.nwb"
        nwb_res = ws.export_nwb("cell1", nwb_path, run_ids=[run_id])
        assert nwb_res["exported"] is True
        assert nwb_path.exists()

        methods = ws.generate_methods_text(run_ids=[run_id], file_format="CSV", n_cells=1)
        assert "Synaptipy" in methods["paragraph"]
        assert "spike_detection" in methods["paragraph"]
        assert "Shahul" in methods["citation"]

    def test_workspace_batch_templates_and_plugins(self, tmp_path):
        f1 = _write_csv_recording(tmp_path / "b1.csv")
        f2 = _write_csv_recording(tmp_path / "b2.csv")
        ws = HeadlessWorkspace(
            allowed_roots=[tmp_path],
            template_dir=tmp_path / "templates",
            settings_path=tmp_path / "settings.json",
        )

        batch_csv = tmp_path / "batch_out" / "cohort.csv"
        batch_res = ws.run_batch_pipeline(
            files=[f1, f2],
            pipeline=[{"analysis": "rmp_analysis", "scope": "first_trial", "params": {}}],
            output_csv_path=batch_csv,
            max_workers=1,
            max_preview_rows=5,
        )
        assert batch_res["row_count"] == 2
        assert len(batch_res["preview_rows"]) == 2
        assert batch_csv.exists()
        assert Path(batch_res["provenance_path"]).exists()

        saved_tpl = ws.save_parameter_template(
            "Custom RMP",
            {"baseline_start": 0.0, "baseline_end": 0.1},
            description="Test template",
            analysis_type="rmp_analysis",
        )
        assert Path(saved_tpl["path"]).exists()
        loaded_tpl = ws.load_parameter_template("Custom RMP")
        assert loaded_tpl["builtin"] is False
        assert loaded_tpl["parameters"]["baseline_end"] == 0.1

        builtin_tpl = ws.load_parameter_template("Fast-Spiking Interneurons")
        assert builtin_tpl["builtin"] is True
        all_tpls = ws.list_parameter_templates()
        assert any(t["name"] == "Custom RMP" for t in all_tpls)
        with pytest.raises(KeyError):
            ws.load_parameter_template("Missing Template Name")

        plugins_info = ws.list_loaded_plugins()
        assert "discovered_plugin_files" in plugins_info
        reloaded_info = ws.reload_approved_plugins()
        assert "loaded_plugin_analyses" in reloaded_info

        user_only_tpls = ws.list_parameter_templates(include_builtin=False)
        assert all(not t["builtin"] for t in user_only_tpls)

        explicit_methods = ws.generate_methods_text(
            analyses_performed=[{"name": "rmp_analysis", "parameters": {"baseline_start": 0.0}}]
        )
        assert "rmp_analysis" in explicit_methods["paragraph"]

        persisted_cfg = tmp_path / "persisted_settings.json"
        write_headless_settings(
            {"performance": {"max_ram_allocation_gb": 1.25, "max_cpu_cores": 1}},
            path=persisted_cfg,
        )
        ws_persisted = HeadlessWorkspace(allowed_roots=[tmp_path], settings_path=persisted_cfg)
        assert ws_persisted.max_ram_gb == 1.25
        assert ws_persisted.max_workers == 1
        ws_persisted.open_recording(f1, recording_id="p1")
        avg_prev = ws_persisted.get_trace_preview("p1", "0", show_average=True, start_s=0.01, end_s=0.15)
        assert avg_prev["source"].startswith("average")
        with pytest.raises(ValueError):
            ws_persisted.get_trace_preview("p1", "0", start_s=0.15, end_s=0.05)
        ws_persisted.clear_protocol_map("p1")
        with pytest.raises(KeyError):
            ws_persisted.get_detected_events("missing_run")

        with pytest.raises(ExportError):
            ws.export_results_csv(tmp_path / "empty.csv", results=[])

    def test_workspace_byte_bounded_caches_single_pass_lazy_plot_and_metadata_bounds(self, tmp_path):
        import struct

        fs = 2000.0
        sweeps = [np.linspace(-65.0, -55.0 + idx, 1000, dtype=float) for idx in range(6)]
        load_calls = []

        def _counting_loader(idx: int) -> Optional[np.ndarray]:
            load_calls.append(idx)
            return sweeps[idx].copy() if 0 <= idx < len(sweeps) else None

        lazy_rec = Recording(source_file=tmp_path / "lazy_avg.abf")
        lazy_rec.sampling_rate = fs
        lazy_ch = Channel("0", "Vm", "mV", fs, data_trials=[None] * 6, loader=_counting_loader)
        lazy_ch.metadata["num_trials"] = 6
        lazy_rec.channels["0"] = lazy_ch

        pipe = build_pipeline({"baseline": {"method": "mean"}})
        inline_png = render_trace_figure(lazy_rec, "0", show_average=True, pipeline=pipe)
        assert load_calls == [0, 1, 2, 3, 4, 5]
        assert all(slot is None for slot in lazy_ch.data_trials)
        width_px, height_px = struct.unpack(">II", inline_png[16:24])
        assert width_px == 750 and height_px == 380

        load_calls.clear()
        single_png = render_trace_figure(lazy_rec, "0", trial_index=2, pipeline=pipe)
        assert load_calls == [2]
        assert all(slot is None for slot in lazy_ch.data_trials)
        assert single_png[:8] == b"\x89PNG\r\n\x1a\n"

        csv_path = _write_csv_recording(tmp_path / "cache_probe.csv", fs=4000.0, duration_s=0.5)
        ws = HeadlessWorkspace(
            allowed_roots=[tmp_path],
            max_cached_runs=24,
            max_run_cache_bytes=65536,
            max_preprocessed_cache_bytes=65536,
            template_dir=tmp_path / "tpl",
            settings_path=tmp_path / "cfg.json",
        )
        ws.open_recording(csv_path, recording_id="c1")
        ws.update_recording_metadata(
            "c1",
            metadata_updates={
                "long_str": "x" * 1500,
                "long_list": list(range(30)),
                "arr_1d": np.arange(25),
                "arr_2d": np.zeros((3, 4)),
                "scalar_arr": np.array(7.5),
            },
        )
        insp = ws.inspect_recording("c1")
        assert insp["metadata"]["long_str"].endswith("...[truncated]")
        assert insp["metadata"]["long_list"]["count"] == 30
        assert insp["metadata"]["arr_1d"]["count"] == 25
        assert insp["metadata"]["arr_2d"]["shape"] == [3, 4]
        assert insp["metadata"]["scalar_arr"] == 7.5

        ws.configure_preprocessing("c1", {"baseline": {"method": "mean"}, "filters": {"lowpass": {"cutoff": 800.0}}})
        ws.get_trace_preview("c1", "0", trial_index=0, apply_preprocessing=True)
        assert ws._preprocessed_cache_misses == 1
        assert ws._preprocessed_cache_hits == 0

        ws.run_analysis("c1", "rmp_analysis", "0", scope="single", trial_index=0, apply_preprocessing=True)
        ws.render_plot("c1", "0", trial_index=0, apply_preprocessing=True)
        assert ws._preprocessed_cache_hits >= 2

        ws.clear_preprocessing("c1")
        assert ws._preprocessed_cache_bytes == 0

        # Verify byte-bounded _runs LRU eviction with a synthetic heavy raw_metrics plugin
        AnalysisRegistry._core_analyses = set(AnalysisRegistry._registry.keys())
        try:

            @AnalysisRegistry.register("tmp_heavy_run_plugin", ui_params=[{"name": "k", "type": "int", "default": 1}])
            def _heavy_plugin(data, time, fs_val, k=1, **_kw):
                return {"val": int(k), "_big_overlay": np.zeros(6000, dtype=np.float64)}

            r1 = ws.run_analysis("c1", "tmp_heavy_run_plugin", "0", params={"k": 1})["run_id"]
            r2 = ws.run_analysis("c1", "tmp_heavy_run_plugin", "0", params={"k": 2})["run_id"]
            r3 = ws.run_analysis("c1", "tmp_heavy_run_plugin", "0", params={"k": 3})["run_id"]
            assert r1 not in ws._runs
            assert r3 in ws._runs
            assert ws._run_cache_bytes <= ws.max_run_cache_bytes or len(ws._runs) == 1
            _ = r2
        finally:
            AnalysisRegistry.unregister_plugins()
            ws.close_all()
