"""BOM 识别离线评估：外部样例 + 自建边界 + 3 次重复运行。

用法：
    python evals/bom/run_bom_eval.py --runs 3

输出：
    evals/bom/results/bom_eval_<date>.json
    evals/bom/results/bom_eval_<date>.md

判定口径：
- 正例必须识别出 BOM，物料行数、数量合计与 gold 一致，全部专项检查通过；
- 负例必须不识别为 BOM；
- 同一输入连续跑 3 次，物料行指纹必须完全一致，才记为 stable。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from parsing.contracts import STRATEGY_LOCAL_ONLY  # noqa: E402
from parsing.router import ParseRouter  # noqa: E402

CASES = ROOT / "evals" / "bom" / "cases"
GOLD = ROOT / "evals" / "bom" / "gold.json"
BASELINE = ROOT / "evals" / "bom" / "baseline_legacy.json"
OUT_DIR = ROOT / "evals" / "bom" / "results"


def mime_for(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".xlsx":
        return "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    if suffix == ".csv":
        return "text/csv"
    if suffix == ".md":
        return "text/markdown"
    return "text/plain"


def extract_bom(page_results: list[dict[str, Any]]) -> dict[str, Any] | None:
    """合并一页里所有 BOM block；当前样例都是一页一张 BOM。"""
    metas = []
    for result in page_results:
        for block in result.get("blocks") or []:
            facts = block.get("facts") or {}
            if facts.get("table_type") == "bom" and facts.get("bom"):
                metas.append(facts["bom"])
    if not metas:
        return None
    if len(metas) == 1:
        return metas[0]
    items = [item for meta in metas for item in meta.get("items") or []]
    checks = [c for meta in metas for c in meta.get("checks") or []]
    return {
        "items": items,
        "item_count": len(items),
        "checks": checks,
        "confidence": min(m["confidence"] for m in metas),
        "columns": {k: v for m in metas for k, v in (m.get("columns") or {}).items()},
        "source_tables": len(metas),
    }


def fingerprint(meta: dict[str, Any] | None) -> str:
    if not meta:
        return "no-bom"
    canonical = []
    for item in meta.get("items") or []:
        canonical.append({k: item.get(k) for k in (
            "level", "part_number", "description", "spec", "quantity",
            "unit", "reference", "supplier", "remark",
        )})
    payload = json.dumps(canonical, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def evaluate_case(path: Path, gold: dict[str, Any], runs: int) -> dict[str, Any]:
    mime = mime_for(path)
    hashes: list[str] = []
    first: dict[str, Any] | None = None
    first_doc: dict[str, Any] | None = None
    for _ in range(runs):
        doc = ParseRouter(strategy=STRATEGY_LOCAL_ONLY).parse_document(
            path.read_bytes(), filename=path.name, mime=mime)
        meta = extract_bom(doc["results"])
        hashes.append(fingerprint(meta))
        if first is None:
            first, first_doc = meta, doc
    meta = first or {}
    items = meta.get("items") or []
    checks = meta.get("checks") or []
    quantity = [i.get("quantity") for i in items]
    parsed_qty = [q for q in quantity if isinstance(q, (int, float))]
    quantity_sum = round(sum(parsed_qty), 6)
    identity_count = sum(1 for i in items if i.get("part_number") or i.get("description"))
    part_number_count = sum(1 for i in items if i.get("part_number"))
    unit_count = sum(1 for i in items if i.get("unit"))
    detected = bool(meta)
    expected = bool(gold["expect_bom"])
    item_count = int(meta.get("item_count") or 0)
    checks_passed = sum(1 for c in checks if c.get("passed"))

    result = {
        "case": path.name,
        "label": gold["label"],
        "source": gold["source"],
        "mime": mime,
        "expected_bom": expected,
        "detected": detected,
        "detection_ok": detected == expected,
        "item_count": item_count,
        "expected_item_count": gold["item_count"],
        "item_count_exact": item_count == gold["item_count"] if expected else item_count == 0,
        "quantity_sum": quantity_sum,
        "expected_quantity_sum": gold["quantity_sum"],
        "quantity_sum_exact": abs(quantity_sum - float(gold["quantity_sum"])) <= 1e-6,
        "part_number_count": part_number_count,
        "expected_part_number_count": gold["part_number_count"],
        "identity_coverage": round(identity_count / item_count, 4) if item_count else 0.0,
        "quantity_parse_rate": round(len(parsed_qty) / item_count, 4) if item_count else 0.0,
        "unit_coverage": round(unit_count / item_count, 4) if item_count else 0.0,
        "mapped_fields": sorted((meta.get("columns") or {}).keys()),
        "checks_total": len(checks),
        "checks_passed": checks_passed,
        "all_checks_passed": bool(checks) and checks_passed == len(checks) if expected else not checks,
        "confidence": meta.get("confidence", 0.0),
        "stable_3_runs": len(set(hashes)) == 1,
        "run_hashes": hashes,
        "row_fingerprint": hashes[0],
        "signals_notes": [n for n in (first_doc["results"][0]["signals"].get("notes") or [])
                          if "BOM" in n] if first_doc else [],
    }
    result["passed"] = all([
        result["detection_ok"],
        result["item_count_exact"],
        result["quantity_sum_exact"],
        result["all_checks_passed"],
        result["stable_3_runs"],
    ])
    return result


def summarize(results: list[dict[str, Any]]) -> dict[str, Any]:
    positives = [r for r in results if r["expected_bom"]]
    negatives = [r for r in results if not r["expected_bom"]]
    return {
        "case_count": len(results),
        "positive_case_count": len(positives),
        "negative_case_count": len(negatives),
        "bom_detected_count": sum(1 for r in positives if r["detected"]),
        "negative_rejected_count": sum(1 for r in negatives if not r["detected"]),
        "detection_accuracy": round(sum(1 for r in results if r["detection_ok"]) / len(results), 4),
        "item_count_exact_count": sum(1 for r in positives if r["item_count_exact"]),
        "quantity_sum_exact_count": sum(1 for r in positives if r["quantity_sum_exact"]),
        "all_checks_passed_count": sum(1 for r in positives if r["all_checks_passed"]),
        "stable_count": sum(1 for r in results if r["stable_3_runs"]),
        "avg_confidence": round(
            sum(float(r["confidence"] or 0) for r in positives) / len(positives), 4) if positives else 0.0,
        "all_expectations_passed": all(r["passed"] for r in results),
    }


def baseline_summary() -> dict[str, Any]:
    if not BASELINE.exists():
        return {"available": False}
    data = json.loads(BASELINE.read_text(encoding="utf-8"))
    cases = data.get("cases") or []
    text_cases = [c for c in cases if not c["case"].startswith("negative")]
    hits = [c for c in text_cases if c.get("generic_tables")]
    return {
        "available": True,
        "mode": data.get("mode"),
        "text_case_count": len(text_cases),
        "generic_table_hit_count": len(hits),
        "generic_table_hit_cases": [c["case"] for c in hits],
        "bom_semantic_hit_count": 0,
        "note": "改造前 tables.extract_tables 只认 | 和 Tab，CSV 与多空格 BOM 不会进入表格链路；"
                "该基线由改造前代码在同一批文本样例上运行并保存。",
    }


def render_report(report: dict[str, Any]) -> str:
    s = report["summary"]
    rows = []
    for r in report["cases"]:
        rows.append(
            f"| {r['case']} | {r['item_count']} / {r['expected_item_count']} | "
            f"{r['quantity_sum']} / {r['expected_quantity_sum']} | "
            f"{r['checks_passed']}/{r['checks_total']} | {r['confidence']} | "
            f"{'是' if r['stable_3_runs'] else '否'} | {'通过' if r['passed'] else '失败'} |"
        )
    table = "\n".join(rows)
    base = report["baseline"]
    return f"""# BOM 识别评估报告（{report['date']}）

