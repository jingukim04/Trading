from datetime import date, datetime, time

import pytest

from goldkey.clock import KST
from goldkey.logic import material as mt
from goldkey.logic.bars import Bar


@pytest.mark.parametrize("title, cat, rule", [
    # 2026-12-10 실제 제목으로 고친 규칙(사용자 요청)
    ("주권매매거래정지              (주식의 병합, 분할 등 전자등록 변경, 말소)", "none",
     "기술적 매매거래정지(병합·분할·액면·전자등록)"),                                          # 앱튼
    ("주권매매거래정지(액면분할)", "none", "기술적 매매거래정지(병합·분할·액면·전자등록)"),
    ("주권매매거래정지              (상장적격성 실질심사 대상 (사유발생))", "bad", "상태 공시"),   # 실질심사는 그대로
    ("기타경영사항(자율공시)              (재산보전처분 및 포괄금지명령 신청)", "bad", "회생·파산"),   # 엔켐
    ("회생절차개시신청", "bad", "회생·파산"),
    ("파산신청", "bad", "회생·파산"),
    ("주요사항보고서(자기주식처분결정)(자회사의 주요경영사항)", "hold", "자기주식 처분(자회사)"),      # SK스퀘어·CJ
    ("주요사항보고서(전환사채권발행결정)(자회사의 주요경영사항)", "hold", "전환사채 발행(자회사)"),
    ("단일판매ㆍ공급계약체결(자회사의 주요경영사항)", "hold", "공급계약 체결(자회사)"),
    ("타법인주식및출자증권취득결정(자회사의 주요경영사항)", "hold", "합병·분할·양수도·지분 취득(자회사)"),
    ("투자유의안내              (동양1우선주 관리종목지정 우려 예고)", "none", "우선주 상태 공시"),
    ("주권매매거래정지(우선주 상장주식수 미달)", "none", "우선주 상태 공시"),
    ("단일판매ㆍ공급계약체결", "good", "공급계약 체결"),
    ("단일판매ㆍ공급계약체결(자율공시)", "good", "공급계약 체결"),
    ("단일판매ㆍ공급계약해지", "bad", "공급계약 해지"),
    ("주요사항보고서(자기주식취득결정)", "good", "자기주식 취득"),
    ("자기주식취득신탁계약체결결정", "good", "자기주식 취득(신탁계약)"),
    ("자기주식취득결과보고서", "none", "결과·상황·변동 보고"),
    ("현금ㆍ현물배당결정", "hold", "배당결정(증감은 제목으로 모름)"),
    ("현금ㆍ현물배당을위한주주명부폐쇄(기준일)결정", "none", "결과·상황·변동 보고"),
    ("특허권취득", "good", "특허 취득"),
    ("주식소각결정", "good", "주식 소각"),
    ("주요사항보고서(감자결정)", "bad", "감자"),
    ("주요사항보고서(전환사채권발행결정)", "bad", "전환사채 발행"),
    ("주요사항보고서(신주인수권부사채권발행결정)", "bad", "신주인수권부사채 발행"),
    ("주요사항보고서(교환사채권발행결정)", "bad", "교환사채 발행"),
    ("전환청구권행사", "bad", "전환청구권 행사"),
    ("주요사항보고서(무상증자결정)", "hold", "무상증자"),
    ("대표이사변경", "hold", "경영진 변경"),
    ("소송등의판결ㆍ결정(일정금액이상의청구)", "hold", "소송"),
    ("연결재무제표기준영업(잠정)실적(공정공시)", "hold", "잠정실적"),
    ("투자판단관련주요경영사항              (에이프릴바이오 및 오믹스", "hold", "투자판단 주요경영사항"),
    ("기타경영사항(자율공시)", "hold", "기타 경영사항"),
    ("조회공시요구(풍문또는보도)에대한답변(미확정)", "hold", "조회공시 답변·풍문 해명"),
    ("임원ㆍ주요주주특정증권등소유상황보고서", "none", "결과·상황·변동 보고"),
    ("주식등의대량보유상황보고서(일반)", "none", "결과·상황·변동 보고"),
    ("사업보고서 (2025.12)", "none", "정기공시"),
    ("감사보고서제출", "none", "정기공시"),
    ("감사보고서제출(감사의견 거절)", "bad", "감사의견 비적정"),
    ("주권매매거래정지              (상장적격성 실질심사 대상 (사유", "bad", "상태 공시"),
    ("주권매매거래정지해제", "hold", "지정·정지 해제"),
    ("투자경고종목지정", "bad", "상태 공시"),
    ("단기과열종목지정", "bad", "상태 공시"),
    ("투자주의환기종목지정", "bad", "상태 공시"),
    ("관리종목지정(감사의견 거절)", "bad", "상태 공시"),
    ("상장폐지사유발생", "bad", "상태 공시"),
    ("증권발행실적보고서", "none", "결과·상황·변동 보고"),
    ("주주명부폐쇄기간또는기준일설정", "none", "결과·상황·변동 보고"),
    ("타인에대한채무보증결정", "none", ""),
])
def test_classify_rules(title, cat, rule):
    v = mt.classify(title)
    assert (v.category, v.rule) == (cat, rule)


