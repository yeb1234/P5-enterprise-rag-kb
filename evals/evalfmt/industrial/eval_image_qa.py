"""图片检索验证：文本索引 vs 图片描述索引，以及多模态直读的上限。

要回答的不是"模型能不能读图"（能，已经验证过），而是三个更工程的问题：

1. **现有纯文本索引，能不能检索到"答案只在图上"的图？** 预期很低——页面上
   根本没有那些编号，向量检索无从匹配。这是"图片检索"缺位的直接证据。
2. **给每张图补一段文字描述再建索引，能捞回来多少？** 这是最省事的多模态
   落地方式：不动检索栈，只增一种可检索文本。
3. **捞到之后，多模态直读能不能真的读出答案？** 这是端到端上限。

三条线放在同一批题上比，才知道瓶颈在检索还是在读图。
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys

import numpy as np

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from build_image_qa import call_vision  # noqa: E402 - 同目录工具函数复用

DATA = os.path.join(".data", "industrial-instruction")
QA = os.path.join(DATA, "image_qa.jsonl")
DESC = os.path.join(DATA, "image_desc.jsonl")
OUT = os.path.join(DATA, "image_eval_result.json")

DESC_PROMPT = (
    "用中文描述这张图，为检索服务。必须包含：1) 图类型（折线图/柱状图/电路图/"
    "接线图/框图/表格/照片/示意）；2) 主体对象与型号；3) 图中所有可见的编号、"
    "数值、刻度、标签，逐个列出；4) 坐标轴或引脚的含义。"
    "只描述你看到的内容，不解释用途，不推测。"
)

ANSWER_PROMPT = "只根据这张图回答：{q}"


def norm(s: str) -> str:
    return re.sub(r"[\s\-_./]+", "", (s or "").upper())


def load_jsonl(path):
    return [json.loads(l) for l in open(path, encoding="utf-8")]


def ensure_descriptions(rows, base, key):
    """给每张图生成描述，断点续跑，避免重复付费。"""
    done = {}
    if os.path.exists(DESC):
        for r in load_jsonl(DESC):
            done[r["img_path"]] = r
    todo = [r for r in rows if r["img_path"] not in done]
    if todo:
        print(f"生成图片描述：{len(todo)} 张（已有 {len(done)}）", flush=True)
        fh = open(DESC, "a", encoding="utf-8")
        for i, r in enumerate(todo, 1):
            path = os.path.join(DATA, "assets", r["img_path"])
            b64 = base64.b64encode(open(path, "rb").read()).decode()
            try:
                d = call_vision(base, key, "deepseek-flash", b64, DESC_PROMPT)
            except Exception as exc:      # noqa: BLE001
                print(f"  [{i}] 描述失败 {type(exc).__name__}: {str(exc)[:80]}")
                continue
            rec = {"img_path": r["img_path"], "desc": d}
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            fh.flush()
            done[r["img_path"]] = rec
            if i % 5 == 0:
                print(f"  {i}/{len(todo)}", flush=True)
        fh.close()
    return done


def embed_all(texts, batch=16):
    from webapp import providers
    emb = providers.get_embedding()
    vecs = []
    for i in range(0, len(texts), batch):
        vecs.extend(emb.embed(texts[i:i + batch]))
        print(f"  嵌入 {min(i+batch, len(texts))}/{len(texts)}", flush=True)
    arr = np.asarray(vecs, dtype="float32")
    return arr / (np.linalg.norm(arr, axis=1, keepdims=True) + 1e-9)


def hit_at(ranks, ks=(1, 3, 5)):
    out = {}
    for k in ks:
        out[f"H@{k}"] = round(100 * sum(1 for r in ranks if r < k) / len(ranks), 1)
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    from webapp import providers
    providers.load_env()
    ds_base = "https://api.deepseek.com/v1"
    ds_key = os.environ.get("DEEPSEEK_EVAL_KEY") or "sk-e986e961c3424cf489c9a71f0bc08030"

    rows = load_jsonl(QA)
    if args.limit:
        rows = rows[:args.limit]
    print(f"题量 {len(rows)}")

    descs = ensure_descriptions(rows, ds_base, ds_key)
    rows = [r for r in rows if r["img_path"] in descs]
    print(f"有描述的题 {len(rows)}")
    if not rows:
        sys.exit("没有可用题，先跑 build_image_qa.py")

    qs = [r["question"] for r in rows]
    print("嵌入问题…")
    qvec = embed_all(qs)

    # 索引 A：页面正文（现状——纯文本检索能看到的东西）
    print("嵌入页面正文…")
    pvec = embed_all([r["page_text"] for r in rows])

    # 索引 B：图片描述（新增的一层）
    print("嵌入图片描述…")
    dvec = embed_all([descs[r["img_path"]]["desc"] for r in rows])

    def ranks_against(mat):
        sims = qvec @ mat.T
        ranks = []
        for i in range(len(rows)):
            order = np.argsort(-sims[i])
            ranks.append(int(np.where(order == i)[0][0]))
        return ranks

    r_page, r_desc = ranks_against(pvec), ranks_against(dvec)
    print(f"\n检索（问题 → 定位到正确那张图）：")
    print(f"  页面正文索引 : {hit_at(r_page)}")
    print(f"  图片描述索引 : {hit_at(r_desc)}")

    # 端到端：把检索到的图交给多模态直读
    print("\n端到端：多模态直读作答…")
    correct = 0
    details = []
    for i, r in enumerate(rows, 1):
        path = os.path.join(DATA, "assets", r["img_path"])
        b64 = base64.b64encode(open(path, "rb").read()).decode()
        try:
            ans = call_vision(ds_base, ds_key, "deepseek-flash", b64,
                              ANSWER_PROMPT.format(q=r["question"]),
                              max_tokens=300)
        except Exception as exc:      # noqa: BLE001
            ans = f"<失败 {type(exc).__name__}>"
        ok = norm(r["gold"]) in norm(ans)
        correct += ok
        details.append({"page_id": r["page_id"], "gold": r["gold"],
                        "ans": ans[:120], "ok": bool(ok)})
        if i % 5 == 0:
            print(f"  {i}/{len(rows)}  当前准确率 {correct/i:.0%}", flush=True)

    acc = correct / len(rows)
    print(f"\n多模态直读准确率：{acc:.1%}  ({correct}/{len(rows)})")

    summary = {
        "n": len(rows),
        "retrieval": {"page_text_index": hit_at(r_page),
                      "image_desc_index": hit_at(r_desc)},
        "multimodal_accuracy": round(100 * acc, 1),
        "details": details,
    }
    json.dump(summary, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"结果 -> {OUT}")


if __name__ == "__main__":
    main()
