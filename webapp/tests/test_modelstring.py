"""型号字符串处理单测。

对应用例全部来自 `report/evaluation/model-recall-convergence.md` 的实测样本，
不是凭空构造的边界。
"""
from __future__ import annotations

import pytest

from webapp import modelstring as ms


class TestJoinBroken:
    def test_dash_after(self):
        """断在连字符之后：V9E-M13A- / R8515-*1"""
        text = "V9E-M13A-\nR8515-*1"
        assert ms.join_broken(text) == "V9E-M13A-R8515-*1"

    def test_dash_before(self):
        """断在连字符之前：V9E-M13D / -R8515-*1"""
        text = "V9E-M13D\n-R8515-*1"
        assert ms.join_broken(text) == "V9E-M13D-R8515-*1"

    def test_mid_token(self):
        """断在型号中段：V9E-L13A-1 / R530-*2"""
        text = "V9E-L13A-1\nR530-*2"
        assert ms.join_broken(text) == "V9E-L13A-1R530-*2"

    def test_no_glue_two_complete_models(self):
        """两个完整型号相邻时不许粘 —— 这是过度拼接的典型事故"""
        text = "V9E-M13A-R8515-*1\nV9E-M13A-R8515-*2"
        assert ms.join_broken(text) == text

    def test_off_mode(self):
        text = "V9E-M13A-\nR8515-*1"
        assert ms.join_broken(text, "off") == text

    def test_conservative_skips_mid_token(self):
        text = "V9E-L13A-1\nR530-*2"
        assert ms.join_broken(text, "conservative") == text
        assert ms.join_broken(text, "aggressive") == "V9E-L13A-1R530-*2"

    def test_chinese_line_not_glued(self):
        """中文行哪怕形状像型号也不拼"""
        text = "ABCDEFGH1\n配置说明"
        assert ms.join_broken(text) == text

    def test_bad_mode(self):
        with pytest.raises(ValueError):
            ms.join_broken("x", "wild")


class TestExtractModels:
    def test_dedup_ordered(self):
        text = "V9E-M13A-R8515-*1 然后是 V9E-M13A-R8515-*1 再来 V9E-L13A-1R530-*2"
        assert ms.extract_models(text) == ["V9E-M13A-R8515-*1", "V9E-L13A-1R530-*2"]

    def test_min_len(self):
        assert "ABC-1" not in ms.extract_models("ABC-1 XYZ-2000")

    def test_placeholder_kept(self):
        text = "ME020S1E30FA0-N5\u25a106-131"
        assert text in ms.extract_models(text)

    def test_trailing_placeholders_not_truncated(self):
        """方框在末尾时不许截断 —— \\b 收尾会把它吃掉两个"""
        text = "AN-A3A75-S-\u25a1\u25a1"
        assert text in ms.extract_models(text)


class TestNormalize:
    def test_placeholder_dropped(self):
        assert ms.normalize_model("N5\u25a106-131") == ms.normalize_model("N506-131")

    def test_space_dropped(self):
        assert ms.normalize_model("ME 020 S1") == "ME020S1"

    def test_fullwidth(self):
        assert ms.normalize_model("ＡＢＣ－１２３") == "ABC-123"


class TestFindModel:
    def test_hit_with_placeholder(self):
        """OCR 吞掉方框，用户搜带方框的原文，也得命中"""
        body = "ME020S1E30FA0-N506-131"
        assert ms.find_model("ME020S1E30FA0-N5\u25a106-131", body)

    def test_hit_after_join(self):
        body = "V9E-M13A-\nR8515-*1"
        assert ms.find_model("V9E-M13A-R8515-*1", body)

    def test_miss(self):
        assert not ms.find_model("V9E-ZZZZ-*9", "V9E-M13A-R8515-*1")

    def test_empty_query(self):
        assert not ms.find_model("", "V9E-M13A-R8515-*1")


class TestLooksLikeModel:
    @pytest.mark.parametrize("q", [
        "V9E-M13A-R8515-*1",
        "ME020S1E30FA0-N5\u25a106-131",
        "AN-A3A75-S-\u25a1\u25a1",
        "SD900",
    ])
    def test_positive(self, q):
        assert ms.looks_like_model(q)

    @pytest.mark.parametrize("q", [
        "如何给设备配网",
        "这个型号多少钱",
        "12345678",
        "V9E M13A",
        "",
        "hello",
    ])
    def test_negative(self, q):
        assert not ms.looks_like_model(q)


class TestModelsIn:
    def test_end_to_end(self):
        text = "伺服选型\nV9E-M13A-\nR8515-*1\nV9E-M13D\n-R8515-*1\n0.85 1500/4500"
        got = ms.models_in(text)
        assert "V9E-M13A-R8515-*1" in got
        assert "V9E-M13D-R8515-*1" in got
