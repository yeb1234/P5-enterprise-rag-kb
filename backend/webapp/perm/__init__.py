"""部门权限：判定表、SQL 投影、表结构与演示数据。

对外只暴露四个入口，调用方不需要知道内部结构：

- `ensure()`：启动时补表补列（幂等）；
- `scope_for(user)`：当前用户 → `Scope`，随后 `scope.clause()` 拼 SQL、`scope.check(row)` 逐条判；
- `scope_for_user_id(user_id)`：管理员以别人的身份看一遍（权限模拟器）；
- `allowed_doc_ids(user)`：拿可见文档 id 集合（admin 返回 None 表示不限）。

**不要**在业务代码里直接写 `role == 'admin'` 或 `department_code == ...`：那是第二套判定，
迟早与 `policy.decide()` 漂移。要用 `Scope`。
"""
from __future__ import annotations

from webapp.perm import policy, schema
from webapp.perm.scope import Scope, allowed_doc_ids, for_user, for_user_id


def ensure(conn=None) -> dict:
    from webapp import db as _db
    own = conn is None
    conn = conn or _db.get_conn()
    try:
        return schema.ensure(conn)
    finally:
        if own:
            conn.close()


def scope_for(user: dict, conn=None) -> Scope:
    from webapp import db as _db
    own = conn is None
    conn = conn or _db.get_conn()
    try:
        return for_user(conn, user)
    finally:
        if own:
            conn.close()


def scope_for_user_id(user_id: str, conn=None) -> Scope | None:
    from webapp import db as _db
    own = conn is None
    conn = conn or _db.get_conn()
    try:
        return for_user_id(conn, user_id)
    finally:
        if own:
            conn.close()


def ids_for(user: dict, conn=None) -> set[str] | None:
    from webapp import db as _db
    own = conn is None
    conn = conn or _db.get_conn()
    try:
        return allowed_doc_ids(conn, user)
    finally:
        if own:
            conn.close()


__all__ = ["policy", "schema", "Scope", "ensure", "scope_for", "scope_for_user_id",
           "ids_for", "allowed_doc_ids"]
