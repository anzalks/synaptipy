"""Explicit support tiers for acquisition formats exposed by Synaptipy."""

from dataclasses import asdict, dataclass
from typing import Dict


@dataclass(frozen=True)
class FormatSupport:
    """User-facing confidence statement for a file extension."""

    extension: str
    tier: str
    rationale: str

    def as_dict(self) -> Dict[str, str]:
        return asdict(self)


_VALIDATED = {
    "abf": "Validated with AxonIO, pyABF rescue, protocol extraction, batch analysis, and export tests.",
    "nwb": (
        "Validated with NWBIO, NWBv1 HDF5 rescue, ophys RoiResponseSeries/TimeSeries extraction, "
        "NWB schema validation, batch analysis, and export tests."
    ),
    "wcp": "Validated with WinWcpIO, truncated-header/multi-equals patch, batch analysis, and CSV/NWB export tests.",
    "edr": "Validated with WinEdrIO continuous recording fixtures, batch analysis, and CSV/NWB export tests.",
    "mat": "Validated with NeoMatlabIO multi-sweep recordings, batch analysis, and CSV/NWB export tests.",
    "pkl": "Validated with PickleIO multi-sweep Neo blocks, batch analysis, and CSV/NWB export tests.",
    "pickle": "Validated with PickleIO multi-sweep Neo blocks, batch analysis, and CSV/NWB export tests.",
    "vhdr": "Validated with BrainVisionIO (.vhdr/.vmrk/.eeg) fixtures, batch analysis, and CSV/NWB export tests.",
    "csv": (
        "Validated with tabular 1-D electrical and low-rate optical (dF/F, %, a.u.) multi-sweep fixtures, "
        "batch analysis, and CSV/NWB export tests."
    ),
    "tsv": (
        "Validated with tabular 1-D electrical and low-rate optical (dF/F, %, a.u.) multi-sweep fixtures, "
        "batch analysis, and CSV/NWB export tests."
    ),
    "asc": "Validated with tabular ASCII and AsciiSignalIO 1-D trace fixtures, batch analysis, and export tests.",
    "txt": "Validated with tabular ASCII and AsciiSignalIO 1-D trace fixtures, batch analysis, and export tests.",
}


def format_support(extension: str) -> FormatSupport:
    """Return the declared verification tier for one extension."""
    normalized = extension.lower().lstrip(".")
    if normalized in _VALIDATED:
        return FormatSupport(normalized, "validated", _VALIDATED[normalized])
    return FormatSupport(
        normalized,
        "experimental",
        "Reader discovery is delegated to Neo. This format lacks Synaptipy end-to-end validation fixtures.",
    )
