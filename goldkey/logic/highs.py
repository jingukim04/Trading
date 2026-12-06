"""장기 신고가: M2, 근접·돌파, N년 신고가·역사적 신고가.

용어(CLAUDE.md):
- M2 = 직전 490거래일(약 2년) 일봉 고가의 최고값. 근접 = 현재가 ≥ M2×95%, 돌파 = 현재가 > M2.
- N = 현재가 이상의 고가가 마지막으로 나온 날부터 지난 햇수(월봉으로 상장 이후까지 확인).
  한 번도 없으면 '역사적 신고가'.

'고가 계단(ladder)': 최근 봉부터 과거로 가며 지금까지의 최고가를 넘는 봉만 남긴 목록이다.
계단은 과거로 갈수록 값이 커진다. 현재가 P 이상인 첫 계단이 'P 이상의 고가가 마지막으로 나온 날'이고,
P가 맨 위 계단보다 크면 상장 이후 처음(역사적 신고가)이다. 밤에 한 번 만들어 두면 장중엔 찾기만 한다.

차트① 판정 순서(evaluate):
1. 이력 부족(short): 완성된 일봉이 min_history_days(490)보다 적으면 탈락(상장 2년 미만).
2. 오늘 돌파(break): 현재가 > M2.
3. 돌파 유지(hold): 오늘 포함 최근 recent_break_days(10)거래일 안에 '돌파일'이 있고
   현재가 ≥ 그 돌파의 옛 고점 × near_ratio. 돌파일 = 그날 종가 > 그날 기준 직전 490거래일 고가 최고값(옛 고점).
   기간 안에 돌파가 여러 번이면 첫 돌파(옛 고점이 가장 낮음 = 실제로 뚫은 저항)를 대표로,
   표시 등급은 기간 안 돌파 중 가장 높은 것을 쓴다.
4. 근접(near): 현재가 ≥ M2 × near_ratio.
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
class BreakEvent:
    """하루의 종가 돌파: 종가 > 그날 기준 직전 m2_days거래일 고가 최고값(옛 고점)."""
    dt: date
    close: int
    old_peak: int
    old_peak_dt: date
    n_years: int | None       # 돌파 당시 'N년 신고가'의 N (역사적이면 None)
    is_ath: bool


@dataclass(frozen=True)
class RecentBreak:
    """최근 기간 안 돌파 요약. 대표는 첫 돌파, 등급은 기간 안 최고."""
    first: BreakEvent
    last_dt: date
    count: int
    best_n_years: int | None
    best_is_ath: bool

    def hold_price(self, near_ratio: float) -> float:
        return self.first.old_peak * near_ratio


State = Literal["break", "hold", "near", "short"]


@dataclass(frozen=True)
class HighStatus:
    state: State | None
    m2: M2 | None
    ratio: float              # 현재가 / M2
    last_at_or_above: LadderStep | None  # 현재가 이상의 고가가 마지막으로 나온 봉(돌파일 때만 의미)
    years: float | None       # 그 뒤로 지난 햇수(실수)
    n_years: int | None       # 'N년 신고가'의 N (돌파 유지면 돌파 당시 최고 등급의 N)
    is_ath: bool              # 역사적 신고가(상장 이후 처음). 돌파 유지면 돌파 당시 등급
    recent_break: RecentBreak | None = None  # 돌파 유지일 때 근거

    @property
    def label(self) -> str:
        if self.state in ("break", "hold"):
            base = "역사적 신고가" if self.is_ath else f"{self.n_years}년 신고가"
            return base if self.state == "break" else base + " 유지"
        if self.state == "near":
            return "신고가 근접"
        if self.state == "short":
            return "상장 2년 미만"
        return ""

    @property
    def passed(self) -> bool:
        return self.state in ("break", "hold", "near")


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


def _grade(ladder: list[LadderStep], price: int, today: date) -> tuple[LadderStep | None, float | None, int | None, bool]:
    """price 이상의 고가가 마지막으로 나온 계단과 지난 햇수, N, 역사적 여부.

    N은 지난 햇수의 정수 부분이다. 다만 돌파는 정의상 직전 490거래일(약 2년) 안에 그 가격 이상의
    고가가 없다는 뜻이라, 휴장일 때문에 1.9x년으로 계산되는 경우도 2년으로 맞춘다(N ≥ 2).
    """
    step = last_at_or_above(ladder, price)
    if step is None:
        return None, None, None, True
    years = years_between(step.last_dt, today)
    return step, years, max(2, int(years)), False


def find_breaks(daily: list[Bar], monthly: list[Bar] | None = None, m2_days: int = 490,
                days: int = 9) -> list[BreakEvent]:
    """마지막 `days`개 봉 중 종가 돌파일 목록(오름차순).

    돌파일 t: 종가 > t 이전 m2_days거래일 고가 최고값(옛 고점). t 앞에 봉이 m2_days개 이상 있는 날만 본다
    (상장 2년 미만 구간에서는 돌파가 생기지 않는다). 등급은 t 이전 봉(일봉, 그 앞은 월봉)만으로 센다.
    """
    asc = [b for b in sort_asc(daily) if b.high is not None]
    out: list[BreakEvent] = []
    for i in range(max(m2_days, len(asc) - days), len(asc)):
        b = asc[i]
        if b.close is None:
            continue
        peak = compute_m2(asc[:i], m2_days)
        if peak is None or b.close <= peak.price:
            continue
        _, _, n, ath = _grade(build_ladder(asc[:i], monthly), b.close, b.date)
        out.append(BreakEvent(b.date, b.close, peak.price, peak.date, n, ath))
    return out


def summarize_breaks(events: list[BreakEvent]) -> RecentBreak | None:
    if not events:
        return None
    ev = sorted(events, key=lambda e: e.dt)
    best_ath = any(e.is_ath for e in ev)
    best_n = None if best_ath else max(e.n_years or 0 for e in ev)
    return RecentBreak(first=ev[0], last_dt=ev[-1].dt, count=len(ev), best_n_years=best_n, best_is_ath=best_ath)


def evaluate(price: int, m2: M2 | None, ladder: list[LadderStep], today: date, near_ratio: float = 0.95, *,
             history_days: int | None = None, min_history_days: int = 490,
             recent_break: RecentBreak | None = None) -> HighStatus:
    """현재가로 차트①을 판정한다: 이력 부족 → 오늘 돌파 → 돌파 유지 → 근접 순.

    history_days: 완성된 일봉 수(오늘 장중 봉 제외). 주지 않으면 m2.days_used를 쓴다.
    recent_break: 밤에 계산한 최근 돌파 요약(오늘 장중 봉 제외한 봉으로 계산).
    """
    hist = history_days if history_days is not None else (m2.days_used if m2 else 0)
    ratio = price / m2.price if m2 and m2.price else 0.0
    if hist < min_history_days or m2 is None:
        return HighStatus("short", m2, ratio, None, None, None, False)
    if price > m2.price:
        step, years, n, ath = _grade(ladder, price, today)
        return HighStatus("break", m2, ratio, step, years, n, ath)
    if recent_break is not None and price >= recent_break.hold_price(near_ratio):
        rb = recent_break
        return HighStatus("hold", m2, ratio, None, None, rb.best_n_years, rb.best_is_ath, rb)
    if price >= m2.price * near_ratio:
        return HighStatus("near", m2, ratio, None, None, None, False)
    return HighStatus(None, m2, ratio, None, None, None, False)


_STATE_ORDER = {"break": 0, "hold": 1, "near": 2}


def sort_key(status: HighStatus) -> tuple:
    """차트① 표시 순서(작을수록 위): 등급(역사적 > N 큰 순 > 근접) → 오늘 돌파 > 돌파 유지 > 근접 →
    돌파·근접은 현재가/M2 큰 순, 유지는 돌파일 최근 순 다음 현재가/옛 고점 큰 순. 탈락은 맨 아래."""
    if not status.passed:
        return (3, 0, 0, 0.0, 0.0)
    if status.state == "near":
        grade = (2, 0)
    else:
        grade = (0, 0) if status.is_ath else (1, -(status.n_years or 0))
    st = _STATE_ORDER[status.state]  # type: ignore[index]
    if status.state == "hold" and status.recent_break:
        rb = status.recent_break
        price = status.ratio * status.m2.price if status.m2 else 0.0
        return (*grade, st, -rb.last_dt.toordinal(), -(price / rb.first.old_peak))
    return (*grade, st, 0, -status.ratio)
