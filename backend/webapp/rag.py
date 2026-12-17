"""RAG 演示核心：文本提取、分块、检索、占位流式生成。

刻意做成“离线占位”实现（不调任何外部 LLM / 向量库），对应项目离线演示基调：
- 检索用关键词重叠打分，演示“检索为空 → 降级”的边界；
- 生成用确定性占位流式输出，便于断线恢复（resume_from 可重放）；
- 生产里这里换成 Milvus 向量检索 + DeepSeek 流式接口，契约不变（见 next-version 方案）。
"""
from __future__ import annotations

import inspect
import json
import logging
import math
import os
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from webapp import db, pricing, providers, settings, tracer, vectorstore

UPLOAD_DIR = db.DATA_DIR / "uploads"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
log = logging.getLogger("webapp.rag")

# 演示用模拟耗时：默认 0（生产链路不再人为 sleep）。
# 需要演示排队体感时可显式设置 WEBAPP_ANALYZE_SIM_SECONDS 或测试里 monkeypatch 该变量。
ANALYZE_SIM_SECONDS = float(os.environ.get("WEBAPP_ANALYZE_SIM_SECONDS") or 0)

CHUNK_SIZE = 800
CHUNK_OVERLAP = 80
# 检索默认参数：CmedqaRetrieval（200 题）收敛结果，明细见 report/evaluation/retrieval-param-convergence.md
# TOP_K=5：hit@k 曲线的拐点（hit@4 0.810 → hit@5 0.830 → hit@10 0.875），
#          后 5 条只多 4.5pt 命中，却让进 prompt 的上下文翻倍。
#           生成侧实测 top5 与 top10 正确率同为 1.000，说明多给没有收益。
TOP_K = 5
# RERANK_DEPTH：送进 rerank 的候选数，与 TOP_K 解耦。默认「先截断再重排」时，
# rerank 只能在最终几条里换顺序，第 11 名再好也进不来；解耦后实测
# 3000 池 R@10 +4.6pt / 12000 池 +5.2pt，代价是延迟 +14%。
RERANK_DEPTH = 20
# ADAPTIVE_RERANK_MARGIN：向量第一名「领先第二名多少」就跳过 rerank（0 = 关闭，永不跳过）。
# rerank 是检索链路上最贵的一步（外部端点，20 条约 440ms，实测占暖相 83%），但它的价值
# 不均匀：向量排序已经分得很开时，重排只能在候选内微调，几乎改不动结果；挤成一团时才值钱。
# 0.05 来自 200 题实测（3000 与 12000 池各一轮，明细见 report/evaluation/retrieval-param-convergence.md §2.5）：
#   3000 池 跳过 29% → nDCG −0.12pt、R@5 −0.62pt、R@1 +0.75pt、均值 821→616ms
#   12000 池 跳过 24% → nDCG −0.16pt、R@5 −0.42pt、R@1 +0.25pt
# 选「相对间距」而不是「绝对相似度」（如 s1≥0.72）：后者在小池上省得更多（−44%），
# 但换到 12000 池 ΔR@5 从 +0.15pt 翻成 −0.60pt——绝对分值的尺度绑定模型与语料，会漂。
ADAPTIVE_RERANK_MARGIN = float(os.environ.get("WEBAPP_ADAPTIVE_RERANK_MARGIN", "0.05"))

_TEXT_EXT = {".txt", ".md", ".csv", ".json", ".py", ".log", ".yaml", ".yml"}

# 分段计时的接收槽。用 ContextVar 而不是给 retrieve 加必填参数：
# 调用方签名保持 `retrieve(question)` 不变，测试里那些 `lambda q: [...]` 的桩
# 不会被多出来的关键字打断；`asyncio.to_thread` 会把当前 context 拷进线程，
# 所以「事件循环里设、线程池里读」这条路是通的。
_TIMINGS_SINK: ContextVar[dict | None] = ContextVar("rag_timings", default=None)


@contextmanager
def capture_timings(sink: dict):
    """在 with 块内的 retrieve 调用会把 recall / rerank / post 三段毫秒写进 sink。"""
    token = _TIMINGS_SINK.set(sink)
    try:
        yield sink
    finally:
        _TIMINGS_SINK.reset(token)


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _local_llm_active() -> bool:
    """当前推理是不是跑在本机 LM Studio 上（决定成本按 0 计）。"""
    try:
        return settings.get("llm_provider") == "local"
    except Exception:
        return False


def extract_text(path: Path) -> str | None:
    return extract_text_with_meta(path)[0]


def extract_text_with_meta(path: Path) -> tuple[str | None, dict]:
    """抽取正文，并带回「用了哪个解析器、有没有降级」。

    第二个返回值会落进 `documents.parse_meta`：解析来源必须可追溯——
    同一份 PDF 走 MinerU 和走 pypdf，抽出来的正文与表格质量差很多，
    出问题时第一件事就是确认它当时走的是哪条路。
    """
    ext = path.suffix.lower()
    if ext == ".pdf":
        return _pdf_text(path)
    if ext not in _TEXT_EXT:
        return None, {"parser": None, "degraded": "unsupported_format"}  # 不支持的格式
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return None, {"parser": "text", "degraded": "read_failed"}
    return raw, {"parser": "text"}


def _pdf_text(path: Path) -> tuple[str | None, dict]:
    """PDF 正文抽取：优先本地 MinerU，失败回退 pypdf 文本层。

    为什么 MinerU 优先：pypdf 只读文本层，扫描件抽不出字，表格会被压成
    一行行散字、公式直接丢。MinerU 做版面分析 + OCR + 表格/公式还原，
    输出带标题层级的 Markdown——chunk_text 正需要这些结构边界。

    为什么必须回退：MinerU 是独立进程，没起、崩了、显存被占都会失败。
    上传链路不能因此 500，也不能把已能读的文本层丢掉。
    降级原因写进 parse_meta，不静默。
    """
    from webapp import mineru

    if mineru.enabled():
        try:
            payload = path.read_bytes()
            got = mineru.parse_pdf(payload, path.name)
            md = got.get("markdown") or mineru.markdown_from_pages(got.get("pages") or [])
            if md.strip():
                return md, {
                    "parser": "mineru",
                    "tier": got.get("tier"),
                    "duration_ms": got.get("duration_ms"),
                    "parser_version": got.get("parser_version"),
                    "pages": len(got.get("pages") or []),
                    "task_id": got.get("task_id"),
                }
            # 解析成功但正文为空：视作失败，走回退（空正文入库没有意义）
            fallback_reason = "mineru_empty"
        except Exception as e:
            fallback_reason = f"mineru_failed: {str(e)[:200]}"
    else:
        fallback_reason = "mineru_disabled"

    try:
        from pypdf import PdfReader  # 延迟导入：pypdf 缺失时不影响纯文本链路
    except Exception:
        return None, {"parser": "pypdf", "degraded": "pypdf_missing",
                      "reason": fallback_reason}
    try:
        reader = PdfReader(str(path))
        pages = [(p.extract_text() or "").strip() for p in reader.pages]
    except Exception:
        return None, {"parser": "pypdf", "degraded": "pdf_unreadable",
                      "reason": fallback_reason}
    text = "\n\n".join(t for t in pages if t)
    if not text.strip():
        # 扫描件且 MinerU 不可用：明确报「无文本层」，不塞占位分块污染检索
        return None, {"parser": "pypdf", "degraded": "no_text_layer",
                      "reason": fallback_reason, "pages": len(pages)}
    return text, {"parser": "pypdf", "pages": len(pages),
                  "degraded": "mineru_fallback", "reason": fallback_reason}


# 结构边界识别：Markdown 标题、表格行、代码围栏、句末标点。
# 为什么不用 split("\n\n")：表格与代码块内部也可能出现空行，
# 按空行切会把它们拦腰砍断，正是旧版分块最大的问题来源。
_MD_HEADING = re.compile(r"^#{1,6}\s")
_TABLE_ROW = re.compile(r"^\s*\|")
_FENCE = re.compile(r"^\s*```")
_SENT_BREAK = re.compile(r"(?<=[。！？；!?;])\s*")


def _struct_segments(text: str) -> list[str]:
    """按 Markdown 结构拆成不可再分的最小语义单元。

    优先级：代码块 > 表格 > 标题 > 段落。表格与代码块整块保留——
    表头和数据行、围栏和代码体一旦分离，后半段就失去自解释能力，
    embedding 与生成都无从判断这段在讲什么。
    """
    lines = text.split("\n")
    segs: list[str] = []
    buf: list[str] = []
    i, n = 0, len(lines)

    def flush() -> None:
        if buf:
            seg = "\n".join(buf).strip("\n")
            if seg.strip():
                segs.append(seg)
            buf.clear()

    while i < n:
        line = lines[i]
        stripped = line.strip()

        if _FENCE.match(line):
            flush()
            j = i + 1
            while j < n and not _FENCE.match(lines[j]):
                j += 1
            segs.append("\n".join(lines[i : min(j + 1, n)]))
            i = j + 1
            continue

        if _TABLE_ROW.match(line):
            flush()
            j = i
            while j < n and _TABLE_ROW.match(lines[j]):
                j += 1
            segs.append("\n".join(lines[i:j]))
            i = j
            continue

        if _MD_HEADING.match(stripped):
            flush()
            segs.append(stripped)
            i += 1
            continue

        if not stripped:
            flush()
            i += 1
            continue

        buf.append(line)
        i += 1

    flush()

    # 标题必须与其后内容同块：Markdown 里「## 标题 + 正文」才是一个语义单元。
    # 若把标题单独切成一段，正文会失去它讲的是什么，chunk 也会以标题结尾而无法
    # 判断内容——这是把「断词」换成「断标题」，同样不可接受。
    merged: list[str] = []
    pending: list[str] = []
    for seg in segs:
        if _MD_HEADING.match(seg.strip()) and "\n" not in seg.strip():
            pending.append(seg)
            continue
        if pending:
            merged.append("\n".join(pending + [seg]))
            pending = []
        else:
            merged.append(seg)
    if pending:
        merged.append("\n".join(pending))
    return merged


