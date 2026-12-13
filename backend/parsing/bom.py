"""BOM（物料清单）专项识别与校验。

为什么单独一层：BOM 不是普通表格。工艺/采购真正要的是
「物料标识 → 数量 → 单位 → 层级」这四件事，而不是一张看起来整齐的表。
通用表格解析只保证行列不散；BOM 还要处理：

- 中英文表头混用（物料编码 / Part Number / LCSC Part # / Component_SKU）；
- 物料编码可以为空，但名称不能为空（平铺 BOM 常见）；
- 数量带单位（`4 pcs`、`0.4 kg`、`2.5 m`）或千分位；
- 层级列空白表示沿用上一行（合并单元格被压平后的常见形态）；
- 合计行、重复表头、页脚备注不能当物料行；
- 同一物料多次出现时，要能解释是不同位号还是重复录入。

本模块是规则级实现，输入是「已有行列结构」或「多空格对齐的文本」，
不声称能识别无边框扫描图；扫描图仍应走 P1 OCR / P2 多模态。
"""
from __future__ import annotations

import csv
import html
import re
from typing import Any, Iterable

# 表头别名。键是内部字段，值是归一化后的别名（去空格/标点/大小写）。
HEADER_ALIASES: dict[str, set[str]] = {
    "level": {
        "层级", "阶次", "层", "level", "lvl", "bomlevel", "bom层级",
    },
    "item_no": {
        "序号", "项次", "行号", "item", "itemno", "no", "项号",
    },
    "parent_sku": {
        "父项", "父件", "父项物料", "父项编码", "parent", "parentsku",
        "parentitem", "parentno", "parentpartnumber",
    },
    "part_number": {
        "物料编码", "物料编号", "物料号", "料号", "零件号", "零件编号",
        "图号", "partnumber", "partno", "pn", "p/n", "itemnumber",
        "materialcode", "materialnumber", "sku", "componentsku",
        "lcscpart", "lcscpart#", "lcscpartno", "manufacturerpartnumber",
        "manufacturerpartno", "mpn", "supplierpartnumber", "supplierpartno",
        "part",
    },
    "description": {
        "物料名称", "物料描述", "名称", "品名", "描述", "零件名称",
        "description", "desc", "name", "partname", "componentname",
        "materialdescription", "comment", "value",
    },
    "spec": {
        "规格型号", "规格", "型号", "封装", "spec", "specification",
        "model", "package", "footprint", "case",
    },
    "quantity": {
        "数量", "用量", "单机用量", "需求数量", "qty", "quantity",
        "quantityper", "usage", "requiredqty", "count",
    },
    "unit": {
        "单位", "计量单位", "unit", "uom", "measure", "unitofmeasure",
    },
    "reference": {
        "位号", "参考位号", "reference", "references", "refdes",
        "designator", "referencedesignator", "tagref", "ref",
    },
    "supplier": {
        "供应商", "厂商", "制造商", "supplier", "vendor", "manufacturer",
    },
    "remark": {
        "备注", "说明", "remark", "remarks", "notes", "note", "comment",
    },
}

_FULLWIDTH = str.maketrans({
    "，": ",", "：": ":", "；": ";", "（": "(", "）": ")",
    "％": "%", "／": "/", "＃": "#", "　": " ",
})
_NUM = re.compile(r"[-+]?\d+(?:[.,]\d+)?")
_UNIT_TAIL = re.compile(
    r"(?:\s*)(pcs?|pieces?|ea|each|set|sets|kg|g|mg|m|cm|mm|m2|m²|"
    r"台|套|件|个|只|支|根|米|公斤|千克|克|升|包|卷|张|片|组|对)$",
    re.IGNORECASE,
)
_HTML_BREAK = re.compile(r"<br\s*/?>", re.IGNORECASE)
_SPACES = re.compile(r"\s+")


def normalize_label(value: Any) -> str:
    """表头归一化：全角转半角、去括号说明、去空格与标点。"""
    s = html.unescape(str(value or ""))
    s = s.translate(_FULLWIDTH).strip().lower()
    s = re.sub(r"\([^)]*\)", "", s)
    s = re.sub(r"（[^）]*）", "", s)
    s = re.sub(r"[\s_\-./\\#:：]+", "", s)
    return s


