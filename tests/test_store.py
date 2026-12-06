from datetime import date

from goldkey.db.store import ChartStats, StockRow, Store
from goldkey.logic.highs import LadderStep
from tests.bars_util import bars_from_closes


def make_store() -> Store:
    return Store(":memory:")


def test_stocks_upsert_and_universe():
    s = make_store()
    s.upsert_stocks([
        StockRow("005930", "삼성전자", "KOSPI", "0", "common", listed_dt=date(1975, 6, 11)),
        StockRow("005935", "삼성전자우", "KOSPI", "0", "preferred"),
        StockRow("069500", "KODEX 200", "OTHER", "8", "etf"),
        StockRow("247540", "에코프로비엠", "KOSDAQ", "10", "common"),
    ])
    assert [r.code for r in s.universe()] == ["005930", "247540"]
    s.upsert_stocks([StockRow("005930", "삼성전자", "KOSPI", "0", "common", state="관리종목", is_managed=True)])
    assert s.stock("005930").is_managed and s.stock("005930").listed_dt is None
    assert s.kind_counts()[("KOSPI", "common")] == 1


def test_daily_replace_and_query():
    s = make_store()
    bars = bars_from_closes([100, 110, 120, 130], start=date(2026, 3, 2))
    with s.transaction() as c:
        s.replace_daily("005930", bars, c)
    assert [b.close for b in s.daily("005930")] == [100, 110, 120, 130]
    assert [b.close for b in s.daily("005930", limit=2)] == [120, 130]
    assert [b.close for b in s.daily("005930", until=date(2026, 3, 3))] == [100, 110]
    with s.transaction() as c:
        s.replace_daily("005930", bars[:2], c)  # 통째로 바뀜
    assert len(s.daily("005930")) == 2
    assert s.daily("000000") == []


def test_ladder_and_chart_stats_round_trip():
    s = make_store()
    steps = [LadderStep(130, date(2026, 3, 5), "D"), LadderStep(500, date(2015, 6, 1), "M")]
    s.replace_ladder("005930", steps)
    assert s.ladder("005930") == steps
    st = ChartStats("005930", date(2026, 3, 5), 130, 130, date(2026, 3, 5), 4, 123.5, 500, date(2015, 6, 1),
                    470, 1960, 26.7, False, date(2026, 3, 5), 1000.0)
    s.save_chart_stats(st)
    assert s.chart_stats("005930") == st


def test_backfill_progress():
    s = make_store()
    s.mark_backfill_error("000660", "timeout")
    assert s.backfill_done_codes() == set()
    with s.transaction() as c:
        s.mark_backfill_done("000660", daily_rows=740, monthly_rows=300, first_daily=date(2023, 12, 7),
                             first_monthly=None, conn=c)
    assert s.backfill_done_codes() == {"000660"}
    row = s.conn.execute("SELECT * FROM backfill_progress").fetchone()
    assert row["attempts"] == 2 and row["error"] is None
    s.reset_backfill(["000660"])
    assert s.backfill_done_codes() == set()


def test_job_runs():
    s = make_store()
    rid = s.job_start("backfill")
    s.job_finish(rid, "ok", "done=1")
    r = s.conn.execute("SELECT * FROM job_runs").fetchone()
    assert (r["status"], r["message"]) == ("ok", "done=1") and r["finished_at"]
