"""部门权限演示数据：7 个账号、5 个部门、3 条授权、3 条刻意做出来的边界。

## 为什么这些账号值得存在

权限这东西光看开关看不出来，必须**同一份文档在两个账号下给出两个答案**。所以每个账号
都对应一个"说不通就会露馅"的问题：

| 账号 | 部门 / 角色 | 用来回答 |
|---|---|---|
| `demo_legal` | 合同法务部 / user | 部门内的合同能看到；超出敏感度的那份，靠一条显式授权才看得见 |
| `demo_legal2` | 合同法务部 / user | **同部门同角色**，只是没有那条授权 —— 差别只能来自授权，不能来自部门 |
| `demo_eng` | 工程技术部 / dept_admin | 本部门 + 子树（质量安全部）都能看，共 11 篇 |
| `demo_qa` | 质量安全部 / user | 只看质量安全部；那份检测报告是 conf 级，她有授权 |
| `demo_qa_view` | 质量安全部 / viewer | 同部门、同样有部门授权，但**敏感度上限 1**，检测报告仍然看不到；且不能上传 |
| `demo_proc` | 采购物资部 / user | 自己部门，但有一份采购合同被**显式拒绝**（deny 优先于部门可见） |
| `demo_hq` | 行政人事部 / user | 制度类文档多为全公司可见，所以他能看到别的部门也会引用的制度 |

口令统一 `demo123`，只用于演示库。
"""
from __future__ import annotations

import hashlib
import time
import uuid

from webapp.perm import schema

DEMO_PASSWORD = "demo123"

DEMO_USERS: list[tuple[str, str, str, str]] = [
    # username, display_name, dept_code, role
    ("demo_legal", "张岚", "legal", "user"),
    ("demo_legal2", "李锐", "legal", "user"),
    ("demo_eng", "王岩", "eng", "dept_admin"),
    ("demo_qa", "陈静", "qa", "user"),
    ("demo_qa_view", "赵倩", "qa", "viewer"),
    ("demo_proc", "孙浩", "proc", "user"),
    ("demo_hq", "周敏", "hq", "user"),
]

# 演示语料的目录 → 部门。目录名与 kg 演示语料一致（demo_corpus.FOLDER_ORDER）
FOLDER_DEPT: dict[str, str] = {
    "01 合同与法务": "legal",
    "02 工程与技术": "eng",
    "03 质量与安全": "qa",
    "04 采购与物资": "proc",
    "05 行政与制度": "hq",
}

# 逐篇的例外：默认是「部门内可见、internal(1)」，这里只列不一样的
DOC_POLICY: dict[str, dict] = {
    "施工总承包合同（HD-2024-018）.txt": {"sensitivity": 3},          # 86,500,000 元，conf
    "主体结构实体检测报告.txt": {"sensitivity": 3},                    # 检测结论，conf
    "附件3 工程量清单汇总表.txt": {"visibility": "private",
                                "owner": "demo_legal"},             # 仅经办人
    "安全生产管理制度.txt": {"visibility": "company"},                  # 全公司
    "员工考勤管理办法.txt": {"visibility": "company"},
    "费用报销管理办法.txt": {"visibility": "company"},
    "项目周例会纪要（第24周）.txt": {"visibility": "company"},
}

# 三条授权，各演示一件事
GRANTS: list[dict] = [
    {"subject_type": "user", "subject_id": "demo_legal", "filename": "施工总承包合同（HD-2024-018）.txt",
     "effect": "allow", "reason": "合同经办人：金额与付款条款需其掌握"},
    {"subject_type": "user", "subject_id": "demo_qa", "filename": "主体结构实体检测报告.txt",
     "effect": "allow", "reason": "检测报告签发人"},
    {"subject_type": "user", "subject_id": "demo_proc", "filename": "钢筋采购合同（HD-2024-031）.txt",
     "effect": "deny", "reason": "该供应商关联方回避（合规要求）"},
]


