"""Dependency-free single- and multi-sheet XLSX writing for tabular application exports."""

from __future__ import annotations

import math
import re
import sys
import zipfile
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Sequence, Tuple
from xml.sax.saxutils import escape

import numpy as np

_INVALID_XML_CHARS = re.compile(r"[\x00-\x08\x0B\x0C\x0E-\x1F\uD800-\uDFFF\uFFFE\uFFFF]")
_EXCEL_MAX_CELL_CHARS = 32767
_MAX_EXACT_EXCEL_INT = 9_007_199_254_740_992  # 2**53 (IEEE-754 float64 exact integer limit)
_MAX_SEQ_PREVIEW = 16


def write_dataframe_to_xlsx(dataframe: Any, output_path: str | Path, sheet_name: str = "Results") -> None:
    """Write a dataframe-like object as a standards-compliant single-sheet XLSX workbook."""
    write_sheets_to_xlsx([(sheet_name, dataframe)], output_path)


def _dedupe_sheet_names(raw_names: Sequence[str]) -> list[str]:
    """Normalize and case-insensitively deduplicate Excel worksheet names within 31 characters."""
    used_lower: set[str] = set()
    final_names: list[str] = []
    for raw in raw_names:
        base = _normalise_sheet_name(raw)
        candidate = base
        suffix_idx = 2
        while candidate.lower() in used_lower:
            tag = f"_{suffix_idx}"
            candidate = f"{base[: max(1, 31 - len(tag))]}{tag}"
            suffix_idx += 1
        used_lower.add(candidate.lower())
        final_names.append(candidate)
    return final_names


def _build_content_types_xml(sheet_count: int) -> str:
    """Build ``[Content_Types].xml`` registering *sheet_count* worksheets."""
    overrides = "".join(
        f'  <Override PartName="/xl/worksheets/sheet{idx}.xml"\n'
        '    ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>\n'
        for idx in range(1, sheet_count + 1)
    )
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n'
        '  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>\n'
        '  <Default Extension="xml" ContentType="application/xml"/>\n'
        '  <Override PartName="/xl/workbook.xml"\n'
        '    ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>\n'
        f"{overrides}"
        "</Types>"
    )


def _build_workbook_xml(sheet_names: Sequence[str]) -> str:
    """Build ``xl/workbook.xml`` for an ordered sequence of normalized sheet names."""
    sheet_tags = "".join(
        f'<sheet name="{escape(name, {chr(34): "&quot;"})}" sheetId="{idx}" r:id="rId{idx}"/>'
        for idx, name in enumerate(sheet_names, start=1)
    )
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"\n'
        '  xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">\n'
        f"  <sheets>{sheet_tags}</sheets>\n"
        "</workbook>"
    )


def _build_workbook_rels_xml(sheet_count: int) -> str:
    """Build ``xl/_rels/workbook.xml.rels`` mapping each ``rId{k}`` to ``worksheets/sheet{k}.xml``."""
    rels = "".join(
        f'  <Relationship Id="rId{idx}"\n'
        '    Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet"\n'
        f'    Target="worksheets/sheet{idx}.xml"/>\n'
        for idx in range(1, sheet_count + 1)
    )
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        f"{rels}"
        "</Relationships>"
    )


def write_sheets_to_xlsx(sheets: Sequence[Tuple[str, Any]], output_path: str | Path) -> None:
    """Write one or more ``(sheet_name, dataframe)`` pairs into a multi-sheet XLSX workbook."""
    if not sheets:
        raise ValueError("write_sheets_to_xlsx requires at least one (sheet_name, dataframe) pair.")
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    safe_names = _dedupe_sheet_names([name for name, _ in sheets])

    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", _build_content_types_xml(len(sheets)))
        archive.writestr("_rels/.rels", _ROOT_RELS)
        archive.writestr("xl/workbook.xml", _build_workbook_xml(safe_names))
        archive.writestr("xl/_rels/workbook.xml.rels", _build_workbook_rels_xml(len(sheets)))
        for idx, (_, df) in enumerate(sheets, start=1):
            headers = [str(column) for column in df.columns]
            rows = df.itertuples(index=False, name=None)
            archive.writestr(f"xl/worksheets/sheet{idx}.xml", _worksheet_xml(headers, rows))


def _worksheet_xml(headers: list[str], rows: Any) -> str:
    """Return worksheet XML for headers followed by iterable row values."""
    xml_rows = [_row_xml(1, headers)]
    for row_number, row in enumerate(rows, start=2):
        xml_rows.append(_row_xml(row_number, row))
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(xml_rows)}</sheetData>'
        "</worksheet>"
    )


