import random
from datetime import date, timedelta

import pytest

from goldkey.logic import highs
from tests.bars_util import bar, bars_from_closes, weekdays


def test_m2_uses_only_last_n_days_and_latest_on_tie():
    old = bars_from_closes([500], start=date(2023, 1, 2))
    recent = bars_from_closes([100, 300, 200, 300, 150], start=date(2026, 1, 5))
    m2 = highs.compute_m2(old + recent, days=5)
    assert (m2.price, m2.date, m2.days_used) == (300, recent[3].date, 5)
    assert highs.compute_m2(old + recent, days=6).price == 500
    assert highs.compute_m2([], 490) is None


def test_ladder_recent_to_past_with_increasing_levels():
    d = [bar(date(2026, 1, 5), 100), bar(date(2026, 1, 6), 150), bar(date(2026, 1, 7), 120),
         bar(date(2026, 1, 8), 130), bar(date(2026, 1, 9), 110)]
    ladder = highs.build_ladder(d)
    assert [(s.level, s.last_dt.day) for s in ladder] == [(110, 9), (130, 8), (150, 6)]
    assert highs.last_at_or_above(ladder, 125).last_dt == date(2026, 1, 8)
    assert highs.last_at_or_above(ladder, 130).last_dt == date(2026, 1, 8)
    assert highs.last_at_or_above(ladder, 131).last_dt == date(2026, 1, 6)
    assert highs.last_at_or_above(ladder, 151) is None
    assert highs.all_time_high(ladder).level == 150


def test_monthly_extends_before_daily():
    daily = [bar(date(2024, 1, 2), 100), bar(date(2026, 1, 5), 120)]
    monthly = [bar(date(2015, 6, 1), 300), bar(date(2019, 3, 4), 200),
               bar(date(2024, 1, 2), 999)]  # 일봉과 같은 달 → 쓰지 않음
    ladder = highs.build_ladder(daily, monthly)
    assert [(s.level, s.last_dt, s.source) for s in ladder] == [
        (120, date(2026, 1, 5), "D"), (200, date(2019, 3, 4), "M"), (300, date(2015, 6, 1), "M")]


def test_partial_month_before_daily_start_is_used():
    # 일봉이 1/10부터. 1월 월봉(첫 거래일 1/2)의 고가 400은 1/2~1/9 사이에서 나왔다고 본다
    daily = [bar(date(2024, 1, 10), 100), bar(date(2026, 1, 5), 120)]
    monthly = [bar(date(2024, 1, 2), 400)]
    ladder = highs.build_ladder(daily, monthly)
    assert ladder[-1].level == 400 and ladder[-1].source == "M"


@pytest.mark.parametrize("seed", range(30))
def test_ladder_lookup_matches_naive_scan(seed):
    rnd = random.Random(seed)
    ds = weekdays(date(2023, 1, 2), 200)
    daily = [bar(d, rnd.randint(50, 500)) for d in ds]
    ladder = highs.build_ladder(daily)
    for p in range(40, 520, 9):
        naive = max((b.date for b in daily if b.high >= p), default=None)
        step = highs.last_at_or_above(ladder, p)
        assert (step.last_dt if step else None) == naive


def _two_years(start=date(2024, 1, 1)):
    return weekdays(start, 490)


def test_evaluate_near_and_none():
    m2 = highs.M2(price=10000, date=date(2025, 6, 2), days_used=490)
    today = date(2026, 12, 7)
    assert highs.evaluate(9500, m2, [], today).state == "near"
    assert highs.evaluate(10000, m2, [], today).state == "near"     # 같으면 돌파 아님
    assert highs.evaluate(9499, m2, [], today).state is None
    assert highs.evaluate(9600, m2, [], today, near_ratio=0.97).state is None
    assert highs.evaluate(9500, m2, [], today).label == "신고가 근접"


def test_evaluate_break_n_years_and_ath():
    today = date(2026, 12, 7)
    daily = [bar(d, 100) for d in _two_years(date(2024, 12, 2))]
    monthly = [bar(date(2015, 3, 2), 500), bar(date(2019, 7, 1), 300)]
    ladder = highs.build_ladder(daily, monthly)
    m2 = highs.compute_m2(daily, 490)

    s = highs.evaluate(250, m2, ladder, today)
    assert s.state == "break" and s.last_at_or_above.last_dt == date(2019, 7, 1)
    assert s.n_years == 7 and s.label == "7년 신고가" and not s.is_ath

    s = highs.evaluate(400, m2, ladder, today)
    assert s.n_years == 11 and s.last_at_or_above.source == "M"

    s = highs.evaluate(501, m2, ladder, today)
    assert s.is_ath and s.label == "역사적 신고가" and s.n_years is None


