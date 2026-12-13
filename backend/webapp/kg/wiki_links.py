"""Wiki 层：文档之间的**显式引用**网络。

## 与 `wiki_pages` 的区别（重要，别混）

仓库里原本就有一张 `wiki_pages`，那是 LLM 把多篇文档**合成**出来的知识页（带 claims/evidence）。
这里说的 Wiki 是另一种东西：**A 文档正文里写了《B 文档》**，于是 A→B 有一条引用边。
一个是从内容里生成新知识，一个是从原文里读出既有的指向关系。两者表不同、更新机制不同，
页面文案上也必须分开讲，否则评审时一定被追问「你这到底是不是 RAG 的 wiki」。

## 为什么规则而不是模型

引用是**格式信号**：《》、标准号、附件号、文号。正则能抓到的，交给正则；
抓不到的（"按上次会议说的那个文件办"）才是模型该干的活，但那类引用没有稳定边界，
强行抽取只会造出无法解释的边。所以这里只做可解释的部分，宁缺毋滥。
"""
from __future__ import annotations

import re
import unicodedata
from pathlib import Path

TITLE_RE = re.compile(r"《([^》\n]{2,60})》")
STD_RE = re.compile(r"(?<![A-Za-z0-9])((?:GB/T|GB|JGJ|JG/T|CJJ|DB)\s?\d{2,5}(?:[-—]\d{4})?)(?!\d)")
ATTACH_RE = re.compile(r"(?:附件|附表|附录)\s*([0-9]{1,2}|[一二三四五六七八九十]{1,2})")
NUMBER_RE = re.compile(r"(?<![A-Za-z0-9])([A-Z]{2,6}-\d{4}-\d{2,4}(?:-[A-Za-z0-9]{2,6})?)(?![A-Za-z0-9])")

# 关系类型由「引用词前面的动词」决定。窗口取 14 字：再长会把上一句的动词吃进来，
# 「依据《A》……替代《B》」这种并列句就会串味。
_VERB_WINDOW = 14
_KIND_RULES = (
    ("supersedes", ("替代", "废止", "作废", "取代")),
    ("responds", ("回复", "答复", "针对", "回应", "复函")),
    # 「执行/落实/据此」才是真按它干；「依据/根据/按照」只是说明出处，归引用。
    # 这条分界线踩过：全算成 implements 时，一份方案引用另一份方案也会显示成「执行」，
    # 看起来像方案之间互相指挥，实际只是引用。
    ("implements", ("执行", "落实", "据此", "遵照执行", "按此")),
    ("attaches", ("附件", "附表", "附录", "附后")),
)

# 找动词时遇到标点就停。跨过分号会把上一句的「附件」算到下一句的引用头上——
# 实测「详见附件3；履约担保见《保函》」被判成两条 attaches，本体校验因此报越界，
# 追下去是取词窗口不认句读，不是数据错。顿号也停：「《A》、《B》」的 B 不该继承 A 的动词。
_VERB_BREAK = re.compile(r"[，。；;、\n：:！？]")

_BASE_CONF = {"title": 0.95, "standard": 0.9, "number": 0.85, "attachment": 0.7}


def _norm(s: str) -> str:
    """归一化：全角转半角、去空格、去书名号、小写。"""
    s = unicodedata.normalize("NFKC", s or "")
    return s.replace(" ", "").replace("\u3000", "").replace("《", "").replace("》", "").lower()


def base_title(filename: str) -> str:
    """文件名去扩展名、去 `[R4] ` 这类前缀，得到可被引用的标题。"""
    name = Path(filename or "").stem
    name = re.sub(r"^\s*\[[^\]]{1,12}\]\s*", "", name)
    return name.strip()


def build_index(docs: list[dict]) -> dict:
    """建引用目标索引。

    `docs` = [{id, filename, title}]。索引三份：
    - exact：归一化标题 → doc_id，用于精确命中；
    - entries：按标题长度降序，用于「引用写的是标题片段」的包含匹配；
    - std：标准号 → doc_id，标准文档的标题里通常带号，引用时只写号不写全名。
    """
    exact: dict[str, str] = {}
    entries: list[tuple[str, str]] = []
    std: dict[str, str] = {}
    for d in docs:
        raw = base_title(d.get("filename") or "") or (d.get("title") or "")
        n = _norm(raw)
        if not n:
            continue
        exact.setdefault(n, d["id"])
        entries.append((n, d["id"]))
        for m in STD_RE.finditer(raw):
            std.setdefault(_norm(m.group(1)).replace("-", "").replace("—", ""), d["id"])
    entries.sort(key=lambda x: -len(x[0]))
    return {"exact": exact, "entries": entries, "std": std}


