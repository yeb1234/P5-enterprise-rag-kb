"""流式问答路由（SSE）。

降级与恢复设计（设计说明）：
- 检索为空 → 占位生成器返回降级话术（degraded=true），前端提示“未命中知识库”；
- 全程 SSE 注释心跳（: ping）保活，客户端断开由 request.is_disconnected() 检测；
- 断线后客户端带 resume_from 重连，服务端跳过已发 token 续传（断线恢复），不重复落库。
"""
from __future__ import annotations

import asyncio
import contextvars
import json
import threading
import time

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse

from guardrails import RULE_VERSION, default as guard_default
from webapp import conversational, db, perf, perm, rag, security, settings, tracer
from webapp.deps import get_current_user
from webapp.schemas import ChatIn

router = APIRouter(prefix="/api/chat", tags=["chat"])


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _source_dict(h: dict) -> dict:
    """把 retrieve 命中的分块整理成可序列化、可持久化的来源记录。"""
    return {
        "doc_id": h.get("doc_id"),
        "doc_title": h.get("doc_title"),
        "chunk_id": h.get("chunk_id"),
        "idx": h.get("idx"),
        "score": h.get("score"),
        "snippet": h.get("snippet"),
        "retrieval_mode": h.get("retrieval_mode"),
        "rerank": h.get("rerank"),
        "text": h.get("text"),
        # 新鲜度治理开启时带上（关闭时为 None），供来源卡片与 meta 事件展示
        "freshness": h.get("freshness"),
        "effective_score": h.get("effective_score"),
    }


def _row_to_source(r) -> dict:
    return {
        "doc_id": r["doc_id"], "doc_title": r["doc_title"], "chunk_id": r["chunk_id"],
        "idx": r["chunk_idx"], "score": r["score"], "snippet": r["snippet"],
        "retrieval_mode": r["retrieval_mode"], "rerank": r["rerank"], "text": r["chunk_text"],
    }


