"""知识资产三层视图 API：Ontology / Wiki / Graph。

只做 HTTP 适配，生成逻辑全在 `webapp/kg/`。读接口登录即可；重建是写操作，限 admin。

## 一个刻意的取舍：不缓存

三层结果是重计算，但只在重建后变化，本来适合缓存。当前不缓存是因为数据量在百篇量级，
一次 canvas 查询是三条聚合 SQL，实测 < 60ms；加缓存要处理失效，反而多一个故障点。
文档量到千级再加 Redis，键按 `kg:<run_id>` 走即可（run_id 变了自然失效）。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query

from webapp import db, perm
from webapp.deps import get_current_user, require_admin
from webapp.kg import graph_build, ontology, pipeline, wiki_links

router = APIRouter(prefix="/api/kg", tags=["kg"])

_EDGE_LAYER = {"co_entity": "graph"}
_WIKI_KINDS = {"cites", "attaches", "supersedes", "responds", "implements"}


def _scope(scope: str) -> str:
    if scope not in ("demo", "all"):
        raise HTTPException(status_code=400, detail="scope 只能是 demo 或 all")
    return scope


@router.get("/overview")
def overview(scope: str = Query("demo"), user: dict = Depends(get_current_user)):
    """三层体量：文档数、类型分布、引用边、实体边、最近一次运行。"""
    scope = _scope(scope)
    conn = db.get_conn()
    try:
        allowed = perm.ids_for(user, conn)
        docs = [d for d in pipeline.load_docs(conn, scope)
                if allowed is None or d["id"] in allowed]
        ids = [d["id"] for d in docs]
        marks = ",".join("?" for _ in ids) or "''"
        params = tuple(ids)
        type_rows = conn.execute(
            f"SELECT doc_type, COUNT(*) AS n FROM kg_doc_meta WHERE doc_id IN ({marks}) "
            f"GROUP BY doc_type ORDER BY n DESC",
            params,
        ).fetchall()
        folder_rows = conn.execute(
            f"SELECT folder_name, COUNT(*) AS n FROM kg_doc_meta WHERE doc_id IN ({marks}) "
            f"GROUP BY folder_name ORDER BY folder_name",
            params,
        ).fetchall()
        wiki = conn.execute(
            f"SELECT COUNT(*) AS n, COALESCE(SUM(CASE WHEN resolved THEN 1 ELSE 0 END), 0) AS r "
            f"FROM kg_wiki_links WHERE src_doc_id IN ({marks})",
            params,
        ).fetchone()
        edges = conn.execute(
            f"SELECT kind, COUNT(*) AS n FROM kg_doc_relations "
            f"WHERE src_doc_id IN ({marks}) GROUP BY kind",
            params,
        ).fetchall()
        entities = conn.execute("SELECT COUNT(*) AS n FROM kg_entities").fetchone()["n"]
        run = pipeline.latest_run(conn)
        return {
            "scope": scope,
            "docs": len(docs),
            "types": [dict(r.as_dict()) for r in type_rows],
            "folders": [dict(r.as_dict()) for r in folder_rows],
            "wiki": {"links": wiki["n"], "resolved": wiki["r"], "dangling": wiki["n"] - wiki["r"]},
            "edges": {r["kind"]: r["n"] for r in edges},
            "entities": entities,
            "latest_run": run,
        }
    finally:
        conn.close()


@router.get("/canvas")
def canvas(scope: str = Query("demo"), user: dict = Depends(get_current_user)):
    """一张图所需的全部数据：目录树 + 文件 + 两类边 + 实体。

    一次返回而不是分接口拼：页面要在同一帧里画线与节点，分三次请求会先画出节点再补线，
    出现「线突然长出来」的跳变。
    """
    scope = _scope(scope)
    conn = db.get_conn()
    try:
        # 三层视图也是文档视图：非管理员只画自己能看的那些节点，
        # 否则画布上会出现"看得见关系、点进去 403"的节点。
        allowed = perm.ids_for(user, conn)
        docs = [d for d in pipeline.load_docs(conn, scope)
                if allowed is None or d["id"] in allowed]
        ids = [d["id"] for d in docs]
        if not ids:
            return {"scope": scope, "folders": [], "edges": [], "entities": [], "files": 0}
        marks = ",".join("?" for _ in ids)
        params = tuple(ids)

        meta_rows = conn.execute(
            f"SELECT doc_id, folder_path, folder_name, doc_type, type_confidence, type_reason, attrs_json "
            f"FROM kg_doc_meta WHERE doc_id IN ({marks})",
            params,
        ).fetchall()
        meta = {r["doc_id"]: dict(r.as_dict()) for r in meta_rows}

        wiki_counts = conn.execute(
            f"SELECT src_doc_id, COUNT(*) AS out_n FROM kg_wiki_links "
            f"WHERE src_doc_id IN ({marks}) GROUP BY src_doc_id",
            params,
        ).fetchall()
        out_n = {r["src_doc_id"]: r["out_n"] for r in wiki_counts}
        in_n = {r["dst_doc_id"]: r["out_n"] for r in conn.execute(
            f"SELECT dst_doc_id, COUNT(*) AS out_n FROM kg_wiki_links "
            f"WHERE resolved = true AND dst_doc_id IN ({marks}) GROUP BY dst_doc_id",
            params,
        ).fetchall()}

        type_map = ontology.type_map()
        folders: dict[str, dict] = {}
        files: list[dict] = []
        for d in docs:
            m = meta.get(d["id"], {})
            folder = m.get("folder_path") or "未分类"
            t = m.get("doc_type", "other")
            item = {
                "id": d["id"],
                "name": d["filename"],
                "title": (d["title"] or wiki_links.base_title(d["filename"])),
                "type": t,
                "typeName": type_map.get(t, {}).get("name", "其他"),
                "color": type_map.get(t, {}).get("color", "#94a3b8"),
                "conf": m.get("type_confidence", 0),
                "reason": m.get("type_reason", ""),
                "attrs": m.get("attrs_json") or {},
                "chunks": d["chunk_count"],
                "out": out_n.get(d["id"], 0),
                "in": in_n.get(d["id"], 0),
            }
            files.append(item)
            f = folders.setdefault(folder, {"path": folder, "name": folder.split("/")[-1], "files": []})
            f["files"].append(item)

        rel_rows = conn.execute(
            f"SELECT src_doc_id, dst_doc_id, kind, label, weight, evidence FROM kg_doc_relations "
            f"WHERE src_doc_id IN ({marks})",
            params,
        ).fetchall()
        edge_type = {f["id"]: f["type"] for f in files}
        edges = []
        for r in rel_rows:
            k = r["kind"]
            layer = _EDGE_LAYER.get(k, "wiki" if k in _WIKI_KINDS else "graph")
            onto = "unknown"
            if layer == "wiki":
                onto = ontology.constraint_state(
                    edge_type.get(r["src_doc_id"], "other"), k, edge_type.get(r["dst_doc_id"], "other")
                )
            edges.append(
                {
                    "s": r["src_doc_id"],
                    "t": r["dst_doc_id"],
                    "k": k,
                    "layer": layer,
                    "label": r["label"],
                    "w": r["weight"],
                    "ok": onto != "violation",
                    "onto": onto,
                    "evidence": r["evidence"],
                }
            )

        ents = conn.execute(
            "SELECT e.id, e.name, e.kind, e.df, array_agg(de.doc_id) AS docs "
            "FROM kg_entities e JOIN kg_doc_entities de ON de.entity_id = e.id "
            "WHERE de.doc_id IN (" + marks + ") AND e.df >= 2 "
            "GROUP BY e.id, e.name, e.kind, e.df ORDER BY e.df DESC, e.name LIMIT 60",
            params,
        ).fetchall()
        entities = [
            {"id": r["id"], "name": r["name"], "kind": r["kind"], "df": r["df"], "docs": list(r["docs"])}
            for r in ents
        ]

        return {
            "scope": scope,
            "files": len(files),
            "folders": sorted(folders.values(), key=lambda x: x["path"]),
            "edges": edges,
            "entities": entities,
            "run": pipeline.latest_run(conn),
        }
    finally:
        conn.close()


@router.get("/files/{doc_id}")
def file_detail(doc_id: str, user: dict = Depends(get_current_user)):
    """单篇详情：类型与属性、引用了谁、被谁引用、共享实体。"""
    conn = db.get_conn()
    try:
        row = conn.execute(
            "SELECT d.id, d.filename, d.title, d.chunk_count, d.status, d.scope_json, "
            "m.folder_path, m.folder_name, m.doc_type, m.type_confidence, m.type_reason, m.attrs_json "
            "FROM documents d LEFT JOIN kg_doc_meta m ON m.doc_id = d.id WHERE d.id = ?",
            (doc_id,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="文档不存在")
        allowed = perm.ids_for(user, conn)
        if allowed is not None and doc_id not in allowed:
            # 404 而不是 403：无权限时连"这篇存在"都不该确认
            raise HTTPException(status_code=404, detail="文档不存在")
        out = conn.execute(
            "SELECT l.target_text, l.kind, l.confidence, l.resolved, l.anchor, d.filename AS dst_name, "
            "d.id AS dst_id FROM kg_wiki_links l LEFT JOIN documents d ON d.id = l.dst_doc_id "
            "WHERE l.src_doc_id = ? ORDER BY l.resolved DESC, l.kind, l.target_text",
            (doc_id,),
        ).fetchall()
        inc = conn.execute(
            "SELECT d.id AS src_id, d.filename AS src_name, l.target_text, l.kind, l.confidence "
            "FROM kg_wiki_links l JOIN documents d ON d.id = l.src_doc_id "
            "WHERE l.dst_doc_id = ? ORDER BY d.filename",
            (doc_id,),
        ).fetchall()
        rels = conn.execute(
            "SELECT r.src_doc_id, r.dst_doc_id, r.kind, r.label, r.weight, r.evidence, "
            "s.filename AS src_name, t.filename AS dst_name FROM kg_doc_relations r "
            "LEFT JOIN documents s ON s.id = r.src_doc_id LEFT JOIN documents t ON t.id = r.dst_doc_id "
            "WHERE r.src_doc_id = ? OR r.dst_doc_id = ? ORDER BY r.weight DESC",
            (doc_id, doc_id),
        ).fetchall()
        tmap = ontology.type_map()
        t = row["doc_type"] or "other"
        return {
            "id": row["id"],
            "filename": row["filename"],
            "title": row["title"],
            "folder": row["folder_path"],
            "chunks": row["chunk_count"],
            "status": row["status"],
            "type": {"id": t, "name": tmap.get(t, {}).get("name", "其他"),
                     "color": tmap.get(t, {}).get("color", "#94a3b8"),
                     "confidence": row["type_confidence"], "reason": row["type_reason"]},
            "attrs": row["attrs_json"] or {},
            "attrs_def": tmap.get(t, {}).get("attributes", []),
            "wiki_out": [dict(r.as_dict()) for r in out],
            "wiki_in": [dict(r.as_dict()) for r in inc],
            "relations": [dict(r.as_dict()) for r in rels],
            "entities": graph_build.doc_entities(conn, doc_id),
        }
    finally:
        conn.close()


@router.get("/ontology")
def get_ontology(user: dict = Depends(get_current_user)):
    """本体定义原样返回：页面要用它渲染类型图例与关系约束表。"""
    return ontology.definition()


@router.post("/rebuild")
def rebuild(scope: str = Query("demo"), admin: dict = Depends(require_admin)):
    """重建三层。同步执行：百篇量级实测秒级，切到异步反而要加任务表。"""
    scope = _scope(scope)
    conn = db.get_conn()
    try:
        stats = pipeline.run(conn, scope=scope)
        conn.commit()
        return {"ok": True, "stats": stats}
    except Exception as exc:  # noqa: BLE001
        conn.rollback()
        raise HTTPException(status_code=500, detail=f"重建失败：{exc}") from exc
    finally:
        conn.close()


@router.get("/runs")
def runs(limit: int = Query(10, ge=1, le=50), user: dict = Depends(get_current_user)):
    conn = db.get_conn()
    try:
        rows = conn.execute(
            "SELECT id, mode, started_at, finished_at, doc_count, stats_json, error "
            "FROM kg_runs ORDER BY started_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r.as_dict()) for r in rows]
    finally:
        conn.close()