def test_break_just_beyond_m2_window_is_at_least_two_years():
    today = date(2026, 12, 7)
    old = bar(today - timedelta(days=700), 200)   # 약 1.92년 전(490거래일 바로 밖)
    recent = [bar(d, 100) for d in weekdays(today - timedelta(days=690), 470)]
    ladder = highs.build_ladder([old] + recent)
    m2 = highs.compute_m2(recent, 490)
    s = highs.evaluate(150, m2, ladder, today, history_days=490)
    assert s.state == "break" and s.years < 2 and s.n_years == 2


def test_short_history_is_not_ath_but_short():
    daily = bars_from_closes([100, 120, 110], start=date(2026, 11, 2))
    ladder = highs.build_ladder(daily)
    m2 = highs.compute_m2(daily, 490)
    assert m2.days_used == 3
    s = highs.evaluate(130, m2, ladder, date(2026, 12, 7))
    assert s.state == "short" and not s.is_ath and not s.passed and s.label == "상장 2년 미만"


# ---------------------------------------------------------------- 돌파 유지·이력 부족 (실제 사례를 숫자로 재현)
from goldkey.config import ThreeBeatConfig  # noqa: E402
from goldkey.jobs import indicators  # noqa: E402
from goldkey.logic.bars import Bar  # noqa: E402

FRI = date(2026, 12, 4)
MON = date(2026, 12, 7)


def days_ending(last: date, n: int) -> list[date]:
    out, d = [], last
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return out[::-1]


def series(n: int, base_high: int, special: dict[date, tuple[int, int]], last: date = FRI) -> list[Bar]:
    """n개 평일 봉(마지막 = last). special[날짜] = (고가, 종가), 나머지는 고가·종가 base_high."""
    out = []
    for d in days_ending(last, n):
        h, c = special.get(d, (base_high, base_high))
        out.append(Bar(d, c, h, c, c, 1000, c * 1000))
    return out


def genians() -> list[Bar]:
    # DB(2026-12-06)와 같은 돌파 3번: 11/30(옛 고점 45,400·11/25), 12/3(51,000·12/2), 12/4(53,700·12/3)
    return series(520, 40000, {
        date(2026, 11, 25): (45400, 39500),      # 고가만 튐(종가는 옛 고점 아래)
        date(2026, 11, 26): (44000, 43000), date(2026, 11, 27): (44000, 43500),
        date(2026, 11, 30): (47000, 46000),
        date(2026, 12, 1): (46500, 45000),
        date(2026, 12, 2): (51000, 46500),
        date(2026, 12, 3): (53700, 51900),
        date(2026, 12, 4): (62400, 54800),
    })


def xgate() -> list[Bar]:
    return series(520, 28000, {date(2026, 5, 27): (30550, 29000), date(2026, 12, 3): (25850, 25850),
                               date(2026, 12, 4): (33600, 31650)})


def status_on_monday(daily, price, monthly=None, cfg=ThreeBeatConfig()):
    stats, ladder = indicators.compute("X", daily, monthly or [], cfg)
    m2 = highs.M2(stats.m2, stats.m2_dt, stats.m2_days)
    return highs.evaluate(price, m2, ladder, MON, cfg.near_ratio, history_days=stats.hist_days,
                          min_history_days=cfg.min_history_days, recent_break=stats.recent_break()), stats


def test_genians_three_breaks_first_is_representative():
    evs = highs.find_breaks(genians(), None, 490, 9)
    assert [(e.dt, e.old_peak, e.old_peak_dt) for e in evs] == [
        (date(2026, 11, 30), 45400, date(2026, 11, 25)),
        (date(2026, 12, 3), 51000, date(2026, 12, 2)),
        (date(2026, 12, 4), 53700, date(2026, 12, 3))]
    rb = highs.summarize_breaks(evs)
    assert rb.first.dt == date(2026, 11, 30) and rb.last_dt == FRI and rb.count == 3 and rb.best_is_ath
    assert rb.hold_price(0.95) == 43130

    s, st = status_on_monday(genians(), 54800)
    assert (st.m2, st.near_price) == (62400, 59280)           # 근접 기준엔 못 미침
    assert s.state == "hold" and s.label == "역사적 신고가 유지" and s.passed
    assert (st.brk_dt, st.brk_peak, st.brk_peak_dt, st.brk_hold_price, st.brk_last_dt, st.brk_count) == (
        date(2026, 11, 30), 45400, date(2026, 11, 25), 43130, FRI, 3)
    assert status_on_monday(genians(), 43130)[0].state == "hold"
    assert status_on_monday(genians(), 43129)[0].state is None