def _hash(pw: str) -> tuple[str, str]:
    salt = uuid.uuid4().hex
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), 100_000)
    return salt, dk.hex()


def run(conn) -> dict:
    """幂等：账号 upsert、文档策略回填、授权按 id 前缀重建。"""
    schema.ensure(conn)
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    dept_names = {d[0]: d[1] for d in schema.DEPARTMENTS}

    for username, display, code, role in DEMO_USERS:
        salt, dk = _hash(DEMO_PASSWORD)
        conn.execute(
            "INSERT INTO users(id,username,email,password_salt,password_hash,role,"
            "department,department_code,display_name,created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT (username) DO UPDATE SET role=EXCLUDED.role, "
            "department=EXCLUDED.department, department_code=EXCLUDED.department_code, "
            "display_name=EXCLUDED.display_name",
            (uuid.uuid4().hex, username, f"{username}@demo.local", salt, dk, role,
             dept_names.get(code, "未分配"), code, display, now),
        )

    # 1) 先按目录把 26 篇演示文档落到部门，可见范围回默认值
    n_docs = 0
    for folder, code in FOLDER_DEPT.items():
        cur = conn.execute(
            "UPDATE documents SET department_code=?, visibility='dept', sensitivity=1 "
            "WHERE scope_json->>'kg_demo' = 'true' AND scope_json->>'folder' = ?",
            (code, folder),
        )
        n_docs += cur.rowcount or 0

    # 2) 再打例外（敏感度 / 可见范围 / 所有者）
    for filename, pol in DOC_POLICY.items():
        sets, params = [], []
        if "sensitivity" in pol:
            sets.append("sensitivity=?")
            params.append(pol["sensitivity"])
        if "visibility" in pol:
            sets.append("visibility=?")
            params.append(pol["visibility"])
        if "owner" in pol:
            row = conn.execute("SELECT id FROM users WHERE username=?", (pol["owner"],)).fetchone()
            if row:
                sets.append("owner_id=?")
                params.append(row["id"])
        if not sets:
            continue
        params.append(filename)
        conn.execute(
            f"UPDATE documents SET {', '.join(sets)} "
            f"WHERE scope_json->>'kg_demo'='true' AND filename=?",
            params,
        )

    # 3) 授权：删掉旧的 demo 授权再插，避免改文件后残留失效行
    conn.execute("DELETE FROM acl_grants WHERE id LIKE 'g-demo-%'")
    n_grants = 0
    for g in GRANTS:
        doc = conn.execute(
            "SELECT id FROM documents WHERE filename=? AND scope_json->>'kg_demo'='true'",
            (g["filename"],)).fetchone()
        if not doc:
            continue
        # subject_id 必须是**用户 id**，不是登录名：判定时比的是 session 里的 id，
        # 存成用户名会让授权静默失效（第一版就这么错过，页面显示"敏感度超限"）。
        subject_id = g["subject_id"]
        if g["subject_type"] == "user":
            u = conn.execute("SELECT id FROM users WHERE username=?", (subject_id,)).fetchone()
            if not u:
                continue
            subject_id = u["id"]
        conn.execute(
            "INSERT INTO acl_grants(id,subject_type,subject_id,resource_type,resource_id,"
            "scope,action,effect,reason,created_at) VALUES (?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT DO NOTHING",
            (f"g-demo-{uuid.uuid4().hex[:8]}", g["subject_type"], subject_id,
             "document", doc["id"], "document", "read", g["effect"], g["reason"], now),
        )
        n_grants += 1

    conn.commit()
    # 统计：按部门数一遍，方便脚本输出与页面抬头对照
    rows = conn.execute(
        "SELECT d.department_code AS code, COUNT(*) AS n FROM documents d "
        "WHERE d.scope_json->>'kg_demo'='true' GROUP BY 1 ORDER BY 1"
    ).fetchall()
    return {"users": len(DEMO_USERS), "docs_touched": n_docs, "grants": n_grants,
            "by_dept": {r["code"]: r["n"] for r in rows}}