def _hard_split(text: str, size: int, overlap: int) -> list[str]:
    """无结构长文本的最后手段：字符滑窗，保留 overlap，与旧实现行为一致。"""
    step = max(1, size - overlap)
    return [p for p in (text[i : i + size] for i in range(0, len(text), step)) if p.strip()]


def _split_oversize(seg: str, size: int, overlap: int) -> list[str]:
    """单个语义单元超过 size 时的降级切分。

    表格：按行切，但每片都复制表头（前两行）——否则第二片起不自解释。
    其余：按句末标点回退；句子本身仍超长，才退到字符滑窗。
    """
    lines = seg.split("\n")
    tbl_at = next((i for i, ln in enumerate(lines) if _TABLE_ROW.match(ln)), -1)
    tbl_rows = sum(1 for ln in lines if _TABLE_ROW.match(ln))
    if tbl_at >= 0 and tbl_rows >= 2:
        # 表头 = 表格的第 1、2 行（列名行 + 分隔行）。表格之前的标题只跟第一片，
        # 否则每片都带同一个标题，top-k 会出现多个几乎相同的块互相挤占名额。
        prefix = "\n".join(lines[:tbl_at])
        tbl = lines[tbl_at:]
        header = "\n".join(tbl[:2])
        body = tbl[2:]
        if not body:
            return [(prefix + "\n" + header) if prefix else header]
        out: list[str] = []
        cur: list[str] = []
        cur_len = 0
        first = True
        for ln in body:
            head = (prefix + "\n" + header) if (first and prefix) else header
            room = max(1, size - len(head) - 1)
            if cur and cur_len + len(ln) + 1 > room:
                out.append(head + "\n" + "\n".join(cur))
                first = False
                cur, cur_len = [], 0
            cur.append(ln)
            cur_len += len(ln) + 1
        if cur:
            head = (prefix + "\n" + header) if (first and prefix) else header
            out.append(head + "\n" + "\n".join(cur))
        return out

    sents = [s for s in _SENT_BREAK.split(seg) if s]
    if len(sents) > 1:
        out2: list[str] = []
        cur_s = ""
        for s in sents:
            if len(s) > size:
                if cur_s:
                    out2.append(cur_s)
                    cur_s = ""
                out2.extend(_hard_split(s, size, overlap))
                continue
            if cur_s and len(cur_s) + len(s) > size:
                out2.append(cur_s)
                cur_s = s
            else:
                cur_s += s
        if cur_s:
            out2.append(cur_s)
        return out2

    return _hard_split(seg, size, overlap)


def chunk_text(text: str, size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP) -> list[str]:
    """结构感知分块：优先在语义边界切，字符数只作上限。

    与旧版（text[i:i+size] 纯滑窗）的差别只在切点选择：
    - 旧版 89.6% 的切点落在句子中间、58% 的 chunk 含被砍断的表格；
    - 新版按 标题/段落/表格/代码块 边界组装，表格整块不拆。
    无结构文本（如无标点的长串）仍退化为字符滑窗，保证行为可预期，
    也保证与 showcase 契约（overlap<size、末尾重叠）一致。
    """
    if size <= 0:
        raise ValueError("size must be > 0")
    if overlap < 0 or overlap >= size:
        raise ValueError("overlap must satisfy 0 <= overlap < size")
    text = (text or "").strip()
    if not text:
        return []

    # 段落级不重叠：段落本身就是语义单元，强行重叠只会让 top-k 出现近重复块，
    # 白占名额。overlap 只在「超长块硬切」这一种降级路径里生效。
    out: list[str] = []
    cur = ""
    for seg in _struct_segments(text):
        if not seg.strip():
            continue
        # 表格是原子单元，放宽到 4×size：表头与数据行一旦分家，
        # 后半段就不再自解释，而 bge-m3 的输入窗口远大于 800 字符，
        # 整块保留不会溢出。只有表格本身超过 4×size 才降级按行切。
        is_table = sum(1 for ln in seg.split("\n") if _TABLE_ROW.match(ln)) >= 2
        limit = size * 4 if is_table else size
        if len(seg) > limit:
            if cur:
                out.append(cur)
                cur = ""
            out.extend(_split_oversize(seg, size, overlap))
            continue
        if cur and len(cur) + 1 + len(seg) > size:
            out.append(cur)
            cur = seg
        else:
            cur = seg if not cur else cur + "\n" + seg
    if cur:
        out.append(cur)
    return out


@tracer.traced("chain", "rag.analyze_document",
               inputs=lambda doc_id, trace_id=None: {"doc_id": doc_id},
               # 后台线程拿不到上传请求的 contextvar，靠调用方显式传 trace_id 续接
               trace_id=lambda doc_id, trace_id=None: trace_id)
def analyze_document(doc_id: str, trace_id: str | None = None) -> None:
    """由 queue 调用：读文件、提取、分块、**预计算向量**、落库，并更新文档状态。

    关键约束与性能取舍：
    - 解析/外呼 embedding 期间**不持有数据库连接与事务**，避免分钟级大文件拖住连接池；
    - 分块用 `executemany` 批量插入，文档 `ready` 与 `chunk_embeddings` 在同一事务提交，
      在线检索不再为首问补算整篇文档的向量（external/local 模式）；
    - offline 模式仍是纯词法降级，不写向量、保持原有行为（单测/无模型演示）。

    `trace_id` 只用于观测：传了就挂进上传那次请求的 trace，不传就自成一条。
    它不参与任何业务逻辑，也不落库。
    """
    if ANALYZE_SIM_SECONDS > 0:
        time.sleep(ANALYZE_SIM_SECONDS)  # 仅演示/测试显式开启时生效，默认 0

    # 1) 短连接只读元数据，随后立即归还连接
    conn = db.get_conn()
    try:
        row = conn.execute(
            "SELECT filename,status FROM documents WHERE id=?", (doc_id,)
        ).fetchone()
        if not row:
            return
        filename = row["filename"]
    finally:
        conn.close()

    filepath = UPLOAD_DIR / f"{doc_id}_{filename}"
    if not filepath.exists():
        conn = db.get_conn()
        try:
            _set_error(conn, doc_id, "上传文件丢失，无法分析")
        finally:
            conn.close()
        return

    # 2) 重活（解析/MinerU/脱敏）全部在事务外完成
    text, parse_meta = extract_text_with_meta(filepath)
    if text is None:
        conn = db.get_conn()
        try:
            try:
                conn.execute(
                    "UPDATE documents SET parse_meta=? WHERE id=?",
                    (json.dumps(parse_meta, ensure_ascii=False), doc_id))
                conn.commit()
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
            _set_error(
                conn,
                doc_id,
                "演示支持 txt/md/csv/json/py/log/yaml 等纯文本与**有文本层的 PDF**；"
                "扫描件请确认本地 MinerU 服务已启动（WEBAPP_MINERU_URL）；"
                "docx / xlsx 暂未接入检索链路",
            )
        finally:
            conn.close()
        return

    # 入库前出口（GATE_INGEST）：分块之前一次性脱敏。晚一步做就晚了——
    # chunks 是检索、向量缓存、来源卡片、chat_sources 的共同真值源，
    # 只要原文进了 chunks，后面每一层都会把它带出去。
    try:
        from guardrails import default as guard_default
        g = guard_default()
        ingest_result = g.ingest(text)
        text = ingest_result.text
        if ingest_result.hit_count:
            db.record_safety_event(ingest_result, f"upload:{doc_id[:8]}")
    except Exception:
        # fail-closed：脱敏不可用时宁可整份不入库，也不能把原文写进知识库
        conn = db.get_conn()
        try:
            _set_error(conn, doc_id, "内容安全脱敏不可用，已阻断本次入库（fail-closed）")
        finally:
            conn.close()
        return

    chunks = chunk_text(text)
    chunk_ids = [uuid.uuid4().hex for _ in chunks]

    # 3) 向量在事务外预计算（external/local 才会真正外呼；offline 跳过保持词法模式）
    cfg = settings.get_all()
    eff = settings.effective_embedding(cfg)
    embed_model: str | None = None
    vecs: list[list[float]] | None = None
    if eff.get("kind") != "offline" and chunks:
        embed_model = eff["cache_key"]
        # 失败直接抛出：Celery 会重试，避免把「没有向量」的文档标成 ready 让首问补算
        vecs = providers.get_embedding(cfg).embed(chunks)

    # 4) 写事务：旧向量/分块清理 → 批量插入分块与向量 → 置 ready，一次提交
    conn = db.get_conn()
    try:
        conn.execute(
            "DELETE FROM chunk_embeddings WHERE chunk_id IN "
            "(SELECT id FROM chunks WHERE doc_id=?)", (doc_id,))
        conn.execute("DELETE FROM chunks WHERE doc_id=?", (doc_id,))
        if chunks:
            conn.executemany(
                "INSERT INTO chunks(id,doc_id,idx,text) VALUES (?,?,?,?)",
                [(cid, doc_id, idx, c) for idx, (cid, c) in enumerate(zip(chunk_ids, chunks))],
            )
        if vecs and embed_model:
            vectorstore.get_store("pgvector").upsert(
                list(zip(chunk_ids, vecs)), model=embed_model, now=_now(), conn=conn)
        conn.execute(
            "UPDATE documents SET status='ready', chunk_count=?, updated_at=?, "
            "parse_meta=? WHERE id=?",
            (len(chunks), _now(), json.dumps(parse_meta, ensure_ascii=False), doc_id),
        )
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        conn.close()


