"""多轮上下文：把「对，就是那个鼠标」这种依赖上文的追问，还原成可检索的独立问句。

为什么单独一个模块，而不是塞进 rag.py：
- 它只做「问句改写」，不碰检索、不碰生成，可以单独跑单测、单独关掉；
- 改写是有代价的（一次额外 LLM 调用、几秒延迟），所以「什么时候该改写」的判断
  必须独立成可测的纯函数，而不是散落在路由里的一串 if。

业界对应的是 Conversational RAG 的 condense question / query rewriting：
LangChain 的 `condense_question_llm`、LlamaIndex 的 `CondenseQuestionChatEngine`
做的是同一件事——先让历史参与一下，再拿去检索。

边界要说清楚：**改写只影响检索**。给用户的答案仍然基于「本轮问题 + 改写后检索到的片段」，
历史只作为「理解指代」的线索进 prompt，并明确标注「不是知识依据」——
防止模型把上文自己说过的话当资料引用。
"""
from __future__ import annotations

import os
import re

from webapp import prompts

# 改写开关。默认开：指代失败是这一层最刺眼的体验问题（见 badcase「对，就是那个鼠标」）。
ENABLED = (os.getenv("WEBAPP_QUERY_REWRITE") or "1").strip().lower() not in (
    "0", "false", "off", "no")

# 改写调用的硬超时。它只在「检索命中不足」时才被触发，不在快路径上，
# 所以可以给得宽一点——15s 换一次多捞几段的机会，比每句追问都等 8s 强。
TIMEOUT = float(os.getenv("WEBAPP_QUERY_REWRITE_TIMEOUT") or 15)

# 原问题检索命中少于这个数才考虑改写。
# 2 是实测出来的：命中 0~1 条基本就是没答到点上，2 条以上通常够模型组织答案。
REWRITE_TRIGGER = int(os.getenv("WEBAPP_QUERY_REWRITE_TRIGGER") or 2)

# 只带最近几条，且助手回复截断：改写要的是「上文提到了什么」，
# 不是把整段答案重新读一遍（长答案里全是无关细节，会把改写带偏）。
HISTORY_TURNS = int(os.getenv("WEBAPP_QUERY_REWRITE_TURNS") or 4)
HISTORY_CHARS = 220

# 明确的指代/承接信号
_PRONOUN = re.compile(
    r"(它|他们|她们|它们|这个|这些|那个|那些|该|此|上面|上述|刚才|前面|前者|后者|"
    r"同一个|同样的|还有呢|继续|再来|再说|换成|改成)"
)
# 以应答/连接词开头：这类句子几乎一定是接着上文说的
_LEAD = re.compile(r"^(对|是|嗯|哦|好|行|然后|那|所以|但是|不过|再|还|继续|接着|就是)")

SYSTEM = (
    "你是企业知识库的检索问句改写器。只输出改写结果，不要解释。"
)

PROMPT = """把用户「最后一句话」改写成一句**不依赖对话历史也能独立检索**的问句。

规则：
1. 把「它 / 这个 / 那个 / 上面 / 刚才 / 该型号」这类指代，替换成历史里出现过的具体实体（型号、部件、文档名）。
2. 补全省略的限定条件：历史里说过的型号、场景、参数名，该带上的带上。
3. 不要回答问题，不要补充历史里没有的信息，不要加解释、引号或前缀。
4. 如果最后一句话本身已经完整，原样输出它。
5. 历史里如果**只有一个**型号/产品/文档名，而用户的指代明显指向它，
   即使字面不同（比如历史写「PRO WIRELESS」、用户说「那个鼠标」）也用它替换。
6. 历史里有多个候选、无法唯一确定，或者完全没有候选，**只输出 NONE**。

对话历史：
{history}

最后一句话：{question}

改写结果："""


