"""check_*.py 공통: 설정·키 읽기, 클라이언트 만들기, 표 출력 도우미. 키·토큰은 출력하지 않는다."""

from __future__ import annotations

import logging
import unicodedata

from goldkey.config import load_config, load_kiwoom_credentials
from goldkey.kiwoom import KiwoomClient
from goldkey.kiwoom.rest import trade_value_top


def setup_logging() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)


def require_no_app() -> None:
    """WebSocket을 여는 스크립트 첫 줄에서 부른다. 주도센터 앱이 켜져 있으면 실행을 거부한다."""
    from goldkey.app.applock import app_running
    if app_running():
        print("주도센터 앱이 켜져 있어 실시간을 열 수 없습니다(앱이 실시간 연결의 주인). 앱을 끄고 다시 실행하세요.")
        raise SystemExit(2)


def make_client(exchange: str | None = None) -> KiwoomClient:
    cfg = load_config()
    return KiwoomClient(load_kiwoom_credentials(), cfg.kiwoom, exchange=(exchange or cfg.exchange).upper())


async def top_codes(client: KiwoomClient, n: int, markets: tuple[str, ...] = ("000",), max_pages: int = 1) -> list[str]:
    """거래대금 상위 종목코드를 중복 없이 n개까지 모은다."""
    codes: list[str] = []
    for market in markets:
        for row in await trade_value_top(client, market=market, max_pages=max_pages):  # type: ignore[arg-type]
            if row.code and row.code not in codes:
                codes.append(row.code)
    return codes[:n]


def width(s: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in s)


def lpad(s: object, w: int) -> str:
    s = str(s)
    return s + " " * max(0, w - width(s))


def rpad(s: object, w: int) -> str:
    s = str(s)
    return " " * max(0, w - width(s)) + s
