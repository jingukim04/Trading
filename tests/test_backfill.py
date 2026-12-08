from dataclasses import replace
from datetime import date, datetime, time

import pytest

from goldkey.clock import KST
from goldkey.config import Config, KiwoomConfig
from goldkey.db.store import Store
from goldkey.jobs.backfill import BackfillAborted, complete_bars, run_backfill, years_before
from tests.bars_util import bars_from_closes, weekdays
from tests.conftest import make_client

SAT = datetime(2026, 12, 5, 10, 0, tzinfo=KST)  # 토요일


def list_page(items):
    return {"return_code": 0, "list": [
        {"code": c, "name": n, "marketCode": mc, "marketName": "", "companyClassName": cls, "state": st,
         "auditInfo": "정상", "regDay": "20100104", "listCount": "0000000001000000", "lastPrice": "00010000",
         "upName": "", "upSizeName": "", "orderWarning": "0", "nxtEnable": "N"}
        for c, n, mc, cls, st in items]}


KOSPI = list_page([("005930", "삼성전자", "0", "", "증거금20%"), ("005935", "삼성전자우", "0", "", ""),
                   ("069500", "KODEX 200", "8", "", ""), ("000660", "SK하이닉스", "0", "", "")])
KOSDAQ = list_page([("247540", "에코프로비엠", "10", "우량기업", "관리종목"),
                    ("468760", "유진스팩10호", "10", "", "")])


def daily_page(n=30, start=date(2026, 10, 1), base=1000):
    rows = []
    for i, d in enumerate(reversed(weekdays(start, n))):  # 최근 → 과거
        p = base + i
        rows.append({"dt": d.strftime("%Y%m%d"), "open_pric": str(p), "high_pric": str(p + 10),
                     "low_pric": str(p - 10), "cur_prc": str(p), "trde_qty": "1000", "trde_prica": "5",
                     "pred_pre": "0", "pred_pre_sig": "3", "trde_tern_rt": "0.1"})
    return {"return_code": 0, "stk_cd": "x", "stk_dt_pole_chart_qry": rows}


def monthly_page():
    return {"return_code": 0, "stk_mth_pole_chart_qry": [
        {"dt": "20150601", "open_pric": "5000", "high_pric": "9000", "low_pric": "4000", "cur_prc": "5000",
         "trde_qty": "1", "trde_prica": "123456789", "pred_pre": "0", "pred_pre_sig": "3", "trde_tern_rt": "0"}]}


def cfg() -> Config:
    return Config(kiwoom=KiwoomConfig())


@pytest.fixture
def store():
    s = Store(":memory:")
    yield s
    s.close()


async def test_backfill_filters_universe_saves_and_resumes(server, fake_time, store, capsys):
    client = make_client(server, fake_time)
    server.add("ka10099", KOSPI)
    server.add("ka10099", KOSDAQ)
    for _ in range(3):  # 대상: 000660, 005930, 247540 (코드 순)
        server.add("ka10081", daily_page())
        server.add("ka10081", daily_page())        # 수정 전 종가 1쪽
        server.add("ka10083", monthly_page())

    res = await run_backfill(client, store, cfg(), now=lambda: SAT, progress=lambda *a: None)

    assert res.done == 3 and not res.failed
    kinds = {r["code"]: r["kind"] for r in store.conn.execute("SELECT code, kind FROM stocks")}
    assert kinds == {"005930": "common", "005935": "preferred", "069500": "etf", "000660": "common",
                     "247540": "common", "468760": "spac"}
    assert store.stock("247540").is_managed
    req_codes = [r["body"]["stk_cd"] for r in server.calls("ka10081")]
    assert req_codes == ["000660", "000660", "005930", "005930", "247540", "247540"]
    assert server.calls("ka10081")[0]["body"]["base_dt"] == "20261205"
    assert [r["body"]["upd_stkpc_tp"] for r in server.calls("ka10081")[:2]] == ["1", "0"]   # 수정주가 + 수정 전

    daily = store.daily("005930")
    assert len(daily) == 30 and daily[-1].value_krw == 5_000_000       # 백만원 → 원
    assert store.monthly("005930")[0].value_krw == 123456789             # 월봉은 원 그대로
    st = store.chart_stats("005930")
    assert st.calc_dt == daily[-1].date and st.m2 == max(b.high for b in daily)
    assert st.ath == 9000 and st.ath_dt == date(2015, 6, 1)
    assert st.gc_sum_long is not None and st.vol_avg20 == 1000
    assert st.hist_days == 30 and st.brk_dt is None        # 30개 < 490 → 돌파 계산 안 함
    assert store.ladder("005930")[-1].source == "M"

    # 다시 실행하면 모두 건너뜀(키움 일봉 호출 없음)
    server.add("ka10099", KOSPI)
    server.add("ka10099", KOSDAQ)
    res2 = await run_backfill(client, store, cfg(), now=lambda: SAT, progress=lambda *a: None)
    assert res2.done == 0 and res2.skipped_done == 3 and len(server.calls("ka10081")) == 6
    await client.aclose()


