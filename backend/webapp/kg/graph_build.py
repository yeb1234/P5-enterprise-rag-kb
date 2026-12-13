"""Graph 层：文档 ↔ 实体 的提及网络，以及由共享实体**投影**出的文档间关系。

## 与 `agent/retriever/kgraph` 的关系（不是替代）

那边是在 **chunk 级**建图，服务检索：术语 → 共现邻居 → 提到邻居的分块，走 Neo4j。
这里是在 **document 级**建图，服务「知识资产长什么样」：这篇文件和哪几篇共享同一个项目、
同一份标准、同一个供应商。两张图的粒度、用途、存储都不同，同时存在是有意的：
检索要细，治理要粗。把两者合并会逼着检索去扫文档级稀疏边，得不偿失。

## 为什么实体只认四类

组织、标准号、项目名、责任人。这四类天然**跨文档重复**，共享才有意义；
金额、日期、编号基本只属于一篇文档，做节点只会得到一堆度数为 1 的点，把图撑大但没信息。
术语级 n-gram 也不在这里做——那是 `kgraph.terms` 的事，它的口径是「≥2 段文本」，
放到文档级会退化成「所有文档都提到施工」，边权全糊在一起。

## 增量口径

- 节点：按 doc 增量。删这篇的提及、重写这篇的提及，再刷新受影响实体的 df。
- 文档间边：只重算「受影响的文档对」——本篇 vs 共享过实体的其它篇。
  不做全量两两比较，否则每加一篇就要 O(N²)。
"""
from __future__ import annotations

import math
import re
import unicodedata

from . import wiki_links

ORG_RE = re.compile(r"[\u4e00-\u9fff]{2,16}(?:股份有限公司|有限责任公司|有限公司|集团|建设局|设计院|研究院|监理公司)")
PROJECT_RE = re.compile(r"[\u4e00-\u9fff]{2,18}(?:项目|工程)")
PERSON_RE = re.compile(r"(?:编制人|检查人|责任人|记录人|项目经理|技术负责人)[：:]\s*([\u4e00-\u9fff]{2,4})")

_KIND_NAME = {"org": "组织", "std": "标准", "project": "项目", "person": "责任人"}

# 泛称不是实体：「本项目」「该工程」指代的是正在说的这篇，连出去只会把所有文档串成一团。
_PROJECT_STOP = ("本项目", "该项目", "本工程", "该工程", "此项", "上述", "各项目", "全部工程")


def _norm(name: str, kind: str) -> str:
    s = unicodedata.normalize("NFKC", name or "").lower()
    s = re.sub(r"[\s\u3000（）()、，,。.:：;；\-—_/]", "", s)
    if kind == "project":
        # 「…一期工程」和「…一期项目」是同一个东西，不合并会得到两个孤立节点。
        for suf in ("工程", "项目"):
            if s.endswith(suf) and len(s) > len(suf) + 3:
                s = s[: -len(suf)]
    return s


def extract_entities(text: str) -> list[dict]:
    """从正文抽四类实体，返回 [{name, kind, norm, hits}]，同 norm 合并计数。"""
    text = text or ""
    found: dict[str, dict] = {}

    def add(name: str, kind: str):
        name = name.strip(" 　、，。；:：")
        if len(name) < 3:
            return
        if kind == "project" and any(name.startswith(s) for s in _PROJECT_STOP):
            return
        key = f"{kind}:{_norm(name, kind)}"
        if not key.split(":", 1)[1]:
            return
        if key in found:
            found[key]["hits"] += 1
        else:
            found[key] = {"name": name, "kind": kind, "norm": _norm(name, kind), "hits": 1}

    for m in ORG_RE.finditer(text):
        add(m.group(0), "org")
    for m in wiki_links.STD_RE.finditer(text):
        add(m.group(1), "std")
    for m in PROJECT_RE.finditer(text):
        add(m.group(0), "project")
    for m in PERSON_RE.finditer(text):
        add(m.group(1), "person")

    return sorted(found.values(), key=lambda x: (-x["hits"], x["name"]))


def entity_kind_label(kind: str) -> str:
    return _KIND_NAME.get(kind, kind)


def _weights(shared: int, df_a: int, df_b: int) -> float:
    """边权：共享实体数 / sqrt(df_a · df_b)。

    除以两边度数的几何平均，是为了压掉「什么都提到」的大文档：一篇总设计说明和谁都共享
    五个实体，若不归一化，它会成为全图的中心，把真正的强关联（同一份验收单的两个引用方）盖住。
    这个口径与 `kgraph` 里共现边的 `w/sqrt(df_a*df_b)` 一致，两处不要各写一套。
    """
    return round(shared / math.sqrt(max(df_a, 1) * max(df_b, 1)), 4)


