from datetime import date, datetime

from goldkey.clock import KST
from goldkey.logic.badges import gap, kki_date
from goldkey.logic.bars import Bar
from tests.test_highs import days_ending

FRI = date(2026, 12, 4)
EOK = 100_000_000


def bars(spec: dict[int, tuple[float, int]], n=300):
    """spec[봉 위치(끝에서)] = (등락률%, 거래대금 억). 나머지는 보합·10억."""
    out, close = [], 10000.0
    ds = days_ending(FRI, n)
    for i, d in enumerate(ds):
        back = n - 1 - i
        chg, val = spec.get(back, (0.0, 10))
        close = close * (1 + chg / 100)
        c = round(close)
        out.append(Bar(d, c, c, c, c, 1, val * EOK))
    return out


def test_kki_value_and_change_boundaries():
    assert kki_date(bars({5: (10.0, 1000)})) == days_ending(FRI, 6)[0]
    assert kki_date(bars({5: (9.9, 5000)})) is None
    assert kki_date(bars({5: (15.0, 999)})) is None


def test_kki_window_and_most_recent():
    assert kki_date(bars({249: (12.0, 2000)})) is not None        # 250거래일째(끝 봉 포함)
    assert kki_date(bars({250: (12.0, 2000)})) is None
    assert kki_date(bars({200: (12.0, 2000), 10: (11.0, 1500)})) == days_ending(FRI, 11)[0]


def test_gap_boundaries():
    t = lambda hh, mm: datetime(2026, 12, 7, hh, mm, tzinfo=KST)
    assert gap(10200, 10000, t(9, 30)).watching
    assert gap(10199, 10000, t(9, 30)) is None
    g = gap(10500, 10000, t(10, 0))
    assert round(g.rate, 1) == 5.0 and not g.watching
    assert gap(10500, 10000, t(9, 59)).watching
    assert not gap(10500, 10000, None).watching                  # 장 마감 모드: 배지 대신 정보만
    assert not gap(10500, 10000, t(9, 30), trading_day=date(2026, 12, 4)).watching
    assert gap(None, 10000, t(9, 30)) is None