def test_status_and_periodic_flags():
    assert mt.classify("투자위험종목지정").status
    assert not mt.classify("단일판매ㆍ공급계약해지").status
    assert mt.classify("[기재정정]분기보고서 (2026.09)").periodic


def test_correction_keeps_original_category():
    v = mt.classify("[기재정정]단일판매ㆍ공급계약체결(자율공시)")
    assert (v.category, v.rule, v.correction) == ("good", "공급계약 체결", True)
    v2 = mt.classify("[첨부정정]주요사항보고서(자기주식처분결정)")
    assert v2.correction and v2.category == "bad"
    assert not mt.classify("[첨부추가]단일판매ㆍ공급계약체결").correction
    assert mt.split_prefix("[기재정정][첨부정정]사업보고서") == ("사업보고서", ("기재정정", "첨부정정"))


@pytest.mark.parametrize("method, cat", [
    ("주주배정후 실권주 일반공모", "bad"), ("일반공모증자", "bad"), ("주주배정증자", "bad"),
    ("제3자배정증자", "hold"), (None, "hold"), ("", "hold")])
def test_rights_offering_by_method(method, cat):
    v = mt.classify("주요사항보고서(유상증자결정)", piic_method=method)
    assert v.category == cat and v.detail == "piic"
    assert mt.classify("[기재정정]주요사항보고서(유무상증자결정)", piic_method="제3자배정증자").category == "hold"


def test_rule_from_dict_validates():
    r = mt.rule_from_dict({"name": "x", "cat": "good", "any": ["가 나"], "not": ["해지"]})
    assert r.matches("가나") and not r.matches("가나해지")
    with pytest.raises(ValueError):
        mt.rule_from_dict({"name": "x", "cat": "great", "any": ["a"]})
    with pytest.raises(ValueError):
        mt.rule_from_dict({"name": "x", "cat": "good", "any": []})


def kst(*a):
    return datetime(*a, tzinfo=KST)


def test_period_start():
    close = time(15, 30)
    assert mt.period_start(kst(2026, 12, 10, 10, 0), close) == kst(2026, 12, 9, 15, 30)
    assert mt.period_start(kst(2026, 12, 10, 18, 0), close) == kst(2026, 12, 9, 15, 30)
    assert mt.period_start(kst(2026, 12, 14, 8, 0), close) == kst(2026, 12, 11, 15, 30)   # 월요일 → 금요일
    assert mt.period_start(kst(2026, 12, 12, 11, 0), close) == kst(2026, 12, 11, 15, 30)  # 토요일
    hol = {date(2026, 12, 25)}
    assert mt.period_start(kst(2026, 12, 28, 9, 5), close, hol) == kst(2026, 12, 24, 15, 30)


def disc(at, cat="good", src="live", rcept=None, code="000001", title="t"):
    at_, est = mt.event_time(at, rcept or at.date(), src)
    return mt.Disc("r" + at.isoformat(), code, "가", title, rcept or at.date(), at_, est, cat, "rule")


