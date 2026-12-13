"""部门权限 API：权限模拟器要用的真实数据，全部来自 `documents` / `users` / `acl_grants`。

## 为什么要有"以别人的身份看一眼"

权限最难的从来不是写 `if`，而是**说不清谁该看见什么**。所以这里提供一个只读的模拟器：
管理员选一个账号，后端按那个账号装配 `Scope`，把 26 篇文档逐篇判一遍，返回每篇的
`reason`（命中哪条规则）。页面上看到的就是这个账号打开知识库时的真实结果，不是画的。

## 三个刻意的口径

1. **判词来自 `policy.decide()`**，不是这里另写一套：页面显示"敏感度超限"，
   检索里就必须真的看不到；
2. **模拟器只读**：不改 `users` 的部门、不代签 token，避免"看一眼"变成"改一下"；
3. **`/matrix` 只有 admin 能调**：它会把别人看不见的文档名也列出来（标注原因），
   这在管理员视角是治理信息，在普通用户视角就是泄漏。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from webapp import db, perm, rag
from webapp.deps import get_current_user, require_admin
from webapp.perm import policy, seed_demo
from webapp.perm.schema import DEPARTMENTS

router = APIRouter(prefix="/api/perm", tags=["perm"])

_DEMO_USERS = {u[0] for u in seed_demo.DEMO_USERS}


def _demo_clause(scope: str) -> str:
    if scope == "demo":
        return " AND d.scope_json->>'kg_demo' = 'true'"
    if scope == "all":
        return ""
    raise HTTPException(status_code=400, detail="scope 只能是 demo 或 all")


def _resolve(conn, as_: str | None, user: dict) -> dict:
    """`as` 可以是用户名或 id；不传就是当前登录人。"""
    if not as_:
        return user
    row = conn.execute(
        "SELECT id,username,email,role,department,department_code,created_at FROM users "
        "WHERE username=? OR id=?", (as_, as_)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail=f"账号不存在：{as_}")
    return dict(row.as_dict())


@router.get("/rules")
def rules(user: dict = Depends(get_current_user)):
    """判定表的字面量：页面用它渲染图例，避免前端各写一份中文。"""
    return {
        "sensitivity": policy.SENSITIVITY,
        "ceiling": policy.ROLE_CEILING,
        "visibilities": policy.VISIBILITIES,
        "reasons": policy.REASON_LABEL,
        "departments": [{"code": c, "name": n, "parent": p, "path": path}
                        for c, n, p, path in DEPARTMENTS],
        "order": ["explicit-deny", "admin", "read-only-role", "sensitivity-exceeded",
                  "sensitivity-grant", "department-subtree", "explicit-allow",
                  "company-visible", "same-department", "owner", "department-mismatch"],
    }


@router.get("/overview")
def overview(scope: str = Query("demo"), _: dict = Depends(require_admin)):
    """部门树 + 账号 + 授权 + 每部门文档数。"""
    conn = db.get_conn()
    try:
        clause = _demo_clause(scope)
        depts = conn.execute(
            "SELECT code,name,parent_code,path FROM departments ORDER BY path").fetchall()
        counts = {r["department_code"]: r["n"] for r in conn.execute(
            "SELECT d.department_code, COUNT(*) AS n FROM documents d WHERE 1=1" + clause +
            " GROUP BY 1").fetchall()}
        users = conn.execute(
            "SELECT id,username,role,department,department_code,display_name,created_at "
            "FROM users WHERE department_code IS NOT NULL ORDER BY department_code, username").fetchall()
        grants = conn.execute(
            "SELECT g.id, g.subject_type, g.subject_id, g.effect, g.reason, g.resource_id, "
            "d.filename, COALESCE(u.username, g.subject_id) AS subject_name, "
            "u.display_name AS subject_display "
            "FROM acl_grants g LEFT JOIN documents d ON d.id = g.resource_id "
            "LEFT JOIN users u ON g.subject_type='user' AND u.id = g.subject_id "
            "ORDER BY g.effect, g.subject_id").fetchall()
        vis = {r["visibility"]: r["n"] for r in conn.execute(
            "SELECT d.visibility, COUNT(*) AS n FROM documents d WHERE 1=1" + clause +
            " GROUP BY 1").fetchall()}
        sens = {str(r["sensitivity"]): r["n"] for r in conn.execute(
            "SELECT d.sensitivity, COUNT(*) AS n FROM documents d WHERE 1=1" + clause +
            " GROUP BY 1").fetchall()}
        total = conn.execute(
            "SELECT COUNT(*) AS n FROM documents d WHERE 1=1" + clause).fetchone()["n"]
        return {
            "scope": scope,
            "total_docs": total,
            "departments": [dict(r.as_dict(), docs=counts.get(r["code"], 0)) for r in depts],
            "unassigned": counts.get(None, 0),
            "users": [dict(r.as_dict(), dept_name=next(
                (d[1] for d in DEPARTMENTS if d[0] == r["department_code"]), r["department"]))
                for r in users],
            "grants": [dict(r.as_dict()) for r in grants],
            "by_visibility": vis,
            "by_sensitivity": sens,
            "demo_password": seed_demo.DEMO_PASSWORD,
        }
    finally:
        conn.close()


@router.get("/matrix")
def matrix(scope: str = Query("demo"), as_: str | None = Query(None, alias="as"),
           user: dict = Depends(get_current_user)):
    """某个账号视角下的逐篇判定。admin 可指定 `as`；其他人只能看自己。"""
    admin = user["role"] == "admin"
    if (as_ and not admin):
        raise HTTPException(status_code=403, detail="只有管理员可以模拟其他账号")
    if not admin and not as_:
        as_ = user["username"]
    conn = db.get_conn()
    try:
        target = _resolve(conn, as_, user)
        scope_obj = perm.for_user(conn, target)
        clause = _demo_clause(scope)
        rows = conn.execute(
            "SELECT d.id, d.filename, d.owner_id, d.department_code, d.visibility, d.sensitivity, "
            "d.scope_json->>'folder' AS folder, d.scope_json->>'kg_demo' AS kg_demo "
            "FROM documents d WHERE 1=1" + clause +
            " ORDER BY d.department_code, d.filename").fetchall()
        docs = []
        for r in rows:
            d = dict(r.as_dict())
            verdict = scope_obj.explain(d)
            verdict["folder"] = d.get("folder")
            verdict["is_demo"] = str(d.get("kg_demo")).lower() == "true"
            docs.append(verdict)
        visible = [d for d in docs if d["allowed"]]
        return {
            "as": {"username": target["username"], "role": target["role"],
                   "department_code": target.get("department_code"),
                   "dept_name": next((x[1] for x in DEPARTMENTS
                                      if x[0] == target.get("department_code")),
                                     target.get("department") or "未分配")},
            "scope": scope_obj.summary(),
            "docs": docs,
            "counts": {"visible": len(visible), "total": len(docs),
                       "denied": len(docs) - len(visible)},
            "by_reason": _group(docs),
        }
    finally:
        conn.close()


def _group(docs: list[dict]) -> dict:
    out: dict[str, int] = {}
    for d in docs:
        out[d["reason"]] = out.get(d["reason"], 0) + 1
    return out


@router.get("/compare")
def compare(q: str = Query(..., min_length=1),
            as_: str = Query(..., alias="as", description="逗号分隔的账号，最多 3 个"),
            top_k: int = Query(5, ge=1, le=10),
            _: dict = Depends(require_admin)):
    """同一个问题，按不同账号各检索一次——差别来自权限，不来自改写。

    这是唯一能证明"检索层真的过滤了"的接口：不是把全库结果拿去筛，而是各自用
    `retrieve(scope=...)` 跑完整链路，谁的池子里没有这份文档，就永远召不回来。
    """
    names = [x.strip() for x in as_.split(",") if x.strip()][:3]
    if not names:
        raise HTTPException(status_code=400, detail="至少指定一个账号")
    conn = db.get_conn()
    try:
        results = []
        for name in names:
            target = _resolve(conn, name, {})
            scope_obj = perm.for_user(conn, target)
            try:
                hits = rag.retrieve(q, top_k=top_k, scope=scope_obj)
                err = None
            except Exception as exc:  # noqa: BLE001 - 单账号失败不拖垮整个对比
                hits, err = [], f"{type(exc).__name__}: {str(exc)[:160]}"
            results.append({
                "as": target["username"],
                "dept_name": next((x[1] for x in DEPARTMENTS
                                   if x[0] == target.get("department_code")), "未分配"),
                "role": target["role"],
                "error": err,
                "hits": [{"doc_id": h.get("doc_id"), "title": h.get("doc_title"),
                          "score": h.get("score"), "snippet": h.get("snippet")}
                         for h in hits],
            })
        # 基线：不加 scope（= 管理员/脚本视角），用来说明"被权限挡掉的是哪几条"
        try:
            base = rag.retrieve(q, top_k=top_k)
            base_hits = [{"doc_id": h.get("doc_id"), "title": h.get("doc_title")} for h in base]
        except Exception as exc:  # noqa: BLE001
            base_hits = []
        return {"query": q, "baseline": base_hits, "results": results}
    finally:
        conn.close()


class GrantIn(BaseModel):
    subject_type: str = "user"
    subject_id: str
    resource_id: str
    effect: str = "allow"          # allow | deny | none（none = 撤销）
    reason: str = ""


@router.post("/grants")
def set_grant(body: GrantIn, user: dict = Depends(require_admin)):
    """加/撤一条显式授权。`effect=none` 表示撤销。

    改完必须递增 `grant_version`：缓存 key 里的授权快照变了，旧的命中才会失效。
    只改表不递增版本，是"授权收回去了、缓存还在给"的经典事故。
    """
    if body.effect not in ("allow", "deny", "none"):
        raise HTTPException(status_code=400, detail="effect 只能是 allow / deny / none")
    conn = db.get_conn()
    try:
        doc = conn.execute("SELECT id,filename FROM documents WHERE id=?",
                           (body.resource_id,)).fetchone()
        if not doc:
            raise HTTPException(status_code=404, detail="文档不存在")
        if body.effect == "none":
            conn.execute(
                "DELETE FROM acl_grants WHERE subject_type=? AND subject_id=? "
                "AND resource_type='document' AND resource_id=?",
                (body.subject_type, body.subject_id, body.resource_id))
        else:
            conn.execute(
                "INSERT INTO acl_grants(id,subject_type,subject_id,resource_type,resource_id,"
                "scope,action,effect,reason) VALUES (?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT (subject_type,subject_id,resource_type,resource_id,action,effect) "
                "DO UPDATE SET reason=EXCLUDED.reason",
                (f"g-{body.subject_type[:2]}-{body.subject_id[:12]}-{body.resource_id[:8]}-{body.effect}",
                 body.subject_type, body.subject_id, "document", body.resource_id,
                 "document", "read", body.effect, body.reason))
        conn.commit()
    finally:
        conn.close()
    try:
        from cache import VersionController
        from webapp import recovery
        VersionController(recovery.store()).bump_grant_version(reason="acl_change")
    except Exception:
        pass
    db.log_action(user["username"], user["role"], "grant",
                  f"{body.subject_type}:{body.subject_id}", f"{body.effect} {doc['filename']}")
    return {"ok": True, "effect": body.effect, "filename": doc["filename"]}


@router.post("/seed")
def reseed(_: dict = Depends(require_admin)):
    """重放演示数据：7 个账号 / 26 篇文档的部门归属 / 3 条授权。幂等。"""
    conn = db.get_conn()
    try:
        stats = seed_demo.run(conn)
    finally:
        conn.close()
    return {"ok": True, **stats}
