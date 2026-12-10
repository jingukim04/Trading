"""DART 공시 수집(list.json 쪽 넘김·first_seen_at·universe)과 상세 숫자 — 가짜 응답."""

from __future__ import annotations

import io
import zipfile
from datetime import date, datetime

import httpx
import pytest

from goldkey.clock import KST
from goldkey.config import Config, DartConfig, DartKey
from goldkey.dart import disclosure as ds
from goldkey.dart.client import DartClient
from goldkey.db.store import Store, StockRow
from tests.conftest import FIXTURES, FakeTime

DAY = date(2026, 12, 10)


def item(no, code="000001", title="단일판매ㆍ공급계약체결", cls="Y", dt="20261210", corp="00000001"):
    return {"corp_cls": cls, "corp_name": "가", "corp_code": corp, "stock_code": code, "report_nm": title,
            "rcept_no": no, "flr_nm": "가", "rcept_dt": dt, "rm": "유"}


class FakeDart:
    """경로·쪽 번호로 답한다. list.json은 pages[(corp_cls, page_no)]."""

    def __init__(self) -> None:
        self.pages: dict[tuple[str, int], tuple[list[dict], int]] = {}
        self.detail: dict[str, list[dict]] = {}
        self.docs: dict[str, bytes] = {}
        self.requests: list[httpx.Request] = []

    def set_list(self, cls: str, rows: list[dict], per_page: int = 100) -> None:
        total = len(rows)
        pages = max(1, -(-total // per_page))
        for p in range(1, pages + 1):
            self.pages[(cls, p)] = (rows[(p - 1) * per_page:p * per_page], total)

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path.rsplit("/", 1)[-1]
        q = request.url.params
        if path == "list.json":
            rows, total = self.pages.get((q["corp_cls"], int(q["page_no"])), ([], 0))
            if not total:
                return httpx.Response(200, json={"status": "013", "message": "없음"})
            tp = max(p for c, p in self.pages if c == q["corp_cls"])
            return httpx.Response(200, json={"status": "000", "message": "정상", "page_no": int(q["page_no"]),
                                             "page_count": 100, "total_count": total, "total_page": tp, "list": rows})
        if path == "document.xml":
            return httpx.Response(200, content=self.docs[q["rcept_no"]],
                                  headers={"content-type": "application/x-msdownload"})
        rows = self.detail.get(path, [])
        if not rows:
            return httpx.Response(200, json={"status": "013", "message": "없음"})
        return httpx.Response(200, json={"status": "000", "message": "정상", "list": rows})

    def calls(self, name: str) -> list[httpx.Request]:
        return [r for r in self.requests if r.url.path.endswith(name)]


@pytest.fixture
def fake():
    return FakeDart()


@pytest.fixture
def store():
    s = Store(":memory:")
    s.upsert_stocks([StockRow("000001", "가", "KOSPI", "0", "common"), StockRow("000002", "나", "KOSDAQ", "10", "common")])
    yield s
    s.close()


def collector(fake, store, *, now=datetime(2026, 12, 10, 10, 0, tzinfo=KST), cfg=None, corp_cls=("Y",)):
    from dataclasses import replace
    ft = FakeTime()
    cfg = cfg or Config()
    cfg = replace(cfg, material=replace(cfg.material, corp_cls=corp_cls))
    dart = DartClient(DartKey("K" * 40), DartConfig(min_interval_sec=0.2), transport=httpx.MockTransport(fake.handler),
                      clock=ft.monotonic, sleep=ft.sleep)
    clock = {"now": now}
    return ds.Collector(dart, store, cfg, now=lambda: clock["now"]), clock


def nos(n, start=0, prefix="2026121080"):
    return [f"{prefix}{i:04d}" for i in range(start + n - 1, start - 1, -1)]   # 최신(큰 번호)이 앞


async def test_live_pages_until_new_count_found(fake, store):
    rows = [item(no, code="999999") for no in nos(150)]                 # universe 밖도 저장
    fake.set_list("Y", rows)
    c, _ = collector(fake, store)
    res = await c.collect_live(DAY)
    assert len(res.new) == 150 and res.pages == 2 and res.expected_new == {"Y": 150} and not res.missing
    assert store.disclosure_count(DAY, "Y") == 150


async def test_live_stops_at_first_page_when_new_count_found(fake, store):
    rows = [item(no, code="999999") for no in nos(150)]
    fake.set_list("Y", rows[50:])                                       # 처음 100건을 미리 봄
    c, clock = collector(fake, store)
    await c.collect_live(DAY)
    fake.requests.clear()
    fake.set_list("Y", rows)                                            # 새 50건이 1쪽 앞에
    clock["now"] = datetime(2026, 12, 10, 10, 1, tzinfo=KST)
    res = await c.collect_live(DAY)
    assert len(res.new) == 50 and res.pages == 1 and res.expected_new == {"Y": 50}


async def test_live_finds_late_rows_on_later_page(fake, store):
    """한 쪽 순서가 rcept_no 순이 아니어서 새 공시가 뒤쪽에 섞여도 새 건수만큼 찾을 때까지 넘긴다."""
    old = [item(no, code="999999") for no in nos(150)]
    fake.set_list("Y", old)
    c, _ = collector(fake, store)
    await c.collect_live(DAY)
    late = item("20261210000001", code="999999")                         # 금감원 공시가 늦게 보임(2쪽 끝)
    fake.set_list("Y", old + [late])
    res = await c.collect_live(DAY)
    assert [r["rcept_no"] for r in res.new] == ["20261210000001"] and res.pages == 2


async def test_live_page_limit_reports_missing(fake, store):
    from dataclasses import replace
    fake.set_list("Y", [item(no, code="999999") for no in nos(250)])
    cfg = Config()
    c, _ = collector(fake, store, cfg=replace(cfg, material=replace(cfg.material, max_pages_live=2)))
    res = await c.collect_live(DAY)
    assert len(res.new) == 200 and res.missing == {"Y": 50}


async def test_first_seen_kept_and_sources(fake, store):
    fake.set_list("Y", [item("20261210800001")])
    c, clock = collector(fake, store, now=datetime(2026, 12, 10, 8, 10, tzinfo=KST))
    fake.docs["20261210800001"] = b"PK"                                  # 상세 실패해도 저장은 됨
    await c.collect_all(date(2026, 12, 9), DAY, "startup")
    clock["now"] = datetime(2026, 12, 10, 9, 0, tzinfo=KST)
    await c.collect_live(DAY)
    r = store.disclosures(day=DAY)[0]
    assert r["first_seen_at"] == "2026-12-10T08:10:00+09:00" and r["seen_src"] == "startup"


def zip_doc(name: str, data: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(name, data)
    return buf.getvalue()


async def test_contract_detail_from_document(fake, store):
    fake.set_list("Y", [item("20261210900644"), item("20261210900645", code="999999")])
    fake.docs["20261210900644"] = zip_doc("20261210900644.xml", (FIXTURES / "dart_contract_doc.xml").read_bytes())
    c, _ = collector(fake, store)
    res = await c.collect_live(DAY)
    assert res.details == 1 and len(fake.calls("document.xml")) == 1      # universe 밖은 상세를 안 읽음
    d = store.disclosures(codes=["000001"])[0]["detail"]
    assert d == {"amount": 6077007638, "recent_sales": 35654027534, "sales_pct": 17.04,
                 "party": "농협경제지주 주식회사", "start": "2026-02-13", "end": "2026-12-10"}


async def test_rights_offering_detail_splits_category(fake, store):
    fake.set_list("Y", [item("20261210000755", title="[기재정정]주요사항보고서(유상증자결정)"),
                        item("20261210000756", code="000002", title="주요사항보고서(유상증자결정)")])
    # 정정공시는 최초접수일 기준이라 rcept_no가 다른 원 공시 줄만 온다(2026-12-10 MSDI 실측) → 가장 최근 줄
    fake.detail["piicDecsn.json"] = [{"rcept_no": "20261209000141", "ic_mthn": "제3자배정증자",
                                      "nstk_ostk_cnt": "877,192", "bfic_tisstk_ostk": "20,215,767",
                                      "fdpp_op": "1,999,997,760", "fdpp_etc": "-"}]
    c, _ = collector(fake, store)
    await c.collect_live(DAY)
    r = {x["rcept_no"]: x for x in store.disclosures(day=DAY)}
    assert r["20261210000755"]["category"] == "hold" and r["20261210000755"]["rule"] == "유상증자 제3자배정"
    assert r["20261210000755"]["correction"] == 1
    assert r["20261210000755"]["detail"]["shares"] == 877192 and r["20261210000755"]["detail"]["ratio_pct"] == 4.3
    call = fake.calls("piicDecsn.json")[0].url.params
    assert call["bgn_de"] == "20251210" and call["end_de"] == "20261210"


async def test_cb_and_buyback_detail(fake, store):
    fake.set_list("Y", [item("20261210000721", title="주요사항보고서(전환사채권발행결정)"),
                        item("20261210000109", code="000002", title="주요사항보고서(자기주식취득결정)")])
    fake.detail["cvbdIsDecsn.json"] = [{"rcept_no": "20261210000721", "bd_fta": "70,000,000,000", "cv_prc": "5,460",
                                        "cvisstk_tisstk_vs": "7.19", "bdis_mthn": "사모",
                                        "act_mktprcfl_cvprc_lwtrsprc": "-"}]
    fake.detail["tsstkAqDecsn.json"] = [{"rcept_no": "20261210000109", "aqpln_prc_ostk": "1,390,000,000",
                                         "aqpln_stk_ostk": "100,000", "aq_mth": "유가증권시장을 통한 직접 취득",
                                         "aqexpd_bgd": "2026년 12월 11일", "aqexpd_edd": "2027년 03월 10일"}]
    c, _ = collector(fake, store)
    await c.collect_live(DAY)
    r = {x["rcept_no"]: x["detail"] for x in store.disclosures(day=DAY)}
    assert r["20261210000721"]["amount"] == 70_000_000_000 and r["20261210000721"]["price"] == 5460
    assert r["20261210000721"]["shares_pct"] == 7.19 and r["20261210000721"]["refix_floor"] is None
    assert r["20261210000109"]["amount"] == 1_390_000_000 and "직접 취득" in r["20261210000109"]["method"]


async def test_periodic_report_queues_finance(fake, store):
    fake.set_list("Y", [item("20261210000001", title="분기보고서 (2026.09)"),
                        item("20261210000002", code="999999", title="사업보고서 (2025.12)")])
    c, _ = collector(fake, store)
    res = await c.collect_all(DAY, DAY, "night")
    assert res.queued == ["000001"] and store.queued_finance() == ["000001"]


async def test_no_data_is_empty(fake, store):
    c, _ = collector(fake, store)
    res = await c.collect_live(DAY)
    assert res.new == [] and res.expected_new == {"Y": 0}


def test_contract_parser_legacy_label_and_correction_table():
    doc = """<table><tr><td>정정항목</td><td>정정전</td><td>정정후</td></tr>
    <tr><td>계약금액 총액(원)</td><td>1</td><td>2</td></tr></table>
    <table><tr><td>1. 판매ㆍ공급계약 내용</td><td>장비</td></tr>
    <tr><td>2. 계약내역</td><td>계약금액(원)</td><td>5,000,000,000</td></tr>
    <tr><td>최근 매출액(원)</td><td>20,000,000,000</td></tr>
    <tr><td>3. 계약상대방</td><td>에이</td></tr>
    <tr><td>- 최근 매출액(원)</td><td>-</td></tr></table>"""
    got = ds.parse_contract_doc(doc)
    assert got == {"amount": 5_000_000_000, "recent_sales": 20_000_000_000, "party": "에이", "sales_pct": 25.0}


def test_viewer_url():
    assert ds.viewer_url("20261210000001") == "https://dart.fss.or.kr/dsaf001/main.do?rcpNo=20261210000001"


async def test_job_disclosures_collects_purges_news_and_reclassifies(fake, store):
    from dataclasses import replace

    from goldkey.jobs.disclosures import reclassify, run_disclosures, summary_lines
    from goldkey.logic.material import Rule
    fake.set_list("Y", [item("20261210800001", title="무상증자결정"), item("20261210800002", title="사업보고서 (2025.12)"),
                        item("20261210800003", code="999999", title="특허권취득")])
    store.add_news("000001", [("가", "http://old", None)], fetched_at="2026-11-18T00:00:00+09:00")
    store.add_news("000001", [("가", "http://new", None)], fetched_at="2026-12-01T00:00:00+09:00")
    c, _ = collector(fake, store, now=datetime(2026, 12, 10, 20, 35, tzinfo=KST))
    r = await run_disclosures(c.dart, store, c.cfg, day=DAY, src="night", now=c.now)
    assert len(r.collect.new) == 3 and r.total_day == 2 and r.by_category == {"hold": 1, "none": 1}
    assert r.news_purged == 1 and store.queued_finance() == ["000001"]
    assert store.disclosures(day=DAY)[0]["seen_src"] == "night"
    assert "정기공시" in "\n".join(summary_lines(r, {"000001": "가"}))
    cfg = replace(c.cfg, material=replace(c.cfg.material, rules=(Rule("무상 호재", "good", ("무상증자결정",)),)))
    changed, _ = reclassify(store, cfg, since=DAY)
    assert changed["hold→good"] == 1
    assert {x["rcept_no"]: x["category"] for x in store.disclosures(day=DAY)}["20261210800001"] == "good"
