"""DART 클라이언트·API·corpCode — 가짜 응답(httpx.MockTransport)."""

from __future__ import annotations

import io
import os
import time
import zipfile
from collections import deque
from datetime import date

import httpx
import pytest

from goldkey.config import DartConfig, DartKey
from goldkey.dart import api
from goldkey.dart.client import DartAuthError, DartClient, DartError, DartLimitReached
from goldkey.dart.corpcode import ZIP_NAME, load_corp_codes, parse_corp_zip
from goldkey.logic import finance as fin
from tests.conftest import FakeTime, load_fixture

KEY = "K" * 40


class FakeDart:
    def __init__(self) -> None:
        self.queue: deque = deque()
        self.requests: list[httpx.Request] = []

    def add(self, body=None, *, status=200, content: bytes | None = None, exc: Exception | None = None):
        self.queue.append((body, status, content, exc))

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if not self.queue:
            raise AssertionError(f"준비되지 않은 호출: {request.url.path}")
        body, status, content, exc = self.queue.popleft()
        if exc is not None:
            raise exc
        if content is not None:
            return httpx.Response(status, content=content, headers={"content-type": "application/x-msdownload"})
        return httpx.Response(status, json=body)


@pytest.fixture
def fake():
    return FakeDart()


def make(fake, fake_time, *, usage=None, **cfg):
    return DartClient(DartKey(KEY), DartConfig(**cfg), usage=usage, transport=httpx.MockTransport(fake.handler),
                      clock=fake_time.monotonic, sleep=fake_time.sleep, today=lambda: date(2026, 12, 8))


async def test_multi_accounts_parses_and_links_by_stock_code(fake, fake_time):
    fake.add(load_fixture("dart_multi_acnt"))
    async with make(fake, fake_time) as c:
        rows = await api.multi_accounts(c, ["00126380", "99999999"], "2025", "11011")
    req = fake.requests[0]
    assert req.url.path == "/api/fnlttMultiAcnt.json"
    assert req.url.params["corp_code"] == "00126380,99999999" and req.url.params["reprt_code"] == "11011"
    assert req.url.params["crtfc_key"] == KEY
    reps = {r.code: r for r in fin.build_reports(rows)}
    s = reps["005930"]
    assert (s.op_income, s.op_income_prev, s.fs_div_op) == (43_601_051_000_000, 32_725_961_000_000, "CFS")
    assert (s.total_equity, s.capital_stock) == (436_320_337_000_000, 897_514_000_000)
    assert s.rcept_no == "20260310002820" and s.period_end == date(2025, 12, 31)
    x = reps["900001"]
    assert x.fs_div_op == "OFS" and x.op_income == -500_000_000 and x.op_income_prev == -300_000_000


async def test_multi_accounts_max_100(fake, fake_time):
    async with make(fake, fake_time) as c:
        with pytest.raises(ValueError):
            await api.multi_accounts(c, [f"{i:08d}" for i in range(101)], "2025", "11011")


async def test_audit_rows(fake, fake_time):
    fake.add(load_fixture("dart_audit"))
    async with make(fake, fake_time) as c:
        rows = await api.audit_rows(c, "00126380", "2025")
    a = fin.combine_audit("005930", "2025", rows)
    assert a.opinion == "적정" and a.auditor == "삼정회계법인" and a.rcept_no == "20260310002820"


async def test_no_data_013_is_empty(fake, fake_time):
    fake.add({"status": "013", "message": "조회된 데이타가 없습니다."})
    async with make(fake, fake_time) as c:
        assert await api.audit_rows(c, "00000001", "2025") == []


async def test_interval(fake, fake_time):
    for _ in range(3):
        fake.add({"status": "013", "message": "없음"})
    async with make(fake, fake_time, min_interval_sec=0.2) as c:
        for _ in range(3):
            await c.get("x.json", {})
    assert fake_time.sleeps == pytest.approx([0.2, 0.2])


