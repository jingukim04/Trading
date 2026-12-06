"""장기 신고가: M2, 근접·돌파, N년 신고가·역사적 신고가.

용어(CLAUDE.md):
- M2 = 직전 490거래일(약 2년) 일봉 고가의 최고값. 근접 = 현재가 ≥ M2×95%, 돌파 = 현재가 > M2.
- N = 현재가 이상의 고가가 마지막으로 나온 날부터 지난 햇수(월봉으로 상장 이후까지 확인).
  한 번도 없으면 '역사적 신고가'.

'고가 계단(ladder)': 최근 봉부터 과거로 가며 지금까지의 최고가를 넘는 봉만 남긴 목록이다.
계단은 과거로 갈수록 값이 커진다. 현재가 P 이상인 첫 계단이 'P 이상의 고가가 마지막으로 나온 날'이고,
P가 맨 위 계단보다 크면 상장 이후 처음(역사적 신고가)이다. 밤에 한 번 만들어 두면 장중엔 찾기만 한다.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Literal

from goldkey.logic.bars import Bar, sort_asc

DAYS_PER_YEAR = 365.25


@dataclass(frozen=True)
class LadderStep:
    level: int        # 고가(원)
    last_dt: date     # 그 고가가 나온 날(월봉이면 그 달의 첫 거래일)
    source: Literal["D", "M"]


@dataclass(frozen=True)
class M2:
    price: int
    date: date        # M2가 찍힌 날(같은 값이 여러 번이면 가장 최근)
    days_used: int    # 실제로 본 거래일 수(상장 2년 미만이면 490보다 적다)


@dataclass(frozen=True)
class HighStatus:
    state: Literal["break", "near"] | None
    m2: M2
    ratio: float              # 현재가 / M2
    last_at_or_above: LadderStep | None  # 현재가 이상의 고가가 마지막으로 나온 봉(돌파일 때만 의미)
    years: float | None       # 그 뒤로 지난 햇수(실수)
    n_years: int | None       # 'N년 신고가'의 N
    is_ath: bool              # 역사적 신고가(상장 이후 처음)

    @property
    def label(self) -> str:
        if self.state == "break":
            return "역사적 신고가" if self.is_ath else f"{self.n_years}년 신고가"
        if self.state == "near":
            return "신고가 근접"
        return ""


def compute_m2(daily: list[Bar], days: int = 490) -> M2 | None:
    """직전 `days`거래일 일봉 고가 최고값. daily는 오늘(장중) 봉을 빼고 넘긴다."""
    bars = [b for b in sort_asc(daily) if b.high is not None][-days:]
    if not bars:
        return None
    best = bars[0]
    for b in bars[1:]:
        if b.high >= best.high:  # 같은 값이면 최근 날짜
            best = b
    return M2(price=best.high, date=best.date, days_used=len(bars))


def build_ladder(daily: list[Bar], monthly: list[Bar] | None = None) -> list[LadderStep]:
    """고가 계단을 최근 → 과거 순서로 만든다.

    일봉이 있는 기간은 일봉으로, 그보다 오래된 기간은 월봉으로 본다.
    월봉은 '그 달 첫 거래일'이 일봉 시작일보다 앞선 달만 쓴다. 일봉 시작일이 낀 달의 월봉에는
    일봉과 겹치는 날의 고가도 들어 있지만, 그 값은 이미 일봉 계단에 더 최근 날짜로 들어가 있어
    월봉 쪽은 계단에 새로 오르지 않는다(같거나 작은 값은 건너뜀).
    """
    d_asc = [b for b in sort_asc(daily) if b.high is not None]
    first_daily = d_asc[0].date if d_asc else None
    m_asc = [b for b in sort_asc(monthly or []) if b.high is not None
             and (first_daily is None or b.date < first_daily)]

    steps: list[LadderStep] = []
    running = -1
    for b, src in [(b, "D") for b in reversed(d_asc)] + [(b, "M") for b in reversed(m_asc)]:
        if b.high > running:
            running = b.high
            steps.append(LadderStep(level=b.high, last_dt=b.date, source=src))  # type: ignore[arg-type]
    return steps


def last_at_or_above(ladder: list[LadderStep], price: int) -> LadderStep | None:
    """현재가 이상의 고가가 마지막으로 나온 계단. 없으면 None(역사적 신고가)."""
    for step in ladder:  # 최근 → 과거, 값은 점점 커진다
        if step.level >= price:
            return step
    return None


def all_time_high(ladder: list[LadderStep]) -> LadderStep | None:
    """상장 이후(가진 자료 안에서) 최고가와 그날. 같은 값이면 가장 최근."""
    return ladder[-1] if ladder else None


def years_between(earlier: date, later: date) -> float:
    return (later - earlier).days / DAYS_PER_YEAR


def evaluate(price: int, m2: M2, ladder: list[LadderStep], today: date, near_ratio: float = 0.95) -> HighStatus:
    """현재가로 근접·돌파와 N년·역사적 신고가를 판정한다.

    N은 지난 햇수의 정수 부분이다. 다만 돌파는 정의상 직전 490거래일(약 2년) 안에 현재가 이상의
    고가가 없다는 뜻이라, 휴장일 때문에 1.9x년으로 계산되는 경우도 2년으로 맞춘다(N ≥ 2).
    """
    ratio = price / m2.price if m2.price else 0.0
    if price > m2.price:
        step = last_at_or_above(ladder, price)
        if step is None:
            return HighStatus("break", m2, ratio, None, None, None, True)
        years = years_between(step.last_dt, today)
        return HighStatus("break", m2, ratio, step, years, max(2, int(years)), False)
    if price >= m2.price * near_ratio:
        return HighStatus("near", m2, ratio, None, None, None, False)
    return HighStatus(None, m2, ratio, None, None, None, False)
