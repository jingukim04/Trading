from datetime import date

import pytest

from goldkey.kiwoom import rest
from tests.conftest import load_fixture, make_client


async def test_trade_value_top(client, server):
    server.add("ka10032", load_fixture("ka10032"))
    rows = await rest.trade_value_top(client)

    req = server.calls("ka10032")[0]
    assert req["path"] == "/api/dostk/rkinfo"
    assert req["body"] == {"mrkt_tp": "000", "mang_stk_incls": "0", "stex_tp": "1"}

    assert len(rows) == 3
    a, b, c = rows
    assert (a.rank, a.code, a.name) == (1, "005930", "삼성전자")
    assert a.price == 152000 and a.change == -100 and a.change_rate == -0.07
    assert a.value_krw == 5_308_092 * 1_000_000
    assert a.volume == 34954641 and a.ask == 152000 and a.bid == 150000
    assert b.code == "000660" and b.price == 512000 and b.change == 12000 and b.change_rate == 2.4
    assert c.change == -23000 and c.change_rate == -29.99 and c.bid is None


async def test_trade_value_top_uses_exchange(server, fake_time):
    c = make_client(server, fake_time, exchange="SOR")
    server.add("ka10032", load_fixture("ka10032"))
    await rest.trade_value_top(c, market="101", include_managed=True)
    assert server.calls("ka10032")[0]["body"] == {"mrkt_tp": "101", "mang_stk_incls": "1", "stex_tp": "3"}
    await c.aclose()


async def test_theme_groups(client, server):
    server.add("ka90001", load_fixture("ka90001"))
    groups = await rest.theme_groups(client)

    req = server.calls("ka90001")[0]
    assert req["path"] == "/api/dostk/thme"
    assert req["body"] == {"qry_tp": "0", "stk_cd": "", "date_tp": "1", "thema_nm": "",
                           "flu_pl_amt_tp": "3", "stex_tp": "1"}
    g = groups[0]
    assert (g.theme_cd, g.name, g.stock_count) == ("319", "건강식품", 5)
    assert g.change_rate == 0.02 and g.period_return == 157.8
    assert (g.rising_count, g.falling_count, g.main_stock) == (1, 0, "삼성전자")
    assert groups[1].change_rate == -0.27


async def test_theme_groups_rejects_bad_days(client):
    with pytest.raises(ValueError):
        await rest.theme_groups(client, days=0)


async def test_theme_members(client, server):
    server.add("ka90002", load_fixture("ka90002"))
    detail = await rest.theme_members(client, "100")

    assert server.calls("ka90002")[0]["body"] == {"thema_grp_cd": "100", "stex_tp": "1"}
    assert detail.change_rate == 3.15 and detail.period_return == -1.2
    m0, m1 = detail.members
    assert (m0.code, m0.price, m0.change, m0.change_rate) == ("005930", 57800, 800, 1.4)
    assert (m0.volume, m0.ask, m0.ask_qty, m0.bid_qty) == (1200300, 57900, 1500, 1000)
    assert m0.period_return == -0.52
    assert (m1.price, m1.change, m1.change_rate) == (36700, -300, -0.81)


async def test_theme_members_with_days(client, server):
    server.add("ka90002", load_fixture("ka90002"))
    await rest.theme_members(client, "100", days=5)
    assert server.calls("ka90002")[0]["body"]["date_tp"] == "5"


async def test_investor_trade_top_amount(client, server):
    server.add("ka10065", load_fixture("ka10065"))
    rows = await rest.investor_trade_top(client, investor="9999")

    assert server.calls("ka10065")[0]["body"] == {"trde_tp": "1", "mrkt_tp": "000", "orgn_tp": "9999",
                                                  "amt_qty_tp": "1"}
    r = rows[0]
    assert (r.rank, r.code, r.unit) == (1, "005930", "krw")
    assert r.sell == 39420 * 1_000_000 and r.buy == 73452 * 1_000_000 and r.net == 34033 * 1_000_000
    assert rows[1].rank == 2


