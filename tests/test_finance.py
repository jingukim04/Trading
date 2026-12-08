"""재무 탈락 판정(logic/finance.py) — 가짜 값으로."""

from datetime import date

import pytest

from goldkey.logic import finance as fin
from goldkey.logic.finance import ANNUAL, HALF, Q1, Q3, AccountRow, AuditOpinion, AuditRow, FinReport


def acc(code, year, reprt, fs, sj, name, amt, prev=None, dt="2025.12.31 현재", add=None, rcept="R1"):
    return AccountRow(stock_code=code, bsns_year=year, reprt_code=reprt, rcept_no=rcept, fs_div=fs, sj_div=sj,
                      account_nm=name, thstrm_dt=dt, thstrm_amount=amt, thstrm_add_amount=add, frmtrm_amount=prev)


def annual(code="000001", year="2025", op=100, prev=100, eq=1000, cap=500, end=date(2025, 12, 31), rcept="R1"):
    return FinReport(code=code, bsns_year=year, reprt_code=ANNUAL, period_end=end, rcept_no=rcept, fs_div_op="CFS",
                     fs_div_bs="CFS", op_income=op, op_income_prev=prev, total_equity=eq, capital_stock=cap)


def ok_audit(code="000001", year="2025", **kw):
    return AuditOpinion(code=code, bsns_year=year, rcept_no="R1", opinion_raw="적정의견", opinion="적정", **kw)


# ---------------------------------------------------------------- 파싱
@pytest.mark.parametrize("raw,want", [("1,234", 1234), ("-1,234", -1234), ("(1,234)", -1234), ("", None),
                                      ("-", None), (None, None), ("0", 0)])
def test_parse_amount(raw, want):
    assert fin.parse_amount(raw) == want


def test_parse_period_end():
    assert fin.parse_period_end("2025.12.31 현재") == date(2025, 12, 31)
    assert fin.parse_period_end("2025.01.01 ~ 2025.12.31") == date(2025, 12, 31)
    assert fin.parse_period_end("") is None


# ---------------------------------------------------------------- 연결/별도 선택
def test_build_reports_prefers_cfs():
    rows = [acc("000001", "2025", ANNUAL, "CFS", "IS", "영업이익", -10, -20, dt="2025.01.01 ~ 2025.12.31"),
            acc("000001", "2025", ANNUAL, "OFS", "IS", "영업이익", 5, 6, dt="2025.01.01 ~ 2025.12.31"),
            acc("000001", "2025", ANNUAL, "CFS", "BS", "자본총계", 900),
            acc("000001", "2025", ANNUAL, "CFS", "BS", "자본금", 1000),
            acc("000001", "2025", ANNUAL, "OFS", "BS", "자본총계", 2000),
            acc("000001", "2025", ANNUAL, "OFS", "BS", "자본금", 1000),
            acc("000001", "2025", ANNUAL, "CFS", "IS", "당기순이익(손실)", -3)]
    [r] = fin.build_reports(rows)
    assert (r.op_income, r.op_income_prev, r.fs_div_op) == (-10, -20, "CFS")
    assert (r.total_equity, r.capital_stock, r.fs_div_bs) == (900, 1000, "CFS")
    assert r.net_income == -3 and r.period_end == date(2025, 12, 31)


def test_build_reports_falls_back_to_ofs():
    rows = [acc("000002", "2025", ANNUAL, "OFS", "IS", "영업이익", 7, 8),
            acc("000002", "2025", ANNUAL, "OFS", "BS", "자본총계", 100),
            acc("000002", "2025", ANNUAL, "OFS", "BS", "자본금", 50),
            acc("000002", "2025", ANNUAL, "CFS", "BS", "자본총계", 300)]   # 연결에 자본금이 없으면 별도 한 벌로
    [r] = fin.build_reports(rows)
    assert (r.op_income, r.fs_div_op) == (7, "OFS")
    assert (r.total_equity, r.capital_stock, r.fs_div_bs) == (100, 50, "OFS")


