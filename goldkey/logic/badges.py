"""주도센터 배지: 끼, 갭 관찰 (spec.md 4장).

- 끼: 최근 kki_days(250)거래일 안에 거래대금 ≥ kki_value_krw(1,000억) 이면서
  종가 등락률(전일 종가 대비) ≥ kki_chg(config, 2026-12-07부터 +29%)인 날이 있음. kki_dt는 그중 가장 최근.
- 갭 관찰: 시가 ≥ 기준가(전일 종가) × (1 + gap_min_chg%) 이고, 장 시작 후 gap_watch_min(60)분 이내.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from goldkey.logic.bars import Bar, sort_asc


def kki_date(daily: list[Bar], *, days: int = 250, value_min_krw: int = 100_000_000_000,
             chg_min: float = 10.0) -> date | None:
    """완성된 일봉으로 끼 날짜(가장 최근)를 찾는다. 없으면 None. 등락률은 앞 봉 종가 대비."""
    asc = sort_asc(daily)
    start = max(1, len(asc) - days)
    for i in range(len(asc) - 1, start - 1, -1):
        b, prev = asc[i], asc[i - 1]
        if not b.close or not prev.close or b.value_krw is None:
            continue
        chg = (b.close / prev.close - 1) * 100
        if b.value_krw >= value_min_krw and chg >= chg_min - 1e-9:
            return b.date
    return None


@dataclass(frozen=True)
class Gap:
    rate: float          # 시가 갭(%)
    watching: bool       # 지금 '갭 관찰' 배지를 띄울 시간인지


def gap(open_price: int | None, base_price: int | None, now: datetime | None, *, min_chg: float = 2.0,
        open_time: time = time(9, 0), watch_min: int = 60, trading_day: date | None = None) -> Gap | None:
    """갭 상승 출발이면 Gap, 아니면 None. now가 None이거나 그날 장중이 아니면 watching=False."""
    if not open_price or not base_price:
        return None
    rate = (open_price / base_price - 1) * 100
    if rate < min_chg - 1e-9:
        return None
    watching = False
    if now is not None and (trading_day is None or now.date() == trading_day):
        start = datetime.combine(now.date(), open_time, tzinfo=now.tzinfo)
        watching = start <= now < start + timedelta(minutes=watch_min)
    return Gap(rate=rate, watching=watching)
