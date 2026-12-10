from datetime import datetime, timedelta

import pytest

from goldkey.config import KiwoomConfig
from goldkey.kiwoom.auth import KST, Token
from goldkey.kiwoom.errors import KiwoomError, OrderApiBlocked
from tests.conftest import FAKE_APPKEY, FAKE_SECRET, load_fixture, make_client

OK = {"return_code": 0, "return_msg": "정상"}


async def test_token_issued_once_and_sent_as_bearer(client, server):
    server.add("ka10001", OK)
    server.add("ka10001", OK)
    await client.call("ka10001", {"stk_cd": "005930"})
    await client.call("ka10001", {"stk_cd": "005930"})

    token_calls = server.calls("au10001")
    assert len(token_calls) == 1
    assert token_calls[0]["body"] == {"grant_type": "client_credentials", "appkey": FAKE_APPKEY,
                                      "secretkey": FAKE_SECRET}
    for req in server.calls("ka10001"):
        assert req["headers"]["authorization"] == "Bearer FAKE-TOKEN-abc123"
        assert req["headers"]["api-id"] == "ka10001"
        assert req["path"] == "/api/dostk/stkinfo"


async def test_token_refreshed_one_hour_before_expiry(client, server, fake_time):
    # 만료: 2025-12-08 08:37:13 KST. 지금: 2025-12-07 08:30
    server.add("ka10001", OK)
    await client.call("ka10001", {"stk_cd": "005930"})
    assert len(server.calls("au10001")) == 1

    # 만료 1시간 1분 전 → 아직 그대로
    expires = datetime(2025, 12, 8, 8, 37, 13, tzinfo=KST)
    fake_time.advance((expires - timedelta(minutes=61) - fake_time.now()).total_seconds())
    server.add("ka10001", OK)
    await client.call("ka10001", {"stk_cd": "005930"})
    assert len(server.calls("au10001")) == 1

    # 만료 59분 전 → 새로 발급
    fake_time.advance(120)
    server.add("ka10001", OK)
    await client.call("ka10001", {"stk_cd": "005930"})
    assert len(server.calls("au10001")) == 2


def test_short_lived_token_is_not_refreshed_every_call():
    issued = datetime(2025, 12, 7, 9, 0, tzinfo=KST)
    token = Token(value="x", issued_at=issued, expires_at=issued + timedelta(minutes=30))
    # 수명 30분 < 1시간: 수명 절반(15분) 지점에서 갱신
    assert not token.needs_refresh(issued + timedelta(minutes=1), timedelta(hours=1))
    assert token.needs_refresh(issued + timedelta(minutes=15), timedelta(hours=1))


def test_token_value_hidden_from_repr():
    token = Token(value="SECRET-TOKEN", issued_at=datetime.now(KST), expires_at=datetime.now(KST))
    assert "SECRET-TOKEN" not in repr(token)


async def test_min_interval_between_requests(client, server):
    for _ in range(3):
        server.add("ka10001", OK)
    for _ in range(3):
        await client.call("ka10001", {"stk_cd": "005930"})

    times = [r["t"] for r in server.requests]  # 토큰 발급 포함 4번
    assert len(times) == 4
    gaps = [b - a for a, b in zip(times, times[1:])]
    assert all(g >= 0.25 - 1e-9 for g in gaps), gaps


async def test_no_extra_wait_when_interval_already_passed(client, server, fake_time):
    server.add("ka10001", OK)
    await client.call("ka10001", {"stk_cd": "005930"})
    fake_time.advance(5)
    fake_time.sleeps.clear()
    server.add("ka10001", OK)
    await client.call("ka10001", {"stk_cd": "005930"})
    assert fake_time.sleeps == []


async def test_retry_on_http_429_then_success(client, server, fake_time):
    server.add("ka10001", {"return_msg": "too many"}, status=429)
    server.add("ka10001", {"return_code": 0, "stk_nm": "삼성전자"})
    pages = await client.call("ka10001", {"stk_cd": "005930"})
    assert pages[0]["stk_nm"] == "삼성전자"
    assert len(server.calls("ka10001")) == 2
    assert 2 in fake_time.sleeps


@pytest.mark.parametrize("code", [1700, 1701, 1702])
async def test_retry_on_return_code_1700s(client, server, fake_time, code):
    server.add("ka10001", {"return_code": code, "return_msg": "허용된 요청 개수를 초과"})
    server.add("ka10001", OK)
    await client.call("ka10001", {"stk_cd": "005930"})
    assert len(server.calls("ka10001")) == 2
    assert fake_time.sleeps.count(2) == 1


async def test_gives_up_after_three_retries(client, server, fake_time):
    for _ in range(4):
        server.add("ka10001", {"return_code": 1700, "return_msg": "초과"})
    with pytest.raises(KiwoomError) as exc:
        await client.call("ka10001", {"stk_cd": "005930"})
    assert len(server.calls("ka10001")) == 4  # 첫 시도 + 다시 시도 3번
    assert fake_time.sleeps.count(2) == 3
    assert "FAKE-TOKEN" not in str(exc.value)