def _set_error(conn, doc_id: str, msg: str) -> None:
    conn.execute(
        "UPDATE documents SET status='error', error_msg=?, updated_at=? WHERE id=?",
        (msg, _now(), doc_id),
    )
    conn.commit()


def _scope_and(scope, alias: str = "d") -> tuple[str, list]:
    """把权限 Scope 拼成 `AND <clause>`；`scope=None` 表示不过滤（脚本 / 评测 / 内部调用）。

    只有**候选池**这一处拼：词法门禁、轻量候选、多路全池都从这里过。
    往 `_attach_texts` / 向量层再拼一次没有意义——那些 id 已经来自过滤后的池。
    """
    if scope is None:
        return "", []
    sql, params = scope.clause(alias)
    return " AND " + sql, list(params)


def _load_ready_chunks(terms: set[str] | None = None, scope=None) -> list[dict]:
    """加载可检索 chunk，**含正文**。

    `terms` 为空 → 全池，供 nogate / 调试路径使用，行为与历史一致。
    `terms` 非空 → 顺带算出每条的词法命中数（`_lex_score`），供**没有向量时**的降级排序用。

    分工很重要：走 pgvector 时**不要**调这个函数，改用 `_gate_hit` + `_load_light_chunks`。
    向量路径只需要「有没有命中」这一个布尔，既不需要分数，也不需要把全池正文搬进进程。
    实测 3221 条：本函数约 106ms；布尔判定 0.9ms + 轻量候选 8.2ms。

    `scope` 是部门权限：**先按权限收窄，再算分数**。反过来等于先排序后删人，
    被删掉的名额不会补回来，用户看到的是「明明有权限却排在后面」。
    """
    gate, gate_params = _scope_and(scope)
    if not terms:
        conn = db.get_conn()
        try:
            rows = conn.execute(
                "SELECT c.id, c.doc_id, c.idx, c.text, d.title, d.filename FROM chunks c "
                "JOIN documents d ON d.id=c.doc_id WHERE d.status='ready'" + gate,
                gate_params,
            ).fetchall()
        finally:
            conn.close()
        return [
            {"chunk_id": r["id"], "doc_id": r["doc_id"], "idx": r["idx"],
             "text": r["text"], "title": r["title"] or r["filename"]}
            for r in rows
        ]

    ordered = sorted(terms)  # set 迭代顺序不可依赖，排序后 SQL 与参数一一对应且稳定
    # strpos(haystack, needle)>0 与 Python 的 `t in text.lower()` 逐字等价（子串存在，不是相似度）。
    # 不用 position()：它只接受 `position(x in y)` 专用语法，`position(a, b)` 直接语法错。
    sum_expr = " + ".join(
        "CASE WHEN strpos(lower(c.text), ?) > 0 THEN 1 ELSE 0 END" for _ in ordered
    )
    sql = ("SELECT c.id, c.doc_id, c.idx, d.title, d.filename, (" + sum_expr + ") AS lex_score "
           "FROM chunks c JOIN documents d ON d.id=c.doc_id WHERE d.status='ready'" + gate +
           " ORDER BY c.id")
    conn = db.get_conn()
    try:
        rows = conn.execute(sql, ordered + list(gate_params)).fetchall()
    finally:
        conn.close()
    return [
        {"chunk_id": r["id"], "doc_id": r["doc_id"], "idx": r["idx"],
         "title": r["title"] or r["filename"], "_lex_score": int(r["lex_score"] or 0)}
        for r in rows
    ]


def _gate_hit(terms: set[str], scope=None) -> bool:
    """词法门禁的布尔判定：池里**有没有**任何 chunk 命中任一词。

    一条 `OR ... LIKE ... LIMIT 1`，命中即停。实测 3221 条 0.9ms；而要算出
    「每条命中几个词」得把全表扫 12 遍，106ms——差两个数量级。
    retrieve 在向量路径下只需要这个布尔：命中就把候选放宽到全池，之后排序完全交给向量，
    命中几条、哪几条都不进入后续计算。

    LIKE 里没有转义 `%` / `_` 是安全的：`_lexical_terms` 只产出 `[a-z0-9]+` 与中文二元组，
    不含通配符字符。

    权限必须在这一步就生效：门禁的语义是「**你**的知识库里有没有」，不是「库里有没有」。
    否则无权限的文档也能把门禁顶开，候选池被放宽，用户会看到一批不相关结果。
    """
    if not terms:
        return False
    ordered = sorted(terms)
    like = " OR ".join(["lower(c.text) LIKE ?"] * len(ordered))
    gate, gate_params = _scope_and(scope)
    sql = ("SELECT 1 FROM chunks c JOIN documents d ON d.id=c.doc_id "
           "WHERE d.status='ready' AND (" + like + ")" + gate + " LIMIT 1")
    conn = db.get_conn()
    try:
        return conn.execute(sql, ["%" + t + "%" for t in ordered] + list(gate_params)).fetchone() is not None
    finally:
        conn.close()


def _load_light_chunks(scope=None) -> list[dict]:
    """全池候选，**不含正文、不算分数**：实测 3221 条 8.2ms（含正文要 28ms）。

    向量排序只吃 chunk_id；正文在最终候选落定时按 id 回捞（`_attach_texts`）。
    `ORDER BY c.id` 保证同分块的相对顺序稳定——原来依赖物理顺序，同一批数据两次导入
    uuid 不同就会让同分块换位，同参数跑出两个 nDCG（实测差 0.0015~0.0026）。
    """
    gate, gate_params = _scope_and(scope)
    conn = db.get_conn()
    try:
        rows = conn.execute(
            "SELECT c.id, c.doc_id, c.idx, d.title, d.filename FROM chunks c "
            "JOIN documents d ON d.id=c.doc_id WHERE d.status='ready'" + gate +
            " ORDER BY c.id",
            gate_params,
        ).fetchall()
    finally:
        conn.close()
    return [
        {"chunk_id": r["id"], "doc_id": r["doc_id"], "idx": r["idx"],
         "title": r["title"] or r["filename"]}
        for r in rows
    ]


def _attach_texts(hits: list[dict]) -> None:
    """按 id 回捞正文，只给最终候选付这份成本。

    轻量候选（SQL 门禁路径）不带 `text`；rerank 与最终输出都需要正文，
    所以在候选落定时补一次。已经是全量候选（自带 text）时是空操作。
    """
    need = [h["chunk_id"] for h in hits if not h.get("text")]
    if not need:
        return
    conn = db.get_conn()
    try:
        got: dict[str, str] = {}
        for i in range(0, len(need), 500):
            grp = need[i:i + 500]
            q = "SELECT id, text FROM chunks WHERE id IN (" + ",".join("?" * len(grp)) + ")"
            for r in conn.execute(q, grp):
                got[r["id"]] = r["text"]
    finally:
        conn.close()
    for h in hits:
        if not h.get("text"):
            h["text"] = got.get(h["chunk_id"], "")


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def _get_or_compute_embeddings(candidates: list[dict], cfg: dict) -> dict[str, list[float]]:
    """按 (chunk_id, model) 缓存向量；缺失的批量计算并落库。"""
    # 缓存命名空间来自唯一事实源：切模型（本地 Bge M3 ↔ 硅基流动 BAAI/bge-m3）
    # 会自然使用另一份向量，不会复用旧模型向量导致余弦静默失真。
    model = settings.effective_embedding(cfg)["cache_key"]
    ids = [c["chunk_id"] for c in candidates]
    cached: dict[str, list[float]] = {}
    conn = db.get_conn()
    try:
        for i in range(0, len(ids), 500):
            grp = ids[i:i + 500]
            q = ("SELECT chunk_id, vec FROM chunk_embeddings WHERE model=? AND chunk_id IN ("
                 + ",".join("?" * len(grp)) + ")")
            for r in conn.execute(q, [model] + grp):
                try:
                    cached[r["chunk_id"]] = json.loads(r["vec"])
                except Exception:
                    pass
    finally:
        conn.close()
    missing = [c for c in candidates if c["chunk_id"] not in cached]
    if missing:
        # 轻量候选（SQL 门禁路径）不带正文，补算是要正文的：先回捞，否则 embed 的是空串
        _attach_texts(missing)
        emb = providers.get_embedding(cfg)
        vecs = emb.embed([c["text"] for c in missing])
        now = _now()
        rows = []
        for c, v in zip(missing, vecs):
            cached[c["chunk_id"]] = v
            rows.append((c["chunk_id"], v))
        # 写路径统一走适配层：pgvector 的 upsert 定义在 vectorstore.py，
        # 接 Milvus 时这里是同一个方法名，不用回来改。
        vectorstore.get_store("pgvector").upsert(rows, model=model, now=now)
    return cached


