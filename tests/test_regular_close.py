import sqlite3
from datetime import date, datetime

import pytest

from goldkey.clock import KST
from goldkey.config import Config, KiwoomConfig
from goldkey.db.store import StockRow, Store
from goldkey.jobs.daily import run_daily
from goldkey.jobs.regular_close import keep_base, run_base_close, run_regular_close
from goldkey.logic.bars import Bar
from goldkey.logic.regular_close import RawBar, fix_series
from tests.conftest import make_client

D = date


def bar(d, close, low=None, high=None, vol=100):
    return Bar(d, close, high or close + 1000, low or close - 1000, close, vol, close * vol)


# ---------------------------------------------------------------- 규칙
def test_fix_series_rules():
    raw = [
        RawBar(bar(D(2026, 9, 11), 10000), None),          # 9/14 전: regular
        RawBar(bar(D(2026, 9, 14), 10200), +200),
        RawBar(bar(D(2026, 9, 15), 10500), +400),          # → 9/14 정규장 = 10500-400 = 10100
        RawBar(bar(D(2026, 9, 16), 10600, low=10550, high=10900), +300),   # → 9/15 = 10300 (범위 안)
        RawBar(bar(D(2026, 9, 17), 13000), +5000),         # → 9/16 = 8000: 범위(10550~10900) 밖
    ]
    fixed, issues = fix_series(raw, code="X")
    got = {fb.bar.date: (fb.bar.close, fb.close_ext, fb.close_src) for fb in fixed}
    assert got[D(2026, 9, 11)] == (10000, 10000, "regular")
    assert got[D(2026, 9, 14)] == (10100, 10200, "next_day")
    assert got[D(2026, 9, 15)] == (10300, 10500, "next_day")
    assert got[D(2026, 9, 16)] == (10600, 10600, "ext")           # 범위 밖 → 그대로
    assert got[D(2026, 9, 17)] == (13000, 13000, "ext")           # 마지막 봉
    assert [(i.date, i.estimate) for i in issues] == [(D(2026, 9, 16), 8000)]
    f14 = next(fb for fb in fixed if fb.bar.date == D(2026, 9, 14))
    assert (f14.bar.high, f14.bar.low, f14.bar.volume) == (11200, 9200, 100)   # 고가·저가·거래량은 그대로


# ---------------------------------------------------------------- 저장·마이그레이션
def test_migration_fills_close_meta(tmp_path):
    p = tmp_path / "m.db"
    con = sqlite3.connect(p)
    con.execute("CREATE TABLE daily_bars (code TEXT NOT NULL, dt TEXT NOT NULL, open INTEGER, high INTEGER, "
                "low INTEGER, close INTEGER, volume INTEGER, value_krw INTEGER, adj_flag INTEGER NOT NULL DEFAULT 1, "
                "PRIMARY KEY (code, dt)) WITHOUT ROWID")
    con.executemany("INSERT INTO daily_bars (code, dt, close) VALUES ('A', ?, ?)",
                    [("2026-09-11", 100), ("2026-09-14", 200)])
    con.commit()
    con.close()
    with Store(p) as s:
        assert s.daily_close_meta("A")[D(2026, 9, 11)][:3] == (100, 100, "regular")
        assert s.daily_close_meta("A")[D(2026, 9, 14)][:3] == (200, 200, "ext")
        s.set_daily_close("A", D(2026, 9, 14), 190, "next_day")
        s.conn.commit()
    with Store(p) as s:                                     # 다시 열어도 그대로
        assert s.daily_close_meta("A")[D(2026, 9, 14)][:3] == (190, 200, "next_day")
        assert s.fill_close_meta() == 0


def test_replace_keeps_base_and_insert_new_only():
    s = Store(":memory:")
    s.replace_daily("A", [bar(D(2026, 12, 3), 100), bar(D(2026, 12, 4), 200)])
    s.set_daily_close("A", D(2026, 12, 4), 195, "base")
    fixed, _ = fix_series([RawBar(bar(D(2026, 12, 3), 100), None), RawBar(bar(D(2026, 12, 4), 200), +100)])
    kept = keep_base(fixed, s.daily_close_meta("A"))
    assert (kept[-1].bar.close, kept[-1].close_src) == (195, "base")
    s.replace_daily("A", kept)
    assert s.daily("A")[-1].close == 195
    assert s.insert_new_daily("A", [bar(D(2026, 12, 4), 999), bar(D(2026, 12, 7), 210)]) == 1
    assert [b.close for b in s.daily("A")] == [100, 195, 210]


