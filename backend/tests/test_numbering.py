from __future__ import annotations

import pytest

from app.numbering import normalize_query, parse_code


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("+++ FC2-PPV-5004007 地方出身。", ("FC2-PPV-5004007", "FC25004007")),
        ("FC2PPV 1234567", ("FC2-PPV-1234567", "FC21234567")),
        ("[FHD] SIRO-5715 最近の大学生", ("SIRO-5715", "SIRO5715")),
        ("+++ 300MIUM-1451 目つきがもう", ("300MIUM-1451", "300MIUM1451")),
        ("+++ 110726-001-CARIB カリビアンコム", ("110726-001-CARIB", "110726001CARIB")),
        ("+++ 110726_001-1PON 一本道", ("110726-001-1PON", "1107260011PON")),
        # 标题里把番号写了两遍时，三位数字前缀不能把前一个番号的尾巴吃掉
        # （否则 key 变成 392SSNI392，跟 SSNI392 永远合不到一组）
        ("SSNI-392 SSNI-392 婚約者の目の前で輪姦された新任女教師", ("SSNI-392", "SSNI392")),
    ],
)
def test_parse_code_known_shapes(title: str, expected: tuple[str, str]) -> None:
    assert parse_code(title) == expected


def test_parse_code_date_without_studio() -> None:
    assert parse_code("+++ 110726-001") == ("110726-001", "110726001")


def test_parse_code_ignores_quality_suffix_as_studio() -> None:
    """`-1080P` 是画质标签，不能当厂牌写进 key，否则同番号会被拆开。"""
    assert parse_code("+++ 110726-001-1080P") == ("110726-001", "110726001")


def test_parse_code_distinguishes_studios_on_same_date() -> None:
    """同一天两家厂牌是两部不同作品，聚合时不能并成一条。"""
    a = parse_code("+++ 110726-001-CARIB x")
    b = parse_code("+++ 110726_001-1PON y")
    assert a and b and a[1] != b[1]


def test_parse_code_rejects_plain_text() -> None:
    assert parse_code("some video 60fps") is None
    assert parse_code("") is None


def test_normalize_query() -> None:
    assert normalize_query("SIRO-5715") == "SIRO5715"
    assert normalize_query("siro 5715") == "SIRO5715"
    assert normalize_query("hello") is None  # 没有数字
    assert normalize_query("12345") is None  # 没有字母
    assert normalize_query("a b") is None  # 太短


def test_fc2_short_form_matches_normalize_query() -> None:
    """JavDB 的 FC2 页写作 `FC2-5009781`：以前抽不出番号，code_key 空着，
    站点写进 site_codes 的分类就挂不上去（详情退回 nyaa 的「Real Life - Videos」）。"""
    from app.numbering import normalize_query, parse_code

    assert parse_code("FC2-5009781 【廃版】色白Hカップ") == ("FC2-5009781", "FC25009781")
    assert normalize_query("FC2-5009781") == "FC25009781"
    # 带 PPV 的写法仍然优先，key 归一成同一个（同一部片不能算两条）
    assert parse_code("FC2-PPV-5004007 軽量") == ("FC2-PPV-5004007", "FC25004007")
    # 纯画质词不能被误判
    assert parse_code("some video 1080P") is None
