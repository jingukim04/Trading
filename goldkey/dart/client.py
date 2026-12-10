"""DART OpenAPI 공통 클라이언트(opendart.fss.or.kr). 모든 DART 호출은 get()·get_bytes()를 지나간다.

- 호출 사이 최소 간격(config dart.min_interval_sec)
- 연결 오류·HTTP 5xx·status 800(점검)·900(정의되지 않은 오류)이면 retry_sleep_sec 쉬고 최대 retry_max번 다시
- status 013(조회된 데이터 없음)은 빈 결과, 020(요청 제한 초과)은 바로 멈춤, 010/011/012/901(키·IP)은 DartAuthError
- 보내기 전에 api_usage(오늘, 'dart')를 1 올리고, 그날 수가 daily_limit × stop_ratio에 닿으면 DartLimitReached

인증키(crtfc_key)는 URL 쿼리에 들어가므로 예외 메시지는 모두 redact()를 지나고, httpx 예외는 종류 이름만 남긴다.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import date, datetime
from typing import Any

import httpx

from goldkey.clock import KST
from goldkey.config import DartConfig, DartKey
from goldkey.logging_setup import redact

log = logging.getLogger("goldkey.dart")

OK = "000"
NO_DATA = "013"
LIMIT = "020"
AUTH_CODES = ("010", "011", "012", "901")
RETRY_CODES = ("800", "900")


class DartError(Exception):
    def __init__(self, message: str, *, api: str = "", status: str | None = None) -> None:
        self.api = api
        self.status = status
        parts = [f"[DART {api}]" if api else "[DART]", message]
        if status:
            parts.append(f"(status={status})")
        super().__init__(redact(" ".join(parts)))


class DartAuthError(DartError):
    """키가 없거나 막힘(010/011/012/901)."""


class DartLimitReached(DartError):
    """하루 멈춤선(한도의 절반) 또는 status 020. 지금까지 받은 것은 저장하고 멈춘다."""


UsageFn = Callable[[date], int]       # 오늘 호출 수를 1 올리고 새 값을 돌려줌


class DartClient:
    def __init__(
        self,
        key: DartKey,
        config: DartConfig,
        *,
        usage: UsageFn | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        today: Callable[[], date] = lambda: datetime.now(KST).date(),
    ) -> None:
        self._key = key
        self._cfg = config
        self._usage = usage
        self._http = httpx.AsyncClient(base_url=config.base_url.rstrip("/") + "/", transport=transport,
                                       timeout=config.timeout_sec, follow_redirects=True)
        self._clock = clock
        self._sleep = sleep
        self._today = today
        self._lock = asyncio.Lock()
        self._last_sent: float | None = None
        self.request_count = 0

    async def __aenter__(self) -> DartClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._http.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    # ----- 공개 -----
    async def get(self, api: str, params: dict[str, str]) -> list[dict[str, Any]]:
        """JSON API(예: 'fnlttMultiAcnt.json')를 부르고 list를 돌려준다. 013이면 []."""
        data = await self.get_json(api, params)
        rows = data.get("list") or []
        return [r for r in rows if isinstance(r, dict)]

    async def get_json(self, api: str, params: dict[str, str]) -> dict[str, Any]:
        """JSON 응답 전체(list.json의 total_count·total_page 등). 013이면 {'status': '013', 'list': []}."""
        resp = await self._send(api, params)
        try:
            data = resp.json()
        except ValueError:
            raise DartError("응답이 JSON이 아닙니다.", api=api) from None
        status = str(data.get("status", ""))
        msg = str(data.get("message", "")).strip()
        if status == NO_DATA:
            return {"status": NO_DATA, "list": [], "total_count": 0, "total_page": 0}
        if status != OK:
            self._raise_status(api, status, msg)
        return data

    async def get_bytes(self, api: str, params: dict[str, str] | None = None) -> bytes:
        """파일 API(corpCode.xml·document.xml → ZIP). 오류면 DART가 XML/JSON 메시지를 주므로 status를 읽어 예외."""
        resp = await self._send(api, params or {})
        body = resp.content
        if body[:2] == b"PK":
            return body
        text = body[:2000].decode("utf-8", "replace")
        import re
        m = re.search(r"<status>(\d+)</status>|\"status\"\s*:\s*\"(\d+)\"", text)
        status = (m.group(1) or m.group(2)) if m else ""
        msg_m = re.search(r"<message>(.*?)</message>|\"message\"\s*:\s*\"(.*?)\"", text)
        msg = ((msg_m.group(1) or msg_m.group(2)) if msg_m else "").strip()
        self._raise_status(api, status, msg or "ZIP 파일이 아닌 응답")
        raise AssertionError("unreachable")

    # ----- 내부 -----
    def _raise_status(self, api: str, status: str, msg: str) -> None:
        if status in AUTH_CODES:
            raise DartAuthError(msg or "인증키 오류", api=api, status=status)
        if status == LIMIT:
            raise DartLimitReached(msg or "요청 제한 초과", api=api, status=status)
        raise DartError(msg or "오류 응답", api=api, status=status)

    async def _throttle(self) -> None:
        async with self._lock:
            if self._last_sent is not None:
                wait = self._last_sent + self._cfg.min_interval_sec - self._clock()
                if wait > 0:
                    await self._sleep(wait)
            self._last_sent = self._clock()

    def _count(self, api: str) -> None:
        self.request_count += 1
        if self._usage is None:
            return
        n = self._usage(self._today())
        if n > self._cfg.stop_at:
            raise DartLimitReached(f"오늘 DART 호출 {n - 1}회로 멈춤선 {self._cfg.stop_at}회(한도 "
                                   f"{self._cfg.daily_limit}의 {self._cfg.stop_ratio:.0%})에 닿음", api=api)

    async def _send(self, api: str, params: dict[str, str]) -> httpx.Response:
        attempts = self._cfg.retry_max + 1
        last = ""
        for attempt in range(1, attempts + 1):
            await self._throttle()
            self._count(api)
            try:
                resp = await self._http.get(api, params={"crtfc_key": self._key.value, **params})
            except httpx.TransportError as exc:
                last = f"연결 오류 {type(exc).__name__}"
            else:
                if resp.status_code >= 500 or resp.status_code == 429:
                    last = f"HTTP {resp.status_code}"
                elif resp.status_code >= 400:
                    raise DartError(f"HTTP {resp.status_code}", api=api)
                else:
                    status = _peek_status(resp)
                    if status in RETRY_CODES:
                        last = f"status {status}"
                    else:
                        return resp
            if attempt < attempts:
                log.warning("[DART %s] %s → %.1f초 뒤 다시 시도 (%d/%d)", api, last, self._cfg.retry_sleep_sec,
                            attempt, self._cfg.retry_max)
                await self._sleep(self._cfg.retry_sleep_sec)
        raise DartError(f"{self._cfg.retry_max}번 다시 시도했지만 실패: {last}", api=api)


def _peek_status(resp: httpx.Response) -> str:
    ctype = resp.headers.get("content-type", "")
    if "json" not in ctype and not resp.content[:1] == b"{":
        return ""
    try:
        return str(resp.json().get("status", ""))
    except ValueError:
        return ""
