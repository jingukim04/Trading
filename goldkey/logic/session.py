"""장 운영일과 시간대 안내(spec.md 4장 '시간대 안내').

- 장 운영일: 평일이면서 market.holidays에 없는 날. 목록이 비어 있으면 평일은 모두 장이 열린다고 본다.
- 시간대: 08:00~09:00 장 전 / 09:00~09:30 관망 구간 / 09:30~15:30 장중 / 15:30 이후·주말·휴장일 장 마감.
- 실시간(WebSocket)과 30초 순위 갱신은 09:00~15:30에만 돈다(live). 그 밖에는 마지막 거래일 값을 REST로 받는다.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Literal

from goldkey.config import ScheduleConfig

Phase = Literal["pre", "watch", "open", "closed"]

PHASE_LABEL = {"pre": "장 전", "watch": "관망 구간(9:00~9:30)", "open": "장중", "closed": "장 마감"}


def is_trading_day(d: date, holidays: Iterable[date] = ()) -> bool:
    return d.weekday() < 5 and d not in set(holidays)


def previous_trading_day(d: date, holidays: Iterable[date] = ()) -> date:
    """d 이전(d 제외) 가장 가까운 장 운영일."""
    hs = set(holidays)
    x = d - timedelta(days=1)
    while not is_trading_day(x, hs):
        x -= timedelta(days=1)
    return x


def next_trading_day(d: date, holidays: Iterable[date] = ()) -> date:
    """d 다음(d 제외) 가장 가까운 장 운영일."""
    hs = set(holidays)
    x = d + timedelta(days=1)
    while not is_trading_day(x, hs):
        x += timedelta(days=1)
    return x


def applies_to_day(now: datetime, close, holidays: Iterable[date] = ()) -> date:
    """밤·주말에 만든 판정이 적용될 거래일: 장 운영일이고 장 마감(close) 전이면 오늘, 아니면 다음 거래일."""
    hs = set(holidays)
    today = now.date()
    if is_trading_day(today, hs) and now.time() < close:
        return today
    return next_trading_day(today, hs)


def is_last_trading_day_of_week(d: date, holidays: Iterable[date] = ()) -> bool:
    """d가 장 운영일이고 다음 거래일이 다음 주(ISO 주)면 True. 보통 금요일, 금요일이 휴장이면 목요일."""
    hs = set(holidays)
    return is_trading_day(d, hs) and next_trading_day(d, hs).isocalendar()[:2] != d.isocalendar()[:2]


@dataclass(frozen=True)
class Session:
    phase: Phase
    trading_day: bool          # 오늘이 장 운영일인지
    live: bool                 # 실시간·30초 갱신을 돌릴 시간(장 운영일 09:00~15:30)
    data_day: date             # 화면 값이 가리키는 거래일(장 마감 모드면 마지막 거래일)

    @property
    def label(self) -> str:
        return PHASE_LABEL[self.phase]


def session_at(now: datetime, sched: ScheduleConfig, holidays: Iterable[date] = ()) -> Session:
    hs = set(holidays)
    today, t = now.date(), now.time()
    if not is_trading_day(today, hs):
        return Session("closed", False, False, previous_trading_day(today, hs))
    if t < sched.premarket_open:
        return Session("closed", True, False, previous_trading_day(today, hs))
    if t < sched.open:
        return Session("pre", True, False, previous_trading_day(today, hs))
    if t < sched.watch_until:
        return Session("watch", True, True, today)
    if t < sched.close:
        return Session("open", True, True, today)
    return Session("closed", True, False, today)


class DailyOnce:
    """하루 한 번 알림(예: 9:50 수급 확인). 장 운영일, at ≤ 지금 < close일 때 그날 처음 한 번만 True."""

    def __init__(self, sched: ScheduleConfig, holidays: Iterable[date] = (), *, at=None) -> None:
        self.sched = sched
        self.holidays = set(holidays)
        self.at = at or sched.supply_alert
        self._fired: date | None = None

    def check(self, now: datetime) -> bool:
        d = now.date()
        if self._fired == d or not is_trading_day(d, self.holidays):
            return False
        if self.at <= now.time() < self.sched.close:
            self._fired = d
            return True
        return False