def test_build_reports_quarterly_uses_cumulative_and_no_prev():
    rows = [acc("000003", "2026", Q3, "CFS", "IS", "영업이익", -1, prev=-9, add=-30, dt="2026.07.01 ~ 2026.09.30"),
            acc("000003", "2026", Q3, "CFS", "BS", "자본총계", 10, dt="2026.09.30 현재"),
            acc("000003", "2026", Q3, "CFS", "BS", "자본금", 20, dt="2026.09.30 현재")]
    [r] = fin.build_reports(rows)
    assert r.op_income == -30 and r.op_income_prev is None and r.period_end == date(2026, 9, 30)


# ---------------------------------------------------------------- 연도 고르기
def test_request_plan_covers_early_year_gap():
    plan = fin.request_plan(date(2027, 2, 15))
    assert [y for y, r in plan if r == ANNUAL] == ["2027", "2026", "2025"]
    for r in (Q3, HALF, Q1):
        assert [y for y, rr in plan if rr == r] == ["2027", "2026"]
    assert len(plan) == 9


def test_feb_2027_december_company():
    """2027-02: 2026 사업보고서는 아직 없음 → 2025 사업보고서(2025·2024), 자본은 2026 3분기."""
    reps = [annual(year="2025", op=-5, prev=-7, end=date(2025, 12, 31)),
            annual(year="2024", op=10, prev=-3, end=date(2024, 12, 31), rcept="R0"),
            FinReport("000001", "2026", Q3, date(2026, 9, 30), "RQ", total_equity=400, capital_stock=500,
                      fs_div_bs="CFS"),
            FinReport("000001", "2026", HALF, date(2026, 6, 30), "RH", total_equity=900, capital_stock=500)]
    sc = fin.screen("000001", reps, [ok_audit()], managed=False, has_corp=True)
    assert sc.status == "fail" and set(sc.fails) == {"op_loss_2y", "capital_impair"}
    assert sc.evidence["op_income"] == {"2025": -5, "2024": -7}
    assert sc.evidence["capital"]["report"] == "2026 3분기"


def test_feb_2027_march_company():
    """3월 결산: 사업보고서 기말 2026-03(bsns_year가 무엇이든 기말일로 고름), 자본은 12월 말 3분기."""
    reps = [annual(year="2025", op=-1, prev=-1, end=date(2026, 3, 31)),
            annual(year="2024", op=5, prev=5, end=date(2025, 3, 31)),
            FinReport("000001", "2026", Q3, date(2026, 12, 31), "RQ", total_equity=600, capital_stock=500),
            FinReport("000001", "2026", HALF, date(2026, 9, 30), "RH", total_equity=100, capital_stock=500)]
    sc = fin.screen("000001", reps, [ok_audit()], managed=False, has_corp=True)
    assert sc.fails == ("op_loss_2y",)
    assert sc.evidence["op_income"] == {"2026.03": -1, "2025.03": -1}
    assert sc.evidence["capital"]["period_end"] == "2026-12-31"


def test_latest_annual_by_period_end_not_year():
    a = annual(year="2026", end=date(2026, 3, 31))
    b = annual(year="2025", end=date(2026, 12, 31))
    assert fin.latest_annual([a, b]) is b


def test_one_loss_year_passes():
    sc = fin.screen("000001", [annual(op=-1, prev=1)], [ok_audit()], managed=False, has_corp=True)
    assert sc.status == "pass" and sc.passed


# ---------------------------------------------------------------- 자본잠식 경계
@pytest.mark.parametrize("eq,cap,ratio,failed", [
    (500, 500, 0.0, False),       # 같으면 통과
    (499, 500, 0.0, True),        # 1원 적으면 탈락
    (300, 500, 0.5, False),       # 잠식률 0.4 < 0.5
    (200, 500, 0.5, True),        # 잠식률 0.6 > 0.5
    (250, 500, 0.5, False),       # 정확히 0.5는 '넘지 않음'
    (-100, 500, 0.5, True),       # 완전잠식(자본총계 음수)
])
def test_capital_impair_boundary(eq, cap, ratio, failed):
    sc = fin.screen("000001", [annual(eq=eq, cap=cap)], [ok_audit()], managed=False, has_corp=True, min_ratio=ratio)
    assert ("capital_impair" in sc.fails) is failed
    assert sc.evidence["capital"]["ratio"] == round(1 - eq / cap, 4)