@router.post("/stream")
async def chat_stream(
    body: ChatIn, request: Request, user: dict = Depends(get_current_user)
):
    # 配额隔离：进模型前先查预算（用户级优先，回退全局）。
    # policy=block 且本人已超额 → 结构化拒绝，绝不在超支情况下静默继续消耗额度；
    # 用户 A 超支不影响用户 B（各自按 usage_events.user_id 聚合）。
    from webapp import observability as obs

    budget = await asyncio.to_thread(
        obs.check_budget, actor=user["username"], role=user["role"],
        user_id=user["id"])
    if not budget["allowed"]:
        # 结构化拒绝 + 审计留痕：不在超支时静默继续消耗额度。
        # 流式端点用 SSE **首个 error 事件**告知（前端本就按 event 解析，比裸 JSON 更契合），
        # 同时写审计台账，便于事后追责与成本核对。
        tid = security.new_id()[:16]
        await asyncio.to_thread(
            db.log_action, user["username"], user["role"], "budget_block", f"chat/{tid}",
            f"scope={budget['scope']} spend={budget['spend_cny']} "
            f"limit={budget['limit_cny']} policy={budget['policy']}")
        blocked = {
            "ok": False,
            "reason": "budget_exceeded",
            "trace_id": tid,
            "budget": {
                "scope": budget["scope"],
                "overridden": budget["overridden"],
                "spend_cny": budget["spend_cny"],
                "limit_cny": budget["limit_cny"],
                "remaining_cny": budget["remaining_cny"],
                "policy": budget["policy"],
            },
        }

        async def _blocked_gen():
            yield _sse("error", blocked)

        return StreamingResponse(
            _blocked_gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no",
                     "Connection": "keep-alive"},
        )
    conv_id = body.conversation_id or security.new_id()
    g = guard_default()

    # 埋点用的统计出口：_body 内部产生，gen 收尾时统一写进 observation。
    # 不放正文（默认 LANGFUSE_PAYLOADS=0），只留计数与降级状态。
    trace_out: dict = {}
    # _body 里现算、gen 的 finally 里要读的东西（state / retrieved / sources）。
    # 为什么挪进 _body：v4 的 trace 是「一组 observation」，列表和详情页的
    # Input/Output 取的是**逻辑根 observation**。检索若在请求函数里先跑，
    # rag.retrieve 就会因为没有父 span 而抢先成为根，trace 抬头变成「检索请求/命中片段」，
    # 问答本身的内容反而沉到子节点。放进 chat.stream 的上下文后根才归位。
    ctx_box: dict = {}

    async def _body():
        # 分段计时：从进函数第一行开始算，所以 total 是用户真正等的那个数
        # （含历史加载、检索、生成、落库），stages 只解释它花在哪。
        timer = perf.StageTimer("chat")
        # 权限装配要查两次库（部门树 + 授权），同样丢线程池，避免卡住事件循环
        chat_scope = await asyncio.to_thread(perm.scope_for, user)
        # 检索内部分段（recall / rerank / post），由 rag.retrieve 填，这里只负责带出去
        r_timings: dict = {}
        # 当前生效档案：决定要不要跑问句改写、meta 里标什么版本
        prof = await asyncio.to_thread(settings.effective_profile)
        # 断线续传时这一轮早已落库、也早已检索过，不必重新加载历史再改写一遍
        history = ([] if body.resume_from > 0
                   else await asyncio.to_thread(_load_history, conv_id, user["id"]))

        # 先用原问题检索。多数追问靠词法+向量也能兜住（「那个鼠标」往往还是命中鼠标手册），
        # 把改写挡在检索前面，等于让每一句追问都多等几秒换一个未必更好的结果。
        # 所以改写是「检索兜不住时的补丁」，只在命中不足时才动用。
        #
        # 检索是同步的（查库 + 向量打分），必须丢进线程池：直接在协程里调会阻塞事件循环，
        # 单副本下所有并发请求串行排队——压测里表现为「并发 1→8，p95 从 200ms 涨到 800ms」。
        with timer.stage("retrieve"):
            with rag.capture_timings(r_timings):
                # 权限在检索入口就带上：候选池 SQL 已按部门收窄，
                # 后面喂给模型的分块不存在"先召回再打码"的窗口
                retrieved = await asyncio.to_thread(rag.retrieve, body.question, scope=chat_scope)
        ask_query = body.question
        rw_mode, rw_note = "skip", f"原问题检索命中 {len(retrieved)} 条，未改写"

        if (prof.get("rewrite") != "off"
                and len(retrieved) < conversational.REWRITE_TRIGGER
                and conversational.needs_context(body.question, history)):
            cand, mode, note = conversational.condense(body.question, history)
            if cand and cand != body.question:
                with timer.stage("retrieve_rewrite"):
                    retried = await asyncio.to_thread(rag.retrieve, cand, scope=chat_scope)
                # 只有改写真的多捞到东西才采用：改坏了要能退回原结果，
                # 不能让一次糟糕的改写把本来能答的问题改没。
                if len(retried) > len(retrieved):
                    retrieved, ask_query = retried, cand
                    rw_mode, rw_note = mode, note
                else:
                    rw_mode = "skip"
                    rw_note = f"改写后未多命中（{len(retried)} 条），保留原检索"
            else:
                rw_mode, rw_note = mode, note

        ctx_box["rewrite"] = {"mode": rw_mode, "note": rw_note,
                              "original": body.question, "query": ask_query}
        degraded = len(retrieved) == 0
        degrade_reason = "retrieval_empty" if degraded else None
        state = {"degraded": degraded, "degrade_reason": degrade_reason}
        ctx_box.update(retrieved=retrieved, state=state)

        # 进模型前出口（GATE_CONTEXT）：问题与检索片段在送进 LLM / 落库之前统一脱敏。
        q_result = g.context(body.question or "")
        safe_question = q_result.text
        sources_raw = [_source_dict(h) for h in retrieved]
        sources, src_report = g.sources(sources_raw)

        def _record_safety():
            db.record_safety_event(q_result, f"chat:{conv_id[:8]}")
            for r in src_report.results:
                db.record_safety_event(r, f"chat:{conv_id[:8]}")

        await asyncio.to_thread(_record_safety)
        # sources 的字段与 _source_dict 完全同构，直接作为送进模型的上下文，
        # 保证「来源卡片 / chat_sources / 模型输入」读到的是同一份脱敏文本。
        safe_hits = sources
        ctx_box.update(sources=sources, degraded=degraded, degrade_reason=degrade_reason)

        yield _sse(
            "meta",
            {
                "conversation_id": conv_id,
                "model": rag.get_model_label(),
                # 参数/提示词版本：页面上要能回答「这条答案是哪套策略读出来的」。
                # params_version 随任何一个数字变化而变，prompt_version 取库里 active 版本。
                "profile": prof["key"],
                "profile_label": prof["label"],
                "params_version": prof["params_version"],
                "prompt_key": prof["prompt_key"],
                "prompt_version": prof["prompt_version"],
                "top_k": prof["top_k"],
                "rerank": prof["rerank_provider"],
                "rerank_model": prof["rerank_model"],
                "rerank_forced": prof["rerank_forced"],
                "retrieved": len(retrieved),
                "sources": sources,
                "degraded": degraded,
                "degrade_reason": degrade_reason,
                "resume_from": body.resume_from,
                # 指代消解结果：让用户能看见「系统把你的话理解成了什么」。
                # 改错了用户能立刻发现并纠正，比藏在日志里强。
                "rewrite": {
                    "mode": rw_mode,
                    "note": rw_note,
                    "original": body.question,
                    "query": ask_query,
                },
            },
        )
        full: list[str] = []
        # 输出前出口（GATE_OUTPUT）：逐 token 过流式闸，跨 chunk 的标识符整串扣住。
        # 刻意保持「一个原始 token 对应一个 SSE 包」、index 仍用原始索引，
        # 否则断线续传 resume_from 的连续性契约会被打乱；被扣住的尾部由 done.tail 补齐。
        sr = g.stream()
        alive = True
        first_token_ms: float | None = None
        gen_t0 = time.perf_counter()
        # 上游 LLM 是同步 http.client 流：直接在 async 生成器里迭代会卡死事件循环
        # （一个 token 一次 readline，首字等待期间同 worker 的静态/API 全部排队）。
        # 这里用线程跑同步迭代，再经 asyncio.Queue 桥接回事件循环，保持逐 token SSE
        # 与断线续传语义完全不变。
        stream_q: asyncio.Queue = asyncio.Queue()
        cancel_evt = threading.Event()
        loop = asyncio.get_running_loop()

        def _enqueue(kind: str, payload) -> None:
            try:
                stream_q.put_nowait((kind, payload))
            except Exception:
                pass

        def _produce() -> None:
            it = None
            try:
                it = rag.stream_answer(safe_question, safe_hits, body.resume_from, state,
                                       history=history)
                for item in it:
                    if cancel_evt.is_set():
                        break
                    try:
                        loop.call_soon_threadsafe(_enqueue, "item", item)
                    except RuntimeError:
                        break
                if not cancel_evt.is_set():
                    try:
                        loop.call_soon_threadsafe(_enqueue, "done", None)
                    except RuntimeError:
                        pass
            except BaseException as exc:  # noqa: BLE001 - 原样抛回事件循环侧处理
                if not cancel_evt.is_set():
                    try:
                        loop.call_soon_threadsafe(_enqueue, "error", exc)
                    except RuntimeError:
                        pass
            finally:
                if it is not None:
                    try:
                        it.close()
                    except Exception:
                        pass

        threading.Thread(target=contextvars.copy_context().run, args=(_produce,),
                         daemon=True, name=f"chat-stream-{conv_id[:8]}").start()
        last_index = -1
        token_seq = 0
        try:
            while True:
                kind, payload = await stream_q.get()
                if kind == "error":
                    raise payload
                if kind == "done":
                    break
                item = payload
                last_index = item["index"]
                if await request.is_disconnected():
                    alive = False
                    break
                if first_token_ms is None:
                    # 端到端首字：从进请求算到第一个正文 token。用户体感的就是这个数，
                    # 不是「生成阶段耗时」——检索慢一样会让首字晚到。
                    first_token_ms = timer.elapsed_ms()
                safe_token = sr.push(item["token"])
                full.append(safe_token)
                yield (
                    "data: "
                    + json.dumps(
                        {
                            "index": item["index"],
                            "token": safe_token,
                            "degraded": item["degraded"],
                            "degrade_reason": item["degrade_reason"],
                        },
                        ensure_ascii=False,
                    )
                    + "\n\n"
                )
                if token_seq % 40 == 0:
                    yield ": ping\n\n"  # SSE 保活心跳
                token_seq += 1
        finally:
            cancel_evt.set()
            timer.add("generate", (time.perf_counter() - gen_t0) * 1000)
        if first_token_ms is not None:
            # 时刻而非时长：TTFT 与 generate 是同一段时间里的两个刻度，
            # 都算进阶段占比会把总时长重复计算一次。
            timer.point("ttft", first_token_ms)
        tail = sr.flush()
        if tail:
            # 尾部必须补发一个 token 帧，否则「只看 token 流」的客户端会永远差最后
            # 几十个字。踩过（2026-12-15）：脱敏闸为防切半会把尾部 HOLD 个字符扣住，
            # flush 只拼进了 done.answer，token 流里就停在「油滤芯型号为」这种半句，
            # 前端渲染 / 评测脚本 / 第三方集成全部受影响，而库里答案又是完整的——
            # 排查时非常反直觉。index 顺延一位，续传语义不变。
            full.append(tail)
            yield (
                "data: "
                + json.dumps(
                    {
                        "index": last_index + 1,
                        "token": tail,
                        "degraded": state.get("degraded", False),
                        "degrade_reason": state.get("degrade_reason"),
                    },
                    ensure_ascii=False,
                )
                + "\n\n"
            )
        answer = "".join(full)
        trace_out["answer_chars"] = len(answer)
        if sr.by_kind:
            await asyncio.to_thread(
                db.record_safety_counts, "output", sr.by_kind, f"chat:{conv_id[:8]}",
                blocked=sr.blocked, action="mask", rule_version=RULE_VERSION)
        if alive:
            # 流式过程中可能触发 model_error 降级，以 state 的最终值为准
            final_degraded = state["degraded"]
            final_reason = state["degrade_reason"]
            # 供应商回传的真实用量（含缓存命中）；离线兜底时为空字典。
            # 只透出计数，不含正文。
            usage = dict(state.get("usage") or {})
            # 参考内容预算的实况：这次真正给模型看了多少字符、裁了几条。
            context_fit = dict(state.get("context_fit") or {})
            timings = timer.snapshot()
            yield _sse(
                "done",
                {
                    "conversation_id": conv_id,
                    "answer": answer,
                    "tail": tail,
                    "degraded": final_degraded,
                    "degrade_reason": final_reason,
                    "retrieved": len(retrieved),
                    "sources": sources,
                    "safety": sr.summary(),
                    "usage": usage,
                    "context_fit": context_fit,
                    # 预估成本：元、含峰谷与缓存折价。前端不必自己乘单价，
                    # 也不该把「预估」当账单——真实计费以供应商账单为准。
                    "cost": dict(state.get("cost") or {}),
                    # 链路耗时：total 是用户等的墙钟，stages 解释它花在哪。
                    # 前端只在调试面板展示，不进主回答气泡。
                    "timings": timings,
                },
            )
            # 落库 + 审计 + 用量统计合并到一次线程池调用：psycopg 是同步的，
            # 留在事件循环里等于给下一个请求加队；合并也少几次线程上下文切换。
            def _persist_and_account() -> None:
                _persist(conv_id, user["id"], safe_question, answer,
                         final_degraded, sources, body.resume_from)
                # 流正常收尾才落库；断线续传靠 resume_from 避免重复写
                db.log_action(user["username"], user["role"], "chat", conv_id[:8],
                              f"retrieved={len(retrieved)}, sources={len(sources)}, "
                              f"degraded={final_degraded}, reason={final_reason}, "
                              f"cache_hit={usage.get('cached_tokens', 0)}/{usage.get('prompt_tokens', 0)}")
                # 旁路记录 token 用量。拿到真实 usage 就用真实值（estimated=False），
                # 拿不到才按字符估算并标 estimated=True——绝不把估算冒充计费。
                try:
                    from webapp import observability as obs
                    cfg = obs.get_config()["config"]
                    prompt_text = safe_question + "\n" + "\n".join(
                        str(s.get("text") or "") for s in sources)
                    has_real = bool(usage.get("prompt_tokens"))
                    obs.record_usage(
                        project=cfg.get("project", "default"),
                        department_id=cfg.get("department", "default"),
                        user_id=user["id"], call_type="chat", model=rag.get_model_label(),
                        prompt_text=prompt_text, completion_text=answer,
                        prompt_tokens=usage.get("prompt_tokens") if has_real else None,
                        completion_tokens=usage.get("completion_tokens") if has_real else None,
                        cached_tokens=usage.get("cached_tokens") or 0,
                        estimated=not has_real,
                        detail=(f"conv={conv_id[:8]} degraded={final_degraded} "
                                f"cache={usage.get('cached_tokens', 0)}/{usage.get('prompt_tokens', 0)}"))
                except Exception:
                    pass

            with timer.stage("persist"):
                await asyncio.to_thread(_persist_and_account)
            # 汇总视图：单次 timings 只在 done 里，这里的环形缓冲给 /api/system/latency。
            perf.record("chat", timings)
            if r_timings:
                perf.record("retrieve", {
                    "total_ms": round(sum(r_timings.values()), 1),
                    "stages": dict(r_timings),
                })

    async def gen():
        # 顶层 trace：一次问答 = 一条 trace，下面自动挂上 rag.retrieve 等子 observation。
        # 用 finally 收尾：客户端断线时生成器会被 close，这里仍要写回已产出的统计。
        with tracer.span(
            "chat.stream", "chain",
            input={"question": tracer.brief(body.question, 200),
                   "conversation_id": conv_id,
                   "model": rag.get_model_label()},
            # 降级与否要等检索跑完才知道，创建 span 时先不写，收尾时补
            # （v4 append-only，但 update 在 end 之前仍然只改内存里的这一条）。
            # v4 的 trace 抬头就在 root span 上：不给就是列表里的「Unnamed」。
            # 中文标题直接传，SDK 只校验长度（≤200）。
            trace_name=f"chat: {tracer.brief(body.question, 40)}",
        ) as obs:
            try:
                async for chunk in _body():
                    yield chunk
            finally:
                st = ctx_box.get("state") or {}
                cost = st.get("cost") or {}
                usage_now = st.get("usage") or {}
                obs.update(
                    metadata={"degraded": ctx_box.get("degraded"),
                              "degrade_reason": ctx_box.get("degrade_reason")},
                    output={
                        "answer_chars": trace_out.get("answer_chars", 0),
                        "retrieved": len(ctx_box.get("retrieved") or []),
                        "sources": len(ctx_box.get("sources") or []),
                        "degraded": st.get("degraded"),
                        "degrade_reason": st.get("degrade_reason"),
                        "prompt_tokens": usage_now.get("prompt_tokens"),
                        "cache_hit_tokens": usage_now.get("cached_tokens"),
                        "cache_hit_rate": usage_now.get("cache_hit_rate"),
                        # 根 span 只把金额写进 output 供人看，不写 cost_details：
                        # trace 的 totalCost 由子 generation 汇总，根再报一次就是重复计费。
                        "cost": cost.get("total"),
                        "cost_currency": cost.get("currency"),
                        "peak": cost.get("peak"),
                    })

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


