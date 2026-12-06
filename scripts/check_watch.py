"""ka10095(지정종목 정보)에 종목코드를 '|'로 몇 개까지 묶을 수 있는지 확인한다. (설계서 7장 1번)

실행:  uv run python scripts/check_watch.py
       uv run python scripts/check_watch.py --exchange SOR

거래대금 상위(코스피·코스닥)에서 종목코드를 모은 뒤 묶음 크기를 늘려 가며 부르고,
요청한 종목 수와 돌아온 종목 수, 오류 코드를 표로 보여 준다.
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from _common import make_client, rpad, setup_logging, top_codes
from goldkey.config import ConfigError
from goldkey.kiwoom import KiwoomError
from goldkey.kiwoom.parse import base_code

SIZES = (1, 2, 5, 10, 15, 20, 30, 40, 50, 70, 100, 150, 200)


async def main(exchange: str | None) -> int:
    async with make_client(exchange) as client:
        codes = await top_codes(client, max(SIZES), markets=("001", "101"), max_pages=5)
        print(f"\n거래소 구분 {client.exchange}, 시험용 종목 {len(codes)}개 확보 (ka10032 코스피·코스닥)")
        print(f"{rpad('요청', 5)}  {rpad('응답', 5)}  {rpad('빠짐', 5)}  {rpad('쪽', 3)}  {rpad('입력길이', 8)}  결과")

        best_ok = 0
        fails = 0
        for n in SIZES:
            if n > len(codes):
                print(f"{n:>5}  (시험용 종목이 {len(codes)}개뿐이라 건너뜀)")
                continue
            batch = codes[:n]
            stk_cd = "|".join(client.stock_code(c) for c in batch)
            try:
                pages = await client.call("ka10095", {"stk_cd": stk_cd}, max_pages=5)
            except KiwoomError as exc:
                fails += 1
                print(f"{n:>5}  {'-':>5}  {'-':>5}  {'-':>3}  {len(stk_cd):>8}  오류: {exc}")
                if fails >= 2:
                    break
                continue
            got = {base_code(r.get("stk_cd")) for p in pages for r in (p.get("atn_stk_infr") or []) if isinstance(r, dict)}
            missing = [c for c in batch if c not in got]
            ok = not missing
            if ok:
                best_ok = n
                fails = 0
            else:
                fails += 1
            note = "정상" if ok else f"빠진 종목 예: {', '.join(missing[:5])}"
            print(f"{n:>5}  {len(got):>5}  {len(missing):>5}  {len(pages):>3}  {len(stk_cd):>8}  {note}")
            if fails >= 2:
                break

    print(f"\n결론: 빠짐 없이 받은 최대 묶음 = {best_ok}개 (시험한 크기: {', '.join(map(str, SIZES))})")
    if best_ok < 10:
        print("→ 10개 미만: 설계서 5장 대안 적용(pool.max 150, pool_poll_sec 120, nightly.daily_source daily_chart)")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--exchange", choices=["KRX", "SOR"])
    args = parser.parse_args()
    setup_logging()
    try:
        sys.exit(asyncio.run(main(args.exchange)))
    except (ConfigError, KiwoomError) as exc:
        print(f"실패: {exc}", file=sys.stderr)
        sys.exit(1)
