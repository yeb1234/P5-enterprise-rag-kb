"""`webapp.kg`：文档级三层知识视图（本体 / 引用 / 实体图）。

对外只暴露函数，路由在 `webapp/routers_kg.py`。
"""
from . import graph_build, ontology, pipeline, schema, wiki_links

__all__ = ["graph_build", "ontology", "pipeline", "schema", "wiki_links"]
