"""키움 실시간(WebSocket): 0B 주식체결, 0J 업종지수.

접속 절차(키움 공식 SDK kiwoom/core/ws_client.py로 확인, 0B·0J 명세에는 없음):
  wss://api.kiwoom.com:10000/api/dostk/websocket 접속 → {"trnm":"LOGIN","token":…} → LOGIN 응답 return_code 0
  → 서버가 보내는 PING은 그대로 되돌려 보낸다.
등록: {"trnm":"REG","grp_no":"1","refresh":"1","data":[{"item":["005930"],"type":["0B"]}]} (공식 예제 형태)
수신: {"trnm":"REAL","data":[{"type":"0B","item":"005930","values":{"10":"-20800",…}}]}

스스로 복구:
- LOGIN이 인증 오류(8005·8031·8103, return_code 또는 return_msg 안 'CODE=8005')면 토큰을 새로 받고 다시 접속한다.
- 끊기거나 ping_timeout 동안 아무것도 안 오면 2·4·8…최대 backoff_max초 간격으로 다시 접속하고 구독을 모두 다시 등록한다.
- 1분 안에 5번 넘게 끊기면(같은 앱키를 다른 프로그램이 쓰는 경우 등) 30초 쉬고 상태로 알린다.
구독은 100개 이내(CLAUDE.md). 토큰 값은 로그에 내지 않는다.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal

from goldkey.config import KiwoomConfig
from goldkey.kiwoom.errors import is_auth_error
from goldkey.kiwoom.parse import million_to_won, price, to_float, to_int

log = logging.getLogger("goldkey.realtime")

WS_URL = "wss://api.kiwoom.com:10000/api/dostk/websocket"
MAX_ITEMS = 100
GRP_INDEX = "1"
GRP_STOCK = "2"
FLAP_WINDOW_SEC = 60.0
FLAP_MAX = 5
FLAP_PAUSE_SEC = 30.0

Status = Literal["connecting", "connected", "reconnecting", "stopped"]


@dataclass(frozen=True)
class Tick:
    """0B 주식체결 한 건."""
    code: str
    time: str                 # HHmmss
    price: int | None
    change: int | None
    change_rate: float | None
    volume_acc: int | None    # 누적거래량(주)
    value_krw: int | None     # 누적거래대금(원) ← 명세 백만원
    open: int | None


@dataclass(frozen=True)
class IndexTick:
    """0J 업종지수 한 건."""
    code: str                 # 001 / 101
    time: str
    value: float | None
    change: float | None
    change_rate: float | None


def parse_real(msg: dict[str, Any]) -> list[Tick | IndexTick]:
    """REAL 메시지를 해석한다. 모르는 type은 건너뛴다."""
    out: list[Tick | IndexTick] = []
    for d in msg.get("data") or []:
        v = d.get("values") or {}
        typ, item = d.get("type"), str(d.get("item") or "")
        if typ == "0B":
            out.append(Tick(code=item.split("_")[0], time=str(v.get("20", "")), price=price(v.get("10")),
                            change=to_int(v.get("11")), change_rate=to_float(v.get("12")),
                            volume_acc=to_int(v.get("13")), value_krw=million_to_won(v.get("14")),
                            open=price(v.get("16"))))
        elif typ == "0J":
            val = to_float(v.get("10"))
            out.append(IndexTick(code=item, time=str(v.get("20", "")), value=abs(val) if val is not None else None,
                                 change=to_float(v.get("11")), change_rate=to_float(v.get("12"))))
    return out


def reg_packet(trnm: str, grp: str, items: list[str], typ: str) -> dict[str, Any]:
    p: dict[str, Any] = {"trnm": trnm, "grp_no": grp, "data": [{"item": items, "type": [typ]}]}
    if trnm == "REG":
        p["refresh"] = "1"
    return p


class LoginFailed(Exception):
    def __init__(self, code: object, msg: str, auth: bool) -> None:
        super().__init__(f"LOGIN 실패 return_code={code} {msg}")
        self.auth = auth


# 접속 함수: url → send(str)·recv()·close()를 가진 연결(websockets 또는 테스트용 가짜)
ConnectFn = Callable[[str], Awaitable[Any]]


async def default_connect(url: str) -> Any:
    from websockets.asyncio.client import connect
    return await connect(url, open_timeout=10, ping_interval=None, max_size=2**22)


class AppOwnsRealtime(RuntimeError):
    """주도센터 앱이 켜져 있어 다른 프로그램이 실시간을 열 수 없음."""


class RealtimeClient:
    def __init__(
        self,
        token: Callable[[], Awaitable[str]],
        refresh_token: Callable[[str | None], Awaitable[str]],
        cfg: KiwoomConfig,
        *,
        on_ticks: Callable[[list[Tick | IndexTick]], None],
        on_status: Callable[[Status, str], None] = lambda s, m: None,
        connect: ConnectFn = default_connect,
        url: str = WS_URL,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
        stock_suffix: str = "",
        owner: bool = False,
        app_running: Callable[[], bool] | None = None,
    ) -> None:
        """owner: 주도센터 앱만 True. False(스크립트 등)이면 앱이 켜져 있을 때 run()이 거부한다
        (같은 앱키로 두 번째 LOGIN하면 앱의 연결이 끊기므로)."""
        self._owner = owner
        self._app_running = app_running
        self._token, self._refresh = token, refresh_token
        self._cfg = cfg
        self._on_ticks, self._on_status = on_ticks, on_status
        self._connect, self._url = connect, url
        self._sleep, self._clock = sleep, clock
        self._suffix = stock_suffix
        self._ws: Any = None
        self._indices: list[str] = []
        self._stocks: list[str] = []          # 지금 등록된(또는 등록할) 종목
        self._stopped = False
        self._drops: deque[float] = deque()
        self.status: Status = "stopped"

    # ----- 구독 -----
    @property
    def subscribed(self) -> tuple[list[str], list[str]]:
        return list(self._indices), list(self._stocks)

    async def set_subscriptions(self, stocks: list[str], indices: list[str] | None = None) -> None:
        """원하는 구독 목록으로 맞춘다(차이만 REG/REMOVE). 합계 100개를 넘으면 앞에서부터 자른다."""
        if indices is not None:
            self._indices = list(dict.fromkeys(indices))[:MAX_ITEMS]
        room = MAX_ITEMS - len(self._indices)
        want = list(dict.fromkeys(stocks))[:room]
        old = self._stocks
        self._stocks = want
        if self._ws is None or self.status != "connected":
            return  # 접속되면 전체를 다시 등록한다
        removed = [c for c in old if c not in want]
        added = [c for c in want if c not in old]
        if removed:
            await self._send(reg_packet("REMOVE", GRP_STOCK, [c + self._suffix for c in removed], "0B"))
        if added:
            await self._send(reg_packet("REG", GRP_STOCK, [c + self._suffix for c in added], "0B"))

    # ----- 수명 -----
    async def run(self) -> None:
        """stop()까지 접속을 유지한다(끊기면 다시 접속)."""
        if not self._owner:
            check = self._app_running
            if check is None:
                from goldkey.app.applock import app_running as check
            if check():
                raise AppOwnsRealtime("주도센터 앱이 켜져 있어 실시간을 열 수 없습니다(앱이 실시간 연결의 주인). "
                                      "앱을 끄고 다시 실행하세요.")
        self._stopped = False
        backoff = 2.0
        force_refresh = False
        stale: str | None = None
        while not self._stopped:
            self._set_status("connecting" if self.status == "stopped" else "reconnecting", "")
            try:
                if force_refresh:
                    stale = await self._refresh(stale)
                    force_refresh = False
                token = await self._token()
                stale = token
                self._ws = await self._connect(self._url)
                await self._login(token)
                await self._resubscribe()
                self._set_status("connected", "")
                backoff = 2.0
                await self._recv_loop()
            except LoginFailed as exc:
                log.warning("%s", exc)
                force_refresh = exc.auth
                self._set_status("reconnecting", "인증 오류로 토큰을 새로 받는 중" if exc.auth else str(exc))
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # 연결 끊김, 시간 초과, 접속 실패
                log.warning("실시간 연결 끊김: %s", type(exc).__name__)
                self._set_status("reconnecting", f"연결 끊김({type(exc).__name__})")
            finally:
                await self._close_ws()
            if self._stopped:
                break
            if self._flapping():
                self._set_status("reconnecting",
                                 "실시간 다시 연결 중(다른 프로그램이 같은 키를 쓰는지 확인)")
                await self._sleep(FLAP_PAUSE_SEC)
            else:
                await self._sleep(backoff)
                backoff = min(backoff * 2, self._cfg.ws_backoff_max_sec)
        self._set_status("stopped", "")

    async def stop(self) -> None:
        self._stopped = True
        await self._close_ws()

    # ----- 내부 -----
    def _set_status(self, s: Status, msg: str) -> None:
        self.status = s
        self._on_status(s, msg)

    def _flapping(self) -> bool:
        now = self._clock()
        self._drops.append(now)
        while self._drops and now - self._drops[0] > FLAP_WINDOW_SEC:
            self._drops.popleft()
        return len(self._drops) > FLAP_MAX

    async def _send(self, payload: dict[str, Any]) -> None:
        await self._ws.send(json.dumps(payload))

    async def _recv_json(self) -> Any:
        raw = await asyncio.wait_for(self._ws.recv(), timeout=self._cfg.ws_ping_timeout_sec)
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        try:
            return json.loads(raw)
        except (TypeError, ValueError):
            return raw

    @staticmethod
    def _is_ping(m: Any) -> bool:
        if isinstance(m, str):
            return m.strip().upper() == "PING"
        return isinstance(m, dict) and str(m.get("trnm", "")).upper() == "PING"

    async def _login(self, token: str) -> None:
        await self._send({"trnm": "LOGIN", "token": token})
        while True:
            m = await self._recv_json()
            if self._is_ping(m):
                await self._ws.send(m if isinstance(m, str) else json.dumps(m))
                continue
            if isinstance(m, dict) and str(m.get("trnm", "")).upper() == "LOGIN":
                code, msg = m.get("return_code"), str(m.get("return_msg") or "")
                if to_int(code) not in (None, 0):
                    raise LoginFailed(code, msg, is_auth_error(code, msg, self._cfg.auth_error_codes))
                return
            raise LoginFailed("?", "LOGIN 응답 전에 다른 메시지", False)

    async def _resubscribe(self) -> None:
        if self._indices:
            await self._send(reg_packet("REG", GRP_INDEX, list(self._indices), "0J"))
        if self._stocks:
            await self._send(reg_packet("REG", GRP_STOCK, [c + self._suffix for c in self._stocks], "0B"))

    async def _recv_loop(self) -> None:
        while not self._stopped:
            m = await self._recv_json()
            if self._is_ping(m):
                await self._ws.send(m if isinstance(m, str) else json.dumps(m))
                continue
            if not isinstance(m, dict):
                continue
            trnm = str(m.get("trnm", "")).upper()
            if trnm == "REAL":
                ticks = parse_real(m)
                if ticks:
                    self._on_ticks(ticks)
            elif trnm in ("REG", "REMOVE") and to_int(m.get("return_code")) not in (None, 0):
                msg = str(m.get("return_msg") or "")
                log.warning("실시간 %s 실패: %s %s", trnm, m.get("return_code"), msg)
                if is_auth_error(m.get("return_code"), msg, self._cfg.auth_error_codes):
                    raise LoginFailed(m.get("return_code"), msg, True)
            elif trnm == "LOGIN" and is_auth_error(m.get("return_code"), m.get("return_msg"),
                                                   self._cfg.auth_error_codes):
                raise LoginFailed(m.get("return_code"), str(m.get("return_msg") or ""), True)

    async def _close_ws(self) -> None:
        ws, self._ws = self._ws, None
        if ws is not None:
            try:
                await ws.close()
            except Exception:
                pass
