from goldkey.config import DEFAULT_TEMPLATES, CommentConfig
from goldkey.logic import comment as cm
from goldkey.logic.material import Reaction

T = DEFAULT_TEMPLATES
BANNED = CommentConfig().banned_words


def test_contract_line_and_full_comment():
    f = cm.CommentFacts(detail_kind="contract", detail={"amount": 6077007638, "recent_sales": 35654027534,
                                                        "sales_pct": 17.04, "party": "농협경제지주", "start": "2026-02-13",
                                                        "end": "2026-12-10"},
                        theme="비료", theme_leading=True, is_leader=True,
                        peers=(cm.Peer("나", 7.1, 30_000_000_000), cm.Peer("다", -1.0, None)),
                        fin_fail=None, kki="2026-03-02", high="역사적 신고가", golden_cross=True,
                        change_rate=12.3, value_krw=150_000_000_000, rule="공급계약 체결", bucket="10~30%",
                        reaction=Reaction(1))
    lines = cm.build(f, T)
    assert lines[0] == "계약 60.8억 · 최근 매출 대비 17.0% · 상대 농협경제지주 · 2026-02-13 ~ 2026-12-10"
    assert lines[1] == "테마 비료 (주도) · 이 종목이 대장 · 같은 테마 나 +7.1%(300억), 다 -1.0%"
    assert lines[2] == "오늘 +12.3% 1,500억 · 역사적 신고가 · 골든크로스 · 끼(2026-03-02)"
    assert lines[3] == "과거 자료 없음"
    assert not any(w in ln for ln in lines for w in BANNED)


def test_missing_values_drop_lines_and_partial_numbers():
    lines = cm.build(cm.CommentFacts(), T)
    assert lines == ["과거 자료 없음"]
    f = cm.CommentFacts(detail_kind="cb", detail={"amount": 70_000_000_000, "price": 5460, "method": None},
                        mcap=700_000_000_000, change_rate=-2.0)
    lines = cm.build(f, T)
    assert lines[0] == "700억 · 10.0% · 5,460"                     # 틀 일부 값이 없으면 있는 값만
    assert lines[1] == "오늘 -2.0%" and len(lines) == 3


def test_piic_tsstk_and_fin_fail():
    f = cm.CommentFacts(detail_kind="piic", detail={"method": "제3자배정증자", "shares": 877192, "ratio_pct": 4.3,
                                                    "fund": 1_999_997_760}, fin_fail="영업손실 2년")
    lines = cm.build(f, T)
    assert lines[0] == "제3자배정증자 · 신주 877,192주(기존 대비 4.3%) · 조달 목적 합계 20.0억"
    assert lines[1] == "재무✕(영업손실 2년)"
    f = cm.CommentFacts(detail_kind="tsstk", detail={"amount": 1_390_000_000, "method": "직접 취득"}, mcap=139_000_000_000)
    assert cm.build(f, T)[0] == "취득 예정 13.9억(시총 대비 1.0%) · 직접 취득"


def test_past_reaction_line():
    f = cm.CommentFacts(rule="무상증자", reaction=Reaction(8, 3.25, 5.5, 62.5))
    assert cm.build(f, T) == ["과거 '무상증자' 뒤 다음 날: 시가 갭 평균 +3.2%, 종가 평균 +5.5%, 상승 62.5% (8건)"]


def test_krw_format():
    assert cm.krw(1.23e12) == "1.23조" and cm.krw(7e11) == "7,000억" and cm.krw(6077007638) == "60.8억"
    assert cm.krw(None) is None and cm.krw(50_000_000) == "5,000만원"


def test_unknown_leading_keeps_theme_line():
    f = cm.CommentFacts(theme="비료", theme_leading=None)
    assert cm.build(f, T)[0] == "테마 비료 · 같은 테마 없음"