# ---------------------------------------------------------------- 작업(가짜 키움)
def ka10081(rows):
    """rows: (YYYYMMDD, 종가, 전일대비) 최신이 앞."""
    return {"return_code": 0, "stk_cd": "X", "stk_dt_pole_chart_qry": [
        {"cur_prc": str(c), "trde_qty": "100", "trde_prica": "1", "dt": d, "open_pric": str(c),
         "high_pric": str(c + 1000), "low_pric": str(c - 1000), "pred_pre": f"{p:+d}", "pred_pre_sig": "2",
         "trde_tern_rt": "0"} for d, c, p in rows]}


def watch(rows):
    return {"return_code": 0, "atn_stk_infr": [
        {"stk_cd": c, "stk_nm": c, "cur_prc": "1", "base_pric": str(b), "pred_pre": "0", "pre_sig": "3",
         "flu_rt": "0", "open_pric": "1", "high_pric": "1", "low_pric": "1", "close_pric": "1", "trde_qty": "1",
         "trde_prica": "1", "cntr_str": "0", "upl_pric": "1", "lst_pric": "1", "dt": dt, "cntr_tm": "084000"}
        for c, b, dt in rows]}


@pytest.fixture
def store():
    s = Store(":memory:")
    s.upsert_stocks([StockRow("000001", "가", "KOSPI", "0", "common"), StockRow("000002", "나", "KOSPI", "0", "common")])
    for code in ("000001", "000002"):
        s.replace_daily(code, [bar(D(2026, 12, 2), 10000), bar(D(2026, 12, 3), 10400), bar(D(2026, 12, 4), 10300)])
    yield s
    s.close()


CFG = Config(kiwoom=KiwoomConfig())
MON_0840 = datetime(2026, 12, 7, 8, 40, tzinfo=KST)


async def test_regular_close_fixes_ext_and_skips_adjusted(server, fake_time, store):
    rows1 = [("20261207", 10500, +150), ("20261204", 10300, -200), ("20261203", 10400, +300), ("20261202", 10000, 0)]
    server.add("ka10081", ka10081(rows1))
    server.add("ka10081", ka10081(rows1))                                                  # 수정 전 = 같음
    rows2 = [("20261204", 5150, -100), ("20261203", 5200, 0)]
    server.add("ka10081", ka10081(rows2))                                  # 액면분할 등: 값이 다름
    server.add("ka10081", ka10081(rows2))
    r = await run_regular_close(make_client(server, fake_time), store, CFG, now=lambda: MON_0840)
    m = store.daily_close_meta("000001")
    assert m[D(2026, 12, 2)][:3] == (10100, 10000, "next_day")       # 10400-300
    assert m[D(2026, 12, 3)][:3] == (10500, 10400, "next_day")       # 10300-(-200)
    assert m[D(2026, 12, 4)][:3] == (10350, 10300, "next_day")       # 12/7 장중 봉의 10500-150
    assert r.adj_changed == ["000002"] and store.daily_close_meta("000002")[D(2026, 12, 3)][2] == "ext"
    r2 = await run_regular_close(make_client(server, fake_time), store, CFG, codes=["000001"], now=lambda: MON_0840)
    assert r2.skipped_done == 1                                       # 이어받기


async def test_base_close_only_today_rows(server, fake_time, store):
    server.add("ka10095", watch([("000001", 10350, "20261207"), ("000002", 99999, "20261207")]))
    r = await run_base_close(make_client(server, fake_time), store, CFG, now=lambda: MON_0840)
    assert r.applied == 1 and r.prev_day == D(2026, 12, 4)
    assert store.daily_close_meta("000001")[D(2026, 12, 4)][:3] == (10350, 10300, "base")
    assert [i.code for i in r.issues] == ["000002"]                   # 범위(9300~11300) 밖 → 그대로
    assert store.daily_close_meta("000002")[D(2026, 12, 4)][2] == "ext"


async def test_base_close_not_today_changes_nothing(server, fake_time, store):
    server.add("ka10095", watch([("000001", 10350, "20261204"), ("000002", 10350, "20261204")]))
    r = await run_base_close(make_client(server, fake_time), store, CFG, now=lambda: MON_0840)
    assert r.nothing_today and r.applied == 0 and r.not_today_dates == {"2026-12-04": 2}
    assert store.daily_close_meta("000001")[D(2026, 12, 4)][2] == "ext"


