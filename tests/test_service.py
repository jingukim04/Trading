from datetime import date, datetime

import pytest

from goldkey.clock import KST
from goldkey.config import Config, KiwoomConfig, LeaderConfig
from goldkey.app.service import MarketService
from goldkey.db.store import StockRow, Store
from goldkey.kiwoom.realtime import IndexTick, Tick
from tests.conftest import load_fixture, make_client

SUN = datetime(2026, 12, 6, 14, 0, tzinfo=KST)
MON_10 = datetime(2026, 12, 7, 9, 40, tzinfo=KST)


def rank_page(rows):
    return {"return_code": 0, "trde_prica_upper": [
        {"stk_cd": c, "now_rank": str(i + 1), "pred_rank": "0", "stk_nm": n, "cur_prc": f"+{p}",
         "pred_pre_sig": "2", "pred_pre": f"+{d}", "flu_rt": f"+{r}", "sel_bid": "0", "buy_bid": "0",
         "now_trde_qty": "1", "pred_trde_qty": "1", "trde_prica": str(v)} for i, (c, n, p, d, r, v) in enumerate(rows)]}


ROWS = [("000001", "가", 10600, 600, 6.0, 900000), ("069500", "KODEX 200", 50000, 500, 1.0, 800000),
        ("000002", "나", 10700, 700, 7.0, 700000), ("000003", "다", 10500, 500, 5.0, 600000),
        ("000004", "라", 10450, 450, 4.5, 500000)]


def watch_page(codes):
    return {"return_code": 0, "atn_stk_infr": [
        {"stk_cd": c, "stk_nm": c, "cur_prc": "+10600", "base_pric": "10000", "pred_pre": "+600",
         "pre_sig": "2", "flu_rt": "+6.0", "open_pric": "+10300", "high_pric": "+10800", "low_pric": "+10200",
         "close_pric": "+10600", "trde_qty": "1", "trde_prica": "1", "cntr_str": "100", "upl_pric": "1",
         "lst_pric": "1", "dt": "20261204", "cntr_tm": "153000"} for c in codes]}


@pytest.fixture
def store():
    s = Store(":memory:")
    s.upsert_stocks([StockRow(c, n, "KOSPI", "0", "common") for c, n, *_ in ROWS if c != "069500"]
                    + [StockRow("069500", "KODEX 200", "OTHER", "8", "etf")])
    s.replace_themes([("T1", "반도체", 4)], {"T1": [("000001", "가"), ("000002", "나"), ("000003", "다"),
                                                    ("000004", "라")]}, date(2026, 12, 6))
    yield s
    s.close()


def seed_snapshot(store, day=date(2026, 12, 4), src="live"):
    """마지막 거래일 장 마감 스냅샷(15:30 값). 장 마감 모드 화면은 ka10032 대신 이것을 쓴다."""
    quotes = [{"rank": i + 1, "code": c, "name": n, "price": p, "change_rate": r, "value_krw": v * 1_000_000,
               "open": 10300, "base_price": p - d}
              for i, (c, n, p, d, r, v) in enumerate(x for x in ROWS if x[0] != "069500")]
    store.save_close_snapshot(day, src, quotes, [{"code": "001", "name": "코스피", "value": 5100.0, "change_rate": 1.5},
                                                 {"code": "101", "name": "코스닥", "value": 950.0, "change_rate": -0.5}],
                              [{"market": "KOSPI", "foreign_krw": 3 * 10**11, "inst_krw": -10**11, "indiv_krw": -2 * 10**11}])


def serve_closed(server):
    server.add("ka20001", load_fixture("ka20001"))
    server.add("ka20001", load_fixture("ka20001"))
    server.add("ka10051", load_fixture("ka10051"))
    server.add("ka10051", {"inds_netprps": [], "return_code": 0})
    server.add("ka10032", rank_page(ROWS))
    server.add("ka10095", watch_page(["000001", "000002", "000003", "000004"]))


class FakeRT:
    def __init__(self, **kw):
        self.kw, self.subs, self.ran, self.stopped = kw, None, False, False

    async def set_subscriptions(self, stocks, indices=None):
        self.subs = (stocks, indices)

    async def run(self):
        self.ran = True

    async def stop(self):
        self.stopped = True