async def test_investor_trade_top_qty(client, server):
    server.add("ka10065", load_fixture("ka10065"))
    rows = await rest.investor_trade_top(client, unit="qty", side="2")
    assert server.calls("ka10065")[0]["body"]["amt_qty_tp"] == "2"
    assert server.calls("ka10065")[0]["body"]["trde_tp"] == "2"
    assert (rows[0].sell, rows[0].net, rows[0].unit) == (39420, 34033, "shares")


async def test_investor_trade_top_rejects_unknown_investor(client):
    with pytest.raises(ValueError):
        await rest.investor_trade_top(client, investor="1234")


async def test_daily_bars_single_page(client, server):
    server.add("ka10081", load_fixture("ka10081_p1"))
    bars = await rest.daily_bars(client, "005930", base_dt=date(2025, 9, 8))

    req = server.calls("ka10081")[0]
    assert req["path"] == "/api/dostk/chart"
    assert req["body"] == {"stk_cd": "005930", "base_dt": "20250908", "upd_stkpc_tp": "1"}
    b = bars[0]
    assert b.date == date(2025, 9, 8)
    assert (b.open, b.high, b.low, b.close) == (69800, 70500, 69600, 70100)
    assert b.volume == 9263135 and b.value_krw == 648525 * 1_000_000
    assert b.change == 600 and b.turnover_rate == 0.16
    assert bars[1].change == -600


async def test_daily_bars_paginates_until_since(client, server):
    server.add("ka10081", load_fixture("ka10081_p1"), cont_yn="Y", next_key="NEXT1")
    server.add("ka10081", load_fixture("ka10081_p2"), cont_yn="Y", next_key="NEXT2")
    bars = await rest.daily_bars(client, "005930", base_dt="20250908", since=date(2025, 9, 4))

    reqs = server.calls("ka10081")
    assert len(reqs) == 2  # 2쪽에서 9/3이 나와 멈춤(NEXT2는 부르지 않음)
    assert reqs[1]["headers"]["next-key"] == "NEXT1"
    assert [b.date for b in bars] == [date(2025, 9, 8), date(2025, 9, 5), date(2025, 9, 4)]


async def test_daily_bars_sor_code(server, fake_time):
    c = make_client(server, fake_time, exchange="SOR")
    server.add("ka10081", load_fixture("ka10081_p1"))
    await rest.daily_bars(c, "005930", base_dt="2025-09-08", adjusted=False)
    assert server.calls("ka10081")[0]["body"] == {"stk_cd": "005930_AL", "base_dt": "20250908",
                                                  "upd_stkpc_tp": "0"}
    await c.aclose()


async def test_stock_info(client, server):
    server.add("ka10001", load_fixture("ka10001"))
    info = await rest.stock_info(client, "005930")

    assert server.calls("ka10001")[0]["body"] == {"stk_cd": "005930"}
    assert (info.code, info.name, info.settle_month) == ("005930", "삼성전자", "12")
    assert info.capital_krw == 8975 * 100_000_000
    assert info.market_cap_krw == 4_185_000 * 100_000_000
    assert info.revenue_krw == 3_008_709 * 100_000_000
    assert info.op_income_krw == -65_670 * 100_000_000   # 적자는 음수
    assert info.net_income_krw == 154_871 * 100_000_000
    assert info.price == 70100 and info.change == 600 and info.change_rate == 0.86
    assert (info.open, info.high, info.low) == (69800, 70500, 69600)
    assert (info.upper_limit, info.lower_limit, info.base_price) == (90300, 48700, 69500)
    assert info.high_250 == 88800 and info.high_250_date == date(2025, 7, 11)
    assert info.high_250_gap_rate == -21.06 and info.low_250_date == date(2024, 11, 14)
    assert info.eps == 4612.0 and info.bps == -75300.0 and info.per == 15.2
    assert info.foreign_exhaust_rate == 50.12 and info.float_rate == 82.6
    # 상장주식·유통주식은 실제 응답이 천주 단위(명세와 다름)
    assert info.listed_shares == 5_969_783_000 and info.float_shares == 4_930_000_000


