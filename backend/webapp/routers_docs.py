"""文档路由：上传（含繁忙排队与降级）、列表、删除，以及系统繁忙状态。"""
from __future__ import annotations

import time

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile

from webapp import db, perm, queue, rag, security, tracer
from webapp.deps import get_current_user, require_writer

router = APIRouter(prefix="/api", tags=["docs"])


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _clean_filename(name: str | None) -> str:
    """还原 multipart 里的文件名，别让编码串把扩展名吃掉。

    踩过（2026-12-15）：PowerShell / curl 这类非浏览器客户端发 multipart 时，
    文件名会按 RFC 2047 编成 `=?utf-8?B?...?=`。FastAPI 原样透传，落库后
    `Path(name).suffix` 变成 `?=`，解析器于是判成 unsupported_format——
    文件本身好好的，却因为文件名编码整条链路失败。这里解一次编码，
    解不出来就退回原名，不影响正常浏览器上传。
    """
    raw = (name or "").strip()
    if not raw:
        return "upload.bin"
    try:
        from email.header import decode_header

        parts = decode_header(raw)
        out = []
        for text, enc in parts:
            if isinstance(text, bytes):
                out.append(text.decode(enc or "utf-8", "replace"))
            else:
                out.append(text)
        fixed = "".join(out).strip()
        return fixed or raw
    except Exception:
        return raw


@router.post("/docs/upload")
# 只记文件名与落库结果；UploadFile 对象本身不可序列化，也带用户内容，不能进 trace
@tracer.traced("chain", "docs.upload",
               inputs=lambda file, user=None: {"filename": getattr(file, "filename", None)},
               outputs=lambda r: {"doc_id": (r or {}).get("id"),
                                  "status": (r or {}).get("status")})
def upload(file: UploadFile = File(...), user: dict = Depends(require_writer)):
    if not file.filename:
        raise HTTPException(status_code=400, detail="文件名缺失")
    filename = _clean_filename(file.filename)
    size = 0
    doc_id = security.new_id()
    target = rag.files_for(doc_id, filename)
    with open(target, "wb") as f:
        while chunk := file.file.read(1024 * 256):
            size += len(chunk)
            f.write(chunk)
    conn = db.get_conn()
    try:
        # 部门/可见范围随上传落库：文档归属在写入时就定了，不靠后台任务猜。
        # 默认部门内可见、internal(1) 级；要改成全公司或机密级，走权限页或授权表。
        conn.execute(
            "INSERT INTO documents(id,owner_id,filename,title,size_bytes,status,created_at,"
            "updated_at,department_code,visibility,sensitivity)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (doc_id, user["id"], filename, filename, size, "queued",
             _now(), _now(), user.get("department_code"), "dept", 1),
        )
        conn.commit()
    finally:
        conn.close()
    # 进入繁忙调度（进程内信号量即 Celery+Redis 的演示替身）
    # 带上当前 trace_id：解析在后台线程跑，不传就会在观测里断成两条无关的 trace
    queue.enqueue(doc_id, filename, tracer.current_trace_id())
    # 数据版本递增：旧检索缓存 key 含旧 data_version，自然失效（懒失效）
    try:
        from webapp import recovery
        recovery.bump_data_version("document_upload")
    except Exception:
        pass
    db.log_action(user["username"], user["role"], "upload", file.filename,
                  f"size={size}B, 进入分析队列")
    return get_doc(doc_id)


def get_doc(doc_id: str) -> dict:
    conn = db.get_conn()
    try:
        row = conn.execute("SELECT * FROM documents WHERE id=?", (doc_id,)).fetchone()
    finally:
        conn.close()
    if not row:
        return {}
    return _row_to_dict(row)


