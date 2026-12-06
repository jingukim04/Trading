"""키움 연결 확인: 거래대금 상위 10종목과 등락률 상위 테마 5개를 출력한다.

실행:  uv run python scripts/check_kiwoom.py
       uv run python scripts/check_kiwoom.py --exchange SOR   (통합 시세로 비교)

출력을 영웅문 화면(거래대금 상위, 테마)과 비교한다. 키·토큰은 출력하지 않는다.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import unicodedata

from goldkey.config import ConfigError, load_config, load_kiwoom_credentials
from goldkey.kiwoom import KiwoomClient, KiwoomError
from goldkey.kiwoom.rest import theme_groups, trade_value_top


def _width(s: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in s)


def _pad(s: str, width: int) -> str:
    """한글 폭을 2칸으로 계산해 왼쪽 정렬."""
    return s + " " * max(0, width - _width(s))


def _rpad(s: str, width: int) -> str:
    """한글 폭을 2칸으로 계산해 오른쪽 정렬."""
    return " " * max(0, width - _width(s)) + s


def _rate(x: float | None) -> str:
    return "-" if x is None else f"{x:+.2f}%"


async def main(exchange: str | None) -> int:
    cfg = load_config()
    ex = (exchange or cfg.exchange).upper()
    creds = load_kiwoom_credentials()

    async with KiwoomClient(creds, cfg.kiwoom, exchange=ex) as client:
        rows = await trade_value_top(client, market="000", include_managed=False)
        groups = await theme_groups(client, query_type="0", days=1, sort="3")
        calls = client.request_count

    print(f"\n[거래대금 상위 10종목]  거래소 구분: {ex} (ka10032, 전체 시장, 관리종목 제외)")
    print(f"{_rpad('순위', 4)}  {_pad('코드', 6)}  {_pad('종목명', 20)}  {_rpad('현재가', 10)}  {_rpad('등락률', 8)}  {_rpad('거래대금(억)', 12)}")
    for r in rows[:10]:
        value_eok = "-" if r.value_krw is None else f"{r.value_krw / 100_000_000:,.0f}"
        cur = "-" if r.price is None else f"{r.price:,}"
        print(f"{r.rank or 0:>4}  {r.code:<6}  {_pad(r.name, 20)}  {cur:>10}  {_rate(r.change_rate):>8}  {value_eok:>12}")

    top = sorted((g for g in groups if g.change_rate is not None), key=lambda g: g.change_rate, reverse=True)[:5]
    print(f"\n[등락률 상위 테마 5개]  (ka90001, 받은 테마 {len(groups)}개 중 등락률 순)")
    print(f"{_pad('테마명', 28)}  {_rpad('등락률', 8)}  {_rpad('상승/종목수', 11)}  주요종목")
    for g in top:
        updown = f"{g.rising_count or 0}/{g.stock_count or 0}"
        print(f"{_pad(g.name, 28)}  {_rate(g.change_rate):>8}  {updown:>11}  {g.main_stock}")

    print(f"\n키움 호출 {calls}회 (토큰 발급 포함)")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--exchange", choices=["KRX", "SOR"], help="config.yaml의 exchange 대신 쓸 값")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        sys.exit(asyncio.run(main(args.exchange)))
    except (ConfigError, KiwoomError) as exc:
        print(f"실패: {exc}", file=sys.stderr)
        sys.exit(1)
