# src/synaptipy/infrastructure/file_readers/neo_source_handle.py
import logging
import threading
from pathlib import Path
from typing import Any, Dict, Optional

import neo
import numpy as np

from synaptipy.core.source_interfaces import SourceHandle

log = logging.getLogger(__name__)


class NeoSourceHandle(SourceHandle):
    """
    Concrete implementation of SourceHandle using Neo for file I/O.
    Wraps a neo.Block or a neo.io reader to provide on-demand data access.
    """

    def __init__(self, source_path: Path, block: Optional[neo.Block] = None, reader=None):
        self._source_path = source_path
        self._block = block
        self._reader = reader
        self._channel_map: Dict[str, Dict[str, int]] = {}
        self._io_lock = threading.RLock()

    @property
    def source_identifier(self) -> str:
        return str(self._source_path)

    def set_channel_map(self, channel_map: Dict[str, Any]):
        """
        Sets the mapping required to locate a channel's data within the Neo structure.
        Format: channel_id -> { 'signal_index': int, 'channel_offset': int }
        """
        self._channel_map = channel_map

    @staticmethod
    def _extract_1d_channel_array(analog_signal: Any, ch_offset: int) -> Optional[np.ndarray]:
        """Materialize proxy if needed, select *ch_offset*, rescale real Neo signals to mV/pA, and flatten."""
        proxy_cls = getattr(getattr(neo, "io", None), "proxyobjects", None)
        proxy_type = getattr(proxy_cls, "AnalogSignalProxy", ()) if proxy_cls is not None else ()
        if proxy_type and isinstance(analog_signal, proxy_type):
            try:
                analog_signal = analog_signal.load(channel_indexes=[ch_offset])
                ch_offset = 0
            except TypeError:
                analog_signal = analog_signal.load()

        shape = getattr(analog_signal, "shape", ())
        n_cols = shape[1] if len(shape) > 1 else 1
        if n_cols <= ch_offset:
            return None

        col = analog_signal[:, ch_offset] if len(shape) > 1 else analog_signal
        col_mod = type(col).__module__
        if (col_mod.startswith("neo") or col_mod.startswith("quantities")) and hasattr(col, "rescale"):
            for target_unit in ("mV", "pA"):
                try:
                    return np.asarray(col.rescale(target_unit).magnitude, dtype=float).ravel()
                except ValueError:
                    continue
        if hasattr(col, "magnitude") and isinstance(col.magnitude, np.ndarray):
            return np.asarray(col.magnitude).ravel()
        return np.asarray(col).ravel()

    def load_channel_data(self, channel_id: str, trial_index: int) -> Optional[np.ndarray]:
        """
        Loads data using the Neo Block structure and the pre-computed channel map.
        Serialized across all channels sharing this handle via ``self._io_lock``.
        """
        with self._io_lock:
            if not self._block:
                log.warning("NeoSourceHandle: No block loaded, cannot load data.")
                return None

            if trial_index < 0:
                log.warning(f"NeoSourceHandle: Trial index {trial_index} out of range.")
                return None

            # Retrieve location info from map
            mapping = self._channel_map.get(channel_id)
            if not mapping:
                log.warning(f"NeoSourceHandle: No mapping found for channel '{channel_id}'.")
                return None

            trial_locs = mapping.get("trial_locations")
            if isinstance(trial_locs, list):
                if trial_index >= len(trial_locs):
                    log.warning(f"NeoSourceHandle: Trial index {trial_index} out of range for '{channel_id}'.")
                    return None
                seg_idx, sig_idx, ch_offset = trial_locs[trial_index]
                if seg_idx < 0 or seg_idx >= len(self._block.segments):
                    log.warning(f"NeoSourceHandle: Segment index {seg_idx} out of range.")
                    return None
                segment = self._block.segments[seg_idx]
            else:
                if trial_index >= len(self._block.segments):
                    log.warning(f"NeoSourceHandle: Trial index {trial_index} out of range.")
                    return None
                segment = self._block.segments[trial_index]
                sig_idx = mapping.get("signal_index")
                ch_offset = mapping.get("channel_offset", 0)

            if sig_idx is None or sig_idx >= len(segment.analogsignals):
                log.debug(f"NeoSourceHandle: Signal index {sig_idx} invalid for segment {trial_index}.")
                return None

            return self._extract_1d_channel_array(segment.analogsignals[sig_idx], ch_offset)

    def get_metadata(self) -> Dict[str, Any]:
        with self._io_lock:
            meta: Dict[str, Any] = {}
            if self._block and hasattr(self._block, "annotations"):
                meta.update(self._block.annotations)
            return meta

    def close(self):
        with self._io_lock:
            reader = self._reader
            self._reader = None
            self._block = None
            if reader is not None:
                if hasattr(reader, "close"):
                    try:
                        reader.close()
                    except Exception as exc:  # noqa: BLE001
                        log.debug("NeoSourceHandle.close ignored reader error: %s", exc)
                for attr_name in ("_raw_signals", "_buffers"):
                    buf_obj = getattr(reader, attr_name, None)
                    if isinstance(buf_obj, (dict, list)):
                        buf_obj.clear()

    def __del__(self):
        try:
            self.close()
        except Exception:  # noqa: BLE001
            pass