def _row_to_dict(row) -> dict:
    return {
        "id": row["id"],
        "owner_id": row["owner_id"],
        "filename": row["filename"],
        "title": row["title"],
        "size_bytes": row["size_bytes"],
        "status": row["status"],
        "chunk_count": row["chunk_count"],
        "error_msg": row["error_msg"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "department_code": row["department_code"] if "department_code" in row.keys() else None,
        "visibility": row["visibility"] if "visibility" in row.keys() else "dept",
        "sensitivity": row["sensitivity"] if "sensitivity" in row.keys() else 1,
    }


@router.get("/docs")
def list_docs(user: dict = Depends(get_current_user)):
    conn = db.get_conn()
    try:
        # 列表与检索共用同一个 Scope：以前这里按 owner_id 过滤、检索按全库检索，
        # 两套口径对不上——列表里看不见的文档，问一句就能被检索出来。
        scope = perm.for_user(conn, user)
        clause, params = scope.clause("d")
        rows = conn.execute(
            f"SELECT d.* FROM documents d WHERE {clause} ORDER BY d.created_at DESC", params
        ).fetchall()
    finally:
        conn.close()
    return [_row_to_dict(r) for r in rows]


@router.delete("/docs/{doc_id}")
def delete_doc(doc_id: str, user: dict = Depends(get_current_user)):
    conn = db.get_conn()
    try:
        row = conn.execute("SELECT owner_id FROM documents WHERE id=?", (doc_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="文档不存在")
        if user["role"] != "admin" and row["owner_id"] != user["id"]:
            raise HTTPException(status_code=403, detail="无权删除该文档")
        # 先清向量缓存再删分块，避免留下 chunk_id 已不存在的幽灵向量
        conn.execute(
            "DELETE FROM chunk_embeddings WHERE chunk_id IN "
            "(SELECT id FROM chunks WHERE doc_id=?)", (doc_id,))
        conn.execute("DELETE FROM chunks WHERE doc_id=?", (doc_id,))
        conn.execute("DELETE FROM documents WHERE id=?", (doc_id,))
        conn.commit()
    finally:
        conn.close()
    try:
        from webapp import recovery
        recovery.bump_data_version("document_delete")
    except Exception:
        pass
    # 清理磁盘文件（软删的真实落地）
    for p in rag.UPLOAD_DIR.glob(f"{doc_id}_*"):
        try:
            p.unlink()
        except OSError:
            pass
    db.log_action(user["username"], user["role"], "delete", doc_id[:8], "删除文档与分块")
    return {"ok": True}


@router.get("/system/busy")
def system_busy(user: dict = Depends(get_current_user)):
    """队列实时状态。

    安全修复：此前该端点**无鉴权**且直接返回 filename，未登录即可探测正在处理的
    文档名。现在必须登录；普通用户只拿计数与提示，文件名明细仅 admin 可见。
    """
    state = queue.get_busy_state()
    if user["role"] != "admin":
        state["active"] = []
        state["queued"] = []
        state["redacted"] = True
        state["note"] = "普通用户只看计数；文件名与队列明细仅 admin 可见"
    return state


@router.get("/eval-tasks")
def list_eval_tasks(user: dict = Depends(get_current_user)):
    conn = db.get_conn()
    try:
        rows = conn.execute(
            "SELECT id,name,description,status,target_count,created_at FROM eval_tasks "
            "ORDER BY created_at DESC"
        ).fetchall()
    finally:
        conn.close()
    return [
        {
            "id": r["id"],
            "name": r["name"],
            "description": r["description"],
            "status": r["status"],
            "target_count": r["target_count"],
            "created_at": r["created_at"],
        }
        for r in rows
    ]


@router.post("/docs/seed-sample")
def seed_sample(user: dict = Depends(get_current_user)):
    """一键造一份示例说明书，便于演示检索/流式/badcase 闭环。"""
    content = (
        "智能助手产品说明书\n"
        "一、开机与配网：长按电源键 3 秒开机，进入设置-网络，选择 Wi-Fi 并完成配网。\n"
        "二、账号绑定：扫码绑定企业账号后，可在知识库中上传产品文档。\n"
        "三、问答流程：用户提问后，系统先检索知识库分块，再生成带引用的回答。\n"
        "四、常见问题：若回答为空，请检查文档是否已上传且分析完成。\n"
        "五、权限说明：badcase 记录仅管理员可在管理后台查看与导出。\n"
    )
    doc_id = security.new_id()
    fname = "sample-manual.txt"
    (rag.UPLOAD_DIR / f"{doc_id}_{fname}").write_text(content, encoding="utf-8")
    conn = db.get_conn()
    try:
        conn.execute(
            "INSERT INTO documents(id,owner_id,filename,title,size_bytes,status,created_at,"
            "updated_at,department_code,visibility,sensitivity) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (doc_id, user["id"], fname, fname, len(content.encode()), "queued",
             _now(), _now(), user.get("department_code"), "dept", 1),
        )
        conn.commit()
    finally:
        conn.close()
    queue.enqueue(doc_id, fname, tracer.current_trace_id())
    db.log_action(user["username"], user["role"], "upload", fname, "一键生成示例说明书")
    return get_doc(doc_id)