def sync_doc_entities(conn, doc_id: str, text: str) -> int:
    """重写一篇文档的实体提及，返回写入的提及条数。df 由调用方统一刷新。"""
    ents = extract_entities(text)
    conn.execute("DELETE FROM kg_doc_entities WHERE doc_id = ?", (doc_id,))
    if not ents:
        return 0
    for e in ents:
        row = conn.execute(
            "INSERT INTO kg_entities (id, name, norm, kind, df) VALUES (?, ?, ?, ?, 0) "
            "ON CONFLICT (norm, kind) DO UPDATE SET name = EXCLUDED.name RETURNING id",
            (f"ent_{abs(hash(e['norm'] + '|' + e['kind'])) % (10 ** 12):012x}", e["name"], e["norm"], e["kind"]),
        ).fetchone()
        conn.execute(
            "INSERT INTO kg_doc_entities (doc_id, entity_id, hits) VALUES (?, ?, ?) "
            "ON CONFLICT (doc_id, entity_id) DO UPDATE SET hits = EXCLUDED.hits",
            (doc_id, row["id"], e["hits"]),
        )
    return len(ents)


def refresh_df(conn) -> int:
    """按 kg_doc_entities 重算每个实体的 df（被多少篇文档提到）。返回实体总数。"""
    conn.execute(
        "UPDATE kg_entities e SET df = COALESCE(sub.n, 0) "
        "FROM (SELECT entity_id, COUNT(*) AS n FROM kg_doc_entities GROUP BY entity_id) sub "
        "WHERE e.id = sub.entity_id"
    )
    conn.execute("UPDATE kg_entities SET df = 0 WHERE id NOT IN (SELECT entity_id FROM kg_doc_entities)")
    # 没人提到的实体留着无害，但会撑大图。清掉，保证 kg_entities 与提及表一致。
    conn.execute("DELETE FROM kg_entities WHERE df = 0")
    return conn.execute("SELECT COUNT(*) AS n FROM kg_entities").fetchone()["n"]


def rebuild_doc_relations(conn, doc_ids: list[str], *, top_k: int = 8) -> int:
    """重算这批文档的「共享实体」边。只碰这些文档参与的边，其它边不动。"""
    if not doc_ids:
        return 0
    marks = ",".join("?" for _ in doc_ids)
    conn.execute(
        f"DELETE FROM kg_doc_relations WHERE kind = 'co_entity' AND (src_doc_id IN ({marks}) OR dst_doc_id IN ({marks}))",
        tuple(doc_ids) + tuple(doc_ids),
    )

    written = 0
    for doc_id in doc_ids:
        rows = conn.execute(
            """
            SELECT de2.doc_id AS other, COUNT(*) AS shared,
                   array_agg(e.name ORDER BY e.df ASC) AS names
            FROM kg_doc_entities de1
            JOIN kg_doc_entities de2 ON de2.entity_id = de1.entity_id AND de2.doc_id <> de1.doc_id
            JOIN kg_entities e ON e.id = de1.entity_id
            WHERE de1.doc_id = ?
            GROUP BY de2.doc_id
            HAVING COUNT(*) >= 2
            ORDER BY COUNT(*) DESC, de2.doc_id
            LIMIT ?
            """,
            (doc_id, top_k),
        ).fetchall()
        if not rows:
            continue
        df_a = conn.execute(
            "SELECT COUNT(*) AS n FROM kg_doc_entities WHERE doc_id = ?", (doc_id,)
        ).fetchone()["n"]
        for r in rows:
            other = r["other"]
            shared = r["shared"]
            df_b = conn.execute(
                "SELECT COUNT(*) AS n FROM kg_doc_entities WHERE doc_id = ?", (other,)
            ).fetchone()["n"]
            names = list(r["names"] or [])[:3]
            conn.execute(
                "INSERT INTO kg_doc_relations (id, src_doc_id, dst_doc_id, kind, label, weight, evidence, updated_at) "
                "VALUES (?, ?, ?, 'co_entity', ?, ?, ?, now()) "
                "ON CONFLICT (src_doc_id, dst_doc_id, kind) DO UPDATE SET "
                "label = EXCLUDED.label, weight = EXCLUDED.weight, evidence = EXCLUDED.evidence, updated_at = now()",
                (
                    f"rel_{abs(hash(doc_id + other + 'co')) % (10 ** 12):012x}",
                    doc_id,
                    other,
                    "共享 " + "、".join(names),
                    _weights(shared, df_a, df_b),
                    f"共同提及 {shared} 个实体：" + "、".join(names),
                ),
            )
            written += 1
    return written


def doc_entities(conn, doc_id: str, *, limit: int = 40) -> list[dict]:
    rows = conn.execute(
        "SELECT e.id, e.name, e.kind, e.df, de.hits FROM kg_doc_entities de "
        "JOIN kg_entities e ON e.id = de.entity_id WHERE de.doc_id = ? "
        "ORDER BY e.kind, e.df DESC, e.name LIMIT ?",
        (doc_id, limit),
    ).fetchall()
    return [dict(r.as_dict()) for r in rows]


def top_entities(conn, *, limit: int = 20) -> list[dict]:
    rows = conn.execute(
        "SELECT e.id, e.name, e.kind, e.df FROM kg_entities e WHERE e.df >= 2 "
        "ORDER BY e.df DESC, e.name LIMIT ?",
        (limit,),
    ).fetchall()
    return [dict(r.as_dict()) for r in rows]