_EMBED_LOCKS_GUARD = threading.Lock()
_EMBED_LOCKS: dict[str, threading.Lock] = {}


@contextmanager
def _embed_compute_guard(model: str):
    """缺向量补算的 single-flight 保护。

    进程内用按模型分桶的 Lock；生产多 worker 再尝试拿一把 Redis 分布式锁
    （拿不到/Redis 不可用不阻塞业务，退回进程内互斥）。锁内调用方会重查一次
    缺失集合，因此第二个并发首问不会重复外呼 embedding 端点。
    """
    with _EMBED_LOCKS_GUARD:
        local_lock = _EMBED_LOCKS.setdefault(model, threading.Lock())
    local_lock.acquire()
    rlock = None
    try:
        url = (os.environ.get("WEBAPP_REDIS_URL") or "").strip()
        if url:
            try:
                import redis
                client = redis.Redis.from_url(
                    url, socket_connect_timeout=1, socket_timeout=2)
                rlock = client.lock(
                    f"kb:embed:missing:{model}", timeout=600, blocking_timeout=10)
                if not rlock.acquire(blocking=True):
                    rlock = None
            except Exception:
                rlock = None
        yield
    finally:
        if rlock is not None:
            try:
                rlock.release()
            except Exception:
                pass
        local_lock.release()


def _missing_for_embedding(candidates: list[dict], model: str) -> list[dict]:
    """只查存在性、不拉向量回 Python：返回还没有当前模型向量的候选。"""
    ids = [c["chunk_id"] for c in candidates]
    if not ids:
        return []
    conn = db.get_conn()
    try:
        have: set[str] = set()
        for i in range(0, len(ids), 1000):
            grp = ids[i:i + 1000]
            q = ("SELECT chunk_id FROM chunk_embeddings WHERE model=? AND embedding IS NOT NULL "
                 "AND chunk_id IN (" + ",".join("?" * len(grp)) + ")")
            for r in conn.execute(q, [model] + grp):
                have.add(r["chunk_id"])
    finally:
        conn.close()
    return [c for c in candidates if c["chunk_id"] not in have]


def _ensure_embeddings(candidates: list[dict], cfg: dict) -> None:
    """保证候选都有向量，但**不把已有向量拉回 Python**。

    pgvector 排序在 SQL 里做，Python 侧根本不需要这些浮点数。历史实现调
    `_get_or_compute_embeddings` 只为「检查有没有缺」，代价却是把每个候选的
    1024 维 JSON 逐条 `json.loads` 回来——实测 3221 条 **1081ms**，占检索总耗时 75%，
    12840 条时约 4 秒。这才是深池变慢的真因，不是词法门禁。

    这里只查「哪些 id 已有向量」（同样 3221 条约 8ms），缺的才补算并双写；
    补算走 single-flight：并发首问只有一个请求真正外呼，其余等锁后重查即返回。
    """
    model = settings.effective_embedding(cfg)["cache_key"]
    missing = _missing_for_embedding(candidates, model)
    if not missing:
        return
    with _embed_compute_guard(model):
        # 等锁期间别的请求/worker 可能已经补齐：锁内重查，避免重复 embedding 外呼
        missing = _missing_for_embedding(candidates, model)
        if not missing:
            return
        _attach_texts(missing)  # 轻量候选没带正文，补算要用
        vecs = providers.get_embedding(cfg).embed([c["text"] for c in missing])
        now = _now()
        rows = [(c["chunk_id"], v) for c, v in zip(missing, vecs)]
        vectorstore.get_store("pgvector").upsert(rows, model=model, now=now)


def vector_backend() -> str:
    """向量排序走哪条路径：`pgvector`（默认）/ `python`（历史实现，回滚用）/ `milvus`（预留位）。

    默认切到 pgvector 的理由是实测的：同一批候选，纯 Python 逐条 `_cosine` 在 10 万条上要 25.6 秒
    （JSON 22.2KB/条 + 0.071ms/次循环），而把这件事交给 PG 是一条 SQL + 二进制列。
    回滚只需 `WEBAPP_VECTOR_BACKEND=python`，不用改代码。

    `milvus` 现在**必然降级**：适配层是空壳（见 `webapp/vectorstore.py`），
    配了它会在 `mode` 里写 `milvus_unavailable_fallback_pgvector:...`，
    这样「配了没生效」在检索结果里可见，而不是查半天不知道为什么没走新库。
    """
    v = os.environ.get("WEBAPP_VECTOR_BACKEND", "pgvector").strip().lower()
    return v if v in ("pgvector", "python", "milvus") else "pgvector"


def _semantic_rank(question: str, candidates: list[dict], cfg: dict) -> tuple[list[dict], str]:
    """语义排序。返回 (排序结果, 后端说明)，后端说明会写进 `mode` 供排查与展示。"""
    emb = settings.effective_embedding(cfg)
    backend = vector_backend()

    if backend == "milvus":
        try:
            return (_semantic_rank_milvus(question, candidates, cfg),
                    f"milvus({emb['model']})")
        except Exception as e:  # noqa: BLE001
            # 预留位必然走到这里。降级目标是 pgvector 而不是 python：
            # python 只是回滚基线，性能差两个数量级，不该成为「新库没接好」的默认落点。
            try:
                ranked = _semantic_rank_pg(question, candidates, cfg)
                return (ranked, f"milvus_unavailable_fallback_pgvector:"
                                f"{type(e).__name__}({emb['model']})")
            except Exception as e2:  # noqa: BLE001
                # 连 pgvector 也不可用时才退到 python，三级降级要每一级都留痕
                ranked = _semantic_rank_py(question, candidates, cfg)
                return (ranked, f"milvus_unavailable_fallback_python:"
                                f"{type(e).__name__}/{type(e2).__name__}({emb['model']})")

    if backend == "pgvector":
        try:
            return _semantic_rank_pg(question, candidates, cfg), f"pgvector({emb['model']})"
        except Exception as e:  # noqa: BLE001
            # 降级**必须留痕**：mode 里会写 pgvector_fallback_python:XXX，
            # 而不是悄悄变慢（旧库没迁完、扩展没装时会走到这里）。
            ranked = _semantic_rank_py(question, candidates, cfg)
            return ranked, f"pgvector_fallback_python:{type(e).__name__}({emb['model']})"

    return _semantic_rank_py(question, candidates, cfg), f"{emb['kind']}_embedding({emb['model']})"


def _semantic_rank_py(question: str, candidates: list[dict], cfg: dict) -> list[dict]:
    """历史实现：取回候选向量 → 纯 Python 逐条算余弦 → 排序。"""
    cache = _get_or_compute_embeddings(candidates, cfg)
    qv = providers.embed_query(question, cfg)
    for c in candidates:
        c["_emb_score"] = _cosine(qv, cache.get(c["chunk_id"], []))
    candidates.sort(key=lambda x: (x.get("_emb_score", 0), x.get("_lex_score", 0)), reverse=True)
    for c in candidates:
        c["score"] = round(c.get("_emb_score", 0), 4)
    return candidates


def _apply_vector_scores(candidates: list[dict], score: dict[str, float]) -> list[dict]:
    """把「chunk_id → 余弦」写回候选并排序。

    pgvector 与 milvus 共用这一段收尾：换后端只换「怎么拿到分数」，
    候选结构、排序键、`score` 口径都不变——否则一换库下游的阈值与评测全要重调。
    没有分数的候选按 0 分留位，不静默丢文档。
    """
    for c in candidates:
        c["_emb_score"] = score.get(c["chunk_id"], 0.0)
        c["score"] = round(c["_emb_score"], 4)
    candidates.sort(key=lambda x: (x.get("_emb_score", 0), x.get("_lex_score", 0)), reverse=True)
    return candidates


def _semantic_rank_pg(question: str, candidates: list[dict], cfg: dict) -> list[dict]:
    """用 pgvector 在库里排序：过滤与排序一条 SQL，避免把 22KB/条的 JSON 拉回 Python。

    `limit=len(ids)` 是刻意的——候选集已经是「词法门禁 + 权限」缩过的范围，
    在这个范围内做**全量精确排序**，召回与旧实现逐条一致（便于 A13 对拍）。
    候选集到十万级时再改成有界窗口 + `hnsw.iterative_scan`，那时才需要用近似换吞吐。
    """
    model = settings.effective_embedding(cfg)["cache_key"]
    # 只补缺、不加载：SQL 排序不需要 Python 侧持有向量（见 _ensure_embeddings）
    _ensure_embeddings(candidates, cfg)
    ids = [c["chunk_id"] for c in candidates]
    if not ids:
        return candidates
    # query 向量走 providers.embed_query：同一句话第二次问直接命中，不再打模型端点
    qv = providers.embed_query(question, cfg)
    score = vectorstore.get_store("pgvector").search(
        query_vec=qv, chunk_ids=ids, model=model, limit=len(ids))
    return _apply_vector_scores(candidates, score)