async def test_list_items_as_arrays_are_mapped_by_field_order(client, server):
    server.add("ka10065", {"return_code": 0, "opmr_invsr_trde_upper": [
        ["005930", "삼성전자", "-10", "+30", "+20"],
    ]})
    rows = await rest.investor_trade_top(client)
    assert (rows[0].code, rows[0].net) == ("005930", 20 * 1_000_000)


async def test_watch_info_joins_codes_with_pipe(client, server):
    server.add("ka10095", load_fixture("ka10095"))
    rows = await rest.watch_info(client, ["005930", "000660"])

    req = server.calls("ka10095")[0]
    assert req["path"] == "/api/dostk/stkinfo"
    assert req["body"] == {"stk_cd": "005930|000660"}
    a, b = rows
    assert (a.code, a.price, a.base_price, a.change, a.change_rate) == ("005930", 156600, 121700, 34900, 28.68)
    assert (a.open, a.high, a.low, a.close) == (121700, 158200, 85200, 156600)
    assert a.volume == 118636 and a.value_krw == 14889 * 1_000_000
    assert a.date == date(2024, 11, 28) and a.time == "163713" and a.strength == 172.01
    assert (b.code, b.price, b.change) == ("000660", 500000, -12000)


async def test_watch_info_sor_suffix_and_empty(server, fake_time):
    c = make_client(server, fake_time, exchange="SOR")
    assert await rest.watch_info(c, []) == []
    server.add("ka10095", load_fixture("ka10095"))
    await rest.watch_info(c, ["005930", "000660"])
    assert server.calls("ka10095")[0]["body"] == {"stk_cd": "005930_AL|000660_AL"}
    await c.aclose()


def test_config_watch_batch_loaded_and_limited(tmp_path):
    from goldkey.config import CONFIG_PATH, ConfigError, load_config
    assert load_config(CONFIG_PATH).kiwoom.watch_batch == 100
    bad = tmp_path / "config.yaml"
    bad.write_text("exchange: KRX\nkiwoom:\n  watch_batch: 101\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(bad)


async def test_watch_info_rejects_more_than_100(client, server):
    with pytest.raises(ValueError):
        await rest.watch_info(client, [f"{i:06d}" for i in range(101)])
    assert server.requests == []


# ---------------------------------------------------------------- ka20001, ka10051 (2026-12-06 실제 응답 모양)
from goldkey.kiwoom.rest import sector_investors, sector_price  # noqa: E402
from tests.conftest import load_fixture as _lf  # noqa: E402


async def test_sector_price_index(client, server):
    server.add("ka20001", _lf("ka20001"))
    q = await sector_price(client, "001")
    assert server.calls("ka20001")[0]["body"] == {"mrkt_tp": "0", "inds_cd": "001"}
    assert (q.value, q.change, q.change_rate) == (5241.55, -276.72, -5.01)
    assert q.value_krw == 26_045_701 * 1_000_000 and (q.rising, q.falling) == (127, 759)


async def test_sector_investors_uses_total_row_in_eok(client, server):
    server.add("ka10051", _lf("ka10051"))
    f = await sector_investors(client, "KOSPI")
    assert server.calls("ka10051")[0]["body"] == {"mrkt_tp": "0", "amt_qty_tp": "0", "stex_tp": "1"}
    assert f.foreign_krw == -9812 * 100_000_000 and f.inst_krw == 5656 * 100_000_000
    assert f.indiv_krw == -5069 * 100_000_000


async def test_sector_investors_accepts_al_suffix_and_missing(client, server):
    body = _lf("ka10051")
    body["inds_netprps"][0]["inds_cd"] = "001_AL"
    server.add("ka10051", body)
    assert (await sector_investors(client, "KOSPI")).foreign_krw == -981_200_000_000
    server.add("ka10051", {"inds_netprps": [], "return_code": 0})
    assert await sector_investors(client, "KOSDAQ") is None
