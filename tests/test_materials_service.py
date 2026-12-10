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


async def test_startup_summary_once_then_live_alerts_once(store):
    fake = FakeDart()
    fake.set_list("Y", [item("20261210800001", title="무상증자결정")])
    svc, alerts, clock = make(store, fake, now=datetime(2026, 12, 10, 8, 10, tzinfo=KST))
    await svc.startup()
    assert alerts == [("장 마감 뒤 중요 공시 1건", "가 무상증자결정", "disc_overnight_hold")]   # 개별 대신 요약 1번
    assert svc.disc_status.startswith("공시 08:10 (시작 때 수집 1건)")
    assert store.disclosures(codes=["000001"])[0]["important"] == 1
    alerts.clear()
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


def test_reclassify_rebuilds_only_unnotified_alerts(store):
    """--reclassify: 알림이 나간 alerts는 그대로, 안 나간 것은 새 분류로 중요 판정·코멘트를 다시(none이면 지움),
    alerts가 없던 공시가 재료 분류가 되면 새로 만든다(알림 없음)."""
    from goldkey.jobs.disclosures import reclassify

    def disc(no, code, title, cat, rule, status=False):
        return {"rcept_no": no, "corp_code": "1", "code": code, "corp_name": "가", "corp_cls": "Y", "report_nm": title,
                "rcept_dt": "2026-12-10", "flr_nm": "", "rm": "", "first_seen_at": "2026-12-10T10:00:00+09:00",
                "seen_src": "live", "category": cat, "rule": rule, "status": status}
    store.add_disclosures([
        disc("A", "000001", "주요사항보고서(자기주식처분결정)(자회사의 주요경영사항)", "bad", "자기주식 처분"),
        disc("B", "000001", "주요사항보고서(전환사채권발행결정)(자회사의 주요경영사항)", "bad", "전환사채 발행"),
        disc("C", "000001", "주권매매거래정지 (주식의 병합, 분할 등 전자등록 변경, 말소)", "bad", "상태 공시", True),
        disc("D", "000001", "주요사항보고서(회생절차개시신청)", "none", ""),
        disc("E", "000002", "기타경영사항(자율공시) (재산보전처분 및 포괄금지명령 신청에 대한 결정)", "hold", "기타 경영사항"),
        disc("F", "000002", "무상증자결정", "hold", "무상증자")])
    for no, code, kind, reasons, notified in (("A", "000001", "bad", ["visible"], True),
                                              ("B", "000001", "bad", ["visible"], False),
                                              ("C", "000001", "status", ["visible", "status"], False),
                                              ("E", "000002", "hold", ["visible", "status"], False),
                                              ("F", "000002", "hold", ["visible"], False)):
        store.save_alert(no, code, kind=kind, important=True, reasons=reasons, comment="옛 코멘트",
                         notified=notified, muted=False)
    changed, alerts = reclassify(store, Config(), since=datetime(2026, 12, 10).date(),
                                 now=datetime(2026, 12, 10, 19, 40, tzinfo=KST))
    assert sum(changed.values()) == 5                                      # F는 분류 그대로
    assert alerts == {"알림 나감 → 그대로": 1, "다시 만듦": 2, "none이 되어 지움": 1, "새로 만듦": 1}
    a = store.alert_row("A")
    assert (a["kind"], a["comment"], a["notified"]) == ("bad", "옛 코멘트", 1)           # 나간 알림은 기록 그대로
    b = store.alert_row("B")
    assert (b["kind"], b["important"], b["reasons"], b["notified"]) == ("hold", 1, ["visible"], 0)
    assert b["comment"] != "옛 코멘트" and "과거 자료 없음" in b["comment"] and "주도" not in b["comment"]
    assert store.alert_row("C") is None                                     # 기술적 정지 → none → 지움
    d = store.alert_row("D")
    assert (d["kind"], d["important"], d["notified"]) == ("status", 0, 0)    # 보였는지 모름 → ①④ 없음
    e = store.alert_row("E")
    assert (e["kind"], e["reasons"]) == ("status", ["visible", "status"])    # 보이던 종목 → ①④ 이어받음
    assert store.alert_row("F")["comment"] == "옛 코멘트"                    # 분류가 안 바뀐 공시는 손대지 않음


