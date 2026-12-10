"""앱 재료 작업(MaterialService): 시작 수집은 알림 없음, 60초 조회 새 중요 공시는 한 번만 알림, 뉴스 캐시."""

from __future__ import annotations

from datetime import datetime

import httpx
import pytest

from goldkey.app.materials import MaterialService, StockContext
from goldkey.clock import KST
from goldkey.config import Config, DartConfig, DartKey, NaverKey, NewsConfig
from goldkey.dart.client import DartClient
from goldkey.db.store import Store, StockRow
from goldkey.news.naver import NaverNews
from tests.conftest import FakeTime
from tests.test_disclosure import FakeDart, item


class Ctx:
    def __init__(self):
        self.visible = {"000001"}

    def material_context(self, code):
        return StockContext(name="가", price=10000, change_rate=5.0, value_krw=10_000_000_000,
                            visible=code in self.visible, top=False, theme="비료", theme_leading=True)

    def visible_codes(self):
        return sorted(self.visible)


@pytest.fixture
def store():
    s = Store(":memory:")
    s.upsert_stocks([StockRow("000001", "가", "KOSPI", "0", "common", list_count=1_000_000),
                     StockRow("000002", "나", "KOSDAQ", "10", "common", list_count=1_000_000)])
    yield s
    s.close()


def make(store, fake, *, now, news=None, cfg=None):
    from dataclasses import replace
    cfg = cfg or Config()
    cfg = replace(cfg, material=replace(cfg.material, corp_cls=("Y",)))
    ft = FakeTime()
    dart = DartClient(DartKey("K" * 40), DartConfig(), transport=httpx.MockTransport(fake.handler),
                      clock=ft.monotonic, sleep=ft.sleep) if fake else None
    alerts = []
    clock = {"now": now}
    svc = MaterialService(store, cfg, dart=dart, news=news, ctx=Ctx(), alert=lambda *a: alerts.append(a),
                          now=lambda: clock["now"])
    return svc, alerts, clock


async def test_startup_records_without_alert_then_live_alerts_once(store):
    fake = FakeDart()
    fake.set_list("Y", [item("20261210800001", title="무상증자결정")])
    svc, alerts, clock = make(store, fake, now=datetime(2026, 12, 10, 8, 10, tzinfo=KST))
    await svc.startup()
    assert alerts == [] and svc.disc_status.startswith("공시 08:10 (시작 때 수집 1건)")
    assert store.disclosures(codes=["000001"])[0]["important"] == 1          # 기록은 함(중요, 알림 안 함)
    assert svc.marks["000001"].has_material
    fake.set_list("Y", [item("20261210800002", title="단일판매ㆍ공급계약체결"),
                        item("20261210800003", code="000002", title="특허권취득"),
                        item("20261210800004", title="[기재정정]무상증자결정"),
                        item("20261210800001", title="무상증자결정")])
    fake.docs["20261210800002"] = b"PK"
    clock["now"] = datetime(2026, 12, 10, 9, 30, tzinfo=KST)
    await svc.poll_disclosures()
    assert [a[0] for a in alerts] == ["[호재] 가"] and alerts[0][2] == "disc_good"   # 나(안 보이는 종목)·정정은 조용히
    assert "단일판매ㆍ공급계약체결" in alerts[0][1] and "테마 비료 (주도)" in alerts[0][1]
    await svc.poll_disclosures()
    assert len(alerts) == 1                                                   # 같은 공시는 한 번만
    rows = {r["rcept_no"]: r for r in store.disclosures(codes=["000001", "000002"])}
    assert rows["20261210800003"]["important"] == 0 and rows["20261210800003"]["comment"]
    assert rows["20261210800004"]["important"] == 1


async def test_outside_hours_records_only(store):
    fake = FakeDart()
    svc, alerts, clock = make(store, fake, now=datetime(2026, 12, 10, 17, 0, tzinfo=KST))
    fake.set_list("Y", [item("20261210800009", title="주권매매거래정지")])
    await svc.poll_disclosures()
    assert alerts == [] and store.disclosures(codes=["000001"])[0]["alert_kind"] == "status"


async def test_no_keys_statuses(store):
    svc, alerts, _ = make(store, None, now=datetime(2026, 12, 10, 9, 0, tzinfo=KST))
    await svc.startup()
    await svc.poll_disclosures()
    assert svc.disc_status == "공시: 키 없음" and svc.news_status == "뉴스: 키 없음"
    assert await svc.poll_news(["000001"]) == 0


async def test_news_cache_and_title_filter(store):
    calls = []

    def handler(req):
        calls.append(req.url.params["query"])
        return httpx.Response(200, json={"items": [
            {"title": "<b>가</b> 수주", "link": "http://n/1", "pubDate": "Thu, 10 Dec 2026 09:00:00 +0900"},
            {"title": "다른 회사", "link": "http://n/2", "pubDate": "Thu, 10 Dec 2026 09:00:00 +0900"}]})
    ft = FakeTime()
    news = NaverNews(NaverKey("i", "s"), NewsConfig(), transport=httpx.MockTransport(handler), clock=ft.monotonic,
                     sleep=ft.sleep)
    svc, _, clock = make(store, None, now=datetime(2026, 12, 10, 9, 0, tzinfo=KST), news=news)
    assert await svc.poll_news(["000001"]) == 1
    assert await svc.poll_news(["000001"]) == 0 and calls == ["가"]              # 5분 캐시
    clock["now"] = datetime(2026, 12, 10, 9, 6, tzinfo=KST)
    await svc.poll_news(["000001"])
    assert calls == ["가", "가"] and svc.news_status.startswith("뉴스 09:06")
    assert [n["title"] for n in store.news_for(["000001"])] == ["가 수주"]