def svc(server, fake_time, store, now, rts=None, leader=None, kiwoom=None):
    """기본은 옛 규칙(top30): 아래 기존 테스트는 옛 규칙 회귀 확인. theme_wide는 맨 아래 테스트."""
    clock = now if callable(now) else (lambda: now)
    snaps, alerts = [], []
    rts = rts if rts is not None else []

    def factory(**kw):
        rts.append(FakeRT(**kw))
        return rts[-1]

    cfg = Config(kiwoom=kiwoom or KiwoomConfig(), leader=leader or LeaderConfig(rule="top30"))
    s = MarketService(make_client(server, fake_time), store, cfg,
                      emit=snaps.append, alert=lambda *a: alerts.append(a), now=clock,
                      realtime_factory=factory, monotonic=fake_time.monotonic)
    s.load_static()
    return s, snaps, alerts


async def test_closed_mode_fills_from_rest_without_realtime(server, fake_time, store):
    serve_closed(server)
    seed_snapshot(store)
    s, snaps, _ = svc(server, fake_time, store, SUN)
    await s.step()
    snap = snaps[-1]
    assert snap.session.phase == "closed" and snap.session.data_day == date(2026, 12, 4)
    assert [i.value for i in snap.indices] == [5241.55, 5241.55]
    assert snap.flows[0].foreign_krw == -981_200_000_000
    card = snap.board.cards[0]
    assert card.name == "반도체" and card.is_leading and card.leader.quote.code == "000002"
    assert "069500" not in [m.quote.code for m in snap.board.top]
    assert s.rt is None and not server.calls("ka10032")          # 장 마감 모드는 ka10032 등락률을 쓰지 않음
    assert snap.data_src == "close" and snap.data_src_day == date(2026, 12, 4) and snap.close_src == "live"
    assert not snap.preopen and snap.market_day is None
    g = snap.gaps["000001"]
    assert round(g.rate, 1) == 3.0 and not g.watching             # 장 마감: 배지 대신 정보만
    await s.client.aclose()


async def test_live_mode_starts_realtime_and_ticks_update_immediately(server, fake_time, store):
    serve_closed(server)
    s, snaps, alerts = svc(server, fake_time, store, MON_10)
    await s.step()
    rt = s.rt
    assert rt.subs[1] == ["001", "101"] and "000001" in rt.subs[0]
    assert s.board.cards[0].leader.quote.code == "000002"
    s.on_ticks([Tick("000003", "094000", 11500, 1500, 15.0, 1, 950000 * 1_000_000, 10300),
                IndexTick("001", "094000", 5300.0, 58.0, 1.1)])
    s._rebuild()
    assert s.board.cards[0].leader.quote.code == "000003"
    assert s.indices["001"].value == 5300.0
    assert any("대장 바뀜" in a[1] for a in alerts)
    snap = s.snapshot()
    assert snap.gaps["000001"].watching                             # 9:40, 갭 3% → 배지
    await s.client.aclose()


async def test_supply_alert_once_at_0950(server, fake_time, store):
    serve_closed(server)
    s, _, alerts = svc(server, fake_time, store, datetime(2026, 12, 7, 9, 50, tzinfo=KST))
    await s.step()
    await s.step()
    assert [a[0] for a in alerts].count("수급 확인") == 1
    await s.client.aclose()


async def test_my_dict_rebuild(server, fake_time, store):
    serve_closed(server)
    seed_snapshot(store)
    s, snaps, _ = svc(server, fake_time, store, SUN)
    await s.step()
    store.add_my_theme("000004", "로봇", "assign")
    s.rebuild_now()
    names = {c.name for c in snaps[-1].board.cards}
    assert names == {"반도체", "로봇"}
    await s.client.aclose()


async def test_unclassified_recorded_and_filtered(server, fake_time, store):
    serve_closed(server)
    seed_snapshot(store)
    s, snaps, _ = svc(server, fake_time, store, SUN)
    await s.step()
    snap = snaps[-1]
    codes = [r["code"] for r in snap.unclassified]
    assert codes == ["000001", "000002", "000003", "000004"]           # 상위(보통주) 모두 내 테마 없음
    assert snap.unclassified[0]["hint"] == "키움: 반도체"
    store.set_theme_link("반도체", "link", "반도체주")                 # 키움 테마를 내 테마에 연결
    s.rebuild_now()
    assert snaps[-1].unclassified == () and snaps[-1].board.cards[0].name == "반도체주"
    assert snaps[-1].my_themes == ("반도체주",)
    await s.client.aclose()


