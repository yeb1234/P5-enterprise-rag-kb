"""三层表结构的**唯一**事实源：建表语句写在 Python 里，运行时幂等执行。

## 为什么不是 .sql 文件

试过两种放法都有洞：
- 放 `scripts/`：镜像不 COPY 这个目录，容器里读不到，只能靠人手动 psql 建表；
- 放 `scripts/pg_init.sql`：那只在**首次创建数据卷**时执行，已有环境改了不生效，
  想加表就得删卷重来。

写成 Python 常量 + `CREATE TABLE IF NOT EXISTS`，任何环境第一次调用 `ensure()`
都会补齐，重复执行无副作用，也不需要维护第二份 DDL。

## 口径（页面、文档、代码三处必须一致）

- Ontology = 文档的类型与属性（这篇是什么、有哪些关键字段）
- Wiki     = 文档之间的显式引用（《》、标准号、附件、文号）
- Graph    = 文档↔实体的提及，以及由共享实体投影出的文档级关系
"""
from __future__ import annotations

DDL = """
CREATE TABLE IF NOT EXISTS kg_doc_meta (
    doc_id           text PRIMARY KEY,
    folder_path      text NOT NULL DEFAULT '',
    folder_name      text NOT NULL DEFAULT '',
    doc_type         text NOT NULL DEFAULT 'other',
    type_confidence  real NOT NULL DEFAULT 0,
    type_reason      text NOT NULL DEFAULT '',
    attrs_json       jsonb NOT NULL DEFAULT '{}'::jsonb,
    updated_at       timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_kg_doc_folder ON kg_doc_meta(folder_path);
CREATE INDEX IF NOT EXISTS ix_kg_doc_type   ON kg_doc_meta(doc_type);

CREATE TABLE IF NOT EXISTS kg_wiki_links (
    id           text PRIMARY KEY,
    src_doc_id   text NOT NULL,
    dst_doc_id   text,
    target_text  text NOT NULL,
    kind         text NOT NULL,
    anchor       text NOT NULL DEFAULT '',
    confidence   real NOT NULL DEFAULT 0,
    resolved     boolean NOT NULL DEFAULT false,
    updated_at   timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_kg_wiki_src_target
    ON kg_wiki_links(src_doc_id, kind, target_text);
CREATE INDEX IF NOT EXISTS ix_kg_wiki_dst ON kg_wiki_links(dst_doc_id);

CREATE TABLE IF NOT EXISTS kg_entities (
    id         text PRIMARY KEY,
    name       text NOT NULL,
    norm       text NOT NULL,
    kind       text NOT NULL,
    df         integer NOT NULL DEFAULT 0,
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_kg_entity_norm_kind ON kg_entities(norm, kind);

CREATE TABLE IF NOT EXISTS kg_doc_entities (
    doc_id    text NOT NULL,
    entity_id text NOT NULL,
    hits      integer NOT NULL DEFAULT 1,
    PRIMARY KEY (doc_id, entity_id)
);
CREATE INDEX IF NOT EXISTS ix_kg_de_entity ON kg_doc_entities(entity_id);

CREATE TABLE IF NOT EXISTS kg_doc_relations (
    id         text PRIMARY KEY,
    src_doc_id text NOT NULL,
    dst_doc_id text NOT NULL,
    kind       text NOT NULL,
    label      text NOT NULL DEFAULT '',
    weight     real NOT NULL DEFAULT 1,
    evidence   text NOT NULL DEFAULT '',
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_kg_rel_triple
    ON kg_doc_relations(src_doc_id, dst_doc_id, kind);
CREATE INDEX IF NOT EXISTS ix_kg_rel_src ON kg_doc_relations(src_doc_id);
CREATE INDEX IF NOT EXISTS ix_kg_rel_dst ON kg_doc_relations(dst_doc_id);

CREATE TABLE IF NOT EXISTS kg_runs (
    id          text PRIMARY KEY,
    mode        text NOT NULL,
    started_at  timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    doc_count   integer NOT NULL DEFAULT 0,
    stats_json  jsonb NOT NULL DEFAULT '{}'::jsonb,
    error       text
);
"""


def ensure(conn) -> None:
    """幂等建表。每张都是 IF NOT EXISTS，可重复调用。"""
    conn.executescript(DDL)
