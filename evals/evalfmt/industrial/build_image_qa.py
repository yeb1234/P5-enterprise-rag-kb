"""造「图依赖」测试集：答案只能从图里读到，页面上找不到。

为什么要双模型交叉验证：
单个模型读图会读错，读错的 gold 会把评测变成"测模型的错觉"。这里让
`deepseek-flash` 与 `intern-s2` 各读一次可见文字，**只取两边都读出来的**
作为候选 gold——两个不同模型在同一处犯同样错误的概率，远小于单个模型。

最关键的一步是最后的过滤器：如果某个候选答案在**该页正文里已经出现**，
那这道题就不是图依赖题，必须剔掉。不剔的话，"纯文本"路线也能答对，
整组对照就失去意义。

产物 `image_qa.jsonl`，每题带：问题、gold、图路径、页面、以及该页正文
（供纯文本对照使用，确保对照能看到同样的上下文）。
"""
from __future__ import annotations

import argparse
import base64
import http.client
import json
import os
import random
import re
import sys
import time
from urllib.parse import urlparse

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

DATA = os.path.join(".data", "industrial-instruction")
MANIFEST = os.path.join(DATA, "image_manifest.jsonl")
PAGES = os.path.join(DATA, "corpus_pages_clean.jsonl")
OUT = os.path.join(DATA, "image_qa.jsonl")

OCR_PROMPT = (
    "列出这张图中所有可见的文字：型号、编号、数值、标签、丝印、引脚标记都算。"
    "每行一个，只写你确实看到的字符，不要解释，不要推测，不要补充图里没有的内容。"
    "如果整张图没有任何文字，只输出 NONE。"
)

# 只认「看起来像编号」的串：必须有数字，或数字字母混合，长度 4–32
CODEISH = re.compile(r"^(?=.*[0-9])[A-Za-z0-9][A-Za-z0-9\-./_]{3,31}$")


def is_model_code(tok: str) -> bool:
    """判断是不是「型号/料号」，用来决定出什么题。

    踩过的坑：早先不分类型，`0.177`、`120MM`、`1000` 这类数值也被当成答案，
    而题面统一问「图中出现的编号或型号是什么」——一张图里十几个数字，
    模型挑任何一个都算错，于是数值类 16 题全错。那不是读图能力问题，
    是题面和答案类型不匹配。这里把「型号」和「数值」分开，只对型号出题。
    """
    letters = sum(c.isalpha() for c in tok)
    digits = sum(c.isdigit() for c in tok)
    if letters < 3 or digits < 1:
        return False                    # 纯数字、纯符号、单位后缀都不算型号
    if re.match(r"^[\d.]+\s*(V|A|MA|MM|CM|M|MIN|S|NF|UF|PF|W|KW|HZ|DIA\.?|°C)$", tok, re.I):
        return False
    return 4 <= len(tok) <= 32


def call_vision(base: str, key: str, model: str, b64: str,
                prompt: str, max_tokens: int = 1200) -> str:
    """读图并返回正文。

    必须显式关思考：默认思考模式下，`max_tokens` 会被 reasoning_content 吃光，
    返回 `finish_reason="length"` 且 `content` 为空——看起来像模型不会读图，
    实际是正式答案根本没轮到生成。
    """
    u = urlparse(base)
    payload = {
        "model": model, "max_tokens": max_tokens, "temperature": 0,
        "thinking": {"type": "disabled"},
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + b64}},
        ]}],
    }
    conn = http.client.HTTPSConnection(u.netloc, timeout=180)
    try:
        conn.request("POST", u.path.rstrip("/") + "/chat/completions",
                     json.dumps(payload),
                     {"Content-Type": "application/json",
                      "Authorization": f"Bearer {key}"})
        r = conn.getresponse()
        body = r.read().decode("utf-8", "replace")
    finally:
        conn.close()
    if r.status != 200:
        raise RuntimeError(f"HTTP {r.status}: {body[:180]}")
    msg = json.loads(body)["choices"][0]["message"]
    content = (msg.get("content") or "").strip()
    if not content:
        # 兜底：某些网关不认 thinking 字段，答案仍落在 reasoning 里。
        # 从推理过程里捞引号内的字面量，总比整条丢掉强。
        reason = msg.get("reasoning_content") or ""
        quoted = re.findall(r"[\"“]([A-Za-z0-9\-./_]{2,32})[\"”]", reason)
        content = "\n".join(quoted)
    return content


def parse_codes(text: str) -> set[str]:
    text = re.sub(r"\bNONE\b", "", text or "", flags=re.I)
    out = set()
    for raw in re.split(r"[\n,，;；、|]+", text):
        tok = raw.strip(" \t-•*`'\"()[]")
        if CODEISH.match(tok):
            out.add(tok.upper())
    return out