ZERO_ROWS = [(c, n, 0, 0, 0.0, 0) for c, n, *_ in ROWS]


def seed_bars(store):
    from goldkey.logic.bars import Bar
    for code, prev, close, val in [("000001", 10000, 10600, 9 * 10**11), ("000002", 10000, 10700, 7 * 10**11),
                                   ("000003", 10000, 10500, 6 * 10**11)]:
        store.replace_daily(code, [Bar(date(2026, 12, 3), prev, prev, prev, prev, 1, 1),
                                   Bar(date(2026, 12, 4), close, close, close, close, 1, val)])


async def test_empty_rank_before_open_uses_db_and_records_nothing(server, fake_time, store):
    from goldkey.app.service import rank_usable
    seed_bars(store)
    store.add_classify_needed(date(2026, 12, 4), [("000009", "빈값", 1, 0.0, 0, "")])   # 예전에 잘못 쌓인 줄
    server.add("ka20001", load_fixture("ka20001"))
    server.add("ka20001", load_fixture("ka20001"))
    server.add("ka10051", load_fixture("ka10051"))
    server.add("ka10051", {"inds_netprps": [], "return_code": 0})
    server.add("ka10032", rank_page(ZERO_ROWS))
    pre = datetime(2026, 12, 7, 7, 35, tzinfo=KST)
    s, snaps, alerts = svc(server, fake_time, store, pre)
    assert store.classify_needed(date(2026, 12, 4)) == []                # 시작할 때 지움
    await s.step()
    snap = snaps[-1]
    assert snap.data_src == "db" and snap.data_src_day == date(2026, 12, 4)
    assert [m.quote.code for m in snap.board.top] == ["000001", "000002", "000003"]
    assert snap.board.top[0].quote.change_rate == 6.0
    assert [r["code"] for r in store.classify_needed(date(2026, 12, 4))] == ["000001", "000002", "000003"]
    assert store.classify_needed(date(2026, 12, 4))[0]["max_chg"] == 6.0
    assert store.classify_needed(date(2026, 12, 7)) == [] and alerts == []      # 오늘 날짜로는 안 넣음
    assert not rank_usable([], 30)
    await s.client.aclose()


async def test_empty_rank_live_skips_round(server, fake_time, store):
    serve_live = [rank_page(ROWS), rank_page(ZERO_ROWS)]
    server.add("ka10032", serve_live[0])
    server.add("ka10095", watch_page(["000001", "000002", "000003", "000004"]))
    server.add("ka10032", serve_live[1])
    s, snaps, alerts = svc(server, fake_time, store, MON_10)
    await s.poll_rank()
    before = s.board
    n_rows = len(store.classify_needed(date(2026, 12, 7)))
    n_alerts = len(alerts)
    await s.poll_rank()                                                   # 0 응답: 이 회차 건너뜀
    assert s.board is before and s.data_src == "rank"
    assert len(store.classify_needed(date(2026, 12, 7))) == n_rows and len(alerts) == n_alerts
    await s.client.aclose()


async def test_preopen_never_calls_rank_and_rebuilds_classify(server, fake_time, store):
    seed_bars(store)
    # 08:3x 장전 시간외로 잘못 쌓인 줄(거래대금은 있고 등락률 0)
    store.add_classify_needed(date(2026, 12, 4), [("000004", "라", 1, 0.0, 5 * 10**9, "")])
    store.conn.execute("UPDATE classify_needed SET first_seen = '2026-12-07T08:31:00+09:00'")
    store.conn.commit()
    server.add("ka20001", load_fixture("ka20001"))
    server.add("ka20001", load_fixture("ka20001"))
    server.add("ka10051", load_fixture("ka10051"))
    server.add("ka10051", {"inds_netprps": [], "return_code": 0})
    pre = datetime(2026, 12, 7, 8, 35, tzinfo=KST)
    s, snaps, alerts = svc(server, fake_time, store, pre)
    await s.step()
    assert [r for r in server.requests if r["api_id"] == "ka10032"] == []     # 장 전에는 순위를 부르지 않음
    snap = snaps[-1]
    assert snap.session.phase == "pre" and snap.data_src == "db"
    assert [r["code"] for r in store.classify_needed(date(2026, 12, 4))] == ["000001", "000002", "000003"]
    assert alerts == []
    await s.client.aclose()