def _load_history(conv_id: str, user_id: str, limit: int = 6) -> list[dict]:
    """取本会话最近几轮对话，供指代消解与生成参考。

    - 按 user_id 过滤：conv_id 来自请求体，不校验就等于允许读别人会话的历史；
    - 先倒序取 limit 条再反转，保证拿到的是「最近」而不是「最早」；
    - 任何异常都返回空列表：历史读不到不该让整条问答挂掉，退化成单轮独立问答。
    """
    if not conv_id:
        return []
    try:
        conn = db.get_conn()
        try:
            rows = conn.execute(
                "SELECT role, content FROM chat_logs "
                "WHERE conversation_id=? AND user_id=? "
                "ORDER BY created_at DESC LIMIT ?",
                (conv_id, user_id, limit),
            ).fetchall()
        finally:
            conn.close()
    except Exception:
        return []
    return [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]


def _persist(conv_id: str, user_id: str, question: str, answer: str, degraded: bool,
             sources: list[dict] | None = None, resume_from: int = 0) -> None:
    """落一轮问答。

    幂等靠 `resume_from`：断线续传时 >0，这一轮早就写过，跳过；
    正常收尾时 =0，照写。

    不要再用「该会话里已有 user 消息就跳过」当幂等键——那是按**会话**去重，
    多轮里第二问起全部丢失，历史表里只剩第一轮，
    `_load_history()` 拿不到上文，指代消解也就无从谈起。
    """
    if resume_from > 0:
        return
    conn = db.get_conn()
    try:
        now = _now()
        conn.execute(
            "INSERT INTO chat_logs(id,conversation_id,user_id,role,content,degraded,created_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (security.new_id(), conv_id, user_id, "user", question, False, now),
        )
        assistant_id = security.new_id()
        conn.execute(
            "INSERT INTO chat_logs(id,conversation_id,user_id,role,content,degraded,created_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (assistant_id, conv_id, user_id, "assistant", answer, bool(degraded), now),
        )
        # 溯源落库：把本次回答引用的分块写成 chat_sources，关联助手消息 id
        for i, s in enumerate(sources or []):
            conn.execute(
                "INSERT INTO chat_sources(id,conversation_id,msg_id,seq,doc_id,doc_title,"
                "chunk_id,chunk_idx,snippet,score,retrieval_mode,rerank,chunk_text,created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (security.new_id(), conv_id, assistant_id, i, s.get("doc_id"), s.get("doc_title"),
                 s.get("chunk_id"), s.get("idx"), s.get("snippet"), s.get("score"),
                 s.get("retrieval_mode"), s.get("rerank"), s.get("text"), now),
            )
        conn.commit()
    finally:
        conn.close()


