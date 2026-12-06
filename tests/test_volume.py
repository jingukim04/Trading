from goldkey.logic.volume import avg_volume, check
from tests.bars_util import bars_from_closes


def test_avg_needs_full_window():
    bars = bars_from_closes([100] * 19, volumes=[1000] * 19)
    assert avg_volume(bars, 20) is None
    bars = bars_from_closes([100] * 25, volumes=[9999] * 5 + [1000] * 20)
    assert avg_volume(bars, 20) == 1000  # 최근 20일만


def test_volume_double_of_average():
    r = check(2000, 1, 1000.0)
    assert r.passed and r.by_volume and not r.by_value and r.ratio == 2.0
    assert not check(1999, 1, 1000.0).passed


def test_value_threshold_alone_passes():
    r = check(10, 10_000_000_000, 1000.0)
    assert r.passed and r.by_value and not r.by_volume
    assert not check(10, 9_999_999_999, 1000.0).passed


def test_no_average_only_value_counts():
    assert not check(10**9, 0, None).passed
    assert check(10**9, 20_000_000_000, None).passed
    assert check(None, None, None).ratio is None


def test_custom_settings():
    assert check(1500, 0, 1000.0, mult=1.5).passed
    assert check(10, 5, 1000.0, value_min_krw=5).passed