def serve_market(server):
    server.add("ka20001", load_fixture("ka20001"))
    server.add("ka20001", load_fixture("ka20001"))
    server.add("ka10051", load_fixture("ka10051"))
    server.add("ka10051", {"inds_netprps": [], "return_code": 0})


async def test_open_warmup_before_0901_keeps_last_day(server, fake_time, store):
    # 09:00:02 순위는 장 전 값(2026-12-07 실측) → 09:01 전에는 ka10032를 부르지 않고 실시간도 시작하지 않음
    seed_bars(store)
    serve_market(server)
    s, snaps, alerts = svc(server, fake_time, store, datetime(2026, 12, 7, 9, 0, 30, tzinfo=KST))
    await s.step()
    await s.step()                                                     # 같은 30초 안에서는 다시 안 돎
    assert not server.calls("ka10032") and s.rt is None
    snap = snaps[-1]
    assert snap.session.live and snap.data_src == "db" and snap.data_src_day == date(2026, 12, 4)
    assert store.classify_needed(date(2026, 12, 7)) == [] and alerts == []
    await s.client.aclose()


SMALL_ROWS = [(c, n, p, d, r, 30) for c, n, p, d, r, _ in ROWS]          # 상위 거래대금 합 1.2억


async def test_small_sum_skipped_then_realtime_starts(server, fake_time, store):
    seed_bars(store)
    serve_market(server)
    server.add("ka10032", rank_page(SMALL_ROWS))
    server.add("ka10032", rank_page(ROWS))
    server.add("ka10095", watch_page(["000001", "000002", "000003", "000004"]))
    s, snaps, alerts = svc(server, fake_time, store, datetime(2026, 12, 7, 9, 1, 10, tzinfo=KST))
    await s.step()
    assert len(server.calls("ka10032")) == 1 and s.rt is None          # 합이 100억 미만: 쓰지 않음
    assert s.data_src == "db" and store.classify_needed(date(2026, 12, 7)) == []
    fake_time.advance(30)
    server.add("ka20001", load_fixture("ka20001"))
    server.add("ka20001", load_fixture("ka20001"))
    await s.step()
    assert s.data_src == "rank" and s.rt is not None                   # 정상 순위를 쓴 뒤에 실시간 시작
    assert [r["code"] for r in store.classify_needed(date(2026, 12, 7))][:2] == ["000001", "000002"]
    await s.client.aclose()


async def test_live_snapshot_saved_after_grace_and_used(server, fake_time, store):
    now = [MON_10]
    serve_market(server)
    server.add("ka10032", rank_page(ROWS))
    server.add("ka10095", watch_page(["000001", "000002", "000003", "000004"]))
    s, snaps, alerts = svc(server, fake_time, store, lambda: now[0])
    await s.step()
    assert s.rt is not None
    now[0] = datetime(2026, 12, 7, 15, 30, 20, tzinfo=KST)
    await s.step()                                                     # grace 안: 실시간 유지
    assert s.rt is not None and store.close_snapshot(date(2026, 12, 7)) is None
    s.on_ticks([Tick("000003", "153000", 11000, 1000, 10.0, 1, 950000 * 1_000_000, 10300),   # 종가 단일가
                Tick("000002", "153200", 9000, -1000, -10.0, 1, 999999 * 1_000_000, 10300)])  # 애프터마켓: 버림
    s._rebuild()
    now[0] = datetime(2026, 12, 7, 15, 31, 5, tzinfo=KST)
    server.add("ka10051", load_fixture("ka10051"))
    server.add("ka10051", {"inds_netprps": [], "return_code": 0})
    serve_market(server)
    await s.step()                                                     # grace 끝: 저장하고 실시간 끔
    assert s.rt is None
    snap = store.close_snapshot(date(2026, 12, 7))
    assert snap["src"] == "live"
    by = {r["code"]: r for r in snap["quotes"]}
    assert by["000003"]["change_rate"] == 10.0 and by["000002"]["change_rate"] == 7.0
    assert len(server.calls("ka10032")) == 1                           # 장 마감 뒤 ka10032 안 부름
    last = snaps[-1]
    assert last.data_src == "close" and last.close_src == "live" and last.data_src_day == date(2026, 12, 7)
    await s.client.aclose()


