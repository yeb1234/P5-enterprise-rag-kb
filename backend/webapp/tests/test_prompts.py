"""提示词模板与配置清单的契约测试。

不连库：只验「常量齐不齐、渲染会不会误伤 JSON 花括号、schema 覆盖全不全」。
落库、发布、回滚这些要走 PG 的行为放在实库验证里做（见 docs/retrieval/settings-and-prompts.md）。
"""
from __future__ import annotations

import pytest

from webapp import prompts, settings


# ---------------- 模板常量 ----------------

def test_default_prompts_complete():
    assert len(prompts.DEFAULT_PROMPTS) == 14
    for key, body in prompts.DEFAULT_PROMPTS.items():
        assert body.strip(), f"{key} 正文是空的"
        assert key in prompts.NOTES, f"{key} 缺一句话说明"


def test_unknown_key_raises():
    """未知 key 必须显式报错，不能静默返回空串——空系统提示比报错更危险。"""
    with pytest.raises(KeyError):
        prompts.text("nope.not.exists")


def test_placeholder_regex_spares_json_braces():
    """`{"pages":[]}` 里的花括号不能被当成占位符。"""
    body = '输出 {"pages":[]}；业务场景：{scenario}'
    filled = prompts._PLACEHOLDER.sub(
        lambda m: "数控设备维护" if m.group(1) == "scenario" else m.group(0), body)
    assert filled == '输出 {"pages":[]}；业务场景：数控设备维护'


def test_qa_answer_keeps_data_boundary():
    """主问答系统提示必须保留数据边界段——提示词注入防护就落在这里。"""
    body = prompts.DEFAULT_PROMPTS["qa.answer.system"]
    assert "【数据边界】" in body
    assert "<<<DOC" in body and "<<<END_DOC>>>" in body


def test_extract_template_has_listing_slot():
    assert "{listing}" in prompts.DEFAULT_PROMPTS["kgraph.extract.user"]


def test_wiki_template_has_all_slots():
    body = prompts.DEFAULT_PROMPTS["wiki.build.user"]
    for slot in ("{scenario}", "{instruction}", "{sections}", "{listing}"):
        assert slot in body, f"缺占位符 {slot}"


def test_docai_semantic_keeps_double_braces():
    """这条在调用点走 str.format，字面 JSON 必须是 {{ }}，改成单花括号会直接抛异常。"""
    body = prompts.DEFAULT_PROMPTS["docai.semantic.user"]
    assert "{{" in body
    assert "{content}" in body
    # 用真实渲染方式过一遍，确保不炸
    assert "文档内容" in body.format(content="样例")


# ---------------- 配置清单 ----------------

def test_schema_covers_every_key():
    items = settings.schema()
    assert len(items) == len(settings.DEFAULTS)
    assert {i["key"] for i in items} == set(settings.DEFAULTS)


def test_schema_has_group_type_desc():
    for item in settings.schema():
        assert item["group"], f"{item['key']} 缺分组"
        assert item["type"] in ("enum", "text", "int", "float"), f"{item['key']} 类型异常"
        assert item["desc"], f"{item['key']} 缺说明"


def test_schema_carries_constraints():
    by_key = {i["key"]: i for i in settings.schema()}
    assert "template" in by_key["rag_graph_cypher"]["enum"]
    assert by_key["rag_graph_cap"]["range"] == [0, 1000]
    assert by_key["wiki_scenario"]["text_max"] == 60
    # 分组顺序：模型在最前
    assert settings.schema()[0]["group"] == "模型"