async def test_other_error_code_raises_without_retry(client, server):
    server.add("ka10001", {"return_code": 2, "return_msg": "입력값 오류"})
    with pytest.raises(KiwoomError) as exc:
        await client.call("ka10001", {"stk_cd": "005930"})
    assert exc.value.return_code == 2
    assert len(server.calls("ka10001")) == 1


async def test_continuation_follows_next_key(client, server):
    server.add("ka10081", {"return_code": 0, "page": 1}, cont_yn="Y", next_key="K1")
    server.add("ka10081", {"return_code": 0, "page": 2}, cont_yn="Y", next_key="K2")
    server.add("ka10081", {"return_code": 0, "page": 3}, cont_yn="N")
    pages = await client.call("ka10081", {"stk_cd": "005930"}, max_pages=10)

    assert [p["page"] for p in pages] == [1, 2, 3]
    reqs = server.calls("ka10081")
    assert "cont-yn" not in reqs[0]["headers"] and "next-key" not in reqs[0]["headers"]
    assert reqs[1]["headers"]["cont-yn"] == "Y" and reqs[1]["headers"]["next-key"] == "K1"
    assert reqs[2]["headers"]["next-key"] == "K2"


async def test_continuation_stops_at_max_pages(client, server):
    server.add("ka10081", {"return_code": 0}, cont_yn="Y", next_key="K1")
    server.add("ka10081", {"return_code": 0}, cont_yn="Y", next_key="K2")
    pages = await client.call("ka10081", {"stk_cd": "005930"}, max_pages=2)
    assert len(pages) == 2


async def test_continuation_stops_when_stop_returns_true(client, server):
    server.add("ka10081", {"return_code": 0, "page": 1}, cont_yn="Y", next_key="K1")
    pages = await client.call("ka10081", {}, max_pages=5, stop=lambda body: body["page"] == 1)
    assert len(pages) == 1


@pytest.mark.parametrize("api_id", ["kt10000", "kt10001", "KT10002", "kt00018"])
async def test_order_api_blocked_without_http(client, server, api_id):
    with pytest.raises(OrderApiBlocked):
        await client.call(api_id, {"stk_cd": "005930"})
    assert server.requests == []


async def test_minute_chart_allowed_orders_still_blocked(client, server):
    from goldkey.kiwoom.client import ENDPOINTS
    assert ENDPOINTS["ka10080"] == "/api/dostk/chart"                  # 장 마감 뒤 15:30 분봉(2026-12-07 추가)
    assert not any(k.lower().startswith("kt") for k in ENDPOINTS)
    server.add("ka10080", {"return_code": 0, "stk_min_pole_chart_qry": []})
    await client.call("ka10080", {"stk_cd": "005930", "tic_scope": "1", "upd_stkpc_tp": "1"})
    assert server.requests[-1]["path"] == "/api/dostk/chart"


async def test_unknown_api_rejected(client, server):
    with pytest.raises(KiwoomError):
        await client.call("ka99999", {})
    assert server.requests == []


async def test_exchange_helpers(server, fake_time):
    krx = make_client(server, fake_time, exchange="KRX")
    sor = make_client(server, fake_time, exchange="SOR")
    assert (krx.stex_tp, krx.stock_code("005930")) == ("1", "005930")
    assert (sor.stex_tp, sor.stock_code("005930")) == ("3", "005930_AL")
    await krx.aclose()
    await sor.aclose()


async def test_retry_settings_come_from_config(server, fake_time):
    cfg = KiwoomConfig(retry_max=1, retry_sleep_sec=5)
    c = make_client(server, fake_time, config=cfg)
    server.add("ka10001", {"return_code": 1700})
    server.add("ka10001", {"return_code": 1700})
    with pytest.raises(KiwoomError):
        await c.call("ka10001", {})
    assert len(server.calls("ka10001")) == 2
    assert 5 in fake_time.sleeps
    await c.aclose()


def test_token_fixture_shape():
    assert set(load_fixture("au10001")) >= {"token", "expires_dt"}


# ---------------------------------------------------------------- 인증 오류 → 토큰 새로 받고 한 번 다시
import asyncio  # noqa: E402

from goldkey.kiwoom.errors import KiwoomAuthError, embedded_code  # noqa: E402

OK = {"return_code": 0, "return_msg": "정상"}


def _tokens(server):
    return [r for r in server.requests if r["api_id"] == "au10001"]


@pytest.mark.parametrize("bad", [
    ({"return_code": 8005, "return_msg": "Token이 유효하지 않습니다"}, 200),
    ({"return_code": 3, "return_msg": "인증에 실패했습니다[8005:Token이 유효하지 않습니다]"}, 200),
    ({"return_code": 8031, "return_msg": "토큰 만료"}, 200),
    ({"return_code": 1, "return_msg": "unauthorized"}, 401),
])
async def test_auth_error_refreshes_token_and_retries_once(client, server, bad):
    body, status = bad
    server.add("ka10001", body, status=status)
    server.add("ka10001", OK)
    pages = await client.call("ka10001", {"stk_cd": "005930"})
    assert pages[0]["return_code"] == 0
    assert len(_tokens(server)) == 2                       # 처음 1 + 다시 1
    assert len(server.calls("ka10001")) == 2