@router.get("/sources")
def chat_sources(conversation_id: str, user: dict = Depends(get_current_user)):
    """按会话取回该次回答引用的全部来源（溯源的真值读取）。"""
    conn = db.get_conn()
    try:
        rows = conn.execute(
            "SELECT * FROM chat_sources WHERE conversation_id=? ORDER BY seq", (conversation_id,)
        ).fetchall()
    finally:
        conn.close()
    return [_row_to_source(r) for r in rows]


@router.get("/conversations")
def chat_conversations(user: dict = Depends(get_current_user)):
    """当前用户的历史会话列表（用于重新打开并追溯来源）。"""
    conn = db.get_conn()
    try:
        rows = conn.execute(
            "SELECT conversation_id, role, content, created_at, user_id FROM chat_logs "
            "WHERE user_id=? ORDER BY conversation_id, created_at", (user["id"],)
        ).fetchall()
        src_rows = conn.execute(
            "SELECT conversation_id, COUNT(*) AS c FROM chat_sources "
            "WHERE conversation_id IN (SELECT DISTINCT conversation_id FROM chat_logs WHERE user_id=?) "
            "GROUP BY conversation_id", (user["id"],)
        ).fetchall()
    finally:
        conn.close()
    has_src = {r["conversation_id"]: r["c"] for r in src_rows}
    groups: dict[str, list] = {}
    for r in rows:
        groups.setdefault(r["conversation_id"], []).append(r)
    out = []
    for cid, msgs in groups.items():
        first_q = next((m["content"] for m in msgs if m["role"] == "user"), "")
        out.append({
            "conversation_id": cid,
            "first_question": first_q,
            "last_at": msgs[-1]["created_at"],
            "msg_count": len(msgs),
            "has_sources": has_src.get(cid, 0) > 0,
        })
    out.sort(key=lambda x: x["last_at"], reverse=True)
    return out


