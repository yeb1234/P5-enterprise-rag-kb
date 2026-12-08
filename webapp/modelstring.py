"""制造业型号字符串处理。

三条规则全部来自 `report/evaluation/model-recall-convergence.md` 的实测：

1. 跨行拼接 —— 型号在厂家手册里常被折成两行，不拼就一个都搜不到
2. 占位符归一化 —— `N5□06-131` 的方框是正式写法，但 OCR 会吞掉它，
   匹配时两边都归一化，才不会因为一颗方框判成两回事
3. 型号识别 —— 判断用户这一句到底是在搜型号还是在问问题

这里的函数都是纯函数，不做 IO，方便单测。
"""
from __future__ import annotations

import re
import unicodedata

# 型号 token：字母打头，允许连字符/下划线/星号/方框分段。
# 收尾不能用 \b：占位符 □ 是非单词字符，`AN-A3A75-S-□□` 会在最后一个框前被截断成
# `AN-A3A75-S`，白丢两个占位。改用"前一位不是字母数字"的负向断言。
_MODEL_RE = re.compile(r"(?<![A-Za-z0-9])[A-Z][A-Z0-9]*(?:[-_*\u25a1][A-Z0-9*\u25a1]+)+")

# 折行判定
_TAIL_DASH = re.compile(r"[A-Z0-9]-$")
_TAIL_ALNUM = re.compile(r"[A-Z0-9]$")
_HEAD_ALNUM = re.compile(r"^[A-Z0-9]")
_HEAD_DASH = re.compile(r"^-[A-Z0-9]")
_MODEL_SHAPE = re.compile(r"^[A-Z][A-Z0-9\-*□_]{7,}$")
_MODEL_TAIL = re.compile(r"^[A-Z0-9][A-Z0-9\-*□_]{2,12}$")
_MODEL_DONE = re.compile(r"\*[0-9]+$")
_NEW_MODEL_HEAD = re.compile(r"^[A-Z]{2,5}[0-9]|^[A-Z]{2,3}-[A-Z]")

# 型号整体形态（用户 query 用）：5~64 字符，只含型号常见字符
_MODEL_LIKE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9\-_*□/.+#]{4,63}$")

# 归一化时抹掉的字符：空白与占位方框
_NOISE = re.compile(r"[\s\u25a1\u3000]")
_CN = re.compile(r"[\u4e00-\u9fff]")

PLACEHOLDER = "\u25a1"
MIN_LEN = 8

JOIN_MODES = ("off", "conservative", "aggressive")


def join_broken(text: str, mode: str = "aggressive") -> str:
    """把被折成两行的型号接回去。

    三种断法：
        V9E-M13A-  / R8515-*1     断在连字符之后
        V9E-M13D   / -R8515-*1    断在连字符之前
        V9E-L13A-1 / R530-*2      断在型号中段（最阴的一种）

    第三种要格外小心：两个相邻的完整型号 `...-*1` 和 `...-*2`
    也会满足"上一行长、下一行短"，粘起来就是灾难。所以加了三个否定条件，
    见 aggressive 分支。
    """
    if mode not in JOIN_MODES:
        raise ValueError(f"mode 必须是 {JOIN_MODES} 之一，收到 {mode!r}")
    if mode == "off":
        return text

    out: list[str] = []
    for ln in text.split("\n"):
        cur = ln.strip()
        if out:
            prev = out[-1].rstrip()
            if _TAIL_DASH.search(prev) and _HEAD_ALNUM.match(cur):
                out[-1] = prev + cur
                continue
            if _TAIL_ALNUM.search(prev) and _HEAD_DASH.match(cur):
                out[-1] = prev + cur
                continue
            if mode == "aggressive":
                if (_MODEL_SHAPE.match(prev)
                        and _MODEL_TAIL.match(cur)
                        and not _MODEL_DONE.search(prev)
                        and not _NEW_MODEL_HEAD.match(cur)
                        and not _CN.search(cur)):
                    out[-1] = prev + cur
                    continue
        out.append(ln)
    return "\n".join(out)


def extract_models(text: str, min_len: int = MIN_LEN) -> list[str]:
    """按出现顺序去重抽型号。"""
    seen: list[str] = []
    for m in _MODEL_RE.findall(text):
        if len(m) >= min_len and m not in seen:
            seen.append(m)
    return seen


def normalize_model(s: str) -> str:
    """比对用归一化：全角转半角，抹掉空白和占位方框。

    `N5□06-131` 与 `N506-131` 归一化后相等 —— 这是有意为之，
    OCR 吞掉方框不该导致搜不到。
    """
    return _NOISE.sub("", unicodedata.normalize("NFKC", s))


def models_in(text: str, mode: str = "aggressive") -> list[str]:
    """先拼后抽，返回这份文本里能稳定还原的型号。"""
    return extract_models(join_broken(text, mode))


def find_model(query: str, text: str, mode: str = "aggressive") -> bool:
    """型号是否出现在文本里（两侧都归一化）。"""
    q = normalize_model(query).upper()
    if not q:
        return False
    body = normalize_model(join_broken(text, mode)).upper()
    return q in body


def looks_like_model(q: str) -> bool:
    """这一句是不是一个型号，而不是自然语言问题。

    「如何给设备配网」不算（含中文），「V9E-M13A-R8515-*1」算，
    「SD900」也算 —— 纯字母数字的系列名同样是用户会去搜的东西。
    纯数字（数量、金额）和纯字母（英文单词）都不算。
    """
    s = q.strip()
    if not s or _CN.search(s):
        return False
    if not _MODEL_LIKE.match(s):
        return False
    has_alpha = bool(re.search(r"[A-Za-z]", s))
    has_digit = bool(re.search(r"[0-9]", s))
    return has_alpha and has_digit