async def test_base_close_needs_last_bar_previous_day(server, fake_time, store):
    server.add("ka10095", watch([("000001", 10350, "20261208"), ("000002", 10350, "20261208")]))
    r = await run_base_close(make_client(server, fake_time), store, CFG,
                             now=lambda: datetime(2026, 12, 8, 8, 40, tzinfo=KST))
    assert r.applied == 0 and r.last_bar_mismatch == ["000001", "000002"]   # 12/7 봉이 없음


async def test_daily_adds_new_bars_fixes_previous_and_keeps_base(server, fake_time, store):
    store.set_daily_close("000002", D(2026, 12, 4), 10350, "base")
    rows = [("20261207", 10600, +200), ("20261204", 10300, -200), ("20261203", 10400, +300)]
    server.add("ka10081", ka10081(rows))
    server.add("ka10081", ka10081(rows))
    night = datetime(2026, 12, 7, 20, 30, tzinfo=KST)
    r = await run_daily(make_client(server, fake_time), store, CFG, now=lambda: night)
    assert r.target_day == D(2026, 12, 7) and not r.today_excluded and r.new_bars == 2
    m1, m2 = store.daily_close_meta("000001"), store.daily_close_meta("000002")
    assert m1[D(2026, 12, 4)][:3] == (10400, 10300, "next_day")      # 10600-200
    assert m1[D(2026, 12, 7)][:3] == (10600, 10600, "ext")
    assert m2[D(2026, 12, 4)][:3] == (10350, 10300, "base")          # 아침에 고친 base 유지
    assert len(store.daily("000001")) == 4                            # 옛 봉 그대로 + 새 봉
    assert store.chart_stats("000001").calc_dt == D(2026, 12, 7)     # 지표 계산
    r2 = await run_daily(make_client(server, fake_time), store, CFG, now=lambda: night)
    assert r2.skipped_done == 2 and r2.calls == 0                     # 이어받기


async def test_daily_before_2010_excludes_today(server, fake_time, store):
    server.add("ka10081", ka10081([("20261207", 10600, +200), ("20261204", 10300, -200)]))
    r = await run_daily(make_client(server, fake_time), store, CFG, codes=["000001"],
                        now=lambda: datetime(2026, 12, 7, 19, 0, tzinfo=KST))
    assert r.today_excluded and r.target_day == D(2026, 12, 4)
    # 이미 12/4까지 있으니 건너뜀 → 오늘 봉 없음
    assert D(2026, 12, 7) not in store.daily_close_meta("000001")


async def test_base_close_compares_close_snapshot(server, fake_time, store):
    # 12/4 장 마감 스냅샷(15:30 값)과 12/7 아침 기준가를 비교: 다른 종목만 보고, DB는 기준가로만 고침
    q = lambda code, name, price: {"rank": 1, "code": code, "name": name, "price": price, "change_rate": 1.0,  # noqa: E731
                                   "value_krw": 1, "open": None, "base_price": None}
    store.save_close_snapshot(D(2026, 12, 4), "minute", [q("000001", "가", 10350), q("000002", "나", 10500)], [], [])
    server.add("ka10095", watch([("000001", 10350, "20261207"), ("000002", 10400, "20261207")]))
    r = await run_base_close(make_client(server, fake_time), store, CFG, now=lambda: MON_0840)
    assert r.snap_src == "minute" and r.snap_checked == 2
    assert r.snap_diffs == [("000002", "나", 10500, 10400)]
    assert store.daily_close_meta("000002")[D(2026, 12, 4)][0] == 10400


async def test_base_close_without_snapshot_skips_compare(server, fake_time, store):
    server.add("ka10095", watch([("000001", 10350, "20261207"), ("000002", 10400, "20261207")]))
    r = await run_base_close(make_client(server, fake_time), store, CFG, now=lambda: MON_0840)
    assert r.snap_src == "" and r.snap_diffs == []


async def test_daily_retries_failed_codes_once(server, fake_time, store):
    # 2026-12-07 밤: 시작 직후 네트워크 오류로 203종목이 빠졌다 → 끝에 한 번 더 받기
    rows = [("20261207", 10600, +200), ("20261204", 10300, -200), ("20261203", 10400, +300)]
    server.add("ka10081", {"return_code": 99, "return_msg": "일시 오류"})      # 000001 첫 바퀴 실패
    server.add("ka10081", ka10081(rows))                                       # 000002
    server.add("ka10081", ka10081(rows))                                       # 000001 다시 받기
    slept = []

    async def sleep(sec):
        slept.append(sec)

    night = datetime(2026, 12, 7, 20, 30, tzinfo=KST)
    r = await run_daily(make_client(server, fake_time), store, CFG, now=lambda: night, sleep=sleep)
    assert r.retried == 1 and r.retried_ok == 1 and r.failed == [] and slept == [10.0]
    assert max(store.daily_close_meta("000001")) == D(2026, 12, 7) and r.new_bars == 2


