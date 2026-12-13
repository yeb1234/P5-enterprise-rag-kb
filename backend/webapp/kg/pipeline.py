"""三层生成管线：一次跑完 Ontology → Wiki → Graph，并把过程记进 kg_runs。

## 三层为什么是这个顺序

1. **Ontology 先**：Wiki 要用的关系名、Graph 要用的约束校验，都依赖「这篇是什么类型」。
   先有类型，后两层才有语义可挂。
2. **Wiki 第二**：它只需要标题索引 + 正则，最便宜，且能把「引用了不存在的文档」暴露出来
   （悬空引用是治理信号，不是错误）。
3. **Graph 最后**：实体 df 依赖全量提及，文档间边依赖 df，所以放在最后一轮统一算。

## scope 是什么

`scope="demo"` 只处理 `scope_json->>'kg_demo' = 'true'` 的文档，`all` 处理全部 ready 文档。
演示库里有 100 多份压测夹具（`batch-a.txt` 之类），混进来会把页面塞满噪音，
所以演示语料单独打标、可单独重建、可单独清空。这不是「假数据开关」——
两批都是真实入库的行，只是用途不同。
"""
from __future__ import annotations

import json
import time
import uuid

from . import graph_build, ontology, schema, wiki_links

_WIKI_KIND_LABEL = {
    "cites": "引用",
    "attaches": "附件",
    "supersedes": "替代",
    "responds": "响应",
    "implements": "执行",
}

# 三态校验的文案在这里统一，页面与统计都读这一份，避免两处措辞不一致。
_ONTO_TEXT = {
    "ok": "符合本体约束",
    "unknown": "本体未覆盖该类型组合",
    "violation": "超出本体约束",
}


def _new_run_id() -> str:
    return "run_" + uuid.uuid4().hex[:16]


def _scope_clause(scope: str) -> tuple[str, tuple]:
    if scope == "demo":
        return ("AND d.scope_json->>'kg_demo' = 'true'", ())
    return ("", ())


def load_docs(conn, scope: str = "all") -> list[dict]:
    """取 ready 文档 + 正文 + 目录。正文按分块顺序拼，保持原文顺序。"""
    where, params = _scope_clause(scope)
    rows = conn.execute(
        f"""
        SELECT d.id, d.filename, d.title, d.scope_json, d.chunk_count,
               COALESCE(string_agg(c.text, E'\\n' ORDER BY c.idx), '') AS body
        FROM documents d
        LEFT JOIN chunks c ON c.doc_id = d.id
        WHERE d.status = 'ready' {where}
        GROUP BY d.id
        ORDER BY d.filename
        """,
        params,
    ).fetchall()
    out = []
    for r in rows:
        scope_json = r["scope_json"]
        if isinstance(scope_json, str):
            try:
                scope_json = json.loads(scope_json or "{}")
            except ValueError:
                scope_json = {}
        out.append(
            {
                "id": r["id"],
                "filename": r["filename"] or "",
                "title": r["title"] or "",
                "body": r["body"] or "",
                "chunk_count": r["chunk_count"] or 0,
                "scope": scope_json or {},
            }
        )
    return out


def _folder_of(doc: dict) -> tuple[str, str]:
    """目录归属：文档 scope 里写了就用它，否则按本体 folder_rules 猜。"""
    sc = doc["scope"] if isinstance(doc["scope"], dict) else {}
    folder = (sc.get("folder") or sc.get("dept") or "").strip()
    if folder:
        return folder, "scope"
    return ontology.guess_folder(doc["filename"], doc["title"]), "rule"


def _reset_scope(conn, docs: list[dict]) -> None:
    """重建前清掉这批文档的三层结果。只删自己产出的行，不碰文档本体。"""
    ids = [d["id"] for d in docs]
    if not ids:
        return
    marks = ",".join("?" for _ in ids)
    conn.execute(f"DELETE FROM kg_wiki_links WHERE src_doc_id IN ({marks})", tuple(ids))
    conn.execute(f"DELETE FROM kg_doc_entities WHERE doc_id IN ({marks})", tuple(ids))
    conn.execute(
        f"DELETE FROM kg_doc_relations WHERE src_doc_id IN ({marks}) OR dst_doc_id IN ({marks})",
        tuple(ids) + tuple(ids),
    )
    conn.execute(f"DELETE FROM kg_doc_meta WHERE doc_id IN ({marks})", tuple(ids))