async def test_auth_error_twice_raises(client, server):
    for _ in range(2):
        server.add("ka10001", {"return_code": 8005, "return_msg": "Token이 유효하지 않습니다"})
    with pytest.raises(KiwoomAuthError):
        await client.call("ka10001", {"stk_cd": "005930"})
    assert len(server.calls("ka10001")) == 2


async def test_concurrent_auth_errors_refresh_only_once(server, fake_time):
    """다른 프로그램이 토큰을 새로 받아 우리 토큰이 무효가 된 상황: 옛 토큰이면 8005, 새 토큰이면 정상."""
    import httpx

    from tests.conftest import load_fixture
    tok = load_fixture("au10001")
    issued = []

    def handler(request):
        if request.url.path == "/oauth2/token":
            issued.append(1)
            return httpx.Response(200, json={**tok, "token": f"TOKEN-{len(issued)}"})
        if request.headers["authorization"].endswith("TOKEN-1"):
            return httpx.Response(200, json={"return_code": 8005, "return_msg": "x"})
        return httpx.Response(200, json=OK)

    server.handler = handler
    c = make_client(server, fake_time)
    await c.access_token()
    res = await asyncio.gather(c.call("ka10001", {"stk_cd": "1"}), c.call("ka10001", {"stk_cd": "2"}))
    assert all(r[0]["return_code"] == 0 for r in res)
    assert len(issued) == 2                                 # 처음 1 + 재발급 1(두 호출이 함께 씀)
    await c.aclose()


async def test_other_errors_do_not_refresh(client, server):
    server.add("ka10001", {"return_code": 2, "return_msg": "입력값 오류"})
    with pytest.raises(Exception) as ei:
        await client.call("ka10001", {"stk_cd": "005930"})
    assert not isinstance(ei.value, KiwoomAuthError) and len(_tokens(server)) == 1


def test_embedded_code_formats():
    assert embedded_code("인증 실패[8005:Token이 유효하지 않습니다]") == 8005
    assert embedded_code("login failed CODE=8031") == 8031
    assert embedded_code("정상") is None


async def test_interval_grows_when_rate_limits_repeat_and_recovers_slowly(server, fake_time):
    cfg = KiwoomConfig(adaptive_recover_calls=3, adaptive_recover_step=0.05)
    c = make_client(server, fake_time, config=cfg)
    try:
        server.add("ka10001", {"return_msg": "too many"}, status=429)
        server.add("ka10001", OK)
        await c.call("ka10001", {"stk_cd": "005930"})
        assert c.interval == 0.25 and c.rate_limited == 1                 # 한 번은 그대로
        server.add("ka10001", {"return_code": 1700, "return_msg": "초과"})
        server.add("ka10001", OK)
        await c.call("ka10001", {"stk_cd": "005930"})
        assert c.interval == 0.375 and c.rate_limited == 2                # 60초 안에 2번 → ×1.5
        fake_time.sleeps.clear()
        server.add("ka10001", OK)
        await c.call("ka10001", {"stk_cd": "005930"})
        server.add("ka10001", OK)
        await c.call("ka10001", {"stk_cd": "005930"})
        assert fake_time.sleeps and abs(fake_time.sleeps[-1] - 0.375) < 1e-9   # 늘어난 간격으로 기다림
        assert c.interval == 0.325                                         # 한도 없이 3번 → 0.05 되돌림
        for _ in range(9):
            server.add("ka10001", OK)
            await c.call("ka10001", {"stk_cd": "005930"})
        assert c.interval == 0.25 and c.max_interval_seen == 0.375        # 최소 간격 아래로는 안 감
    finally:
        await c.aclose()


async def test_interval_caps_and_spaced_rate_limits_do_not_grow(server, fake_time):
    c = make_client(server, fake_time, config=KiwoomConfig(adaptive_max_sec=0.5))
    try:
        for _ in range(3):
            for _ in range(3):
                server.add("ka10001", {"return_msg": "too many"}, status=429)
            server.add("ka10001", OK)
            await c.call("ka10001", {"stk_cd": "005930"})
        assert c.interval == 0.5 and c.rate_limited == 9                  # 최대 0.5에서 멈춤
        c2 = make_client(server, fake_time)
        for _ in range(2):
            server.add("ka10001", {"return_msg": "too many"}, status=429)
            server.add("ka10001", OK)
            await c2.call("ka10001", {"stk_cd": "005930"})
            fake_time.advance(61)                                         # 61초 간격 한도 오류는 이어진 게 아님
        assert c2.interval == 0.25
        await c2.aclose()
    finally:
        await c.aclose()


def test_adaptive_config_validation(tmp_path):
    from goldkey.config import ConfigError, load_config
    p = tmp_path / "c.yaml"
    p.write_text("kiwoom: {adaptive_max_sec: 0.1}\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(p)
