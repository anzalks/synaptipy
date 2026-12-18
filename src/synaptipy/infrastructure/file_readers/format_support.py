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
    "abf": (
        "Validated on experimental ABF recordings and NeuralEnsemble/ephy_testing_data with AxonIO, "
        "pyABF rescue, Neo schema compliance, batch analysis, and CSV/NWB 2.x export."
    ),
    "nwb": (
        "Validated on Allen Cell Types Database NWB v1 and NWB v2 recordings with NWBIO, HDF5 rescue, "
        "ophys RoiResponseSeries/TimeSeries extraction, Neo schema compliance, and NWB 2.x validation."
    ),
    "dat": (
        "Validated for HEKA PatchMaster DAT2/DAT1 bundles (multi-series protocol splitting and .pgf stimulus "
        "extraction) on public miniML and PatchView recordings; non-HEKA flat binary .dat files delegate to Neo."
    ),
    "pul": (
        "Validated for unbundled HEKA PatchMaster .pul/.dat trees with Neo schema compliance, "
        "batch analysis, and CSV/NWB 2.x export."
    ),
    "wcp": (
        "Validated on experimental WinWCP recordings and NeuralEnsemble/ephy_testing_data with WinWcpIO, "
        "Neo schema compliance, batch analysis, and CSV/NWB 2.x export."
    ),
    "edr": (
        "Validated on NeuralEnsemble/ephy_testing_data WinEDR recordings and fixtures with WinEdrIO, "
        "Neo schema compliance, batch analysis, and CSV/NWB 2.x export."
    ),
    "axgx": (
        "Validated on NeuralEnsemble/ephy_testing_data AxoGraph X recordings with AxographIO, "
        "Neo schema compliance, batch analysis, and CSV/NWB 2.x export."
    ),
    "axgd": (
        "Validated on NeuralEnsemble/ephy_testing_data AxoGraph Digitized multi-sweep recordings with AxographIO, "
        "Neo schema compliance, batch analysis, and CSV/NWB 2.x export."
    ),
    "smr": (
        "Validated on NeuralEnsemble/ephy_testing_data CED Spike2 recordings with Spike2IO, "
        "Neo schema compliance, batch analysis, and CSV/NWB 2.x export."
    ),
    "rhd": (
        "Validated on NeuralEnsemble/ephy_testing_data Intan RHD2000 recordings with IntanIO, "
        "Neo schema compliance, batch analysis, and CSV/NWB 2.x export."
    ),
    "rhs": (
        "Validated on NeuralEnsemble/ephy_testing_data Intan RHS2000 recordings with IntanIO, "
        "Neo schema compliance, batch analysis, and CSV/NWB 2.x export."
    ),
    "vhdr": (
        "Validated on NeuralEnsemble/ephy_testing_data BrainVision (.vhdr/.vmrk/.eeg) recordings with BrainVisionIO, "
        "Neo schema compliance, batch analysis, and CSV/NWB 2.x export."
    ),
    "mat": "Validated with NeoMatlabIO multi-sweep recordings, Neo schema compliance, batch analysis, and NWB export.",
    "pkl": (
        "Disabled by default for security; enable in Preferences -> Extensions (or --allow-unsafe-pickle) "
        "to load trusted local Neo PickleIO multi-sweep blocks."
    ),
    "pickle": (
        "Disabled by default for security; enable in Preferences -> Extensions (or --allow-unsafe-pickle) "
        "to load trusted local Neo PickleIO multi-sweep blocks."
    ),
    "csv": (
        "Validated with tabular 1-D electrical and low-rate optical (dF/F, %, a.u.) multi-sweep fixtures, "
        "Neo schema compliance, batch analysis, and CSV/NWB 2.x export."
    ),
    "tsv": (
        "Validated with tabular 1-D electrical and low-rate optical (dF/F, %, a.u.) multi-sweep fixtures, "
        "Neo schema compliance, batch analysis, and CSV/NWB 2.x export."
    ),
    "asc": (
        "Validated with tabular ASCII and AsciiSignalIO 1-D trace fixtures, Neo schema compliance, "
        "batch analysis, and CSV/NWB 2.x export."
    ),
    "txt": (
        "Validated with tabular ASCII and AsciiSignalIO 1-D trace fixtures, Neo schema compliance, "
        "batch analysis, and CSV/NWB 2.x export."
    ),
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
