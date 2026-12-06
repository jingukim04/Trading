import asyncio
import json

import pytest

from goldkey.config import KiwoomConfig
from goldkey.kiwoom.realtime import IndexTick, RealtimeClient, Tick, parse_real, reg_packet

REAL_0B = {"trnm": "REAL", "data": [{"type": "0B", "name": "주식체결", "item": "005930", "values": {
    "20": "165208", "10": "-20800", "11": "-50", "12": "-0.24", "13": "30379732", "14": "632640", "16": "20850"}}]}
REAL_0J = {"trnm": "REAL", "data": [{"type": "0J", "item": "001", "values": {
    "20": "110430", "10": "-1762.61", "11": "-189.51", "12": "-9.71"}}]}


def test_parse_real_0b_0j():
    (t,) = parse_real(REAL_0B)
    assert t == Tick("005930", "165208", 20800, -50, -0.24, 30379732, 632640 * 1_000_000, 20850)
    (i,) = parse_real(REAL_0J)
    assert i == IndexTick("001", "110430", 1762.61, -189.51, -9.71)
    assert parse_real({"trnm": "REAL", "data": [{"type": "0D", "item": "x", "values": {}}]}) == []


def test_reg_packet_shape_matches_official_example():
    assert reg_packet("REG", "2", ["005930"], "0B") == {
        "trnm": "REG", "grp_no": "2", "refresh": "1", "data": [{"item": ["005930"], "type": ["0B"]}]}
    assert "refresh" not in reg_packet("REMOVE", "2", ["005930"], "0B")


class FakeWS:
    def __init__(self, script):
        self.inbox: asyncio.Queue = asyncio.Queue()
        for m in script:
            self.inbox.put_nowait(m)
        self.sent: list = []
        self.closed = False

    async def send(self, s):
        self.sent.append(json.loads(s) if s.startswith("{") else s)

    async def recv(self):
        m = await self.inbox.get()
        if isinstance(m, Exception):
            raise m
        return m if isinstance(m, str) else json.dumps(m)

    async def close(self):
        self.closed = True


class Harness:
    def __init__(self, scripts):
        self.scripts = list(scripts)
        self.conns: list[FakeWS] = []
        self.ticks: list = []
        self.status: list = []
        self.tokens = ["T1"]
        self.refreshed = 0
        self.sleeps: list[float] = []
        self.t = 0.0

    async def connect(self, url):
        if not self.scripts:
            await asyncio.Event().wait()   # 더 접속하지 않음
        script = self.scripts.pop(0)
        if isinstance(script, Exception):
            raise script                       # 접속 자체가 실패
        ws = FakeWS(script)
        self.conns.append(ws)
        return ws

    async def token(self):
        return self.tokens[-1]

    async def refresh(self, stale):
        self.refreshed += 1
        self.tokens.append(f"T{len(self.tokens) + 1}")
        return self.tokens[-1]

    async def sleep(self, s):
        self.sleeps.append(s)
        self.t += s

    def client(self, cfg=KiwoomConfig(ws_ping_timeout_sec=5)):
        return RealtimeClient(self.token, self.refresh, cfg, on_ticks=self.ticks.extend,
                              on_status=lambda s, m: self.status.append((s, m)), connect=self.connect,
                              sleep=self.sleep, clock=lambda: self.t, owner=True)


LOGIN_OK = {"trnm": "LOGIN", "return_code": 0, "return_msg": ""}
CLOSED = ConnectionError("closed")


async def run_until(h, rc, cond, timeout=2.0):
    task = asyncio.create_task(rc.run())
    for _ in range(int(timeout / 0.01)):
        await asyncio.sleep(0.01)
        if cond():
            break
    await rc.stop()
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


async def test_login_ping_subscribe_and_ticks():
    h = Harness([[LOGIN_OK, {"trnm": "PING"}, REAL_0B, REAL_0J]])
    rc = h.client()
    await rc.set_subscriptions(["005930", "000660"], ["001", "101"])
    await run_until(h, rc, lambda: len(h.ticks) == 2)
    sent = h.conns[0].sent
    assert sent[0] == {"trnm": "LOGIN", "token": "T1"}
    assert sent[1] == reg_packet("REG", "1", ["001", "101"], "0J")
    assert sent[2] == reg_packet("REG", "2", ["005930", "000660"], "0B")
    assert {"trnm": "PING"} in sent                                 # PING 되돌려 보냄
    assert [type(t).__name__ for t in h.ticks] == ["Tick", "IndexTick"]
    assert ("connected", "") in h.status


