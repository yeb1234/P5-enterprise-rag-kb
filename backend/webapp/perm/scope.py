"""把 `decide()` 投影成 SQL：**一个 Scope 对象，两种用法**。

- `scope.clause("d")` → `(sql, params)`，塞进候选池/列表 SQL 的 WHERE，**先过滤再召回**；
- `scope.check(row)` → 逐条走 `policy.decide()`，页面解释用。

两者必须等价，否则就会出现「列表挡住了、检索没挡住」的裂缝。等价关系是这么保证的：

| decide() 的规则 | SQL 投影 |
|---|---|
| deny 授权 | `d.id <> ALL(deny_ids)` |
| admin | `TRUE` |
| 敏感度上限 / 显式 allow 放宽 | `(d.sensitivity <= ceiling OR d.id = ANY(allow_ids))` |
| company 可见 | `d.visibility='company'` |
| dept + 部门（含子树） | `d.visibility='dept' AND d.department_code = ANY(dept_codes)` |
| private + owner | `d.visibility='private' AND d.owner_id = :uid` |
| 显式 allow | `d.id = ANY(allow_ids)` |

空集合一律不拼条件：`= ANY('{}')` 在 psycopg 里要显式类型，拼成 `FALSE` 更省事，
也避免「空数组被当成不限」的经典越权。
"""
from __future__ import annotations

from dataclasses import dataclass

from webapp import db
from webapp.perm import policy
from webapp.perm.policy import Decision, Resource, Subject


@dataclass
class Scope:
    user: dict
    subject: Subject
    dept_codes: tuple[str, ...] = ()      # 能看的部门码（dept_admin 含子树）
    allow_ids: tuple[str, ...] = ()       # 显式 allow 的文档
    deny_ids: tuple[str, ...] = ()        # 显式 deny 的文档（优先）

    # ---- 身份摘要：缓存 key / 页面抬头都用它 ----
    @property
    def is_admin(self) -> bool:
        return self.subject.role == "admin"

    def summary(self) -> dict:
        return {
            "user_id": self.subject.user_id,
            "username": self.user.get("username"),
            "role": self.subject.role,
            "dept_code": self.subject.dept_code,
            "dept_path": self.subject.dept_path,
            "dept_codes": list(self.dept_codes),
            "grants_allow": len(self.allow_ids),
            "grants_deny": len(self.deny_ids),
        }

    # ---- 用法一：SQL 投影 ----
    def clause(self, alias: str = "d") -> tuple[str, list]:
        if self.is_admin:
            return "TRUE", []
        parts: list[str] = []
        params: list = []

        if self.dept_codes:
            marks = ",".join("?" for _ in self.dept_codes)
            # 注意这里有两层括号：外层包住 company/dept 两个分支，内层是 dept 条件。
            # 少一个右括号会让整条 WHERE 变成未闭合表达式（PG 报的错在 ORDER 附近，很难定位）。
            parts.append(
                f"({alias}.visibility='company' OR "
                f"({alias}.visibility='dept' AND {alias}.department_code IN ({marks})))"
            )
            params.extend(self.dept_codes)
        else:
            parts.append(f"({alias}.visibility='company')")

        owner_part = f"({alias}.visibility='private' AND {alias}.owner_id = ?)"
        parts.append(owner_part)
        params.append(self.subject.user_id)

        if self.allow_ids:
            parts.append(f"{alias}.id = ANY(?)")
            params.append(list(self.allow_ids))

        sql = "(" + " OR ".join(parts) + ")"
        # 敏感度是 AND 关系：超限就看不见，除非有显式 allow
        sens = f"{alias}.sensitivity <= ?"
        sens_params = [policy.ROLE_CEILING.get(self.subject.role, 0)]
        if self.allow_ids:
            sens = f"({sens} OR {alias}.id = ANY(?))"
            sens_params.append(list(self.allow_ids))
        sql = f"({sql}) AND ({sens})"
        params.extend(sens_params)

        if self.deny_ids:
            marks = ",".join("?" for _ in self.deny_ids)
            sql = f"({sql}) AND {alias}.id NOT IN ({marks})"
            params.extend(self.deny_ids)
        return sql, params

    # ---- 用法二：逐条判定（页面解释 / 缓存复核） ----
    def _resource(self, row: dict) -> Resource:
        return Resource(
            doc_id=str(row.get("id") or row.get("doc_id") or ""),
            owner_id=row.get("owner_id"),
            dept_code=row.get("department_code"),
            visibility=row.get("visibility") or "dept",
            sensitivity=int(row.get("sensitivity") if row.get("sensitivity") is not None else 1),
        )

    def check(self, row: dict) -> Decision:
        aliases = tuple(c for c in self.dept_codes if c != self.subject.dept_code)
        return policy.decide(self.subject, "read", self._resource(row), dept_aliases=aliases)

    def explain(self, row: dict) -> dict:
        aliases = tuple(c for c in self.dept_codes if c != self.subject.dept_code)
        decision, trace = policy.decide_trace(self.subject, "read", self._resource(row),
                                              dept_aliases=aliases)
        d = decision.as_dict()
        d.update({
            "doc_id": row.get("id"),
            "filename": row.get("filename"),
            "department_code": row.get("department_code"),
            "visibility": row.get("visibility") or "dept",
            "sensitivity": row.get("sensitivity"),
            "owner_id": row.get("owner_id"),
            "trace": trace,
        })
        return d


