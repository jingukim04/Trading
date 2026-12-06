from datetime import date

from goldkey.config import Config, KiwoomConfig
from goldkey.db.store import StockRow, Store
from goldkey.jobs.indicators import recompute_all
from tests.test_highs import genians


def test_recompute_all_from_stored_bars_without_kiwoom():
    s = Store(":memory:")
    s.upsert_stocks([StockRow("263860", "지니언스", "KOSDAQ", "10", "common"),
                     StockRow("000001", "빈종목", "KOSDAQ", "10", "common")])
    with s.transaction() as c:
        s.replace_daily("263860", genians(), c)
    done, skipped = recompute_all(s, Config(kiwoom=KiwoomConfig()))   # 키움 클라이언트를 받지 않는다
    assert (done, skipped) == (1, 1)
    st = s.chart_stats("263860")
    assert st.hist_days == 520 and st.brk_dt == date(2026, 11, 30) and st.brk_count == 3
    assert s.ladder("263860")[-1].level == 62400
    assert recompute_all(s, Config(kiwoom=KiwoomConfig()), ["263860"]) == (1, 0)


def test_compute_fills_kki():
    from goldkey.config import LeaderConfig, ThreeBeatConfig
    from goldkey.jobs.indicators import compute
    from goldkey.logic.bars import Bar
    from tests.test_highs import days_ending
    ds = days_ending(date(2026, 12, 4), 30)
    bars = [Bar(d, 100, 100, 100, 100, 1, 10**9) for d in ds]
    bars[20] = Bar(ds[20], 112, 112, 112, 112, 1, 2 * 10**11)       # +12%, 2,000억
    st, _ = compute("X", bars, [], ThreeBeatConfig(), LeaderConfig())
    assert st.kki and st.kki_dt == ds[20]
    st, _ = compute("X", bars, [], ThreeBeatConfig(), LeaderConfig(kki_value_krw=3 * 10**11))
    assert st.kki is False and st.kki_dt is None
