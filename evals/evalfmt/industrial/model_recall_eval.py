"""制造业硬样本：多文档 × 多通道 型号召回收敛。

每个 case 的 gold 都是人工读渲染图确认的，不拿任何解析器自己的输出当真值。

样本不在仓库里（`.data/` 已 gitignore），需自行下载到 `.data/eval-hard/`：

    servo_veichi.pdf     https://www.veichi.cn/Uploads/20251114015805_009265.pdf
    servo_boneng.pdf     https://static.boneng.com/website/file/2026/10/15/me-an-26-10-fed2ecf0.pdf
    servo_ctb.pdf        https://www.ctb.com.cn/FileUpload/DownLoadInfosFile/伺服电机选型手册-CTB-PI-S-2409-02-01_20250106084308.pdf
    contract_jiangsu.pdf http://www.ccgp-jiangsu.gov.cn/fileApi/320000/ac4049b7bc8b45929c88274f59d48b3c.pdf

结论与判据见 `docs/reports/evaluation/model-recall-convergence.md`。
"""
from __future__ import annotations

import io
import re
import sys
import time
from pathlib import Path

DIR = Path(".data/eval-hard")

MODEL_RE = re.compile(r"\b[A-Z][A-Z0-9]*(?:[-_*□][A-Z0-9*□]+){1,8}\b")
TAIL_DASH = re.compile(r"[A-Z0-9]-$")
TAIL_ALNUM = re.compile(r"[A-Z0-9]$")
HEAD_ALNUM = re.compile(r"^[A-Z0-9]")
HEAD_DASH = re.compile(r"^-[A-Z0-9]")
MODEL_SHAPE = re.compile(r"^[A-Z][A-Z0-9\-*□_]{7,}$")
MODEL_TAIL = re.compile(r"^[A-Z0-9][A-Z0-9\-*□_]{2,12}$")
MODEL_DONE = re.compile(r"\*[0-9]+$")
NEW_MODEL_HEAD = re.compile(r"^[A-Z]{2,5}[0-9]|^[A-Z]{2,3}-[A-Z]")


# ---------------- gold（人工读图） ----------------
def veichi_gold() -> list[str]:
    rows = [
        ("V9E-M13A", "R8515"), ("V9E-M13D", "R8515"),
        ("V9E-M13A", "1R315"), ("V9E-M13D", "1R315"),
        ("V9E-M13A", "1R815"), ("V9E-M13D", "1R815"),
        ("V9E-M13A", "2R315"), ("V9E-M13D", "2R315"),
        ("V9E-M13A", "1R020"), ("V9E-M13D", "1R020"),
        ("V9E-L13A", "1R530"), ("V9E-L13D", "1R530"),
        ("V9E-M13A", "1R520"), ("V9E-M13D", "1R520"),
        ("V9E-L13A", "2R030"), ("V9E-L13D", "2R030"),
        ("V9E-M13A", "2R020"),
    ]
    return [f"{h}-{t}-*{s}" for h, t in rows for s in ("1", "2")]


def boneng_gold() -> list[str]:
    """p6 左表 18 行马达订货号 + 2 个驱动器订货号占位。"""
    spec = [
        ("020S", "0.1", "E30", "131"), ("030S", "0.2", "E30", "131"),
        ("030M", "0.4", "E30", "131"), ("030L", "0.6", "E30", "131"),
        ("040S", "0.75", "E30", "131"), ("040M", "1", "E30", "131"),
        ("040L", "1.2", "E30", "131"), ("055S", "1.5", "E30", "111"),
        ("055M", "2", "E30", "111"), ("055L", "2.6", "E30", "111"),
        ("065S", "1.1", "E20", "111"), ("065M", "1.3", "E15", "111"),
        ("065L", "1.8", "E15", "111"), ("065H", "2.3", "E15", "111"),
        ("090S", "3", "E15", "111"), ("090M", "4.5", "E15", "111"),
        ("090L", "5.5", "E15", "111"), ("090H", "7.5", "E15", "111"),
    ]
    gold = [f"ME{s}1{se}FA0-N5\u25a106-{t}" for s, _, se, t in spec]
    gold += ["AN-A3A75-S-\u25a1\u25a1", "AN-A3B30-S-\u25a1\u25a1"]
    return gold


# ---------------- 拼接 ----------------
def join_broken(text: str, mode: str = "aggressive") -> str:
    if mode == "off":
        return text
    out: list[str] = []
    for ln in text.split("\n"):
        cur = ln.strip()
        if out:
            prev = out[-1].rstrip()
            if TAIL_DASH.search(prev) and HEAD_ALNUM.match(cur):
                out[-1] = prev + cur
                continue
            if TAIL_ALNUM.search(prev) and HEAD_DASH.match(cur):
                out[-1] = prev + cur
                continue
            if mode == "aggressive":
                if (MODEL_SHAPE.match(prev) and MODEL_TAIL.match(cur)
                        and not MODEL_DONE.search(prev)
                        and not NEW_MODEL_HEAD.match(cur)):
                    out[-1] = prev + cur
                    continue
        out.append(ln)
    return "\n".join(out)


def strict_hit(model: str, body: str) -> bool:
    pat = re.compile(r"(?<![A-Za-z0-9\-*□_])" + re.escape(model) + r"(?![A-Za-z0-9\-*□_])")
    return bool(pat.search(body))


def score(gold: list[str], text: str, mode: str) -> dict:
    body = join_broken(text, mode)
    hit = [g for g in gold if strict_hit(g, body)]
    return {"recall": len(hit) / len(gold) if gold else 0.0,
            "hit": len(hit), "miss": [g for g in gold if g not in hit]}


def single_page_pdf(src: Path, pno: int) -> bytes:
    from pypdf import PdfReader, PdfWriter
    w = PdfWriter()
    w.add_page(PdfReader(str(src)).pages[pno - 1])
    buf = io.BytesIO()
    w.write(buf)
    return buf.getvalue()


def main() -> int:
    sys.path.insert(0, ".")
    from pypdf import PdfReader
    from webapp import mineru

    cases = [
        ("veichi p17", "servo_veichi.pdf", 17, veichi_gold()),
        ("boneng p6", "servo_boneng.pdf", 6, boneng_gold()),
    ]

    for label, fname, pno, gold in cases:
        src = DIR / fname
        print("=" * 78)
        print(f"{label}  gold={len(gold)}")
        t0 = time.perf_counter()
        txt = PdfReader(str(src)).pages[pno - 1].extract_text() or ""
        ms_p = (time.perf_counter() - t0) * 1000
        t0 = time.perf_counter()
        md = mineru.markdown_from_pages(
            mineru.parse_pdf(single_page_pdf(src, pno), f"{src.stem}_p{pno}.pdf")["pages"])
        ms_m = (time.perf_counter() - t0) * 1000

        print(f"  文本层 {len(txt)} 字 / MinerU {len(md)} 字")
        print(f"  {'通道':<22}{'recall':>8}{'命中':>6}{'ms':>8}  漏抽")
        print("  " + "-" * 62)
        for base, body, ms_ in (("pypdf", txt, ms_p), ("mineru", md, ms_m)):
            for mode in ("off", "conservative", "aggressive"):
                s = score(gold, body, mode)
                miss = ",".join(s["miss"])[:24] if s["miss"] else "-"
                print(f"  {base+'+'+mode:<22}{s['recall']*100:>7.1f}%{s['hit']:>6}{ms_:>8.0f}  {miss}")
        print()

    return 0


if __name__ == "__main__":
    sys.exit(main())