def test_capital_zero_is_unknown():
    sc = fin.screen("000001", [annual(eq=10, cap=0)], [ok_audit()], managed=False, has_corp=True)
    assert sc.status == "unknown" and "no_capital" in sc.unknowns


# ---------------------------------------------------------------- 감사의견
@pytest.mark.parametrize("raw,want", [("적정의견", "적정"), ("적정", "적정"), ("한정의견", "한정"),
                                      ("부적정의견", "부적정"), ("의견거절", "의견거절"), ("-", None),
                                      ("", None), ("해당사항 없음", None)])
def test_normalize_opinion(raw, want):
    assert fin.normalize_opinion(raw) == want


def arow(year_txt, op, emphs="해당사항 없음"):
    return AuditRow(rcept_no="R1", bsns_year=year_txt, adtor="가나회계법인", adt_opinion=op, emphs_matter=emphs)


def test_combine_audit_current_only_and_any_bad():
    rows = [arow("제57기 \n(당기)", "적정의견"), arow("제57기 \n(당기)", "한정의견"),
            arow("제56기\n(전기)", "의견거절"), arow("제55기\n(전전기)", "부적정의견")]
    a = fin.combine_audit("000001", "2025", rows)
    assert a.opinion == "한정" and a.opinion_raw == "적정의견 / 한정의견"


def test_combine_audit_all_ok_and_going_concern_warning():
    rows = [arow("제10기(당기)", "적정의견", "계속기업 관련 중요한 불확실성"), arow("제10기(당기)", "적정의견")]
    a = fin.combine_audit("000001", "2025", rows)
    assert a.opinion == "적정" and a.going_concern
    sc = fin.screen("000001", [annual()], [a], managed=False, has_corp=True)
    assert sc.status == "pass" and sc.warnings == ("going_concern",)
    assert sc.reasons()["warnings"] == ["going_concern"]


def test_combine_audit_no_current_rows():
    assert fin.combine_audit("000001", "2025", [arow("제56기(전기)", "적정의견")]) is None


@pytest.mark.parametrize("op", ["한정", "부적정", "의견거절"])
def test_bad_audit_fails(op):
    au = AuditOpinion("000001", "2025", "R1", op, op)
    sc = fin.screen("000001", [annual()], [au], managed=False, has_corp=True)
    assert sc.fails == ("audit",) and sc.evidence["audit"]["opinion"] == op


def test_audit_for_other_year_is_unknown():
    sc = fin.screen("000001", [annual(year="2025")], [ok_audit(year="2024")], managed=False, has_corp=True)
    assert sc.status == "unknown" and sc.unknowns == ("no_audit",)


# ---------------------------------------------------------------- 자료 없음·관리종목
def test_no_corp_code_is_unknown_pass():
    sc = fin.screen("000001", [], [], managed=False, has_corp=False)
    assert sc.status == "unknown" and sc.passed and sc.unknowns == ("no_corp_code",)


def test_no_reports_is_unknown_pass():
    sc = fin.screen("000001", [], [], managed=False, has_corp=True)
    assert sc.status == "unknown" and sc.passed and set(sc.unknowns) == {"no_annual", "no_capital"}


def test_missing_op_income_is_unknown():
    sc = fin.screen("000001", [annual(op=None)], [ok_audit()], managed=False, has_corp=True)
    assert sc.unknowns == ("no_op_income",) and sc.passed


def test_managed_fails_even_without_data():
    sc = fin.screen("000001", [], [], managed=True, has_corp=False)
    assert sc.status == "fail" and sc.fails == ("managed",)