def _semantic_rank_milvus(question: str, candidates: list[dict], cfg: dict) -> list[dict]:
    """Milvus 路径。现在必抛 MilvusUnavailable，由 `_semantic_rank` 降级到 pgvector。

    写路径（`_ensure_embeddings`）仍写 `chunk_embeddings`：接入 Milvus 时是
    「查走 Milvus、写走 Milvus」一起换，只换读会让两边数据分叉，
    对拍时对不出来到底是谁的问题。
    """
    model = settings.effective_embedding(cfg)["cache_key"]
    _ensure_embeddings(candidates, cfg)
    ids = [c["chunk_id"] for c in candidates]
    if not ids:
        return candidates
    qv = providers.embed_query(question, cfg)
    score = vectorstore.get_store("milvus").search(
        query_vec=qv, chunk_ids=ids, model=model, limit=len(ids))
    return _apply_vector_scores(candidates, score)


FRESHNESS_NOTE_OFF = {"freshness": "off"}


def _adaptive_skip_reason(hits: list[dict],
                          vector_top: list[tuple[str, float]] | None = None) -> str | None:
    """自适应重排的判定：返回跳过原因，返回 None 表示照旧重排。

    规则只有一条：向量第一名领先第二名 ≥ `ADAPTIVE_RERANK_MARGIN` 就跳过。
    为什么只看 top1-top2：
    - rerank 的作用是把「向量排不进前几」的相关块捞上来，前提是候选分得很近；
      top1 已经大幅领先时，重排改的是第 4/5 名的次序，对 R@1/R@5 影响极小（实测两端池都在噪声内）。
    - 词法回退路径没有 `_emb_score`，此函数直接放弃判定（不猜）——宁可多花 440ms，
      也不要在没有依据的情况下省。
    """
    if ADAPTIVE_RERANK_MARGIN <= 0 or not hits:
        return None
    if vector_top is not None:
        # 多路：融合后的 hits 顺序不代表向量名次，只看向量路自己的前两名
        if not vector_top:
            return None  # 没有向量路，没有判据，照常重排
        if len(vector_top) == 1:
            return "single"
        s1, s2 = float(vector_top[0][1]), float(vector_top[1][1])
    else:
        if len(hits) == 1:
            # 只有一条候选：重排无从改变顺序，这 440ms 纯浪费
            return "single"
        s1 = hits[0].get("_emb_score")
        s2 = hits[1].get("_emb_score")
        if s1 is None or s2 is None:
            return None
    margin = float(s1) - float(s2)
    if margin >= ADAPTIVE_RERANK_MARGIN:
        return f"margin={margin:.3f}"
    return None


def _freshness_enabled() -> bool:
    return os.environ.get("WEBAPP_FRESHNESS_ENABLED", "0").strip().lower() in (
        "1", "true", "yes", "on")


def _apply_freshness(hits: list[dict]) -> tuple[list[dict], dict]:
    """可选叠加新鲜度重排。默认关闭，避免打断既有 33 项端到端自测。

    诚实边界：这里只在 `top_k` 之内重排，不做召回前硬过滤；
    生产应在 SQL / Milvus expr 阶段先排除「未来生效」与「已过期」文档，
    否则过期内容仍会占用候选名额。治理层任何异常都不得打断检索主链路。
    """
    if not _freshness_enabled():
        return hits, FRESHNESS_NOTE_OFF
    try:
        from knowledge import FreshnessPolicy, meta_from_row, rerank
        conn = db.get_conn()
        try:
            rows = conn.execute("SELECT * FROM documents").fetchall()
        finally:
            conn.close()
        metas = {}
        for r in rows:
            d = dict(r)
            d["doc_id"] = r["id"]
            d["scope"] = d.get("scope_json")
            metas[r["id"]] = meta_from_row(d)
        p = FreshnessPolicy(
            half_life_days=float(os.environ.get("WEBAPP_FRESHNESS_HALF_LIFE_DAYS", 90)),
            expired_action=os.environ.get("WEBAPP_FRESHNESS_EXPIRED_ACTION", "demote"),
        )
        ordered, results = rerank(hits, metas, policy=p)
        return ordered, {
            "freshness": "on", "policy": p.as_dict(),
            "excluded": [r.doc_id for r in results if r.excluded],
            "note": "仅在 top_k 内重排；生产应在召回前做硬过滤",
        }
    except Exception as e:
        return hits, {"freshness": f"unavailable:{type(e).__name__}"}


def _vector_route(question: str, cfg: dict, pool: list[dict] | None = None, scope=None):
    """向量路由：**词法门禁（保证不相关不硬凑）→ 向量排序**。返回 (候选, 模式说明, 降级原因)。

    - 无词法重叠 → 空列表（chat 触发 retrieval_empty 降级）；
    - 命中且 embedding != offline → 用当前向量模型（本地 LM Studio 或硅基流动 BAAI/bge-m3）
      的余弦相似度重排；调用失败则回退词法排序（留痕，不静默）。

    单路（pool=None）走 P5F 的轻量门禁：`_gate_hit` 只判定命中，命中后用
    `_load_light_chunks` 拉候选，正文在候选落定时回捞；多路时上游已加载全池，
    这里直接补词法分，避免二次查库。
    """
    terms = _lexical_terms(question)
    emb = settings.effective_embedding(cfg)
    use_vector = emb["kind"] != "offline"
    if pool is None:
        # 单路：沿用 P5F 的轻量门禁——只判定「有没有命中」，不拉全池正文。
        # 命中即把候选放宽到全池，排序交给向量；零命中返回空，保留 retrieval_empty 语义。
        if not terms:
            return [], "lexical", None
        if use_vector:
            if not _gate_hit(terms, scope):
                return [], "lexical", None
            candidates = _load_light_chunks(scope)
        else:
            # 没有向量时只能按词法排序，这时才需要逐条分数
            candidates = _load_ready_chunks(terms, scope)
    else:
        # 多路：上游已加载全池（带正文），这里只补词法分并挑候选。
        # 词法只负责「全放 / 全拦」，命中后候选放宽到全池，排序交给向量。
        gated: list[dict] = []
        if terms:
            for c in pool:
                tl = (c["text"] or "").lower()
                c["_lex_score"] = sum(1 for t in terms if t in tl)
            gated = [c for c in pool if c["_lex_score"] > 0]
        candidates = pool if (gated and use_vector) else gated

    mode = "lexical"
    fallback_reason = None
    if candidates and emb["kind"] != "offline":
        try:
            candidates, backend_note = _semantic_rank(question, candidates, cfg)
            mode = f"hybrid: lexical_gate + {backend_note}"
        except Exception as e:
            fallback_reason = f"embedding_unavailable:{type(e).__name__}"
            candidates.sort(key=lambda x: x.get("_lex_score", 0), reverse=True)
            for c in candidates:
                c["score"] = c.get("_lex_score", 0)
            mode = "lexical(fallback)"
    else:
        candidates.sort(key=lambda x: x.get("_lex_score", 0), reverse=True)
        for c in candidates:
            c["score"] = c.get("_lex_score", 0)

    return candidates, mode, fallback_reason


# 每一路最多取前 50 名进融合：融合用的是名次，第 200 名的倒数贡献没有意义。
FUSION_POOL = 50
# 融合权重：向量是「语义相似」的直接证据，图谱/Wiki 是扩展线索，只能做辅助。
# 三者都从同一批分块派生，权重不拉开就会出现「双路无关文档压掉向量第一名」。
ROUTE_WEIGHTS = {"vector": 1.0, "graph": 0.35, "wiki": 0.35}
# 多路 + 重排时先留 3 倍候选给重排挑；没有重排就不留，否则多出来的会直接漏到结果里。
MULTI_ROUTE_RERANK_POOL = 3


def _fuse(route_hits: dict[str, list[tuple[str, float]]]) -> list[dict]:
    """多路融合：**向量定主序，图谱 / Wiki 只补召回**。

    为什么不是纯 RRF：图谱与 Wiki 都从同一批分块派生，命中同一批高频词文档是常态。
    旧实现「多路命中优先 + 等权 RRF」实测把向量第一名压出 top3：
    钢筋验收单（cos 0.692）、深基坑方案（0.581）、安全检查记录（0.695）
    都被「备件管理 / troubleshooting / 项目全景设计」这类双路文档挤掉，
    而这三题的正确文档恰好都是向量第 1 名。

    现在的口径：
      1. 向量命中的分块按向量名次排在前面，图谱/Wiki 不给它们换位；
      2. 只有向量没召回的分块，才由图谱/Wiki 按加权 RRF 补在后面；
      3. 没有向量路（显式只开 graph/wiki）时，退化为纯加权 RRF。

    重排（rerank）仍可在这一步之后真正改顺序，它才是「换位」的合法入口。
    返回项带 routes / rrf / scores，供调试页解释「这条为什么排在这」。
    """
    by: dict[str, dict] = {}
    for route in ("vector", "graph", "wiki"):
        ranked = sorted(route_hits.get(route) or [], key=lambda x: (-x[1], x[0]))
        w = ROUTE_WEIGHTS[route]
        for rank, (chunk_id, score) in enumerate(ranked[:FUSION_POOL], 1):
            e = by.setdefault(chunk_id, {"chunk_id": chunk_id, "routes": [], "rrf": 0.0, "scores": {}})
            e["routes"].append(route)
            e["rrf"] += w / (60 + rank)
            e["scores"][route] = score
    for e in by.values():
        e["rrf"] += 0.004 * (len(e["routes"]) - 1)

    vector_ids = [cid for cid, _ in (route_hits.get("vector") or [])]
    pos = {cid: i for i, cid in enumerate(vector_ids)}
    has_vector = bool(vector_ids)
    return sorted(by.values(), key=lambda e: (
        0 if e["chunk_id"] in pos else 1,       # 先向量命中的
        pos.get(e["chunk_id"], 0),              # 向量内部保持原名次
        -e["rrf"],                              # 其余按加权 RRF
        e["chunk_id"],
    )) if has_vector else sorted(
        by.values(), key=lambda e: (-e["rrf"], -len(e["routes"]), e["chunk_id"]))


