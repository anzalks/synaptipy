# src/synaptipy/infrastructure/exporters/nwb_exporter.py
# -*- coding: utf-8 -*-
"""
Exporter for saving Recording data to the NWB:N 2.0 format.
Uses metadata extracted by NeoAdapter and stored in data_model objects.
"""

__author__ = "Anzal K Shahul"
__copyright__ = "Copyright 2024-, Anzal K Shahul"
__maintainer__ = "Anzal K Shahul"
__email__ = "anzalks@ncbs.res.in"

import json
import logging
import re
from datetime import date, datetime, time, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

try:
    from ... import __version__ as _SYNAPTIPY_VERSION
except Exception:
    _SYNAPTIPY_VERSION = "0.1.14"

# Ensure pynwb is installed: pip install pynwb
try:  # noqa: C901
    from pynwb import NWBHDF5IO, NWBFile, TimeSeries
    from pynwb.icephys import (
        CurrentClampSeries,
        CurrentClampStimulusSeries,
        IntracellularElectrode,
        PatchClampSeries,
        VoltageClampSeries,
        VoltageClampStimulusSeries,
    )
    from pynwb.ophys import (
        DfOverF,
        Fluorescence,
        ImageSegmentation,
        OpticalChannel,
        RoiResponseSeries,
    )

    try:
        from hdmf.backends.hdf5.h5_utils import H5DataIO as _H5DataIO
        from hdmf.common import DynamicTable

        H5_DATA_IO_CLS: Any = _H5DataIO
        HDMF_AVAILABLE = True
    except ImportError:
        H5_DATA_IO_CLS = None
        HDMF_AVAILABLE = False

    PYNWB_AVAILABLE = True
except ImportError:
    # Define sentinel classes if pynwb not installed, so rest of file can be parsed.
    # The export() method checks PYNWB_AVAILABLE and raises ExportError before
    # any of these classes would be instantiated.
    log_fallback = logging.getLogger(__name__)
    log_fallback.warning(
        "pynwb library not found. NWB Export functionality will be disabled. " "Install it with: pip install pynwb"
    )
    PYNWB_AVAILABLE = False
    HDMF_AVAILABLE = False
    H5_DATA_IO_CLS = None

    class NWBHDF5IO:  # type: ignore[no-redef]
        """Sentinel: pynwb not installed."""

        def __init__(self, *args, **kwargs):
            raise ImportError("pynwb is required for NWB export. Install with: pip install pynwb")

    class NWBFile:  # type: ignore[no-redef]
        """Sentinel: pynwb not installed."""

        def __init__(self, *args, **kwargs):
            raise ImportError("pynwb is required for NWB export. Install with: pip install pynwb")

    class TimeSeries:  # type: ignore[no-redef]
        """Sentinel: pynwb not installed."""

        def __init__(self, *args, **kwargs):
            raise ImportError("pynwb is required for NWB export. Install with: pip install pynwb")

    class PatchClampSeries:  # type: ignore[no-redef]
        """Sentinel: pynwb not installed."""

        def __init__(self, *args, **kwargs):
            raise ImportError("pynwb is required for NWB export. Install with: pip install pynwb")

    class CurrentClampSeries:  # type: ignore[no-redef]
        """Sentinel: pynwb not installed."""

        def __init__(self, *args, **kwargs):
            raise ImportError("pynwb is required for NWB export. Install with: pip install pynwb")

    class VoltageClampSeries:  # type: ignore[no-redef]
        """Sentinel: pynwb not installed."""

        def __init__(self, *args, **kwargs):
            raise ImportError("pynwb is required for NWB export. Install with: pip install pynwb")

    class CurrentClampStimulusSeries:  # type: ignore[no-redef]
        """Sentinel: pynwb not installed."""

        def __init__(self, *args, **kwargs):
            raise ImportError("pynwb is required for NWB export. Install with: pip install pynwb")

    class VoltageClampStimulusSeries:  # type: ignore[no-redef]
        """Sentinel: pynwb not installed."""

        def __init__(self, *args, **kwargs):
            raise ImportError("pynwb is required for NWB export. Install with: pip install pynwb")

    class IntracellularElectrode:  # type: ignore[no-redef]
        """Sentinel: pynwb not installed."""

        def __init__(self, *args, **kwargs):
            raise ImportError("pynwb is required for NWB export. Install with: pip install pynwb")

    class OpticalChannel:  # type: ignore[no-redef]
        """Sentinel: pynwb not installed."""

        def __init__(self, *args, **kwargs):
            raise ImportError("pynwb is required for NWB export. Install with: pip install pynwb")

    class ImageSegmentation:  # type: ignore[no-redef]
        """Sentinel: pynwb not installed."""

        def __init__(self, *args, **kwargs):
            raise ImportError("pynwb is required for NWB export. Install with: pip install pynwb")

    class DfOverF:  # type: ignore[no-redef]
        """Sentinel: pynwb not installed."""

        def __init__(self, *args, **kwargs):
            raise ImportError("pynwb is required for NWB export. Install with: pip install pynwb")

    class Fluorescence:  # type: ignore[no-redef]
        """Sentinel: pynwb not installed."""

        def __init__(self, *args, **kwargs):
            raise ImportError("pynwb is required for NWB export. Install with: pip install pynwb")

    class RoiResponseSeries:  # type: ignore[no-redef]
        """Sentinel: pynwb not installed."""

        def __init__(self, *args, **kwargs):
            raise ImportError("pynwb is required for NWB export. Install with: pip install pynwb")


# Import from our package structure using relative paths
try:
    from ...core.data_model import Channel, Recording
    from ...shared.error_handling import ExportError
except ImportError:
    # Fallback for standalone execution or if package structure isn't fully resolved
    log_fallback = logging.getLogger(__name__)
    log_fallback.warning("Could not perform relative imports for data_model/error_handling. Using placeholders.")

    class Recording:  # type: ignore[no-redef]
        """Sentinel: package imports not resolved."""

        pass

    class Channel:  # type: ignore[no-redef]
        """Sentinel: package imports not resolved."""

        pass

    class ExportError(IOError):  # type: ignore[no-redef]
        """Sentinel: package imports not resolved."""

        pass


# Configure logging (use specific logger for this module)
log = logging.getLogger(__name__)

_NWB_NON_METRIC_KEYS = frozenset(
    {
        "metrics",
        "parameters",
        "plot_payload",
        "file",
        "file_name",
        "source_file_name",
        "source_file_path",
        "file_path",
        "group",
        "channel",
        "channel_id",
        "channel_name",
        "channel_units",
        "trial_index",
        "trial_index_used",
        "trial_count",
        "sweep",
        "analysis_type",
        "analysis",
        "analysis_name",
        "scope",
        "sampling_rate",
        "protocol",
        "recording_duration_s",
        "batch_timestamp",
        "timestamp_saved",
        "data_source_used",
        "subject_id",
        "cell_id",
        "protocol_family",
        "protocol_fingerprint",
        "protocol_source",
        "protocol_status",
        "protocol_assignment_id",
        "segment_start_s",
        "segment_end_s",
        "analysis_result_schema_version",
        "analysis_result_warnings",
        "io_time_s",
        "compute_time_s",
        "module_used",
        "schema_version",
        "selected_trial_indices",
        "selected_trial_count",
        "secondary_channel",
        "error",
        "debug_trace",
    }
)


_DF_OVER_F_UNITS = frozenset(
    {
        "df/f",
        "\u0394f/f",
        "\u03b4f/f",
        "df/f0",
        "\u0394f/f0",
        "\u03b4f/f0",
        "deltaf/f",
        "deltaf/f0",
        "%",
        "% df/f",
        "%df/f",
    }
)

_OPTICAL_EXPORT_UNITS = _DF_OVER_F_UNITS | frozenset({"a.u.", "au", "dimensionless", "fluorescence"})

NWB_CHANNEL_ROLES: Tuple[str, ...] = (
    "intracellular_cc",
    "intracellular_vc",
    "ttl_stimulus",
    "optical_ophys",
    "auxiliary",
)

SYNAPTIPY_SYNTHETIC_TIMELINE_TAG = "synaptipy_timeline_mode=synthetic_contiguous"

_UNSET_SPECIES_TOKENS = frozenset({"", "unknown", "unknown species", "none", "n/a", "na", "unspecified", "null"})

_COMMON_SPECIES_MAP: Dict[str, str] = {
    "mouse": "Mus musculus",
    "mus": "Mus musculus",
    "mus musculus": "Mus musculus",
    "c57bl/6": "Mus musculus",
    "c57bl6": "Mus musculus",
    "rat": "Rattus norvegicus",
    "rattus": "Rattus norvegicus",
    "rattus norvegicus": "Rattus norvegicus",
    "wistar": "Rattus norvegicus",
    "sprague dawley": "Rattus norvegicus",
    "sprague-dawley": "Rattus norvegicus",
    "long-evans": "Rattus norvegicus",
    "human": "Homo sapiens",
    "homo sapiens": "Homo sapiens",
    "zebrafish": "Danio rerio",
    "danio": "Danio rerio",
    "danio rerio": "Danio rerio",
    "fruit fly": "Drosophila melanogaster",
    "fly": "Drosophila melanogaster",
    "drosophila": "Drosophila melanogaster",
    "drosophila melanogaster": "Drosophila melanogaster",
    "worm": "Caenorhabditis elegans",
    "nematode": "Caenorhabditis elegans",
    "c. elegans": "Caenorhabditis elegans",
    "c elegans": "Caenorhabditis elegans",
    "caenorhabditis elegans": "Caenorhabditis elegans",
    "macaque": "Macaca mulatta",
    "rhesus": "Macaca mulatta",
    "rhesus macaque": "Macaca mulatta",
    "macaca mulatta": "Macaca mulatta",
    "ferret": "Mustela putorius furo",
    "mustela putorius furo": "Mustela putorius furo",
    "zebra finch": "Taeniopygia guttata",
    "songbird": "Taeniopygia guttata",
    "taeniopygia guttata": "Taeniopygia guttata",
    "guinea pig": "Cavia porcellus",
    "cavia porcellus": "Cavia porcellus",
    "rabbit": "Oryctolagus cuniculus",
    "oryctolagus cuniculus": "Oryctolagus cuniculus",
    "cat": "Felis catus",
    "felis catus": "Felis catus",
    "marmoset": "Callithrix jacchus",
    "callithrix jacchus": "Callithrix jacchus",
    "xenopus": "Xenopus laevis",
    "xenopus laevis": "Xenopus laevis",
    "aplysia": "Aplysia californica",
    "aplysia californica": "Aplysia californica",
    "locust": "Schistocerca gregaria",
    "schistocerca gregaria": "Schistocerca gregaria",
    "leech": "Hirudo medicinalis",
    "hirudo medicinalis": "Hirudo medicinalis",
}

_NCBI_TAXON_URI_RE = re.compile(r"^https?://purl\.obolibrary\.org/obo/NCBITaxon_\d+$")
_BINOMIAL_SPECIES_RE = re.compile(r"^[A-Z][a-z]+ [a-z][a-z-]+(?: [a-z][a-z-]+)?$")
_ISO8601_AGE_RE = re.compile(
    r"^P(?:\d+(?:\.\d+)?[YMWD])+(?:T(?:\d+(?:\.\d+)?[HMS])+)?(?:"
    r"/P(?:\d+(?:\.\d+)?[YMWD])+(?:T(?:\d+(?:\.\d+)?[HMS])+)?|/)?$"
)
_BIDS_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_TTL_NAME_RE = re.compile(
    r"(?:^|[^a-z0-9])("
    r"ttl|trig|trigger|laser|led|shutter|sync|dig|din|dout|photodiode|opto_stim|stim_ttl|stimulus"
    r")(?:$|[^a-z0-9])",
    re.IGNORECASE,
)
_AUX_NAME_RE = re.compile(
    r"(?:^|[^a-z0-9])(lfp|field|fepsp|ecog|eeg|emg|ecg|ekg|temp|temperature|bath|thermistor|aux)(?:$|[^a-z0-9])",
    re.IGNORECASE,
)
_OPTICAL_NAME_RE = re.compile(
    r"(?:^|[^a-z0-9])(roi|gcamp|dff|df_f|fluo|fluorescence|photometry|calcium|ca2)(?:$|[^a-z0-9])",
    re.IGNORECASE,
)
_PATCH_VOLTAGE_NAME_RE = re.compile(r"^(vm|vmon|v_m|voltage|membrane|in\s*\d+|ch\s*\d+)$", re.IGNORECASE)
_VOLTAGE_UNITS = frozenset(
    {
        "mv",
        "millivolt",
        "millivolts",
        "v",
        "volt",
        "volts",
        "uv",
        "microvolt",
        "microvolts",
        "nv",
        "nanovolt",
        "nanovolts",
    }
)
_CURRENT_UNITS = frozenset(
    {
        "pa",
        "picoampere",
        "picoamperes",
        "na",
        "nanoampere",
        "nanoamperes",
        "ua",
        "microampere",
        "microamperes",
        "ma",
        "milliampere",
        "milliamperes",
        "a",
        "amp",
        "amps",
        "ampere",
        "amperes",
    }
)