def _grants(conn, user_id: str, dept_code: str | None, role: str) -> list[dict]:
    rows = conn.execute(
        "SELECT id,subject_type,subject_id,resource_id,action,effect,reason FROM acl_grants "
        "WHERE (subject_type='user' AND subject_id=?) "
        "   OR (subject_type='department' AND subject_id=?) "
        "   OR (subject_type='role' AND subject_id=?)",
        (user_id, dept_code or "", role),
    ).fetchall()
    return [dict(r.as_dict()) for r in rows]


def _dept_row(conn, dept_code: str | None) -> dict | None:
    if not dept_code:
        return None
    r = conn.execute("SELECT code,name,parent_code,path FROM departments WHERE code=?",
                     (dept_code,)).fetchone()
    return dict(r.as_dict()) if r else None


def for_user(conn, user: dict) -> Scope:
    """按当前用户装配 Scope。两个查询：部门树 + 授权。

    老账号只有 `department` 中文文本、没有 `department_code`：这里兜一次按名字反查，
    避免「改了模型，老账号全部变成无部门」。
    """
    dept_code = user.get("department_code")
    if not dept_code and user.get("department"):
        row = conn.execute("SELECT code FROM departments WHERE name=?",
                           (user["department"],)).fetchone()
        dept_code = row["code"] if row else None

    dept = _dept_row(conn, dept_code)
    path = (dept or {}).get("path") or ""
    grants = _grants(conn, user["id"], dept_code, user.get("role") or "user")

    codes: list[str] = []
    if dept_code:
        codes.append(dept_code)
        if user.get("role") == "dept_admin" and path:
            # 子树：path 前缀 + '/'，避免 /eng 把 /eng2 吞进来
            children = conn.execute(
                "SELECT code FROM departments WHERE path LIKE ? AND code<>?",
                (path + "/%", dept_code),
            ).fetchall()
            codes.extend(r["code"] for r in children)

    subject = Subject(
        user_id=user["id"], role=user.get("role") or "user",
        dept_code=dept_code, dept_path=path, grants=tuple(grants),
    )
    allow = tuple(sorted({g["resource_id"] for g in grants
                          if g.get("effect") == "allow" and g.get("resource_id")}))
    deny = tuple(sorted({g["resource_id"] for g in grants
                         if g.get("effect") == "deny" and g.get("resource_id")}))
    return Scope(user=user, subject=subject, dept_codes=tuple(codes),
                 allow_ids=allow, deny_ids=deny)


def for_user_id(conn, user_id: str) -> Scope | None:
    """按 id 装配（权限模拟器用：admin 以别人的身份看一遍）。"""
    row = conn.execute(
        "SELECT id,username,email,role,department,department_code,created_at "
        "FROM users WHERE id=?", (user_id,)).fetchone()
    return for_user(conn, dict(row.as_dict())) if row else None


def allowed_doc_ids(conn, user: dict) -> set[str] | None:
    """可见文档 id 集合；admin 返回 None 表示「不限」。

    kg 画布这种「一次查全表再分组」的接口用它收窄，避免为每个聚合 SQL 都拼一遍子查询。
    """
    scope = for_user(conn, user)
    if scope.is_admin:
        return None
    clause, params = scope.clause("d")
    rows = conn.execute(f"SELECT d.id FROM documents d WHERE {clause}", params).fetchall()
    return {r["id"] for r in rows}


def open_conn():
    return db.get_conn()