def clean_cell(value: Any) -> str:
    """单元格清洗：解 HTML 实体、折行、去多余空白，不截断业务文本。"""
    s = html.unescape(str(value or ""))
    s = _HTML_BREAK.sub(" ", s)
    s = s.replace("\u200b", "").replace("\xa0", " ")
    return _SPACES.sub(" ", s).strip()


def _match_fields(label: Any) -> list[str]:
    norm = normalize_label(label)
    if not norm:
        return []
    hits = []
    for field, aliases in HEADER_ALIASES.items():
        if norm in aliases:
            hits.append(field)
    return hits


def _map_headers(values: Iterable[Any]) -> tuple[dict[str, int], list[str]]:
    """把一行表头映射成 field -> 列号。

    `comment` 等别名同时属于 description/remark，按字段优先级先到先得，
    并且一个物理列只能映射到一个字段，避免同一列被重复解释。
    """
    order = ["part_number", "quantity", "unit", "level", "item_no",
             "parent_sku", "description", "reference", "supplier", "spec",
             "remark"]
    mapping: dict[str, int] = {}
    labels: list[str] = []
    used_cols: set[int] = set()
    for col, value in enumerate(values):
        labels.append(clean_cell(value))
        for field in _match_fields(value):
            if field in mapping or col in used_cols:
                continue
            mapping[field] = col
            used_cols.add(col)
            break
    # 按固定顺序重排，便于日志和测试稳定
    ordered = {f: mapping[f] for f in order if f in mapping}
    return ordered, labels


def _header_score(mapping: dict[str, int]) -> int:
    """表头得分：普通字段 1 分，数量/物料标识各额外 2 分。"""
    score = len(mapping)
    if "quantity" in mapping:
        score += 2
    if "part_number" in mapping or "description" in mapping:
        score += 2
    if "level" in mapping:
        score += 1
    return score


def _is_plausible_header(mapping: dict[str, int]) -> bool:
    return (
        _header_score(mapping) >= 5
        and "quantity" in mapping
        and ("part_number" in mapping or "description" in mapping)
    )


def _to_grid(table: dict[str, Any]) -> list[list[str]]:
    rows = int(table.get("n_rows") or 0)
    cols = int(table.get("n_cols") or 0)
    grid = [["" for _ in range(cols)] for _ in range(rows)]
    for cell in table.get("cells") or []:
        r, c = int(cell.get("row", 0)), int(cell.get("col", 0))
        if 0 <= r < rows and 0 <= c < cols:
            grid[r][c] = clean_cell(cell.get("value"))
    return grid


def _find_header(rows: list[list[str]]) -> tuple[int, dict[str, int], list[str], int]:
    best = (-1, -1, {}, [], 0)
    for r, row in enumerate(rows[:8]):
        mapping, labels = _map_headers(row)
        score = _header_score(mapping)
        if score > best[0]:
            best = (score, r, mapping, labels, len([v for v in row if v]))
    score, idx, mapping, labels, filled = best
    return idx, mapping, labels, score


def _is_total_row(values: list[str]) -> bool:
    first = normalize_label(values[0] if values else "")
    if not first:
        return False
    # 中文合计行常带冒号/说明；英文只认独立词，避免把
    # "Total station"（全站仪）这种正常物料名误判成合计行。
    if any(first.startswith(w) for w in ("合计", "小计", "总计", "总合计")):
        return True
    return first in {"total", "subtotal", "grandtotal", "sum"} or first.startswith(
        ("total:", "subtotal:", "grandtotal:", "grandtotal")
    )


