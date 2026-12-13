"""参考内容预算（providers.fit_context）的契约测试。

为什么单独测：这一步直接决定「模型看到什么」，改错不会报错，
只会让答案悄悄变差或 prompt 悄悄变贵。
"""
from webapp import providers


def _item(text, title="制度"):
    return {"doc_title": title, "text": text, "score": 1.0}


def test_under_budget_keeps_everything():
    got, meta = providers.fit_context([_item("短片段一"), _item("短片段二")],
                                      total=3000, per_item=1200)
    assert [g["text"] for g in got] == ["短片段一", "短片段二"]
    assert meta["trimmed"] == 0 and meta["dropped"] == 0
    assert meta["used_chars"] == len("短片段一") + len("短片段二")


def test_single_item_over_per_item_is_trimmed_with_marker():
    long_text = "行内容\n" * 400  # 2000 字符
    got, meta = providers.fit_context([_item(long_text)], total=3000, per_item=800)
    assert len(got) == 1
    assert meta["trimmed"] == 1
    assert got[0]["text"].endswith("…（片段过长已截断，以上为前段）")
    # 截断后的正文长度不该超过上限（标记本身额外算）
    body = got[0]["text"].replace("\n…（片段过长已截断，以上为前段）", "")
    assert len(body) <= 800


def test_total_budget_drops_tail_items():
    items = [_item("甲" * 500) for _ in range(10)]
    got, meta = providers.fit_context(items, total=1200, per_item=1200, min_chars=160)
    assert meta["used_chars"] <= 1200
    assert meta["dropped"] > 0
    assert len(got) + meta["dropped"] == 10


def test_does_not_mutate_input():
    items = [_item("甲" * 2000)]
    providers.fit_context(items, total=500, per_item=500)
    assert len(items[0]["text"]) == 2000


def test_empty_retrieval_is_safe():
    got, meta = providers.fit_context([], total=3000, per_item=1200)
    assert got == [] and meta["kept"] == 0


def test_cut_prefers_line_boundary():
    # 每行 10 字符，limit=105 时应该切在整行边界而不是第 105 个字符
    text = "\n".join(["0123456789"] * 30)
    got, _ = providers.fit_context([_item(text)], total=1000, per_item=105)
    body = got[0]["text"].replace("\n…（片段过长已截断，以上为前段）", "")
    assert not body.endswith("01234")  # 不是砍在半行
    assert len(body) % 11 == 10  # 10 字符 + 换行，正好整行