def _row_xml(row_number: int, values: Any) -> str:
    """Serialise one Excel row using inline strings for literal text cells."""
    cells = [
        _cell_xml(f"{_column_name(column_index)}{row_number}", value)
        for column_index, value in enumerate(values, start=1)
    ]
    return f'<row r="{row_number}">{"".join(cells)}</row>'


def _is_scalar_missing(value: Any) -> bool:
    """Return True if *value* is None, pd.NA, pd.NaT, or a NumPy NaT scalar."""
    if value is None:
        return True
    cls_name = type(value).__name__
    if cls_name in ("NAType", "NaTType"):
        return True
    if isinstance(value, Decimal) and value.is_nan():
        return True
    if isinstance(value, (np.datetime64, np.timedelta64)) and np.isnat(value):
        return True
    pd_mod = sys.modules.get("pandas")
    if pd_mod is not None and not isinstance(value, (str, bytes, list, tuple, dict, set, np.ndarray)):
        try:
            na_flag = pd_mod.isna(value)
            if isinstance(na_flag, (bool, np.bool_)) and bool(na_flag):
                return True
        except Exception:
            pass
    return False


def _format_sequence_for_cell(seq: Any) -> str | None:
    """Format a 1-D/N-D array or list into a clean single-line string without NumPy wrapper clutter."""
    if isinstance(seq, np.ndarray):
        seq = seq.ravel().tolist()
    items = list(seq)
    if not items:
        return None
    formatted: list[Any] = []
    for elem in items[:_MAX_SEQ_PREVIEW]:
        if isinstance(elem, (bool, np.bool_)):
            formatted.append(bool(elem))
        elif isinstance(elem, (int, np.integer)):
            formatted.append(int(elem))
        elif isinstance(elem, (float, np.floating)):
            fv = float(elem)
            formatted.append(float(f"{fv:.6g}") if math.isfinite(fv) else str(fv))
        else:
            formatted.append(str(elem))
    if len(items) > _MAX_SEQ_PREVIEW:
        return f"{formatted} ... ({len(items)} total)"
    return str(formatted)


def _cell_xml(reference: str, value: Any) -> str:
    """Serialise a single cell while preserving data as safely as possible."""
    value = _normalise_value(value)
    if value is None:
        return f'<c r="{reference}"/>'
    if isinstance(value, (bool, np.bool_)):
        return f'<c r="{reference}" t="b"><v>{int(bool(value))}</v></c>'
    if isinstance(value, (int, np.integer)):
        int_val = int(value)
        if abs(int_val) <= _MAX_EXACT_EXCEL_INT:
            return f'<c r="{reference}"><v>{int_val}</v></c>'
        return f'<c r="{reference}" t="inlineStr"><is><t xml:space="preserve">{int_val}</t></is></c>'
    if isinstance(value, (float, np.floating)):
        try:
            f_val = float(value)
        except OverflowError:
            f_val = math.inf
        if math.isfinite(f_val):
            return f'<c r="{reference}"><v>{f_val}</v></c>'

    raw_text = _INVALID_XML_CHARS.sub("", str(value))[:_EXCEL_MAX_CELL_CHARS]
    text = escape(raw_text)
    return f'<c r="{reference}" t="inlineStr"><is><t xml:space="preserve">{text}</t></is></c>'


def _normalise_value(value: Any) -> Any:
    """Convert NumPy scalars/arrays, pandas missing sentinels, and date-like values to XML-safe scalars."""
    if _is_scalar_missing(value):
        return None
    if isinstance(value, np.generic) or (isinstance(value, np.ndarray) and value.ndim == 0):
        try:
            value = value.item()
        except ValueError:
            pass
    if isinstance(value, (list, tuple, np.ndarray)):
        return _format_sequence_for_cell(value)
    if _is_scalar_missing(value):
        return None
    if isinstance(value, (float, np.floating)) and not math.isfinite(float(value)):
        return None
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


def _column_name(index: int) -> str:
    """Return an A1-style Excel column name for a one-based index."""
    name = ""
    while index:
        index, remainder = divmod(index - 1, 26)
        name = chr(65 + remainder) + name
    return name


def _normalise_sheet_name(sheet_name: str) -> str:
    """Apply Excel's sheet-name constraints without rejecting an export."""
    cleaned = _INVALID_XML_CHARS.sub("", str(sheet_name or ""))
    cleaned = re.sub(r"[\t\r\n]+", " ", cleaned)
    cleaned = re.sub(r"[\\/*?:\[\]]", "_", cleaned).strip().strip("'").strip()
    cleaned = cleaned[:31].strip("'").strip()
    if not cleaned or cleaned.lower() == "history":
        return "Results"
    return cleaned


_ROOT_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1"
    Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"
    Target="xl/workbook.xml"/>
</Relationships>"""