def _verified(route_cands: list[dict], by_id: dict[str, dict], report: dict) -> list[tuple[str, float]]:
    """图谱 / Wiki 给的候选回到 PG 复核：分块还在、文档仍 ready 才算数；同文只留一条。

    图和 Wiki 里的 chunk_id 是构建时写进去的，之后文档可能被删、被重新分析。
    这一步是「PG 是真值」在检索侧的落点。演示库里重复文档很多，
    同文不去重的话同一路会被同一份内容刷满名额。
    """
    out, seen_text = [], set()
    for c in route_cands:
        chunk = by_id.get(c["chunk_id"])
        if chunk is None:
            report["dropped_missing_in_pg"] = report.get("dropped_missing_in_pg", 0) + 1
            continue
        if chunk["text"] in seen_text:
            report["deduped_same_text"] = report.get("deduped_same_text", 0) + 1
            continue
        seen_text.add(chunk["text"])
        out.append((c["chunk_id"], float(c.get("score") or 0.0)))
    return out


def _align_same_text(route_hits: dict[str, list[tuple[str, float]]], by_id: dict[str, dict]) -> None:
    """图谱 / Wiki 命中的分块按**正文**归并到同一个代表分块上（不动向量那一路）。

    为什么要对齐：演示库里同一份手册传过很多遍。图谱命中的是副本 X、Wiki 的证据指向副本 Y，
    按 chunk_id 比对是两条不同的记录，「双路命中」就认不出来——明明两条独立路径指向同一段话。
    代表优先取向量那一路名次最高的同文分块，这样多路命中落在向量实际返回的那条上；
    向量没返回任何同文分块时，取 id 最小的那条。
    """
    needed = {by_id[cid]["text"] for route in ("graph", "wiki")
              for cid, _ in route_hits.get(route) or []}
    if not needed:
        return
    groups: dict[str, list[str]] = {}
    for cid, chunk in by_id.items():
        if chunk["text"] in needed:
            groups.setdefault(chunk["text"], []).append(cid)
    vector_rank = {cid: rank for rank, (cid, _) in enumerate(route_hits.get("vector") or [])}
    big = 10 ** 9
    representative = {text: min(ids, key=lambda c: (vector_rank.get(c, big), c))
                      for text, ids in groups.items()}
    for route in ("graph", "wiki"):
        merged, seen = [], set()
        for cid, score in route_hits.get(route) or []:      # 保持本路原有名次顺序
            target = representative[by_id[cid]["text"]]
            if target in seen:
                continue
            seen.add(target)
            merged.append((target, score))
        route_hits[route] = merged


def _invoke_route_fetch(fetch, question: str, cfg: dict, pool: list[dict] | None):
    """调用 graph/wiki 适配函数；兼容测试里只接收 (question, cfg) 两参的 monkeypatch 桩。"""
    try:
        params = inspect.signature(fetch).parameters
    except (TypeError, ValueError):
        params = {}
    if "pool" in params:
        return fetch(question, cfg, pool=pool)
    return fetch(question, cfg)


def _invoke_route_fetch_safe(route: str, fetch, question: str, cfg: dict,
                             pool: list[dict] | None):
    try:
        return _invoke_route_fetch(fetch, question, cfg, pool)
    except Exception as exc:  # noqa: BLE001
        # 「一路出问题只让那一路缺席」是这一层的承诺，不能靠下层永不抛错来保证
        log.warning("kb route %s raised: %s: %s", route, type(exc).__name__, exc)
        return [], {"route": route, "status": "error",
                    "reason": f"{type(exc).__name__}: {str(exc)[:160]}"}


def _multi_route(question: str, cfg: dict, routes: list[str], scope=None):
    """两路及以上：各路出候选 → PG 复核 → 融合。任何一路出问题只让那一路缺席。

    `scope` 只在这里用一次：加载全池时带上权限条件。图谱 / Wiki 那两路给的是 chunk_id，
    复核时要能在池里找到才留（`_verified`）——池已经过滤，无权限的分块自然被丢掉，
    不需要给每一路再写一遍权限判断。

    graph / wiki 跑在线程池里，与主线向量检索（外部 embedding 网络等待）重叠执行；
    由于二者彼此独立且不依赖向量结果，顺序语义与逐路串行完全一致，只省墙钟时间。
    """
    from webapp import kb_routes  # 延迟导入：只开向量时不加载 kgraph / llmwiki

    pool = _load_ready_chunks(scope=scope)
    by_id = {c["chunk_id"]: c for c in pool}
    route_hits: dict[str, list[tuple[str, float]]] = {}
    reports: dict[str, dict] = {}

    mode = fallback_reason = None
    extra_routes = [r for r in ("graph", "wiki") if r in routes]
    executor = None
    futures = {}
    if extra_routes:
        executor = ThreadPoolExecutor(max_workers=len(extra_routes),
                                      thread_name_prefix="kb-route")
        for route in extra_routes:
            fetch = (kb_routes.graph_candidates if route == "graph"
                     else kb_routes.wiki_candidates)
            futures[route] = executor.submit(
                _invoke_route_fetch_safe, route, fetch, question, cfg, pool)
    try:
        if "vector" in routes:
            cands, mode, fallback_reason = _vector_route(question, cfg, pool=pool, scope=scope)
            route_hits["vector"] = [(c["chunk_id"], float(c.get("score") or 0.0)) for c in cands]
            reports["vector"] = {"route": "vector", "status": "ok" if cands else "empty",
                                 "candidates": len(cands), "mode": mode}
        for route in ("graph", "wiki"):
            if route not in routes:
                continue
            if route in futures:
                cands, rep = futures[route].result()
            else:
                fetch = (kb_routes.graph_candidates if route == "graph"
                         else kb_routes.wiki_candidates)
                cands, rep = _invoke_route_fetch_safe(route, fetch, question, cfg, pool)
            route_hits[route] = _verified(cands, by_id, rep)
            reports[route] = rep
    finally:
        if executor is not None:
            executor.shutdown(wait=True)

    _align_same_text(route_hits, by_id)
    fused = _fuse(route_hits)
    for entry in fused:
        c = by_id[entry["chunk_id"]]
        c["_routes"] = entry["routes"]
        c["_fusion"] = round(entry["rrf"], 6)
        if "vector" not in routes:
            # 没有向量分数可展示时，用其它几路里最高的那个分。只用于展示，排序仍看融合名次
            c["score"] = round(max(entry["scores"].values()), 4)
    candidates = [by_id[e["chunk_id"]] for e in fused]
    multi = [e["chunk_id"] for e in fused if len(e["routes"]) > 1]
    fusion_meta = {
        "method": "weighted-rrf(vector 1.0 / graph .35 / wiki .35) + 小比例多路加成",
        "multi_hit_count": len(multi), "multi_hit": multi[:20], "pool": len(fused),
    }
    if "vector" in routes:
        # 自适应重排的判据只看向量路自己的前两名，不能被融合后的顺序带偏。
        # 不走向量时不写这个键：旧调用方对 fusion 结构做精确断言。
        fusion_meta["vector_top"] = [
            (cid, round(float(s), 6)) for cid, s in (route_hits.get("vector") or [])[:2]
        ]
    mode = "fusion(" + "+".join(routes) + ")"
    return candidates, mode, fallback_reason, reports, fusion_meta


def _trace_retrieve_in(q, *a, **kw):
    # 只送问题本身与 top_k；其余参数（含 cfg 这类可能带凭证的 dict）不外发。
    return {"question": tracer.brief(q, 200), "top_k": kw.get("top_k", TOP_K),
            "routes": kw.get("routes")}


def _trace_retrieve_out(hits):
    if isinstance(hits, tuple):
        hits = hits[0]
    return {"hits": len(hits or []),
            "docs": [h.get("filename") or h.get("doc_id") for h in (hits or [])[:5]],
            "top_score": round(float(hits[0].get("score") or 0), 4) if hits else None,
            "top_text": tracer.brief(hits[0].get("text") if hits else "", 120)}


@tracer.traced("retriever", "rag.retrieve",
               inputs=_trace_retrieve_in, outputs=_trace_retrieve_out)