def _purge_orphans(conn) -> int:
    """删掉指向「已经不存在的文档」的三层行。

    为什么必须有：`_reset_scope` 只能按**当前这批 id** 清，文档被删（换语料、删文件）后，
    它的 meta / 关系还留在表里。这些孤儿行一旦被 JOIN 掉看不见，但会让统计虚高——
    实测重复灌语料后，关系表里堆了三倍于真实数量的边，页面数字全对不上。
    文档是唯一事实源，三层表只允许引用它。
    """
    marks = {
        "kg_doc_meta": "doc_id NOT IN (SELECT id FROM documents)",
        "kg_doc_entities": "doc_id NOT IN (SELECT id FROM documents)",
        "kg_wiki_links": "src_doc_id NOT IN (SELECT id FROM documents) "
        "OR (dst_doc_id IS NOT NULL AND dst_doc_id NOT IN (SELECT id FROM documents))",
        "kg_doc_relations": "src_doc_id NOT IN (SELECT id FROM documents) "
        "OR dst_doc_id NOT IN (SELECT id FROM documents)",
    }
    removed = 0
    for table, where in marks.items():
        cur = conn.execute(f"DELETE FROM {table} WHERE {where}")
        removed += getattr(cur, "rowcount", 0) or 0
    conn.execute(
        "DELETE FROM kg_entities WHERE id NOT IN (SELECT entity_id FROM kg_doc_entities)"
    )
    return removed


def run(conn, *, scope: str = "demo", mode: str = "full", doc_ids: list[str] | None = None) -> dict:
    """跑一次三层生成。返回 stats，并写一条 kg_runs。"""
    run_id = _new_run_id()
    started = time.time()
    schema.ensure(conn)
    conn.execute(
        "INSERT INTO kg_runs (id, mode, started_at, doc_count) VALUES (?, ?, now(), 0)",
        (run_id, f"{mode}:{scope}"),
    )
    stats: dict = {"scope": scope, "mode": mode}
    try:
        stats["orphans_removed"] = _purge_orphans(conn)
        docs = load_docs(conn, scope)
        if doc_ids:
            keep = set(doc_ids)
            docs = [d for d in docs if d["id"] in keep]
        _reset_scope(conn, docs)
        stats["docs"] = len(docs)

        # ---- 1. Ontology：类型 + 属性 + 目录 ----
        metas = 0
        for d in docs:
            type_id, conf, reason = ontology.classify(d["filename"], d["title"], d["body"])
            attrs = ontology.extract_attrs(type_id, d["body"])
            folder, folder_src = _folder_of(d)
            folder_name = folder.split("/")[-1].strip() if folder else ""
            conn.execute(
                "INSERT INTO kg_doc_meta (doc_id, folder_path, folder_name, doc_type, type_confidence, "
                "type_reason, attrs_json, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, now()) "
                "ON CONFLICT (doc_id) DO UPDATE SET folder_path = EXCLUDED.folder_path, "
                "folder_name = EXCLUDED.folder_name, doc_type = EXCLUDED.doc_type, "
                "type_confidence = EXCLUDED.type_confidence, type_reason = EXCLUDED.type_reason, "
                "attrs_json = EXCLUDED.attrs_json, updated_at = now()",
                (
                    d["id"],
                    folder,
                    folder_name,
                    type_id,
                    conf,
                    f"[{folder_src}] {reason}"[:300],
                    json.dumps(attrs, ensure_ascii=False),
                ),
            )
            metas += 1
        stats["doc_meta"] = metas

        # ---- 2. Wiki：显式引用网络 ----
        index = wiki_links.build_index(docs)
        wiki_rows = 0
        resolved = 0
        dangling = 0
        for d in docs:
            for link in wiki_links.extract(d["body"], index, self_id=d["id"]):
                # 引用目标不在这批文档里时，dst 置空但保留一行：悬空引用本身是治理信息
                # （引用了没入库的文件），删掉就看不见了。
                conn.execute(
                    "INSERT INTO kg_wiki_links (id, src_doc_id, dst_doc_id, target_text, kind, anchor, "
                    "confidence, resolved, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, now()) "
                    "ON CONFLICT (src_doc_id, kind, target_text) DO UPDATE SET "
                    "dst_doc_id = EXCLUDED.dst_doc_id, anchor = EXCLUDED.anchor, "
                    "confidence = EXCLUDED.confidence, resolved = EXCLUDED.resolved, updated_at = now()",
                    (
                        "wl_" + uuid.uuid4().hex[:16],
                        d["id"],
                        link["dst_doc_id"],
                        link["target_text"][:200],
                        link["kind"],
                        link["anchor"][:400],
                        link["confidence"],
                        link["resolved"],
                    ),
                )
                wiki_rows += 1
                if link["resolved"]:
                    resolved += 1
                else:
                    dangling += 1
        stats["wiki_links"] = wiki_rows
        stats["wiki_resolved"] = resolved
        stats["wiki_dangling"] = dangling

        # ---- 3. Graph：实体提及 + 文档间投影 ----
        mentions = 0
        for d in docs:
            mentions += graph_build.sync_doc_entities(conn, d["id"], d["body"])
        stats["entity_mentions"] = mentions
        stats["entities"] = graph_build.refresh_df(conn)
        stats["co_entity_edges"] = graph_build.rebuild_doc_relations(conn, [d["id"] for d in docs])

        # ---- 4. 把 Wiki 边投影进关系表，统一给前端一张图 ----
        type_of = {
            r["doc_id"]: r["doc_type"]
            for r in conn.execute(
                "SELECT doc_id, doc_type FROM kg_doc_meta WHERE doc_id IN ("
                + ",".join("?" for _ in docs)
                + ")",
                tuple(d["id"] for d in docs),
            ).fetchall()
        } if docs else {}
        stats["wiki_edges"] = _project_wiki(conn, docs, type_of)

        # ---- 5. 本体约束校验：允许的边留白，越界的边标出来 ----
        stats["violations"] = _count_violations(conn, docs, type_of)

        conn.execute(
            "UPDATE kg_runs SET finished_at = now(), doc_count = ?, stats_json = ? WHERE id = ?",
            (len(docs), json.dumps(stats, ensure_ascii=False), run_id),
        )
        stats["run_id"] = run_id
        stats["elapsed_ms"] = int((time.time() - started) * 1000)
        return stats
    except Exception as exc:  # noqa: BLE001 - 失败要落库，否则页面只能看到「没数据」
        conn.execute(
            "UPDATE kg_runs SET finished_at = now(), error = ?, stats_json = ? WHERE id = ?",
            (str(exc)[:500], json.dumps(stats, ensure_ascii=False), run_id),
        )
        raise