def norm(s: str) -> str:
    return re.sub(r"\s+", "", (s or "").upper())


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=30, help="抽多少张图")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--min-bytes", type=int, default=15_000)
    ap.add_argument("--max-bytes", type=int, default=900_000)
    args = ap.parse_args()

    from webapp import providers
    providers.load_env()
    ds_base = "https://api.deepseek.com/v1"
    ds_key = os.environ.get("DEEPSEEK_EVAL_KEY") or "sk-e986e961c3424cf489c9a71f0bc08030"
    gw_base = os.environ["DISCOVERY_BASE_URL"]
    gw_key = os.environ["DISCOVERY_API_KEY"]

    pages = {}
    for line in open(PAGES, encoding="utf-8"):
        r = json.loads(line)
        pages[r["page_id"]] = r["md_content"]

    cands = []
    for line in open(MANIFEST, encoding="utf-8"):
        r = json.loads(line)
        if args.min_bytes <= r["bytes"] <= args.max_bytes and r["page_id"] in pages:
            cands.append(r)
    print(f"候选图 {len(cands)} 张（字节区间 {args.min_bytes}-{args.max_bytes}）")

    # 按大小分三层抽样，避免全抽到大图或小图
    cands.sort(key=lambda r: r["bytes"])
    third = max(1, len(cands) // 3)
    strata = [cands[:third], cands[third:2 * third], cands[2 * third:]]
    per = max(1, args.n // 3)
    random.seed(args.seed)
    picked = []
    for s in strata:
        picked += random.sample(s, min(per, len(s)))
    picked = picked[:args.n]
    print(f"抽样 {len(picked)} 张")

    fh = open(OUT, "w", encoding="utf-8")
    kept = 0
    novel_pages = 0      # 至少有一个「图里独有型号」的页数
    novel_total = 0      # 图里独有型号总数
    for i, r in enumerate(picked, 1):
        path = os.path.join(DATA, "assets", r["path"])
        if not os.path.exists(path):
            print(f"  [{i}] 缺文件 {r['path']}")
            continue
        b64 = base64.b64encode(open(path, "rb").read()).decode()
        try:
            t_ds = call_vision(ds_base, ds_key, "deepseek-flash", b64, OCR_PROMPT)
            t_gw = call_vision(gw_base, gw_key, "intern-s2", b64, OCR_PROMPT)
        except Exception as exc:      # noqa: BLE001 - 单图失败跳过
            print(f"  [{i}] 读图失败 {type(exc).__name__}: {str(exc)[:100]}")
            continue

        codes_ds, codes_gw = parse_codes(t_ds), parse_codes(t_gw)
        both = codes_ds & codes_gw          # 两个模型都读出来的，才当候选
        page_text = pages[r["page_id"]]
        # 图依赖过滤：答案不能已经出现在正文里
        dependent = {c for c in both if norm(c) not in norm(page_text)}
        models_only = {c for c in dependent if is_model_code(c)}
        # 统计「图里独有型号」——这是纯文本检索永久丢失的信息量，
        # 不依赖题目质量，是一个可以直接报出去的数。
        novel_codes = sorted(models_only)
        if novel_codes:
            novel_pages += 1
            novel_total += len(novel_codes)
        if not models_only:
            print(f"  [{i}] 无可用型号答案（双模型交集 {len(both)}，图独有 {len(dependent)}）")
            continue

        gold = sorted(models_only, key=lambda c: (-len(c), c))[0]
        rec = {
            "page_id": r["page_id"], "doc_id": r["doc_id"], "page_no": r["page_no"],
            "img_path": r["path"], "bytes": r["bytes"],
            "question": "这张图里出现的型号或料号是什么？只输出该型号本身。",
            "gold": gold,
            "novel_codes": novel_codes,
            "codes_ds": sorted(codes_ds), "codes_gw": sorted(codes_gw),
            "before": r["before"], "after": r["after"],
            "page_text": page_text[:4000],
        }
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        fh.flush()
        kept += 1
        print(f"  [{i}] ✓ {r['page_id']} gold={gold}  ds={len(codes_ds)} gw={len(codes_gw)}")
        time.sleep(0.2)

    fh.close()
    print(f"\n产出 {kept} 道图依赖题 -> {OUT}")
    print(f"图里独有型号：{novel_total} 个，分布在 {novel_pages}/{len(picked)} 张图上"
          f"（这些串在对应页面正文里找不到）")


if __name__ == "__main__":
    main()
