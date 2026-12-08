"""비밀값 가림: DART crtfc_key, 키움 appkey·secretkey·토큰이 예외·로그·출력에 나오지 않는다."""

from __future__ import annotations

import io
import logging
from datetime import date

import httpx
import pytest

from goldkey.config import DartConfig, DartKey, load_dart_key, load_kiwoom_credentials
from goldkey.dart.client import DartClient, DartError
from goldkey.kiwoom.errors import KiwoomError
from goldkey.logging_setup import RedactingFormatter, redact, register_secret
from tests.conftest import FakeTime

DKEY = "d" * 39 + "Z"


def test_redact_patterns():
    assert redact("GET https://x/api/a.json?crtfc_key=abc123&bsns_year=2025") == \
        "GET https://x/api/a.json?crtfc_key=***&bsns_year=2025"
    assert "s3cr3t" not in redact('{"appkey": "s3cr3t", "secretkey": "s3cr3t2", "token": "tok"}')
    assert redact("authorization: Bearer abc.def-ghi") == "authorization: Bearer ***"
    assert redact("appkey=AAA&secretkey=BBB") == "appkey=***&secretkey=***"


def test_registered_secret_masked_anywhere():
    register_secret("PLAIN-SECRET-VALUE-123")
    assert redact("oops PLAIN-SECRET-VALUE-123 leaked") == "oops *** leaked"


def test_dart_key_repr_hidden():
    k = DartKey(DKEY)
    assert DKEY not in repr(k) and DKEY not in str(k) and DKEY not in f"{k}"


def test_load_dart_key_registers(tmp_path, monkeypatch):
    monkeypatch.setenv("DART_API_KEY", DKEY)
    k = load_dart_key(tmp_path / "none.env")
    assert k.value == DKEY and redact(f"x {DKEY} y") == "x *** y"


def test_kiwoom_credentials_registered(tmp_path, monkeypatch):
    monkeypatch.setenv("KIWOOM_MODE", "real")
    monkeypatch.setenv("KIWOOM_APPKEY", "APPKEY-REAL-0001")
    monkeypatch.setenv("KIWOOM_SECRETKEY", "SECRET-REAL-0002")
    load_kiwoom_credentials(tmp_path / "none.env")
    assert redact("APPKEY-REAL-0001/SECRET-REAL-0002") == "***/***"


def test_errors_redact_messages():
    assert "abc" not in str(DartError("실패 https://x?crtfc_key=abc"))
    assert "tok" not in str(KiwoomError("server said Bearer tokvalue123"))


async def test_httpx_exception_from_dart_has_no_key():
    """연결 오류 예외 메시지에 URL(쿼리 포함)이 들어가도 DartError에는 키가 없다."""
    def handler(request):
        raise httpx.ConnectError(f"cannot reach {request.url}")
    ft = FakeTime()
    c = DartClient(DartKey(DKEY), DartConfig(retry_max=1), transport=httpx.MockTransport(handler),
                   clock=ft.monotonic, sleep=ft.sleep, today=lambda: date(2026, 12, 8))
    with pytest.raises(DartError) as ei:
        await c.get("x.json", {})
    await c.aclose()
    assert DKEY not in str(ei.value) and "crtfc_key" not in str(ei.value)


def test_formatter_masks_message_and_traceback():
    buf = io.StringIO()
    h = logging.StreamHandler(buf)
    h.setFormatter(RedactingFormatter("%(levelname)s %(message)s"))
    lg = logging.getLogger("test.redact")
    lg.addHandler(h)
    lg.propagate = False
    try:
        try:
            raise RuntimeError(f"GET https://opendart.fss.or.kr/api/a.json?crtfc_key={DKEY}&x=1")
        except RuntimeError:
            lg.exception("요청 실패 %s", f"crtfc_key={DKEY}")
        lg.warning("헤더 %s", {"authorization": "Bearer abcdefg12345"})
    finally:
        lg.removeHandler(h)
    out = buf.getvalue()
    assert DKEY not in out and "abcdefg12345" not in out
    assert "crtfc_key=***" in out and "Traceback" in out


def test_main_failure_output_is_redacted(capsys, monkeypatch):
    import goldkey.__main__ as m

    def boom():
        raise DartError(f"x crtfc_key={DKEY}")
    monkeypatch.setattr(m, "load_config", boom)
    assert m.main(["init-db"]) == 1
    err = capsys.readouterr().err
    assert DKEY not in err and "실패" in err
