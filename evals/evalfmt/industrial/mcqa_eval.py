"""端到端 MCQA 评测：检索 top-k → 模型选字母 → Set-Match / F1 / Jaccard。

为什么这一步必须做：
检索 Hit@5 = 75.8% 只说明「证据页捞到了」，不说明「模型选得对」。
两者之间的落差才是真正要盯的东西——如果 Hit@5 高而准确率低，问题在生成与
提示；如果两者都低，问题在检索。不测这一段，前面的检索数字容易被误读成效果。

口径（对齐论文）：
- Set-Match Accuracy：预测集合与 gold 集合完全相等
- F1：集合级（多选时部分正确给部分分）
- Jaccard：|交| / |并|

成本控制：
- temperature=0，max_tokens 很小（只输出字母）
- 低思考档（项目默认 thinking={"type":"disabled"}）
- 结果逐题落盘，可断点续跑，重跑不重复付费
"""
from __future__ import annotations

import argparse
import bisect
import json
import os
import re
import sys
import time

import numpy as np

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

DATA = os.path.join(".data", "industrial-instruction")
WITH_RERANK = True          # 用向量+重排后的顺序；重排缺失时回退向量序
TOP_K = 5

SYSTEM = (
    "你是工业设备技术支持工程师。只依据给出的资料作答，不引入外部知识。"
    "输出必须是选项字母，不要解释。"
)

SYSTEM_NOCTX = (
    "你是工业设备技术支持工程师。凭你已有的知识作答。"
    "输出必须是选项字母，不要解释。"
)

TEMPLATE = """以下是从工业技术文档中检索到的资料：

{context}

问题：{stem}

选项：
{options}

请选出所有正确选项。只输出字母，多选用逗号分隔，例如：A,C"""

# 无检索对照：同样的模型、同样的题，只去掉资料。
# 这组数字才是 RAG 增益的分母——没有它，35% 之类的结果说不清是检索的功劳
# 还是模型自己就记得这些公开数据手册。
TEMPLATE_NOCTX = """问题：{stem}

选项：
{options}

请选出所有正确选项。只输出字母，多选用逗号分隔，例如：A,C"""


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip().lower()


def split_mcq(question: str) -> tuple[str, list[tuple[str, str]]]:
    """拆出题干与选项。

    这条语料的选项分隔符三种混用：`A. xxx`、`A xxx`、`P) xxx`。早先只认
    `A.` 的写法，导致 22% 的题被当成「没有选项」而计零分——那不是模型答错，
    是评测器读不动。

    做法：在 `Options:` 之后按 A、B、C… 的**连续递增**顺序定边界。要求递增，
    是为了不被选项正文里出现的大写字母（如 `S, K, T, and C`、`EKM-B`）带跑偏。
    """
    idx = question.find("Options:")
    if idx < 0:
        return question.strip(), []
    stem = question[:idx].strip()
    tail = question[idx + len("Options:"):].strip()
    if not tail:
        return stem, []

    bounds: list[tuple[int, int]] = []
    pos = 0
    for code in range(ord("A"), ord("Z") + 1):
        ch = chr(code)
        m = None
        if not bounds and tail.startswith(ch):
            m = re.compile(r"^" + ch + r"[.)]?\s").match(tail)
        if m is None:
            m = re.compile(r"(?<=\s)" + ch + r"[.)]?\s").search(tail, pos)
        if not m:
            break
        bounds.append((m.start(), m.end()))
        pos = m.end()

    if len(bounds) < 2:
        return stem, []
    opts = []
    for k, (_s, e) in enumerate(bounds):
        end = bounds[k + 1][0] if k + 1 < len(bounds) else len(tail)
        opts.append((chr(ord("A") + k), tail[e:end].strip()))
    return stem, opts


def parse_answer(text: str) -> set[str]:
    """从模型输出里抠字母。只认独立出现的 A–Z，避免把句子里的 'a' 也算进来。"""
    up = (text or "").upper()
    letters = re.findall(r"(?<![A-Z])([A-Z])(?![A-Z])", up)
    # 保序去重
    seen, out = set(), set()
    for ch in letters:
        if ch not in seen:
            seen.add(ch)
            out.add(ch)
    return out


