"""저장된 일봉·월봉으로 2년 최고가(M2)와 상장 이후 최고가를 출력한다. 영웅문 차트와 비교용.

실행:  uv run python scripts/check_highs.py                   # 삼성전자, SK하이닉스, 현대차
       uv run python scripts/check_highs.py 005930 035420

먼저 백필로 해당 종목을 받아 두어야 한다:
       uv run python -m goldkey job backfill --codes 005930,000660,005380

가격은 수정주가 기준이다(액면분할 전 가격도 분할 후 기준으로 바뀌어 있다). 영웅문도 수정주가로 놓고 비교한다.
"""

from __future__ import annotations

import argparse
import sys

from goldkey.config import load_config
from goldkey.db.store import Store
from goldkey.logic import golden_cross, highs, volume

DEFAULT_CODES = ("005930", "000660", "005380")


def won(v: int | float | None) -> str:
    return "-" if v is None else f"{v:,.0f}원"


def main(codes: list[str]) -> int:
    cfg = load_config()
    tb = cfg.three_beat
    if not cfg.db_path.exists():
        print(f"DB가 없습니다: {cfg.db_path}\n먼저 백필을 실행하세요.")
        return 1
    missing = []
    with Store(cfg.db_path) as store:
        for code in codes:
            stock = store.stock(code)
            stats = store.chart_stats(code)
            daily = store.daily(code)
            monthly = store.monthly(code)
            if stats is None or not daily:
                missing.append(code)
                print(f"\n{code} {stock.name if stock else ''}: 저장된 일봉이 없습니다.")
                continue

            last = daily[-1]
            ladder = store.ladder(code)
            m2 = highs.M2(stats.m2, stats.m2_dt, stats.m2_days) if stats.m2 else None
            status = highs.evaluate(last.close, m2, ladder, last.date, tb.near_ratio) if m2 and last.close else None
            gc_ok = golden_cross.passes_on_close(daily, tb.gc_short, tb.gc_long, tb.gc_within)
            vol = volume.check(last.volume, last.value_krw, volume.avg_volume(daily[:-1], tb.vol_avg_days),
                               mult=tb.vol_mult, value_min_krw=tb.value_min_krw)

            print(f"\n{code} {stock.name if stock else ''}  ({stock.market if stock else ''}, "
                  f"상장일 {stock.listed_dt if stock and stock.listed_dt else '-'})")
            print(f"  자료 범위      일봉 {daily[0].date} ~ {last.date} ({len(daily)}개), "
                  f"월봉 {monthly[0].date:%Y-%m} ~ {monthly[-1].date:%Y-%m} ({len(monthly)}개)" if monthly else
                  f"  자료 범위      일봉 {daily[0].date} ~ {last.date} ({len(daily)}개), 월봉 없음")
            print(f"  마지막 종가    {won(last.close)} ({last.date})")
            print(f"  2년 최고가 M2  {won(stats.m2)}  {stats.m2_dt}  (직전 {stats.m2_days}거래일 고가 최고)")
            print(f"  근접 기준      {won(stats.near_price)}  (M2 × {tb.near_ratio})")
            print(f"  상장 이후 최고 {won(stats.ath)}  {stats.ath_dt}  "
                  f"({'월봉' if ladder and ladder[-1].source == 'M' else '일봉'} 기준)")
            if status:
                pct = (status.ratio - 1) * 100
                print(f"  종가 기준 판정 {status.label or '해당 없음'} (M2 대비 {pct:+.1f}%)")
            print(f"  골든크로스     {'통과' if gc_ok else '아님' if gc_ok is False else '자료 부족'}"
                  f"  (다음 거래일 5일선>20일선 경계 {won(stats.gc_price)})")
            ratio = f"{vol.ratio:.2f}배" if vol.ratio is not None else "-"
            print(f"  거래량 조건    {'통과' if vol.passed else '아님'}  (20일 평균 대비 {ratio}, "
                  f"거래대금 {last.value_krw / 100_000_000:,.0f}억)" if last.value_krw is not None else "")
    if missing:
        print(f"\n없는 종목은 먼저 받으세요: uv run python -m goldkey job backfill --codes {','.join(missing)}")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("codes", nargs="*", default=list(DEFAULT_CODES))
    args = parser.parse_args()
    sys.exit(main(args.codes))