def _project_wiki(conn, docs: list[dict], type_of: dict) -> int:
    """把已解析的 Wiki 引用按 (src, dst, kind) 聚合成文档级关系边。"""
    if not docs:
        return 0
    marks = ",".join("?" for _ in docs)
    rows = conn.execute(
        f"SELECT src_doc_id, dst_doc_id, kind, COUNT(*) AS n, "
        f"string_agg(target_text, '、' ORDER BY target_text) AS targets "
        f"FROM kg_wiki_links WHERE resolved = true AND src_doc_id IN ({marks}) "
        f"GROUP BY src_doc_id, dst_doc_id, kind",
        tuple(d["id"] for d in docs),
    ).fetchall()
    written = 0
    for r in rows:
        src, dst, kind, n = r["src_doc_id"], r["dst_doc_id"], r["kind"], r["n"]
        label = f"{_WIKI_KIND_LABEL.get(kind, kind)}《{r['targets'][:80]}》"
        state = ontology.constraint_state(type_of.get(src, "other"), kind, type_of.get(dst, "other"))
        evidence = f"{_ONTO_TEXT[state]}（{n} 处引用）"
        conn.execute(
            "INSERT INTO kg_doc_relations (id, src_doc_id, dst_doc_id, kind, label, weight, evidence, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, now()) "
            "ON CONFLICT (src_doc_id, dst_doc_id, kind) DO UPDATE SET label = EXCLUDED.label, "
            "weight = EXCLUDED.weight, evidence = EXCLUDED.evidence, updated_at = now()",
            (
                "rel_" + uuid.uuid4().hex[:16],
                src,
                dst,
                kind,
                label[:200],
                min(1.0, 0.5 + 0.1 * n),
                evidence,
            ),
        )
        written += 1
    return written


def _count_violations(conn, docs: list[dict], type_of: dict) -> int:
    if not docs:
        return 0
    marks = ",".join("?" for _ in docs)
    rows = conn.execute(
        f"SELECT src_doc_id, dst_doc_id, kind FROM kg_doc_relations WHERE kind <> 'co_entity' "
        f"AND src_doc_id IN ({marks})",
        tuple(d["id"] for d in docs),
    ).fetchall()
    return sum(
        1
        for r in rows
        if ontology.constraint_state(
            type_of.get(r["src_doc_id"], "other"), r["kind"], type_of.get(r["dst_doc_id"], "other")
        )
        == "violation"
    )


def latest_run(conn) -> dict | None:
    row = conn.execute(
        "SELECT id, mode, started_at, finished_at, doc_count, stats_json, error "
        "FROM kg_runs ORDER BY started_at DESC LIMIT 1"
    ).fetchone()
    return dict(row.as_dict()) if row else None
