"""轻量 XLSX（OOXML）读取：不引入 openpyxl/pandas。

BOM 在制造业最常见的载体就是 Excel。解析器如果只吃 CSV/Markdown，
用户在线上传 `.xlsx` 时会得到一段二进制乱码——这不是「能力边界」，
而是可以避免的入口缺口。这里用标准库 `zipfile + ElementTree` 读取
`xl/workbook.xml`、共享字符串和 worksheet，保留合并单元格的
rowspan/colspan，再复用 `parsing.tables` 的单元格类型推断。

边界：只读单元格值，不计算公式、不还原样式/颜色/批注；公式单元格
取缓存值（`<v>`），没有缓存值则为空。这足够让 BOM 的物料、数量、
层级进入结构化链路，但不等同于完整 Excel 计算引擎。
"""
from __future__ import annotations

import io
import posixpath
import re
import zipfile
from typing import Any
from xml.etree import ElementTree as ET

NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS_PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"

_XLSX_MIMES = (
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.ms-excel.sheet.macroenabled.12",
)
XLSX_MIMES = _XLSX_MIMES


def is_xlsx(payload: bytes) -> bool:
    if not payload or not payload.startswith(b"PK"):
        return False
    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as z:
            names = set(z.namelist())
            return "xl/workbook.xml" in names and any(
                n.startswith("xl/worksheets/sheet") and n.endswith(".xml") for n in names
            )
    except Exception:
        return False


def _text_of(node: ET.Element) -> str:
    return "".join(t.text or "" for t in node.iter(f"{{{NS_MAIN}}}t"))


def _shared_strings(z: zipfile.ZipFile) -> list[str]:
    if "xl/sharedStrings.xml" not in z.namelist():
        return []
    root = ET.fromstring(z.read("xl/sharedStrings.xml"))
    return [_text_of(si) for si in root.findall(f"{{{NS_MAIN}}}si")]


def _col_index(ref: str) -> int:
    letters = re.match(r"([A-Za-z]+)", ref or "")
    if not letters:
        return 0
    n = 0
    for ch in letters.group(1).upper():
        n = n * 26 + (ord(ch) - 64)
    return max(0, n - 1)