def test_xgate_hold_and_today_break_wins():
    evs = highs.find_breaks(xgate(), None, 490, 9)
    assert [(e.dt, e.old_peak, e.old_peak_dt, e.is_ath) for e in evs] == [(FRI, 30550, date(2026, 5, 27), True)]
    s, st = status_on_monday(xgate(), 31650)
    assert s.state == "hold" and st.brk_hold_price == 29022.5 and s.recent_break.first.dt == FRI
    assert status_on_monday(xgate(), 29022)[0].state is None
    assert status_on_monday(xgate(), 33601)[0].state == "break"


def test_listed_75_days_is_short_even_above_m2():
    daily = series(75, 30000, {date(2026, 12, 1): (33100, 32000), FRI: (32800, 31750)})
    assert highs.find_breaks(daily, None, 490, 9) == []
    s, st = status_on_monday(daily, 31750)
    assert st.hist_days == 75 and s.state == "short" and not s.passed and not s.is_ath
    assert status_on_monday(daily, 33200)[0].state == "short"


@pytest.mark.parametrize("bars_ago, state", [(9, "hold"), (10, None)])
def test_recent_break_window_is_ten_days_including_today(bars_ago, state):
    days = days_ending(FRI, 520)
    brk = days[-bars_ago]                      # 마지막 완성 봉에서 bars_ago-1개 앞 → 월요일 포함 bars_ago+1거래일째
    daily = series(520, 1000, {brk: (1200, 1100)})
    s, _ = status_on_monday(daily, 1100)      # 1100 < M2 1200 × 0.95 → 근접도 아님
    assert s.state == state


def test_grade_at_break_uses_only_bars_before_break_and_monthly():
    daily = series(520, 1000, {date(2026, 12, 2): (1500, 1500), FRI: (3000, 2900)})
    monthly = [Bar(date(2019, 3, 4), 1800, 1800, 1800, 1800, 1, 1)]   # 약 7.7년 전 고점
    ev = highs.find_breaks(daily, monthly, 490, 9)
    assert ev[0].dt == date(2026, 12, 2) and ev[0].n_years == 7 and not ev[0].is_ath  # 12/4의 3,000은 안 봄
    assert ev[1].dt == FRI and ev[1].is_ath
    rb = highs.summarize_breaks(ev)
    assert rb.first.dt == date(2026, 12, 2) and rb.best_is_ath   # 대표는 첫 돌파, 등급은 기간 안 최고


def _st(state, ath=False, n=None, ratio=1.0, brk_last=None, price=None, peak=None):
    m2 = highs.M2(1000, date(2026, 1, 2), 490)
    rb = None
    if state == "hold":
        first = highs.BreakEvent(brk_last, 0, peak, brk_last, n, ath)
        rb = highs.RecentBreak(first, brk_last, 1, n, ath)
        ratio = price / 1000
    return highs.HighStatus(state, m2, ratio, None, None, n, ath, rb)


def test_sort_key_order():
    rows = {
        "near_far": _st("near", ratio=0.96),
        "near_close": _st("near", ratio=0.99),
        "brk3": _st("break", n=3, ratio=1.02),
        "hold7": _st("hold", n=7, brk_last=date(2026, 12, 1), price=950, peak=900),
        "brk7": _st("break", n=7, ratio=1.01),
        "hold_ath_old": _st("hold", ath=True, brk_last=date(2026, 11, 30), price=990, peak=900),
        "hold_ath": _st("hold", ath=True, brk_last=FRI, price=950, peak=900),
        "brk_ath": _st("break", ath=True, ratio=1.05),
        "none": _st(None, ratio=0.5),
        "short": _st("short"),
    }
    order = sorted(rows, key=lambda k: highs.sort_key(rows[k]))
    assert order[:8] == ["brk_ath", "hold_ath", "hold_ath_old", "brk7", "hold7", "brk3", "near_close", "near_far"]
    assert set(order[8:]) == {"none", "short"}
