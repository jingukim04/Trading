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


def test_chart_stats_break_fields_round_trip():
    s = make_store()
    st = ChartStats("263860", date(2026, 12, 4), 54800, 62400, date(2026, 12, 4), 490, 59280.0, 62400,
                    date(2026, 12, 4), 1, 2, 3.0, True, None, 1000.0, hist_days=729,
                    brk_dt=date(2026, 11, 30), brk_close=46000, brk_peak=45400, brk_peak_dt=date(2026, 11, 25),
                    brk_hold_price=43130.0, brk_n_years=None, brk_is_ath=True, brk_last_dt=date(2026, 12, 4),
                    brk_count=3)
    s.save_chart_stats(st)
    got = s.chart_stats("263860")
    assert got == st
    rb = got.recent_break()
    assert rb.first.old_peak == 45400 and rb.count == 3 and rb.best_is_ath and rb.hold_price(0.95) == 43130


def test_old_db_gets_new_columns(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE chart_stats (code TEXT PRIMARY KEY, calc_dt TEXT NOT NULL, prev_close INTEGER, "
              "m2 INTEGER, m2_dt TEXT, m2_days INTEGER, near_price REAL, ath INTEGER, ath_dt TEXT, "
              "gc_sum_short INTEGER, gc_sum_long INTEGER, gc_price REAL, gc_prev_below INTEGER, "
              "gc_recent_dt TEXT, vol_avg20 REAL, kki INTEGER, kki_dt TEXT, updated_at TEXT NOT NULL)")
    c.execute("INSERT INTO chart_stats (code, calc_dt, m2, updated_at) VALUES ('005930', '2026-12-04', 1, 'x')")
    c.commit()
    c.close()
    with Store(path) as s:
        cols = {r["name"] for r in s.conn.execute("PRAGMA table_info(chart_stats)")}
        assert {"hist_days", "brk_dt", "brk_hold_price", "brk_count"} <= cols
        old = s.chart_stats("005930")
        assert old.m2 == 1 and old.hist_days is None and old.recent_break() is None
    with Store(path):   # 두 번 열어도 문제없음
        pass


def test_theme_cache_and_my_dict():
    s = make_store()
    assert s.themes_updated() is None
    s.replace_themes([("T1", "반도체", 2), ("T2", "HBM", 1)],
                     {"T1": [("005930", "삼성전자"), ("000660", "SK하이닉스")], "T2": [("000660", "SK하이닉스")]},
                     date(2026, 12, 6))
    assert s.themes_updated() == date(2026, 12, 6)
    assert s.stock_themes() == {"000660": ["T1", "T2"], "005930": ["T1"]}
    assert s.theme_names() == {"T1": "반도체", "T2": "HBM"}
    s.replace_themes([("T3", "전선", 0)], {}, date(2026, 12, 7))     # 통째로 바뀜
    assert s.theme_names() == {"T3": "전선"} and s.stock_themes() == {}
    s.add_my_theme("000660", "HBM", "assign", "메모")
    s.add_my_theme("000660", "HBM", "assign", "고친 메모")              # 같은 규칙은 덮어씀
    s.add_my_theme("005930", "반도체", "exclude")
    rows = s.my_themes()
    assert [(r["code"], r["action"], r["memo"]) for r in rows] == [("000660", "assign", "고친 메모"),
                                                                    ("005930", "exclude", "")]
    s.delete_my_theme(rows[0]["id"])
    assert len(s.my_themes()) == 1


def test_kki_saved_and_mapped():
    s = make_store()
    st = ChartStats("005930", date(2026, 12, 4), 1, 1, date(2026, 12, 4), 490, 0.95, 1, date(2026, 12, 4),
                    1, 1, 1.0, False, None, 1.0, kki=True, kki_dt=date(2026, 11, 3))
    s.save_chart_stats(st)
    assert s.chart_stats("005930").kki_dt == date(2026, 11, 3)
    assert s.kki_map() == {"005930": date(2026, 11, 3)}


def test_import_my_themes_add_and_replace():
    s = make_store()
    s.add_my_theme("000001", "A", "assign")
    s.import_my_themes([("000002", "B", "assign", "m"), ("000001", "A", "assign", "new")])
    assert [(r["code"], r["memo"]) for r in s.my_themes()] == [("000001", "new"), ("000002", "m")]
    s.import_my_themes([("000003", "C", "exclude", "")], replace=True)
    assert [r["code"] for r in s.my_themes()] == ["000003"]


def test_theme_links_and_classify_needed():
    from datetime import date
    s = make_store()
    s.set_theme_link("반도체_생산", "link", "반도체")
    s.set_theme_link("코스닥_라이징스타", "hide")
    assert s.theme_links() == {"반도체_생산": ("link", "반도체"), "코스닥_라이징스타": ("hide", None)}
    s.import_theme_links([("2차전지", "link", "배터리", "")], replace=True)
    assert list(s.theme_links()) == ["2차전지"]
    d = date(2026, 12, 4)
    s.add_classify_needed(d, [("000001", "가", 5, 3.0, 100, "업종: IT"), ("000002", "나", 9, 1.0, 50, "")])
    s.add_classify_needed(d, [("000001", "가", 3, 2.0, 120, "업종: IT")])
    rows = s.classify_needed(d)
    assert [(r["code"], r["best_rank"], r["max_chg"], r["value_krw"]) for r in rows] == [
        ("000001", 3, 3.0, 120), ("000002", 9, 1.0, 50)]
    s.add_my_theme("000001", "보안", "assign")
    assert [r["code"] for r in s.classify_needed(d)] == ["000002"]


def test_close_snapshot_roundtrip():
    s = make_store()
    assert s.close_snapshot(date(2026, 12, 7)) is None
    q = [{"rank": 1, "code": "053300", "name": "한국정보인증", "price": 9000, "change_rate": 29.93,
          "value_krw": 246_200_000_000, "open": 7000, "base_price": 6927}]
    s.save_close_snapshot(date(2026, 12, 7), "minute", q, [{"code": "001", "name": "코스피", "value": 1.0,
                                                           "change_rate": 0.5}], [])
    s.save_close_snapshot(date(2026, 12, 7), "live", q, [], [])     # 같은 날 다시 저장하면 바꿈
    snap = s.close_snapshot(date(2026, 12, 7))
    assert snap["src"] == "live" and snap["quotes"] == q and snap["dt"] == date(2026, 12, 7)
    s.close()
