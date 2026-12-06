import random
from datetime import date

import pytest

from goldkey.logic import golden_cross as gc
from tests.bars_util import bars_from_closes


def sma(xs, n):
    return sum(xs[-n:]) / n


def brute_passes(prior_closes, price, short=5, long=20, within=3):
    """정의 그대로: 오늘 포함 최근 within일 중 교차한 날이 있고, 오늘 단기 > 장기."""
    closes = list(prior_closes) + [price]
    def above(i):  # i일(0..len-1)까지 기준
        xs = closes[: i + 1]
        if len(xs) < long:
            return None
        return sma(xs, short) > sma(xs, long)
    t = len(closes) - 1
    if not above(t):
        return False
    for k in range(within):
        a, b = above(t - k), above(t - k - 1)
        if a is True and b is False:
            return True
    return False


def test_threshold_formula_matches_definition():
    closes = [100 + (i % 7) * 3 for i in range(30)]
    prep = gc.prepare(bars_from_closes(closes))
    s4, s19 = sum(closes[-4:]), sum(closes[-19:])
    assert prep.sum_short == s4 and prep.sum_long == s19
    assert prep.threshold == pytest.approx((s19 - 4 * s4) / 3)


def test_today_cross():
    # 20일 동안 100, 그 뒤 4일 90 → 5일선 < 20일선. 오늘 크게 오르면 교차
    closes = [100] * 20 + [90] * 4
    prep = gc.prepare(bars_from_closes(closes))
    assert prep.prev_below and prep.recent_cross_dt is None
    t = prep.threshold
    assert not gc.passes(prep, int(t))           # 경계값 자체는 '넘음'이 아님(정수 경계일 때)
    assert gc.passes(prep, int(t) + 1)
    assert not gc.passes(prep, 95)


def test_cross_yesterday_still_above_passes_and_falling_back_fails():
    closes = [100] * 20 + [90] * 4 + [200]       # 마지막 날(어제) 교차
    bars = bars_from_closes(closes)
    prep = gc.prepare(bars)
    assert not prep.prev_below and prep.recent_cross_dt == bars[-1].date
    assert gc.passes(prep, 200)                   # 지금도 위
    # 경계 = (S19 - 4·S4)/3 = (1960 - 1880)/3 ≈ 26.7. 그보다 낮으면 5일선이 다시 아래 → 탈락
    assert prep.threshold == pytest.approx(80 / 3)
    assert gc.passes(prep, 27)
    assert not gc.passes(prep, 26)


def test_cross_three_days_ago_is_too_old():
    closes = [100] * 20 + [90] * 4 + [200, 200, 200]   # 교차는 사흘 전(오늘 포함 4거래일째)
    prep = gc.prepare(bars_from_closes(closes))
    assert prep.recent_cross_dt is None and not prep.prev_below
    assert not gc.passes(prep, 200)


def test_not_enough_data():
    assert gc.prepare(bars_from_closes([100] * 19)) is None
    assert gc.passes_on_close(bars_from_closes([100] * 20)) is None


def test_passes_on_close_uses_last_bar_as_today():
    assert gc.passes_on_close(bars_from_closes([100] * 20 + [90] * 4 + [200])) is True
    assert gc.passes_on_close(bars_from_closes([100] * 25)) is False


def test_cross_dates():
    bars = bars_from_closes([100] * 20 + [90] * 4 + [200])
    assert gc.cross_dates(bars) == [bars[-1].date]


@pytest.mark.parametrize("seed", range(40))
def test_random_against_brute_force(seed):
    rnd = random.Random(seed)
    closes = [1000]
    for _ in range(40):
        closes.append(max(1, closes[-1] + rnd.randint(-60, 60)))
    prep = gc.prepare(bars_from_closes(closes))
    for price in range(max(1, min(closes) - 100), max(closes) + 100, 7):
        assert gc.passes(prep, price) == brute_passes(closes, price), (seed, price)


def test_other_windows():
    rnd = random.Random(7)
    closes = [500 + rnd.randint(-40, 40) for _ in range(70)]
    prep = gc.prepare(bars_from_closes(closes), short=10, long=60, within=5)
    for price in range(380, 640, 3):
        assert gc.passes(prep, price) == brute_passes(closes, price, 10, 60, 5)


def test_last_date():
    bars = bars_from_closes([100] * 22, start=date(2026, 3, 2))
    assert gc.prepare(bars).last_date == bars[-1].date


def test_needs_21_bars_including_today():
    # 오늘을 뺀 봉 19개 → 준비 안 됨, 20개 → 준비됨(어제 20일선 있음)
    assert gc.prepare(bars_from_closes([100] * 19)) is None
    prep = gc.prepare(bars_from_closes([100] * 15 + [90] * 5))
    assert prep is not None and prep.prev_below and prep.recent_cross_dt is None
    # 종가 기준: 봉 20개 → None, 21개 → 판정
    assert gc.passes_on_close(bars_from_closes([100] * 15 + [90] * 5)) is None
    assert gc.passes_on_close(bars_from_closes([100] * 15 + [90] * 5 + [200])) is True   # 21개째 교차
    assert gc.passes_on_close(bars_from_closes([100] * 15 + [90] * 5 + [91])) is False


def test_threshold_text_negative_means_already_above():
    assert gc.always_above(-21033.3) and gc.always_above(0)
    assert not gc.always_above(0.5) and not gc.always_above(None)
    assert gc.threshold_text(-21033.3) == "이미 위(어떤 가격이어도 5일선 > 20일선)"
    assert gc.threshold_text(173233.4) == "173,233원 초과"
    assert gc.threshold_text(None) == "자료 부족"
    # 경계가 음수인 실제 모양: 최근 종가가 크게 올라 S19 < 4·S4
    prep = gc.prepare(bars_from_closes([100] * 15 + [300] * 5))
    assert prep.threshold < 0 and gc.is_above(prep, 1)