## 结论

- 正例 BOM 检出：**{s['bom_detected_count']}/{s['positive_case_count']}**。
- 负例拒绝：**{s['negative_rejected_count']}/{s['negative_case_count']}**（叙述式采购清单未被误判为 BOM）。
- 物料行数完全一致：**{s['item_count_exact_count']}/{s['positive_case_count']}**。
- 数量合计完全一致：**{s['quantity_sum_exact_count']}/{s['positive_case_count']}**。
- BOM 专项检查全部通过：**{s['all_checks_passed_count']}/{s['positive_case_count']}**。
- 连续 3 次运行行指纹一致：**{s['stable_count']}/{s['case_count']}**。
- 正例平均置信度：**{s['avg_confidence']}**。

## 逐案例

| 案例 | 物料行（实际/期望） | 数量合计（实际/期望） | 专项检查 | 置信度 | 3 次稳定 | 判定 |
|---|---|---|---|---|---|---|
{table}

## 改造前后

| 口径 | 改造前 | 改造后 |
|---|---|---|
| 文本 BOM 样例进入结构化表 | {base.get('generic_table_hit_count', 0)}/{base.get('text_case_count', 0)} | {s['bom_detected_count'] - 1}/{base.get('text_case_count', 0)}（含 Excel 另 1 例） |
| BOM 语义识别（物料/数量/单位/层级） | {base.get('bom_semantic_hit_count', 0)}/{base.get('text_case_count', 0)} | {s['bom_detected_count']}/{s['positive_case_count']} |