def retrieve(question: str, top_k: int | None = None, with_meta: bool = False,
             rerank_depth: int | None = None,
             routes: list[str] | None = None,
             timings: dict | None = None,
             scope=None):
    """检索：**各路召回 → （多路时）融合 → 可选 rerank → 可选新鲜度重排**。

    - 只开向量（默认）：轻量词法门禁 → 向量排序，与 P5F v1.3.4 的路径一致；
    - 多路：每路各自出候选，PG 复核后按「多路命中优先 + RRF」融合；
    - rerank 可选 off / llm / external；不可用时优雅跳过并标注；
    - 三路全关：返回空（`retrieval_mode=off`），不静默退回某一路。

    `rerank_depth` 是送进 rerank 的候选数（默认 20）：只截 top_k 再重排，
    重排只能在最终几条里换顺序；传大于 top_k 才能让重排真正影响入选。
    `routes` 是可选显式指定（给 MCP 工具端点这类调用方用）：None 仍走配置开关，
    传列表则只跑列表里的路，且非法值一律过滤掉；`[]` 表示全关。默认参数行为不变。

    `timings` 是可选出参：传入一个 dict 就会填上 `recall` / `rerank` / `post`
    三段毫秒数。不传则读 `capture_timings()` 设的 ContextVar；两者都没有就一行不写、
    不做任何额外计时——默认路径零成本。
    分段粒度选粗不选细：embed / 查库 / 打分在 `recall` 里是串行的，
    再往下切得到的数字会随实现细节漂，不适合当回归基线。

    `scope` 是部门权限（`perm.Scope`）。**不传就是不过滤**，只有脚本、评测与内部调用能这么干；
    HTTP 入口一律由 `perm.scope_for(user)` 传入。权限不是"生成完再筛"，而是候选池 SQL 的
    WHERE 条件——排序、重排、融合都发生在过滤之后，名次不会被"删掉的候选"扭曲。
    """
    cfg = settings.get_all()
    sink = timings if timings is not None else _TIMINGS_SINK.get()
    _t = [time.perf_counter()]

    # 检索档位：默认参数交给「当前生效 LLM」的档案决定，显式传参仍然优先。
    # 云端档 5/20，本地 A3B 档 4/12 —— 后者是因为本地 8 tok/s，
    # 20 条候选送硅基流动重排 + 3k 上下文会把首字拖到几十秒。
    prof = settings.effective_profile(cfg)
    top_k = int(top_k if top_k is not None else prof["top_k"])
    if rerank_depth is None:
        rerank_depth = int(prof["rerank_depth"])
    # 多跳上限取「配置值」与「档案值」的较小者：用户选了更严的就听用户的，
    # 但本地小模型不会被配置里的 2 跳带到 8 tok/s 跑不动的地步。
    try:
        hops_cfg = int(cfg.get("rag_graph_hops", "2"))
    except (TypeError, ValueError):
        hops_cfg = 2
    cfg = {**cfg, "rag_graph_hops": str(min(hops_cfg, int(prof["graph_hops"])))}

    def _mark(name: str) -> None:
        if sink is None:
            return
        now = time.perf_counter()
        sink[name] = round((now - _t[0]) * 1000, 1)
        _t[0] = now

    emb = settings.effective_embedding(cfg)
    if routes is None:
        routes = settings.routes_on(cfg)
    else:
        # 参数来自外部调用方：白名单过滤，防止注入未知路由名
        routes = [r for r in routes if r in ("vector", "graph", "wiki")]
    reports: dict[str, dict] = {}
    fusion_meta = None
    if not routes:
        candidates, mode, fallback_reason = [], "off", None
    elif routes == ["vector"]:
        candidates, mode, fallback_reason = _vector_route(question, cfg, scope=scope)
        reports["vector"] = {"route": "vector", "status": "ok" if candidates else "empty",
                             "candidates": len(candidates), "mode": mode}
    else:
        candidates, mode, fallback_reason, reports, fusion_meta = _multi_route(question, cfg, routes, scope=scope)
    _mark("recall")

    # rerank 候选池：单路按 rerank_depth 放宽；多路且开了重排再多留几倍给重排挑。
    depth = max(top_k, int(rerank_depth or top_k))
    widen = MULTI_ROUTE_RERANK_POOL if (fusion_meta and prof["rerank_provider"] != "off") else 1
    hits = candidates[:max(depth, top_k * widen)]
    _attach_texts(hits)  # 单路轻量候选不带正文，rerank 与输出都要

    rerank_note = "off"
    # 归属由档案判定：本地 LLM 档即使配置写了 rerank=llm，也强制回落硅基流动
    rp = prof["rerank_provider"]
    scores = None
    # 自适应重排：判定在 rerank 之前做，命中则整段外部调用归零（见 _adaptive_skip_reason）
    # 多路时融合顺序不代表向量名次，自适应判据改看向量路自己的前两名
    vector_top = (fusion_meta or {}).get("vector_top")
    skip_why = _adaptive_skip_reason(hits, vector_top) if rp != "off" else None
    if skip_why:
        rerank_note = "skipped:" + skip_why
        rp = "off"
    if hits and rp != "off":
        docs = [h["text"] for h in hits]
        if rp == "llm":
            scores = providers.rerank_with_llm(question, docs, providers.get_llm(cfg))
            if scores is None:
                rerank_note = "llm_unavailable(skipped)"
        else:  # external：Cohere 风格 /rerank（硅基流动 / Jina / TEI）
            scores = providers.rerank(
                cfg.get("external_rerank_base_url", ""),
                cfg.get("external_rerank_model", ""),
                question, docs, os.environ.get("RERANK_API_KEY", ""),
            )
            if scores is None:
                rerank_note = "external_unavailable(skipped)"
        if scores is not None:
            for h, s in zip(hits, scores):
                h["_rerank"] = s
            hits.sort(key=lambda x: x.get("_rerank", 0), reverse=True)
            for h in hits:
                h["score"] = round(h.get("_rerank", 0), 4)
            rerank_note = "applied:" + rp
    _mark("rerank")

    # 候选池可能因 rerank_depth / 多路放宽过；最终一律只留 top_k，
    # 否则重排不可用时放宽的候选会原样漏到结果里，返回条数比 top_k 还多。
    if len(hits) > top_k:
        hits = hits[:top_k]

    hits, freshness_meta = _apply_freshness(hits)
    out = []
    for c in hits:
        out.append({
            "doc_title": c["title"], "text": c["text"],
            "score": c.get("score", c.get("_lex_score", 0)),
            "chunk_id": c["chunk_id"], "doc_id": c["doc_id"], "idx": c["idx"],
            "snippet": (c["text"] or "").strip().replace("\n", " ")[:180],
            "retrieval_mode": mode, "rerank": rerank_note,
            "freshness": c.get("freshness"),
            "effective_score": c.get("effective_score"),
            # 新增字段（纯增量）：这条命中来自哪几路、融合分。只开向量时恒为 ["vector"]。
            "routes": c.get("_routes") or ["vector"],
            "fusion_score": c.get("_fusion"),
        })
    meta = {
        "retrieval_mode": mode,
        "fallback_reason": fallback_reason,
        "rerank": rerank_note,
        "rerank_depth": depth,
        "embedding_model": emb["name"],
        "freshness": freshness_meta,
        # 新增（纯增量）：每一路的报告（状态 / 候选数 / 耗时 / 失败原因）与融合摘要
        "routes": reports,
        "fusion": fusion_meta,
        # 本次检索用的档位与版本：页面上要能回答「这条答案是哪套参数读出来的」
        "profile": prof["key"],
        "profile_label": prof["label"],
        "params_version": prof["params_version"],
        "top_k": top_k,
        # 配置写 rerank=llm 但当前是本地模型时，这里为 True：重排已回落硅基流动
        "rerank_forced": prof.get("rerank_forced", False),
        "rerank_model": prof.get("rerank_model"),
    }
    if routes is not None and not routes:
        meta["note"] = "routes=[] 显式关闭全部检索路，返回空结果"
    _mark("post")
    return (out, meta) if with_meta else out


def search_debug(question: str, top_k: int = TOP_K, scope=None) -> dict:
    """检索调试页：把「召回门禁 → 向量排序 → rerank/降级」摊开给人看。

    `scope` 一并传给计数：调试页显示的「可检索分块数」必须是**这个人**的池子大小，
    否则页面说 3221 条可检索、实际只搜到 400 条，排障会往错的方向查。
    """
    terms = sorted(_lexical_terms(question))
    gate, gate_params = _scope_and(scope)
    conn = db.get_conn()
    try:
        eligible = conn.execute(
            "SELECT COUNT(*) AS c FROM chunks c JOIN documents d ON d.id=c.doc_id "
            "WHERE d.status='ready'" + gate, gate_params,
        ).fetchone()["c"]
        total = conn.execute("SELECT COUNT(*) AS c FROM chunks").fetchone()["c"]
    finally:
        conn.close()
    hits, meta = retrieve(question, top_k, with_meta=True, scope=scope)
    degraded = len(hits) == 0
    emb_name = settings.effective_embedding()["name"]
    return {
        "question": question,
        "terms": terms,
        "top_k": top_k,
        "indexed_chunks": total,
        "eligible_chunks": eligible,
        "hit_count": len(hits),
        "hits": hits,
        "degraded": degraded,
        "degrade_reason": "retrieval_empty" if degraded else None,
        "permission_filter": "documents.status='ready'（演示切片单库；生产为部门树 + decide() 在召回前过滤）",
        "rerank": meta["rerank"],
        "retrieval_mode": meta["retrieval_mode"],
        "fallback_reason": meta["fallback_reason"],
        "embedding": meta["embedding_model"],
        "generator": providers.get_model_label() + f"（检索：词法门禁 + {emb_name} 排序）",
        # 三路取证：每一路的状态与证据（图谱子图、Wiki 命中页面与门禁结论）
        "routes": meta.get("routes"),
        "fusion": meta.get("fusion"),
    }