def test_material_period_boundary():
    now = kst(2026, 12, 10, 10, 0)
    start = mt.period_start(now, time(15, 30))
    assert not mt.judge([disc(kst(2026, 12, 9, 15, 29))], start, now).has_material
    assert mt.judge([disc(kst(2026, 12, 9, 15, 31))], start, now).has_material
    assert not mt.judge([disc(kst(2026, 12, 9, 15, 30))], start, now).has_material   # 15:30 정각은 기간 밖
    assert not mt.judge([disc(kst(2026, 12, 10, 10, 1))], start, now).has_material   # 미래


def test_none_not_counted_and_bad_only():
    now = kst(2026, 12, 10, 10, 0)
    start = mt.period_start(now, time(15, 30))
    m = mt.judge([disc(kst(2026, 12, 10, 9, 0), "none")], start, now)
    assert not m.has_material and not m.bad_only
    m = mt.judge([disc(kst(2026, 12, 10, 9, 0), "bad")], start, now)
    assert m.bad_only and not m.has_material and m.titles == ("[악재] t",)
    m = mt.judge([disc(kst(2026, 12, 10, 9, 0), "bad"), disc(kst(2026, 12, 10, 9, 5), "hold")], start, now)
    assert m.has_material and not m.bad_only


def test_estimated_time_for_startup_rows():
    # 전날 접수 공시를 오늘 아침 앱 시작 때 처음 봄 → 접수일 23:59:59로 보고 재료로 셈, 시각 추정
    at, est = mt.event_time(kst(2026, 12, 10, 8, 10), date(2026, 12, 9), "startup")
    assert at == kst(2026, 12, 9, 23, 59, 59) and est
    at, est = mt.event_time(kst(2026, 12, 10, 9, 0), date(2026, 12, 10), "live")
    assert at == kst(2026, 12, 10, 9, 0) and not est
    now = kst(2026, 12, 10, 10, 0)
    m = mt.judge([disc(kst(2026, 12, 10, 8, 10), src="startup", rcept=date(2026, 12, 9))],
                 mt.period_start(now, time(15, 30)), now)
    assert m.has_material and m.estimated and m.titles[0].endswith("(시각 추정)")


def test_use_news():
    now = kst(2026, 12, 10, 10, 0)
    start = mt.period_start(now, time(15, 30))
    assert mt.judge_all([], start, now, news_counts={"000001": 3}) == {}
    out = mt.judge_all([], start, now, news_counts={"000001": 3}, use_news=True)
    assert out["000001"].has_material


HOURS = (time(8, 0), time(16, 0))


def imp(title, *, visible=False, top=False, size=mt.SizeFacts(), live=True, now=kst(2026, 12, 10, 10, 0),
        enabled=True, piic=None):
    return mt.importance(mt.classify(title, piic_method=piic), visible=visible, top=top, size=size,
                         contract_sales_pct=10, dilution_mcap_pct=10, live=live, now=now, hours=HOURS,
                         enabled=enabled)


def test_importance_rules():
    assert imp("무상증자결정", top=True).reasons == ("visible",)            # ① hold도 중요
    assert imp("무상증자결정", top=True).kind == "hold"
    assert not imp("무상증자결정").important
    assert not imp("주식등의대량보유상황보고서(일반)", visible=True).important  # none은 아님
    assert imp("단일판매ㆍ공급계약체결", size=mt.SizeFacts(sales_pct=10.0)).reasons == ("contract",)   # ② 경계 10%
    assert not imp("단일판매ㆍ공급계약체결", size=mt.SizeFacts(sales_pct=9.9)).important
    assert imp("주요사항보고서(전환사채권발행결정)", size=mt.SizeFacts(mcap_pct=12.0)).reasons == ("dilution",)  # ③
    assert imp("주요사항보고서(유상증자결정)", piic="제3자배정증자", size=mt.SizeFacts(mcap_pct=30.0)).important
    assert not imp("주요사항보고서(전환사채권발행결정)", size=mt.SizeFacts(mcap_pct=9.0)).important
    st = imp("주권매매거래정지", visible=True)                                # ④
    assert st.kind == "status" and set(st.reasons) == {"visible", "status"}
    assert imp("주권매매거래정지", top=True).reasons == ("visible",)