def minute_page(rows):
    return {"return_code": 0, "stk_cd": "x", "stk_min_pole_chart_qry": [
        {"cur_prc": f"+{p}", "trde_qty": "10", "cntr_tm": t, "open_pric": f"+{p}", "high_pric": f"+{p}",
         "low_pric": f"+{p}", "pred_pre": f"{d:+d}", "pred_pre_sig": "2"} for t, p, d in rows]}


async def test_minute_snapshot_when_started_after_close(server, fake_time, store):
    serve_market(server)
    server.add("ka10032", rank_page(ROWS))
    server.add("ka10095", watch_page(["000001", "000002", "000003", "000004"]))
    # 000001: 1쪽은 애프터마켓 봉뿐 → 다음 쪽에서 15:30 봉
    server.add("ka10080", minute_page([("20261207160000", 12000, 2000)]), cont_yn="Y", next_key="k")
    server.add("ka10080", minute_page([("20261207153000", 10800, 800), ("20261207151900", 10700, 700)]))
    server.add("ka10080", minute_page([("20261207153000", 11000, 1000)]))
    server.add("ka10080", minute_page([("20261207153000", 10000, 0)]))
    server.add("ka10080", minute_page([]))                              # 15:30 봉 없음 → 뺌
    s, snaps, alerts = svc(server, fake_time, store, datetime(2026, 12, 7, 16, 0, tzinfo=KST))
    await s.step()
    snap = store.close_snapshot(date(2026, 12, 7))
    assert snap["src"] == "minute"
    assert [(r["code"], r["price"], r["change_rate"]) for r in snap["quotes"]] == [
        ("000001", 10800, 8.0), ("000002", 11000, 10.0), ("000003", 10000, 0.0)]
    assert snap["quotes"][0]["value_krw"] == 900000 * 1_000_000        # 거래대금은 ka10032 값
    body = server.calls("ka10080")[0]["body"]
    assert body == {"stk_cd": "000001", "tic_scope": "1", "upd_stkpc_tp": "1", "base_dt": "20261207"}
    assert snap["indices"] and snaps[-1].data_src == "close" and snaps[-1].close_src == "minute"
    assert alerts == [] and len(server.calls("ka10032")) == 1
    await s.step()                                                     # 다시 돌아도 스냅샷을 씀(호출 없음)
    assert len(server.calls("ka10032")) == 1 and len(server.calls("ka10080")) == 5
    await s.client.aclose()


async def test_preopen_indices_from_last_close_snapshot(server, fake_time, store):
    seed_snapshot(store)
    serve_market(server)
    s, snaps, _ = svc(server, fake_time, store, datetime(2026, 12, 7, 8, 35, tzinfo=KST))
    await s.step()
    snap = snaps[-1]
    assert snap.preopen and snap.market_day == date(2026, 12, 4)
    assert [(i.name, i.change_rate) for i in snap.indices] == [("코스피", 1.5), ("코스닥", -0.5)]
    assert snap.flows[0].foreign_krw == 3 * 10**11
    assert snap.data_src == "close" and not server.calls("ka10032")    # 장 전 순위도 지난 거래일 스냅샷
    await s.client.aclose()


async def test_preopen_without_snapshot_marks_preopen(server, fake_time, store):
    seed_bars(store)
    serve_market(server)
    s, snaps, _ = svc(server, fake_time, store, datetime(2026, 12, 7, 8, 35, tzinfo=KST))
    await s.step()
    snap = snaps[-1]
    assert snap.preopen and snap.market_day is None and snap.data_src == "db"
    await s.client.aclose()