def set_metrics(pred: set[str], gold: set[str]) -> tuple[float, float, float]:
    if not pred and not gold:
        return 1.0, 1.0, 1.0
    inter = len(pred & gold)
    exact = 1.0 if pred == gold else 0.0
    f1 = 0.0 if not pred or not gold else 2 * inter / (len(pred) + len(gold))
    union = len(pred | gold)
    jac = inter / union if union else 0.0
    return exact, f1, jac


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=0, help="只跑前 n 题（0=全部）")
    ap.add_argument("--top-k", type=int, default=TOP_K)
    ap.add_argument("--llm-base", default="", help="覆盖 LLM 端点（不传则用项目配置）")
    ap.add_argument("--llm-model", default="", help="覆盖模型名")
    ap.add_argument("--llm-key", default="", help="覆盖 API key")
    ap.add_argument("--dry-run", action="store_true", help="只打印构造好的 prompt")
    ap.add_argument("--no-context", action="store_true",
                    help="不给检索资料（RAG 增益的对照基线）")
    ap.add_argument("--out", default="", help="结果文件名，默认 mcqa_results.jsonl")
    args = ap.parse_args()

    chunks = [json.loads(l) for l in open(os.path.join(DATA, "chunks.jsonl"), encoding="utf-8")]
    qa = [json.loads(l) for l in open(os.path.join(DATA, "qa_test_pana_v1.jsonl"), encoding="utf-8")]
    prog = json.load(open(os.path.join(DATA, "embed_progress.json")))
    n, dim = int(prog["done"]), int(prog["dim"])
    vecs = np.asarray(np.memmap(os.path.join(DATA, "chunk_vectors.npy"), dtype="float32",
                                mode="r", shape=(n, dim)))
    texts = [c["text"] for c in chunks]
    owner = [c["page_id"] for c in chunks]

    qv = np.load(os.path.join(DATA, "query_vectors.npy"))
    Q = qv / (np.linalg.norm(qv, axis=1, keepdims=True) + 1e-9)
    V = vecs / (np.linalg.norm(vecs, axis=1, keepdims=True) + 1e-9)

    # 有重排结果就用重排后的顺序，没有就退回向量序
    rr_orders: dict[int, list[str]] = {}
    rr_path = os.path.join(DATA, "rerank_orders.jsonl")
    if WITH_RERANK and os.path.exists(rr_path):
        for line in open(rr_path, encoding="utf-8"):
            r = json.loads(line)
            rr_orders[r["i"]] = r["order"]

    out_path = os.path.join(DATA, args.out or "mcqa_results.jsonl")
    done: dict[int, dict] = {}
    if os.path.exists(out_path):
        for line in open(out_path, encoding="utf-8"):
            r = json.loads(line)
            done[r["i"]] = r
    print(f"qa={len(qa)} 已评测={len(done)} 重排覆盖={len(rr_orders)}", flush=True)

    # 评测集清洗：这批语料存在真脏样本，混进去会把模型真实水平算低。
    # 逐条记剔除原因，报告里给出剔除率——剔除比硬凑分母诚实。
    valid: list[int] = []
    dropped = {"no_options": 0, "bad_gold": 0, "opt_mismatch": 0}
    for i, r in enumerate(qa):
        _stem, opts = split_mcq(r["question"])
        gold = set(r["answer"])
        if not opts:
            dropped["no_options"] += 1
            continue
        if not gold or not gold <= set("ABCDEFGH"):
            dropped["bad_gold"] += 1        # gold 混进了正文里的大写字母
            continue
        if not (2 <= len(opts) <= 8) or not gold <= {k for k, _ in opts}:
            dropped["opt_mismatch"] += 1    # gold 指向的字母在该题选项里不存在
            continue
        valid.append(i)

    print(f"qa={len(qa)} 有效={len(valid)} 剔除={dropped} "
          f"已评测={len(done)} 重排覆盖={len(rr_orders)}", flush=True)

    pool = valid[: args.n] if args.n else valid
    todo = [i for i in pool if i not in done]
    if args.dry_run:
        stem, opts = split_mcq(qa[0]["question"])
        print("STEM:", stem[:200])
        print("OPTS:", opts)
        print("GOLD:", qa[0]["answer"], "| parsed:", parse_answer("答案：B"))
        return

    from webapp import providers
    providers.load_env()
    if args.llm_base:
        llm = providers.OpenAILikeLLMProvider(args.llm_base, args.llm_key,
                                              args.llm_model, thinking_disabled=True)
        label = f"{args.llm_model}@{args.llm_base.split('//')[-1].split('/')[0]}"
    else:
        llm = providers.get_llm()
        label = providers.get_model_label()
    print("llm:", label, flush=True)

    fh = open(out_path, "a", encoding="utf-8")
    t0 = time.perf_counter()
    ok = err = 0
    for cnt, i in enumerate(todo, 1):
        r = qa[i]
        stem, opts = split_mcq(r["question"])

        idxs: list[int] = []
        option_lines = "\n".join(f"{k}. {v}" for k, v in opts)
        if args.no_context:
            prompt = TEMPLATE_NOCTX.format(stem=stem, options=option_lines)
            sys_prompt = SYSTEM_NOCTX
        else:
            if i in rr_orders:
                top_pages = rr_orders[i][:args.top_k]
                # 页 -> 该页第一个 chunk 的文本
                first_by_page = {}
                for j, p in enumerate(owner):
                    first_by_page.setdefault(p, j)
                idxs = [first_by_page[p] for p in top_pages if p in first_by_page]
            else:
                sims = V @ Q[i]
                top = np.argpartition(-sims, args.top_k * 3)[: args.top_k * 3]
                seen_page = set()
                for j in top[np.argsort(-sims[top])]:
                    p = owner[int(j)]
                    if p not in seen_page:
                        seen_page.add(p)
                        idxs.append(int(j))
                    if len(idxs) >= args.top_k:
                        break
            context = "\n\n".join(f"[{k+1}] {texts[j][:1200]}" for k, j in enumerate(idxs))
            prompt = TEMPLATE.format(context=context, stem=stem, options=option_lines)
            sys_prompt = SYSTEM

        pred_raw, pred = "", set()
        for attempt in range(6):
            try:
                pred_raw = llm.complete(prompt, system=sys_prompt, max_tokens=16,
                                        temperature=0.0)
                pred = parse_answer(pred_raw)
                ok += 1
                break
            except Exception as exc:      # noqa: BLE001 - 单题失败不该中断整批
                msg = str(exc)
                # 429/5xx/网络抖动才值得退避重试；401/404 重试也没用
                retryable = any(t in msg for t in ("429", "500", "502", "503", "504",
                                                   "timed out", "Connection"))
                if retryable and attempt < 5:
                    time.sleep(min(2 ** attempt * 2, 30))
                    continue
                err += 1
                print(f"  [{i}] LLM 失败(第{attempt+1}次): {type(exc).__name__}: {msg[:120]}",
                      flush=True)
                break

        if not pred_raw and not pred:
            # 失败题不落盘：留空会让它永久卡在 done 里，续跑时被当成「已评测=答错」，
            # 白白拉低准确率。跳过即可，下一轮自动重试。
            print(f"  [{i}] skip（未落盘，下次续跑重试）", flush=True)
            continue

        gold = set(r["answer"])
        exact, f1, jac = set_metrics(pred, gold)
        rec = {"i": i, "pred": sorted(pred), "gold": sorted(gold), "raw": pred_raw[:40],
               "exact": exact, "f1": f1, "jaccard": jac, "src": label,
               "pages": [owner[j] for j in idxs], "n_opts": len(opts)}
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        fh.flush()
        done[i] = rec

        if cnt % 10 == 0:
            el = time.perf_counter() - t0
            acc = sum(d["exact"] for d in done.values()) / len(done)
            print(f"  {cnt}/{len(todo)}  {el:.0f}s  running exact={acc:.1%}  ok={ok} err={err}",
                  flush=True)

    fh.close()
    if not done:
        return
    n_done = len(done)
    exact = sum(d["exact"] for d in done.values()) / n_done
    f1 = sum(d["f1"] for d in done.values()) / n_done
    jac = sum(d["jaccard"] for d in done.values()) / n_done
    parsed_ok = sum(1 for d in done.values() if d["pred"]) / n_done
    print(f"\n=== 端到端 MCQA（n={n_done}, top_k={args.top_k}）===")
    print(f"  Set-Match Acc : {100*exact:.1f}%")
    print(f"  F1            : {100*f1:.1f}%")
    print(f"  Jaccard       : {100*jac:.1f}%")
    print(f"  可解析率      : {100*parsed_ok:.1f}%")
    print(f"  耗时          : {(time.perf_counter()-t0)/60:.1f} min")

    summary = {"n": n_done, "top_k": args.top_k, "llm": label,
               "no_context": bool(args.no_context),
               "set_match_acc": round(100 * exact, 2), "f1": round(100 * f1, 2),
               "jaccard": round(100 * jac, 2),
               "parse_rate": round(100 * parsed_ok, 2)}
    tag = "mcqa_summary" + ("_norag" if args.no_context else "") + ".json"
    json.dump(summary, open(os.path.join(DATA, tag), "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)
    print(f"saved {tag}")


if __name__ == "__main__":
    main()