def _parse_number(value: str) -> tuple[float | None, str | None, bool]:
    """返回 (数值, 尾部单位, 是否可解析)。"""
    s = clean_cell(value).replace("，", ",")
    if not s:
        return None, None, False
    m = _NUM.search(s)
    if not m:
        return None, None, False
    raw = m.group(0)
    if "," in raw and "." not in raw:
        parts = raw.split(",")
        # 1,000 / 12,345,678 是千分位；0,4 / 2,5 是欧洲小数逗号。
        if len(parts) > 2 or (len(parts) == 2 and len(parts[1]) == 3):
            raw = raw.replace(",", "")
        else:
            raw = raw.replace(",", ".")
    else:
        raw = raw.replace(",", "")
    try:
        num = float(raw)
    except ValueError:
        return None, None, False
    tail = s[m.end():].strip()
    unit = None
    if tail:
        um = _UNIT_TAIL.search(tail)
        if um:
            unit = um.group(1)
        else:
            # 单位列有时写成 `PCS/包`，取第一个可读片段
            unit = tail.split()[0][:12] if tail.split() else None
    return num, unit, True


def _parse_level(value: str) -> float | None:
    s = clean_cell(value)
    if not s:
        return None
    m = _NUM.search(s)
    if not m:
        return None
    try:
        return float(m.group(0).replace(",", "."))
    except ValueError:
        return None


def _row_is_header(values: list[str], mapping: dict[str, int]) -> bool:
    other, _ = _map_headers(values)
    # 重复表头：至少命中 3 个字段，且含数量或物料标识
    return len(other) >= 3 and ("quantity" in other or "part_number" in other)


def _identity(item: dict[str, Any]) -> str:
    return (item.get("part_number") or item.get("description") or "").strip()


def _check(name: str, passed: bool, detail: str) -> dict[str, Any]:
    return {"name": name, "passed": bool(passed), "detail": detail}


