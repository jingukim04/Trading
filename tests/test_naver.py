"""네이버 뉴스 — 가짜 응답."""

from __future__ import annotations

from dataclasses import replace
from datetime import date

import httpx
import pytest

from goldkey.config import NaverKey, NewsConfig, load_naver_key
from goldkey.db.store import Store
from goldkey.news import naver
from tests.conftest import FakeTime


def body(*titles):
    return {"lastBuildDate": "Thu, 10 Dec 2026 10:00:00 +0900", "total": len(titles), "start": 1,
            "display": len(titles), "items": [
                {"title": t, "originallink": f"http://o/{i}", "link": f"http://n/{i}", "description": "요약 버림",
                 "pubDate": "Thu, 10 Dec 2026 09:3%d:00 +0900" % i} for i, t in enumerate(titles)]}


class Fake:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def handler(self, req):
        self.requests.append(req)
        status, js = self.responses.pop(0)
        return httpx.Response(status, json=js)


def client(fake, *, provider="apihub", usage=None, **kw):
    ft = FakeTime()
    cfg = replace(NewsConfig(provider=provider), **kw)
    return naver.NaverNews(NaverKey("ID-123", "SECRET-456"), cfg, usage=usage, transport=httpx.MockTransport(fake.handler),
                           clock=ft.monotonic, sleep=ft.sleep, today=lambda: date(2026, 12, 10))


def test_no_key_returns_none(tmp_path, monkeypatch):
    monkeypatch.delenv("NAVER_CLIENT_ID", raising=False)
    monkeypatch.delenv("NAVER_CLIENT_SECRET", raising=False)
    env = tmp_path / ".env"
    env.write_text("NAVER_CLIENT_ID=\nNAVER_CLIENT_SECRET=\n", encoding="utf-8")
    assert load_naver_key(env) is None
    assert "ID" not in repr(NaverKey("ID", "S"))


@pytest.mark.parametrize("provider, host, h_id", [
    ("apihub", "naverapihub.apigw.ntruss.com", "X-NCP-APIGW-API-KEY-ID"),
    ("developers", "openapi.naver.com", "X-Naver-Client-Id")])
async def test_provider_headers_and_params(provider, host, h_id):
    fake = Fake((200, body("<b>삼성전자</b>, &quot;HBM&quot; 수주")))
    n = client(fake, provider=provider)
    items = await n.search("삼성전자")
    req = fake.requests[0]
    assert req.url.host == host and req.headers[h_id] == "ID-123"
    assert req.url.params["sort"] == "date" and req.url.params["query"] == "삼성전자"
    assert items[0].title == '삼성전자, "HBM" 수주' and items[0].link == "http://n/0"
    assert items[0].pub_at == "2026-12-10T09:30:00+09:00"


async def test_title_filter_saves_only_name_in_title():
    fake = Fake((200, body("<b>대상</b> 신제품", "식품 업계 대상 조사", "다른 기사", "대상㈜ 공시")))
    s = Store(":memory:")
    n = await naver.fetch_for(client(fake), s, "001680", "대상")
    rows = s.news_for(["001680"])
    assert n == 3 and {r["title"] for r in rows} == {"대상 신제품", "식품 업계 대상 조사", "대상㈜ 공시"}
    assert set(rows[0]) == {"code", "title", "link", "pub_at", "fetched_at"}     # 요약(description)은 저장 안 함


async def test_stops_at_daily_limit():
    fake = Fake()
    counts = iter([23000, 23001])
    n = client(fake, usage=lambda d: next(counts))
    fake.responses.append((200, body("가")))
    await n.search("가")
    with pytest.raises(naver.NaverStopped):
        await n.search("가")
    assert n.stopped and len(fake.requests) == 1
    with pytest.raises(naver.NaverStopped):
        await n.search("가")                                   # 그날은 더 안 부름


async def test_429_and_auth_stop_for_the_day():
    n = client(Fake((429, {"errorCode": "429"})))
    with pytest.raises(naver.NaverStopped):
        await n.search("가")
    n2 = client(Fake((401, {"error": {"errorCode": "200"}})))
    with pytest.raises(naver.NaverStopped):
        await n2.search("가")
    assert "인증" in n2.stopped_why


async def test_retries_5xx():
    fake = Fake((500, {}), (200, body("가 나")))
    assert len(await client(fake).search("가")) == 1 and len(fake.requests) == 2


def test_purge_21_days():
    s = Store(":memory:")
    s.add_news("1", [("가", "http://a", None)], fetched_at="2026-11-18T20:30:00+09:00")
    s.add_news("1", [("가", "http://b", None)], fetched_at="2026-11-20T20:30:00+09:00")
    assert s.purge_news("2026-11-19T20:30:00+09:00") == 1 and len(s.news_for(["1"])) == 1