async def test_retry_on_5xx_transport_and_800(fake, fake_time):
    fake.add({}, status=503)
    fake.add(exc=httpx.ConnectError("boom"))
    fake.add({"status": "800", "message": "점검"})
    fake.add({"status": "000", "message": "정상", "list": [{"a": 1}]})
    async with make(fake, fake_time, retry_max=3, retry_sleep_sec=2) as c:
        assert await c.get("x.json", {}) == [{"a": 1}]
    assert fake_time.sleeps.count(2) == 3


async def test_retry_gives_up(fake, fake_time):
    for _ in range(4):
        fake.add({}, status=500)
    async with make(fake, fake_time, retry_max=3) as c:
        with pytest.raises(DartError, match="3번 다시 시도"):
            await c.get("x.json", {})
    assert len(fake.requests) == 4


async def test_status_020_stops(fake, fake_time):
    fake.add({"status": "020", "message": "요청 제한을 초과하였습니다."})
    async with make(fake, fake_time) as c:
        with pytest.raises(DartLimitReached):
            await c.get("x.json", {})
    assert len(fake.requests) == 1


@pytest.mark.parametrize("code", ["010", "011", "012", "901"])
async def test_auth_codes(fake, fake_time, code):
    fake.add({"status": code, "message": "키 오류"})
    async with make(fake, fake_time) as c:
        with pytest.raises(DartAuthError):
            await c.get("x.json", {})


async def test_daily_half_limit_stops_before_sending(fake, fake_time):
    counts = {"n": 9_999}

    def usage(_d):
        counts["n"] += 1
        return counts["n"]

    fake.add({"status": "013", "message": "없음"})
    async with make(fake, fake_time, usage=usage, daily_limit=20000, stop_ratio=0.5) as c:
        await c.get("x.json", {})                      # 10,000번째는 보냄
        with pytest.raises(DartLimitReached, match="10000"):
            await c.get("x.json", {})                  # 10,001번째는 안 보냄
    assert len(fake.requests) == 1


def corp_zip(entries) -> bytes:
    xml = "<?xml version='1.0' encoding='UTF-8'?><result>" + "".join(
        f"<list><corp_code>{cc}</corp_code><corp_name>{nm}</corp_name><corp_eng_name>x</corp_eng_name>"
        f"<stock_code>{sc}</stock_code><modify_date>20261201</modify_date></list>" for cc, nm, sc in entries
    ) + "</result>"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("CORPCODE.xml", xml.encode("utf-8"))
    return buf.getvalue()


def test_parse_corp_zip_listed_only():
    data = corp_zip([("00126380", "삼성전자", "005930"), ("00000001", "비상장", " ")])
    [e] = parse_corp_zip(data)
    assert (e.corp_code, e.stock_code, e.corp_name, e.modify_date) == ("00126380", "005930", "삼성전자", "20261201")


async def test_corp_code_cached_for_7_days(fake, fake_time, tmp_path):
    fake.add(content=corp_zip([("00126380", "삼성전자", "005930")]))
    async with make(fake, fake_time) as c:
        e1, dl1 = await load_corp_codes(c, refresh_days=7, dir_=tmp_path)
        e2, dl2 = await load_corp_codes(c, refresh_days=7, dir_=tmp_path)      # 파일이 새것이라 호출 없음
        assert (dl1, dl2) == (True, False) and e1 == e2
        assert len(fake.requests) == 1 and fake.requests[0].url.path == "/api/corpCode.xml"
        old = time.time() - 8 * 86400
        os.utime(tmp_path / ZIP_NAME, (old, old))
        fake.add(content=corp_zip([("00126380", "삼성전자", "005930"), ("00164779", "SK하이닉스", "000660")]))
        e3, dl3 = await load_corp_codes(c, refresh_days=7, dir_=tmp_path)
    assert dl3 and len(e3) == 2


async def test_corp_code_error_message(fake, fake_time, tmp_path):
    fake.add(content="<?xml version='1.0'?><result><status>010</status><message>등록되지 않은 키입니다.</message>"
             "</result>".encode())
    async with make(fake, fake_time) as c:
        with pytest.raises(DartAuthError):
            await load_corp_codes(c, refresh_days=7, dir_=tmp_path)
    assert not (tmp_path / ZIP_NAME).exists()
