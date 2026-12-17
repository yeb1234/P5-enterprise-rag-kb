"""向量存储适配层：一个接口，两个实现，业务代码只认接口。

## 现在的状态（2026-11-30）

| 实现 | 状态 | 用途 |
|---|---|---|
| `pgvector` | **在生产跑**，默认后端 | `chunk_embeddings.embedding` 二进制列 + `<=>` 排序 |
| `python` | 保留 | 历史实现，仅作回滚与对拍基线（见 `rag._semantic_rank_py`） |
| `milvus` | **预留位** | 接口齐、工厂齐、降级齐，但没有 SDK 也没有实例，`available()` 恒 False |

## 为什么现在就留

换向量库不改业务代码的前提，是**接缝在第一天就画出来**。等真要接的时候，
`rag.py` 里那三处 INSERT 和一条排序 SQL 已经长进检索主链路，
再抽就得动召回、动评测、动降级——那时候改的是「生产链路」，现在改的是「一个空壳」。

## 为什么 milvus 的实现体是空的

`available()` 检查两件事：`pymilvus` 能不能 import、`MILVUS_URI` 配没配。
任一不满足就返回 False，`search/upsert` 抛 `MilvusUnavailable`。
上层拿到这个异常**不能静默吞掉**：`rag._semantic_rank` 会降级到 pgvector，
并在 `mode` 里写 `milvus_unavailable_fallback_pgvector:...`，让「你配了 milvus 但没生效」
这件事在检索结果里可见，而不是查了半天不知道为什么没走新库。

## 接口约定

`search()` 只负责「给一批 chunk_id，返回 chunk_id → 余弦相似度」。
**过滤（权限、词法门禁、新鲜度）发生在调用方**，不在适配层——
向量库不该知道「谁能看哪份文档」，那是 ACL 的事，混进来会让换库变成换权限模型。
"""
from __future__ import annotations

import json
import logging
import os
from abc import ABC, abstractmethod
from typing import Any

from webapp import db

log = logging.getLogger("webapp.vectorstore")

# 后端名 → 中文说明。放这里而不是 UI：状态接口与文档引用同一份事实源。
BACKENDS = ("pgvector", "python", "milvus")

DEFAULT_MILVUS_COLLECTION = "kb_chunks"
DEFAULT_MILVUS_METRIC = "COSINE"


class VectorStoreError(RuntimeError):
    """适配层的基类异常。上层可以只捕这一类，不必知道具体后端。"""


class MilvusUnavailable(VectorStoreError):
    """Milvus 未就绪：没装 SDK、没配地址、或连不上。**必须带原因**，否则没法排查。"""


class VectorStore(ABC):
    """向量存储接口。新增后端只需实现这五个方法，`rag.py` 一行不用改。"""

    name: str = "base"

    @abstractmethod
    def available(self) -> bool:
        """这个后端现在能不能用。False 时调用方应降级而不是崩。"""

    @abstractmethod
    def status(self) -> dict:
        """给运维看的状态：后端名、可用性、原因、非敏感配置。"""

    @abstractmethod
    def search(self, *, query_vec: list[float], chunk_ids: list[str],
               model: str, limit: int | None = None) -> dict[str, float]:
        """在 `chunk_ids` 范围内按余弦相似度排序，返回 chunk_id → score。

        限定范围而不是全库 top-k 是刻意的：候选集已经被词法门禁和权限缩过，
        在这批里做精确排序，召回与旧实现逐条一致（便于 A13 对拍）。
        """

    @abstractmethod
    def upsert(self, rows: list[tuple[str, list[float]]], *, model: str,
               now: str, conn: Any = None) -> int:
        """写入/更新向量。`rows` 是 [(chunk_id, vec)]。返回实际写入条数。

        `conn` 可选：入库链路要把「写 chunks + 写向量 + 置 ready」放进同一个事务，
        传连接时复用调用方事务（不 commit / 不 close）；不传则自行借还连接。
        """

    @abstractmethod
    def delete(self, *, chunk_ids: list[str] | None = None,
               doc_id: str | None = None) -> int:
        """删除向量。按 chunk 或按文档二选一。返回删除条数。"""


# ---------------------------------------------------------------- pgvector