def test_reason_text():
    reps = [annual(op=-12_000_000_000, prev=-8_000_000_000, eq=400, cap=500)]
    sc = fin.screen("000001", reps, [AuditOpinion("000001", "2025", "R1", "한정의견", "한정")], managed=True,
                    has_corp=True)
    t = fin.reason_text(sc.reasons())
    assert "영업손실 2년(2025 −120억, 2024 −80억, 연결)" in t
    assert "자본잠식 20.0%" in t and "감사의견 한정(2025)" in t and "관리종목" in t


# ---------------------------------------------------------------- 흑자전환
def q(reprt, end, op, year="2026", fs="CFS"):
    return FinReport("000001", year, reprt, end, f"R{reprt}{end}", fs_div_op=fs, op_income=op)


def test_turnaround_removes_op_loss_fail():
    reps = [annual(op=-5, prev=-7), q(Q1, date(2026, 3, 31), -1), q(HALF, date(2026, 6, 30), 2),
            q(Q3, date(2026, 9, 30), 489_645_000_000)]
    sc = fin.screen("000001", reps, [ok_audit()], managed=False, has_corp=True)
    assert sc.status == "pass" and sc.warnings == ("turnaround",) and "op_loss_2y" not in sc.fails
    it = sc.reasons()["interim"]
    assert it == {"report": "2026 3분기", "reprt_code": Q3, "rcept_no": f"R{Q3}2026-09-30",
                  "period_end": "2026-09-30", "op_income_cum": 489_645_000_000, "fs": "CFS"}


def test_latest_interim_still_loss_keeps_fail():
    reps = [annual(op=-5, prev=-7), q(HALF, date(2026, 6, 30), 10), q(Q3, date(2026, 9, 30), -3)]
    sc = fin.screen("000001", reps, [ok_audit()], managed=False, has_corp=True)
    assert sc.fails == ("op_loss_2y",) and sc.warnings == ()
    assert sc.reasons()["interim"]["op_income_cum"] == -3


def test_interim_before_annual_end_ignored():
    """사업보고서 기말일(2025-12-31) 전 분기(2025 3분기 흑자)는 흑자전환 근거가 아님."""
    reps = [annual(op=-5, prev=-7), q(Q3, date(2025, 9, 30), 100, year="2025")]
    sc = fin.screen("000001", reps, [ok_audit()], managed=False, has_corp=True)
    assert sc.fails == ("op_loss_2y",) and "interim" not in sc.evidence


def test_turnaround_with_other_fail_still_fails():
    reps = [annual(op=-5, prev=-7, eq=100, cap=500), q(Q3, date(2026, 9, 30), 50)]
    sc = fin.screen("000001", reps, [ok_audit()], managed=False, has_corp=True)
    assert sc.fails == ("capital_impair",) and sc.warnings == ("turnaround",)
    assert "흑자전환(2026 3분기 누적" in fin.reason_text(sc.reasons())


# ---------------------------------------------------------------- 감사의견 자료 없음
def test_audit_dash_rows_recorded_as_no_data():
    rows = [arow("-", None or "-") for _ in range(6)]
    a = fin.combine_audit("000001", "2025", rows)
    assert a is not None and a.opinion is None and a.opinion_raw == "-"


def test_no_audit_data_passes_with_note():
    au = AuditOpinion("000001", "2025", "R1", "-", None)
    sc = fin.screen("000001", [annual()], [au], managed=False, has_corp=True)
    assert sc.status == "pass" and sc.unknowns == ()
    r = sc.reasons()
    assert r["audit"] is None and r["note"] == "감사의견 자료 없음"


def test_no_audit_data_does_not_hide_other_fail():
    au = AuditOpinion("000001", "2025", "R1", "", None)
    sc = fin.screen("000001", [annual()], [au], managed=True, has_corp=True)
    assert sc.fails == ("managed",) and sc.reasons()["note"] == "감사의견 자료 없음"
