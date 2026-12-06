from datetime import date, datetime

import pytest

from goldkey.clock import KST
from goldkey.config import Config, KiwoomConfig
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


def svc(server, fake_time, store, now, rts=None):
    snaps, alerts = [], []
    rts = rts if rts is not None else []

    def factory(**kw):
        rts.append(FakeRT(**kw))
        return rts[-1]

    s = MarketService(make_client(server, fake_time), store, Config(kiwoom=KiwoomConfig()),
                      emit=snaps.append, alert=lambda *a: alerts.append(a), now=lambda: now,
                      realtime_factory=factory, monotonic=fake_time.monotonic)
    s.load_static()
    return s, snaps, alerts


async def test_closed_mode_fills_from_rest_without_realtime(server, fake_time, store):
    serve_closed(server)
    s, snaps, _ = svc(server, fake_time, store, SUN)
    await s.step()
    snap = snaps[-1]
    assert snap.session.phase == "closed" and snap.session.data_day == date(2026, 12, 4)
    assert [i.value for i in snap.indices] == [5241.55, 5241.55]
    assert snap.flows[0].foreign_krw == -981_200_000_000
    card = snap.board.cards[0]
    assert card.name == "반도체" and card.is_leading and card.leader.quote.code == "000002"
    assert "069500" not in [m.quote.code for m in snap.board.top]
    assert s.rt is None and server.calls("ka10032")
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
    s, snaps, _ = svc(server, fake_time, store, SUN)
    await s.step()
    store.add_my_theme("000004", "로봇", "assign")
    s.rebuild_now()
    names = {c.name for c in snaps[-1].board.cards}
    assert names == {"반도체", "로봇"}
    await s.client.aclose()


async def test_unclassified_recorded_and_filtered(server, fake_time, store):
    serve_closed(server)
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