def test_importance_notify_rules():
    assert imp("무상증자결정", top=True).notify
    assert not imp("[기재정정]무상증자결정", top=True).notify                 # 정정은 조용히
    assert imp("[기재정정]무상증자결정", top=True).important
    assert not imp("무상증자결정", top=True, live=False).notify               # 시작 때 수집은 기록만
    assert not imp("무상증자결정", top=True, now=kst(2026, 12, 10, 16, 0)).notify   # 08:00~16:00 밖
    assert not imp("무상증자결정", top=True, now=kst(2026, 12, 10, 7, 59)).notify
    assert not imp("무상증자결정", top=True, enabled=False).notify


def B(d, o, c):
    return Bar(d, o, max(o, c), min(o, c), c, 100, 1)


def test_past_reaction():
    bars = {"A": [B(date(2026, 12, 1), 100, 100), B(date(2026, 12, 2), 110, 120)],
            "B": [B(date(2026, 12, 1), 200, 200), B(date(2026, 12, 2), 190, 180)]}
    r = mt.past_reaction([("A", date(2026, 12, 1)), ("B", date(2026, 12, 1)), ("C", date(2026, 12, 1))], bars,
                         min_n=2)
    assert (r.n, r.gap_avg, r.close_avg, r.up_ratio) == (2, 2.5, 5.0, 50.0)
    r = mt.past_reaction([("A", date(2026, 12, 1))], bars, min_n=5)
    assert r.n == 1 and r.gap_avg is None
    assert mt.past_reaction([("A", date(2026, 12, 2))], bars, min_n=1).n == 0          # 다음 봉 없음


def test_size_bucket_and_pct():
    assert mt.size_bucket(mt.SizeFacts(sales_pct=5)) == "0~10%"
    assert mt.size_bucket(mt.SizeFacts(mcap_pct=15)) == "10~30%"
    assert mt.size_bucket(mt.SizeFacts(sales_pct=45)) == "30%+"
    assert mt.size_bucket(mt.SizeFacts()) == ""
    assert mt.pct(5, 50) == 10.0 and mt.pct(5, 0) is None


def test_config_loads_material_sections(tmp_path):
    from goldkey.config import ConfigError, load_config
    cfg = load_config()
    assert cfg.material.use_news is False and cfg.material.corp_cls == ("Y", "K")
    assert mt.classify("단일판매ㆍ공급계약체결", cfg.material.rules).category == "good"
    assert cfg.news.provider == "apihub" and cfg.news.stop_at == 23000 and cfg.news.keep_days == 21
    assert cfg.alert.sounds["hold"] != cfg.alert.sounds["good"]
    p = tmp_path / "c.yaml"
    p.write_text("comment:\n  templates:\n    state: '{state} 매수'\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(p)
    p.write_text("material:\n  rules:\n    - {name: x, cat: wow, any: [a]}\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(p)
    p.write_text("material:\n  rules:\n    - {name: x, cat: good, any: [가나]}\n", encoding="utf-8")
    assert mt.classify("가 나 다", load_config(p).material.rules).rule == "x"


def test_subsidiary_status_is_not_status_and_rights_offering_demoted():
    v = mt.classify("주권매매거래정지(관리종목지정)(자회사의 주요경영사항)")
    assert (v.category, v.status) == ("hold", False)
    v = mt.classify("[기재정정]유상증자결정(종속회사의주요경영사항)", piic_method="주주배정증자")
    assert (v.category, v.rule, v.correction) == ("hold", "유상증자 주주배정·일반공모(자회사)", True)
    assert mt.classify("주요사항보고서(자기주식처분결정)").category == "bad"      # 본사 공시는 그대로


def test_rule_also_and_demote_from_config():
    r = mt.rule_from_dict({"name": "x", "cat": "none", "any": ["가"], "also": ["나", "다"]})
    assert r.matches("가다") and not r.matches("가라")
    d = mt.rule_from_dict({"name": "y", "cat": "hold", "any": ["자회사"], "demote": True})
    assert d.demote and mt.classify("감자결정(자회사)", (d, mt.rule_from_dict({"name": "감자", "cat": "bad", "any": ["감자결정"]}))).category == "hold"
