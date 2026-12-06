"""ka10095 값에 애프터마켓 체결이 섞이는지 ka10081 일봉과 비교한다. (설계서 7장 2번)

실행:  uv run python scripts/check_aftermarket.py                 # 지난 금요일, 거래대금 상위 5종목, KRX·SOR 둘 다
       uv run python scripts/check_aftermarket.py --date 20261204 --codes 005930,000660

장이 끝난 뒤(20:00 이후나 주말)에 돌려야 그날 최종값끼리 비교된다.
ka10095의 체결시간(cntr_tm)이 15:30 이후면 시간외·애프터마켓 체결이 반영된 것이다.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import date, datetime, timedelta

from _common import lpad, make_client, rpad, setup_logging, top_codes
from goldkey.config import ConfigError
from goldkey.kiwoom import KiwoomError
from goldkey.kiwoom.auth import KST
from goldkey.kiwoom.rest import daily_bars, watch_info

FIELDS = ("open", "high", "low", "close", "volume", "value_krw")
LABELS = {"open": "시가", "high": "고가", "low": "저가", "close": "종가", "volume": "거래량", "value_krw": "거래대금(백만)"}


def last_friday(today: date) -> date:
    d = today - timedelta(days=1)
    while d.weekday() != 4:
        d -= timedelta(days=1)
    return d


def fmt(field: str, v: int | None) -> str:
    if v is None:
        return "-"
    return f"{v // 1_000_000:,}" if field == "value_krw" else f"{v:,}"


async def compare(exchange: str, target: date, codes: list[str] | None) -> int:
    diffs = 0
    async with make_client(exchange) as client:
        codes = codes or await top_codes(client, 5)
        watch = {r.code: r for r in await watch_info(client, codes)}
        print(f"\n===== 거래소 구분 {exchange} / 비교 날짜 {target:%Y-%m-%d} / 종목 {', '.join(codes)} =====")
        for code in codes:
            w = watch.get(code)
            bars = await daily_bars(client, code, base_dt=target, since=target, max_pages=1)
            bar = next((b for b in bars if b.date == target), None)
            name = w.name if w else code
            if w is None or bar is None:
                print(f"\n{code} {name}: 값 없음 (ka10095 {'있음' if w else '없음'}, ka10081 {'있음' if bar else '없음'})")
                continue
            print(f"\n{code} {name}  ka10095 일자 {w.date} 체결시간 {w.time} (현재가 {w.price:,}, 종가 {fmt('close', w.close)})")
            if w.date != target:
                print(f"  주의: ka10095 일자({w.date})가 비교 날짜와 다릅니다. 장 마감 후 같은 날짜로 다시 확인 필요.")
            print(f"  {lpad('항목', 14)}  {rpad('ka10095', 16)}  {rpad('ka10081', 16)}  차이")
            for f in FIELDS:
                a = w.price if f == "close" and w.close is None else getattr(w, f)
                b = getattr(bar, f)
                same = a == b
                diffs += 0 if same else 1
                gap = "" if same or a is None or b is None else (
                    f"{(a - b) // 1_000_000:+,}" if f == "value_krw" else f"{a - b:+,}")
                print(f"  {lpad(LABELS[f], 14)}  {rpad(fmt(f, a), 16)}  {rpad(fmt(f, b), 16)}  {'같음' if same else '다름 ' + gap}")
            if w.price is not None and w.close is not None and w.price != w.close:
                print(f"  참고: ka10095 현재가({w.price:,})와 종가({w.close:,})가 다릅니다.")
    return diffs


async def main(args: argparse.Namespace) -> int:
    target = (datetime.strptime(args.date, "%Y%m%d").date() if args.date
              else last_friday(datetime.now(KST).date()))
    codes = [c.strip() for c in args.codes.split(",")] if args.codes else None
    exchanges = ["KRX", "SOR"] if args.exchange == "both" else [args.exchange]
    total = {ex: await compare(ex, target, codes) for ex in exchanges}
    print("\n결론: " + ", ".join(f"{ex} 다른 값 {n}개" for ex, n in total.items()))
    print("→ 다른 값이 있으면 15:40 마감 때 정규장 값을 저장하거나 nightly.daily_source를 daily_chart로 (설계서 7장 2번)")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--date", help="YYYYMMDD, 기본 지난 금요일")
    parser.add_argument("--codes", help="쉼표로 구분한 종목코드, 기본 거래대금 상위 5")
    parser.add_argument("--exchange", choices=["KRX", "SOR", "both"], default="both")
    args = parser.parse_args()
    setup_logging()
    try:
        sys.exit(asyncio.run(main(args)))
    except (ConfigError, KiwoomError) as exc:
        print(f"실패: {exc}", file=sys.stderr)
        sys.exit(1)