def needs_context(question: str, history: list[dict] | None) -> bool:
    """这句追问是否依赖上文。

    宁可按「需要改写」处理：改写失败还能退回原问题，漏判则直接答非所问。
    但仍要避免把「PRO WIRELESS 鼠标怎么配对」这种自带主语的完整问句也送去改写——
    那只是白花一次模型调用，还可能被改坏。
    """
    if not history:
        return False
    q = (question or "").strip()
    if not q:
        return False
    if len(q) >= 30:
        # 长句基本自足；除非它开头就在接话
        return bool(_LEAD.match(q))
    if _PRONOUN.search(q):
        return True
    if _LEAD.match(q):
        return True
    # 只对极短句兜底（「继续」「再说」「然后」这种）。不要把门槛放到 8~10 字：
    # 「如何给设备配网」只有 7 个字却完全自足，送去改写只是白烧一次调用，还可能被改坏。
    return len(q) <= 4


def format_history(history: list[dict], turns: int = HISTORY_TURNS,
                   max_chars: int = HISTORY_CHARS) -> str:
    """把最近几轮拼成人能读的对话记录。助手回复截断，避免长答案压掉关键实体。"""
    if not history:
        return ""
    rows = []
    for h in history[-turns * 2:]:
        role = "用户" if h.get("role") == "user" else "助手"
        text = (h.get("content") or "").strip().replace("\n", " ")
        if len(text) > max_chars:
            text = text[:max_chars] + "…"
        if text:
            rows.append(f"{role}：{text}")
    return "\n".join(rows)


def _clean(raw: str) -> str:
    """模型输出清洗：取第一行、去引号前缀、过滤明显不可用的结果。"""
    s = (raw or "").strip()
    if not s:
        return ""
    s = s.split("\n")[0].strip()
    s = re.sub(r"^(改写结果|改写后|结果)[:：]\s*", "", s)
    s = s.strip("“”\"'`「」 ")
    if not s or s.upper() in ("NONE", "NONE.", "无", "无法改写"):
        return ""
    # 模型偶尔会自问自答，把答案一起吐出来；超过两句话基本不可信，放弃
    if len(s) > 120 or s.count("。") > 1:
        return ""
    return s


def condense(question: str, history: list[dict]) -> tuple[str, str, str]:
    """改写追问。返回 (改写后的问题, mode, note)。

    mode：
      `skip`    —— 不需要改写（问题自足 / 没有历史 / 开关关闭）
      `llm`     —— 模型改写成功
      `unresolved` —— 模型判断历史里也没有指代对象，原句就是「那个鼠标」
      `failed`  —— 调用失败或超时，退回原问题
    note 给人看，会透到前端「按上下文理解为」那一行。
    """
    q = (question or "").strip()
    if not ENABLED:
        return q, "skip", "改写已关闭（WEBAPP_QUERY_REWRITE=0）"
    if not history:
        return q, "skip", "首轮提问，无需改写"
    if not needs_context(q, history):
        return q, "skip", "问句自足，未改写"

    hist = format_history(history)
    if not hist:
        return q, "skip", "历史为空，无需改写"

    try:
        from webapp import providers
        llm = providers.get_llm()
        label = getattr(llm, "model_label", "")
        base = getattr(llm, "base_url", "")
        if label == "offline-stub" or not base:
            return q, "failed", "LLM 不可用，按原问题检索"
        payload = {
            "model": label,
            "messages": [
                {"role": "system", "content": prompts.text("qa.rewrite.system")},
                {"role": "user", "content": prompts.render("qa.rewrite.user", history=hist, question=q)},
            ],
            "stream": False, "temperature": 0, "max_tokens": 120,
            **providers.thinking_fields(disabled=True),
        }
        status, resp = providers._post_json(
            base.rstrip("/") + "/chat/completions", payload,
            getattr(llm, "api_key", ""), timeout=TIMEOUT)
        if status != 200 or not isinstance(resp, dict):
            raise RuntimeError(f"HTTP {status}")
        msg = (resp.get("choices") or [{}])[0].get("message") or {}
        out = _clean(msg.get("content") or "")
        if not out:
            return q, "unresolved", "历史里也找不到指代对象，按原问题检索"
        if out == q:
            return q, "skip", "改写结果与原句一致"
        return out, "llm", f"按上下文理解为「{out}」"
    except Exception as exc:
        return q, "failed", f"改写失败（{type(exc).__name__}），按原问题检索"