async def test_snapshot_carries_finance_fail_reasons(server, fake_time, store):
    store.replace_finance_screen(date(2026, 12, 7), [
        ("000001", False, "fail", {"status": "fail", "fails": ["managed"], "unknown": [], "warnings": []}),
        ("000002", True, "unknown", {"status": "unknown", "fails": [], "unknown": ["no_corp_code"], "warnings": []})])
    s, _, _ = svc(server, fake_time, store, SUN)
    snap = s.snapshot()
    assert snap.fin_fail == {"000001": "관리종목"}


# ------------------------------------------------------------------ theme_wide(6-2단계)
WIDE = LeaderConfig(rule="theme_wide", lead_v_krw=0, leader_min_value_krw=0)


async def test_wide_live_polls_theme_union_in_batches_and_saves_close_quotes(server, fake_time, store):
    serve_market(server)
    server.add("ka10032", rank_page(ROWS))
    server.add("ka10095", watch_page(["000001", "000002"]))            # 테마 구성 합집합 2개씩
    server.add("ka10095", watch_page(["000003", "000004"]))
    server.add("ka10095", watch_page(["000001", "000002", "000003", "000004"]))   # 상위 30 시가·기준가
    s, snaps, _ = svc(server, fake_time, store, MON_10, leader=WIDE, kiwoom=KiwoomConfig(watch_batch=2))
    await s.step()
    calls = server.calls("ka10095")
    assert len(calls) == 3 and calls[0]["body"]["stk_cd"].count("|") == 1
    snap = snaps[-1]
    assert snap.theme_rule == "theme_wide" and snap.theme_src == "live"
    card = snap.board.cards[0]
    assert card.name == "반도체" and card.n == 4 and card.is_leading and card.up_ratio == 1.0
    assert s.theme_quotes["000004"].upper_limit == 1
    assert s.save_live_snapshot()
    assert sorted(r["code"] for r in store.close_theme_quotes(date(2026, 12, 7))) == ["000001", "000002", "000003",
                                                                                     "000004"]
    await s.client.aclose()


async def test_wide_closed_uses_db_then_saved_close_quotes(server, fake_time, store):
    seed_bars(store)
    s, snaps, _ = svc(server, fake_time, store, SUN, leader=WIDE)
    s.load_rank_from_db(day=date(2026, 12, 4))
    assert s.theme_src == "db" and s.theme_src_day == date(2026, 12, 4)
    card = s.board.cards[0]
    assert card.n == 3 and card.value_sum_krw == 22 * 10**11            # 000004는 일봉 없음
    store.save_close_theme_quotes(date(2026, 12, 4), [
        {"code": c, "name": c, "price": 10500, "change_rate": 5.0, "value_krw": 10**11, "open": 10000,
         "base_price": 10000, "upper_limit": 13000} for c in ("000001", "000002", "000003", "000004")])
    seed_snapshot(store)
    s.load_snapshot(store.close_snapshot(date(2026, 12, 4)))
    assert s.theme_src == "close" and s.board.cards[0].n == 4
    await s.client.aclose()


async def test_wide_halted_stock_excluded(server, fake_time, store):
    seed_bars(store)
    store.conn.execute("UPDATE stocks SET state = '거래정지' WHERE code = '000003'")
    s, _, _ = svc(server, fake_time, store, SUN, leader=WIDE)
    s.load_rank_from_db(day=date(2026, 12, 4))
    card = s.board.cards[0]
    assert card.n == 2 and [m.quote.code for m in card.members if m.halted] == ["000003"]
    await s.client.aclose()


async def test_wide_live_all_batches_fail_does_not_mix_last_day(server, fake_time, store):
    seed_bars(store)
    serve_market(server)
    server.add("ka10032", rank_page(ROWS))
    server.add("ka10095", {"return_code": 1, "return_msg": "실패"})
    server.add("ka10095", watch_page(["000001", "000002", "000003", "000004"]))
    s, _, _ = svc(server, fake_time, store, MON_10, leader=WIDE)
    s.load_rank_from_db(day=date(2026, 12, 4))
    assert s.theme_src == "db"
    await s.poll_rank()
    assert s.theme_src == "" and s.theme_quotes == {}
    assert {c.n for c in s.board.cards} == {4}                         # 상위 30(장중 값)만으로
    await s.client.aclose()
