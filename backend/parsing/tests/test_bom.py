"""BOM 识别专项测试：结构、语义、Excel、负例与确定性。"""
from __future__ import annotations

import hashlib
import io
import json
import zipfile

from parsing import bom, tables, xlsx
from parsing.contracts import STRATEGY_LOCAL_ONLY
from parsing.router import ParseRouter

CN_BOM = """层级,物料编码,物料名称,规格型号,数量,单位,位号,供应商,备注
1,ASM-1000,伺服驱动器总成,SD-750W,1,套,,汇川,整机
2,PCB-2001,主控板,6层 1.6mm,1,件,U1,华强,核心板
2,CON-3001,电源连接器,2P 5.08mm,2,个,J1/J2,立讯,
2,CAP-4001,铝电解电容,1000uF 25V,4,个,C1-C4,尼吉康,
3,SCR-5001,M3x8 螺钉,不锈钢,4,个,,,紧固件
合计,,,,16,,,,
备注：数量为单机用量
"""


def _parse_csv(text: str):
    ts, plain = tables.extract_tables(text)
    assert ts, plain
    return bom.parse_bom_table(ts[0])


def test_csv_bom_enters_table_pipeline_and_maps_chinese_headers():
    meta = _parse_csv(CN_BOM)
    assert meta is not None
    assert meta["item_count"] == 5
    assert meta["skipped"]["totals"] == 1
    assert [i["level"] for i in meta["items"]] == [1, 2, 2, 2, 3]
    assert meta["items"][0]["part_number"] == "ASM-1000"
    assert meta["items"][0]["quantity"] == 1
    assert meta["items"][2]["unit"] == "个"
    assert meta["items"][2]["reference"] == "J1/J2"
    assert meta["confidence"] >= 0.90
    assert all(c["passed"] for c in meta["checks"])


def test_flat_bom_without_part_numbers_uses_description_fallback():
    text = """Item,Category,Description,Qty,Unit,Supplier
1,Enclosure,Wall mount enclosure 800x600,1,ea,Acme
2,Power,24V power supply,2,ea,Acme
3,Cable,Cable gland M20,10,ea,Acme
"""
    meta = _parse_csv(text)
    assert meta is not None and meta["item_count"] == 3
    assert meta["items"][0]["part_number"] == ""
    assert meta["items"][0]["description"].startswith("Wall mount")
    # 料号为空时，描述就是可追溯的物料标识，不能因此判失败
    check = next(c for c in meta["checks"] if c["name"] == "物料标识完整")
    assert check["passed"]


def test_quantity_unit_split_and_thousands_separator():
    text = """part number,description,quantity,unit
P-1,螺丝,"1,000",pcs
P-2,线材,2.5,m
P-3,胶水,0.4,kg
"""
    meta = _parse_csv(text)
    assert meta["items"][0]["quantity"] == 1000
    assert meta["items"][1]["quantity"] == 2.5
    assert meta["items"][2]["unit"] == "kg"


def test_repeated_header_and_total_rows_are_skipped():
    text = """Part Number,Description,Qty,UOM
P-1,主板,1,pcs
Part Number,Description,Qty,UOM
P-2,电源,2,pcs
合计,,3,
"""
    meta = _parse_csv(text)
    assert meta["item_count"] == 2
    assert meta["skipped"]["headers"] == 1
    assert meta["skipped"]["totals"] == 1


def test_whitespace_aligned_bom_is_extracted_and_removed_from_plain():
    text = """BOM for Gearbox Assembly
Level  Part Number      Description              Qty  UOM  Reference
1      GB-1000          Gearbox assembly         1    ea
2      SH-2101          Input shaft              1    ea   S1
2      BR-3201          Bearing 6205             2    ea   B1,B2
Total                                          4
"""
    metas, plain = bom.extract_bom_tables(text)
    assert len(metas) == 1
    meta = metas[0]
    assert meta["item_count"] == 3
    assert meta["items"][1]["part_number"] == "SH-2101"
    assert "GB-1000" not in plain
    assert "BOM for Gearbox" in plain


