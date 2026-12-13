"""向量存储适配层的契约用例。

为什么单独开一个文件：`vectorstore` 是「换库不动业务」的接缝，它的价值全在
**三个实现行为一致 + milvus 未就绪时降级留痕**这两件事上。这两条只要有一条悄悄坏了，
等真接 Milvus 那天才会发现，代价是整条检索链路重调——那时改的是生产，现在改的是一个空壳。
"""
from __future__ import annotations

import json

import pytest

from webapp import db, providers, rag, settings, vectorstore

DIM = 1024
MODEL = "stub-1024"
CACHE_KEY = f"external:{MODEL}"


def _vec(first: float, second: float = 0.0) -> list[float]:
    v = [0.0] * DIM
    v[0], v[1] = first, second
    return v


class _StubEmbedding:
    def __init__(self, vec: list[float]):
        self._vec = vec

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [list(self._vec) for _ in texts]


@pytest.fixture()
def seeded(monkeypatch):
    rows = [("vs-a", _vec(1.0, 0.0)), ("vs-b", _vec(0.9, 0.1)), ("vs-c", _vec(0.0, 1.0))]
    conn = db.get_conn()
    try:
        for cid, v in rows:
            conn.execute(
                "INSERT INTO chunk_embeddings(chunk_id, model, dim, vec, embedding, updated_at) "
                "VALUES (?,?,?,?,?::vector, now()) "
                "ON CONFLICT(chunk_id, model) DO UPDATE SET vec=excluded.vec, embedding=excluded.embedding",
                (cid, CACHE_KEY, DIM, json.dumps(v), json.dumps(v)),
            )
        conn.commit()
    finally:
        conn.close()

    cfg = {
        "embedding_provider": "external",
        "external_embedding_base_url": "http://stub.invalid/v1",
        "external_embedding_model": MODEL,
        "rerank_provider": "off",
    }
    monkeypatch.setattr(settings, "get_all", lambda: cfg)
    monkeypatch.setattr(providers, "get_embedding", lambda _cfg: _StubEmbedding(_vec(1.0, 0.0)))
    cands = [{"chunk_id": cid, "doc_id": "d", "idx": i, "text": f"t{i}", "title": "t"}
             for i, (cid, _) in enumerate(rows)]
    yield cfg, cands

    conn = db.get_conn()
    try:
        conn.execute("DELETE FROM chunk_embeddings WHERE model = ?", (CACHE_KEY,))
        conn.commit()
    finally:
        conn.close()


# ---------------------------------------------------------------- 接口契约

def test_three_backends_are_registered():
    names = [vectorstore.get_store(n).name for n in vectorstore.BACKENDS]
    assert names == ["pgvector", "python", "milvus"]


def test_every_backend_reports_status():
    for b in vectorstore.describe_backends():
        assert set(b) == {"backend", "available", "reason", "config"}
        assert isinstance(b["available"], bool)
        assert b["reason"], f"{b['backend']} 必须说明原因，哪怕是「已就绪」"


def test_milvus_is_a_skeleton_not_a_broken_import():
    """预留位的判定标准：能取到实例、能报原因、调用抛明确异常，而不是 ImportError。

    注意 `available()` 恒 False，与「配置齐不齐」无关：本机 `.env` 有 MILVUS_URI、
    venv 有 pymilvus，条件已经满足，但实现体是空壳，所以它仍然不可用。
    """
    store = vectorstore.get_store("milvus")
    assert isinstance(store, vectorstore.MilvusVectorStore)
    assert store.available() is False
    reason = store.status()["reason"]
    assert ("未配置" in reason) or ("未接入" in reason)
    with pytest.raises(vectorstore.MilvusUnavailable):
        store.search(query_vec=_vec(1.0), chunk_ids=["x"], model=MODEL, limit=1)
    with pytest.raises(vectorstore.MilvusUnavailable):
        store.upsert([("x", _vec(1.0))], model=MODEL, now="2026-11-30T00:00:00Z")


def test_milvus_config_is_visible_without_leaking_token(monkeypatch):
    monkeypatch.setenv("MILVUS_URI", "http://127.0.0.1:19530")
    monkeypatch.setenv("MILVUS_TOKEN", "super-secret")
    st = vectorstore.get_store("milvus").status()
    assert st["config"]["uri"] == "http://127.0.0.1:19530"
    assert st["config"]["token"] == "***"
    assert "super-secret" not in json.dumps(st)


def test_python_backend_does_not_do_storage_search():
    with pytest.raises(vectorstore.VectorStoreError):
        vectorstore.get_store("python").search(query_vec=_vec(1.0), chunk_ids=["x"],
                                               model=MODEL, limit=1)


# ---------------------------------------------------------------- pgvector 真表

def test_pgvector_search_roundtrip(seeded):
    _, cands = seeded
    store = vectorstore.get_store("pgvector")
    ids = [c["chunk_id"] for c in cands]
    score = store.search(query_vec=_vec(1.0, 0.0), chunk_ids=ids,
                         model=CACHE_KEY, limit=len(ids))
    assert score["vs-a"] == pytest.approx(1.0, abs=1e-9)
    assert score["vs-c"] == pytest.approx(0.0, abs=1e-9)


def test_pgvector_upsert_and_delete(seeded):
    store = vectorstore.get_store("pgvector")
    cid = "vs-tmp"
    assert store.upsert([(cid, _vec(0.5, 0.5))], model=CACHE_KEY,
                        now="2026-11-30T00:00:00Z") == 1
    assert cid in store.search(query_vec=_vec(1.0), chunk_ids=[cid],
                               model=CACHE_KEY, limit=1)
    assert store.delete(chunk_ids=[cid]) == 1
    assert store.search(query_vec=_vec(1.0), chunk_ids=[cid],
                        model=CACHE_KEY, limit=1) == {}


# ---------------------------------------------------------------- 与 rag 的接缝

def test_rag_recognizes_milvus(monkeypatch):
    monkeypatch.setenv("WEBAPP_VECTOR_BACKEND", "milvus")
    assert rag.vector_backend() == "milvus"


def test_milvus_falls_back_to_pgvector_with_a_note(seeded, monkeypatch):
    """配了 milvus 但没接入：必须走 pgvector 且 mode 里留痕，不能静默、不能退到 python。"""
    cfg, cands = seeded
    monkeypatch.setenv("WEBAPP_VECTOR_BACKEND", "milvus")
    ranked, note = rag._semantic_rank("任意问题", [dict(c) for c in cands], cfg)
    assert note.startswith("milvus_unavailable_fallback_pgvector:MilvusUnavailable")
    assert ranked[0]["chunk_id"] == "vs-a"
    assert ranked[0]["score"] > ranked[1]["score"]