async def test_failed_stock_is_retried_next_run(server, fake_time, store):
    client = make_client(server, fake_time)
    server.add("ka10099", KOSPI)
    server.add("ka10099", KOSDAQ)
    server.add("ka10081", {"return_code": 2, "return_msg": "입력값 오류"})   # 000660 실패
    for _ in range(2):
        server.add("ka10081", daily_page())
        server.add("ka10081", daily_page())        # 수정 전 종가 1쪽
        server.add("ka10083", monthly_page())
    res = await run_backfill(client, store, cfg(), now=lambda: SAT, progress=lambda *a: None)
    assert res.done == 2 and [c for c, _ in res.failed] == ["000660"]
    assert store.daily("000660") == []

    server.add("ka10081", daily_page())
    server.add("ka10081", daily_page())            # 수정 전 종가 1쪽
    server.add("ka10083", monthly_page())
    res2 = await run_backfill(client, store, cfg(), refresh_list=False, now=lambda: SAT,
                              progress=lambda *a: None)
    assert res2.done == 1 and server.calls("ka10081")[-1]["body"]["stk_cd"] == "000660"
    await client.aclose()


async def test_aborts_after_consecutive_errors(server, fake_time, store):
    client = make_client(server, fake_time)
    server.add("ka10099", KOSPI)
    server.add("ka10099", KOSDAQ)
    for _ in range(3):
        server.add("ka10081", {"return_code": 2, "return_msg": "오류"})
    c = replace(cfg(), backfill=replace(cfg().backfill, max_consecutive_errors=3))
    with pytest.raises(BackfillAborted):
        await run_backfill(client, store, c, now=lambda: SAT, progress=lambda *a: None)
    await client.aclose()


async def test_codes_and_limit(server, fake_time, store, capsys):
    client = make_client(server, fake_time)
    server.add("ka10099", KOSPI)
    server.add("ka10099", KOSDAQ)
    server.add("ka10081", daily_page())
    server.add("ka10081", daily_page())            # 수정 전 종가 1쪽
    server.add("ka10083", monthly_page())
    res = await run_backfill(client, store, cfg(), codes=["005935", "005930", "247540"], limit=1,
                             now=lambda: SAT, progress=lambda *a: None)
    assert res.not_in_universe == ["005935"] and res.done == 1
    assert server.calls("ka10081")[0]["body"]["stk_cd"] == "005930"
    assert "005935" in capsys.readouterr().out
    await client.aclose()


def test_complete_bars_drops_today_before_cutoff():
    bars = bars_from_closes([100, 101], start=date(2026, 12, 3))   # 12/3(목), 12/4(금)
    cutoff = time(20, 10)
    for hh, mm in ((12, 0), (19, 59), (20, 9)):   # 애프터마켓이 끝나기 전·직후 → 오늘 봉 뺌
        now = datetime(2026, 12, 4, hh, mm, tzinfo=KST)
        assert [b.date.day for b in complete_bars(bars, now, cutoff)] == [3]
    fri_late = datetime(2026, 12, 4, 20, 10, tzinfo=KST)
    assert [b.date.day for b in complete_bars(bars, fri_late, cutoff)] == [3, 4]
    sat = datetime(2026, 12, 5, 9, 0, tzinfo=KST)                     # 주말은 시각과 상관없이 그대로
    assert [b.date.day for b in complete_bars(bars, sat, cutoff)] == [3, 4]


def test_default_cutoff_is_after_aftermarket():
    from goldkey.config import BackfillConfig, load_config
    assert BackfillConfig().bar_complete_after == time(20, 10)
    assert load_config().backfill.bar_complete_after == time(20, 10)


def test_chart1_config_defaults():
    from goldkey.config import ThreeBeatConfig, load_config
    tb = load_config().three_beat
    assert (tb.min_history_days, tb.recent_break_days) == (490, 10)
    assert (ThreeBeatConfig().min_history_days, ThreeBeatConfig().recent_break_days) == (490, 10)


def test_years_before_leap_day():
    assert years_before(date(2028, 2, 29), 3) == date(2025, 2, 28)
    assert years_before(date(2026, 12, 6), 3) == date(2023, 12, 6)