@router.get("/history")
def chat_history(conversation_id: str, user: dict = Depends(get_current_user)):
    """取回某一会话的完整消息与每条助手回答的来源，供前端重新渲染与追溯。"""
    conn = db.get_conn()
    try:
        rows = conn.execute(
            "SELECT id, role, content, degraded, created_at, user_id FROM chat_logs "
            "WHERE conversation_id=? ORDER BY created_at", (conversation_id,)
        ).fetchall()
        if not rows:
            raise HTTPException(status_code=404, detail="会话不存在")
        if rows[0]["user_id"] != user["id"]:
            raise HTTPException(status_code=403, detail="无权查看该会话")
        src_rows = conn.execute(
            "SELECT * FROM chat_sources WHERE conversation_id=? ORDER BY seq", (conversation_id,)
        ).fetchall()
    finally:
        conn.close()
    src_map: dict[str, list] = {}
    for s in src_rows:
        src_map.setdefault(s["msg_id"], []).append(_row_to_source(s))
    messages = []
    for m in rows:
        msg = {
            "role": m["role"],
            "content": m["content"],
            "degraded": bool(m["degraded"]),
            "created_at": m["created_at"],
        }
        if m["role"] == "assistant":
            msg["sources"] = src_map.get(m["id"], [])
        messages.append(msg)
    return {"conversation_id": conversation_id, "messages": messages}
