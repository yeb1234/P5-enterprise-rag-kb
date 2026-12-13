"""本体层：把「这篇文件是什么、有哪些关键字段」变成可解释的规则结果。

## 为什么不用模型做主路径

本体归属要能回答「为什么这篇被判成合同」——规则命中哪几个关键词、哪个文件名模式，
这些都可以直接写进 `type_reason` 给页面展示。模型只适合做**兜底**：规则全不命中时
再问一次，且必须记下「这是模型判的」，不能与规则结果混为一谈。

## 定义放在包里而不是仓库根目录

`ontology.json` 随 `backend/webapp/` 一起进镜像（见 Dockerfile 的 COPY 行）。
放仓库根目录的 `config/` 不会进镜像，容器里读不到——这是踩过的路径坑。
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

_DEF_PATH = Path(__file__).with_name("ontology.json")


@lru_cache(maxsize=1)
def definition() -> dict:
    """读一次本体定义并缓存。文件坏了就抛，不静默退回空本体。"""
    return json.loads(_DEF_PATH.read_text(encoding="utf-8"))


def types() -> list[dict]:
    return definition()["types"]


def type_map() -> dict[str, dict]:
    return {t["id"]: t for t in definition()["types"]}


def constraints() -> dict[tuple[str, str], set[str]]:
    """把约束矩阵展开成 {(源类型, 关系): {允许的目标类型}}。

    `dst` 允许写单个字符串或数组，读的时候统一成集合——写定义时图省事，
    读的时候不想要两种形状。
    """
    out: dict[tuple[str, str], set[str]] = {}
    for c in definition()["constraints"]:
        dst = c["dst"]
        out[(c["src"], c["rel"])] = {dst} if isinstance(dst, str) else set(dst)
    return out


def _norm(text: str) -> str:
    return (text or "").lower().replace(" ", "").replace("\u3000", "")


def classify(filename: str, title: str, text: str) -> tuple[str, float, str]:
    """规则分类。返回 (type_id, confidence, reason)。

    打分口径（刻意简单，方便解释）：
    - 文件名/标题命中关键词 = 3 分，正文命中 = 1 分（每个关键词只算一次正文）；
    - 文件名里出现 `file_patterns` 的通配匹配再 +4，因为命名往往比正文更可靠；
    - 取得分最高的类型，confidence = raw / (raw + 3)，0 分归 other。
    """
    name = _norm(filename) + "|" + _norm(title)
    body = _norm(text)
    best = ("other", 0.0, "")
    for t in types():
        if t["id"] == "other":
            continue
        raw = 0.0
        hits: list[str] = []
        for kw in t.get("keywords", []):
            k = _norm(kw)
            if not k:
                continue
            if k in name:
                raw += 3
                hits.append(kw)
            elif k in body:
                raw += 1
                hits.append(kw + "(正文)")
        for pat in t.get("file_patterns", []):
            rx = "^" + re.escape(pat).replace(r"\*", ".*") + "$"
            if re.match(rx, filename or "", re.IGNORECASE):
                raw += 4
                hits.append("文件名模式 " + pat)
        if raw > best[1]:
            best = (t["id"], raw, "、".join(hits[:5]))
    if best[1] <= 0:
        return ("other", 0.0, "未命中任何类型关键词")
    conf = round(best[1] / (best[1] + 3), 2)
    return (best[0], conf, best[2])


def extract_attrs(type_id: str, text: str) -> dict:
    """按类型定义抽关键字段。只取第一个捕获组，抽不到就不写这个键。"""
    t = type_map().get(type_id)
    if not t:
        return {}
    out: dict[str, str] = {}
    for attr in t.get("attributes", []):
        m = re.search(attr["pattern"], text or "", re.MULTILINE)
        if m and m.group(1):
            val = m.group(1).strip()
            if val:
                out[attr["id"]] = val[:120]
    return out


def guess_folder(filename: str, title: str) -> str:
    """按 `folder_rules` 猜目录。真正的目录以文档 scope 里写的为准，这里只是兜底。"""
    name = _norm(filename) + "|" + _norm(title)
    best, best_hits = "", 0
    for rule in definition().get("folder_rules", []):
        hits = sum(1 for kw in rule.get("keywords", []) if _norm(kw) in name)
        if hits > best_hits:
            best, best_hits = rule["folder"], hits
    return best or "未分类"


def constraint_state(src_type: str, rel: str, dst_type: str) -> str:
    """三态校验：ok / violation / unknown。

    为什么不是布尔：源或目标是 `other`（没判出类型）时，这条边**无从判断**，
    把它算成违规会让所有未识别的文件都变成红色，红线就失去意义了。
    页面按三种状态渲染：绿=符合、黄=未定义（本体没覆盖这种组合）、红=越界。
    """
    if src_type == "other" or dst_type == "other":
        return "unknown"
    allowed = constraints().get((src_type, rel))
    if allowed is None:
        return "unknown"
    return "ok" if dst_type in allowed else "violation"


def constraint_ok(src_type: str, rel: str, dst_type: str) -> bool:
    """只要不是越界就算通过。保留这个入口，调用方多数只关心「红不红」。"""
    return constraint_state(src_type, rel, dst_type) != "violation"
