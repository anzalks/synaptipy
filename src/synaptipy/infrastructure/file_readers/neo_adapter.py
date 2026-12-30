# src/synaptipy/infrastructure/file_readers/neo_adapter.py
# -*- coding: utf-8 -*-
"""
Adapter for reading various electrophysiology file formats using the neo library
and translating them into the application's core domain model.
IO class selection uses a predefined dictionary mapping extensions to IO names.

The read_recording method implements a robust "Header-First" approach:
1. Reads file header first to discover ALL channels with their metadata
2. Creates a definitive channel map before processing any signal data
3. Aggregates data from segments to the correct channels using stable IDs
4. Ensures all channels (including custom-labeled ones) are correctly identified

This approach eliminates assumptions about data structure and ensures that
what's in the file header is what gets loaded, making the software truly versatile
for WCP, ABF, and other supported file formats.

Also provides a method to generate a Qt file dialog filter based on its supported IOs.
"""

__author__ = "Anzal K Shahul"
__copyright__ = "Copyright 2024-, Anzal K Shahul"
__maintainer__ = "Anzal K Shahul"
__email__ = "anzalks@ncbs.res.in"

import io
import logging
import re
import sys
import weakref
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Type

import neo  # Added missing import
import neo.io as nIO  # Keep original import style
import numpy as np

from synaptipy.application.headless.settings import is_pickle_format_allowed
from synaptipy.core.data_model import Channel, Recording
from synaptipy.core.protocols import ProtocolAssignment, ProtocolSource
from synaptipy.core.signal_processor import validate_sampling_rate
from synaptipy.infrastructure.file_readers.format_support import FormatSupport, format_support
from synaptipy.infrastructure.file_readers.heka_reader import (
    heka_to_neo_block,
    is_heka_patchmaster_file,
    list_heka_protocols,
)

# Import from our package structure
from synaptipy.infrastructure.file_readers.neo_source_handle import NeoSourceHandle
from synaptipy.infrastructure.file_readers.nwb_reader_helpers import (
    coalesce_nwb2_channels,
    list_nwb2_protocols,
    nwb2_supports_protocol,
    populate_nwb2_metadata,
    resolve_or_resample_timestamps,
)
from synaptipy.shared.error_handling import (
    FileReadError,
    SynaptipyFileNotFoundError,
    UnitError,
    UnsupportedFormatError,
)

# Apply Patches
try:
    from synaptipy.infrastructure.neo_patches import apply_winwcp_patch

    apply_winwcp_patch()
except (ImportError, AttributeError) as e:
    logging.getLogger(__name__).warning(f"Failed to apply Neo patches: {e}")

log = logging.getLogger(__name__)

# --- Dictionary mapping IO Class Names to extensions (Source of truth) ---
IODict = {
    "AlphaOmegaIO": ["lsx", "mpx"],
    "AsciiImageIO": [],
    "AsciiSignalIO": ["txt", "asc", "csv", "tsv"],
    "AsciiSpikeTrainIO": ["txt"],
    "AxographIO": ["axgd", "axgx"],
    "AxonIO": ["abf"],
    "AxonaIO": ["bin", "set"] + [str(i) for i in range(1, 33)],
    "BCI2000IO": ["dat"],
    "BiocamIO": ["h5", "brw"],
    "BlackrockIO": ["ns1", "ns2", "ns3", "ns4", "ns5", "ns6", "nev", "sif", "ccf"],
    "BrainVisionIO": ["vhdr"],
    "BrainwareDamIO": ["dam"],
    "BrainwareF32IO": ["f32"],
    "BrainwareSrcIO": ["src"],
    "CedIO": ["smr", "smrx"],
    "EDFIO": ["edf"],
    "ElanIO": ["eeg"],
    "IgorIO": ["ibw", "pxp"],
    "IntanIO": ["rhd", "rhs", "dat"],
    "KlustaKwikIO": ["fet", "clu", "res", "spk"],
    "KwikIO": ["kwik"],
    "MEArecIO": ["h5"],
    "MaxwellIO": ["h5"],
    "MedIO": ["medd", "rdat", "ridx"],
    "MicromedIO": ["trc", "TRC"],
    "NWBIO": ["nwb"],
    "NeoMatlabIO": ["mat"],
    "NestIO": ["gdf", "dat"],
    "NeuralynxIO": ["nse", "ncs", "nev", "ntt", "nvt", "nrd"],
    "NeuroExplorerIO": ["nex"],
    "NeuroScopeIO": ["xml", "dat", "lfp", "eeg"],
    "NeuroshareIO": ["nsn"],
    "NixIO": ["h5", "nix"],
    "OpenEphysBinaryIO": ["oebin"],
    "OpenEphysIO": ["continuous", "openephys", "spikes", "events", "xml"],
    "PhyIO": ["npy", "mat", "tsv", "dat"],
    "PickleIO": ["pkl", "pickle"],
    "Plexon2IO": ["pl2"],
    "PlexonIO": ["plx"],
    "RawBinarySignalIO": ["raw", "bin", "dat"],
    "RawMCSIO": ["raw"],
    "Spike2IO": ["smr", "smrx"],
    "SpikeGLXIO": ["bin", "meta"],
    "SpikeGadgetsIO": ["rec"],
    "StimfitIO": ["abf", "dat", "axgx", "axgd", "cfs"],
    "TdtIO": ["tbk", "tdx", "tev", "tin", "tnt", "tsq", "sev", "txt"],
    "TiffIO": ["tiff"],
    "WinEdrIO": ["edr"],
    "WinWcpIO": ["wcp"],
}