class NWBExporter:
    """Handles exporting Recording domain objects to NWB files."""

    @staticmethod
    def normalize_species(raw_species: Any) -> Optional[str]:
        """Normalize common species names to Latin binomials; return None for unset/placeholder values."""
        if raw_species is None:
            return None
        cleaned = str(raw_species).strip()
        low = cleaned.lower()
        if low in _UNSET_SPECIES_TOKENS:
            return None
        if low in _COMMON_SPECIES_MAP:
            return _COMMON_SPECIES_MAP[low]
        if _NCBI_TAXON_URI_RE.match(cleaned):
            return cleaned
        parts = cleaned.split()
        if len(parts) in (2, 3) and all(p.replace("-", "").isalpha() for p in parts):
            norm_candidate = " ".join([parts[0].capitalize()] + [p.lower() for p in parts[1:]])
            if norm_candidate.lower() not in _UNSET_SPECIES_TOKENS and parts[0].lower() != "unknown":
                return norm_candidate
        return cleaned

    @staticmethod
    def is_valid_dandi_species(species: Optional[str]) -> bool:
        """Return True when *species* is a valid Latin binomial/trinomial or NCBI Taxonomy OBO URI."""
        if not species:
            return False
        if _NCBI_TAXON_URI_RE.match(species):
            return True
        if species.split()[0].lower() == "unknown":
            return False
        return bool(_BINOMIAL_SPECIES_RE.match(species))

    @staticmethod
    def normalize_experimenter(raw_experimenter: Any) -> Optional[List[str]]:
        """Normalize experimenter input into NWB ``['Last, First']`` list format when unambiguous."""
        if raw_experimenter is None:
            return None
        items: List[str] = []
        raw_items = (
            [s for s in str(raw_experimenter).split(";")]
            if isinstance(raw_experimenter, str)
            else [str(x) for x in raw_experimenter if x is not None]
        )
        for item in raw_items:
            text = item.strip()
            if not text:
                continue
            if "," in text:
                items.append(text)
            else:
                tokens = text.split()
                items.append(f"{tokens[-1]}, {' '.join(tokens[:-1])}" if len(tokens) >= 2 else text)
        return items or None

    @staticmethod
    def is_valid_iso8601_age(raw_age: Any) -> bool:
        """Return True when *raw_age* satisfies NWB/DANDI ISO 8601 duration syntax (e.g. ``P90D``, ``P14D/P21D``)."""
        if raw_age is None:
            return False
        return bool(_ISO8601_AGE_RE.match(str(raw_age).strip()))

    @staticmethod
    def is_bids_safe_id(raw_id: Any) -> bool:
        """Return True when *raw_id* matches DANDI/BIDS identifier syntax ``^[A-Za-z0-9_-]+$``."""
        if raw_id is None:
            return False
        return bool(_BIDS_ID_RE.match(str(raw_id).strip()))

    @staticmethod
    def parse_date_of_birth(raw_dob: Any) -> Optional[datetime]:
        """Parse an optional date-of-birth value into a timezone-aware ``datetime``."""
        if raw_dob is None or raw_dob == "":
            return None
        if isinstance(raw_dob, datetime):
            return raw_dob if raw_dob.tzinfo is not None else raw_dob.replace(tzinfo=timezone.utc)
        if isinstance(raw_dob, date):
            return datetime.combine(raw_dob, time.min, tzinfo=timezone.utc)
        text = str(raw_dob).strip()
        if not text:
            return None
        dt_val = datetime.fromisoformat(text)
        return dt_val if dt_val.tzinfo is not None else dt_val.replace(tzinfo=timezone.utc)

    @staticmethod
    def _validate_dandi_age_and_dob(session_metadata: Dict[str, Any], issues: List[str]) -> None:
        """Append ISO 8601 age or date_of_birth issues to *issues*."""
        raw_age = session_metadata.get("age")
        has_dob = False
        try:
            has_dob = NWBExporter.parse_date_of_birth(session_metadata.get("date_of_birth")) is not None
        except ValueError:
            issues.append(f"date_of_birth '{session_metadata.get('date_of_birth')}' is not a valid ISO date")
        if raw_age is not None and str(raw_age).strip():
            if not NWBExporter.is_valid_iso8601_age(raw_age):
                issues.append(f"age '{raw_age}' is not a valid ISO 8601 duration (e.g. 'P90D', 'P8W', 'P14D/P21D')")
        elif not has_dob:
            issues.append("DANDI Subject requires either an ISO 8601 'age' duration or 'date_of_birth'")

    @staticmethod
    def validate_dandi_metadata(session_metadata: Dict[str, Any], *, strict_dandi: bool = False) -> List[str]:
        """Check DANDI Archive metadata rules; return warning strings or raise ValueError when *strict_dandi*."""
        issues: List[str] = []
        subj_id = str(session_metadata.get("subject_id") or "").strip()
        if not subj_id or not NWBExporter.is_bids_safe_id(subj_id):
            issues.append(f"subject_id '{subj_id}' must match BIDS identifier syntax (letters, digits, '_', '-')")
        sess_id = session_metadata.get("session_id")
        if sess_id is not None and str(sess_id).strip() and not NWBExporter.is_bids_safe_id(sess_id):
            issues.append(f"session_id '{sess_id}' must match BIDS identifier syntax (letters, digits, '_', '-')")
        if not NWBExporter.is_valid_dandi_species(NWBExporter.normalize_species(session_metadata.get("species"))):
            issues.append(
                "species must be a binomial Latin name (e.g. 'Mus musculus') or NCBI Taxonomy OBO URI "
                "(http://purl.obolibrary.org/obo/NCBITaxon_...)"
            )
        NWBExporter._validate_dandi_age_and_dob(session_metadata, issues)
        exp_list = NWBExporter.normalize_experimenter(session_metadata.get("experimenter"))
        if not exp_list or any("," not in entry for entry in exp_list):
            issues.append("experimenter must be specified in 'Last, First' format for DANDI compliance")
        if strict_dandi and issues:
            raise ValueError("Strict DANDI compliance check failed: " + "; ".join(issues))
        return issues

    @staticmethod
    def _looks_like_unscaled_volt_ttl(channel: Any, ch_name: str, unit_low: str) -> bool:
        """Detect unlabelled 0-3.3V / 0-5V 2-level digital trigger traces stored in Volts."""
        if unit_low not in ("v", "volt", "volts") or _PATCH_VOLTAGE_NAME_RE.match(ch_name.strip()):
            return False
        sample = None
        if hasattr(channel, "get_data"):
            try:
                sample = channel.get_data(0)
            except Exception:
                sample = None
        elif getattr(channel, "data_trials", None):
            sample = channel.data_trials[0]
        if sample is None:
            return False
        arr = np.asarray(sample, dtype=np.float64).ravel()
        arr = arr[np.isfinite(arr)]
        if arr.size < 16:
            return False
        vmin, vmax = float(np.min(arr)), float(np.max(arr))
        if vmin < -0.25 or not (2.0 <= vmax <= 10.5):
            return False
        norm = np.round((arr - vmin) / max(vmax - vmin, 1e-9), 1)
        interior = float(np.mean((norm > 0.1) & (norm < 0.9)))
        return interior < 0.05

    @staticmethod
    def _resolve_explicit_role_override(
        channel: Any,
        ch_id_str: str,
        ch_name: str,
        overrides: Optional[Dict[str, str]],
    ) -> Optional[str]:
        """Return an explicit channel role from *overrides* or ``channel.metadata`` if configured."""
        if isinstance(overrides, dict):
            for key in (ch_id_str, str(getattr(channel, "id", "")), ch_name):
                if key and overrides.get(key) in NWB_CHANNEL_ROLES:
                    return str(overrides[key])
        ch_meta = getattr(channel, "metadata", None)
        if isinstance(ch_meta, dict):
            for mkey in ("nwb_role", "channel_role"):
                if ch_meta.get(mkey) in NWB_CHANNEL_ROLES:
                    return str(ch_meta[mkey])
        return None

    @staticmethod
    def classify_channel_role(
        channel: Any,
        chan_id: Optional[str] = None,
        overrides: Optional[Dict[str, str]] = None,
    ) -> str:
        """Classify a ``Channel`` into one of ``NWB_CHANNEL_ROLES`` with user override precedence."""
        ch_id_str = str(chan_id if chan_id is not None else getattr(channel, "id", ""))
        ch_name = str(getattr(channel, "name", "") or "").strip()
        explicit = NWBExporter._resolve_explicit_role_override(channel, ch_id_str, ch_name, overrides)
        if explicit is not None:
            return explicit
        unit_low = (
            str(getattr(channel, "units", "") or "").strip().replace("\u00b5", "u").replace("\u03bc", "u").lower()
        )
        if unit_low in _DF_OVER_F_UNITS or unit_low == "fluorescence":
            return "optical_ophys"
        if _TTL_NAME_RE.search(ch_name):
            return "ttl_stimulus"
        if _OPTICAL_NAME_RE.search(ch_name) or unit_low in _OPTICAL_EXPORT_UNITS:
            return "optical_ophys"
        if _AUX_NAME_RE.search(ch_name):
            return "auxiliary"
        if NWBExporter._looks_like_unscaled_volt_ttl(channel, ch_name, unit_low):
            return "ttl_stimulus"
        if unit_low in _CURRENT_UNITS:
            return "intracellular_vc"
        return "intracellular_cc" if unit_low in _VOLTAGE_UNITS else "auxiliary"

    @staticmethod
    def _trial_sample_count(channel: Any, trial_idx: int) -> int:
        """Return sample count for *trial_idx* without retaining streamed trial arrays in RAM."""
        trials = getattr(channel, "data_trials", None)
        if isinstance(trials, list) and trial_idx < len(trials) and trials[trial_idx] is not None:
            return int(np.asarray(trials[trial_idx]).size)
        was_unloaded = getattr(channel, "loader", None) is not None
        if hasattr(channel, "get_data"):
            arr = channel.get_data(trial_idx)
            n_pts = int(arr.size) if arr is not None else 0
            if was_unloaded and hasattr(channel, "evict_loaded_trial"):
                channel.evict_loaded_trial(trial_idx)
            return n_pts
        return int(getattr(channel, "num_samples", 0) or 0)

    @staticmethod
    def resolve_channel_timeline(channel: Any, fallback_rate: float = 1000.0) -> Tuple[List[float], bool]:
        """Resolve monotonic non-overlapping per-trial ``starting_time`` values (and synthetic flag)."""
        n_trials = int(getattr(channel, "num_trials", 0) or len(getattr(channel, "data_trials", None) or []))
        if n_trials <= 0:
            return [], False
        rate = float(getattr(channel, "sampling_rate", 0.0) or fallback_rate or 1000.0)
        if rate <= 0:
            rate = 1000.0
        raw_starts = [NWBExporter._resolve_trial_t_start(channel, idx) for idx in range(n_trials)]
        if n_trials == 1:
            t0 = float(raw_starts[0]) if np.isfinite(raw_starts[0]) else 0.0
            return [t0], False
        durs = [max(NWBExporter._trial_sample_count(channel, idx) / rate, 1.0 / rate) for idx in range(n_trials)]
        non_overlapping = all(
            np.isfinite(raw_starts[i])
            and np.isfinite(raw_starts[i + 1])
            and raw_starts[i + 1] > raw_starts[i]
            and raw_starts[i + 1] >= raw_starts[i] + durs[i] - 1e-6
            for i in range(n_trials - 1)
        )
        if non_overlapping:
            return [float(x) for x in raw_starts], False
        base_t0 = float(raw_starts[0]) if np.isfinite(raw_starts[0]) else 0.0
        synth_starts: List[float] = []
        cursor = base_t0
        for dur in durs:
            synth_starts.append(float(cursor))
            cursor += float(dur)
        return synth_starts, True

    @staticmethod
    def write_ndx_custom_metric(
        nwbfile: Any,
        metric_name: str,
        sweep_indices: Sequence[int],
        values: Sequence[float],
        unit: str = "",
        description: str = "",
    ) -> None:
        """Write a custom per-sweep scalar metric table into ``/processing/analysis``."""
        if not HDMF_AVAILABLE or nwbfile is None or not len(values):
            return
        pm = (
            nwbfile.processing["analysis"]
            if "analysis" in nwbfile.processing
            else nwbfile.create_processing_module(
                name="analysis",
                description="Batch and interactive analysis results produced by Synaptipy.",
            )
        )
        safe_name = NWBExporter._sanitize_nwb_object_name(f"custom_{metric_name}", "custom_metric")
        if safe_name in pm.data_interfaces:
            return
        dt = DynamicTable(
            name=safe_name,
            description=description or f"Per-sweep metric '{metric_name}' ({unit or 'dimensionless'}).",
        )
        dt.add_column(name="sweep_index", description="Zero-based sweep index.")
        col_desc = f"{description} [unit: {unit}]".strip() if unit else (description or metric_name)
        dt.add_column(name="value", description=col_desc)
        for sw_i, val in zip(sweep_indices, values):
            dt.add_row(sweep_index=int(sw_i), value=float(val))
        pm.add(dt)

    @staticmethod
    def _prepare_scaled_float64(data: np.ndarray, scale: float = 1.0) -> np.ndarray:
        """Convert *data* to an owned ``float64`` array scaled by *scale* in a single allocation."""
        if scale == 1.0:
            return np.array(data, dtype=np.float64, copy=True)
        if isinstance(data, np.ndarray) and data.dtype == np.float64:
            return data * scale
        out = np.array(data, dtype=np.float64, copy=True)
        out *= scale
        return out

    @staticmethod
    def _wrap_h5_data_io(data: np.ndarray) -> Any:
        """Wrap traces with >= 1024 samples in chunked lossless gzip ``H5DataIO`` when available."""
        if H5_DATA_IO_CLS is not None and isinstance(data, np.ndarray) and data.ndim >= 1 and data.size >= 1024:
            return H5_DATA_IO_CLS(data=data, chunks=True, compression="gzip", compression_opts=4)
        return data

    @staticmethod
    def _make_stim_series(  # noqa: C901
        cmd_data: np.ndarray,
        cmd_units_raw: str,
        stim_name: str,
        description: str,
        ic_electrode: Any,
        rate: float,
        t_start: float,
        trial_idx: int,
        nwbfile: Any,
        stimulus_description: Optional[str] = None,
    ) -> Optional[Any]:
        """Create and register one NWB stimulus series; return it or None on failure.

        Unit conversion follows NWB best practice (SI: volts / amperes).
        Selects ``CurrentClampStimulusSeries`` for current-units commands and
        ``VoltageClampStimulusSeries`` for voltage-units commands.
        """
        units_lower = str(cmd_units_raw or "").strip().replace("\u00b5", "u").replace("\u03bc", "u").lower()
        scale = 1.0
        if units_lower in ("mv", "millivolt", "millivolts"):
            scale = 1e-3
            stim_unit = "volts"
            StimulusClass = VoltageClampStimulusSeries
        elif units_lower in ("v", "volt", "volts"):
            stim_unit = "volts"
            StimulusClass = VoltageClampStimulusSeries
        elif units_lower in ("uv", "microvolt", "microvolts"):
            scale = 1e-6
            stim_unit = "volts"
            StimulusClass = VoltageClampStimulusSeries
        elif units_lower in ("nv", "nanovolt", "nanovolts"):
            scale = 1e-9
            stim_unit = "volts"
            StimulusClass = VoltageClampStimulusSeries
        elif units_lower in ("a", "amp", "amps", "ampere", "amperes"):
            stim_unit = "amperes"
            StimulusClass = CurrentClampStimulusSeries
        elif units_lower in ("ma", "milliampere", "milliamperes"):
            scale = 1e-3
            stim_unit = "amperes"
            StimulusClass = CurrentClampStimulusSeries
        elif units_lower in ("ua", "microampere", "microamperes"):
            scale = 1e-6
            stim_unit = "amperes"
            StimulusClass = CurrentClampStimulusSeries
        elif units_lower in ("na", "nanoampere", "nanoamperes"):
            scale = 1e-9
            stim_unit = "amperes"
            StimulusClass = CurrentClampStimulusSeries
        elif units_lower in ("pa", "picoampere", "picoamperes"):
            scale = 1e-12
            stim_unit = "amperes"
            StimulusClass = CurrentClampStimulusSeries
        else:
            stim_unit = units_lower or "unknown"
            StimulusClass = CurrentClampStimulusSeries  # safe default
        cmd_export = NWBExporter._prepare_scaled_float64(np.asarray(cmd_data), scale=scale)
        try:
            stim_kwargs: Dict[str, Any] = dict(
                name=stim_name,
                data=NWBExporter._wrap_h5_data_io(cmd_export),
                unit=stim_unit,
                description=description,
                electrode=ic_electrode,
                rate=float(rate) if rate else 1000.0,
                starting_time=t_start,
                gain=1.0,
                sweep_number=np.uint64(trial_idx),
            )
            if stimulus_description:
                stim_kwargs["stimulus_description"] = str(stimulus_description)
            stim = StimulusClass(**stim_kwargs)
            nwbfile.add_stimulus(stim)
            return stim
        except Exception as exc:
            log.warning("Could not add stimulus series '%s': %s", stim_name, exc)
            return None

    @staticmethod
    def _build_stim_from_abf_epochs(
        epochs: Any,
        trial_idx: int,
        n_samples: int,
        holding_level: float = 0.0,
        pre_epoch_samples: int = 0,
    ) -> Optional[np.ndarray]:
        """Synthesize a command waveform from ABF EpochSections metadata.

        Epoch types: 1 = step, 2 = linear ramp.
        Returns a float64 array of length *n_samples*, or None when the epoch
        data cannot produce a non-zero waveform.
        """
        try:
            if not isinstance(epochs, (list, np.ndarray)) or len(epochs) == 0 or n_samples <= 0:
                return None
            waveform = np.full(n_samples, float(holding_level), dtype=np.float64)
            cursor = max(0, min(int(pre_epoch_samples), n_samples))
            prev_level = float(holding_level)
            for ep in epochs:
                ep_dict = ep if isinstance(ep, dict) else {}
                ep_type = int(ep_dict.get("nEpochType", 0))
                if ep_type == 0:
                    continue
                level = (
                    float(ep_dict.get("fEpochInitLevel", 0.0)) + float(ep_dict.get("fEpochLevelInc", 0.0)) * trial_idx
                )
                dur = int(ep_dict.get("lEpochInitDuration", 0)) + int(ep_dict.get("lEpochDurationInc", 0)) * trial_idx
                if dur <= 0:
                    continue
                end = min(cursor + dur, n_samples)
                seg_len = end - cursor
                if seg_len <= 0:
                    break
                if ep_type == 2 and seg_len > 1:
                    waveform[cursor:end] = np.linspace(prev_level, level, seg_len, dtype=np.float64)
                else:
                    waveform[cursor:end] = level
                prev_level = level
                cursor = end
                if cursor >= n_samples:
                    break
            return waveform if np.any(waveform != 0.0) else None
        except Exception:
            return None

    @staticmethod
    def _resolve_trial_t_start(channel: Any, trial_idx: int) -> float:
        """Return per-trial start time when available, falling back to channel.t_start."""
        t_starts = getattr(channel, "t_starts", None)
        if isinstance(t_starts, (list, tuple, np.ndarray)) and 0 <= trial_idx < len(t_starts):
            try:
                return float(t_starts[trial_idx])
            except (TypeError, ValueError):
                pass
        return float(getattr(channel, "t_start", 0.0) or 0.0)

    @staticmethod
    def _build_stim_from_protocol_map(  # noqa: C901
        recording: Any,
        channel: Any,
        trial_idx: int,
        n_samples: int,
        channel_rate: float,
        t_start: float,
    ) -> Optional[Tuple[np.ndarray, str]]:
        """Synthesize a stimulus waveform from user/session ``ProtocolMap`` assignments for *trial_idx*."""
        if n_samples <= 0 or channel_rate <= 0:
            return None
        proto_map = getattr(recording, "protocol_map", None)
        if proto_map is None and hasattr(recording, "metadata") and isinstance(recording.metadata, dict):
            raw_pm = recording.metadata.get("protocol_map")
            if isinstance(raw_pm, dict):
                try:
                    from ...core.protocols import ProtocolMap

                    proto_map = ProtocolMap.from_dict(raw_pm)
                except Exception:
                    proto_map = None
        if proto_map is None or not hasattr(proto_map, "assignments_for_trial"):
            return None

        assignments = proto_map.assignments_for_trial(trial_idx, include_annotations=True)
        if not assignments:
            return None

        resp_units = str(getattr(channel, "units", "") or "").strip().lower()
        default_units = "mV" if resp_units in ("pa", "picoampere", "picoamperes", "na", "ua", "a", "amperes") else "pA"
        waveform = np.zeros(n_samples, dtype=np.float64)
        stim_units = default_units
        populated = False

        for assignment in assignments:
            a_id = str(getattr(assignment, "assignment_id", "") or "")
            if a_id.startswith("implicit-signal-only-"):
                continue
            params = getattr(assignment, "parameters", None)
            if not isinstance(params, dict):
                continue
            if params.get("auto_detected") and "stimulus_times" not in params and "step_amplitude" not in params:
                continue

            family = str(getattr(assignment, "protocol_family", "") or "").strip().lower()
            explicit_u = params.get("stimulus_units") or params.get("units")
            if explicit_u:
                stim_units = str(explicit_u)
            elif any(k in params for k in ("amplitude_mv", "voltage_mv", "holding_mv")):
                stim_units = "mV"
            elif any(k in params for k in ("amplitude_pa", "current_pa", "holding_pa")):
                stim_units = "pA"

            holding = float(
                params.get(
                    "holding_level",
                    params.get("baseline_level", params.get("holding_pa", params.get("holding_mv", 0.0))),
                )
                or 0.0
            )
            if holding != 0.0 and not populated:
                waveform.fill(holding)

            trial_indices = tuple(getattr(assignment, "trial_indices", ()) or ())
            trial_pos = trial_indices.index(trial_idx) if trial_idx in trial_indices else trial_idx

            t_seg0 = getattr(assignment, "start_time", None)
            if t_seg0 is None:
                t_seg0 = params.get("stim_start_s", params.get("start_time"))
            t_seg1 = getattr(assignment, "end_time", None)
            if t_seg1 is None:
                t_seg1 = params.get("stim_end_s", params.get("end_time"))

            i0 = 0 if t_seg0 is None else max(0, min(n_samples, int(round((float(t_seg0) - t_start) * channel_rate))))
            i1 = (
                n_samples
                if t_seg1 is None
                else max(i0, min(n_samples, int(round((float(t_seg1) - t_start) * channel_rate))))
            )

            # Case A: Step or linear ramp assignment
            has_step_key = any(
                k in params
                for k in (
                    "step_amplitude",
                    "amplitude",
                    "amplitude_pa",
                    "amplitude_mv",
                    "current_pa",
                    "voltage_mv",
                    "step_levels",
                    "trial_amplitudes",
                    "ramp_end_level",
                )
            )
            if family in ("current_step", "voltage_step", "step", "ramp") or (
                has_step_key and family not in ("single_stim", "paired_pulse", "stimulus_train", "optogenetic")
            ):
                amp: Optional[float] = None
                for tbl_key in ("trial_amplitudes", "step_levels"):
                    tbl = params.get(tbl_key)
                    if isinstance(tbl, dict):
                        if trial_idx in tbl:
                            amp = float(tbl[trial_idx])
                        elif str(trial_idx) in tbl:
                            amp = float(tbl[str(trial_idx)])
                    elif isinstance(tbl, (list, tuple)) and 0 <= trial_pos < len(tbl):
                        amp = float(tbl[trial_pos])
                if amp is None:
                    raw_base = None
                    for k_amp in (
                        "step_amplitude",
                        "amplitude_pa",
                        "amplitude_mv",
                        "current_pa",
                        "voltage_mv",
                        "amplitude",
                    ):
                        if k_amp in params and params[k_amp] is not None:
                            raw_base = float(params[k_amp])
                            break
                    if raw_base is not None:
                        inc = float(params.get("step_increment", params.get("level_increment", 0.0)) or 0.0)
                        amp = raw_base + trial_pos * inc

                if i1 > i0:
                    is_ramp = (
                        family == "ramp"
                        or str(params.get("waveform", "")).lower() == "ramp"
                        or "ramp_end_level" in params
                    )
                    if is_ramp:
                        r_start = float(params.get("ramp_start_level", holding))
                        r_end = float(params.get("ramp_end_level", holding + (amp or 0.0)))
                        waveform[i0:i1] = np.linspace(r_start, r_end, i1 - i0, dtype=np.float64)
                        populated = True
                    elif amp is not None:
                        waveform[i0:i1] = holding + amp
                        populated = True
                continue

            # Case B: Discrete pulse / paired-pulse / stimulus-train / optogenetic timings
            onsets: List[float] = []
            raw_times = params.get("stimulus_times", params.get("stim_onsets_s"))
            if isinstance(raw_times, (list, tuple, np.ndarray)) and len(raw_times) > 0:
                onsets = [float(x) for x in raw_times]
            elif family == "paired_pulse" or "isi_ms" in params or "isi_s" in params:
                t_first = float(t_seg0 if t_seg0 is not None else params.get("first_onset_s", 0.0))
                isi_s = float(params["isi_s"]) if "isi_s" in params else float(params.get("isi_ms", 50.0)) / 1000.0
                onsets = [t_first, t_first + max(0.0, isi_s)]
            elif family == "stimulus_train" or ("stim_frequency_hz" in params and "n_pulses" in params):
                t_first = float(t_seg0 if t_seg0 is not None else params.get("first_onset_s", 0.0))
                freq = float(params.get("stim_frequency_hz", 10.0))
                n_p = int(params.get("n_pulses", 1))
                if freq > 0 and n_p > 0:
                    onsets = [t_first + k / freq for k in range(n_p)]
            elif family in ("single_stim", "optogenetic") and t_seg0 is not None:
                onsets = [float(t_seg0)]

            if onsets:
                pulse_amp = float(params.get("pulse_amplitude", params.get("amplitude", 1.0)) or 1.0)
                pulse_dur_s = float(params.get("pulse_duration_ms", 1.0) or 1.0) / 1000.0
                if t_seg1 is not None and len(onsets) == 1 and float(t_seg1) > onsets[0]:
                    pulse_dur_s = float(t_seg1) - onsets[0]
                width_n = max(1, int(round(pulse_dur_s * channel_rate)))
                for onset_s in onsets:
                    p0 = int(round((onset_s - t_start) * channel_rate))
                    p1 = min(n_samples, max(p0 + 1, p0 + width_n))
                    if 0 <= p0 < n_samples:
                        waveform[p0:p1] = holding + pulse_amp
                        populated = True

        if populated and np.any(waveform != 0.0):
            return waveform, stim_units
        return None

    @staticmethod
    def _resolve_stimulus_series(
        channel: Any,
        trial_idx: int,
        recording: Any,
        ic_electrode: Any,
        channel_rate: float,
        n_samples: int,
        nwbfile: Any,
        stim_base_override: Optional[str] = None,
        t_start_override: Optional[float] = None,
        stimulus_description: Optional[str] = None,
    ) -> "Tuple[Optional[Any], str]":
        """Resolve the stimulus series for one trial using a 3-step fallback."""
        base_lbl = stim_base_override or NWBExporter._sanitize_nwb_object_name(
            getattr(channel, "name", "") or "ch", "ch"
        )
        stim_name_base = f"{base_lbl}_stim_trial_{trial_idx:03d}"
        t_start = (
            float(t_start_override)
            if t_start_override is not None
            else NWBExporter._resolve_trial_t_start(channel, trial_idx)
        )
        raw_t_start = NWBExporter._resolve_trial_t_start(channel, trial_idx)

        # ------ Attempt 1: raw digitized command waveform ------
        raw_trials = getattr(channel, "current_data_trials", None)
        if raw_trials and trial_idx < len(raw_trials):
            cmd_data = raw_trials[trial_idx]
            if cmd_data is not None and np.asarray(cmd_data).size > 0:
                stim = NWBExporter._make_stim_series(
                    cmd_data,
                    (getattr(channel, "current_units", None) or "pA"),
                    stim_name_base,
                    "Raw digitized command waveform from acquisition hardware.",
                    ic_electrode,
                    channel_rate,
                    t_start,
                    trial_idx,
                    nwbfile,
                    stimulus_description=stimulus_description,
                )
                if stim is not None:
                    return stim, ""

        # ------ Attempt 2: synthetic from ABF epoch metadata ------
        abf_epochs = None
        holding_level = 0.0
        pre_epoch_samples = 0
        if hasattr(recording, "metadata") and isinstance(recording.metadata, dict):
            abf_epochs = recording.metadata.get("abf_epochs")
            holding_level = float(recording.metadata.get("abf_holding_level", 0.0) or 0.0)
            pre_epoch_samples = int(recording.metadata.get("abf_pre_epoch_samples", 0) or 0)
        if abf_epochs is not None:
            synth = NWBExporter._build_stim_from_abf_epochs(
                abf_epochs,
                trial_idx,
                n_samples,
                holding_level=holding_level,
                pre_epoch_samples=pre_epoch_samples,
            )
            if synth is not None:
                resp_units = (
                    str(getattr(channel, "units", "") or "")
                    .strip()
                    .replace("\u00b5", "u")
                    .replace("\u03bc", "u")
                    .lower()
                )
                synth_units = "mV" if resp_units in _CURRENT_UNITS else "pA"
                stim = NWBExporter._make_stim_series(
                    synth,
                    synth_units,
                    stim_name_base + "_synth",
                    "Synthetic stimulus array reconstructed from protocol metadata.",
                    ic_electrode,
                    channel_rate,
                    t_start,
                    trial_idx,
                    nwbfile,
                    stimulus_description=stimulus_description,
                )
                if stim is not None:
                    return stim, ""

        # ------ Attempt 2b: synthetic from ProtocolMap metadata ------
        pm_synth = NWBExporter._build_stim_from_protocol_map(
            recording,
            channel,
            trial_idx,
            n_samples,
            channel_rate,
            raw_t_start,
        )
        if pm_synth is not None:
            pm_wave, pm_units = pm_synth
            stim = NWBExporter._make_stim_series(
                pm_wave,
                pm_units,
                stim_name_base + "_protocol",
                "Synthetic stimulus array reconstructed from ProtocolMap metadata.",
                ic_electrode,
                channel_rate,
                t_start,
                trial_idx,
                nwbfile,
                stimulus_description=stimulus_description,
            )
            if stim is not None:
                return stim, ""

        # ------ Attempt 3: no stimulus available ------
        warning = "WARNING: No stimulus waveform captured during acquisition; command waveform is unavailable."
        return None, warning

    @staticmethod
    def _add_separated_spike_table_to_pm(
        pm: Any,
        raw: Dict[str, Any],
        chan_label: str,
        analysis_label: str,
        table_counts: Dict[str, int],
    ) -> None:
        """Write an independent ``{chan}_{analysis}_spikes`` DynamicTable when separated spikes exist."""
        sp_times_raw = raw.get("separated_spike_times")
        if sp_times_raw is None:
            return
        sp_times = np.asarray(sp_times_raw, dtype=np.float64)
        if sp_times.ndim != 1 or len(sp_times) == 0:
            return

        base_sp_name = f"{chan_label}_{analysis_label}_spikes"
        sfx = table_counts.get(base_sp_name, 0)
        table_counts[base_sp_name] = sfx + 1
        sp_tbl_name = f"{base_sp_name}_{sfx}" if sfx else base_sp_name
        n_sp = len(sp_times)

        sp_dt = DynamicTable(
            name=sp_tbl_name,
            description=f"Separated suprathreshold spikes for channel={chan_label}, analysis={analysis_label}.",
        )
        sp_dt.add_column(name="time_s", description="Action potential peak time in seconds relative to sweep onset.")
        sp_specs = (
            ("peak_value", raw.get("separated_spike_peaks"), "Raw signal value at spike peak."),
            ("threshold_value", raw.get("separated_spike_thresholds"), "Spike takeoff threshold in channel units."),
            ("amplitude", raw.get("separated_spike_amplitudes"), "Spike peak minus takeoff threshold amplitude."),
            ("half_width_ms", raw.get("separated_spike_half_widths_ms"), "Spike full-width at half-maximum (ms)."),
            ("cut_start_s", raw.get("separated_spike_cut_starts_s"), "Start of excised spike window (s)."),
            ("shoulder_end_s", raw.get("separated_spike_shoulder_ends_s"), "Spike-to-event shoulder timestamp (s)."),
            ("stim_to_peak_ms", raw.get("separated_spike_stim_to_peak_ms"), "Stimulus-to-spike-peak latency (ms)."),
            (
                "falloff_tau_ms",
                raw.get("separated_spike_falloff_taus_ms"),
                "Fitted intrinsic post-shoulder exponential fall-off time constant (ms).",
            ),
            (
                "spike_auc",
                raw.get("separated_spike_aucs"),
                "Spike and fitted exponential fall-off area under the curve (<unit>*ms).",
            ),
        )
        valid_sp_cols: List[Tuple[str, np.ndarray]] = []
        for col_n, raw_col, col_desc in sp_specs:
            if raw_col is None:
                continue
            c_arr = np.asarray(raw_col, dtype=np.float64)
            if c_arr.ndim == 1 and len(c_arr) == n_sp:
                sp_dt.add_column(name=col_n, description=col_desc)
                valid_sp_cols.append((col_n, c_arr))
        for r_i in range(n_sp):
            r_kw = {"time_s": float(sp_times[r_i])}
            for col_n, c_arr in valid_sp_cols:
                r_kw[col_n] = float(c_arr[r_i])
            sp_dt.add_row(**r_kw)
        pm.add(sp_dt)
        log.debug("NWB ProcessingModule: added separated spike table '%s' (%d rows)", sp_tbl_name, n_sp)

    @staticmethod
    def _coerce_nwb_1d_array(val: Any) -> Optional[np.ndarray]:
        """Convert *val* into a non-empty 1-D float64 array for NWB DynamicTable columns, or None."""
        if not isinstance(val, (list, tuple, np.ndarray)):
            return None
        try:
            arr = np.asarray(val, dtype=np.float64)
        except (TypeError, ValueError):
            return None
        return arr if (arr.ndim == 1 and arr.size > 0) else None

    @staticmethod
    def _sanitize_nwb_object_name(raw_name: str, fallback: str = "ch") -> str:
        """Sanitize HDF5/PyNWB object names so ``/`` or control characters never raise ValueError."""
        cleaned = re.sub(r"[/\\\x00-\x1f]+", "_", str(raw_name or "").strip()).strip("_")
        return cleaned or fallback

    @staticmethod
    def _filter_analysis_rows_for_recording(  # noqa: C901
        recording: Recording,
        analysis_results: Any,
        *,
        strict: bool = True,
    ) -> List[Dict[str, Any]]:
        """Filter *analysis_results* rows to those matching ``recording.source_file`` (preventing cross-cell bleed)."""
        raw_rows = analysis_results if isinstance(analysis_results, list) else [analysis_results]
        rows = [r for r in raw_rows if isinstance(r, dict)]
        if not rows:
            return []

        rec_src = getattr(recording, "source_file", None)
        rec_raw_str = str(rec_src or "").strip()
        if not rec_raw_str or rec_raw_str.lower() in ("unknown", "."):
            return rows

        rec_phys_str, rec_proto = rec_raw_str.split("::", 1) if "::" in rec_raw_str else (rec_raw_str, "")
        if not rec_proto:
            rec_proto = str(getattr(recording, "imported_protocol_label", "") or "").strip()
        rec_phys_canon = Path(rec_phys_str).expanduser().resolve(strict=False)
        rec_phys_name = Path(rec_phys_str).name
        rec_valid_names = {rec_phys_name, Path(rec_raw_str).name}
        if rec_proto:
            rec_valid_names.add(f"{rec_phys_name}::{rec_proto}")

        filtered: List[Dict[str, Any]] = []
        for row in rows:
            row_path = row.get("source_file_path") or row.get("file_path")
            row_name = row.get("source_file_name") or row.get("file_name") or row.get("file")
            if not row_path and not row_name:
                filtered.append(row)
                continue

            if row_path:
                rp_str = str(row_path).strip()
                rp_phys, rp_proto = rp_str.split("::", 1) if "::" in rp_str else (rp_str, "")
                if not rp_proto:
                    rp_proto = str(row.get("protocol") or "").strip()
                rp_canon = Path(rp_phys).expanduser().resolve(strict=False)
                if rp_canon != rec_phys_canon:
                    continue
                if rec_proto and rp_proto and rp_proto != rec_proto:
                    continue
                filtered.append(row)
                continue

            rn_str = str(row_name).strip()
            rn_base, rn_proto = rn_str.split("::", 1) if "::" in rn_str else (rn_str, "")
            if rn_str in rec_valid_names or Path(rn_base).name == rec_phys_name:
                if rec_proto and rn_proto and rn_proto != rec_proto:
                    continue
                filtered.append(row)

        if (
            not filtered
            and not strict
            and not Path(rec_phys_str).exists()
            and not any(r.get("source_file_path") or r.get("source_file_name") or r.get("file_path") for r in rows)
            and len({str(r.get("file_name") or r.get("file") or "") for r in rows}) == 1
        ):
            return rows
        return filtered

    @staticmethod
    def _add_curve_or_dwell_table_to_pm(
        pm: Any,
        raw: Dict[str, Any],
        chan_label: str,
        analysis_label: str,
        table_counts: Dict[str, int],
    ) -> None:
        """Write aligned 1-D curve, variance-mean, or single-channel dwell-time arrays into ``/processing/analysis``."""
        arrays = [
            (str(k), arr)
            for k, v in raw.items()
            if not str(k).startswith("_")
            and not str(k).startswith("separated_spike_")
            and (arr := NWBExporter._coerce_nwb_1d_array(v)) is not None
        ]
        if not arrays:
            return

        n_rows = len(arrays[0][1])
        aligned = [(k, a) for k, a in arrays if len(a) == n_rows]
        base_name = NWBExporter._sanitize_nwb_object_name(f"{chan_label}_{analysis_label}", "curve_table")
        suffix = table_counts.get(base_name, 0)
        table_counts[base_name] = suffix + 1
        tbl_name = f"{base_name}_{suffix}" if suffix else base_name

        dt = DynamicTable(
            name=tbl_name,
            description=f"Derived curve or dwell-time table for channel={chan_label}, analysis={analysis_label}.",
        )
        for col_name, _ in aligned:
            dt.add_column(
                name=col_name,
                description=f"Derived 1-D vector '{col_name}' exported by Synaptipy ({analysis_label}).",
            )
        for idx in range(n_rows):
            dt.add_row(**{col_name: float(col_arr[idx]) for col_name, col_arr in aligned})
        pm.add(dt)
        log.debug("NWB ProcessingModule: added curve/dwell table '%s' (%d rows)", tbl_name, n_rows)

    @staticmethod
    def _resolve_channel_for_row(recording: Optional[Recording], chan_label: str) -> Optional[Any]:
        """Locate the ``Channel`` matching *chan_label* by ID or display name."""
        if recording is None or not isinstance(getattr(recording, "channels", None), dict) or not recording.channels:
            return None
        if chan_label in recording.channels:
            return recording.channels[chan_label]
        for ch in recording.channels.values():
            if getattr(ch, "name", None) == chan_label or str(getattr(ch, "id", "")) == chan_label:
                return ch
        return next(iter(recording.channels.values()), None)

    @staticmethod
    def _lookup_trial_offset_for_channel(
        ch_obj: Optional[Any],
        trial_idx: int,
        timeline_by_chan: Optional[Dict[str, List[float]]],
    ) -> Tuple[float, float]:
        """Return ``(trial_offset_s, sweep_duration_s)`` for *ch_obj* at *trial_idx*."""
        if ch_obj is None or trial_idx < 0:
            return 0.0, 0.0
        ch_key = str(getattr(ch_obj, "id", ""))
        starts = (timeline_by_chan or {}).get(ch_key)
        if starts is not None and 0 <= trial_idx < len(starts):
            offset_s = float(starts[trial_idx])
        else:
            offset_s = NWBExporter._resolve_trial_t_start(ch_obj, trial_idx)
        fs_ch = float(getattr(ch_obj, "sampling_rate", 0.0) or 0.0)
        n_smp = NWBExporter._trial_sample_count(ch_obj, trial_idx) if fs_ch > 0 else 0
        dur_s = (n_smp / fs_ch) if (fs_ch > 0 and n_smp > 0) else 0.0
        return offset_s, dur_s

    @staticmethod
    def _offset_pooled_spikes_by_trial(
        sp_arr: np.ndarray,
        trial_vec_raw: Any,
        ch_obj: Optional[Any],
        timeline_by_chan: Optional[Dict[str, List[float]]],
    ) -> np.ndarray:
        """Offset pooled multi-trial spike times using per-spike ``trial_index`` provenance."""
        tr_arr = NWBExporter._coerce_nwb_1d_array(trial_vec_raw)
        if tr_arr is None or len(tr_arr) != len(sp_arr) or ch_obj is None:
            return sp_arr
        out = sp_arr.copy()
        for k, tr_f in enumerate(tr_arr):
            if not np.isfinite(tr_f) or int(tr_f) < 0:
                continue
            off_s, dur_s = NWBExporter._lookup_trial_offset_for_channel(ch_obj, int(tr_f), timeline_by_chan)
            if off_s > 0.0 and (dur_s <= 0.0 or out[k] <= dur_s + 1e-6):
                out[k] += off_s
        return out

    @staticmethod
    def _normalize_single_unit_spike_vector(
        sp_raw: Any,
        tr_vec_raw: Any,
        trial_idx: int,
        trial_offset_s: float,
        sweep_dur_s: float,
        ch_obj: Optional[Any],
        timeline_by_chan: Optional[Dict[str, List[float]]],
    ) -> Optional[np.ndarray]:
        """Convert one spike timestamp vector into sorted session-global timestamps."""
        if sp_raw is None:
            return None
        raw_vec = np.asarray(sp_raw, dtype=np.float64).ravel()
        finite_mask = np.isfinite(raw_vec)
        sp_arr = raw_vec[finite_mask]
        if sp_arr.size == 0:
            return None
        if trial_idx >= 0:
            if trial_offset_s > 0.0 and (sweep_dur_s <= 0.0 or float(np.max(sp_arr)) <= sweep_dur_s + 1e-6):
                sp_arr = sp_arr + trial_offset_s
        elif tr_vec_raw is not None:
            tr_sub = np.asarray(tr_vec_raw).ravel()
            if tr_sub.size == raw_vec.size:
                sp_arr = NWBExporter._offset_pooled_spikes_by_trial(
                    sp_arr, tr_sub[finite_mask], ch_obj, timeline_by_chan
                )
        return np.sort(sp_arr)

    @staticmethod
    def _extract_unit_entries_from_rows(
        rows: List[Any],
        recording: Optional[Recording] = None,
        timeline_by_chan: Optional[Dict[str, List[float]]] = None,
    ) -> List[Tuple[str, str, int, np.ndarray]]:
        """Extract ``(channel_name, analysis_name, trial_index, sorted_session_spike_times)`` tuples from *rows*."""
        unit_entries: List[Tuple[str, str, int, np.ndarray]] = []
        for row_idx, row in enumerate(rows):
            if not isinstance(row, dict):
                continue
            raw = row.get("_raw_arrays") if isinstance(row.get("_raw_arrays"), dict) else {}
            metrics_d = row.get("metrics") if isinstance(row.get("metrics"), dict) else {}
            chan_label = str(row.get("channel_name") or row.get("channel") or row.get("channel_id") or "ch")
            analysis_label = str(
                row.get("analysis") or row.get("analysis_type") or row.get("analysis_name") or "spike_detection"
            )
            raw_trial = row.get("trial_index", row.get("sweep", -1))
            try:
                trial_idx = int(raw_trial) if raw_trial is not None else -1
            except (TypeError, ValueError):
                trial_idx = row_idx

            ch_obj = NWBExporter._resolve_channel_for_row(recording, chan_label) if recording is not None else None
            off_s, dur_s = NWBExporter._lookup_trial_offset_for_channel(ch_obj, trial_idx, timeline_by_chan)
            primary_sp = raw.get("spike_times") if raw.get("spike_times") is not None else metrics_d.get("spike_times")
            for sp_raw, tr_vec_raw, src_label in (
                (primary_sp, raw.get("spike_trial_indices", raw.get("event_trial_indices")), analysis_label),
                (
                    raw.get("separated_spike_times"),
                    raw.get("separated_spike_trial_indices"),
                    f"{analysis_label}_separated_spikes",
                ),
            ):
                sorted_sp = NWBExporter._normalize_single_unit_spike_vector(
                    sp_raw, tr_vec_raw, trial_idx, off_s, dur_s, ch_obj, timeline_by_chan
                )
                if sorted_sp is not None:
                    unit_entries.append((chan_label, src_label, trial_idx, sorted_sp))
        return unit_entries

    @staticmethod
    def _resolve_unit_obs_interval(
        ch_obj: Optional[Any],
        trial_idx: int,
        sp_t: np.ndarray,
        timeline_by_chan: Optional[Dict[str, List[float]]],
    ) -> List[List[float]]:
        """Compute ``[[t_start, t_stop]]`` ``obs_intervals`` enclosing *sp_t* for NWB ``Units`` compliance."""
        sp_min, sp_max = float(np.min(sp_t)), float(np.max(sp_t))
        if ch_obj is not None and trial_idx >= 0:
            off_s, dur_s = NWBExporter._lookup_trial_offset_for_channel(ch_obj, trial_idx, timeline_by_chan)
            t0 = min(off_s, sp_min)
            t1 = max(off_s + (dur_s if dur_s > 0.0 else 1e-3), sp_max + 1e-6)
            return [[float(t0), float(t1)]]
        if ch_obj is not None:
            n_tr = int(getattr(ch_obj, "num_trials", 0) or len(getattr(ch_obj, "data_trials", None) or []))
            if n_tr > 0:
                last_off, last_dur = NWBExporter._lookup_trial_offset_for_channel(ch_obj, n_tr - 1, timeline_by_chan)
                first_off, _ = NWBExporter._lookup_trial_offset_for_channel(ch_obj, 0, timeline_by_chan)
                t0 = min(first_off, sp_min)
                t1 = max(last_off + (last_dur if last_dur > 0.0 else 1e-3), sp_max + 1e-6)
                return [[float(t0), float(t1)]]
        return [[float(min(0.0, sp_min)), float(max(sp_max + 1e-3, 1e-3))]]

    @staticmethod
    def _populate_units_table(
        nwbfile: Any,
        rows: List[Any],
        recording: Optional[Recording] = None,
        timeline_by_chan: Optional[Dict[str, List[float]]] = None,
    ) -> None:
        """Populate top-level ``nwbfile.units`` whenever *rows* contain detected or separated spike timestamps."""
        unit_entries = NWBExporter._extract_unit_entries_from_rows(
            rows, recording=recording, timeline_by_chan=timeline_by_chan
        )
        if not unit_entries:
            return

        try:
            existing_cols = set(getattr(nwbfile.units, "colnames", ()) or ()) if nwbfile.units is not None else set()
            if "channel_name" not in existing_cols:
                nwbfile.add_unit_column(name="channel_name", description="Source recording channel name or identifier.")
            if "analysis_name" not in existing_cols:
                nwbfile.add_unit_column(
                    name="analysis_name", description="SynaptiPy analysis module that detected the spike times."
                )
            if "trial_index" not in existing_cols:
                nwbfile.add_unit_column(
                    name="trial_index",
                    description="Zero-based trial/sweep index (-1 when aggregated across the recording).",
                )
            for ch_lbl, an_lbl, tr_i, sp_t in unit_entries:
                ch_obj = NWBExporter._resolve_channel_for_row(recording, ch_lbl) if recording is not None else None
                obs_iv = NWBExporter._resolve_unit_obs_interval(ch_obj, int(tr_i), sp_t, timeline_by_chan)
                nwbfile.add_unit(
                    spike_times=sp_t,
                    obs_intervals=obs_iv,
                    channel_name=ch_lbl,
                    analysis_name=an_lbl,
                    trial_index=int(tr_i),
                )
            log.debug("NWB Units table: populated %d unit row(s).", len(unit_entries))
        except Exception as exc_u:
            log.warning("NWB Units table population failed (non-fatal): %s", exc_u)

    @staticmethod
    def _build_subject(session_metadata: Dict[str, Any], recording: Recording) -> Optional[Any]:
        """Construct an NWB ``Subject`` with normalized species, strain, age_reference, and date_of_birth."""
        subj_id = session_metadata.get("subject_id")
        if not subj_id:
            return None
        try:
            from pynwb.file import Subject

            rec_meta = recording.metadata if isinstance(getattr(recording, "metadata", None), dict) else {}
            norm_species = NWBExporter.normalize_species(
                session_metadata.get("species") if "species" in session_metadata else rec_meta.get("species")
            )
            dob_dt = None
            try:
                dob_dt = NWBExporter.parse_date_of_birth(
                    session_metadata.get("date_of_birth", rec_meta.get("date_of_birth"))
                )
            except ValueError:
                dob_dt = None
            subj_kwargs: Dict[str, Any] = dict(
                subject_id=str(subj_id),
                species=norm_species,
                sex=str(session_metadata.get("sex") or rec_meta.get("sex") or "U"),
                age=session_metadata.get("age") or rec_meta.get("age"),
                description=session_metadata.get("subject_description") or rec_meta.get("subject_description"),
                genotype=session_metadata.get("genotype") or rec_meta.get("genotype"),
                weight=session_metadata.get("weight") or rec_meta.get("weight"),
                strain=session_metadata.get("strain") or rec_meta.get("strain"),
            )
            if dob_dt is not None:
                subj_kwargs["date_of_birth"] = dob_dt
            age_ref = session_metadata.get("age_reference") or rec_meta.get("age_reference")
            if age_ref and subj_kwargs.get("age"):
                subj_kwargs["age__reference"] = str(age_ref)
            return Subject(**subj_kwargs)
        except Exception as e_subj:
            log.error(f"Failed to create Subject object: {e_subj}")
            return None

    @staticmethod
    def _resolve_finite_temperature_c(recording: Recording, session_metadata: Dict[str, Any]) -> Optional[float]:
        """Resolve finite recording temperature in Celsius from session_metadata or Recording."""
        rec_meta = recording.metadata if isinstance(getattr(recording, "metadata", None), dict) else {}
        candidates = (
            session_metadata.get("recording_temperature"),
            getattr(recording, "recording_temperature", None),
            rec_meta.get("recording_temperature"),
        )
        raw_temp = next((c for c in candidates if c is not None), None)
        if raw_temp is None:
            return None
        try:
            parsed = float(raw_temp)
            return parsed if np.isfinite(parsed) else None
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _compose_nwb_notes(
        recording: Recording,
        session_metadata: Dict[str, Any],
        used_synthetic_timeline: bool,
    ) -> str:
        """Build backward-compatible human-readable provenance summary lines for ``NWBFile.notes``."""
        notes_list: List[str] = []
        if session_metadata.get("notes"):
            notes_list.append(str(session_metadata["notes"]))
        src_obj = getattr(recording, "source_file", None)
        source_file_name = src_obj.name if isinstance(src_obj, Path) else Path(str(src_obj or "Unknown")).name
        notes_list.append(f"Original file: {source_file_name}")
        proto_lbl = session_metadata.get("protocol") or getattr(recording, "imported_protocol_label", None)
        if proto_lbl:
            notes_list.append(f"Imported protocol label: {proto_lbl}")
        rec_temp_val = NWBExporter._resolve_finite_temperature_c(recording, session_metadata)
        if rec_temp_val is not None:
            notes_list.append(
                f"Recording temperature: {rec_temp_val:.1f} degC "
                "(account for Q10 kinetic scaling when comparing across preparations)"
            )
        else:
            notes_list.append("Recording temperature: not specified")
        rec_meta = recording.metadata if isinstance(getattr(recording, "metadata", None), dict) else {}
        ljp_mv = session_metadata.get("liquid_junction_potential_mv", rec_meta.get("liquid_junction_potential_mv"))
        if ljp_mv is not None:
            try:
                notes_list.append(f"Liquid junction potential (mV): {float(ljp_mv):.3f}")
            except (TypeError, ValueError):
                pass
        if session_metadata.get("filter_params"):
            notes_list.append(f"Digital filter provenance: {session_metadata['filter_params']}")
        if used_synthetic_timeline:
            notes_list.append(f"Timeline provenance: {SYNAPTIPY_SYNTHETIC_TIMELINE_TAG}")
        return "\n".join(notes_list)

    @staticmethod
    def _build_nwbfile_object(
        recording: Recording,
        session_metadata: Dict[str, Any],
        start_time: datetime,
        subject: Optional[Any],
        notes_combined: str,
    ) -> Any:
        """Instantiate ``NWBFile`` with typed provenance fields and normalized experimenter list."""
        rec_meta = recording.metadata if isinstance(getattr(recording, "metadata", None), dict) else {}
        exp_list = NWBExporter.normalize_experimenter(
            session_metadata.get("experimenter")
            if session_metadata.get("experimenter") is not None
            else rec_meta.get("experimenter")
        )
        proto_val = (
            session_metadata.get("protocol")
            or getattr(recording, "imported_protocol_label", None)
            or rec_meta.get("protocol")
        )
        kw_raw = session_metadata.get("keywords", rec_meta.get("keywords"))
        kw_list = (
            [s.strip() for s in str(kw_raw).split(",") if s.strip()]
            if isinstance(kw_raw, str)
            else ([str(x) for x in kw_raw if str(x).strip()] if isinstance(kw_raw, (list, tuple)) else None)
        )
        nwb_kwargs: Dict[str, Any] = dict(
            session_description=session_metadata["session_description"],
            identifier=session_metadata["identifier"],
            session_start_time=start_time,
            experimenter=exp_list,
            lab=session_metadata.get("lab") or rec_meta.get("lab"),
            institution=session_metadata.get("institution") or rec_meta.get("institution"),
            session_id=session_metadata.get("session_id") or rec_meta.get("session_id"),
            notes=notes_combined,
            subject=subject,
            protocol=str(proto_val) if proto_val else None,
            pharmacology=session_metadata.get("pharmacology") or rec_meta.get("pharmacology"),
            slices=session_metadata.get("slices") or rec_meta.get("slices"),
            experiment_description=(
                session_metadata.get("experiment_description") or rec_meta.get("experiment_description")
            ),
            keywords=kw_list or None,
            was_generated_by=np.array([["Synaptipy", str(_SYNAPTIPY_VERSION)]], dtype=str),
        )
        return NWBFile(**nwb_kwargs)

    @staticmethod
    def _create_or_get_icephys_electrode(
        nwbfile: Any,
        device: Any,
        channel: Any,
        chan_id: Any,
        recording: Recording,
        session_metadata: Dict[str, Any],
    ) -> Optional[Any]:
        """Create or retrieve an ``IntracellularElectrode`` enriched with access resistance, cell_id, and slice."""
        electrode_name = f"electrode_{NWBExporter._sanitize_nwb_object_name(str(chan_id), '0')}"
        if electrode_name in nwbfile.icephys_electrodes:
            return nwbfile.icephys_electrodes[electrode_name]

        elec_desc_def = session_metadata.get("electrode_description_default", "Recording Pipette")
        elec_loc_def = session_metadata.get("electrode_location_default", "Unknown")
        elec_filt_def = session_metadata.get("electrode_filtering_default", "unknown")
        ch_meta = channel.metadata if isinstance(getattr(channel, "metadata", None), dict) else {}
        rec_meta = recording.metadata if isinstance(getattr(recording, "metadata", None), dict) else {}

        electrode_params: Dict[str, Any] = {
            "name": electrode_name,
            "description": str(getattr(channel, "electrode_description", None) or elec_desc_def),
            "device": device,
            "location": str(getattr(channel, "electrode_location", None) or elec_loc_def),
            "filtering": str(
                getattr(channel, "electrode_filtering", None) or ch_meta.get("filtering") or elec_filt_def
            ),
        }
        ic_res = getattr(channel, "electrode_resistance", None) or ch_meta.get("electrode_resistance")
        ic_seal = getattr(channel, "electrode_seal", None) or ch_meta.get("electrode_seal")
        init_ra = ch_meta.get("initial_access_resistance")
        if init_ra is None and ch_meta.get("r_series_mohm") is not None:
            init_ra = f"{float(ch_meta['r_series_mohm']):.3f} MOhm"
        cell_id = ch_meta.get("cell_id") or getattr(recording, "cell_id", None) or rec_meta.get("cell_id")
        slice_str = ch_meta.get("slice") or session_metadata.get("slices") or rec_meta.get("slices")
        if ic_res is not None:
            electrode_params["resistance"] = str(ic_res)
        if ic_seal is not None:
            electrode_params["seal"] = str(ic_seal)
        if init_ra is not None:
            electrode_params["initial_access_resistance"] = str(init_ra)
        if cell_id is not None:
            electrode_params["cell_id"] = str(cell_id)
        if slice_str is not None:
            electrode_params["slice"] = str(slice_str)
        try:
            return nwbfile.create_icephys_electrode(**electrode_params)
        except Exception as e_elec:
            log.error(f"Failed to create electrode '{electrode_name}': {e_elec}")
            return None

    @staticmethod
    def _resolve_trial_protocol_label(
        recording: Recording,
        trial_idx: int,
        fallback_label: str,
        session_protocol: Optional[str] = None,
    ) -> str:
        """Resolve the protocol / stimulus_type label for *trial_idx*."""
        proto_map = getattr(recording, "protocol_map", None)
        if proto_map is not None and hasattr(proto_map, "assignments_for_trial"):
            assigns = [
                a
                for a in proto_map.assignments_for_trial(trial_idx, include_annotations=False)
                if not str(getattr(a, "assignment_id", "")).startswith("implicit-signal-only-")
            ]
            if assigns:
                fam = str(getattr(assigns[0], "protocol_family", "") or "").strip()
                if fam:
                    return fam
        rec_meta = recording.metadata if isinstance(getattr(recording, "metadata", None), dict) else {}
        trial_protos = rec_meta.get("trial_protocols")
        if isinstance(trial_protos, (list, tuple)) and 0 <= trial_idx < len(trial_protos) and trial_protos[trial_idx]:
            return str(trial_protos[trial_idx])
        if isinstance(trial_protos, dict):
            val = trial_protos.get(trial_idx, trial_protos.get(str(trial_idx)))
            if val:
                return str(val)
        imp = session_protocol or getattr(recording, "imported_protocol_label", None) or rec_meta.get("protocol")
        return str(imp) if imp else fallback_label

    @staticmethod
    def _extract_clamp_telemetry_kwargs(channel: Any, recording: Recording, is_vc: bool) -> Dict[str, Any]:
        """Extract optional finite float hardware clamp-compensation telemetry in SI units."""
        ch_meta = channel.metadata if isinstance(getattr(channel, "metadata", None), dict) else {}
        rec_meta = recording.metadata if isinstance(getattr(recording, "metadata", None), dict) else {}
        keys = (
            (
                "capacitance_fast",
                "capacitance_slow",
                "whole_cell_capacitance_comp",
                "whole_cell_series_resistance_comp",
                "resistance_comp_bandwidth",
                "resistance_comp_correction",
                "resistance_comp_prediction",
            )
            if is_vc
            else ("bias_current", "bridge_balance", "capacitance_compensation")
        )
        out: Dict[str, Any] = {}
        for key in keys:
            val = ch_meta.get(key, rec_meta.get(key))
            if val is None:
                continue
            try:
                f_val = float(val)
                if np.isfinite(f_val):
                    out[key] = f_val
            except (TypeError, ValueError):
                continue
        return out

    @staticmethod
    def _ensure_ophys_context(
        nwbfile: Any,
        device: Any,
        recording: Recording,
        session_metadata: Dict[str, Any],
        channel_rate: float,
        ophys_ctx: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Lazily create ``ImagingPlane``, ``/processing/ophys``, and ``PlaneSegmentation`` containers."""
        if "plane_segmentation" in ophys_ctx:
            return ophys_ctx
        rec_meta = recording.metadata if isinstance(getattr(recording, "metadata", None), dict) else {}
        em_nm = float(session_metadata.get("emission_lambda") or rec_meta.get("emission_lambda") or 510.0)
        ex_nm = float(session_metadata.get("excitation_lambda") or rec_meta.get("excitation_lambda") or 488.0)
        indicator = str(session_metadata.get("indicator") or rec_meta.get("indicator") or "unknown")
        loc = str(
            session_metadata.get("imaging_location")
            or rec_meta.get("imaging_location")
            or session_metadata.get("electrode_location_default")
            or "Unknown"
        )
        opt_chan = OpticalChannel(
            name="OpticalChannel",
            description=f"Optical emission channel ({em_nm:.1f} nm).",
            emission_lambda=em_nm,
        )
        imaging_plane = nwbfile.create_imaging_plane(
            name="ImagingPlane",
            optical_channel=opt_chan,
            description="1D optical ROI trace imaging plane exported by Synaptipy.",
            device=device,
            excitation_lambda=ex_nm,
            indicator=indicator,
            location=loc,
            imaging_rate=float(channel_rate) if channel_rate and channel_rate > 0 else 30.0,
        )
        ophys_pm = (
            nwbfile.processing["ophys"]
            if "ophys" in nwbfile.processing
            else nwbfile.create_processing_module(
                name="ophys",
                description="Optical physiology ROI segmentation and responses exported by Synaptipy.",
            )
        )
        img_seg = ImageSegmentation(name="ImageSegmentation")
        ps = img_seg.create_plane_segmentation(
            name="PlaneSegmentation",
            description="1D trace ROI segmentation; 2D spatial pixel masks were not recorded.",
            imaging_plane=imaging_plane,
        )
        ophys_pm.add(img_seg)
        ophys_ctx["ophys_pm"] = ophys_pm
        ophys_ctx["plane_segmentation"] = ps
        ophys_ctx["roi_count"] = 0
        return ophys_ctx

    @staticmethod
    def _allocate_ophys_roi_region(
        nwbfile: Any,
        device: Any,
        recording: Recording,
        channel: Any,
        session_metadata: Dict[str, Any],
        channel_rate: float,
        ophys_ctx: Dict[str, Any],
    ) -> Any:
        """Register a 1x1 placeholder pixel_mask ROI row for *channel* and return its ``DynamicTableRegion``."""
        NWBExporter._ensure_ophys_context(nwbfile, device, recording, session_metadata, channel_rate, ophys_ctx)
        ps = ophys_ctx["plane_segmentation"]
        roi_idx = int(ophys_ctx["roi_count"])
        ps.add_roi(pixel_mask=[(roi_idx, 0, 1.0)])
        ophys_ctx["roi_count"] = roi_idx + 1
        return ps.create_roi_table_region(
            description=f"1D trace ROI for channel '{getattr(channel, 'name', roi_idx)}' (spatial mask not recorded).",
            region=[roi_idx],
        )

    @staticmethod
    def _write_ophys_trial_series(
        ophys_ctx: Dict[str, Any],
        roi_region: Any,
        ts_name: str,
        ts_desc: str,
        opt_data: np.ndarray,
        raw_chan_unit: str,
        channel_rate: float,
        trial_t_start: float,
        comments: str,
    ) -> bool:
        """Write one optical trial into ``DfOverF`` or ``Fluorescence`` under ``/processing/ophys``."""
        unit_low = raw_chan_unit.strip().replace("\u00b5", "u").replace("\u03bc", "u").lower()
        use_dff = unit_low in _DF_OVER_F_UNITS
        container_key = "df_over_f" if use_dff else "fluorescence"
        if container_key not in ophys_ctx:
            container = DfOverF(name="DfOverF") if use_dff else Fluorescence(name="Fluorescence")
            ophys_ctx["ophys_pm"].add(container)
            ophys_ctx[container_key] = container
        data_2d = opt_data.reshape(-1, 1)
        rrs = RoiResponseSeries(
            name=ts_name,
            description=ts_desc,
            data=NWBExporter._wrap_h5_data_io(data_2d),
            rois=roi_region,
            unit=raw_chan_unit or ("dF/F" if use_dff else "a.u."),
            rate=float(channel_rate) if channel_rate else 1.0,
            starting_time=trial_t_start,
            conversion=1.0,
            comments=comments or "no comments",
        )
        ophys_ctx[container_key].add_roi_response_series(rrs)
        return True

    @staticmethod
    def _scale_electrical_unit(raw_unit: str) -> Tuple[float, str, Any]:
        """Map an electrical unit string to ``(scale_to_si, si_unit_name, PatchClampSeriesSubclass)``."""
        u_low = raw_unit.strip().replace("\u00b5", "u").replace("\u03bc", "u").lower()
        voltage_scales = {
            "mv": 1e-3,
            "millivolt": 1e-3,
            "millivolts": 1e-3,
            "v": 1.0,
            "volt": 1.0,
            "volts": 1.0,
            "uv": 1e-6,
            "microvolt": 1e-6,
            "microvolts": 1e-6,
            "nv": 1e-9,
            "nanovolt": 1e-9,
            "nanovolts": 1e-9,
        }
        current_scales = {
            "pa": 1e-12,
            "picoampere": 1e-12,
            "picoamperes": 1e-12,
            "na": 1e-9,
            "nanoampere": 1e-9,
            "nanoamperes": 1e-9,
            "ua": 1e-6,
            "microampere": 1e-6,
            "microamperes": 1e-6,
            "ma": 1e-3,
            "milliampere": 1e-3,
            "milliamperes": 1e-3,
            "a": 1.0,
            "amp": 1.0,
            "amps": 1.0,
            "ampere": 1.0,
            "amperes": 1.0,
        }
        if u_low in voltage_scales:
            return voltage_scales[u_low], "volts", CurrentClampSeries
        if u_low in current_scales:
            return current_scales[u_low], "amperes", VoltageClampSeries
        return 1.0, raw_unit or "unknown", PatchClampSeries

    @staticmethod
    def _write_non_icephys_trial(
        nwbfile: Any,
        role: str,
        ts_name: str,
        ts_desc: str,
        trial_data: np.ndarray,
        raw_chan_unit: str,
        channel_rate: float,
        trial_t_start: float,
        comments: str,
    ) -> bool:
        """Write a ``ttl_stimulus`` (``/stimulus/presentation``) or ``auxiliary`` (``/acquisition``) TimeSeries."""
        scale_si, si_unit, cls_match = NWBExporter._scale_electrical_unit(raw_chan_unit)
        is_elec = cls_match is not PatchClampSeries
        export_arr = NWBExporter._prepare_scaled_float64(trial_data, scale=scale_si if is_elec else 1.0)
        final_unit = si_unit if is_elec else (raw_chan_unit or "a.u.")
        ts = TimeSeries(
            name=ts_name,
            description=ts_desc,
            data=NWBExporter._wrap_h5_data_io(export_arr),
            unit=final_unit,
            rate=float(channel_rate) if channel_rate else 1000.0,
            starting_time=trial_t_start,
            conversion=1.0,
            comments=comments or "no comments",
        )
        if role == "ttl_stimulus":
            nwbfile.add_stimulus(ts)
        else:
            nwbfile.add_acquisition(ts)
        return True

    @staticmethod
    def _add_grouped_icephys_hierarchy(
        nwbfile: Any,
        icr_rows_by_trial: Dict[int, List[int]],
        trial_proto_by_idx: Dict[int, str],
        fallback_stim_type: str,
    ) -> None:
        """Populate ``SimultaneousRecordingsTable`` and protocol-segmented ``SequentialRecordingsTable`` rows."""
        if not icr_rows_by_trial:
            return
        try:
            segments: List[Tuple[str, List[int]]] = []
            for tr_key in sorted(icr_rows_by_trial.keys()):
                sim_r = int(nwbfile.add_icephys_simultaneous_recording(recordings=icr_rows_by_trial[tr_key]))
                proto_lbl = trial_proto_by_idx.get(tr_key) or fallback_stim_type
                if segments and segments[-1][0] == proto_lbl:
                    segments[-1][1].append(sim_r)
                else:
                    segments.append((proto_lbl, [sim_r]))
            seq_rows = [
                int(nwbfile.add_icephys_sequential_recording(simultaneous_recordings=s_rows, stimulus_type=p_lbl))
                for p_lbl, s_rows in segments
            ]
            rep_row = nwbfile.add_icephys_repetition(sequential_recordings=seq_rows)
            nwbfile.add_icephys_experimental_condition(repetitions=[int(rep_row)])
        except Exception as e_rep:
            log.debug("NWB icephys simultaneous/sequential/repetition grouping skipped: %s", e_rep)

    @staticmethod
    def _extract_event_trial_indices(n_ev: int, raw: Dict[str, Any], row: Dict[str, Any]) -> Optional[np.ndarray]:
        """Extract an integer ``trial_index`` vector of length *n_ev*, or None when unavailable."""
        tr_vec = NWBExporter._coerce_nwb_1d_array(
            raw.get("event_trial_indices", raw.get("spike_trial_indices", raw.get("trial_indices")))
        )
        if tr_vec is not None and len(tr_vec) == n_ev and np.all(np.isfinite(tr_vec)):
            return tr_vec.astype(np.int64)
        raw_tr = row.get("trial_index", row.get("sweep"))
        if raw_tr is None:
            return None
        try:
            tr_int = int(raw_tr)
            return np.full(n_ev, tr_int, dtype=np.int64) if tr_int >= 0 else None
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _resolve_event_trial_and_session_times(
        times_arr: np.ndarray,
        raw: Dict[str, Any],
        row: Dict[str, Any],
        ch_obj: Optional[Any],
        timeline_by_chan: Dict[str, List[float]],
    ) -> Tuple[Optional[np.ndarray], np.ndarray]:
        """Compute optional per-event ``trial_index`` array and monotonic ``session_time_s`` vector."""
        trial_indices = NWBExporter._extract_event_trial_indices(len(times_arr), raw, row)
        session_times = times_arr.copy()
        if ch_obj is None:
            return trial_indices, session_times
        if trial_indices is not None:
            for idx, tr_i in enumerate(trial_indices):
                off_s, dur_s = NWBExporter._lookup_trial_offset_for_channel(ch_obj, int(tr_i), timeline_by_chan)
                if off_s > 0.0 and (dur_s <= 0.0 or session_times[idx] <= dur_s + 1e-6):
                    session_times[idx] += off_s
        else:
            off0, _ = NWBExporter._lookup_trial_offset_for_channel(ch_obj, 0, timeline_by_chan)
            if off0 > 0.0:
                session_times = session_times + off0
        return trial_indices, session_times

    @staticmethod
    def _read_and_release_trial_array(channel: Channel, trial_idx: int) -> Optional[np.ndarray]:
        """Load one sweep as an owned float64 array and evict lazy-streamed buffers immediately."""
        trials = getattr(channel, "data_trials", None)
        was_unloaded = bool(
            getattr(channel, "loader", None) is not None
            and (not trials or trial_idx >= len(trials) or trials[trial_idx] is None)
        )
        trial_data = (
            channel.get_data(trial_idx)
            if hasattr(channel, "get_data")
            else (trials[trial_idx] if trials and trial_idx < len(trials) else None)
        )
        if trial_data is None or trial_data.size == 0:
            return None
        owned = np.array(trial_data, dtype=np.float64, copy=True)
        if was_unloaded:
            if hasattr(channel, "evict_loaded_trial"):
                channel.evict_loaded_trial(trial_idx)
            elif trials and trial_idx < len(trials):
                trials[trial_idx] = None
        return owned

    @staticmethod
    def _resolve_patch_series_class_and_unit(raw_chan_unit: str, role: str) -> Tuple[float, str, Any]:
        """Resolve ``(scale_si, final_units, SeriesClass)`` honoring explicit CC/VC role overrides."""
        scale_si, final_units, series_cls = NWBExporter._scale_electrical_unit(raw_chan_unit)
        if role == "intracellular_vc" and series_cls is not VoltageClampSeries:
            return (scale_si if final_units == "amperes" else 1.0), "amperes", VoltageClampSeries
        if role == "intracellular_cc" and series_cls is not CurrentClampSeries:
            return (scale_si if final_units == "volts" else 1.0), "volts", CurrentClampSeries
        return scale_si, final_units, series_cls

    @staticmethod
    def _write_icephys_trial_series(
        nwbfile: Any,
        recording: Recording,
        channel: Channel,
        ic_electrode: Any,
        chan_ts_base: str,
        role: str,
        trial_idx: int,
        trial_arr: np.ndarray,
        raw_chan_unit: str,
        channel_rate: float,
        t_start: float,
        comments: str,
        session_protocol: Optional[str],
        icr_rows_by_trial: Dict[int, List[int]],
        trial_proto_by_idx: Dict[int, str],
    ) -> Tuple[bool, str]:
        """Write one intracellular sweep + stimulus + IntracellularRecordingsTable link."""
        ts_name = f"{chan_ts_base}_trial_{trial_idx:03d}"
        ts_desc = f"Raw data for channel '{channel.name}', trial {trial_idx + 1}"
        scale_si, final_units, series_cls = NWBExporter._resolve_patch_series_class_and_unit(raw_chan_unit, role)
        export_data = trial_arr * scale_si if scale_si != 1.0 else trial_arr
        n_samples = int(export_data.size)
        mode_default = "voltage_clamp" if series_cls is VoltageClampSeries else "current_clamp"
        proto_lbl = NWBExporter._resolve_trial_protocol_label(
            recording, trial_idx, mode_default, session_protocol=session_protocol
        )
        trial_proto_by_idx.setdefault(trial_idx, proto_lbl)

        stim_series, stim_note = NWBExporter._resolve_stimulus_series(
            channel,
            trial_idx,
            recording,
            ic_electrode,
            channel_rate,
            n_samples,
            nwbfile,
            stim_base_override=chan_ts_base,
            t_start_override=t_start,
            stimulus_description=proto_lbl,
        )
        if stim_note:
            ts_desc = f"{ts_desc} {stim_note}"

        series_kwargs: Dict[str, Any] = dict(
            name=ts_name,
            description=ts_desc,
            data=NWBExporter._wrap_h5_data_io(export_data),
            unit=final_units,
            electrode=ic_electrode,
            rate=channel_rate,
            starting_time=t_start,
            gain=float(getattr(channel, "electrode_gain", None) or 1.0),
            sweep_number=np.uint64(trial_idx),
            conversion=1.0,
            stimulus_description=proto_lbl,
        )
        if comments:
            series_kwargs["comments"] = comments
        if series_cls in (CurrentClampSeries, VoltageClampSeries):
            series_kwargs.update(
                NWBExporter._extract_clamp_telemetry_kwargs(
                    channel, recording, is_vc=(series_cls is VoltageClampSeries)
                )
            )
        time_series = series_cls(**series_kwargs)
        nwbfile.add_acquisition(time_series)

        icr_kwargs: Dict[str, Any] = dict(
            electrode=ic_electrode,
            response=time_series,
            response_start_index=0,
            response_index_count=n_samples,
        )
        if stim_series is not None:
            raw_stim_arr = getattr(stim_series.data, "data", stim_series.data)
            icr_kwargs["stimulus"] = stim_series
            icr_kwargs["stimulus_start_index"] = 0
            icr_kwargs["stimulus_index_count"] = int(len(raw_stim_arr))
        icr_row = nwbfile.add_intracellular_recording(**icr_kwargs)
        icr_rows_by_trial.setdefault(int(trial_idx), []).append(int(icr_row))
        return True, mode_default

    @staticmethod
    def _export_single_channel_trials(
        nwbfile: Any,
        device: Any,
        recording: Recording,
        chan_id: Any,
        channel: Channel,
        chan_ts_base: str,
        role: str,
        trial_starts: List[float],
        is_synth_timeline: bool,
        session_metadata: Dict[str, Any],
        ophys_ctx: Dict[str, Any],
        icr_rows_by_trial: Dict[int, List[int]],
        trial_proto_by_idx: Dict[int, str],
    ) -> Tuple[bool, int, str]:
        """Export all non-empty sweeps of *channel* according to *role*; return ``(had_trial, written, stim_type)``."""
        n_trials = getattr(channel, "num_trials", 0) or len(getattr(channel, "data_trials", None) or [])
        raw_chan_unit = str(getattr(channel, "units", "unknown") or "unknown").strip()
        channel_rate = float(getattr(channel, "sampling_rate", 0.0) or recording.sampling_rate or 1000.0)
        comments = SYNAPTIPY_SYNTHETIC_TIMELINE_TAG if is_synth_timeline else ""
        is_icephys = role in ("intracellular_cc", "intracellular_vc")

        ic_electrode = (
            NWBExporter._create_or_get_icephys_electrode(nwbfile, device, channel, chan_id, recording, session_metadata)
            if is_icephys
            else None
        )
        if is_icephys and ic_electrode is None:
            return False, 0, "unknown"
        roi_region = (
            NWBExporter._allocate_ophys_roi_region(
                nwbfile, device, recording, channel, session_metadata, channel_rate, ophys_ctx
            )
            if role == "optical_ophys"
            else None
        )

        had_trial = False
        written = 0
        detected_stim = "unknown"
        for trial_idx in range(n_trials):
            trial_arr = NWBExporter._read_and_release_trial_array(channel, trial_idx)
            if trial_arr is None:
                continue
            had_trial = True
            ts_name = f"{chan_ts_base}_trial_{trial_idx:03d}"
            ts_desc = f"Raw data for channel '{channel.name}', trial {trial_idx + 1}"
            t_start = trial_starts[trial_idx] if trial_idx < len(trial_starts) else 0.0
            try:
                if role == "optical_ophys":
                    NWBExporter._write_ophys_trial_series(
                        ophys_ctx,
                        roi_region,
                        ts_name,
                        ts_desc,
                        trial_arr,
                        raw_chan_unit,
                        channel_rate,
                        t_start,
                        comments,
                    )
                    written += 1
                elif not is_icephys:
                    NWBExporter._write_non_icephys_trial(
                        nwbfile, role, ts_name, ts_desc, trial_arr, raw_chan_unit, channel_rate, t_start, comments
                    )
                    written += 1
                else:
                    _, mode_lbl = NWBExporter._write_icephys_trial_series(
                        nwbfile,
                        recording,
                        channel,
                        ic_electrode,
                        chan_ts_base,
                        role,
                        trial_idx,
                        trial_arr,
                        raw_chan_unit,
                        channel_rate,
                        t_start,
                        comments,
                        session_metadata.get("protocol"),
                        icr_rows_by_trial,
                        trial_proto_by_idx,
                    )
                    written += 1
                    if detected_stim == "unknown":
                        detected_stim = mode_lbl
            except Exception as e_ts:
                log.error(f"Failed to add series '{ts_name}': {e_ts}")
        return had_trial, written, detected_stim

    @staticmethod
    def _build_discrete_event_table(
        tbl_name: str,
        chan_label: str,
        analysis_label: str,
        times_arr: np.ndarray,
        event_amplitudes: Any,
        raw: Dict[str, Any],
        tr_indices: Optional[np.ndarray],
        sess_times: np.ndarray,
    ) -> Any:
        """Build one discrete-event ``DynamicTable`` with trial_index, session_time_s, and tau_weighted_ms."""
        n_ev_rows = len(times_arr)
        dt = DynamicTable(
            name=tbl_name,
            description=f"Discrete events for channel={chan_label}, analysis={analysis_label}.",
        )
        if tr_indices is not None:
            dt.add_column(name="trial_index", description="Zero-based sweep/trial index of the event.")
        dt.add_column(name="time_s", description="Event peak time in seconds relative to sweep onset.")
        dt.add_column(name="session_time_s", description="Event peak time in seconds on the NWB session clock.")
        raw_ev_types = raw.get("event_types")
        ev_type_list: Optional[List[str]] = None
        if isinstance(raw_ev_types, (list, tuple, np.ndarray)) and len(raw_ev_types) == n_ev_rows:
            ev_type_list = [
                str(x) for x in (raw_ev_types.tolist() if isinstance(raw_ev_types, np.ndarray) else raw_ev_types)
            ]
            dt.add_column(
                name="entity_type",
                description=(
                    "Synaptic event extraction identity " "(subthreshold, spike_tail_subtracted, sharp_vertical_cut)."
                ),
            )
        extra_nwb_specs = (
            ("amplitude", event_amplitudes, "Baseline-subtracted event amplitude in channel units."),
            ("fitted_amplitude", raw.get("event_fitted_amplitudes"), "Fitted rise-and-decay peak amplitude."),
            ("peak_value", raw.get("event_peaks"), "Raw signal value at event peak."),
            ("summated_peak", raw.get("event_raw_summated_peaks"), "Raw summated trace extremum before peeling."),
            ("peeled_peak_rest", raw.get("event_peeled_rest_peaks"), "Peeled isolated event amplitude on rest."),
            ("summated_time_s", raw.get("event_raw_summated_times_s"), "Timestamp of raw summated peak (s)."),
            ("local_baseline", raw.get("event_baselines"), "Local pre-event baseline in channel units."),
            ("stim_to_peak_ms", raw.get("event_stim_to_peak_ms"), "Stimulus-to-peak latency (ms)."),
            ("onset_to_peak_ms", raw.get("event_onset_to_peak_ms"), "Event onset-to-peak time (ms)."),
            ("rise_time_10_90_ms", raw.get("event_rise_times_ms"), "10-90% rise time (ms)."),
            ("tau_rise_ms", raw.get("event_tau_rise_ms"), "Exponential rise time constant (ms)."),
            ("decay_time_90_10_ms", raw.get("event_decay_times_ms"), "90-10% decay time (ms)."),
            ("tau_decay_ms", raw.get("event_tau_decay_ms"), "Exponential decay time constant (ms)."),
            ("tau_fast_ms", raw.get("event_tau_fast_ms"), "Fast bi-exponential decay constant (ms)."),
            ("tau_slow_ms", raw.get("event_tau_slow_ms"), "Slow bi-exponential decay constant (ms)."),
            ("tau_weighted_ms", raw.get("event_tau_weighted_ms"), "Amplitude-weighted decay time constant (ms)."),
            ("fwhm_ms", raw.get("event_fwhm_ms"), "Full-width at half-maximum (ms)."),
            ("auc", raw.get("event_aucs"), "Event area under the curve (<unit>*ms)."),
            ("charge", raw.get("event_charges"), "Signed event integral (<unit>*s)."),
        )
        valid_extra_cols: List[Tuple[str, np.ndarray]] = []
        for col_n, raw_col, col_desc in extra_nwb_specs:
            c_arr = NWBExporter._coerce_nwb_1d_array(raw_col) if raw_col is not None else None
            if c_arr is not None and len(c_arr) == n_ev_rows:
                dt.add_column(name=col_n, description=col_desc)
                valid_extra_cols.append((col_n, c_arr))
        for r_idx in range(n_ev_rows):
            row_kw: Dict[str, Any] = {
                "time_s": float(times_arr[r_idx]),
                "session_time_s": float(sess_times[r_idx]),
            }
            if tr_indices is not None:
                row_kw["trial_index"] = int(tr_indices[r_idx])
            if ev_type_list is not None:
                row_kw["entity_type"] = ev_type_list[r_idx]
            for col_n, c_arr in valid_extra_cols:
                row_kw[col_n] = float(c_arr[r_idx])
            dt.add_row(**row_kw)
        return dt

    @staticmethod
    def _resolve_row_raw_arrays(row: Any) -> Optional[Dict[str, Any]]:
        """Extract ``_raw_arrays`` dictionary from top-level or nested ``metrics`` dict."""
        if not isinstance(row, dict):
            return None
        if isinstance(row.get("_raw_arrays"), dict):
            return row["_raw_arrays"]
        metrics = row.get("metrics")
        return (
            metrics.get("_raw_arrays")
            if isinstance(metrics, dict) and isinstance(metrics.get("_raw_arrays"), dict)
            else None
        )

    @staticmethod
    def _pick_event_times_and_amplitudes(raw: Dict[str, Any]) -> Tuple[Any, Any]:
        """Select primary event timestamps and baseline-subtracted amplitudes from *_raw_arrays*."""
        ev_t = raw.get("peak_times") if ("event_aucs" in raw and "peak_times" in raw) else raw.get("event_times")
        if ev_t is None:
            ev_t = raw.get("spike_times")
        ev_a = raw.get("event_local_amplitudes")
        if ev_a is None:
            ev_a = raw.get("event_amplitudes")
        if ev_a is None:
            ev_a = raw.get("spike_amplitudes")
        return ev_t, ev_a

    @staticmethod
    def _export_analysis_processing_module(
        nwbfile: Any,
        rows: List[Dict[str, Any]],
        recording: Recording,
        timeline_by_chan: Dict[str, List[float]],
    ) -> None:
        """Write discrete event tables (with trial_index, session_time_s, tau_weighted_ms) and scalar metrics."""
        if not rows or not HDMF_AVAILABLE:
            return
        try:
            pm = (
                nwbfile.processing["analysis"]
                if "analysis" in nwbfile.processing
                else nwbfile.create_processing_module(
                    name="analysis",
                    description="Batch analysis results produced by Synaptipy BatchAnalysisEngine.",
                )
            )
            _table_counts: Dict[str, int] = {}
            for row in rows:
                raw = NWBExporter._resolve_row_raw_arrays(row)
                if raw is None:
                    continue
                chan_label = str(row.get("channel_name") or row.get("channel") or row.get("channel_id") or "ch")
                analysis_label = str(
                    row.get("analysis") or row.get("analysis_type") or row.get("analysis_name") or "events"
                )
                safe_chan_lbl = NWBExporter._sanitize_nwb_object_name(chan_label, "ch")
                safe_ana_lbl = NWBExporter._sanitize_nwb_object_name(analysis_label, "events")
                NWBExporter._add_separated_spike_table_to_pm(pm, raw, safe_chan_lbl, safe_ana_lbl, _table_counts)
                event_times, event_amplitudes = NWBExporter._pick_event_times_and_amplitudes(raw)
                if event_times is None:
                    NWBExporter._add_curve_or_dwell_table_to_pm(pm, raw, safe_chan_lbl, safe_ana_lbl, _table_counts)
                    continue
                times_arr = np.asarray(event_times, dtype=np.float64)
                if len(times_arr) == 0:
                    continue
                base_name = f"{safe_chan_lbl}_{safe_ana_lbl}"
                suffix = _table_counts.get(base_name, 0)
                _table_counts[base_name] = suffix + 1
                tbl_name = f"{base_name}_{suffix}" if suffix else base_name
                ch_obj = NWBExporter._resolve_channel_for_row(recording, chan_label)
                tr_indices, sess_times = NWBExporter._resolve_event_trial_and_session_times(
                    times_arr, raw, row, ch_obj, timeline_by_chan
                )
                dt = NWBExporter._build_discrete_event_table(
                    tbl_name, chan_label, analysis_label, times_arr, event_amplitudes, raw, tr_indices, sess_times
                )
                pm.add(dt)
            NWBExporter._append_scalar_summary_table(pm, rows)
        except Exception as e_pm:
            log.warning("NWB analysis ProcessingModule failed (non-fatal): %s", e_pm)

    @staticmethod
    def _append_scalar_summary_table(pm: Any, rows: List[Dict[str, Any]]) -> None:
        """Append the ``scalar_metrics`` summary DynamicTable to *pm* when finite scalar metrics exist."""
        scalar_rows: List[Tuple[str, str, str, float]] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            chan_label = str(row.get("channel_name") or row.get("channel") or "ch")
            analysis_label = str(
                row.get("analysis") or row.get("analysis_type") or row.get("analysis_name") or "summary"
            )
            metrics_map = row.get("metrics") if isinstance(row.get("metrics"), dict) else row
            for m_key, m_val in metrics_map.items():
                if str(m_key).startswith("_") or m_key in _NWB_NON_METRIC_KEYS:
                    continue
                if isinstance(m_val, (int, float, np.integer, np.floating)) and not isinstance(m_val, (bool, np.bool_)):
                    f_val = float(m_val)
                    if np.isfinite(f_val):
                        scalar_rows.append((chan_label, analysis_label, str(m_key), f_val))
        if not scalar_rows or "scalar_metrics" in pm.data_interfaces:
            return
        summary_dt = DynamicTable(
            name="scalar_metrics",
            description="Scalar electrophysiology metrics exported by Synaptipy.",
        )
        summary_dt.add_column(name="channel", description="Channel identifier or name.")
        summary_dt.add_column(name="analysis", description="Analysis identifier.")
        summary_dt.add_column(name="metric", description="Metric name.")
        summary_dt.add_column(name="value", description="Numeric metric value.")
        for ch_s, an_s, mk_s, mv_f in scalar_rows:
            summary_dt.add_row(channel=ch_s, analysis=an_s, metric=mk_s, value=mv_f)
        pm.add(summary_dt)

    @staticmethod
    def _export_preprocessing_history(nwbfile: Any, recording: Recording) -> None:
        """Write ``recording.metadata['processing_history']`` into ``/processing/preprocessing``."""
        if "processing_history" not in recording.metadata or not HDMF_AVAILABLE:
            return
        try:
            history = recording.metadata["processing_history"]
            if not history or not isinstance(history, list):
                return
            preproc_module = (
                nwbfile.processing["preprocessing"]
                if "preprocessing" in nwbfile.processing
                else nwbfile.create_processing_module(
                    name="preprocessing", description="Signal preprocessing steps applied in Synaptipy"
                )
            )
            from hdmf.common import VectorData

            timestamps = VectorData(
                name="timestamp",
                description="ISO timestamp when preprocessing was applied",
                data=[str(step.get("timestamp", "")) for step in history],
            )
            operations = VectorData(
                name="operation",
                description="Name of preprocessing operation (e.g., lowpass, baseline_subtract)",
                data=[str(step.get("operation", "")) for step in history],
            )
            parameters = VectorData(
                name="parameters",
                description="JSON-encoded parameters for the operation",
                data=[json.dumps(step.get("parameters", {}), sort_keys=True, default=str) for step in history],
            )
            preproc_table = DynamicTable(
                name="preprocessing_steps",
                description="Log of all preprocessing operations applied to this recording",
                columns=[timestamps, operations, parameters],
            )
            preproc_module.add(preproc_table)
            log.debug(f"NWB: Exported {len(history)} preprocessing steps")
        except Exception as e_preproc:
            log.warning("Failed to export preprocessing history (non-fatal): %s", e_preproc)

    @staticmethod
    def _localize_session_start_time(start_time: Any) -> datetime:
        """Validate ``session_start_time`` is a ``datetime`` and localize naive timestamps."""
        if not isinstance(start_time, datetime):
            raise ValueError(f"session_start_time must be a datetime object, got {type(start_time)}.")
        if start_time.tzinfo is None or start_time.tzinfo.utcoffset(start_time) is None:
            log.warning("NWB session_start_time is timezone naive. Attempting to localize.")
            try:
                import tzlocal

                return start_time.replace(tzinfo=tzlocal.get_localzone())
            except Exception:
                return start_time.replace(tzinfo=timezone.utc)
        return start_time

    @staticmethod
    def _prepare_and_validate_export_metadata(
        recording: Recording,
        session_metadata: Dict[str, Any],
        subject_id: Optional[str],
        session_start_time: Optional[datetime],
        device_description: Optional[str],
        strict_dandi: bool,
        channel_roles: Optional[Dict[str, str]],
    ) -> Tuple[Dict[str, Any], datetime]:
        """Copy, enrich, and validate session metadata (enforcing DANDI rules when *strict_dandi*)."""
        meta = dict(session_metadata)
        if subject_id:
            meta["subject_id"] = subject_id
        if session_start_time:
            meta["session_start_time"] = session_start_time
        if device_description:
            meta["device_description"] = device_description
        if channel_roles:
            merged_roles = dict(meta.get("channel_roles") or {})
            merged_roles.update(channel_roles)
            meta["channel_roles"] = merged_roles

        if not meta.get("subject_id"):
            raise ValueError("NWB export requires a valid 'subject_id' MINDS metadata field.")
        if not meta.get("device_name"):
            meta.setdefault("device_name", "Generic Amplifier")
            log.warning("NWB export: 'device_name' not provided; defaulting to 'Generic Amplifier'.")
        if not meta.get("device_description"):
            raise ValueError("NWB export requires a valid 'device_description' MINDS metadata field.")

        required_keys = ["session_description", "identifier", "session_start_time", "subject_id", "device_description"]
        missing_keys = [key for key in required_keys if key not in meta or not meta[key]]
        if missing_keys:
            raise ValueError(f"Missing required NWB MINDS session metadata: {missing_keys}")

        start_dt = NWBExporter._localize_session_start_time(meta["session_start_time"])
        eff_strict = bool(strict_dandi or meta.get("strict_dandi", False))
        dandi_issues = NWBExporter.validate_dandi_metadata(meta, strict_dandi=eff_strict)
        for issue in dandi_issues:
            log.warning("NWB DANDI readiness warning: %s", issue)
        return meta, start_dt

    @staticmethod
    def _validate_written_nwb_file(output_path: Path, strict_dandi: bool) -> None:
        """Run ``pynwb.validate`` on the written file and raise ``ExportError`` if strict mode fails."""
        try:
            from pynwb import validate as pynwb_validate

            with NWBHDF5IO(str(output_path), "r") as _io_val:
                _validation_errors = pynwb_validate(io=_io_val)
            if _validation_errors:
                err_lines = "\n  ".join(str(e) for e in _validation_errors)
                log.warning(
                    "NWB validation found %d issue(s) - file may not be DANDI-compliant:\n  %s",
                    len(_validation_errors),
                    err_lines,
                )
                if strict_dandi:
                    raise ExportError(f"PyNWB schema validation failed in strict_dandi mode:\n  {err_lines}")
            else:
                log.info("NWB validation passed (0 errors).")
        except ExportError:
            raise
        except ImportError:
            log.debug("pynwb.validate not available; skipping post-write validation.")
        except Exception as exc_val:
            log.warning("NWB validation step raised an unexpected error: %s", exc_val)

    def _compute_recording_timelines(self, recording: Recording) -> Tuple[Dict[str, List[float]], Dict[str, bool]]:
        """Compute resolved sweep ``starting_time`` lists and synthetic flags across all channels."""
        timeline_by_chan: Dict[str, List[float]] = {}
        synth_by_chan: Dict[str, bool] = {}
        fallback_fs = float(recording.sampling_rate or 1000.0)
        for cid, ch_obj in recording.channels.items():
            if isinstance(ch_obj, Channel):
                t_list, is_synth = self.resolve_channel_timeline(ch_obj, fallback_rate=fallback_fs)
                timeline_by_chan[str(cid)] = t_list
                timeline_by_chan[str(getattr(ch_obj, "id", cid))] = t_list
                synth_by_chan[str(cid)] = is_synth
        return timeline_by_chan, synth_by_chan

    def _export_all_channels(
        self,
        nwbfile: Any,
        device: Any,
        recording: Recording,
        session_metadata: Dict[str, Any],
        timeline_by_chan: Dict[str, List[float]],
        synth_by_chan: Dict[str, bool],
    ) -> None:
        """Route and export all valid channels in *recording* and build icephys sweep tables."""
        role_overrides = session_metadata.get("channel_roles")
        num_channels_processed = 0
        total_series_written = 0
        had_nonempty_trial = False
        icr_rows_by_trial: Dict[int, List[int]] = {}
        trial_proto_by_idx: Dict[int, str] = {}
        ophys_ctx: Dict[str, Any] = {}
        seq_stim_type_detected = "unknown"
        used_chan_bases: set = set()

        for chan_id, channel in recording.channels.items():
            if not isinstance(channel, Channel):
                continue
            n_trials = getattr(channel, "num_trials", 0) or len(getattr(channel, "data_trials", None) or [])
            if n_trials <= 0:
                continue
            raw_base = self._sanitize_nwb_object_name(channel.name or str(chan_id), f"ch_{chan_id}")
            chan_ts_base = (
                f"{raw_base}_{self._sanitize_nwb_object_name(str(chan_id), 'id')}"
                if raw_base in used_chan_bases
                else raw_base
            )
            used_chan_bases.add(chan_ts_base)
            role = self.classify_channel_role(channel, chan_id=str(chan_id), overrides=role_overrides)
            had_tr, n_written, ch_stim_type = self._export_single_channel_trials(
                nwbfile,
                device,
                recording,
                chan_id,
                channel,
                chan_ts_base,
                role,
                timeline_by_chan.get(str(chan_id), []),
                synth_by_chan.get(str(chan_id), False),
                session_metadata,
                ophys_ctx,
                icr_rows_by_trial,
                trial_proto_by_idx,
            )
            had_nonempty_trial = had_nonempty_trial or had_tr
            total_series_written += n_written
            if seq_stim_type_detected == "unknown" and ch_stim_type != "unknown":
                seq_stim_type_detected = ch_stim_type
            num_channels_processed += 1

        self._add_grouped_icephys_hierarchy(nwbfile, icr_rows_by_trial, trial_proto_by_idx, seq_stim_type_detected)
        if had_nonempty_trial and total_series_written == 0:
            raise ExportError("All recording channels failed to export into NWB acquisition series.")
        if num_channels_processed == 0:
            log.warning("No valid channels exported.")

    def export(
        self,
        recording: Recording,
        output_path: Path,
        session_metadata: Dict[str, Any],
        analysis_results: Optional[Dict[str, Any]] = None,
        subject_id: Optional[str] = None,
        session_start_time: Optional[datetime] = None,
        device_description: Optional[str] = None,
        strict_dandi: bool = False,
        channel_roles: Optional[Dict[str, str]] = None,
    ):
        """Export *recording* (and optional *analysis_results*) to an NWB 2.x / DANDI-ready HDF5 file."""
        if not PYNWB_AVAILABLE:
            raise ExportError("pynwb library is not installed. Cannot export to NWB.")
        if not isinstance(recording, Recording):
            raise TypeError("Invalid 'recording' object provided to NWBExporter.")
        if not hasattr(recording, "channels") or not isinstance(recording.channels, dict):
            raise ValueError("Recording object is missing 'channels' dictionary or is not a dictionary.")

        eff_strict = bool(strict_dandi or (isinstance(session_metadata, dict) and session_metadata.get("strict_dandi")))
        session_metadata, start_time = self._prepare_and_validate_export_metadata(
            recording,
            session_metadata,
            subject_id,
            session_start_time,
            device_description,
            eff_strict,
            channel_roles,
        )
        subject = self._build_subject(session_metadata, recording)
        timeline_by_chan, synth_by_chan = self._compute_recording_timelines(recording)

        try:
            notes_combined = self._compose_nwb_notes(recording, session_metadata, any(synth_by_chan.values()))
            nwbfile = self._build_nwbfile_object(recording, session_metadata, start_time, subject, notes_combined)
            rec_meta = recording.metadata if isinstance(getattr(recording, "metadata", None), dict) else {}
            device = nwbfile.create_device(
                name=session_metadata.get("device_name") or rec_meta.get("device_name") or "Generic Amplifier",
                description=(
                    session_metadata.get("device_description")
                    or rec_meta.get("device_description")
                    or "Electrophysiology amplifier"
                ),
                manufacturer=(
                    session_metadata.get("device_manufacturer") or rec_meta.get("device_manufacturer") or "Unknown"
                ),
            )
            self._export_all_channels(nwbfile, device, recording, session_metadata, timeline_by_chan, synth_by_chan)
            filtered_analysis_rows: List[Dict[str, Any]] = (
                self._filter_analysis_rows_for_recording(recording, analysis_results, strict=False)
                if analysis_results is not None
                else []
            )
            if filtered_analysis_rows:
                self._populate_units_table(
                    nwbfile, filtered_analysis_rows, recording=recording, timeline_by_chan=timeline_by_chan
                )
                self._export_analysis_processing_module(nwbfile, filtered_analysis_rows, recording, timeline_by_chan)
            self._export_preprocessing_history(nwbfile, recording)

            output_path = Path(output_path)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            with NWBHDF5IO(str(output_path), "w") as io:
                io.write(nwbfile)
            self._validate_written_nwb_file(output_path, eff_strict)
            log.info("NWB export complete.")
        except Exception as e:
            log.error(f"NWB Export failed: {e}", exc_info=True)
            raise ExportError(f"Failed to export to NWB: {e}") from e
