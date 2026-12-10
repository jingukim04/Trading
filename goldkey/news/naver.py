"""네이버 뉴스 검색(종목명, 최신순). 제목·링크·시각만 저장하고 21일 뒤 지운다. 요약·가공(AI 포함)은 하지 않는다.

공급자(config news.provider):
- apihub(기본): NAVER Cloud API HUB `GET https://naverapihub.apigw.ntruss.com/search/v1/news`,
  헤더 X-NCP-APIGW-API-KEY-ID·X-NCP-APIGW-API-KEY(ncloud 공식 문서 2026-11-24판 확인). query(필수), display 1~100,
  start 1~1000, sort sim/date. 응답 items[title, originallink, link, description, pubDate 'Thu, 11 Jun 2026 18:34:00 +0900'].
  오류: 400 SE01~SE06, 404 SE05, 500 SE99, 게이트웨이 401(인증)·403·429(호출 한도). 검색 API 하루 25,000회.
- developers: 네이버 개발자센터 `GET https://openapi.naver.com/v1/search/news.json`, 헤더 X-Naver-Client-Id·
  X-Naver-Client-Secret(문서를 자동으로 읽지 못해 미확인, scripts/check_naver.py 실제 응답으로 확인).
키는 .env NAVER_CLIENT_ID·NAVER_CLIENT_SECRET(두 공급자 같은 이름). 비어 있으면 뉴스 기능은 꺼진다.

제목의 <b> 강조 태그는 떼고 HTML 엔티티(&quot; 등)는 글자로 바꿔 '그대로' 보여 준다. 제목에 종목명이 없는 기사는 버린다.
하루 호출 수는 api_usage('naver')에 세고 news.stop_at(23,000)에 닿으면 그날 멈춘다. 429도 그날 멈춤.
"""

from __future__ import annotations

import asyncio
import html
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime
from email.utils import parsedate_to_datetime

import httpx

from goldkey.clock import KST
from goldkey.config import NaverKey, NewsConfig
from goldkey.logging_setup import redact

log = logging.getLogger("goldkey.naver")

ENDPOINTS = {
    "apihub": ("https://naverapihub.apigw.ntruss.com/search/v1/news", "X-NCP-APIGW-API-KEY-ID", "X-NCP-APIGW-API-KEY"),
    "developers": ("https://openapi.naver.com/v1/search/news.json", "X-Naver-Client-Id", "X-Naver-Client-Secret"),
}
_TAG = re.compile(r"<[^>]+>")


class NaverError(Exception):
    def __init__(self, message: str) -> None:
        super().__init__(redact(f"[네이버] {message}"))


class NaverStopped(NaverError):
    """그날 멈춤(한도·429·인증 오류)."""


@dataclass(frozen=True)
class NewsItem:
    title: str
    link: str
    pub_at: str | None          # KST ISO


def clean_title(t: str) -> str:
    """<b> 태그를 떼고 엔티티를 글자로(내용은 바꾸지 않음)."""
    return html.unescape(_TAG.sub("", t or "")).strip()


def parse_pub(s: str | None) -> str | None:
    if not s:
        return None
    try:
        return parsedate_to_datetime(s).astimezone(KST).isoformat(timespec="seconds")
    except (TypeError, ValueError):
        return None


def title_has_name(title: str, name: str) -> bool:
    return bool(name) and name.replace(" ", "") in title.replace(" ", "")


class NaverNews:
    def __init__(self, key: NaverKey, cfg: NewsConfig, *, usage: Callable[[date], int] | None = None,
                 transport: httpx.AsyncBaseTransport | None = None, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                 today: Callable[[], date] = lambda: datetime.now(KST).date()) -> None:
        self._key, self.cfg = key, cfg
        self._usage, self._clock, self._sleep, self._today = usage, clock, sleep, today
        self._http = httpx.AsyncClient(transport=transport, timeout=cfg.timeout_sec)
        self._lock = asyncio.Lock()
        self._last: float | None = None
        self.stopped_day: date | None = None
        self.stopped_why = ""
        self.request_count = 0

    async def aclose(self) -> None:
        await self._http.aclose()

    @property
    def stopped(self) -> bool:
        return self.stopped_day == self._today()

    def _stop(self, why: str) -> NaverStopped:
        self.stopped_day, self.stopped_why = self._today(), why
        log.warning("네이버 뉴스 오늘 멈춤: %s", why)
        return NaverStopped(why)

    async def search(self, query: str) -> list[NewsItem]:
        if self.stopped:
            raise NaverStopped(self.stopped_why)
        url, h_id, h_secret = ENDPOINTS[self.cfg.provider]
        params = {"query": query, "display": str(self.cfg.display), "start": "1", "sort": "date"}
        headers = {h_id: self._key.client_id, h_secret: self._key.client_secret}
        last = ""
        for attempt in range(1, self.cfg.retry_max + 2):
            async with self._lock:
                if self._last is not None:
                    wait = self._last + self.cfg.min_interval_sec - self._clock()
                    if wait > 0:
                        await self._sleep(wait)
                self._last = self._clock()
            if self._usage is not None:
                n = self._usage(self._today())
                if n > self.cfg.stop_at:
                    raise self._stop(f"오늘 호출 {n - 1}회로 멈춤선 {self.cfg.stop_at}회에 닿음")
            self.request_count += 1
            try:
                resp = await self._http.get(url, params=params, headers=headers)
            except httpx.TransportError as exc:
                last = f"연결 오류 {type(exc).__name__}"
            else:
                if resp.status_code == 200:
                    return self._items(resp)
                if resp.status_code == 429:
                    raise self._stop("호출 한도 초과(429)")
                if resp.status_code in (401, 403):
                    raise self._stop(f"인증 오류(HTTP {resp.status_code}) — .env NAVER_CLIENT_ID·SECRET·news.provider 확인")
                if resp.status_code < 500:
                    raise NaverError(f"HTTP {resp.status_code} {resp.text[:200]}")
                last = f"HTTP {resp.status_code}"
            if attempt <= self.cfg.retry_max:
                await self._sleep(self.cfg.retry_sleep_sec)
        raise NaverError(f"{self.cfg.retry_max}번 다시 시도했지만 실패: {last}")

    @staticmethod
    def _items(resp: httpx.Response) -> list[NewsItem]:
        try:
            data = resp.json()
        except ValueError:
            raise NaverError("응답이 JSON이 아닙니다") from None
        out = []
        for it in data.get("items") or []:
            link = (it.get("link") or it.get("originallink") or "").strip()
            if link:
                out.append(NewsItem(clean_title(it.get("title", "")), link, parse_pub(it.get("pubDate"))))
        return out


async def fetch_for(news: NaverNews, store, code: str, name: str) -> int:
    """종목명으로 검색해 제목에 종목명이 든 기사만 저장. 새로 저장한 수."""
    items = [i for i in await news.search(name) if title_has_name(i.title, name)]
    return store.add_news(code, [(i.title, i.link, i.pub_at) for i in items])