async def test_diff_subscription_while_connected():
    h = Harness([[LOGIN_OK]])
    rc = h.client()
    await rc.set_subscriptions(["A", "B"], ["001"])
    task = asyncio.create_task(rc.run())
    for _ in range(100):
        await asyncio.sleep(0.01)
        if rc.status == "connected":
            break
    await rc.set_subscriptions(["B", "C"])
    sent = h.conns[0].sent
    assert sent[-2] == reg_packet("REMOVE", "2", ["A"], "0B")
    assert sent[-1] == reg_packet("REG", "2", ["C"], "0B")
    await rc.stop()
    task.cancel()


async def test_limit_100_items():
    h = Harness([])
    rc = h.client()
    await rc.set_subscriptions([f"{i:06d}" for i in range(150)], ["001", "101"])
    idx, stocks = rc.subscribed
    assert len(idx) + len(stocks) == 100 and stocks[0] == "000000"


async def test_auth_error_on_login_refreshes_token_and_reconnects():
    bad = {"trnm": "LOGIN", "return_code": 1, "return_msg": "login failed CODE=8005"}
    h = Harness([[bad], [LOGIN_OK, REAL_0B]])
    rc = h.client()
    await rc.set_subscriptions(["005930"], ["001"])
    await run_until(h, rc, lambda: h.ticks)
    assert h.refreshed == 1
    assert h.conns[1].sent[0] == {"trnm": "LOGIN", "token": "T2"}
    assert h.conns[1].sent[2] == reg_packet("REG", "2", ["005930"], "0B")   # 구독 복원


async def test_disconnect_reconnects_with_backoff_and_restores_subscriptions():
    # 접속 성공 후 끊김 → 2초 뒤 다시(성공하면 간격 초기화). 접속 실패가 이어지면 2·4·8초로 늘어남
    h = Harness([[LOGIN_OK, CLOSED], CLOSED, CLOSED, [LOGIN_OK, REAL_0B]])
    rc = h.client()
    await rc.set_subscriptions(["005930"], ["001"])
    await run_until(h, rc, lambda: h.ticks)
    assert h.refreshed == 0 and h.sleeps[:3] == [2.0, 4.0, 8.0]
    assert all(c.sent[2] == reg_packet("REG", "2", ["005930"], "0B") for c in h.conns)
    assert len(h.conns) == 2


async def test_flapping_pauses_and_reports():
    h = Harness([[LOGIN_OK, CLOSED] for _ in range(7)])
    rc = h.client()
    await run_until(h, rc, lambda: 30.0 in h.sleeps)
    assert 30.0 in h.sleeps
    assert any("다른 프로그램" in m for s, m in h.status)


async def test_silence_timeout_reconnects():
    h = Harness([[LOGIN_OK], [LOGIN_OK, REAL_0B]])
    rc = h.client(KiwoomConfig(ws_ping_timeout_sec=0.05))
    await run_until(h, rc, lambda: h.ticks)
    assert len(h.conns) == 2


@pytest.mark.parametrize("ret", [{"trnm": "LOGIN", "return_code": 0}, {"trnm": "LOGIN", "return_code": "0"}])
async def test_login_ok_variants(ret):
    h = Harness([[ret, REAL_0J]])
    rc = h.client()
    await run_until(h, rc, lambda: h.ticks)
    assert h.ticks and h.refreshed == 0


async def test_non_owner_refuses_when_app_running():
    from goldkey.kiwoom.realtime import AppOwnsRealtime
    h = Harness([[LOGIN_OK]])
    rc = RealtimeClient(h.token, h.refresh, KiwoomConfig(), on_ticks=h.ticks.extend, connect=h.connect,
                        sleep=h.sleep, app_running=lambda: True)
    with pytest.raises(AppOwnsRealtime):
        await rc.run()
    assert h.conns == []                                    # 접속도 하지 않음