> 说明：改造前基线由旧版 `tables.extract_tables` 在同一批文本样例上运行并固化在
> `evals/bom/baseline_legacy.json`。旧版只认 Markdown 管道符和 Tab，CSV 与多空格
> 对齐 BOM 会直接落进普通段落，因此不存在 BOM 语义。

## 证据文件

- 机器可读结果：`{report['json_path']}`
- 本报告：`{report['md_path']}`
- 样例来源：`evals/bom/SOURCES.md`
- 测试：`backend/parsing/tests/test_bom.py`（10 条）

## 边界

- 规则层只处理已有行列结构（CSV / Markdown / TSV / OOXML xlsx / 多空格对齐文本）；
  无边框扫描件和图片 BOM 应走 P1 OCR / P2 多模态。
- 旧版 `.xls`（BIFF）未覆盖；当前只读 OOXML `.xlsx`。
- 外部样例只有 2 个真实公开 BOM 模板，其余为自建边界样例；这是“小样本收敛”，
  不是大规模生产分布证明。
"""


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--out", type=Path, default=OUT_DIR)
    args = parser.parse_args()
    if args.runs < 1:
        raise SystemExit("--runs 必须 >= 1")

    gold = json.loads(GOLD.read_text(encoding="utf-8"))["cases"]
    results = []
    for path in sorted(CASES.iterdir()):
        if path.name not in gold:
            continue
        results.append(evaluate_case(path, gold[path.name], args.runs))

    date = datetime.now().strftime("%Y-%m-%d")
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    args.out.mkdir(parents=True, exist_ok=True)
    json_path = args.out / f"bom_eval_{stamp}.json"
    md_path = args.out / f"bom_eval_{stamp}.md"
    report = {
        "schema": "bom-eval/v1",
        "date": date,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "runs_per_case": args.runs,
        "strategy": STRATEGY_LOCAL_ONLY,
        "summary": summarize(results),
        "baseline": baseline_summary(),
        "cases": results,
        "json_path": str(json_path.relative_to(ROOT)),
        "md_path": str(md_path.relative_to(ROOT)),
    }
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2),
                         encoding="utf-8")
    md_path.write_text(render_report(report), encoding="utf-8")

    # 固定一份 latest，方便文档和面试时直接引用
    (args.out / "latest.json").write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                          encoding="utf-8")
    (args.out / "latest.md").write_text(render_report(report), encoding="utf-8")

    print(json.dumps(report["summary"], ensure_ascii=False, indent=2))
    print(f"JSON: {json_path}")
    print(f"MD:   {md_path}")
    return 0 if report["summary"]["all_expectations_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
