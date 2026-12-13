"""部门权限的表结构：**幂等 DDL + 部门树种子**。

## 为什么 DDL 也在 Python 里

`scripts/pg_init.sql` 是建库的事实源，但容器首次建卷才执行它；给已经跑起来的库补列，
只能走运行时。两处都写会漂移，所以这里的规则是：

- `pg_init.sql` 里**只放最终结构**（新库一次到位，别人读 SQL 就能看懂全貌）；
- `perm.schema.ensure()` 里放**等价的幂等语句**（老库补列），启动时执行一次，几十毫秒。

与 `kg/schema.py` 同一套做法。

## 三个字段各自解决什么

| 字段 | 位置 | 取值 |
|---|---|---|
| `department_code` | users / documents | `legal` `eng` `qa` `proc` `hq`；文档为空表示「未分配」 |
| `visibility` | documents | `company` 全公司 / `dept` 部门内 / `private` 仅本人 |
| `sensitivity` | documents | 0 public / 1 internal / 2 dept / 3 confidential |

`acl_grants` 是显式授权表：`subject_type` 支持 user / department / role，
`effect` 只有 allow / deny，deny 永远优先。它同时承担两个职责：敏感度超限的例外放行、
以及「同部门两个人，差别只在一条授权」这类演示。
"""
from __future__ import annotations

# 部门树：两级够了。qa 挂在 eng 下，是为了演示 dept_admin 的子树可见。
DEPARTMENTS: list[tuple[str, str, str | None, str]] = [
    # code, name, parent_code, path
    ("legal", "合同法务部", None, "/legal"),
    ("eng", "工程技术部", None, "/eng"),
    ("qa", "质量安全部", "eng", "/eng/qa"),
    ("proc", "采购物资部", None, "/proc"),
    ("hq", "行政人事部", None, "/hq"),
]

_DDL = """
CREATE TABLE IF NOT EXISTS departments (
    code        text PRIMARY KEY,
    name        text NOT NULL,
    parent_code text,
    path        text NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE users     ADD COLUMN IF NOT EXISTS department_code text;
ALTER TABLE users     ADD COLUMN IF NOT EXISTS display_name    text;
ALTER TABLE documents ADD COLUMN IF NOT EXISTS department_code text;
ALTER TABLE documents ADD COLUMN IF NOT EXISTS visibility      text NOT NULL DEFAULT 'dept';
ALTER TABLE documents ADD COLUMN IF NOT EXISTS sensitivity     integer NOT NULL DEFAULT 1;
CREATE INDEX IF NOT EXISTS ix_documents_dept ON documents(department_code);
CREATE TABLE IF NOT EXISTS acl_grants (
    id            text PRIMARY KEY,
    subject_type  text NOT NULL,
    subject_id    text NOT NULL,
    resource_type text NOT NULL DEFAULT 'document',
    resource_id   text,
    scope         text NOT NULL DEFAULT 'document',
    action        text NOT NULL DEFAULT 'read',
    effect        text NOT NULL DEFAULT 'allow',
    reason        text NOT NULL DEFAULT '',
    created_at    timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_acl_grant
    ON acl_grants(subject_type, subject_id, resource_type, resource_id, action, effect);
CREATE INDEX IF NOT EXISTS ix_acl_subject ON acl_grants(subject_type, subject_id);
"""


def ensure(conn) -> dict:
    """建表 + 补列 + 种部门树。幂等：重复调用不报错、不覆盖已改过的部门名。"""
    conn.executescript(_DDL)
    for code, name, parent, path in DEPARTMENTS:
        conn.execute(
            "INSERT INTO departments(code,name,parent_code,path) VALUES (?,?,?,?) "
            "ON CONFLICT (code) DO NOTHING",
            (code, name, parent, path),
        )
    # 老库的 users.department 是中文自由文本，做一次回填：名称能对上就补 code
    conn.execute(
        "UPDATE users SET department_code = d.code FROM departments d "
        "WHERE users.department_code IS NULL AND users.department = d.name"
    )
    # 没有部门归属的旧文档一律收成「仅本人可见」：以前非管理员只能看自己上传的，
    # 现在若让它们保持 dept 可见却 department_code 为空，谁都不该看见，
    # 挂在那里既不是灰也不是白。收成 private 与旧行为等价；演示语料由 seed 另行赋部门。
    conn.execute(
        "UPDATE documents SET visibility='private' "
        "WHERE department_code IS NULL AND visibility='dept' "
        "AND COALESCE(scope_json->>'kg_demo','false') <> 'true'"
    )
    conn.commit()
    rows = conn.execute("SELECT code,name,parent_code,path FROM departments ORDER BY path").fetchall()
    return {"departments": [dict(r.as_dict()) for r in rows]}
