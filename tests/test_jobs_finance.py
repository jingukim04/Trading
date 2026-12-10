"""`job finance` — 가짜 DART 서버로 수집·판정·보고서."""

from __future__ import annotations

import csv
import json
from datetime import date, datetime

import httpx
import pytest

from goldkey.config import Config, DartConfig, DartKey
from goldkey.dart.client import DartClient
from goldkey.db.store import Store, StockRow
from goldkey.jobs import finance as job
from goldkey.kiwoom.auth import KST
from tests.conftest import FakeTime
from tests.test_dart_client import corp_zip

NOW = datetime(2026, 12, 8, 22, 0, tzinfo=KST)
QUIET = lambda _m: None  # noqa: E731        # 화요일 밤 → 적용 거래일 12/9


def acct(sc, fs, sj, nm, amt, prev, year, reprt, rcept, end):
    dt = f"{end} 현재" if sj == "BS" else f"{end[:4]}.01.01 ~ {end}"
    return {"rcept_no": rcept, "reprt_code": reprt, "bsns_year": year, "stock_code": sc, "fs_div": fs, "sj_div": sj,
            "account_nm": nm, "thstrm_dt": dt, "thstrm_amount": amt, "frmtrm_amount": prev, "currency": "KRW"}


def annual_rows(sc, op, prev, eq, cap, rcept, year="2025"):
    end = f"{year}.12.31"
    return [acct(sc, "CFS", "IS", "영업이익", op, prev, year, "11011", rcept, end),
            acct(sc, "CFS", "BS", "자본총계", eq, eq, year, "11011", rcept, end),
            acct(sc, "CFS", "BS", "자본금", cap, cap, year, "11011", rcept, end)]


class Server:
    """경로·입력값으로 응답을 고른다."""

    def __init__(self, annual: dict[str, list], audits: dict[str, dict]):
        self.annual = annual          # bsns_year → 행 목록
        self.audits = audits          # corp_code → 의견 문자열/강조사항
        self.paths: list[str] = []
        self.audit_calls: list[str] = []

    def handler(self, req: httpx.Request) -> httpx.Response:
        self.paths.append(req.url.path)
        p = req.url.params
        if req.url.path.endswith("corpCode.xml"):
            return httpx.Response(200, content=corp_zip([("C0000001", "가", "000001"), ("C0000002", "나", "000002"),
                                                         ("C0000003", "다", "000003")]))
        if req.url.path.endswith("fnlttMultiAcnt.json"):
            rows = self.annual.get(p["bsns_year"], []) if p["reprt_code"] == "11011" else []
            return httpx.Response(200, json={"status": "000", "message": "정상", "list": rows} if rows
                                  else {"status": "013", "message": "없음"})
        if req.url.path.endswith("accnutAdtorNmNdAdtOpinion.json"):
            cc = p["corp_code"]
            self.audit_calls.append(cc)
            op, emphs = self.audits.get(cc, (None, ""))
            if op is None:
                return httpx.Response(200, json={"status": "013", "message": "없음"})
            return httpx.Response(200, json={"status": "000", "message": "정상", "list": [
                {"rcept_no": "X", "bsns_year": "제10기(당기)", "adtor": "가나", "adt_opinion": op,
                 "emphs_matter": emphs}]})
        raise AssertionError(req.url.path)


@pytest.fixture
def store():
    s = Store(":memory:")
    s.upsert_stocks([StockRow("000001", "가", "KOSPI", "0", "common"),
                     StockRow("000002", "나", "KOSDAQ", "10", "common", is_managed=True),
                     StockRow("000003", "다", "KOSDAQ", "10", "common"),
                     StockRow("000004", "외국", "KOSDAQ", "10", "common")])   # corp_code 없음
    yield s
    s.close()


def dart_for(server, ft=None):
    ft = ft or FakeTime()
    return DartClient(DartKey("k" * 40), DartConfig(min_interval_sec=0.2), transport=httpx.MockTransport(server.handler),
                      clock=ft.monotonic, sleep=ft.sleep, today=lambda: NOW.date())


def make_server(rcept1="R1"):
    return Server(
        annual={"2025": annual_rows("000001", "-5", "-7", "100", "50", rcept1)
                + annual_rows("000002", "10", "10", "100", "50", "R2")
                + annual_rows("000003", "10", "10", "40", "50", "R3")},
        audits={"C0000001": ("적정의견", "해당사항 없음"), "C0000002": ("적정의견", "계속기업 불확실성"),
                "C0000003": ("한정의견", "")})


async def test_collect_and_screen(store, tmp_path):
    srv = make_server()
    async with dart_for(srv) as d:
        res = await job.run_finance(d, store, Config(), now=NOW, dart_dir=tmp_path, report_path=tmp_path / "r.csv",
                                    progress=QUIET)
    # 주요계정 9종 × 1묶음 + corpCode 1 + 감사의견 3
    assert srv.paths.count("/api/fnlttMultiAcnt.json") == 9
    assert sorted(srv.audit_calls) == ["C0000001", "C0000002", "C0000003"]
    assert res.calls == 13 and res.trade_dt == date(2026, 12, 9)
    by = {s.code: s for s in res.screens}
    assert by["000001"].fails == ("op_loss_2y",)
    assert by["000002"].fails == ("managed",) and by["000002"].warnings == ("going_concern",)
    assert set(by["000003"].fails) == {"capital_impair", "audit"}
    assert by["000004"].status == "unknown" and by["000004"].passed
    tdt, saved = store.finance_screen()
    assert tdt == date(2026, 12, 9) and saved["000003"]["reasons"]["capital"]["ratio"] == 0.2
    assert "000004" not in store.finance_fail_texts()       # 확인 불가는 탈락 아님
    assert "자본잠식 20.0%" in store.finance_fail_texts()["000003"]
    rows = list(csv.DictReader((tmp_path / "r.csv").open(encoding="utf-8-sig")))
    assert rows[0].keys() >= {"code", "status", "fails", "op_income1", "impair_ratio", "audit_opinion",
                              "going_concern", "reason_text", "turnaround", "interim_report", "interim_period_end",
                              "interim_op_income_cum", "interim_fs", "note"}
    r2 = next(r for r in rows if r["code"] == "000002")
    assert r2["going_concern"] == "1" and r2["managed"] == "1"
    lines = job.summary_lines(res)
    assert "통과 0 · 탈락 3 · 재무 확인 불가(통과) 1" in lines[0]


