"""对正在运行的演示栈做 BOM 冒烟：真实登录 + 真实上传 + 3 次重复。

用法：
    python evals/bom/smoke_api.py
    BOM_API_BASE=http://127.0.0.1:12305 python evals/bom/smoke_api.py

证据输出：
    evals/bom/results/api_smoke_<timestamp>.json
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from datetime import datetime
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[2]
CASES = ROOT / "evals" / "bom" / "cases"
GOLD = ROOT / "evals" / "bom" / "gold.json"
OUT = ROOT / "evals" / "bom" / "results"
BASE = os.getenv("BOM_API_BASE", "http://127.0.0.1:12305").rstrip("/")


def mime_for(path: Path) -> str:
    return {
        ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ".csv": "text/csv",
        ".md": "text/markdown",
    }.get(path.suffix.lower(), "text/plain")


def extract_bom(results: list[dict]) -> dict | None:
    metas = []
    for result in results:
        for block in result.get("blocks") or []:
            facts = block.get("facts") or {}
            if facts.get("table_type") == "bom" and facts.get("bom"):
                metas.append(facts["bom"])
    if not metas:
        return None
    if len(metas) == 1:
        return metas[0]
    items = [i for m in metas for i in m.get("items") or []]
    checks = [c for m in metas for c in m.get("checks") or []]
    return {
        "items": items, "item_count": len(items), "checks": checks,
        "confidence": min(m.get("confidence", 0) for m in metas),
    }


def fingerprint(meta: dict | None) -> str:
    if not meta:
        return "no-bom"
    canonical = [{k: i.get(k) for k in (
        "level", "part_number", "description", "spec", "quantity",
        "unit", "reference", "supplier", "remark")}
        for i in meta.get("items") or []]
    payload = json.dumps(canonical, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def main() -> int:
    s = requests.Session()
    login = s.post(f"{BASE}/api/auth/login",
                   json={"username": "admin", "password": "admin123"}, timeout=10)
    login.raise_for_status()
    token = login.json().get("access_token")
    if not token:
        raise SystemExit("登录未返回 access_token")
    headers = {"Authorization": f"Bearer {token}"}
    gold = json.loads(GOLD.read_text(encoding="utf-8"))["cases"]
    cases = []
    all_ok = True
    for path in sorted(CASES.iterdir()):
        if path.name not in gold:
            continue
        hashes = []
        first = None
        for _ in range(3):
            with path.open("rb") as f:
                r = s.post(f"{BASE}/api/parse/probe", headers=headers,
                           files={"file": (path.name, f, mime_for(path))}, timeout=30)
            r.raise_for_status()
            doc = r.json()
            meta = extract_bom(doc.get("results") or [])
            hashes.append(fingerprint(meta))
            if first is None:
                first = (doc, meta)
        doc, meta = first
        pages = doc.get("page_count", 0)
        blocks = (doc.get("results") or [{}])[0].get("blocks") or []
        notes = [n for n in ((doc.get("results") or [{}])[0].get("signals") or {}).get("notes", [])
                 if "BOM" in n]
        expected = gold[path.name]
        checks = (meta or {}).get("checks") or []
        item_count = int((meta or {}).get("item_count") or 0)
        ok = (
            bool(meta) == bool(expected["expect_bom"])
            and item_count == expected["item_count"]
            and len(set(hashes)) == 1
        )
        all_ok = all_ok and ok
        cases.append({
            "case": path.name,
            "http_pages": pages,
            "http_blocks": len(blocks),
            "detected": bool(meta),
            "item_count": item_count,
            "expected_item_count": expected["item_count"],
            "confidence": (meta or {}).get("confidence", 0),
            "checks_passed": sum(1 for c in checks if c.get("passed")),
            "checks_total": len(checks),
            "stable_3_runs": len(set(hashes)) == 1,
            "run_hashes": hashes,
            "notes": notes,
            "passed": ok,
        })
    report = {
        "schema": "bom-api-smoke/v1",
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "base_url": BASE,
        "runs_per_case": 3,
        "summary": {
            "case_count": len(cases),
            "passed_count": sum(1 for c in cases if c["passed"]),
            "stable_count": sum(1 for c in cases if c["stable_3_runs"]),
            "all_passed": all_ok,
        },
        "cases": cases,
    }
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"api_smoke_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT / "api_smoke_latest.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report["summary"], ensure_ascii=False, indent=2))
    print(path)
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