async def test_startup_fills_alerts_for_night_saved_disclosures_after_context_ready(store):
    """밤 job disclosures가 먼저 저장한 공시(alerts 없음)도 앱 시작 때 문맥이 준비된 뒤 판정·코멘트, 요약 알림 1번."""
    from goldkey.app import materials as mm

    def disc(no, code, title, cat, rule, dt="2026-12-09", seen="2026-12-09T20:35:00+09:00", src="night"):
        return {"rcept_no": no, "corp_code": "1", "code": code, "corp_name": {"000001": "가", "000002": "나"}[code],
                "corp_cls": "Y", "report_nm": title, "rcept_dt": dt, "flr_nm": "", "rm": "",
                "first_seen_at": seen, "seen_src": src, "category": cat, "rule": rule}
    store.add_disclosures([
        disc("N1", "000001", "단일판매ㆍ공급계약체결", "good", "공급계약 체결"),
        disc("N2", "000001", "감자결정", "bad", "감자"),
        disc("N3", "000002", "특허권취득", "good", "특허 취득"),                         # 안 보이는 종목 → 중요 아님
        disc("N4", "000001", "임원ㆍ주요주주특정증권등소유상황보고서", "none", "결과·상황·변동 보고"),
        disc("OLD", "000001", "무상증자결정", "hold", "무상증자", seen="2026-12-09T14:00:00+09:00", src="live"),  # 기간 전
        disc("DONE", "000001", "주식소각결정", "good", "주식 소각", seen="2026-12-09T16:00:00+09:00", src="live")])
    store.save_alert("DONE", "000001", kind="good", important=True, reasons=["visible"], comment="어제 앱",
                     notified=True, muted=False)

    class SlowCtx(Ctx):
        def __init__(self):
            super().__init__()
            self.calls = 0

        def context_ready(self):
            self.calls += 1
            return self.calls >= 3

    alerts = []
    ctx = SlowCtx()
    now = datetime(2026, 12, 10, 8, 12, tzinfo=KST)
    svc = MaterialService(store, Config(), dart=None, news=None, ctx=ctx, alert=lambda *a: alerts.append(a),
                          now=lambda: now)
    slept = []

    async def fast_sleep(sec):
        slept.append(sec)
    orig = mm.asyncio.sleep
    mm.asyncio.sleep = fast_sleep
    try:
        await svc.startup()
    finally:
        mm.asyncio.sleep = orig
    assert ctx.calls >= 3 and slept                                          # 문맥 준비를 기다림
    assert alerts == [("장 마감 뒤 중요 공시 2건", "가 감자결정, 가 단일판매ㆍ공급계약체결", "disc_overnight_bad")]
    rows = {r["rcept_no"]: r for r in store.disclosures(since=datetime(2026, 12, 9).date())}
    assert rows["N1"]["important"] == 1 and rows["N2"]["important"] == 1 and rows["N3"]["important"] == 0
    assert rows["N1"]["comment"] and rows["N4"]["alert_kind"] is None and rows["OLD"]["alert_kind"] is None
    assert rows["DONE"]["comment"] == "어제 앱"                                # 이미 있던 기록은 그대로
    assert store.alert_row("N1")["notified"] == 1 and store.alert_row("N3")["notified"] == 0
    alerts.clear()
    await svc.startup()                                                       # 다시 켜도 요약은 또 안 남
    assert alerts == []


def test_summary_caps_at_five_and_respects_hours(store):
    from goldkey.logic.material import Importance
    alerts = []
    clock = {"now": datetime(2026, 12, 10, 8, 30, tzinfo=KST)}
    svc = MaterialService(store, Config(), dart=None, news=None, ctx=Ctx(), alert=lambda *a: alerts.append(a),
                          now=lambda: clock["now"])
    rows = [({"rcept_no": f"R{i}", "code": "000001", "corp_name": f"종목{i}", "report_nm": "특허권취득",
              "first_seen_at": f"2026-12-09T2{i}:00:00+09:00"}, Importance(True, "good", ("visible",), False))
            for i in range(7)]
    assert svc.summarize(rows)
    title, body, kind = alerts[0]
    assert title == "장 마감 뒤 중요 공시 7건" and body.count("특허권취득") == 5 and body.endswith("외 2건")
    assert kind == "disc_overnight_good"
    clock["now"] = datetime(2026, 12, 10, 17, 0, tzinfo=KST)                  # alert.hours 밖: 요약 없음
    alerts.clear()
    assert not svc.summarize(rows) and alerts == []