async def test_daily_reports_codes_still_failing(server, fake_time, store):
    server.add("ka10081", {"return_code": 99, "return_msg": "일시 오류"})                        # 000001
    server.add("ka10081", ka10081([("20261207", 10600, +200), ("20261204", 10300, -200)]))   # 000002
    server.add("ka10081", {"return_code": 99, "return_msg": "일시 오류"})                        # 000001 다시

    async def sleep(sec):
        pass

    night = datetime(2026, 12, 7, 20, 30, tzinfo=KST)
    r = await run_daily(make_client(server, fake_time), store, CFG, codes=["000001", "000002"], now=lambda: night,
                        sleep=sleep)
    assert r.retried == 1 and r.retried_ok == 0
    assert [c for c, _ in r.failed] == ["000001"] and "일시 오류" in r.failed[0][1]


def test_fix_series_with_unadjusted_closes():
    # 케이아이이(009140) 실측 9/28~9/29: 수정주가는 원래의 1/2, pred_pre는 수정 전 값(두 응답이 같음)
    adj = [RawBar(bar(D(2026, 9, 28), 10875, low=10600, high=11100), -400),
           RawBar(bar(D(2026, 9, 29), 9910, low=9250, high=10875), -1980)]
    unadj = {D(2026, 9, 28): 21750, D(2026, 9, 29): 19820}
    old, issues = fix_series(adj, code="009140")
    assert old[0].close_src == "ext" and issues[0].estimate == 11890      # 예전 식: 범위 밖
    new, issues = fix_series(adj, code="009140", unadj=unadj)
    assert (new[0].bar.close, new[0].close_src) == (10900, "next_day") and issues == []   # (19820+1980)×½
    # 유니슨(018000): 병합으로 수정주가가 원래의 5배
    adj = [RawBar(bar(D(2026, 9, 29), 5700, low=5630, high=6160), -92),
           RawBar(bar(D(2026, 9, 30), 5620, low=5430, high=5715), -13)]
    new, _ = fix_series(adj, unadj={D(2026, 9, 29): 1140, D(2026, 9, 30): 1124})
    assert new[0].bar.close == 5685                                         # (1124+13)×5
    # 수정 전과 같거나 unadj가 없으면 예전 식 그대로
    same, _ = fix_series(adj, unadj={D(2026, 9, 30): 5620})
    assert same[0].bar.close == 5620 + 13


def serve_adj(server):
    # 000001: 12/7 앞에 2:1 분할 같은 수정 이벤트 → 수정 전 종가는 DB(수정 종가)의 2배, pred_pre는 수정 전 값
    server.add("ka10081", ka10081([("20261207", 21000, +600), ("20261204", 20600, -800), ("20261203", 20800, +1600),
                                   ("20261202", 20000, 0)]))                                # 000001 수정 전
    server.add("ka10081", ka10081([("20261207", 10500, +600), ("20261204", 10300, -800), ("20261203", 10400, +1600),
                                   ("20261202", 10000, 0)]))                                # 000001 수정주가
    server.add("ka10081", ka10081([("20261204", 10300, -100), ("20261203", 10400, 0)]))      # 000002 수정 전 = DB


async def test_adj_close_dry_run_then_apply(server, fake_time, store):
    from goldkey.jobs.regular_close import run_adj_close
    store.set_daily_close("000001", D(2026, 12, 3), 11200, "next_day")        # 예전 식 값(틀림)
    store.set_daily_close("000001", D(2026, 12, 4), 10300, "base")            # 아침 기준가: 손대지 않음
    serve_adj(server)
    r = await run_adj_close(make_client(server, fake_time), store, CFG, now=lambda: MON_0840)
    assert r.events == ["000001"] and r.scanned == 2 and len(server.calls("ka10081")) == 3
    got = {(c.date, c.old_close, c.old_src, c.new_close, c.new_src) for c in r.changes}
    assert got == {(D(2026, 12, 2), 10000, "ext", 9600, "next_day"),         # (20800-1600)×½
                   (D(2026, 12, 3), 11200, "next_day", 10700, "next_day")}   # (20600+800)×½
    assert store.daily_close_meta("000001")[D(2026, 12, 3)][0] == 11200       # 조사만: DB 그대로
    serve_adj(server)
    r2 = await run_adj_close(make_client(server, fake_time), store, CFG, apply=True, now=lambda: MON_0840)
    m = store.daily_close_meta("000001")
    assert r2.applied == 2 and m[D(2026, 12, 3)][:3] == (10700, 10400, "next_day")
    assert m[D(2026, 12, 4)][:3] == (10300, 10300, "base")