def _sheet_targets(z: zipfile.ZipFile) -> list[tuple[str, str]]:
    names = set(z.namelist())
    rels: dict[str, str] = {}
    rel_path = "xl/_rels/workbook.xml.rels"
    if rel_path in names:
        root = ET.fromstring(z.read(rel_path))
        for rel in root.findall(f"{{{NS_PKG_REL}}}Relationship"):
            rid, target = rel.get("Id"), rel.get("Target") or ""
            if not rid or not target:
                continue
            if target.startswith("/"):
                rels[rid] = target.lstrip("/")
            else:
                rels[rid] = posixpath.normpath(posixpath.join("xl", target))
    out: list[tuple[str, str]] = []
    if "xl/workbook.xml" in names:
        root = ET.fromstring(z.read("xl/workbook.xml"))
        for sheet in root.findall(f".//{{{NS_MAIN}}}sheet"):
            name = sheet.get("name") or f"Sheet{len(out) + 1}"
            rid = sheet.get(f"{{{NS_REL}}}id") or ""
            target = rels.get(rid)
            if target and target in names:
                out.append((name, target))
    if not out:
        for n in sorted(x for x in names if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", x)):
            out.append((posixpath.basename(n), n))
    return out


def _merged_ranges(root: ET.Element) -> dict[tuple[int, int], tuple[int, int]]:
    spans: dict[tuple[int, int], tuple[int, int]] = {}
    for merge in root.findall(f".//{{{NS_MAIN}}}mergeCell"):
        ref = merge.get("ref") or ""
        if ":" not in ref:
            continue
        a, b = ref.split(":", 1)
        r1, c1 = int(re.sub(r"\D", "", a) or 1), _col_index(a)
        r2, c2 = int(re.sub(r"\D", "", b) or 1), _col_index(b)
        if r2 >= r1 and c2 >= c1:
            spans[(r1 - 1, c1)] = (r2 - r1 + 1, c2 - c1 + 1)
    return spans


def _cell_value(cell: ET.Element, shared: list[str]) -> str:
    typ = cell.get("t") or ""
    if typ == "inlineStr":
        node = cell.find(f"{{{NS_MAIN}}}is")
        return _text_of(node) if node is not None else ""
    v = cell.find(f"{{{NS_MAIN}}}v")
    raw = (v.text or "") if v is not None else ""
    if typ == "s":
        try:
            return shared[int(raw)]
        except (ValueError, IndexError):
            return ""
    if typ == "b":
        return "TRUE" if raw == "1" else "FALSE" if raw == "0" else raw
    if not raw:
        return ""
    # Excel 把整数存成 `1` 或 `1.0`；BOM 展示成 `1` 更自然
    if re.fullmatch(r"[-+]?\d+\.0+", raw):
        return raw.split(".")[0]
    return raw


def _parse_sheet(z: zipfile.ZipFile, sheet_name: str, path: str,
                 shared: list[str]) -> dict[str, Any] | None:
    root = ET.fromstring(z.read(path))
    merged = _merged_ranges(root)
    grid: dict[int, dict[int, str]] = {}
    max_r = max_c = -1
    for row in root.findall(f".//{{{NS_MAIN}}}row"):
        try:
            r = int(row.get("r") or 0) - 1
        except ValueError:
            continue
        if r < 0:
            continue
        for cell in row.findall(f"{{{NS_MAIN}}}c"):
            c = _col_index(cell.get("r") or "")
            value = _cell_value(cell, shared)
            if value == "":
                continue
            grid.setdefault(r, {})[c] = value
            max_r, max_c = max(max_r, r), max(max_c, c)
    if max_r < 0 or max_c < 0:
        return None
    n_rows, n_cols = max_r + 1, max_c + 1
    cells: list[dict[str, Any]] = []
    for r in range(n_rows):
        for c in range(n_cols):
            value = grid.get(r, {}).get(c, "")
            rowspan, colspan = merged.get((r, c), (1, 1))
            # 合并区域只有左上角有值；其余格子留空但保留跨度
            if value == "" and (rowspan > 1 or colspan > 1):
                continue
            typ, unit = _infer(value)
            cells.append({
                "row": r, "col": c, "value": value, "type": typ, "unit": unit,
                "rowspan": rowspan, "colspan": colspan,
                "is_header": r == 0 and bool(value),
            })
    header = [grid.get(0, {}).get(c, "") for c in range(n_cols)]
    table = {
        "kind": "xlsx", "sheet_name": sheet_name,
        "n_rows": n_rows, "n_cols": n_cols,
        "header": header, "cells": cells,
        "row_widths": [n_cols] * n_rows,
        "caption": "", "source_delim": None,
    }
    from parsing import tables
    checks, confidence = tables.validate_table(table)
    table["checks"] = checks
    table["confidence"] = confidence
    return table


def _infer(value: str) -> tuple[str, str | None]:
    from parsing.tables import infer_cell_type
    return infer_cell_type(value)


def read_xlsx(payload: bytes, max_sheets: int = 20) -> list[dict[str, Any]]:
    """读取 xlsx，返回每个非空 sheet 的表格结构；损坏文件返回 []。"""
    if not is_xlsx(payload):
        return []
    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as z:
            shared = _shared_strings(z)
            tables: list[dict[str, Any]] = []
            for name, path in _sheet_targets(z)[:max_sheets]:
                table = _parse_sheet(z, name, path, shared)
                if table:
                    tables.append(table)
            return tables
    except Exception:
        return []


__all__ = ["is_xlsx", "read_xlsx", "_XLSX_MIMES"]