def parse_bom_rows(
    rows: list[list[str]],
    *,
    source: str = "",
    source_kind: str = "",
) -> dict[str, Any] | None:
    """从二维行数组识别并规范化 BOM。不是 BOM 返回 None。"""
    if not rows:
        return None
    header_idx, mapping, header_labels, score = _find_header(rows)
    if not _is_plausible_header(mapping):
        return None
    header = rows[header_idx]
    n_cols = max((len(r) for r in rows), default=0)
    items: list[dict[str, Any]] = []
    skipped_headers = 0
    skipped_totals = 0
    skipped_empty = 0
    last_level: float | None = None
    seen: dict[str, int] = {}

    def get(row: list[str], field: str) -> str:
        col = mapping.get(field)
        if col is None or col >= len(row):
            return ""
        return clean_cell(row[col])

    for offset, row in enumerate(rows[header_idx + 1:], start=header_idx + 2):
        if not any(clean_cell(v) for v in row):
            skipped_empty += 1
            continue
        if _row_is_header(row, mapping):
            skipped_headers += 1
            continue
        if _is_total_row(row):
            skipped_totals += 1
            continue

        part_number = get(row, "part_number")
        description = get(row, "description")
        if not part_number and not description:
            skipped_empty += 1
            continue

        qty_text = get(row, "quantity")
        qty, qty_unit, qty_ok = _parse_number(qty_text)
        unit = qty_unit or get(row, "unit")
        unit_inferred = False
        # 电子 BOM 常只有 Quantity 没有 UOM；整数用量默认按「件」解释，
        # 但显式标注 inferred，下游仍能区分「表里写了」和「语义补全」。
        if not unit and "unit" not in mapping and qty is not None and float(qty).is_integer():
            unit = "pcs"
            unit_inferred = True
        level_raw = get(row, "level")
        level = _parse_level(level_raw)
        if level is None:
            level = last_level
        else:
            last_level = level

        item = {
            "source_row": offset,
            "level": level,
            "level_raw": level_raw,
            "item_no": get(row, "item_no"),
            "parent_sku": get(row, "parent_sku"),
            "part_number": part_number,
            "description": description,
            "spec": get(row, "spec"),
            "quantity": qty,
            "quantity_text": qty_text,
            "quantity_parsed": qty_ok,
            "unit": unit or "",
            "unit_inferred": unit_inferred,
            "reference": get(row, "reference"),
            "supplier": get(row, "supplier"),
            "remark": get(row, "remark"),
        }
        ident = _identity(item)
        seen[ident] = seen.get(ident, 0) + 1
        items.append(item)

    if len(items) < 2:
        return None

    n = len(items)
    identity_ok = sum(1 for i in items if _identity(i))
    qty_ok_n = sum(1 for i in items if i["quantity"] is not None)
    unit_ok_n = sum(1 for i in items if i["unit"])
    unit_inferred_n = sum(1 for i in items if i.get("unit_inferred"))
    levels = [i["level"] for i in items if i["level"] is not None]
    level_jumps = 0
    prev = None
    for lv in levels:
        if prev is not None and lv > prev + 1:
            level_jumps += 1
        prev = lv

    duplicate_groups = {k: v for k, v in seen.items() if v > 1}
    duplicate_with_ref = 0
    for i in items:
        ident = _identity(i)
        if seen.get(ident, 0) > 1 and (i.get("reference") or "").strip():
            duplicate_with_ref += 1
    dup_ratio = (sum(duplicate_groups.values()) / n) if n else 0.0

    checks = [
        _check(
            "BOM 表头可映射",
            _is_plausible_header(mapping),
            f"映射字段 {len(mapping)} 个：{', '.join(mapping)}；表头行 {header_idx + 1}",
        ),
        _check("物料行数", n >= 2, f"{n} 行（跳过重复表头 {skipped_headers}、合计 {skipped_totals}、空行 {skipped_empty}）"),
        _check(
            "物料标识完整",
            identity_ok / n >= 0.95,
            f"有编码或名称 {identity_ok}/{n}",
        ),
        _check(
            "数量可解析",
            qty_ok_n / n >= 0.90,
            f"数值化 {qty_ok_n}/{n}；示例 {items[0].get('quantity_text') or '空'} → {items[0].get('quantity')}",
        ),
        _check(
            "单位可追溯",
            unit_ok_n / n >= 0.60,
            f"带单位 {unit_ok_n}/{n}；语义补 pcs {unit_inferred_n}；单位集合 {sorted({i['unit'] for i in items if i['unit']})[:6]}",
        ),
        _check(
            "层级结构",
            level_jumps == 0,
            f"层级 {sorted(set(levels))}；跨级 {level_jumps} 处" if levels else "无层级列（平铺 BOM）",
        ),
        _check(
            "重复物料可解释",
            dup_ratio <= 0.25 or duplicate_with_ref >= sum(duplicate_groups.values()),
            f"重复标识 {len(duplicate_groups)} 组 / {n} 行；带位号的重复行 {duplicate_with_ref}",
        ),
    ]
    passed = sum(1 for c in checks if c["passed"])
    confidence = round(min(0.99, 0.45 + 0.50 * passed / len(checks)), 4)
    return {
        "table_type": "bom",
        "source": source,
        "source_kind": source_kind,
        "header": header_labels[:n_cols],
        "header_row": header_idx + 1,
        "columns": {f: {"index": c, "label": header_labels[c] if c < len(header_labels) else ""}
                    for f, c in mapping.items()},
        "n_rows": len(rows),
        "n_cols": n_cols,
        "items": items,
        "item_count": n,
        "skipped": {"headers": skipped_headers, "totals": skipped_totals, "empty": skipped_empty},
        "checks": checks,
        "confidence": confidence,
        "notes": [
            f"识别 BOM 表：{n} 个物料行，置信度 {confidence}",
            "数量与单位已拆开；层级空白按上一行继承",
        ],
    }


def parse_bom_table(table: dict[str, Any]) -> dict[str, Any] | None:
    """给已有表格（cells/n_rows/n_cols）补 BOM 解释。"""
    grid = _to_grid(table)
    return parse_bom_rows(grid, source=table.get("kind", ""), source_kind="table")