def get_model_label() -> str:
    return providers.get_model_label()


def _lexical_terms(text: str) -> set[str]:
    """词法检索的「分词」：英文/数字整词 + 中文相邻二元组。

    演示级方案——真实系统换 Milvus 语义向量后本函数不再用于召回打分。
    中文无空格分词，若整句作为一个 token 会完全匹配不到子串，故拆成字符二元组，
    使「配网」这类短语可被相邻命中（见 chat 检索为空 → 拒答的边界判定）。
    """
    text = (text or "").lower()
    terms: set[str] = set()
    for m in re.findall(r"[a-z0-9]+", text):
        if len(m) > 1:
            terms.add(m)
    cjk = re.findall(r"[一-鿿]", text)
    if len(cjk) == 1:
        terms.add(cjk[0])
    for i in range(len(cjk) - 1):
        terms.add(cjk[i] + cjk[i + 1])
    return terms


def _tokenize(text: str) -> list[str]:
    return re.findall(r"[\u4e00-\u9fff]|[A-Za-z0-9]+|\s+|[^\s]", text)


def _gen_state(a, kw):
    """取流式生成的 `state`。

    踩过的坑：`stream_answer(question, retrieved, resume_from, state)` 里 state 是
    **第 4 个位置参数**，而这里曾经写死取 `a[2]`——拿到的是 `resume_from` 这个整数，
    `or {}` 之后永远是空字典，于是 token 一直没上报、Langfuse 的 token 列常年为空，
    但问答本身完全正常，没人发现。所以按「关键字优先、再按类型在位置参数里找」取，
    不写死下标。
    """
    st = kw.get("state")
    if isinstance(st, dict):
        return st
    for arg in a:
        if isinstance(arg, dict) and ("usage" in arg or "degraded" in arg):
            return arg
    return {}


def _llm_gen_outputs(n, a, kw):
    """流式生成的观测出口：token 数、降级状态与缓存命中。

    缓存命中是这里最值得看的一项——它决定这次调用贵不贵。
    """
    st = _gen_state(a, kw)
    usage = st.get("usage") or {}
    return {
        "tokens": n,
        "degraded": st.get("degraded"),
        "degrade_reason": st.get("degrade_reason"),
        "prompt_tokens": usage.get("prompt_tokens"),
        "cache_hit_tokens": usage.get("cached_tokens"),
        "cache_hit_rate": usage.get("cache_hit_rate"),
        "cost": st.get("cost"),
    }


def _llm_gen_usage(n, a, kw):
    """Langfuse 的 usage_details：命中缓存的输入必须单列。

    只报 `input` 会把命中部分按全价计，成本虚高 50 倍；
    只报 `total` 则拆不出输入输出，UI 的成本分项是空的。
    """
    st = _gen_state(a, kw)
    usage = st.get("usage") or {}
    if not usage.get("prompt_tokens") and not usage.get("completion_tokens"):
        return None
    return pricing.estimate(
        usage.get("prompt_tokens") or 0,
        usage.get("cached_tokens") or 0,
        usage.get("completion_tokens") or 0,
        free=_local_llm_active(),
    )["usage"]


def _llm_gen_cost(n, a, kw):
    """Langfuse 的 cost_details：金额在这里算准，别指望服务端按价目表推。

    峰谷分时与缓存命中折价都发生在这一层（见 pricing.py），
    并且把结果写回 `state["cost"]`，供落库与日志复用，避免同一笔钱算两遍不一致。
    """
    st = _gen_state(a, kw)
    usage = st.get("usage") or {}
    if not usage.get("prompt_tokens") and not usage.get("completion_tokens"):
        return None
    if not pricing.enabled():
        return None
    est = pricing.estimate(
        usage.get("prompt_tokens") or 0,
        usage.get("cached_tokens") or 0,
        usage.get("completion_tokens") or 0,
        free=_local_llm_active(),
    )
    st["cost"] = {
        "total": round(est["cost"]["total"], 8),      # 人民币，业务口径
        "usd": round(est["cost_usd"]["total"], 8),    # 报给 Langfuse 的口径
        "currency": est["currency"],
        "peak": est["peak"],
        "unit_prices": est["unit_prices"],
        # 本地模型：token 照报，金额为 0，页面上不能假装花了钱
        "note": "本地推理（LM Studio），按 0 计" if _local_llm_active() else "",
    }
    # 上报美元：Langfuse 的成本列符号固定是 $，报元会被读成美元
    return est["cost_usd"]


@tracer.traced_gen(
    "generation", "llm.stream_answer",
    # 只记模型名与送进去的片段数，不记 prompt 正文
    inputs=lambda q, *a, **kw: {"retrieved": len(a[0]) if a else 0},
    model=lambda *a, **kw: get_model_label(),
    outputs=_llm_gen_outputs,
    usage=_llm_gen_usage,
    cost=_llm_gen_cost,
)
def stream_answer(question: str, retrieved: list[dict], resume_from: int = 0,
                  state: dict | None = None, history: list[dict] | None = None):
    """生成器：逐 token 产出，支持断线重放（resume_from 跳过已发 token）。

    - 检索为空 → 永远用离线诚实话术（不调真实模型，避免编造），degraded=retrieval_empty；
    - 检索命中 → 交给当前 LLM 提供者流式生成（离线占位或真实 DeepSeek）；
    - 真实模型抛错（429 限流 / 超时 / 5xx）→ 优雅降级为离线拼接回答，
      不中断 SSE 流，degraded=model_error；state 回传最终降级状态供落库与 done 事件使用。

    `history` 是最近几轮对话（role/content），只用于理解「它 / 那个 / 刚才」这类指代，
    在 prompt 里明确标注「不是知识依据」。注意它**不参与检索**——
    检索用的问句已经在 conversational.condense() 里改写过了。
    """
    if state is None:
        state = {}
    if not retrieved:
        provider = providers.OfflineLLMProvider()
        degraded, reason = True, "retrieval_empty"
    else:
        provider = providers.get_llm()
        degraded, reason = False, None
    state["degraded"] = degraded
    state["degrade_reason"] = reason
    # 用量出参：同一个 dict 直接挂进 state，provider 边流边写，
    # 结束后 state["usage"] 里就是这次调用的真实 token 与缓存命中，不用额外回传。
    usage_sink = state.setdefault("usage", {})
    # 参考内容预算的出参：同理会把「这次实际给模型看了多少字符、裁了几条」写回 state
    fit_meta = state.setdefault("context_fit", {})
    emitted = 0
    try:
        for i, tok in enumerate(provider.stream(question, retrieved,
                                                usage_sink=usage_sink,
                                                fit_meta=fit_meta,
                                                history=history)):
            if i < resume_from:
                continue
            emitted += 1
            yield {
                "index": i,
                "token": tok,
                "degraded": degraded,
                "degrade_reason": reason,
                "retrieved": len(retrieved),
            }
    except Exception as exc:
        # 模型服务不可用：降级为离线拼接回答（仍基于已检索片段），不丢弃本次问答
        if emitted > 0:
            # 已经吐出正文了：只在尾部标记中断，绝不把降级文案拼到真答案后面
            state["degraded"] = True
            state["degrade_reason"] = "stream_interrupted"
            return
        # 额度耗尽与普通报错要分开：前者重试无用，提示也不同
        is_quota = "quota_exceeded" in str(exc).lower()
        state["degraded"] = True
        state["degrade_reason"] = "quota_exceeded" if is_quota else "model_error"
        offline_answer, _, _ = providers._offline_answer(question, retrieved)
        head = ("（当前模型额度已用尽，未自动重试，已降级为本地拼接回答。知识库内容仍基于检索片段：）\n"
                if is_quota else
                "（模型服务暂时不可用或触发限流，已自动降级为本地拼接回答。知识库内容仍基于检索片段：）\n")
        fallback = head + offline_answer
        for i, tok in enumerate(_tokenize(fallback)):
            if i < resume_from:
                continue
            yield {
                "index": i,
                "token": tok,
                "degraded": True,
                "degrade_reason": state["degrade_reason"],
                "retrieved": len(retrieved),
            }
        return

    # 模型正常收尾却一个正文 token 都没给（典型：推理模型只输出 reasoning_content，
    # 或 max_tokens 被推理过程吃光）。此前会静默返回空白回答，这里按「空输出」降级，
    # 仍用检索片段兜底，保证用户不会看到空气泡。
    if emitted == 0 and resume_from == 0:
        state["degraded"] = True
        state["degrade_reason"] = "empty_model_output"
        offline_answer, _, _ = providers._offline_answer(question, retrieved)
        fallback = (
            "（当前模型未返回正文，可能只输出了推理过程；已自动降级为本地拼接回答。"
            "知识库内容仍基于检索片段：）\n" + offline_answer
        )
        for i, tok in enumerate(_tokenize(fallback)):
            yield {
                "index": i,
                "token": tok,
                "degraded": True,
                "degrade_reason": "empty_model_output",
                "retrieved": len(retrieved),
            }


def files_for(doc_id: str, filename: str) -> Path:
    return UPLOAD_DIR / f"{doc_id}_{filename}"
