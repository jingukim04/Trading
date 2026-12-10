"""키움 REST 공통 클라이언트. 모든 키움 호출은 call()을 지나간다.

- 호출 사이 최소 0.25초 간격(config.kiwoom.min_interval_sec)
- HTTP 429 또는 return_code 1700~1702면 2초 쉬고 최대 3번 다시 시도
- 그 한도 오류가 adaptive_window_sec(60초) 안에 adaptive_hits(2)번 이상이면 간격을 ×adaptive_factor(1.5, 최대 1.0초)로
  늘리고, 한도 오류 없이 adaptive_recover_calls(100)번 부르면 adaptive_recover_step(0.05초)씩 되돌린다(최소 간격 아래로는 안 감)
- cont-yn / next-key 연속조회
- 토큰은 처음 호출 때 받고, 만료 1시간 전에 새로 받는다
- 허용 목록(ENDPOINTS)에 있는 조회 API만 보낸다. kt로 시작하는 주문 API는 막는다.

토큰·키는 로그와 예외 메시지에 넣지 않는다.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import httpx

from goldkey.config import KiwoomConfig, KiwoomCredentials
from goldkey.kiwoom.auth import KST, TOKEN_API_ID, TOKEN_PATH, Token, parse_expires_dt, token_request_body
from goldkey.logging_setup import register_secret
from goldkey.kiwoom.errors import KiwoomAuthError, KiwoomError, OrderApiBlocked, is_auth_error

log = logging.getLogger("goldkey.kiwoom")

REAL_BASE_URL = "https://api.kiwoom.com"

# 허용 목록: api-id → URL (kiwoom-spec MCP spec_show로 확인)
ENDPOINTS: dict[str, str] = {
    "ka10001": "/api/dostk/stkinfo",   # 주식기본정보요청
    "ka10032": "/api/dostk/rkinfo",    # 거래대금상위요청
    "ka10065": "/api/dostk/rkinfo",    # 장중투자자별매매상위요청
    "ka10080": "/api/dostk/chart",     # 주식분봉차트조회요청(장 마감 뒤 15:30 봉, 2026-12-07)
    "ka10081": "/api/dostk/chart",     # 주식일봉차트조회요청
    "ka10083": "/api/dostk/chart",     # 주식월봉차트조회요청
    "ka10095": "/api/dostk/stkinfo",   # 지정종목 정보요청(관심종목, 여러 종목 | 구분)
    "ka10099": "/api/dostk/stkinfo",   # 종목정보 리스트
    "ka10051": "/api/dostk/sect",      # 업종별투자자순매수요청
    "ka20001": "/api/dostk/sect",      # 업종현재가요청
    "ka90001": "/api/dostk/thme",      # 테마그룹별요청
    "ka90002": "/api/dostk/thme",      # 테마구성종목요청
}

_EXCHANGE_STEX = {"KRX": "1", "SOR": "3"}
_EXCHANGE_SUFFIX = {"KRX": "", "SOR": "_AL"}

StopFn = Callable[[dict[str, Any]], bool]


class _AuthFailed(Exception):
    """인증 오류 응답(토큰 무효·만료). _request가 토큰을 새로 받아 한 번 다시 보낸다."""


@dataclass(frozen=True)
class _Response:
    body: dict[str, Any]
    cont_yn: str
    next_key: str


class KiwoomClient:
    def __init__(
        self,
        credentials: KiwoomCredentials,
        config: KiwoomConfig,
        *,
        exchange: str = "KRX",
        base_url: str = REAL_BASE_URL,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        now: Callable[[], datetime] = lambda: datetime.now(KST),
    ) -> None:
        if exchange not in _EXCHANGE_STEX:
            raise ValueError(f"exchange는 KRX 또는 SOR: {exchange}")
        self._creds = credentials
        self._cfg = config
        self.exchange = exchange
        self._http = httpx.AsyncClient(base_url=base_url, transport=transport, timeout=config.timeout_sec)
        self._clock = clock
        self._sleep = sleep
        self._now = now
        self._token: Token | None = None
        self._token_lock = asyncio.Lock()
        self._throttle_lock = asyncio.Lock()
        self._last_sent: float | None = None
        self.request_count = 0
        self.interval = config.min_interval_sec      # 지금 호출 간격(한도 오류가 이어지면 늘어남)
        self.max_interval_seen = config.min_interval_sec
        self.rate_limited = 0                         # 한도 오류(429·1700~1702) 받은 수
        self._limit_hits: list[float] = []
        self._ok_streak = 0

    # ----- 거래소 구분 -----
    @property
    def stex_tp(self) -> str:
        return _EXCHANGE_STEX[self.exchange]

    @property
    def default_max_pages(self) -> int:
        return self._cfg.max_pages

    def stock_code(self, code: str) -> str:
        """config의 exchange에 맞춘 종목코드. SOR이면 '005930_AL'."""
        return f"{code}{_EXCHANGE_SUFFIX[self.exchange]}"

    # ----- 수명 -----
    async def __aenter__(self) -> KiwoomClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    # ----- 공개 호출 -----
    async def call(
        self,
        api_id: str,
        body: dict[str, Any],
        *,
        max_pages: int = 1,
        stop: StopFn | None = None,
    ) -> list[dict[str, Any]]:
        """조회 API를 부르고 쪽별 응답 본문 목록을 돌려준다.

        max_pages: 연속조회로 받을 최대 쪽 수(응답 헤더 cont-yn=Y이면 next-key로 다음 쪽).
        stop: 받은 쪽 본문을 보고 True를 돌려주면 연속조회를 멈춘다.
        """
        self._check_allowed(api_id)
        if max_pages < 1:
            raise ValueError("max_pages는 1 이상")
        pages: list[dict[str, Any]] = []
        cont_yn: str | None = None
        next_key: str | None = None
        for _ in range(max_pages):
            resp = await self._request(api_id, ENDPOINTS[api_id], body, cont_yn=cont_yn, next_key=next_key)
            pages.append(resp.body)
            if resp.cont_yn != "Y" or not resp.next_key:
                break
            if stop is not None and stop(resp.body):
                break
            cont_yn, next_key = "Y", resp.next_key
        return pages

    async def access_token(self) -> str:
        """지금 쓸 수 있는 접근토큰(실시간 WebSocket LOGIN용). 값을 로그·화면에 내지 않는다."""
        return await self._ensure_token()

    async def refresh_token(self, stale: str | None = None) -> str:
        """토큰을 강제로 새로 받는다. stale을 주면, 그 사이 다른 호출이 이미 새로 받았을 때는 다시 받지 않는다.

        같은 앱키를 쓰는 다른 프로그램(백필, 스크립트, 키움 MCP)이 토큰을 받아 이 토큰이 무효가 되었을 때 쓴다.
        """
        async with self._token_lock:
            if self._token is not None and stale is not None and self._token.value != stale:
                return self._token.value
            self._token = await self._issue_token()
            log.warning("인증 오류로 접근토큰을 새로 받음")
            return self._token.value

    def is_auth_error(self, code: object, msg: object) -> bool:
        return is_auth_error(code, msg, self._cfg.auth_error_codes)

    # ----- 내부 -----
    @staticmethod
    def _check_allowed(api_id: str) -> None:
        if api_id.strip().lower().startswith("kt"):
            raise OrderApiBlocked("주문 API는 호출하지 않습니다(조회 전용 프로그램).", api_id=api_id)
        if api_id not in ENDPOINTS:
            raise KiwoomError("허용 목록에 없는 API입니다. client.ENDPOINTS에 명세 확인 후 추가하세요.", api_id=api_id)

    async def _ensure_token(self) -> str:
        before = timedelta(minutes=self._cfg.token_refresh_before_min)
        async with self._token_lock:
            if self._token is None or self._token.needs_refresh(self._now(), before):
                self._token = await self._issue_token()
            return self._token.value

    async def _issue_token(self) -> Token:
        body = token_request_body(self._creds.appkey, self._creds.secretkey)
        resp = await self._send_with_retry(TOKEN_API_ID, TOKEN_PATH, body, headers={})
        value = str(resp.body.get("token") or "")
        expires = str(resp.body.get("expires_dt") or "")
        if not value or not expires:
            raise KiwoomError("토큰 응답에 token 또는 expires_dt가 없습니다.", api_id=TOKEN_API_ID)
        register_secret(value)
        token = Token(value=value, expires_at=parse_expires_dt(expires), issued_at=self._now())
        log.info("접근토큰 발급, 만료 %s", token.expires_at.strftime("%Y-%m-%d %H:%M"))
        return token

    async def _request(self, api_id: str, path: str, body: dict[str, Any], *,
                       cont_yn: str | None, next_key: str | None) -> _Response:
        token = await self._ensure_token()
        for attempt in (1, 2):
            headers = {"api-id": api_id, "authorization": f"Bearer {token}"}
            if cont_yn:
                headers["cont-yn"] = cont_yn
            if next_key:
                headers["next-key"] = next_key
            try:
                return await self._send_with_retry(api_id, path, body, headers=headers)
            except _AuthFailed as exc:
                if attempt == 2:
                    raise KiwoomAuthError(f"토큰을 새로 받아도 인증 오류: {exc}", api_id=api_id) from None
                token = await self.refresh_token(stale=token)
        raise AssertionError("unreachable")

    async def _throttle(self) -> None:
        async with self._throttle_lock:
            if self._last_sent is not None:
                wait = self._last_sent + self.interval - self._clock()
                if wait > 0:
                    await self._sleep(wait)
            self._last_sent = self._clock()

    async def _send_with_retry(self, api_id: str, path: str, body: dict[str, Any], *,
                               headers: dict[str, str]) -> _Response:
        headers = {"Content-Type": "application/json;charset=UTF-8", **headers}
        attempts = self._cfg.retry_max + 1
        last_reason = ""
        for attempt in range(1, attempts + 1):
            await self._throttle()
            self.request_count += 1
            try:
                http_resp = await self._http.post(path, json=body, headers=headers)
            except httpx.TransportError as exc:
                last_reason = f"연결 오류 {type(exc).__name__}"
            else:
                result = self._interpret(api_id, http_resp)
                if isinstance(result, _Response):
                    self._on_ok()
                    return result
                last_reason = result
                self._on_rate_limited(api_id)
            if attempt < attempts:
                log.warning("[%s] %s → %.1f초 뒤 다시 시도 (%d/%d)", api_id, last_reason,
                            self._cfg.retry_sleep_sec, attempt, self._cfg.retry_max)
                await self._sleep(self._cfg.retry_sleep_sec)
        raise KiwoomError(f"{self._cfg.retry_max}번 다시 시도했지만 실패: {last_reason}", api_id=api_id)

    def _on_rate_limited(self, api_id: str) -> None:
        """한도 오류(429·1700~1702). 최근 창 안에 adaptive_hits번 이상이면 간격을 늘린다."""
        c = self._cfg
        now = self._clock()
        self.rate_limited += 1
        self._ok_streak = 0
        self._limit_hits = [t for t in self._limit_hits if now - t <= c.adaptive_window_sec] + [now]
        if len(self._limit_hits) >= c.adaptive_hits and self.interval < c.adaptive_max_sec:
            old = self.interval
            self.interval = min(c.adaptive_max_sec, round(self.interval * c.adaptive_factor, 3))
            self.max_interval_seen = max(self.max_interval_seen, self.interval)
            self._limit_hits = [now]          # 늘린 뒤에는 다시 창을 셈
            log.warning("[%s] 호출 한도 오류가 이어져 간격 %.3f → %.3f초", api_id, old, self.interval)

    def _on_ok(self) -> None:
        c = self._cfg
        if self.interval <= c.min_interval_sec:
            return
        self._ok_streak += 1
        if self._ok_streak >= c.adaptive_recover_calls:
            self._ok_streak = 0
            old = self.interval
            self.interval = max(c.min_interval_sec, round(self.interval - c.adaptive_recover_step, 3))
            log.info("호출 한도 오류 없이 %d번: 간격 %.3f → %.3f초", c.adaptive_recover_calls, old, self.interval)

    def _interpret(self, api_id: str, resp: httpx.Response) -> _Response | str:
        """성공이면 _Response, 다시 시도할 오류면 사유 문자열, 아니면 예외."""
        if resp.status_code == 429:
            return "HTTP 429"
        try:
            data = resp.json()
        except ValueError:
            if resp.status_code == 401 and api_id != TOKEN_API_ID:
                raise _AuthFailed("HTTP 401") from None
            raise KiwoomError("응답이 JSON이 아닙니다.", api_id=api_id, status=resp.status_code) from None
        if not isinstance(data, dict):
            raise KiwoomError("응답 형식이 객체가 아닙니다.", api_id=api_id, status=resp.status_code)

        raw_code = data.get("return_code", 0)
        try:
            code = int(raw_code)
        except (TypeError, ValueError):
            raise KiwoomError(f"return_code 해석 불가: {raw_code!r}", api_id=api_id) from None
        msg = str(data.get("return_msg") or "").strip()

        if api_id != TOKEN_API_ID and (resp.status_code == 401 or (code != 0 and self.is_auth_error(code, msg))):
            raise _AuthFailed(f"return_code {code} {msg}".strip())
        if code in self._cfg.retry_return_codes:
            return f"return_code {code} {msg}".strip()
        if code != 0:
            raise KiwoomError(msg or "오류 응답", api_id=api_id, return_code=code, status=resp.status_code)
        if resp.status_code >= 400:
            raise KiwoomError(msg or "HTTP 오류", api_id=api_id, status=resp.status_code)
        return _Response(
            body=data,
            cont_yn=resp.headers.get("cont-yn", "").strip(),
            next_key=resp.headers.get("next-key", "").strip(),
        )