def _split_ws(line: str) -> list[str]:
    # 注意：不能用 clean_cell，它会把连续空格压成一个，列边界就丢了。
    s = html.unescape(str(line or ""))
    s = _HTML_BREAK.sub(" ", s).replace("\u200b", "").replace("\xa0", " ").strip()
    if not s:
        return []
    # 先按制表符，再按 2 个以上空格；单空格保留在描述内部
    parts = [p.strip() for p in s.split("\t")]
    if len(parts) <= 1:
        parts = [p.strip() for p in re.split(r"\s{2,}", s)]
    return [clean_cell(p) for p in parts if p.strip()]


def _rows_to_cells(rows: list[list[str]]) -> list[dict[str, Any]]:
    """给纯文本 BOM 补一份与通用表格一致的 cells 视图。"""
    from parsing.tables import infer_cell_type
    n_cols = max((len(r) for r in rows), default=0)
    cells: list[dict[str, Any]] = []
    for r, row in enumerate(rows):
        for c in range(n_cols):
            value = row[c] if c < len(row) else ""
            typ, unit = infer_cell_type(value)
            cells.append({
                "row": r, "col": c, "value": value, "type": typ, "unit": unit,
                "rowspan": 1, "colspan": 1, "is_header": r == 0,
            })
    return cells


def extract_bom_tables(text: str) -> tuple[list[dict[str, Any]], str]:
    """从「多空格对齐」的纯文本中抽 BOM，返回 (表, 去掉 BOM 行后的文本)。

    只认表头能映射到 quantity + 物料标识的块，避免把普通说明文字
    或列对齐的目录误判为 BOM。Markdown / CSV / TSV 仍交给通用表解析。
    """
    lines = (text or "").splitlines()
    tables: list[dict[str, Any]] = []
    consumed: set[int] = set()
    i = 0
    while i < len(lines):
        header_fields = _split_ws(lines[i])
        mapping, _ = _map_headers(header_fields)
        if not _is_plausible_header(mapping):
            i += 1
            continue
        block = [header_fields]
        j = i + 1
        while j < len(lines):
            if not lines[j].strip():
                break
            fields = _split_ws(lines[j])
            if len(fields) < 2:
                break
            other, _ = _map_headers(fields)
            if len(other) >= 3 and _row_is_header(fields, mapping):
                break
            # 说明段落通常只有一个字段或列数骤降；保留“合计”行给校验器跳过
            if len(fields) < max(2, min(3, len(header_fields) - 2)):
                break
            block.append(fields)
            j += 1
        table = parse_bom_rows(block, source="whitespace", source_kind="text")
        if table:
            table["source_lines"] = [i + 1, j]
            table["cells"] = _rows_to_cells(block)
            table["row_widths"] = [len(r) for r in block]
            tables.append(table)
            consumed.update(range(i, j))
            i = j
        else:
            i += 1

    if not tables:
        return [], text
    plain = "\n".join("" if idx in consumed else line for idx, line in enumerate(lines))
    return tables, plain


def bom_to_context(bom: dict[str, Any], max_rows: int = 60) -> str:
    """给 LLM 的 BOM 线性化上下文：保留表头、行号、数量与单位。"""
    header = bom.get("header") or []
    lines = [
        "[BOM 表 · 物料清单]",
        f"物料行: {bom.get('item_count', 0)}；置信度: {bom.get('confidence')}",
        "表头: " + " | ".join(header[:12]),
    ]
    for idx, item in enumerate(bom.get("items") or []):
        if idx >= max_rows:
            lines.append(f"... 其余 {len(bom['items']) - max_rows} 行已省略")
            break
        parts = []
        for key in ("level", "part_number", "description", "spec",
                    "quantity", "unit", "reference", "supplier"):
            value = item.get(key)
            if value not in (None, ""):
                parts.append(f"{key}={value}")
        lines.append(f"[行{item.get('source_row', idx + 1)}] " + " | ".join(parts))
    failed = [c["name"] for c in bom.get("checks") or [] if not c["passed"]]
    if failed:
        lines.append("BOM 结构告警: " + "、".join(failed))
    return "\n".join(lines)


__all__ = [
    "HEADER_ALIASES", "clean_cell", "normalize_label", "parse_bom_rows",
    "parse_bom_table", "extract_bom_tables", "bom_to_context",
]
