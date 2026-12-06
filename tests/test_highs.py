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
    s = highs.evaluate(150, m2, ladder, today)
    assert s.state == "break" and s.years < 2 and s.n_years == 2


def test_short_history_breaks_to_ath():
    daily = bars_from_closes([100, 120, 110], start=date(2026, 11, 2))
    ladder = highs.build_ladder(daily)
    m2 = highs.compute_m2(daily, 490)
    assert m2.days_used == 3
    assert highs.evaluate(130, m2, ladder, date(2026, 12, 7)).is_ath