class PgVectorStore(VectorStore):
    """默认实现：向量就存在业务库里，一条 SQL 搞定过滤 + 排序。

    优点是没有第二套存储要运维、事务与业务数据天然一致；
    缺点是向量与业务表共库，千万级以后要单独扩实例。
    """

    name = "pgvector"

    def available(self) -> bool:
        # 能拿到连接就算可用；扩展缺失时 search 会抛，由上层降级
        try:
            conn = db.get_conn()
            try:
                conn.execute("SELECT 1").fetchone()
            finally:
                conn.close()
            return True
        except Exception:  # noqa: BLE001
            return False

    def status(self) -> dict:
        ok = self.available()
        return {
            "backend": self.name,
            "available": ok,
            "reason": "连接正常（chunk_embeddings）" if ok else "数据库连接不可用",
            "config": {"column": "chunk_embeddings.embedding", "metric": "cosine"},
        }

    def search(self, *, query_vec: list[float], chunk_ids: list[str],
               model: str, limit: int | None = None) -> dict[str, float]:
        if not chunk_ids:
            return {}
        qjson = json.dumps(query_vec)
        conn = db.get_conn()
        try:
            rows = conn.execute(
                "SELECT chunk_id, 1 - (embedding <=> ?::vector) AS score "
                "FROM chunk_embeddings "
                "WHERE model = ? AND chunk_id = ANY(?) AND embedding IS NOT NULL "
                # chunk_id 作次级键：同分时顺序固定，否则物理顺序变化会让同一 query
                # 跑出不同的 nDCG（实测两次同参差异 0.0015~0.0026）
                "ORDER BY embedding <=> ?::vector, chunk_id LIMIT ?",
                (qjson, model, chunk_ids, qjson, limit or len(chunk_ids)),
            ).fetchall()
        finally:
            conn.close()
        return {r["chunk_id"]: float(r["score"] or 0.0) for r in rows}

    def upsert(self, rows: list[tuple[str, list[float]]], *, model: str,
               now: str, conn: Any = None) -> int:
        if not rows:
            return 0
        own_conn = conn is None
        if own_conn:
            conn = db.get_conn()
        try:
            # 双写：vec（历史文本形态，回滚与对拍用）+ embedding（binary，检索用）。
            # `?::vector` 直接吃 JSON 数组文本；executemany 把 N 次往返压成一次批量。
            conn.executemany(
                "INSERT INTO chunk_embeddings(chunk_id, model, dim, vec, embedding, updated_at) "
                "VALUES (?,?,?,?,?::vector,?) "
                "ON CONFLICT(chunk_id, model) DO UPDATE SET dim=excluded.dim, vec=excluded.vec, "
                "embedding=excluded.embedding, updated_at=excluded.updated_at",
                [(cid, model, len(vec), json.dumps(vec), json.dumps(vec), now)
                 for cid, vec in rows],
            )
            if own_conn:
                conn.commit()
        except Exception:
            if own_conn:
                try:
                    conn.rollback()
                except Exception:
                    pass
            raise
        finally:
            if own_conn:
                conn.close()
        return len(rows)

    def delete(self, *, chunk_ids: list[str] | None = None,
               doc_id: str | None = None) -> int:
        if not chunk_ids and not doc_id:
            return 0
        conn = db.get_conn()
        try:
            if chunk_ids:
                n = conn.execute(
                    "DELETE FROM chunk_embeddings WHERE chunk_id = ANY(?)", (chunk_ids,)
                ).rowcount
            else:
                n = conn.execute(
                    "DELETE FROM chunk_embeddings WHERE chunk_id IN "
                    "(SELECT id FROM chunks WHERE doc_id = ?)", (doc_id,)
                ).rowcount
            conn.commit()
        finally:
            conn.close()
        return int(n or 0)

    def stats(self) -> dict:
        conn = db.get_conn()
        try:
            row = conn.execute(
                "SELECT count(*) AS total, count(DISTINCT model) AS models "
                "FROM chunk_embeddings"
            ).fetchone()
        finally:
            conn.close()
        return {"vectors": int(row["total"] or 0), "models": int(row["models"] or 0)}


# ---------------------------------------------------------------- milvus