def _kind_for(text: str, start: int, default: str) -> str:
    seg = text[max(0, start - _VERB_WINDOW):start]
    seg = _VERB_BREAK.split(seg)[-1]
    for kind, verbs in _KIND_RULES:
        if any(v in seg for v in verbs):
            return kind
    return default


def _resolve_title(target: str, index: dict) -> tuple[str | None, float]:
    n = _norm(target)
    if not n:
        return None, 0.0
    hit = index["exact"].get(n)
    if hit:
        return hit, 0.95
    # 包含匹配：引用常写成「施工组织设计（主体结构）」的简称，或反过来带后缀。
    # 少于 4 字的片段不做包含，否则「合同」会把所有合同类文档都连上。
    if len(n) >= 4:
        for base, did in index["entries"]:
            if len(base) >= 4 and (n in base or base in n):
                return did, 0.78
    return None, 0.0


def _resolve_std(target: str, index: dict) -> tuple[str | None, float]:
    key = _norm(target).replace("-", "").replace("—", "")
    hit = index["std"].get(key)
    if hit:
        return hit, 0.9
    # 引用里常省略年号：GB 50204-2015 对 GB 50204
    for k, did in index["std"].items():
        if key[:6] and k.startswith(key[:6]):
            return did, 0.72
    return None, 0.0


def _resolve_number(target: str, index: dict) -> tuple[str | None, float]:
    key = _norm(target)
    for base, did in index["entries"]:
        if key and key in base:
            return did, 0.85
    return None, 0.0


def _resolve_attachment(target: str, index: dict) -> tuple[str | None, float]:
    key = _norm(("附件" + target))
    for base, did in index["entries"]:
        if key in base:
            return did, 0.75
    return None, 0.0


def _self_ids(text: str) -> set[str]:
    """文档**自己的**编号/文号。

    每篇文档头部都写着「合同编号：HD-2024-018」这类自我标识。如果不排除，
    它会被当成「引用了一份不存在的文件」，让悬空引用统计凭空变多——
    实测 25 篇语料里有 12 条这样的假悬空，占了大半。判据是「出现在前 240 字」：
    自我标识几乎总在抬头，正文中段的编号才是引用。
    """
    head = (text or "")[:240]
    return {_norm(m.group(1)) for m in NUMBER_RE.finditer(head)}


def extract(text: str, index: dict, *, self_id: str | None = None) -> list[dict]:
    """从一篇文档正文里抽引用。返回按 (kind, target) 去重后的列表。

    自引用一律丢掉：合同正文写「本合同」不是《》引用，但模板里偶尔会出现
    《XX合同》指自己，连成自环对页面没有信息量。
    """
    text = text or ""
    own = _self_ids(text)
    out: dict[tuple[str, str], dict] = {}

    def add(kind: str, target: str, start: int, end: int, dst: str | None, conf: float):
        key = (kind, _norm(target))
        if key in out:
            return
        if dst and self_id and dst == self_id:
            return
        anchor = text[max(0, start - 30): min(len(text), end + 30)].replace("\n", " ")
        out[key] = {
            "target_text": target.strip(),
            "kind": kind,
            "anchor": anchor.strip(),
            "confidence": conf,
            "resolved": bool(dst),
            "dst_doc_id": dst,
        }

    for m in TITLE_RE.finditer(text):
        tgt = m.group(1).strip()
        if len(tgt) < 3:
            continue
        dst, conf = _resolve_title(tgt, index)
        add(_kind_for(text, m.start(), "cites"), tgt, m.start(), m.end(), dst, conf or 0.4)

    for m in STD_RE.finditer(text):
        tgt = m.group(1).strip()
        dst, conf = _resolve_std(tgt, index)
        add("cites", tgt, m.start(), m.end(), dst, conf or 0.45)

    for m in ATTACH_RE.finditer(text):
        tgt = "附件" + m.group(1)
        dst, conf = _resolve_attachment(m.group(1), index)
        add("attaches", tgt, m.start(), m.end(), dst, conf or 0.35)

    for m in NUMBER_RE.finditer(text):
        tgt = m.group(1)
        if _norm(tgt) in own:
            continue
        dst, conf = _resolve_number(tgt, index)
        add("cites", tgt, m.start(), m.end(), dst, conf or 0.4)

    return list(out.values())