def test_narrative_procurement_list_is_not_bom():
    text = """CropSentry Hardware BOM
The following parts were purchased for the field unit.
- one weatherproof enclosure
- two soil moisture probes
- one solar charge controller
We assembled the unit in September and tested it for two weeks.
"""
    metas, plain = bom.extract_bom_tables(text)
    assert metas == [] and plain == text
    ts, _ = tables.extract_tables(text)
    assert ts == []


def test_xlsx_reader_preserves_sheet_and_bom():
    payload = _minimal_xlsx([
        ["层级", "物料编码", "物料名称", "数量", "单位"],
        ["1", "X-1", "机架", "1", "台"],
        ["2", "X-2", "横梁", "4", "件"],
    ])
    assert xlsx.is_xlsx(payload)
    sheets = xlsx.read_xlsx(payload)
    assert len(sheets) == 1 and sheets[0]["sheet_name"] == "BOM"
    meta = bom.parse_bom_table(sheets[0])
    assert meta is not None and meta["item_count"] == 2


def test_router_reads_xlsx_as_bom_block_not_binary_text():
    payload = _minimal_xlsx([
        ["Part Number", "Description", "Qty", "UOM"],
        ["R-1", "10k resistor", "8", "pcs"],
        ["C-1", "100nF capacitor", "3", "pcs"],
    ])
    rep = ParseRouter(strategy=STRATEGY_LOCAL_ONLY).parse_document(
        payload, filename="bom.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    blocks = rep["results"][0]["blocks"]
    boms = [b for b in blocks if (b.get("facts") or {}).get("table_type") == "bom"]
    assert len(boms) == 1
    assert boms[0]["facts"]["bom"]["item_count"] == 2
    assert any("BOM" in n for n in rep["results"][0]["signals"]["notes"])


def test_three_runs_have_identical_row_fingerprint():
    payload = CN_BOM.encode()
    prints = []
    for _ in range(3):
        rep = ParseRouter(strategy=STRATEGY_LOCAL_ONLY).parse_document(
            payload, filename="bom.csv", mime="text/csv")
        meta = next(b["facts"]["bom"] for b in rep["results"][0]["blocks"]
                    if (b.get("facts") or {}).get("table_type") == "bom")
        canonical = json.dumps(
            [{k: i.get(k) for k in ("level", "part_number", "description",
                                    "quantity", "unit", "reference")}
             for i in meta["items"]],
            ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        prints.append(hashlib.sha256(canonical.encode()).hexdigest()[:16])
    assert len(set(prints)) == 1


def test_malformed_quantity_is_reported_not_hidden():
    text = """Part Number,Description,Qty,UOM
P-1,主板,一,pcs
P-2,电源,二,pcs
"""
    meta = _parse_csv(text)
    qty_check = next(c for c in meta["checks"] if c["name"] == "数量可解析")
    assert not qty_check["passed"]
    assert meta["confidence"] < 0.95


def _minimal_xlsx(rows: list[list[str]]) -> bytes:
    """构造最小 OOXML，避免测试环境依赖 openpyxl。"""
    def col(n: int) -> str:
        s = ""
        n += 1
        while n:
            n, r = divmod(n - 1, 26)
            s = chr(65 + r) + s
        return s

    sheet_rows = []
    for r, row in enumerate(rows, 1):
        cells = []
        for c, value in enumerate(row):
            ref = f"{col(c)}{r}"
            cells.append(
                f'<c r="{ref}" t="inlineStr"><is><t>{_xml(value)}</t></is></c>'
            )
        sheet_rows.append(f'<row r="{r}">{"".join(cells)}</row>')
    sheet = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(sheet_rows)}</sheetData></worksheet>'
    )
    workbook = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="BOM" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        'Target="worksheets/sheet1.xml"/></Relationships>'
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml",
                   '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="xml" ContentType="application/xml"/></Types>')
        z.writestr("xl/workbook.xml", workbook)
        z.writestr("xl/_rels/workbook.xml.rels", rels)
        z.writestr("xl/worksheets/sheet1.xml", sheet)
    return buf.getvalue()


def _xml(value: str) -> str:
    return (value.replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;"))