async def test_daily_backfills_new_listing(server, fake_time, store):
    """일봉이 없는 새 종목은 job daily 끝에 일봉·월봉·지표까지 받는다."""
    from tests.test_backfill import daily_page, monthly_page
    store.upsert_stocks([StockRow("000003", "새상장", "KOSDAQ", "10", "common")])
    rows = [("20261207", 10600, +200), ("20261204", 10300, -200), ("20261203", 10400, +300)]
    server.add("ka10081", ka10081(rows))
    server.add("ka10081", ka10081(rows))
    server.add("ka10081", daily_page(start=D(2026, 11, 2), n=25))     # 새 종목 수정주가
    server.add("ka10081", daily_page(start=D(2026, 11, 2), n=25))     # 수정 전 1쪽
    server.add("ka10083", monthly_page())
    night = datetime(2026, 12, 7, 20, 30, tzinfo=KST)
    r = await run_daily(make_client(server, fake_time), store, CFG, now=lambda: night)
    assert r.need_backfill == ["000003"] and r.new_listed_done == ["000003"] and not r.new_listed_failed
    assert len(store.daily("000003")) == 25 and store.chart_stats("000003") is not None
    assert len(server.calls("ka10081")) == 4 and len(server.calls("ka10083")) == 1


async def test_daily_new_listing_limit(server, fake_time, store):
    from dataclasses import replace
    store.upsert_stocks([StockRow("000003", "새상장", "KOSDAQ", "10", "common")])
    rows = [("20261207", 10600, +200), ("20261204", 10300, -200)]
    server.add("ka10081", ka10081(rows))
    server.add("ka10081", ka10081(rows))
    cfg = replace(CFG, backfill=replace(CFG.backfill, new_listing_max=0))
    r = await run_daily(make_client(server, fake_time), store, cfg, now=lambda: datetime(2026, 12, 7, 20, 30, tzinfo=KST))
    assert r.need_backfill == ["000003"] and r.new_listed_done == []


async def test_daily_redoes_backfill_when_adjusted_prices_change(server, fake_time, store):
    """액트로(290740) 12/10 1:1 무상증자 권리락처럼 옛 봉 수정주가가 절반이 되면 그 종목을 다시 백필한다."""
    from tests.test_backfill import daily_page, monthly_page
    ok = [("20261207", 10600, +200), ("20261204", 10300, -200), ("20261203", 10400, +300)]
    halved = [("20261207", 5300, +100), ("20261204", 5150, -100), ("20261203", 5200, +150)]
    server.add("ka10081", ka10081(ok))                                 # 000001 그대로
    server.add("ka10081", ka10081(halved))                             # 000002 권리락: 옛 종가가 DB와 다름
    server.add("ka10081", daily_page(start=D(2026, 11, 2), n=25, base=5000))   # 다시 백필: 수정주가
    server.add("ka10081", daily_page(start=D(2026, 11, 2), n=25, base=5000))   # 수정 전 1쪽
    server.add("ka10083", monthly_page())
    night = datetime(2026, 12, 7, 20, 30, tzinfo=KST)
    r = await run_daily(make_client(server, fake_time), store, CFG, now=lambda: night)
    assert r.adj_changed == ["000002"] and r.adj_redone == ["000002"] and not r.adj_redo_failed
    assert len(store.daily("000002")) == 25 and store.daily("000002")[-1].close < 6000   # 수정주가로 바뀜
    assert store.chart_stats("000002").prev_close == 5000                # 지표도 새 봉으로 다시 계산
    assert len(server.calls("ka10081")) == 4 and len(server.calls("ka10083")) == 1


async def test_daily_adj_redo_limit_and_off(server, fake_time, store):
    from dataclasses import replace
    halved = [("20261207", 5300, +100), ("20261204", 5150, -100)]
    for _ in range(2):
        server.add("ka10081", ka10081(halved))
    cfg = replace(CFG, backfill=replace(CFG.backfill, adj_redo_max=0))
    r = await run_daily(make_client(server, fake_time), store, cfg, now=lambda: datetime(2026, 12, 7, 20, 30, tzinfo=KST))
    assert r.adj_changed == ["000001", "000002"] and r.adj_redone == [] and len(server.calls("ka10081")) == 2