async def test_audit_only_for_new_annual_report(store, tmp_path):
    async with dart_for(make_server()) as d:
        await job.run_finance(d, store, Config(), now=NOW, dart_dir=tmp_path, report_path=None, progress=QUIET)
    srv = make_server(rcept1="R1-new")          # 000001만 새 사업보고서
    async with dart_for(srv) as d:
        res = await job.run_finance(d, store, Config(), now=NOW, dart_dir=tmp_path, report_path=None, progress=QUIET)
    assert srv.audit_calls == ["C0000001"] and res.audit_targets == 1
    assert "/api/corpCode.xml" not in srv.paths            # 7일 안이라 저장본


async def test_no_audit_data_not_refetched(store, tmp_path):
    srv = make_server()
    srv.audits.pop("C0000003")                  # 013
    async with dart_for(srv) as d:
        res = await job.run_finance(d, store, Config(), now=NOW, dart_dir=tmp_path, report_path=None, progress=QUIET)
    sc3 = {s.code: s for s in res.screens}["000003"]
    assert sc3.unknowns == () and sc3.reasons()["audit"] is None and sc3.reasons()["note"] == "감사의견 자료 없음"
    srv2 = make_server()
    async with dart_for(srv2) as d:
        await job.run_finance(d, store, Config(), now=NOW, dart_dir=tmp_path, report_path=None, progress=QUIET)
    assert srv2.audit_calls == []


async def test_screen_only_makes_no_calls(store, tmp_path):
    async with dart_for(make_server()) as d:
        await job.run_finance(d, store, Config(), now=NOW, dart_dir=tmp_path, report_path=None, progress=QUIET)
    morning = datetime(2026, 12, 9, 8, 10, tzinfo=KST)
    res = await job.run_finance(None, store, Config(), now=morning, screen_only=True, report_path=None, progress=QUIET)
    assert res.calls == 0 and res.trade_dt == date(2026, 12, 9) and res.counts == {"fail": 3, "unknown": 1}


async def test_codes_keeps_other_rows(store, tmp_path):
    async with dart_for(make_server()) as d:
        await job.run_finance(d, store, Config(), now=NOW, dart_dir=tmp_path, report_path=None, progress=QUIET)
    res = await job.run_finance(None, store, Config(), now=NOW, codes=["000001"], screen_only=True, report_path=None,
                                progress=QUIET)
    assert res.targets == 1
    _, saved = store.finance_screen()
    assert len(saved) == 4


async def test_limit_hit_keeps_partial(store, tmp_path):
    n = {"v": 0}

    def usage(_d):
        n["v"] += 1
        return n["v"]

    srv = make_server()
    ft = FakeTime()
    d = DartClient(DartKey("k" * 40), DartConfig(daily_limit=10, stop_ratio=1.0), usage=usage,
                   transport=httpx.MockTransport(srv.handler), clock=ft.monotonic, sleep=ft.sleep,
                   today=lambda: NOW.date())
    res = await job.run_finance(d, store, Config(), now=NOW, dart_dir=tmp_path, report_path=None, progress=QUIET)
    await d.aclose()
    assert res.limit_hit and len(srv.paths) == 10
    assert res.screens       # 받은 것까지로 판정은 함
    assert json.dumps(res.screens[0].reasons(), ensure_ascii=False)


def test_finance_queued_runs_only_queued_codes_and_marks_done(tmp_path, monkeypatch, capsys):
    """정기공시를 본 종목만 job finance --queued로 다시 받고, 성공하면 대기에서 뺀다."""
    from dataclasses import replace

    import goldkey.__main__ as entry
    import goldkey.jobs.finance as jf
    from goldkey.config import Config, DartKey
    from goldkey.db.store import Store

    cfg = replace(Config(), db_path=tmp_path / "m.db")
    monkeypatch.setattr(entry, "load_config", lambda: cfg)
    assert entry.main(["job", "finance", "--queued"]) == 0
    assert "대기 종목 없음" in capsys.readouterr().out
    with Store.open(cfg) as s:
        s.queue_finance("005930", "1", "분기보고서")
    seen = {}

    async def fake_run(dart, store, cfg, *, now, codes=None, screen_only=False, full_audit=False):
        seen["codes"] = codes
        return jf.FinanceResult()

    class FakeDart:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return None

    monkeypatch.setattr(jf, "run_finance", fake_run)
    monkeypatch.setattr("goldkey.dart.DartClient", FakeDart)
    monkeypatch.setattr("goldkey.config.load_dart_key", lambda: DartKey("K" * 40))
    monkeypatch.setattr(jf, "write_report", lambda *a, **k: None)
    assert entry.main(["job", "finance", "--queued"]) == 0
    assert seen["codes"] == ["005930"]
    with Store.open(cfg) as s:
        assert s.queued_finance() == []
