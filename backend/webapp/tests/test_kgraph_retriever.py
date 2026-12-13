"""图检索的实体匹配：正向整词命中 + 反向包含，两条路都留回归。

反向匹配是 2026-11-30 为「主轴」这类短问句补的：词法抽取器把实体切成长短语
（「主轴径向跳动」），只靠正向匹配（实体名 ⊆ 问句）会让图这一路对短问题长期 0 命中。
"""
from kgraph.retriever import match_entities


def test_forward_exact_hit():
    """实体名整体出现在问句里，直接命中。"""
    names = ["激光切割机", "员工餐厅管理规定"]
    assert match_entities("激光切割机报警代码 L.101 是什么", names) == ["激光切割机"]


def test_reverse_inclusion_hits_long_entity():
    """图里只有抽取出来的长短语时，问短词也要能顺着它找过去。"""
    names = ["主轴径向跳动", "主轴振动", "覆盖主轴"]
    got = match_entities("主轴怎么保养", names)
    assert got, "短词问句必须能命中长实体"
    assert all("主轴" in n for n in got)


def test_fragment_entities_excluded_from_reverse():
    """带虚词边的碎片实体（「是代码」「代码里」）不给反向名额。"""
    names = ["是代码", "代码里"]
    assert match_entities("激光切割机报警代码 L.101 是什么", names) == []


def test_same_family_keeps_one():
    """互相包含的实体只留一支，别让四个碎片占满名额。"""
    names = ["主轴", "主轴径向", "主轴径向跳动"]
    assert len(match_entities("主轴", names)) == 1


def test_no_hit_returns_empty():
    assert match_entities("今天食堂几点开饭", ["激光切割机"]) == []
    assert match_entities("", ["激光切割机"]) == []
    assert match_entities("激光切割机", []) == []


def test_limit_caps_results():
    names = [f"设备{i}号" for i in range(10)]
    assert len(match_entities("设备", names, limit=3)) == 3


def test_forward_ranks_before_reverse():
    """整词命中的比「问句片段被长实体包含」的排前。"""
    names = ["主轴径向跳动", "主轴"]
    got = match_entities("主轴径向跳动怎么测", names)
    assert got and got[0] == "主轴径向跳动"