class NeoAdapter:
    """
    Reads ephys files using neo, translating data to the Core Domain Model.
    Uses a fixed dictionary (IODict) for IO selection and implements a robust
    "Header-First" approach for channel identification.

    The Header-First approach ensures:
    - All channels are discovered from file header before data processing
    - Custom channel labels are preserved and correctly mapped
    - No assumptions are made about data structure
    - Versatile support for WCP, ABF, and other formats
    """

    _has_warned_nwbv1 = False

    def __init__(self, *, allow_unsafe_pickle: Optional[bool] = None) -> None:
        self._allow_unsafe_pickle: Optional[bool] = allow_unsafe_pickle

    def _check_pickle_allowed(self, filepath: Path, override: Optional[bool] = None) -> None:
        """Raise UnsupportedFormatError when .pkl/.pickle loading is disabled by security preferences."""
        eff = override if override is not None else self._allow_unsafe_pickle
        if not is_pickle_format_allowed(eff):
            raise UnsupportedFormatError(
                f"Opening '{filepath.name}' (PickleIO) is disabled by default because Python pickle files can "
                "execute arbitrary code. Enable 'Allow Pickle (.pkl / .pickle) Recording Files' in "
                "Preferences -> Extensions (or pass --allow-unsafe-pickle) only for trusted local files."
            )

    _NWB_UNIT_MAP: Dict[str, str] = {
        "volts": "V",
        "volt": "V",
        "v": "V",
        "millivolts": "mV",
        "millivolt": "mV",
        "mv": "mV",
        "microvolts": "uV",
        "microvolt": "uV",
        "uv": "uV",
        "nanovolts": "nV",
        "nanovolt": "nV",
        "nv": "nV",
        "amperes": "A",
        "ampere": "A",
        "amps": "A",
        "amp": "A",
        "a": "A",
        "milliamperes": "mA",
        "milliampere": "mA",
        "ma": "mA",
        "picoamperes": "pA",
        "picoampere": "pA",
        "pa": "pA",
        "nanoamperes": "nA",
        "nanoampere": "nA",
        "na": "nA",
        "microamperes": "uA",
        "microampere": "uA",
        "ua": "uA",
    }

    _OPTICAL_AND_GENERIC_UNIT_MAP: Dict[str, str] = {
        "df/f": "dF/F",
        "df_f": "dF/F",
        "dff": "dF/F",
        "deltaf/f": "dF/F",
        "df/f0": "dF/F0",
        "deltaf/f0": "dF/F0",
        "Δf/f": "ΔF/F",
        "Δf/f0": "ΔF/F0",
        "δf/f": "ΔF/F",
        "δf/f0": "ΔF/F0",
        "%": "%",
        "percent": "%",
        "pct": "%",
        "%df/f": "% dF/F",
        "% df/f": "% dF/F",
        "a.u.": "a.u.",
        "au": "a.u.",
        "arb. units": "a.u.",
        "arbitrary units": "a.u.",
        "arbitrary_units": "a.u.",
        "fluorescence": "a.u.",
    }

    @classmethod
    def _is_electrical_unit(cls, units_str: Optional[str]) -> bool:
        """Return True when *units_str* represents an electrical voltage or current unit."""
        if not units_str:
            return False
        cleaned = str(units_str).strip().lower()
        if cleaned.startswith("1.0 "):
            cleaned = cleaned[4:].strip()
        return cleaned in cls._NWB_UNIT_MAP

    @classmethod
    def _normalize_signal_unit_label(cls, raw_unit: object, default: str = "a.u.") -> str:
        """Normalize electrical, optical (dF/F, ΔF/F, %), or generic (a.u.) unit strings."""
        if raw_unit is None:
            return default
        unit_str = raw_unit.decode("utf-8", "ignore") if isinstance(raw_unit, bytes) else str(raw_unit)
        unit_str = unit_str.strip()
        if not unit_str:
            return default
        low = unit_str.lower()
        if low in cls._NWB_UNIT_MAP:
            return cls._NWB_UNIT_MAP[low]
        if low in cls._OPTICAL_AND_GENERIC_UNIT_MAP:
            return cls._OPTICAL_AND_GENERIC_UNIT_MAP[low]
        return unit_str

    @staticmethod
    def _safe_close_reader(reader: object) -> None:
        """Close a Neo IO reader/instance and release any RawIO memmap buffers without raising."""
        if reader is None:
            return
        if hasattr(reader, "close"):
            try:
                reader.close()  # type: ignore[attr-defined]
            except Exception:
                pass
        for attr_name in ("_raw_signals", "_buffers"):
            buf_obj = getattr(reader, attr_name, None)
            if isinstance(buf_obj, (dict, list)):
                buf_obj.clear()

    @staticmethod
    def _to_seconds(val: object, default: float = 0.0) -> float:
        """Convert a Neo/quantities time or duration scalar to seconds."""
        if val is None:
            return default
        if hasattr(val, "rescale"):
            try:
                rescaled = val.rescale("s")  # type: ignore[attr-defined]
                return float(getattr(rescaled, "magnitude", rescaled))
            except Exception:
                pass
        try:
            return float(val)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return default

    @classmethod
    def _normalize_nwb_unit(cls, raw_unit: object, default: str) -> str:
        """Decode bytes/str HDF5 unit attributes and map common unit names to quantities symbols."""
        if raw_unit is None:
            return default
        unit_str = raw_unit.decode("utf-8", "ignore") if isinstance(raw_unit, bytes) else str(raw_unit)
        unit_str = unit_str.strip()
        if not unit_str:
            return default
        return cls._NWB_UNIT_MAP.get(unit_str.lower(), unit_str)

    def _get_neo_io_class(self, filepath: Path, *, allow_unsafe_pickle: Optional[bool] = None) -> Type:
        """Determines appropriate neo IO class using neo.io.get_io first, then fallback to IODict."""
        if not filepath.is_file():
            raise SynaptipyFileNotFoundError(f"File not found: {filepath}")

        if filepath.suffix.lower() in (".pkl", ".pickle"):
            self._check_pickle_allowed(filepath, override=allow_unsafe_pickle)

        # Priority 1: Let Neo decide (Robust discovery)
        io_instance = None
        try:
            io_instance = neo.io.get_io(str(filepath))
            log.debug(f"neo.io.get_io detected class: {io_instance.__class__.__name__}")
            if io_instance.__class__.__name__ == "PickleIO":
                self._check_pickle_allowed(filepath, override=allow_unsafe_pickle)
            return io_instance.__class__
        except UnsupportedFormatError:
            raise
        except Exception as e:
            log.debug(f"neo.io.get_io failed to detect IO for {filepath}: {e}. Falling back to extension map.")
        finally:
            self._safe_close_reader(io_instance)

        # Priority 2: Fallback to extension-based lookup (IODict)
        extension = filepath.suffix.lower().lstrip(".")
        log.debug(f"Attempting to find IO for extension: '{extension}'")

        available_io_names = [io_name for io_name, exts in IODict.items() if extension in exts]

        if not available_io_names:
            raise UnsupportedFormatError(f"Unsupported file extension '.{extension}'. No suitable IO found in IODict.")

        selected_io_name = available_io_names[0]
        if len(available_io_names) > 1:
            if extension == "abf" and "AxonIO" in available_io_names and "StimfitIO" in available_io_names:
                selected_io_name = "AxonIO"
                log.warning(
                    f"Multiple IOs support '.{extension}' ({available_io_names}). Prioritizing '{selected_io_name}'."
                )
            else:
                log.warning(
                    f"Multiple Neo IOs support '.{extension}': {available_io_names}. "
                    f"Using first match: '{selected_io_name}'."
                )
        else:
            log.debug(f"Selected Neo IO: '{selected_io_name}' for file extension '.{extension}'.")

        try:
            io_class = getattr(nIO, selected_io_name)
            return io_class
        except AttributeError:
            log.error(f"Internal IODict Error: IO class name '{selected_io_name}' not found in neo.io module.")
            raise ValueError(f"Invalid IO class name '{selected_io_name}' defined in IODict.")
        except Exception as e:
            log.error(f"Unexpected error retrieving Neo IO class '{selected_io_name}': {e}")
            raise FileReadError(f"Error accessing Neo IO class '{selected_io_name}': {e}")

    def get_supported_file_filter(self) -> str:
        """Generates a file filter string for QFileDialog based on the IODict."""
        filters = []
        all_exts_wildcard = set()
        sorted_io_names = sorted(IODict.keys())

        pickle_ok = is_pickle_format_allowed(self._allow_unsafe_pickle)
        for io_name in sorted_io_names:
            if io_name == "PickleIO" and not pickle_ok:
                continue
            extensions = IODict.get(io_name, [])
            if not extensions:
                continue

            wildcard_exts = [
                f"*.{ext.lower()}" for ext in extensions if ext and isinstance(ext, str) and "." not in ext
            ]
            if not wildcard_exts:
                continue

            display_name = io_name[:-2] if io_name.endswith("IO") else io_name
            filter_entry = f"{display_name} Files ({' '.join(sorted(wildcard_exts))})"  # Sort extensions here
            filters.append(filter_entry)
            all_exts_wildcard.update(wildcard_exts)

        filters.append("HEKA PatchMaster Files (*.dat *.pul)")
        filters.append("All Files (*)")
        log.debug(f"Generated filter string using IODict: {' ;; '.join(filters)}")
        return ";;".join(filters)

    def get_supported_extensions(self) -> List[str]:
        """
        Returns a list of all supported file extensions (e.g. ['abf', 'dat', ...]).
        Used for filtering file views.
        """
        all_exts = {"pul"}
        pickle_ok = is_pickle_format_allowed(self._allow_unsafe_pickle)
        for io_name, exts in IODict.items():
            if io_name == "PickleIO" and not pickle_ok:
                continue
            for ext in exts:
                if ext and isinstance(ext, str):
                    all_exts.add(ext.lower())
        return sorted(list(all_exts))

    def get_format_support(self, extension: str) -> FormatSupport:
        """Return the explicit validation tier for a file extension."""
        return format_support(extension)

    def _extract_axon_metadata(self, reader: nIO.AxonIO) -> Tuple[Optional[str], Optional[float]]:  # noqa: C901
        """Extracts protocol name and estimated injected current range specifically for AxonIO."""
        protocol_name: Optional[str] = None
        injected_current: Optional[float] = None

        if not isinstance(reader, nIO.AxonIO):
            log.debug("Not AxonIO, skipping Axon meta.")
            return protocol_name, injected_current

        # --- Protocol Name ---
        try:
            if hasattr(reader, "_axon_info") and reader._axon_info and "sProtocolPath" in reader._axon_info:
                protocol_path_raw = reader._axon_info["sProtocolPath"]
                protocol_path = (
                    protocol_path_raw.decode("utf-8", "ignore")
                    if isinstance(protocol_path_raw, bytes)
                    else str(protocol_path_raw)
                )
                if protocol_path and protocol_path.strip():
                    filename = protocol_path.split("\\")[-1].split("/")[-1]
                    protocol_name = filename.rsplit(".", 1)[0] if "." in filename else filename
                    log.debug(f"Extracted protocol name: {protocol_name}")
                else:
                    log.debug("Axon header 'sProtocolPath' is present but empty.")
            else:
                log.debug("Axon header '_axon_info' or 'sProtocolPath' not found.")
        except (KeyError, TypeError, UnicodeDecodeError) as e:
            log.warning(f"Protocol name extraction failed: {e}")
            protocol_name = "Extraction Error"

        # --- Injected Current ---
        try:
            if hasattr(reader, "read_raw_protocol"):
                sigs_by_seg, _sig_names, sig_units = self._unpack_raw_protocol_output(reader.read_raw_protocol())
                trials_raw, dac_idx = self._extract_protocol_trials_with_dac(sigs_by_seg)
                if trials_raw:
                    raw_u = sig_units[dac_idx] if dac_idx < len(sig_units) else ""
                    trials_scaled, _ = self._rescale_dac_waveform_units(trials_raw, raw_u, "pA")
                    all_command_points = np.concatenate(trials_scaled)
                    if all_command_points.size > 0:
                        current_range = np.ptp(all_command_points)
                        injected_current = float(np.around(current_range, decimals=3))
                        log.debug(f"Estimated injected current range (PTP): {injected_current}")
                    else:
                        log.debug("Concatenated command signals were empty.")
                else:
                    log.debug("No suitable command signals found in protocol structure.")
            else:
                log.debug("AxonIO reader instance does not have 'read_raw_protocol()' method.")
        except (KeyError, TypeError, ValueError, IndexError) as e:
            log.warning(f"Failed during injected current estimation: {e}")
            injected_current = None

        return protocol_name, injected_current

    @staticmethod
    def _unpack_raw_protocol_output(raw_proto: Any) -> Tuple[List[Any], List[str], List[str]]:
        """Normalize ``AxonRawIO.read_raw_protocol()`` 3-tuple or legacy mock list into ``(segments, names, units)``."""
        if isinstance(raw_proto, tuple) and len(raw_proto) >= 1 and isinstance(raw_proto[0], list):
            sigs = raw_proto[0]
            names = [
                (x.decode("utf-8", "ignore").strip() if isinstance(x, bytes) else str(x).strip())
                for x in (raw_proto[1] if len(raw_proto) > 1 and isinstance(raw_proto[1], (list, tuple)) else [])
            ]
            units = [
                (x.decode("utf-8", "ignore").strip() if isinstance(x, bytes) else str(x).strip())
                for x in (raw_proto[2] if len(raw_proto) > 2 and isinstance(raw_proto[2], (list, tuple)) else [])
            ]
            return sigs, names, units
        if isinstance(raw_proto, list):
            return raw_proto, [], []
        return [], [], []

    @staticmethod
    def _extract_protocol_trials_with_dac(protocol_raw_list: list) -> Tuple[List[np.ndarray], int]:
        """Return ``(per_trial_command_arrays, chosen_dac_idx)`` from ``sigs_by_segments``."""
        if not protocol_raw_list:
            return [], 0
        max_dacs = max(
            (len(seg_p) for seg_p in protocol_raw_list if isinstance(seg_p, (list, tuple))),
            default=0,
        )
        if max_dacs <= 0:
            return [], 0

        candidates: List[Tuple[int, List[np.ndarray], float]] = []
        for dac_i in range(max_dacs):
            trials_i: List[np.ndarray] = []
            for seg_proto in protocol_raw_list:
                if not (isinstance(seg_proto, (list, tuple)) and len(seg_proto) > dac_i):
                    continue
                cmd = seg_proto[dac_i]
                if not isinstance(cmd, (np.ndarray, list)):
                    continue
                arr = np.asarray(cmd, dtype=np.float64).ravel()
                if arr.size > 0:
                    trials_i.append(arr)
            if trials_i:
                concat_i = np.concatenate(trials_i)
                span_i = float(np.ptp(concat_i)) if concat_i.size > 0 else 0.0
                candidates.append((dac_i, trials_i, span_i))

        if not candidates:
            return [], 0
        for dac_i, trials_i, span_i in candidates:
            if span_i > 0.0:
                return trials_i, dac_i
        return candidates[0][1], candidates[0][0]

    @classmethod
    def _extract_protocol_trials(cls, protocol_raw_list: Any) -> List[np.ndarray]:
        """Return per-trial command arrays from a ``read_raw_protocol()`` tuple or list."""
        sigs, _, _ = cls._unpack_raw_protocol_output(protocol_raw_list)
        trials, _ = cls._extract_protocol_trials_with_dac(sigs)
        return trials

    @staticmethod
    def _rescale_dac_waveform_units(
        trials: List[np.ndarray], raw_unit: str, fallback_unit: str
    ) -> Tuple[List[np.ndarray], str]:
        """Rescale DAC command waveforms from SI/sub-SI units into canonical ``mV`` or ``pA``."""
        u = str(raw_unit or "").strip().replace("\u00b5", "u").replace("\u03bc", "u").lower()
        scale_map: Dict[str, Tuple[float, str]] = {
            "mv": (1.0, "mV"),
            "millivolt": (1.0, "mV"),
            "millivolts": (1.0, "mV"),
            "v": (1e3, "mV"),
            "volt": (1e3, "mV"),
            "volts": (1e3, "mV"),
            "uv": (1e-3, "mV"),
            "microvolt": (1e-3, "mV"),
            "microvolts": (1e-3, "mV"),
            "nv": (1e-6, "mV"),
            "nanovolt": (1e-6, "mV"),
            "nanovolts": (1e-6, "mV"),
            "pa": (1.0, "pA"),
            "picoampere": (1.0, "pA"),
            "picoamperes": (1.0, "pA"),
            "na": (1e3, "pA"),
            "nanoampere": (1e3, "pA"),
            "nanoamperes": (1e3, "pA"),
            "ua": (1e6, "pA"),
            "microampere": (1e6, "pA"),
            "microamperes": (1e6, "pA"),
            "ma": (1e9, "pA"),
            "milliampere": (1e9, "pA"),
            "milliamperes": (1e9, "pA"),
            "a": (1e12, "pA"),
            "amp": (1e12, "pA"),
            "amps": (1e12, "pA"),
            "ampere": (1e12, "pA"),
            "amperes": (1e12, "pA"),
        }
        if u not in scale_map:
            return trials, fallback_unit
        factor, canon_u = scale_map[u]
        if factor == 1.0:
            return trials, canon_u
        return [arr * factor for arr in trials], canon_u

    @staticmethod
    def _cache_abf_epochs(reader: object, recording: Recording) -> None:
        """Store ABF epoch tables from ``reader._axon_info`` into ``recording.metadata``."""
        try:
            axon_info = getattr(reader, "_axon_info", None)
            if not isinstance(axon_info, dict):
                return
            if axon_info.get("EpochSections"):
                recording.metadata["abf_epochs"] = axon_info["EpochSections"]
                log.debug("_populate_command_signals: stored ABF EpochSections.")
                return
            epoch_per_dac = axon_info.get("dictEpochInfoPerDAC")
            if isinstance(epoch_per_dac, dict) and epoch_per_dac:
                for dac_num in sorted(epoch_per_dac.keys()):
                    ep_map = epoch_per_dac.get(dac_num)
                    if isinstance(ep_map, dict) and ep_map:
                        epochs_list = [ep_map[k] for k in sorted(ep_map.keys())]
                        recording.metadata["abf_epochs"] = epochs_list
                        dac_info = axon_info.get("listDACInfo")
                        if isinstance(dac_info, (list, tuple)) and dac_num < len(dac_info):
                            hold = dac_info[dac_num].get("fDACHoldingLevel", 0.0)
                            recording.metadata["abf_holding_level"] = float(hold or 0.0)
                        proto = axon_info.get("protocol") or {}
                        adc_sec = (axon_info.get("sections") or {}).get("ADCSection") or {}
                        n_adc = int(adc_sec.get("llNumEntries", 0) or 0)
                        n_ep_sam = int(proto.get("lNumSamplesPerEpisode", 0) or 0)
                        if n_adc > 0 and n_ep_sam > 0:
                            n_sam = n_ep_sam // n_adc
                            recording.metadata["abf_pre_epoch_samples"] = int(n_sam * 15625 // 1_000_000)
                        log.debug("_populate_command_signals: stored ABF dictEpochInfoPerDAC (DAC %s).", dac_num)
                        return
            sections = axon_info.get("sections")
            if isinstance(sections, dict):
                for sec_key in ("EpochPerDACSection", "EpochSection"):
                    sec_val = sections.get(sec_key)
                    if isinstance(sec_val, list) and sec_val:
                        recording.metadata["abf_epochs"] = sec_val
                        return
        except Exception as exc:
            log.debug("ABF epoch extraction failed (non-fatal): %s", exc)

    @staticmethod
    def _extract_abf_clamp_telemetry(reader: object, created_channels: List[Channel], recording: Recording) -> None:
        """Populate hardware filtering, gain, and whole-cell compensation from ABF ``_axon_info`` headers."""
        axon_info = getattr(reader, "_axon_info", None)
        if not isinstance(axon_info, dict):
            return
        proto = axon_info.get("protocol") or axon_info.get("ProtocolSection") or {}
        if isinstance(proto, dict):
            wc_cap_pf = float(proto.get("fWholeCellCompCap", 0.0) or 0.0)
            wc_rs_mohm = float(proto.get("fWholeCellCompResist", 0.0) or 0.0)
            if wc_cap_pf > 0 and np.isfinite(wc_cap_pf):
                recording.metadata.setdefault("whole_cell_capacitance_comp", wc_cap_pf * 1e-12)
            if wc_rs_mohm > 0 and np.isfinite(wc_rs_mohm):
                recording.metadata.setdefault("whole_cell_series_resistance_comp", wc_rs_mohm * 1e6)
        adc_list = axon_info.get("listADCInfo") or (axon_info.get("sections") or {}).get("ADCSection") or []
        if not isinstance(adc_list, (list, tuple)):
            return
        for idx, ch in enumerate(created_channels):
            if idx >= len(adc_list) or not isinstance(adc_list[idx], dict):
                continue
            adc_entry = adc_list[idx]
            filt_hz = float(adc_entry.get("fTelegraphFilter", 0.0) or adc_entry.get("fSignalLowpassFilter", 0.0) or 0.0)
            if filt_hz > 0 and np.isfinite(filt_hz) and not ch.electrode_filtering:
                ch.electrode_filtering = f"{filt_hz:g} Hz lowpass"
            gain_val = float(adc_entry.get("fTelegraphAdditGain", 0.0) or 0.0)
            if gain_val > 0 and np.isfinite(gain_val) and ch.electrode_gain is None:
                ch.electrode_gain = gain_val

    @staticmethod
    def _looks_like_ttl_channel(channel: Channel) -> bool:
        """Return whether a native channel label explicitly identifies timing data.

        A voltage waveform is never promoted to a TTL trace from its shape alone.
        Only names carrying a conventional acquisition-system timing label are
        considered, and edges must still be present in the recorded values.
        """
        label = f"{channel.id} {channel.name}".lower()
        return bool(re.search(r"(?:^|[^a-z0-9])(?:ttl|trigger|digital|stim|sync|laser|led|opto)(?:[^a-z0-9]|$)", label))

    @staticmethod
    def _ttl_onsets(data: np.ndarray, time: np.ndarray) -> Tuple[List[float], Optional[float]]:
        """Extract pulse onsets from an explicitly labelled TTL-like trace.

        The threshold is the midpoint of the finite recorded range.  The method
        deliberately requires a state transition, so a static high or low
        channel is not represented as stimulus evidence.
        """
        values = np.asarray(data, dtype=np.float64).ravel()
        times = np.asarray(time, dtype=np.float64).ravel()
        if values.size < 2 or values.size != times.size:
            return [], None
        finite = np.isfinite(values) & np.isfinite(times)
        if np.count_nonzero(finite) < 2:
            return [], None
        values = values[finite]
        times = times[finite]
        data_min = float(np.min(values))
        data_max = float(np.max(values))
        if data_max - data_min <= 0.3:
            return [], None
        threshold = data_min + (data_max - data_min) * 0.5
        high = values > threshold
        if not np.any(np.diff(high.astype(np.int8))):
            return [], None
        rising = np.flatnonzero(high & np.concatenate(([True], ~high[:-1])))
        return [round(float(value), 9) for value in times[rising]], threshold

    def _import_recorded_protocol_evidence(
        self,
        recording: Recording,
        created_channels: List[Channel],
        command_trials: List[np.ndarray],
        command_channel_ids: List[str],
    ) -> None:
        """Add reviewable Protocol Map annotations for Neo-backed evidence.

        This intentionally does not infer an experimental family.  A command
        waveform and a TTL pulse train establish that recorded evidence exists,
        but cannot reliably distinguish, for example, a single pulse from an
        optogenetic protocol without the experimenter's review.
        """
        assignments: List[ProtocolAssignment] = []
        if command_trials:
            assignments.append(
                ProtocolAssignment(
                    protocol_family="recorded_evidence",
                    trial_indices=tuple(range(len(command_trials))),
                    source=ProtocolSource.RECORDED,
                    label="Auto-detected command waveform",
                    parameters={
                        "auto_detected": True,
                        "evidence_type": "command_waveform",
                        "command": "neo_read_raw_protocol",
                        "command_channels": list(command_channel_ids),
                        "command_trial_count": len(command_trials),
                        "command_sample_counts": [int(trial.size) for trial in command_trials],
                    },
                    is_analysis_segment=False,
                    verified=False,
                )
            )

        for channel in created_channels:
            if not self._looks_like_ttl_channel(channel):
                continue
            for trial_index in range(channel.num_trials):
                data = channel.get_data(trial_index)
                time = channel.get_relative_time_vector(trial_index)
                if data is None or time is None:
                    continue
                onsets, threshold = self._ttl_onsets(data, time)
                if not onsets:
                    continue
                assignments.append(
                    ProtocolAssignment(
                        protocol_family="recorded_evidence",
                        trial_indices=(trial_index,),
                        source=ProtocolSource.RECORDED,
                        label=f"Auto-detected TTL pulses: {channel.name}",
                        parameters={
                            "auto_detected": True,
                            "evidence_type": "ttl_pulses",
                            "ttl_channel": channel.id,
                            "stimulus_times": onsets,
                            "stimulus_count": len(onsets),
                            "ttl_threshold": round(float(threshold), 9),
                        },
                        is_analysis_segment=False,
                        verified=False,
                    )
                )

        for assignment in assignments:
            recording.protocol_map.add(assignment)
        if assignments:
            recording.metadata["recorded_protocol_evidence"] = {
                "schema_version": 1,
                "auto_detected": True,
                "assignment_ids": [assignment.assignment_id for assignment in assignments],
                "evidence_count": len(assignments),
            }

    @staticmethod
    def _extract_axon_dac_unit_hint(reader: object, dac_idx: int = 0) -> str:
        """Read raw DAC unit string from ``reader._axon_info`` (handling both real AxonRawIO and test mocks)."""
        axon_info = getattr(reader, "_axon_info", None)
        if not isinstance(axon_info, dict):
            return ""
        dac_list = axon_info.get("listDACInfo") or axon_info.get("DACSection") or []
        if isinstance(dac_list, (list, tuple)) and dac_list:
            ordered = (
                [dac_list[dac_idx]] + [e for i, e in enumerate(dac_list) if i != dac_idx]
                if 0 <= dac_idx < len(dac_list)
                else list(dac_list)
            )
            for dac_entry in ordered:
                if isinstance(dac_entry, dict):
                    raw_u = dac_entry.get("DACChUnits")
                    if raw_u is None:
                        raw_u = dac_entry.get("sDACChannelUnits", b"")
                    u_txt = (
                        raw_u.decode("utf-8", "ignore").strip()
                        if isinstance(raw_u, bytes)
                        else str(raw_u or "").strip()
                    )
                    if u_txt:
                        return u_txt
        return ""

    @classmethod
    def _detect_dac_command_units(
        cls, reader: object, created_channels: List[Channel], raw_unit_override: str = ""
    ) -> Tuple[List[Channel], str]:
        """Resolve target recording channel(s) and canonical command units ('pA' vs 'mV') for DAC protocols."""
        current_unit_set = {
            "pa",
            "na",
            "ua",
            "ma",
            "a",
            "amp",
            "amps",
            "picoampere",
            "picoamperes",
            "nanoampere",
            "nanoamperes",
            "microampere",
            "microamperes",
            "milliampere",
            "milliamperes",
            "ampere",
            "amperes",
        }
        voltage_unit_set = {
            "mv",
            "v",
            "uv",
            "nv",
            "millivolt",
            "millivolts",
            "volt",
            "volts",
            "microvolt",
            "microvolts",
            "nanovolt",
            "nanovolts",
        }
        current_chs = [
            ch
            for ch in created_channels
            if ch.units.strip().replace("\u00b5", "u").replace("\u03bc", "u").lower() in current_unit_set
        ]
        voltage_chs = [
            ch
            for ch in created_channels
            if ch.units.strip().replace("\u00b5", "u").replace("\u03bc", "u").lower() in voltage_unit_set
        ]

        dac_unit_hint = (
            (raw_unit_override or cls._extract_axon_dac_unit_hint(reader))
            .strip()
            .replace("\u00b5", "u")
            .replace("\u03bc", "u")
            .lower()
        )
        axon_info = getattr(reader, "_axon_info", None)
        if isinstance(axon_info, dict) and not dac_unit_hint:
            proto_sec = axon_info.get("ProtocolSection") or axon_info.get("protocol")
            if isinstance(proto_sec, dict) and "nExperimentType" in proto_sec:
                # Axon ABF: nExperimentType == 0 is Voltage-Clamp (DAC in mV), 1 is Current-Clamp (DAC in pA)
                exp_type = proto_sec.get("nExperimentType")
                if exp_type == 0 and current_chs:
                    return current_chs, "mV"
                if exp_type == 1 and voltage_chs:
                    return voltage_chs, "pA"

        if dac_unit_hint in voltage_unit_set and current_chs:
            return current_chs, "mV"
        if dac_unit_hint in current_unit_set and voltage_chs:
            return voltage_chs, "pA"

        # Fallback: inspect the primary (first electrical) recorded channel's clamp domain
        if created_channels:
            first_u = created_channels[0].units.strip().replace("\u00b5", "u").replace("\u03bc", "u").lower()
            if first_u in current_unit_set and current_chs:
                return current_chs, "mV"
        if voltage_chs:
            return voltage_chs, "pA"
        if current_chs:
            return current_chs, "mV"
        return created_channels[:1], "pA"

    def _populate_command_signals(
        self,
        reader: object,
        created_channels: List[Channel],
        recording: Recording,
        lazy: bool,
    ) -> None:
        """Populate channel.current_data_trials from ABF read_raw_protocol() in both eager and lazy modes."""
        _ = lazy  # Command waveforms and epoch tables are lightweight and populated identically in lazy mode

        if not created_channels:
            return

        command_trials: List[np.ndarray] = []
        command_channel_ids: List[str] = []
        if hasattr(reader, "read_raw_protocol"):
            try:
                raw_proto = reader.read_raw_protocol()  # type: ignore[attr-defined]
                sigs_by_seg, _sig_names, sig_units = self._unpack_raw_protocol_output(raw_proto)
                raw_trials, dac_idx = self._extract_protocol_trials_with_dac(sigs_by_seg)
                raw_dac_u = (
                    sig_units[dac_idx]
                    if dac_idx < len(sig_units)
                    else self._extract_axon_dac_unit_hint(reader, dac_idx=dac_idx)
                )
                target_chs, cmd_units = self._detect_dac_command_units(
                    reader, created_channels, raw_unit_override=raw_dac_u
                )
                if raw_trials and target_chs:
                    command_trials, cmd_units = self._rescale_dac_waveform_units(raw_trials, raw_dac_u, cmd_units)
                    for ch in target_chs:
                        ch.current_data_trials = [arr.copy() for arr in command_trials]
                        ch.current_units = cmd_units
                    command_channel_ids = [channel.id for channel in target_chs]
                    log.debug(
                        "_populate_command_signals: stored %d trial(s) (%s) on %d channel(s).",
                        len(command_trials),
                        cmd_units,
                        len(target_chs),
                    )
            except Exception as exc:
                log.debug("read_raw_protocol() failed (non-fatal): %s", exc)

        self._cache_abf_epochs(reader, recording)
        self._extract_abf_clamp_telemetry(reader, created_channels, recording)
        self._import_recorded_protocol_evidence(
            recording,
            created_channels,
            command_trials,
            command_channel_ids,
        )

    def _pyabf_to_neo_block(self, filepath: Path) -> Tuple[neo.Block, object]:
        """Convert a pyabf ABF file to a neo Block for downstream processing.

        Imports pyabf locally and maps sweeps/channels into a proper
        ``neo.Block`` so that the standard ``read_recording`` downstream
        pipeline (unit rescaling, NeoSourceHandle, channel naming, etc.)
        processes the data identically to any other neo-supported format.

        Args:
            filepath: Path to the .abf file.

        Returns:
            A tuple ``(block, fake_reader)`` where *block* is a populated
            :class:`neo.Block` and *fake_reader* is a minimal object whose
            ``header`` attribute satisfies ``_discover_channels_from_header``.

        Raises:
            ImportError: If the ``pyabf`` package is not installed.
            Exception: If pyabf fails to read or parse the file.
        """
        import pyabf  # type: ignore[import-untyped]  # raises ImportError when not installed
        import quantities as pq  # bundled with neo

        # ABF unit fields are stored as 8-byte strings; recording software sometimes
        # saves only the SI prefix character ('p', 'n', 'm', …) without the base unit
        # letter ('A' or 'V').  Map such truncated strings to the correct quantities
        # unit.  Full strings like "pA" / "mV" are handled by the getattr() fallback.
        _ABF_PREFIX_UNITS: Dict[str, object] = {
            "pA": pq.pA,
            "nA": pq.nA,
            "uA": pq.uA,
            "mA": pq.mA,
            "A": pq.A,
            "mV": pq.mV,
            "V": pq.V,
            # Truncated prefix-only strings (e.g. 'p' instead of 'pA')
            # In patch-clamp ABF files:
            #   'p' = pico  → picoampere  (standard whole-cell / loose-patch current)
            #   'n' = nano  → nanoampere
            #   'u' = micro → microampere
            #   'm' = milli → millivolt   (voltage is far more common than milliampere)
            "p": pq.pA,
            "n": pq.nA,
            "u": pq.uA,
            "m": pq.mV,
        }

        def _resolve_units(units_str: str) -> object:
            """Return a quantities unit for *units_str*, with ABF truncation handling."""
            if units_str in _ABF_PREFIX_UNITS:
                return _ABF_PREFIX_UNITS[units_str]
            u = getattr(pq, units_str, None)
            if u is not None and hasattr(u, "dimensionality"):
                return u
            return pq.dimensionless

        abf = pyabf.ABF(str(filepath))
        num_channels: int = int(abf.channelCount)
        sampling_rate_hz: float = float(abf.dataRate)
        adc_names: List[str] = list(abf.adcNames) if hasattr(abf, "adcNames") else []

        def _resolve_units_for_channel(units_str: str, ch_name: str) -> object:
            """Resolve ABF unit string, disambiguating 1-character truncated prefixes ('u', 'm') with a warning."""
            clean_u = units_str.strip()
            if clean_u in ("p", "n", "u", "m"):
                low_name = ch_name.lower()
                if clean_u == "u" and any(tok in low_name for tok in ("v", "lfp", "eeg", "ecog", "field")):
                    inferred = pq.uV
                elif clean_u == "m" and any(tok in low_name for tok in ("i_", "im", "curr", "amp")):
                    inferred = pq.mA
                else:
                    inferred = _ABF_PREFIX_UNITS[clean_u]
                log.warning(
                    "ABF file '%s' channel '%s' has truncated 1-char unit '%s'; inferred '%s'.",
                    filepath.name,
                    ch_name,
                    clean_u,
                    inferred.dimensionality.string,
                )
                return inferred
            return _resolve_units(clean_u)

        log.warning(
            "neo AxonIO failed for '%s'; building neo Block via pyabf rescue " "(%d sweep(s), %d channel(s)).",
            filepath.name,
            len(abf.sweepList),
            num_channels,
        )

        block = neo.Block(name=filepath.stem)
        if getattr(abf, "abfDateTime", None) is not None:
            block.rec_datetime = abf.abfDateTime
        if getattr(abf, "protocol", None):
            block.annotate(protocol=str(abf.protocol))

        sweep_times = getattr(abf, "sweepTimesSec", None)
        dac_sigs_by_seg: List[List[np.ndarray]] = []
        dac_unit_detected = ""
        dac_name_detected = "Cmd 0"
        dac_names = list(getattr(abf, "dacNames", []) or [])
        dac_units = list(getattr(abf, "dacUnits", []) or [])
        if dac_names:
            dac_name_detected = str(dac_names[0] or "Cmd 0")
        if dac_units:
            dac_unit_detected = str(dac_units[0] or "")

        for sweep_idx in abf.sweepList:  # type: ignore[attr-defined]
            seg = neo.Segment(name=f"sweep_{sweep_idx}", index=sweep_idx)
            sw_t0 = (
                float(sweep_times[sweep_idx])
                if (sweep_times is not None and 0 <= int(sweep_idx) < len(sweep_times))
                else 0.0
            )
            captured_cmd: Optional[np.ndarray] = None
            for ch_idx in range(num_channels):
                try:
                    abf.setSweep(sweep_idx, channel=ch_idx)  # type: ignore[attr-defined]
                    raw_data = np.asarray(abf.sweepY, dtype=np.float64)  # type: ignore[attr-defined]
                    if ch_idx == 0 and hasattr(abf, "sweepC"):
                        try:
                            cmd_arr = np.asarray(abf.sweepC, dtype=np.float64).ravel()
                            if cmd_arr.size > 0:
                                captured_cmd = cmd_arr
                                if not dac_unit_detected and hasattr(abf, "sweepUnitsC"):
                                    dac_unit_detected = str(abf.sweepUnitsC or "")
                        except Exception:
                            captured_cmd = None
                    units_str = str(abf.sweepUnitsY) if hasattr(abf, "sweepUnitsY") else ""  # type: ignore
                    ch_name = adc_names[ch_idx] if ch_idx < len(adc_names) else f"ch{ch_idx}"
                    sig_units = _resolve_units_for_channel(units_str, ch_name)
                    ch_id = str(ch_idx)
                    signal = neo.AnalogSignal(
                        raw_data * sig_units,
                        sampling_rate=sampling_rate_hz * pq.Hz,
                        name=ch_name,
                        t_start=sw_t0 * pq.s,
                    )
                    signal.annotate(channel_id=ch_id, channel_names=[ch_name], channel_ids=[ch_id])
                    seg.analogsignals.append(signal)
                except Exception as exc:
                    log.warning(
                        "pyabf neo-block: sweep %d channel %d failed for '%s': %s",
                        sweep_idx,
                        ch_idx,
                        filepath.name,
                        exc,
                    )
            if captured_cmd is not None:
                dac_sigs_by_seg.append([captured_cmd])
            block.segments.append(seg)

        block.create_relationship()

        # Build header signal_channels list so _discover_channels_from_header
        # can populate channel names without falling back to late-discovery.
        header_channels = [
            {"id": str(i), "name": adc_names[i] if i < len(adc_names) else f"ch{i}"} for i in range(num_channels)
        ]
        has_pyabf_dac = len(dac_sigs_by_seg) == len(block.segments) and len(dac_sigs_by_seg) > 0

        class _PyABFFakeReader:
            """Minimal reader shim that satisfies the downstream header and DAC protocol interfaces."""

            header: Dict = {"signal_channels": header_channels}

            @staticmethod
            def read_raw_protocol():
                if not has_pyabf_dac:
                    return [], [], []
                return dac_sigs_by_seg, [dac_name_detected], [dac_unit_detected]

        return block, _PyABFFakeReader()

    def get_file_protocols(self, filepath: Path) -> List[str]:
        """
        Scans a file and returns a list of unique protocol names found inside it.
        If the file format does not support nesting or contains only one protocol,
        an empty list is returned.
        """
        filepath = Path(filepath)
        protocols = []

        try:
            if is_heka_patchmaster_file(filepath):
                return list_heka_protocols(filepath)

            # Check for NWBv1 epochs or multi-protocol NWB 2.x tables first
            if filepath.suffix.lower() == ".nwb":
                import h5py

                with h5py.File(str(filepath), "r") as f:
                    if "epochs" in f:
                        ep_group = f["epochs"]
                        for ep_name in ep_group:
                            if "description" in ep_group[ep_name]:
                                desc = ep_group[ep_name]["description"][()]
                                desc_str = desc.decode("utf-8") if isinstance(desc, bytes) else str(desc)
                                if "Stimulus was " in desc_str:
                                    # Extract "Short Square" from "Stimulus was Short Square, 400 pa"
                                    proto_part = desc_str.split("Stimulus was ")[1]
                                    proto_name = proto_part.split(",")[0].strip()
                                    if proto_name and proto_name not in protocols:
                                        protocols.append(proto_name)

                        if protocols:
                            return protocols

                nwb2_protos = list_nwb2_protocols(filepath)
                if nwb2_protos:
                    return nwb2_protos

            # Generic Neo approach
            io_class = self._get_neo_io_class(filepath)
            reader = io_class(filename=str(filepath))
            try:
                # read() returns a list of blocks
                blocks = reader.read(lazy=True)
                for block in blocks:
                    if block.name and block.name not in protocols:
                        protocols.append(block.name)
            finally:
                self._safe_close_reader(reader)

            # If there's only one block, we don't consider it "nested"
            if len(protocols) <= 1:
                return []

        except Exception as e:
            log.debug(f"Could not extract protocols for {filepath.name}: {e}")

        return protocols

    def _allen_nwb_rescue(  # noqa: C901
        self, filepath: Path, protocol: Optional[str] = None
    ) -> Tuple[neo.Block, object]:
        """Convert an old Allen SDK NWBv1 file to a neo Block using raw h5py.

        PyNWB strictly enforces NWBv2 schemas and throws a TypeError for NWBv1.
        This fallback bypasses PyNWB entirely and extracts the sweeps directly
        from the HDF5 structure.
        """
        import h5py
        import quantities as pq

        if not self.__class__._has_warned_nwbv1:
            log.warning("Old NWB file detected. Using patch to show data, some metadata features might be missing.")
            self.__class__._has_warned_nwbv1 = True

        block = neo.Block(name=filepath.stem)
        has_current = False

        with h5py.File(str(filepath), "r") as f:
            if "acquisition/timeseries" not in f:
                raise ValueError("NWBv1 fallback failed: 'acquisition/timeseries' group not found.")

            acq_group = f["acquisition/timeseries"]
            stim_group = f.get("stimulus/presentation")

            sweep_names = list(acq_group.keys())

            primary_ch_label = "Response"
            stim_ch_label = "Stimulus"
            for seg_ord, sweep_name in enumerate(sweep_names):
                acq_sweep = acq_group[sweep_name]

                # Check if this sweep belongs to the requested protocol
                if protocol is not None and "epochs" in f:
                    # Match sweep_name (e.g. Sweep_10) to epoch name (e.g. Experiment_10)
                    epoch_name = sweep_name.replace("Sweep_", "Experiment_")
                    if epoch_name in f["epochs"]:
                        desc = f["epochs"][epoch_name].get("description", None)
                        if desc is not None:
                            desc_val = desc[()]
                            desc_str = desc_val.decode("utf-8") if isinstance(desc_val, bytes) else str(desc_val)
                            search_str = f"Stimulus was {protocol}"
                            if search_str not in desc_str:
                                continue  # Skip this sweep, it doesn't match the protocol
                    else:
                        continue  # If requested protocol, but sweep has no epoch, skip it.

                if "data" not in acq_sweep:
                    continue

                # Extract acquired primary signal applying HDF5 conversion and offset attributes
                acq_ds = acq_sweep["data"]
                v_conv = float(acq_ds.attrs.get("conversion", 1.0) or 1.0)
                v_off = float(acq_ds.attrs.get("offset", 0.0) or 0.0)
                v_data = np.asarray(acq_ds[:], dtype=np.float64) * v_conv + v_off
                v_rate = self._resolve_nwbv1_sweep_rate(acq_sweep, filepath.name, sweep_name)
                v_unit = self._normalize_nwb_unit(acq_ds.attrs.get("unit", "V"), "V")
                is_primary_current = v_unit.lower() in ("a", "ma", "ua", "na", "pa")
                primary_ch_label = "Current" if is_primary_current else "Voltage"

                try:
                    sweep_idx = int(sweep_name.rsplit("_", 1)[-1]) if "_" in sweep_name else seg_ord
                except ValueError:
                    sweep_idx = seg_ord
                seg = neo.Segment(name=sweep_name, index=sweep_idx)

                pq_nv = getattr(pq, "nV", getattr(pq, "nanovolt", 1e-9 * pq.V))
                v_pq = pq_nv if v_unit == "nV" else getattr(pq, v_unit, pq.V)
                v_sig = neo.AnalogSignal(
                    v_data * v_pq,
                    sampling_rate=float(v_rate) * pq.Hz,
                    name=primary_ch_label,
                    t_start=0.0 * pq.s,
                )
                v_sig.annotate(channel_id="0", channel_names=[primary_ch_label], channel_ids=["0"])
                seg.analogsignals.append(v_sig)

                # Extract companion stimulus series (if available), applying conversion and offset
                if stim_group and sweep_name in stim_group:
                    stim_sweep = stim_group[sweep_name]
                    if "data" in stim_sweep:
                        has_current = True
                        stim_ds = stim_sweep["data"]
                        i_conv = float(stim_ds.attrs.get("conversion", 1.0) or 1.0)
                        i_off = float(stim_ds.attrs.get("offset", 0.0) or 0.0)
                        i_data = np.asarray(stim_ds[:], dtype=np.float64) * i_conv + i_off
                        i_rate = self._resolve_nwbv1_sweep_rate(stim_sweep, filepath.name, sweep_name)
                        i_unit = self._normalize_nwb_unit(stim_ds.attrs.get("unit", "A"), "A")
                        is_stim_current = i_unit.lower() in ("a", "ma", "ua", "na", "pa")
                        stim_ch_label = (
                            ("Stimulus_Current" if is_primary_current else "Current")
                            if is_stim_current
                            else ("Voltage" if is_primary_current else "Stimulus_Voltage")
                        )

                        i_pq = pq_nv if i_unit == "nV" else getattr(pq, i_unit, pq.A)
                        i_sig = neo.AnalogSignal(
                            i_data * i_pq,
                            sampling_rate=float(i_rate) * pq.Hz,
                            name=stim_ch_label,
                            t_start=0.0 * pq.s,
                        )
                        i_sig.annotate(channel_id="1", channel_names=[stim_ch_label], channel_ids=["1"])
                        seg.analogsignals.append(i_sig)

                block.segments.append(seg)

        block.create_relationship()

        header_channels = [{"id": "0", "name": primary_ch_label}]
        if has_current:
            header_channels.append({"id": "1", "name": stim_ch_label})

        class _NwbFakeReader:
            header: Dict = {"signal_channels": header_channels}

        return block, _NwbFakeReader()

    @staticmethod
    def _resolve_nwbv1_sweep_rate(h5_sweep: Any, filename: str, sweep_name: str) -> float:
        """Resolve sampling rate from NWBv1 starting_time.rate or timestamps array before fallback."""
        if "starting_time" in h5_sweep and "rate" in h5_sweep["starting_time"].attrs:
            rate = float(h5_sweep["starting_time"].attrs["rate"])
            if rate > 0:
                return rate
        if "timestamps" in h5_sweep:
            ts = np.asarray(h5_sweep["timestamps"][: min(2048, len(h5_sweep["timestamps"]))], dtype=np.float64).ravel()
            if ts.size >= 2:
                med_dt = float(np.median(np.diff(ts)))
                if med_dt > 0:
                    return round(1.0 / med_dt, 6)
        log.warning(
            "NWBv1 file '%s' sweep '%s' lacks starting_time.rate and timestamps; defaulting to 200000.0 Hz.",
            filename,
            sweep_name,
        )
        return 200000.0

    @staticmethod
    def _split_tabular_line(line: str, delimiter: Optional[str]) -> List[str]:
        """Split one non-comment tabular row according to *delimiter* (None = whitespace)."""
        if delimiter is None:
            return [tok.strip() for tok in line.strip().split() if tok.strip()]
        return [tok.strip().strip('"').strip("'") for tok in line.split(delimiter)]

    @classmethod
    def _parse_column_header_unit(cls, raw_header: str, fallback_unit: str) -> Tuple[str, str]:
        """Extract ``(channel_name, normalized_unit)`` from headers such as ``'ROI_1 (dF/F)'`` or ``'Vm [mV]'``."""
        text = raw_header.strip()
        match = re.match(r"^(.*?)\s*[\(\[]([^\)\]]+)[\)\]]\s*$", text)
        if match:
            base_name = match.group(1).strip() or text
            unit_part = cls._normalize_signal_unit_label(match.group(2), fallback_unit)
            return base_name, unit_part
        suffix_match = re.match(r"^(.*?)_(mV|V|uV|nV|pA|nA|uA|mA|A|dF/F|dff)$", text, flags=re.IGNORECASE)
        if suffix_match and suffix_match.group(1).strip():
            return suffix_match.group(1).strip(), cls._normalize_signal_unit_label(suffix_match.group(2), fallback_unit)
        return (text or "ch"), fallback_unit

    def _tabular_text_to_neo_block(self, filepath: Path) -> Optional[Tuple[neo.Block, object]]:  # noqa: C901
        """Parse a uniform 1-D tabular ``.csv`` / ``.tsv`` (or headered ``.asc`` / ``.txt``) file into a ``neo.Block``.

        Supports comment metadata lines (``# sampling_rate=20``, ``# units=dF/F``),
        optional column header rows with embedded units (``time_s, ROI_1 (dF/F), ROI_2 (%)``),
        optional multi-sweep ``sweep`` / ``trial`` grouping columns, and uniform sampling validation.
        Returns ``None`` only for headerless single-column ``.asc`` / ``.txt`` files without ``#`` metadata
        so Neo's ``AsciiSignalIO`` fallback remains intact.
        """
        import quantities as pq

        ext = filepath.suffix.lower()
        raw_text = filepath.read_text(encoding="utf-8-sig", errors="replace")
        comment_meta: Dict[str, str] = {}
        data_lines: List[str] = []
        for raw_line in raw_text.splitlines():
            stripped = raw_line.strip()
            if not stripped:
                continue
            if stripped.startswith("#"):
                body = stripped.lstrip("#").strip()
                for sep in ("=", ":"):
                    if sep in body:
                        k_raw, v_raw = body.split(sep, 1)
                        comment_meta[k_raw.strip().lower()] = v_raw.strip()
                        break
                continue
            data_lines.append(stripped)

        if not data_lines:
            raise FileReadError(f"Tabular trace file '{filepath.name}' contains no data rows.")

        first_line = data_lines[0]
        if ext == ".tsv" or "\t" in first_line:
            delimiter: Optional[str] = "\t"
        elif "," in first_line:
            delimiter = ","
        elif ";" in first_line:
            delimiter = ";"
        elif ext == ".csv":
            delimiter = ","
        else:
            delimiter = None

        first_tokens = self._split_tabular_line(first_line, delimiter)
        has_header = False
        for tok in first_tokens:
            try:
                float(tok)
            except ValueError:
                has_header = True
                break

        if ext in (".asc", ".txt") and not has_header and not comment_meta and len(first_tokens) <= 1:
            return None

        headers = first_tokens if has_header else [f"col_{i}" for i in range(len(first_tokens))]
        numeric_lines = data_lines[1:] if has_header else data_lines
        if not numeric_lines:
            raise FileReadError(f"Tabular trace file '{filepath.name}' has a header row but no numeric samples.")

        n_cols = len(headers)
        mat: Optional[np.ndarray] = None
        try:
            clean_buf = io.StringIO("\n".join(line.replace('"', "").replace("'", "") for line in numeric_lines))
            fast_mat = np.loadtxt(clean_buf, delimiter=delimiter, dtype=np.float64, ndmin=2)
            if fast_mat.ndim == 2 and fast_mat.shape[1] == n_cols:
                mat = fast_mat
        except ValueError:
            mat = None

        if mat is None:
            rows_list: List[List[float]] = []
            for line_idx, line_str in enumerate(numeric_lines):
                toks = self._split_tabular_line(line_str, delimiter)
                if len(toks) != n_cols:
                    raise FileReadError(
                        f"Inconsistent column count in '{filepath.name}' at data row {line_idx + 1} "
                        f"(expected {n_cols}, got {len(toks)})."
                    )
                try:
                    rows_list.append([float(x) for x in toks])
                except ValueError as exc:
                    msg = f"Non-numeric value in '{filepath.name}' at data row {line_idx + 1}: {exc}"
                    raise FileReadError(msg) from exc
            mat = np.asarray(rows_list, dtype=np.float64)

        if mat.ndim != 2 or mat.shape[0] < 2:
            raise FileReadError(f"Tabular trace file '{filepath.name}' requires at least 2 sample rows.")

        meta_fs: Optional[float] = None
        for fs_key in ("sampling_rate", "sampling_rate_hz", "fs", "rate", "rate_hz"):
            if fs_key in comment_meta:
                meta_fs = float(comment_meta[fs_key])
                break
        if meta_fs is None:
            for khz_key in ("sampling_rate_khz", "fs_khz"):
                if khz_key in comment_meta:
                    meta_fs = float(comment_meta[khz_key]) * 1000.0
                    break
        if meta_fs is None:
            if "dt_ms" in comment_meta and float(comment_meta["dt_ms"]) > 0:
                meta_fs = 1000.0 / float(comment_meta["dt_ms"])
            elif "dt" in comment_meta and float(comment_meta["dt"]) > 0:
                meta_fs = 1.0 / float(comment_meta["dt"])
            elif "dt_s" in comment_meta and float(comment_meta["dt_s"]) > 0:
                meta_fs = 1.0 / float(comment_meta["dt_s"])

        meta_t_start = float(comment_meta.get("t_start", comment_meta.get("t_start_s", "0.0")) or 0.0)
        raw_units_meta = comment_meta.get("units", comment_meta.get("unit", ""))
        unit_list_meta = [u.strip() for u in raw_units_meta.split(",") if u.strip()] if raw_units_meta else []

        sweep_col: Optional[int] = None
        time_col: Optional[int] = None
        time_scale = 1.0
        if has_header:
            for idx_c, h_raw in enumerate(headers):
                h_clean = h_raw.strip().lower()
                if sweep_col is None and h_clean in (
                    "sweep",
                    "trial",
                    "trial_index",
                    "sweep_index",
                    "episode",
                    "segment",
                ):
                    sweep_col = idx_c
                    continue
                if time_col is None:
                    if h_clean in ("time_ms", "t_ms", "time (ms)", "time [ms]", "t (ms)", "t [ms]"):
                        time_col = idx_c
                        time_scale = 1e-3
                    elif h_clean in (
                        "time",
                        "time_s",
                        "time_sec",
                        "time (s)",
                        "time [s]",
                        "t",
                        "t_s",
                        "t (s)",
                        "t [s]",
                        "timestamp",
                        "timestamps",
                    ):
                        time_col = idx_c
                        time_scale = 1.0
        elif meta_fs is None and n_cols >= 2:
            col0 = mat[:, 0]
            diffs0 = np.diff(col0)
            med_dt0 = float(np.median(diffs0))
            if med_dt0 > 0 and float(np.max(np.abs(diffs0 - med_dt0))) <= max(0.02 * med_dt0, 1e-9):
                time_col = 0
                time_scale = 1.0

        sig_cols = [c for c in range(n_cols) if c not in (sweep_col, time_col)]
        if not sig_cols:
            raise FileReadError(f"Tabular trace file '{filepath.name}' contains no signal columns.")

        if time_col is None and meta_fs is None:
            raise FileReadError(
                f"Tabular trace '{filepath.name}' requires either a uniform time column or "
                f"a '# sampling_rate=<Hz>' header comment."
            )

        if sweep_col is not None:
            sweep_ids_raw = mat[:, sweep_col]
            seen_sweeps: List[float] = []
            for val in sweep_ids_raw.tolist():
                if val not in seen_sweeps:
                    seen_sweeps.append(val)
            sweep_slices = [mat[sweep_ids_raw == sw_val] for sw_val in seen_sweeps]
        else:
            sweep_slices = [mat]

        ch_specs: List[Tuple[int, str, str, str]] = []
        for sig_ord, col_i in enumerate(sig_cols):
            fallback_u = (
                unit_list_meta[sig_ord]
                if sig_ord < len(unit_list_meta)
                else (unit_list_meta[0] if len(unit_list_meta) == 1 else "a.u.")
            )
            fallback_u = self._normalize_signal_unit_label(fallback_u, "a.u.")
            if has_header:
                ch_name, ch_unit = self._parse_column_header_unit(headers[col_i], fallback_u)
            else:
                ch_name, ch_unit = f"ch_{sig_ord}", fallback_u
            ch_specs.append((col_i, str(sig_ord), ch_name, ch_unit))

        pq_nv = getattr(pq, "nV", getattr(pq, "nanovolt", 1e-9 * pq.V))
        pq_unit_lookup = {
            "V": pq.V,
            "mV": pq.mV,
            "uV": pq.uV,
            "nV": pq_nv,
            "A": pq.A,
            "mA": pq.mA,
            "uA": pq.uA,
            "nA": pq.nA,
            "pA": pq.pA,
        }

        block = neo.Block(name=filepath.stem)
        for sw_idx, sw_mat in enumerate(sweep_slices):
            if sw_mat.shape[0] < 2:
                raise FileReadError(f"Sweep {sw_idx} in '{filepath.name}' has fewer than 2 samples.")
            if time_col is not None:
                t_vec = sw_mat[:, time_col] * time_scale
                dts = np.diff(t_vec)
                med_dt = float(np.median(dts))
                if med_dt <= 0 or float(np.max(np.abs(dts - med_dt))) > max(0.02 * med_dt, 1e-9):
                    raise FileReadError(
                        f"Tabular trace '{filepath.name}' (sweep {sw_idx}) has non-uniform or non-monotonic timestamps."
                    )
                fs_hz = round(1.0 / med_dt, 6)
                t0_s = float(t_vec[0])
            else:
                fs_hz = float(meta_fs)  # type: ignore[arg-type]
                t0_s = meta_t_start

            seg = neo.Segment(name=f"sweep_{sw_idx}", index=sw_idx)
            for col_i, ch_id, ch_name, ch_unit in ch_specs:
                col_vals = np.asarray(sw_mat[:, col_i], dtype=np.float64)
                pq_u = pq_unit_lookup.get(ch_unit, pq.dimensionless)
                sig = neo.AnalogSignal(
                    col_vals * pq_u,
                    sampling_rate=fs_hz * pq.Hz,
                    t_start=t0_s * pq.s,
                    name=ch_name,
                )
                ann_kw: Dict[str, object] = {"channel_id": ch_id, "channel_names": [ch_name], "channel_ids": [ch_id]}
                if pq_u == pq.dimensionless:
                    ann_kw["raw_unit"] = ch_unit
                sig.annotate(**ann_kw)
                seg.analogsignals.append(sig)
            block.segments.append(seg)

        block.create_relationship()
        header_channels = [{"id": ch_id, "name": ch_name} for _, ch_id, ch_name, _ in ch_specs]

        class _TabularFakeReader:
            header: Dict = {"signal_channels": header_channels}

        return block, _TabularFakeReader()

    def _augment_nwb_optical_and_generic_series(  # noqa: C901
        self,
        filepath: Path,
        block: neo.Block,
        reader: object,
    ) -> None:
        """Preserve non-electrical NWB ``TimeSeries`` units and load 1-D/ROI ``ophys`` traces skipped by ``NWBIO``."""
        try:
            import h5py
            import quantities as pq
        except ImportError:
            return

        try:
            with h5py.File(str(filepath), "r") as f:
                acq_grp = f.get("acquisition")
                loaded_names = set()
                for seg in block.segments:
                    for sig in seg.analogsignals:
                        s_name = self._decode_annotation_text(getattr(sig, "name", ""))
                        if s_name:
                            loaded_names.add(s_name)
                        if acq_grp is not None and s_name in acq_grp and "data" in acq_grp[s_name]:
                            raw_u = acq_grp[s_name]["data"].attrs.get("unit")
                            norm_u = self._normalize_signal_unit_label(raw_u, "")
                            if norm_u and not self._is_electrical_unit(norm_u):
                                sig.annotate(raw_unit=norm_u)

                candidate_series: List[Tuple[str, object]] = []

                def _collect_series(h5_group: object, prefix: str = "", allow_patch: bool = False) -> None:
                    if not isinstance(h5_group, h5py.Group):
                        return
                    nd_type = self._decode_annotation_text(
                        h5_group.attrs.get("neurodata_type", h5_group.attrs.get("NWBDataInterface", ""))
                    )
                    allowed_types = {
                        "RoiResponseSeries",
                        "TimeSeries",
                        "FiberPhotometryResponseSeries",
                        "",
                    }
                    if allow_patch:
                        allowed_types |= {
                            "PatchClampSeries",
                            "CurrentClampSeries",
                            "VoltageClampSeries",
                            "PatchClampStimulusSeries",
                            "CurrentClampStimulusSeries",
                            "VoltageClampStimulusSeries",
                        }
                    if "data" in h5_group and isinstance(h5_group["data"], h5py.Dataset):
                        ds_shape = h5_group["data"].shape
                        if len(ds_shape) in (1, 2) and nd_type in allowed_types:
                            candidate_series.append((prefix or h5_group.name.rsplit("/", 1)[-1], h5_group))
                        return
                    for sub_name, sub_obj in h5_group.items():
                        if isinstance(sub_obj, h5py.Group):
                            _collect_series(sub_obj, sub_name, allow_patch=allow_patch)

                is_full_rescue = len(loaded_names) == 0
                if isinstance(acq_grp, h5py.Group):
                    for acq_name, acq_sub in acq_grp.items():
                        if acq_name not in loaded_names and isinstance(acq_sub, h5py.Group):
                            if is_full_rescue or "timestamps" in acq_sub:
                                _collect_series(acq_sub, acq_name, allow_patch=True)

                stim_pres = f.get("stimulus/presentation")
                if is_full_rescue and isinstance(stim_pres, h5py.Group):
                    for st_name, st_sub in stim_pres.items():
                        if st_name not in loaded_names and isinstance(st_sub, h5py.Group):
                            _collect_series(st_sub, st_name, allow_patch=True)

                proc_grp = f.get("processing")
                if isinstance(proc_grp, h5py.Group):
                    for mod_name, mod_grp in proc_grp.items():
                        if mod_name in ("analysis", "preprocessing"):
                            continue
                        _collect_series(mod_grp)

                if not candidate_series:
                    return

                if not block.segments:
                    block.segments.append(neo.Segment(name="segment_0", index=0))
                seg0 = block.segments[0]
                next_id = sum((int(s.shape[1]) if len(getattr(s, "shape", ())) > 1 else 1) for s in seg0.analogsignals)
                hdr_list = (
                    list(reader.header.get("signal_channels", []))
                    if hasattr(reader, "header") and isinstance(getattr(reader, "header", None), dict)
                    else None
                )

                for series_name, s_grp in candidate_series:
                    if series_name in loaded_names:
                        continue
                    ds_opt = s_grp["data"]
                    opt_conv = float(ds_opt.attrs.get("conversion", 1.0) or 1.0)
                    opt_off = float(ds_opt.attrs.get("offset", 0.0) or 0.0)
                    raw_arr = np.asarray(ds_opt[:], dtype=np.float64) * opt_conv + opt_off
                    if raw_arr.ndim == 1:
                        raw_arr = raw_arr[:, None]
                    if raw_arr.ndim != 2 or raw_arr.shape[0] < 2:
                        continue

                    fs_val: Optional[float] = None
                    t0_val = 0.0
                    jitter_pct: Optional[float] = None
                    if "starting_time" in s_grp and "rate" in s_grp["starting_time"].attrs:
                        fs_val = float(s_grp["starting_time"].attrs["rate"])
                        t0_val = float(s_grp["starting_time"][()])
                    elif "timestamps" in s_grp:
                        fs_val, t0_val, raw_arr, jitter_pct = resolve_or_resample_timestamps(
                            s_grp["timestamps"][:], raw_arr, series_name
                        )
                    if fs_val is None or fs_val <= 0:
                        continue

                    n_rois = int(raw_arr.shape[1])
                    raw_unit_attr = s_grp["data"].attrs.get("unit")
                    unit_lbl = self._normalize_signal_unit_label(raw_unit_attr, "dF/F")
                    ch_names = [series_name] if n_rois == 1 else [f"{series_name}_ROI_{j}" for j in range(n_rois)]
                    ch_ids = [str(next_id + j) for j in range(n_rois)]
                    next_id += n_rois

                    pq_unit = pq.dimensionless
                    ann_extra: Dict[str, Any] = {"channel_names": ch_names, "channel_ids": ch_ids}
                    if self._is_electrical_unit(unit_lbl):
                        pq_nv = getattr(pq, "nV", getattr(pq, "nanovolt", 1e-9 * pq.V))
                        norm_e = self._normalize_nwb_unit(raw_unit_attr, unit_lbl)
                        pq_unit = pq_nv if norm_e == "nV" else getattr(pq, norm_e, pq.dimensionless)
                    if pq_unit == pq.dimensionless:
                        ann_extra["raw_unit"] = unit_lbl
                    if jitter_pct is not None:
                        ann_extra["resampled_irregular_timestamps"] = True
                        ann_extra["timestamp_max_jitter_pct"] = jitter_pct

                    sig = neo.AnalogSignal(
                        raw_arr * pq_unit,
                        sampling_rate=fs_val * pq.Hz,
                        t_start=t0_val * pq.s,
                        name=series_name,
                    )
                    sig.annotate(**ann_extra)
                    seg0.analogsignals.append(sig)
                    loaded_names.add(series_name)
                    if hdr_list is not None:
                        for cid, cname in zip(ch_ids, ch_names):
                            hdr_list.append({"id": cid, "name": cname})

                if hdr_list is not None and hasattr(reader, "header") and isinstance(reader.header, dict):
                    reader.header["signal_channels"] = hdr_list
                block.create_relationship()
        except Exception as exc:
            log.debug("NWB optical/generic augmentation skipped for '%s': %s", filepath.name, exc)

    def read_recording(  # noqa: C901
        self,
        filepath: Path,
        lazy: bool = False,
        channel_whitelist: Optional[List[str]] = None,
        force_kHz_to_Hz: bool = False,
        protocol: Optional[str] = None,
        allow_low_sampling_rate: bool = False,
        allow_unsafe_pickle: Optional[bool] = None,
    ) -> Recording:
        """
        Reads any neo-supported electrophysiology file and translates it into a
        robust Recording object. This is the definitive, file-format-agnostic implementation.
        """
        log.debug(
            f"Attempting to read file: {filepath} (lazy: {lazy}, whitelist: {channel_whitelist}, protocol: {protocol})"
        )

        filepath_str = str(filepath)
        if "::" in filepath_str:
            base_path_str, embedded_proto = filepath_str.split("::", 1)
            filepath = Path(base_path_str)
            if protocol is None:
                protocol = embedded_proto
        else:
            filepath = Path(filepath)

        _pyabf_rescue: bool = False
        _tabular_rescue: bool = False
        _heka_native: bool = False
        reader = None

        if is_heka_patchmaster_file(filepath):
            try:
                block, reader = heka_to_neo_block(filepath, protocol=protocol)
                lazy = False
                _heka_native = True
                if protocol is None and getattr(block, "name", None):
                    protocol = str(block.name)
            except Exception as heka_err:
                raise FileReadError(f"Failed to read HEKA PatchMaster file '{filepath.name}': {heka_err}") from heka_err

        io_class = None if _heka_native else self._get_neo_io_class(filepath, allow_unsafe_pickle=allow_unsafe_pickle)
        if (
            not _heka_native
            and filepath.suffix.lower() in (".csv", ".tsv", ".asc", ".txt")
            and io_class is getattr(nIO, "AsciiSignalIO", None)
        ):
            tabular_parsed = self._tabular_text_to_neo_block(filepath)
            if tabular_parsed is not None:
                block, reader = tabular_parsed
                lazy = False
                _tabular_rescue = True

        if not _tabular_rescue and not _heka_native:
            try:
                reader = io_class(filename=str(filepath))  # type: ignore[misc]

                def _read_neo_target(use_lazy: bool):
                    if protocol is not None:
                        try:
                            blks = reader.read(lazy=use_lazy, signal_group_mode="split-all")
                        except TypeError:
                            blks = reader.read(lazy=use_lazy)
                        found = next((b for b in blks if b.name == protocol), None)
                        if found is None and filepath.suffix.lower() == ".nwb" and blks:
                            if nwb2_supports_protocol(filepath, protocol):
                                found = blks[0]
                        if found is None:
                            raise ValueError(f"Protocol '{protocol}' not found in file {filepath.name}")
                        return found
                    try:
                        return reader.read_block(lazy=use_lazy, signal_group_mode="split-all")
                    except TypeError as te:
                        if "signal_group_mode" in str(te) or "list indices must be integers or slices" in str(te):
                            log.debug(
                                "Reader %s rejected signal_group_mode='split-all' (%s); retrying default grouping.",
                                getattr(io_class, "__name__", str(io_class)),
                                te,
                            )
                            return reader.read_block(lazy=use_lazy)
                        raise

                try:
                    block = _read_neo_target(lazy)
                except (AttributeError, NotImplementedError) as lazy_exc:
                    if not lazy:
                        raise
                    log.debug(
                        "Reader %s does not support Neo lazy proxies (%s); falling back to eager read.",
                        getattr(io_class, "__name__", str(io_class)),
                        lazy_exc,
                    )
                    self._safe_close_reader(reader)
                    reader = io_class(filename=str(filepath))
                    lazy = False
                    block = _read_neo_target(False)

                if filepath.suffix.lower() == ".nwb":
                    self._augment_nwb_optical_and_generic_series(filepath, block, reader)

                log.debug("Successfully read neo Block using %s.", getattr(io_class, "__name__", str(io_class)))
            except Exception as e:
                self._safe_close_reader(reader)
                reader = None
                # For .abf files we have a pyabf rescue path.
                # For old .nwb files we have a h5py rescue path.
                _is_abf = filepath.suffix.lower() == ".abf"
                _is_nwb = filepath.suffix.lower() == ".nwb"

                if _is_abf:
                    log.debug(
                        "neo AxonIO could not read '%s' (Lazy: %s): %s - will attempt pyabf rescue.",
                        filepath.name,
                        lazy,
                        e,
                    )
                elif _is_nwb:
                    log.debug(
                        "neo NWBIO did not directly load '%s' (%s) - will attempt NWB rescue.",
                        filepath.name,
                        e,
                    )
                else:
                    log.error(
                        f"Failed to read block from {filepath} (Lazy: {lazy}): {e}",
                        exc_info=True,
                    )
                # For .abf files: try pyabf rescue FIRST before any lazy fallback.
                # neo's lazy=True succeeds (no data loaded) even when read_block(lazy=False)
                # fails with an IndexError inside signal chunking.  The resulting
                # AnalogSignalProxy objects are unusable and cause downstream errors.
                # Bypassing straight to pyabf avoids that dead-end path entirely.
                if _is_abf:
                    try:
                        block, reader = self._pyabf_to_neo_block(filepath)
                        lazy = False
                        _pyabf_rescue = True
                        log.info("pyabf rescue succeeded for '%s'.", filepath.name)
                    except ImportError:
                        log.warning(
                            "ABF file '%s' could not be read by Neo and optional 'pyabf' is not installed.",
                            filepath.name,
                        )
                        try:
                            from PySide6 import QtCore, QtWidgets

                            app = QtWidgets.QApplication.instance()
                            is_live_gui = (
                                app is not None
                                and QtCore.QThread.currentThread() == app.thread()
                                and app.platformName().lower() not in ("offscreen", "minimal")
                                and any(w.isVisible() for w in app.topLevelWidgets())
                            )
                            if is_live_gui:

                                def _show_pyabf_warning():
                                    QtWidgets.QMessageBox.warning(
                                        None,
                                        "Missing pyabf Dependency",
                                        "ABF file could not be read by Neo and the optional pyabf "
                                        "rescue loader is not installed.\n\n"
                                        "Please run 'pip install pyabf' to enable this file.",
                                    )

                                QtCore.QTimer.singleShot(0, _show_pyabf_warning)
                        except Exception:
                            pass
                        raise FileReadError("ABF rescue failed: pyabf not installed.")
                    except Exception as pyabf_err:
                        log.error("pyabf rescue also failed for '%s': %s", filepath.name, pyabf_err)
                        # fall through to the generic lazy fallback below

                elif _is_nwb and "Missing NWB version" in str(e):
                    try:
                        block, reader = self._allen_nwb_rescue(filepath, protocol=protocol)
                        lazy = False
                        _pyabf_rescue = True  # We reuse this flag to skip standard fallback and tag synthetic
                        log.info("NWB h5py rescue succeeded for '%s'.", filepath.name)
                    except ImportError:
                        raise FileReadError("NWB rescue failed: h5py not installed.")
                    except Exception as nwb_err:
                        log.error("NWB h5py rescue failed for '%s': %s", filepath.name, nwb_err)
                        # fall through to the generic lazy fallback below
                elif _is_nwb:
                    ophys_blk = neo.Block(name=filepath.stem)

                    class _OphysFakeReader:
                        header: Dict = {"signal_channels": []}

                    ophys_rdr = _OphysFakeReader()
                    self._augment_nwb_optical_and_generic_series(filepath, ophys_blk, ophys_rdr)
                    if ophys_blk.segments and ophys_blk.segments[0].analogsignals:
                        block, reader = ophys_blk, ophys_rdr
                        lazy = False
                        _pyabf_rescue = True

                if not _pyabf_rescue:
                    if not lazy:
                        log.debug("Attempting lazy load fallback due to failure...")
                        try:
                            reader = io_class(filename=str(filepath))  # Re-instantiate
                            try:
                                block = reader.read_block(lazy=True, signal_group_mode="split-all")
                            except TypeError:
                                block = reader.read_block(lazy=True)
                            log.debug("Lazy load fallback succeeded.")
                            # If we fallback, we must treat this as lazy=True for the rest of function
                            lazy = True
                        except Exception as e_lazy:
                            self._safe_close_reader(reader)
                            reader = None
                            log.error(f"Lazy fallback also failed: {e_lazy}")
                            raise FileReadError(f"Could not read file (even lazily): {e}") from e_lazy
                    else:
                        raise FileReadError(f"Could not read file: {e}")

        recording = Recording(source_file=filepath)
        if protocol is not None:
            recording.imported_protocol_label = protocol

        if _pyabf_rescue:
            recording.metadata["pyabf_synthetic_rescue"] = True
        if _heka_native:
            blk_ann = getattr(block, "annotations", None) or {}
            for meta_k in ("heka_version", "heka_group", "heka_series"):
                if meta_k in blk_ann:
                    recording.metadata[meta_k] = blk_ann[meta_k]
            if "recording_temperature" in blk_ann and blk_ann["recording_temperature"] is not None:
                recording.recording_temperature = float(blk_ann["recording_temperature"])
                recording.metadata["recording_temperature"] = float(blk_ann["recording_temperature"])
        if hasattr(block, "rec_datetime") and block.rec_datetime:
            recording.session_start_time_dt = block.rec_datetime
            log.debug(f"Extracted session start time: {recording.session_start_time_dt}")

        # --- Definitive Universal Header-First Data Loading Strategy ---

        # Initialize Source Handle
        source_handle = NeoSourceHandle(filepath, block=block, reader=reader)
        recording.source_handle = source_handle

        # Stage 1: Discover ALL potential channels from the header first.
        num_segments = len(block.segments)
        channel_metadata_map = self._discover_channels_from_header(reader, num_segments, lazy)

        # Helper map for SourceHandle: id -> {signal_index, offset}
        # We populate this during the first segment scan or iteratively
        handle_map: Dict[str, Dict[str, int]] = {}

        # Stage 2: Aggregate data into the discovered channels.
        for seg_idx, segment in enumerate(block.segments):
            log.debug(f"Processing segment {seg_idx} with {len(segment.analogsignals)} analogsignals")
            # Pass handle_map to extract logic
            self._process_segment_signals(
                segment,
                seg_idx,
                channel_metadata_map,
                lazy,
                channel_whitelist,
                handle_map,
                force_kHz_to_Hz,
                allow_low_sampling_rate=allow_low_sampling_rate,
            )

        # Configure SourceHandle with the learned map
        source_handle.set_channel_map(handle_map)

        # Stage 3: Create Channel objects
        created_channels = self._build_channels(channel_metadata_map, lazy, recording)
        if filepath.suffix.lower() == ".nwb" and created_channels:
            created_channels = coalesce_nwb2_channels(filepath, created_channels, lazy=lazy, protocol=protocol)

        # Stage 4: Populate command/stimulus waveforms for ABF files (and HEKA .pgf companion channel).
        # read_raw_protocol() is called here (after channel creation) so that
        # channel.current_data_trials is filled for the NWB exporter Attempt-1
        # stimulus path.  Recording.metadata["abf_epochs"] is also populated for
        # the NWB Attempt-2 synthetic stimulus fallback.
        self._populate_command_signals(reader, created_channels, recording, lazy)
        if _heka_native and len(created_channels) == 2 and created_channels[1].name == "Stimulus":
            primary_ch, stim_ch = created_channels[0], created_channels[1]
            stim_trials_resolved = (
                list(stim_ch.data_trials)
                if stim_ch.data_trials
                else [stim_ch.get_data(i) for i in range(stim_ch.num_trials)]
            )
            stim_trials_valid = [arr for arr in stim_trials_resolved if arr is not None]
            if not primary_ch.current_data_trials and stim_trials_valid:
                primary_ch.current_data_trials = stim_trials_valid
                primary_ch.current_units = stim_ch.units
            # Remove synthesized .pgf DAC stimulus channel from acquired channels so NWB export
            # records it exclusively under /stimulus/presentation instead of /acquisition.
            created_channels = [primary_ch]

        if created_channels:
            # Weakly link channels to parent recording to avoid Recording <-> Channel reference cycles
            rec_weak = weakref.ref(recording)
            for ch in created_channels:
                ch._recording_ref = rec_weak

            first_ch = created_channels[0]
            recording.sampling_rate = first_ch.sampling_rate
            recording.t_start = first_ch.t_start

            # Duration calculation attempt (§II.4: use get_data instead of direct data_trials access)
            if not lazy and first_ch.num_trials > 0 and first_ch.sampling_rate > 0:
                first_trial_data = first_ch.get_data(0)
                if first_trial_data is not None:
                    recording.duration = len(first_trial_data) / first_ch.sampling_rate
            elif lazy and first_ch.loader:
                # Try to get duration from loader info or source handle?
                try:
                    # Approximation using Neo Block structure
                    if len(block.segments) > 0 and len(block.segments[0].analogsignals) > 0:
                        sig = block.segments[0].analogsignals[0]
                        recording.duration = self._to_seconds(getattr(sig, "duration", None), 0.0)
                except Exception as e:
                    log.debug(f"Could not extract recording duration: {e}")

        if not lazy:
            source_handle._reader = None
            self._safe_close_reader(reader)

        # Store block reference on recording (Crucial for keeping lazy file handles alive/accessible)
        # recording.neo_block = block # REMOVED: Replaced by source_handle
        recording.channels = {ch.id: ch for ch in created_channels}
        if filepath.suffix.lower() == ".nwb":
            populate_nwb2_metadata(filepath, recording)
            if protocol is not None:
                recording.imported_protocol_label = protocol

        log.debug(f"Translation complete. Loaded {len(recording.channels)} channel(s). Lazy: {lazy}")
        return recording

    # --- Refactored Helper Methods ---

    @staticmethod
    def _extract_channel_name(ch_info, ch_id: str) -> str:
        """
        Extract the native channel name from a Neo header record.

        Priority order:
        1. ``name`` field in the header record (byte-string or plain string).
        2. String representation of the channel ID when no name is available.

        No generic fallbacks such as "Channel 0" are used so that the UI
        always reflects the exact label stored in the acquisition file.

        Args:
            ch_info: A dict or numpy structured-array row from the Neo header.
            ch_id:   String representation of the channel identifier.

        Returns:
            The native channel name, stripped of whitespace.
        """
        if isinstance(ch_info, dict):
            raw = ch_info.get("name", "")
        else:
            # numpy structured array row
            if "name" in ch_info.dtype.names:
                raw = ch_info["name"]
            else:
                raw = ""

        if isinstance(raw, bytes):
            name = raw.decode("utf-8", errors="replace").strip()
        else:
            name = str(raw).strip()

        return name if name else ch_id

    def _discover_channels_from_header(self, reader, num_segments: int, lazy: bool) -> Dict[str, Dict]:
        """Stage 1: Discover ALL potential channels from the header first."""
        channel_metadata_map: Dict[str, Dict] = {}
        header_channels = reader.header.get("signal_channels") if hasattr(reader, "header") else None

        if header_channels is not None and len(header_channels) > 0:
            log.debug(f"Header found. Discovering channels from {type(header_channels)}.")
            for i, ch_info in enumerate(header_channels):
                ch_id = (
                    str(ch_info.get("id", i))
                    if isinstance(ch_info, dict)
                    else str(ch_info["id"]) if "id" in ch_info.dtype.names else str(i)
                )
                ch_name = self._extract_channel_name(ch_info, ch_id)

                map_key = f"id_{ch_id}"
                if map_key not in channel_metadata_map:
                    # Pre-allocate data_trials and t_starts lists if not lazy
                    data_trials_list = [None] * num_segments if not lazy else []
                    t_starts_list = [None] * num_segments if not lazy else []
                    channel_metadata_map[map_key] = {
                        "id": ch_id,
                        "name": ch_name,
                        "data_trials": data_trials_list,
                        "t_starts": t_starts_list,
                    }

            log.debug(f"Discovered {len(channel_metadata_map)} channels from header.")
        return channel_metadata_map

    @staticmethod
    def _decode_annotation_text(raw: object) -> str:
        """Decode a bytes or scalar annotation value to a stripped string."""
        if raw is None:
            return ""
        if isinstance(raw, bytes):
            return raw.decode("utf-8", errors="replace").strip()
        return str(raw).strip()

    def _resolve_signal_columns(  # noqa: C901
        self,
        anasig: object,
        anasig_idx: int,
        num_seg_signals: int,
        channel_metadata_map: Dict[str, Dict],
    ) -> List[Tuple[int, str, Optional[str], bool]]:
        """Return ``(col_idx, ch_id, col_name, is_single_col)`` entries for an AnalogSignal."""
        shape = getattr(anasig, "shape", ())
        n_cols = int(shape[1]) if isinstance(shape, tuple) and len(shape) > 1 else 1
        ann = getattr(anasig, "annotations", None) or {}
        arr_ann = getattr(anasig, "array_annotations", None) or {}

        if n_cols <= 1:
            if "channel_id" in ann:
                anasig_id = self._decode_annotation_text(ann["channel_id"])
            elif hasattr(anasig, "channel_index") and getattr(anasig, "channel_index", None) is not None:
                anasig_id = str(getattr(anasig, "channel_index"))
            elif "channel_id" in arr_ann and len(arr_ann["channel_id"]) > 0:
                anasig_id = self._decode_annotation_text(arr_ann["channel_id"][0])
            elif "channel_ids" in arr_ann and len(arr_ann["channel_ids"]) > 0:
                anasig_id = self._decode_annotation_text(arr_ann["channel_ids"][0])
            else:
                anasig_id = str(anasig_idx)

            native_name = (
                self._decode_annotation_text(getattr(anasig, "name", None))
                if hasattr(anasig, "name") and getattr(anasig, "name", None)
                else None
            )
            return [(0, anasig_id, native_name or None, True)]

        header_entries = list(channel_metadata_map.values())
        arr_ids = arr_ann.get("channel_ids") if "channel_ids" in arr_ann else arr_ann.get("channel_id")
        arr_names = arr_ann.get("channel_names") if "channel_names" in arr_ann else arr_ann.get("channel_name")
        ann_ids = ann.get("channel_ids") if isinstance(ann.get("channel_ids"), (list, tuple, np.ndarray)) else None
        ann_names = (
            ann.get("channel_names") if isinstance(ann.get("channel_names"), (list, tuple, np.ndarray)) else None
        )

        columns: List[Tuple[int, str, Optional[str], bool]] = []
        for col_idx in range(n_cols):
            col_id: Optional[str] = None
            if arr_ids is not None and col_idx < len(arr_ids):
                col_id = self._decode_annotation_text(arr_ids[col_idx])
            elif ann_ids is not None and col_idx < len(ann_ids):
                col_id = self._decode_annotation_text(ann_ids[col_idx])
            elif num_seg_signals == 1 and col_idx < len(header_entries):
                col_id = str(header_entries[col_idx]["id"])
            elif num_seg_signals == 1:
                col_id = str(col_idx)
            else:
                col_id = f"{anasig_idx}_{col_idx}"

            col_name: Optional[str] = None
            if arr_names is not None and col_idx < len(arr_names):
                col_name = self._decode_annotation_text(arr_names[col_idx]) or None
            elif ann_names is not None and col_idx < len(ann_names):
                col_name = self._decode_annotation_text(ann_names[col_idx]) or None

            columns.append((col_idx, col_id, col_name, False))
        return columns

    def _process_segment_signals(  # noqa: C901
        self,
        segment: neo.Segment,
        seg_idx: int,
        channel_metadata_map: Dict[str, Dict],
        lazy: bool,
        channel_whitelist: Optional[List[str]],
        handle_map: Optional[Dict[str, Dict[str, int]]] = None,
        force_kHz_to_Hz: bool = False,
        allow_low_sampling_rate: bool = False,
    ):
        """Stage 2: Process signals in a segment and update the metadata map."""
        num_seg_signals = len(segment.analogsignals)
        for anasig_idx, anasig in enumerate(segment.analogsignals):
            if not isinstance(anasig, (neo.AnalogSignal, neo.io.proxyobjects.AnalogSignalProxy)):
                continue

            seg_t_start = self._to_seconds(getattr(anasig, "t_start", 0.0), 0.0)
            columns = self._resolve_signal_columns(anasig, anasig_idx, num_seg_signals, channel_metadata_map)

            for col_idx, anasig_id, col_native_name, is_single_col in columns:
                map_key = f"id_{anasig_id}"

                # Whitelist check
                should_load = True
                if channel_whitelist:
                    should_load = False
                    if anasig_id in channel_whitelist or (col_native_name and col_native_name in channel_whitelist):
                        should_load = True
                    elif map_key in channel_metadata_map:
                        if channel_metadata_map[map_key]["name"] in channel_whitelist:
                            should_load = True

                if not should_load:
                    continue

                # Ensure entry exists
                if map_key not in channel_metadata_map:
                    fallback_name = col_native_name
                    if not fallback_name and not is_single_col and hasattr(anasig, "name") and anasig.name:
                        grp_name = self._decode_annotation_text(anasig.name)
                        if grp_name:
                            fallback_name = f"{grp_name}_{col_idx}"
                    channel_metadata_map[map_key] = {
                        "id": anasig_id,
                        "name": fallback_name if fallback_name else anasig_id,
                        "data_trials": [],
                        "t_starts": [],
                    }
                    log.warning(
                        "Channel %s discovered late (not in header); name='%s'.",
                        anasig_id,
                        channel_metadata_map[map_key]["name"],
                    )
                elif col_native_name and seg_idx == 0:
                    current_name = channel_metadata_map[map_key].get("name", "")
                    if col_native_name != current_name:
                        log.debug(
                            "Channel %s: overriding header name '%s' with signal name '%s'.",
                            anasig_id,
                            current_name,
                            col_native_name,
                        )
                        channel_metadata_map[map_key]["name"] = col_native_name

                channel_metadata_map[map_key].setdefault("t_starts", [])

                # --- Populate Handle Map (per-trial (seg_idx, sig_idx, col_idx) for sparse signals) ---
                if handle_map is not None:
                    entry = handle_map.get(anasig_id)
                    if entry is None:
                        entry = {"signal_index": anasig_idx, "channel_offset": col_idx, "trial_locations": []}
                        handle_map[anasig_id] = entry
                    entry.setdefault("trial_locations", []).append((seg_idx, anasig_idx, col_idx))

                # Extract Data/Ref
                ann_sig = getattr(anasig, "annotations", None) or {}
                if ann_sig and "_sig_annotations" not in channel_metadata_map[map_key]:
                    channel_metadata_map[map_key]["_sig_annotations"] = dict(ann_sig)
                raw_custom_unit = self._decode_annotation_text(ann_sig.get("raw_unit")) if "raw_unit" in ann_sig else ""
                if lazy:
                    if "num_trials" not in channel_metadata_map[map_key]:
                        channel_metadata_map[map_key]["num_trials"] = 0
                    channel_metadata_map[map_key]["num_trials"] += 1
                    channel_metadata_map[map_key]["t_starts"].append(seg_t_start)
                    if "_rescaled_unit" not in channel_metadata_map[map_key] and hasattr(anasig, "units"):
                        for target_u in ("mV", "pA"):
                            try:
                                (1.0 * anasig.units).rescale(target_u)
                                channel_metadata_map[map_key]["_rescaled_unit"] = target_u
                                break
                            except Exception:
                                continue
                        if "_rescaled_unit" not in channel_metadata_map[map_key] and raw_custom_unit:
                            channel_metadata_map[map_key]["_rescaled_unit"] = raw_custom_unit
                else:
                    col_sig = anasig if is_single_col else anasig[:, col_idx]
                    rescaled_unit: Optional[str] = None
                    try:
                        # Attempt voltage rescaling first.
                        signal_data = np.array(col_sig.rescale("mV").magnitude).ravel()
                        rescaled_unit = "mV"
                        log.info(f"Channel {anasig_id}: rescaled to mV via Neo rescale()")
                    except ValueError:
                        try:
                            # Incompatible with mV - try current rescaling.
                            signal_data = np.array(col_sig.rescale("pA").magnitude).ravel()
                            rescaled_unit = "pA"
                            log.info(f"Channel {anasig_id}: rescaled to pA via Neo rescale()")
                        except ValueError:
                            # Unitless, optical (dF/F, %, a.u.), or unknown dimensionality - keep raw magnitude.
                            signal_data = np.array(col_sig.magnitude).ravel()
                            if raw_custom_unit:
                                rescaled_unit = raw_custom_unit
                            log.debug(
                                f"Channel {anasig_id}: non-electrical units "
                                f"({raw_custom_unit or anasig.units}); using raw magnitude without rescaling."
                            )
                    except Exception as e:
                        signal_data = np.array(col_sig.magnitude).ravel()
                        if raw_custom_unit:
                            rescaled_unit = raw_custom_unit
                        log.debug(f"Could not rescale channel {anasig_id}: {e}")

                    if rescaled_unit is not None:
                        channel_metadata_map[map_key]["_rescaled_unit"] = rescaled_unit

                    trials_list = channel_metadata_map[map_key]["data_trials"]
                    t_starts_list = channel_metadata_map[map_key]["t_starts"]
                    if seg_idx < len(trials_list):
                        trials_list[seg_idx] = signal_data
                        while len(t_starts_list) <= seg_idx:
                            t_starts_list.append(None)
                        t_starts_list[seg_idx] = seg_t_start
                    else:
                        trials_list.append(signal_data)
                        t_starts_list.append(seg_t_start)

                # Metadata Extraction (First encounter)
                if "sampling_rate" not in channel_metadata_map[map_key]:
                    try:
                        fs_obj = anasig.sampling_rate
                        if not force_kHz_to_Hz and hasattr(fs_obj, "rescale"):
                            try:
                                raw_fs = float(fs_obj.rescale("Hz").magnitude)
                            except Exception:
                                raw_fs = float(fs_obj)
                        else:
                            raw_fs = float(fs_obj)

                        signal_units = channel_metadata_map[map_key].get(
                            "_rescaled_unit",
                            raw_custom_unit or str(anasig.units.dimensionality),
                        )
                        if force_kHz_to_Hz:
                            fs = raw_fs * 1000.0
                            units_dim = "Hz"
                            log.info(f"Applying Unit Correction: {raw_fs} -> {fs} Hz for Channel {anasig_id}")
                        else:
                            fs = raw_fs
                            units_dim = signal_units

                        channel_metadata_map[map_key].update(
                            {
                                "units": units_dim,
                                "_signal_units": signal_units,
                                "sampling_rate": fs,
                                "t_start": seg_t_start,
                            }
                        )

                        is_elec = self._is_electrical_unit(signal_units)
                        validate_sampling_rate(fs, warn_low_rate=is_elec and not allow_low_sampling_rate)

                        if not force_kHz_to_Hz and not allow_low_sampling_rate and fs < 100.0 and is_elec:
                            raise UnitError(
                                f"Critical Safety: Sampling Rate {fs}Hz is dangerously low (<100Hz). "
                                f"Check if units are in kHz."
                            )
                    except UnitError:
                        raise
                    except Exception as e:
                        if isinstance(sys.exc_info()[1], UnitError):
                            raise
                        log.debug(f"Skipped non-critical error during data loading: {e}")

    def _build_channels(  # noqa: C901
        self, channel_metadata_map: Dict[str, Dict], lazy: bool, recording: Recording
    ) -> List[Channel]:
        """Stage 3: Create Channel objects from the populated metadata map."""
        created_channels: List[Channel] = []

        # Helper to create a closure for the loader
        def create_loader(ch_id: str, handle: NeoSourceHandle):
            return lambda idx: handle.load_channel_data(ch_id, idx)

        for meta in channel_metadata_map.values():
            raw_trials = meta.get("data_trials", [])
            raw_t_starts = meta.get("t_starts", [])
            valid_trials: List[np.ndarray] = []
            valid_t_starts: List[float] = []
            if not lazy:
                for idx_t, trial_arr in enumerate(raw_trials):
                    if trial_arr is not None:
                        valid_trials.append(trial_arr)
                        if idx_t < len(raw_t_starts) and raw_t_starts[idx_t] is not None:
                            valid_t_starts.append(float(raw_t_starts[idx_t]))
            else:
                valid_t_starts = [float(ts) for ts in raw_t_starts if ts is not None]

            has_data = len(valid_trials) > 0
            is_lazy_mode = lazy

            if not has_data and not is_lazy_mode and meta.get("sampling_rate") is None:
                continue

            # Instantiate Loader if needed
            loader = None
            if lazy and recording.source_handle:
                # Use the decoupled SourceHandle
                handle = recording.source_handle
                if isinstance(handle, NeoSourceHandle):
                    loader = create_loader(meta["id"], handle)

            resolved_units = meta.get("units", "unknown")
            if resolved_units == "Hz" and meta.get("_signal_units"):
                resolved_units = meta["_signal_units"]
            elif meta.get("_rescaled_unit") and resolved_units in ("unknown", "V", "A", "volt", "ampere"):
                resolved_units = meta["_rescaled_unit"]

            channel = Channel(
                id=meta["id"],
                name=meta["name"],
                units=resolved_units,
                sampling_rate=meta.get("sampling_rate", 0.0),
                data_trials=valid_trials if not lazy else [],
                loader=loader,
            )
            channel.t_start = valid_t_starts[0] if valid_t_starts else meta.get("t_start", 0.0)
            if valid_t_starts:
                channel.t_starts = valid_t_starts

            # Pass num_trials metadata if lazy
            if lazy and "num_trials" in meta:
                channel.metadata["num_trials"] = meta["num_trials"]

            sig_ann = meta.get("_sig_annotations") or {}
            if sig_ann:
                self._apply_signal_annotations_to_channel(channel, sig_ann, recording)

            created_channels.append(channel)

        return created_channels

    @staticmethod
    def _apply_signal_annotations_to_channel(
        channel: Channel,
        sig_ann: Dict[str, Any],
        recording: Recording,
    ) -> None:
        """Propagate hardware clamp telemetry and irregular-timestamp resampling provenance onto *channel*."""
        if sig_ann.get("pipette_resistance_str") and not channel.electrode_resistance:
            channel.electrode_resistance = str(sig_ann["pipette_resistance_str"])
        if sig_ann.get("seal_resistance_str") and not channel.electrode_seal:
            channel.electrode_seal = str(sig_ann["seal_resistance_str"])
        for t_key in (
            "r_series_mohm",
            "initial_access_resistance",
            "capacitance_slow",
            "whole_cell_capacitance_comp",
            "whole_cell_series_resistance_comp",
            "bias_current",
        ):
            if sig_ann.get(t_key) is not None:
                channel.metadata[t_key] = sig_ann[t_key]
        if sig_ann.get("resampled_irregular_timestamps"):
            jitter = float(sig_ann.get("timestamp_max_jitter_pct", 0.0))
            channel.metadata["resampled_irregular_timestamps"] = True
            channel.metadata["timestamp_max_jitter_pct"] = jitter
            res_list = recording.metadata.setdefault("nwb_resampled_series", [])
            if isinstance(res_list, list):
                res_list.append({"channel": channel.name, "max_jitter_pct": jitter})

    def _load_nwb_icephys_stimuli(
        self,
        filepath: Path,
        base_name: str,
        trial_indices: List[int],
    ) -> Tuple[List[np.ndarray], Optional[str]]:
        """Read NWB ``/stimulus/presentation/{base_name}_stim_trial_NNN`` waveforms into ``mV`` or ``pA``."""
        try:
            import h5py
        except ImportError:
            return [], None

        stim_trials: List[np.ndarray] = []
        cmd_unit: Optional[str] = None
        try:
            with h5py.File(str(filepath), "r") as h5f:
                stim_grp = h5f.get("stimulus/presentation")
                if stim_grp is None:
                    return [], None
                for t_idx in trial_indices:
                    stem = f"{base_name}_stim_trial_{t_idx:03d}"
                    s_obj = next(
                        (stim_grp[cand] for cand in (stem, f"{stem}_synth", f"{stem}_protocol") if cand in stim_grp),
                        None,
                    )
                    if s_obj is None or "data" not in s_obj:
                        return [], None
                    ds = s_obj["data"]
                    conv = float(ds.attrs.get("conversion", 1.0) or 1.0)
                    offset = float(ds.attrs.get("offset", 0.0) or 0.0)
                    arr = np.asarray(ds[:], dtype=np.float64).ravel() * conv + offset
                    raw_u = self._decode_annotation_text(ds.attrs.get("unit", "")).strip().lower()
                    if raw_u in ("v", "volt", "volts"):
                        arr = arr * 1e3
                        cmd_unit = "mV"
                    elif raw_u in ("mv", "millivolt", "millivolts"):
                        cmd_unit = "mV"
                    elif raw_u in ("uv", "microvolt", "microvolts"):
                        arr = arr * 1e-3
                        cmd_unit = "mV"
                    elif raw_u in ("a", "amp", "ampere", "amperes"):
                        arr = arr * 1e12
                        cmd_unit = "pA"
                    elif raw_u in ("ma", "milliampere", "milliamperes"):
                        arr = arr * 1e9
                        cmd_unit = "pA"
                    elif raw_u in ("ua", "microampere", "microamperes"):
                        arr = arr * 1e6
                        cmd_unit = "pA"
                    elif raw_u in ("na", "nanoampere", "nanoamperes"):
                        arr = arr * 1e3
                        cmd_unit = "pA"
                    elif raw_u in ("pa", "picoampere", "picoamperes"):
                        cmd_unit = "pA"
                    elif raw_u:
                        cmd_unit = raw_u
                    stim_trials.append(arr)
        except Exception as exc:
            log.debug("Could not read NWB icephys stimulus series from '%s': %s", filepath.name, exc)
            return [], None
        return stim_trials, cmd_unit

    def _coalesce_nwb_icephys_sweeps(
        self,
        filepath: Path,
        channels: List[Channel],
        lazy: bool = False,
        protocol: Optional[str] = None,
    ) -> List[Channel]:
        """Delegate NWB 2.x sweep coalescing and stimulus pairing to ``coalesce_nwb2_channels``."""
        return coalesce_nwb2_channels(filepath, channels, lazy=lazy, protocol=protocol)