class MilvusVectorStore(VectorStore):
    """预留实现。**方法体故意保持最小**：真正接的时候按这里的签名填即可。

    接入清单（按顺序做，每一步都能单独验证）：
    1. `pip install pymilvus`，把版本钉在 requirements 里；
    2. `MILVUS_URI` 指到实例（`http://127.0.0.1:19530` 或 Zilliz 的 https 地址）；
    3. 集合 schema：`id VARCHAR(64) PK` / `model VARCHAR(128)` / `dim INT` /
       `embedding FLOAT_VECTOR(dim)`，索引 `IVF_FLAT` 或 `HNSW`，metric `COSINE`；
    4. `upsert()` 用 `collection.upsert`，主键拼 `f"{model}:{chunk_id}"`——
       同一 chunk 在不同 embedding 模型下必须是两条，否则切模型会互相覆盖；
    5. `search()` 的 `expr` 写 `model == "..." and id in [...]`，
       把候选范围下推到引擎，别拉回 Python 再过滤；
    6. 写完跑 `webapp/tests/test_vectorstore.py` 的契约用例，再过 `test_rag_pgvector.py`
       的双路对拍（同一批向量，pg 与 milvus 的先后必须一致）。
    """

    name = "milvus"

    def _config(self) -> dict:
        return {
            "uri": os.environ.get("MILVUS_URI", "").strip(),
            "token": os.environ.get("MILVUS_TOKEN", "").strip(),
            "collection": os.environ.get("MILVUS_COLLECTION",
                                         DEFAULT_MILVUS_COLLECTION).strip(),
            "metric": os.environ.get("MILVUS_METRIC", DEFAULT_MILVUS_METRIC).strip(),
            "dim": os.environ.get("MILVUS_DIM", "").strip(),
        }

    def _sdk(self):
        """延迟导入：没装 pymilvus 的环境不该因为 import 这个模块就崩。"""
        try:
            import pymilvus  # noqa: F401
            return pymilvus
        except Exception as e:  # noqa: BLE001
            raise MilvusUnavailable(f"pymilvus 未安装：{type(e).__name__}") from e

    def _reason(self) -> str:
        """为什么**不具备接入条件**（空串 = 条件齐了）。只验配置与 SDK，不建连。"""
        cfg = self._config()
        if not cfg["uri"]:
            return "未配置 MILVUS_URI"
        try:
            self._sdk()
        except MilvusUnavailable as e:
            return str(e)
        return ""

    def configured(self) -> bool:
        return not self._reason()

    def available(self) -> bool:
        """配置齐 ≠ 能用。

        `_reason()` 只证明「MILVUS_URI 配了 + pymilvus 装了」——本机二者都满足
        （`.env` 有 `MILVUS_URI`，venv 有 pymilvus，compose 里有 milvus profile），
        但这只说明**具备接入条件**，`search/upsert/delete` 仍是空壳，所以恒 False。

        接入时把这一行改成 `return self.configured() and self._ping()`，
        其余代码不用动——`rag` 与状态接口只认这个布尔值。
        """
        return False

    def status(self) -> dict:
        cfg = self._config()
        reason = self._reason()
        return {
            "backend": self.name,
            "available": self.available(),
            "reason": (
                "配置已就绪（MILVUS_URI + pymilvus），实现体未接入；"
                "接入清单见 webapp/vectorstore.py 的类注释"
                if not reason else reason
            ),
            "config": {
                "uri": cfg["uri"],
                # token 只报有没有，不回显：状态接口是给前端看的
                "token": "***" if cfg["token"] else "",
                "collection": cfg["collection"],
                "metric": cfg["metric"],
                "dim": cfg["dim"],
            },
        }

    def search(self, *, query_vec: list[float], chunk_ids: list[str],
               model: str, limit: int | None = None) -> dict[str, float]:
        raise MilvusUnavailable(
            f"Milvus 后端为预留位，尚未接入（{self._reason() or '接入清单见 vectorstore.py 类注释'}）"
        )

    def upsert(self, rows: list[tuple[str, list[float]]], *, model: str,
               now: str, conn: Any = None) -> int:
        raise MilvusUnavailable(
            "Milvus 后端为预留位，尚未接入；写路径仍走 pgvector"
        )

    def delete(self, *, chunk_ids: list[str] | None = None,
               doc_id: str | None = None) -> int:
        raise MilvusUnavailable("Milvus 后端为预留位，尚未接入")


class PythonVectorStore(VectorStore):
    """回滚基线：不做真实检索，由 `rag._semantic_rank_py` 直接在内存里算。

    这里只提供状态与写路径的转发，`search()` 明确抛错——
    因为「在 Python 里算余弦」需要把向量读回来，那是 `rag` 的职责，不是存储层。
    """

    name = "python"

    _pg = None

    def _delegate(self) -> PgVectorStore:
        # 写路径与 pg 一致：两种后端共用同一张表，切回去不用回填数据
        if PythonVectorStore._pg is None:
            PythonVectorStore._pg = PgVectorStore()
        return PythonVectorStore._pg

    def available(self) -> bool:
        return True

    def status(self) -> dict:
        return {
            "backend": self.name,
            "available": True,
            "reason": "历史实现，仅用于回滚与对拍；排序在 Python 侧完成",
            "config": {"storage": "chunk_embeddings（与 pgvector 同表）"},
        }

    def search(self, *, query_vec: list[float], chunk_ids: list[str],
               model: str, limit: int | None = None) -> dict[str, float]:
        raise VectorStoreError(
            "python 后端不做存储侧检索，请走 rag._semantic_rank_py"
        )

    def upsert(self, rows: list[tuple[str, list[float]]], *, model: str,
               now: str, conn: Any = None) -> int:
        return self._delegate().upsert(rows, model=model, now=now, conn=conn)

    def delete(self, *, chunk_ids: list[str] | None = None,
               doc_id: str | None = None) -> int:
        return self._delegate().delete(chunk_ids=chunk_ids, doc_id=doc_id)


# ---------------------------------------------------------------- 工厂

_INSTANCES: dict[str, VectorStore] = {}


def get_store(backend: str | None = None) -> VectorStore:
    """按名取实现。实例缓存，因为适配层无状态、每次 new 只是浪费。"""
    name = (backend or os.environ.get("WEBAPP_VECTOR_BACKEND", "pgvector")).strip().lower()
    if name not in BACKENDS:
        name = "pgvector"
    if name not in _INSTANCES:
        _INSTANCES[name] = {
            "pgvector": PgVectorStore,
            "python": PythonVectorStore,
            "milvus": MilvusVectorStore,
        }[name]()
    return _INSTANCES[name]


def describe_backends() -> list[dict]:
    """三个后端各报一次状态。给 `/api/runtime/status` 与运维页用。"""
    return [get_store(name).status() for name in BACKENDS]
