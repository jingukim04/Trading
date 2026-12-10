from datetime import date

import pytest

from goldkey.db.store import Store, StockRow


@pytest.fixture
def store():
    s = Store(":memory:")
    s.upsert_stocks([StockRow("000001", "가", "KOSPI", "0", "common"), StockRow("000009", "리츠", "KOSPI", "6", "reit")])
    yield s
    s.close()


def row(no, code="000001", cls="Y", dt="2026-12-10", seen="2026-12-10T09:00:00+09:00", **kw):
    return {"rcept_no": no, "corp_code": "c", "code": code, "corp_name": "가", "corp_cls": cls,
            "report_nm": "단일판매ㆍ공급계약체결", "rcept_dt": dt, "flr_nm": "가", "rm": "유",
            "first_seen_at": seen, "seen_src": "live", **kw}


def test_disclosures_first_seen_kept_and_universe_flag(store):
    assert store.add_disclosures([row("1"), row("2", code="000009"), row("3", code="")]) == ["1", "2", "3"]
    assert store.add_disclosures([row("1", seen="2026-12-10T10:00:00+09:00")]) == []
    d = {r["rcept_no"]: r for r in store.disclosures(day=date(2026, 12, 10))}
    assert d["1"]["first_seen_at"].startswith("2026-12-10T09:00") and d["1"]["in_universe"] == 1
    assert d["2"]["in_universe"] == 0 and d["3"]["in_universe"] == 0
    assert [r["rcept_no"] for r in store.disclosures(day=date(2026, 12, 10), universe_only=True)] == ["1"]
    assert store.disclosure_count(date(2026, 12, 10), "Y") == 3 and store.disclosure_count(date(2026, 12, 10), "K") == 0


def test_class_detail_and_alerts(store):
    store.add_disclosures([row("1")])
    store.set_disclosure_class("1", category="good", rule="공급계약 체결", correction=False, status=False,
                               periodic=False, detail={"amount": 100})
    assert store.save_alert("1", "000001", kind="good", important=True, reasons=["visible"], comment="a\nb",
                            notified=True, muted=False)
    assert not store.save_alert("1", "000001", kind="good", important=True, reasons=[], comment="", notified=True,
                                muted=False)
    r = store.disclosures(codes=["000001"])[0]
    assert r["category"] == "good" and r["detail"] == {"amount": 100} and r["important"] == 1
    assert r["reasons"] == ["visible"] and r["comment"] == "a\nb"
    assert store.rule_events("공급계약 체결", date(2026, 12, 11))[0]["code"] == "000001"
    assert store.rule_events("공급계약 체결", date(2026, 12, 10)) == []


def test_finance_queue(store):
    store.queue_finance("000001", "1", "사업보고서")
    store.queue_finance("000001", "2", "분기보고서")
    assert store.queued_finance() == ["000001"]
    store.mark_finance_done(["000001"])
    assert store.queued_finance() == []


def test_news_unique_counts_and_purge(store):
    assert store.add_news("000001", [("가 수주", "http://a", "2026-12-10T09:00:00+09:00"),
                                     ("가 공시", "http://b", None)], fetched_at="2026-11-01T00:00:00+09:00") == 2
    assert store.add_news("000001", [("가 수주", "http://a", "2026-12-10T09:00:00+09:00")]) == 0
    assert store.news_counts("2026-12-09T15:30:00+09:00") == {"000001": 1}
    assert len(store.news_for(["000001"])) == 2
    assert store.purge_news("2026-11-19T00:00:00+09:00") == 2 and store.news_for(["000001"]) == []
