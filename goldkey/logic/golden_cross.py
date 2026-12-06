"""골든크로스: 최근 3거래일(오늘 포함) 안에 5일선이 20일선을 아래에서 위로 넘었고, 지금도 5일선 > 20일선.

장중에는 현재가 P를 오늘 종가로 본다. 직전 (short-1)일 종가 합 Ss, 직전 (long-1)일 종가 합 Sl이면
  오늘 단기선 > 장기선 ⇔ (Ss+P)/short > (Sl+P)/long ⇔ P·(long−short) > short·Sl − long·Ss
5·20이면 P > (S19 − 4·S4)/3 (설계서 2.2). 정수로 비교해 소수 오차가 없게 한다.

판정에 필요한 일봉: 오늘 포함 long+1(21)개 이상. 교차는 '어제 아래 → 오늘 위'라 어제·오늘 모두
20일선이 있어야 하기 때문이다. prepare()는 오늘을 뺀 봉이 long(20)개 미만이면 None,
passes_on_close()는 봉이 long+1(21)개 미만이면 None을 돌려준다.

밤에 prepare()로 필요한 합과 '어제 아래였는지', '어제·그제 교차일'을 계산해 두면
장중에는 passes(prep, P)로 바로 판정한다.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from goldkey.logic.bars import Bar, sort_asc


@dataclass(frozen=True)
class CrossPrep:
    short: int
    long: int
    sum_short: int                # 직전 (short-1)일 종가 합
    sum_long: int                 # 직전 (long-1)일 종가 합
    prev_below: bool              # 어제 단기선 ≤ 장기선
    recent_cross_dt: date | None  # 오늘을 뺀 최근 (within-1)거래일 안의 가장 최근 교차일
    last_date: date               # 계산에 쓴 마지막 봉 날짜(= 어제)

    @property
    def threshold(self) -> float:
        """오늘 단기선 > 장기선이 되려면 현재가가 넘어야 하는 값(화면 표시용)."""
        return (self.short * self.sum_long - self.long * self.sum_short) / (self.long - self.short)


def _sma_above(closes: list[int], end: int, short: int, long: int) -> bool | None:
    """closes[:end+1] 기준 그날 단기선 > 장기선인지. 자료가 모자라면 None."""
    if end + 1 < long:
        return None
    s = sum(closes[end - short + 1 : end + 1])
    l_ = sum(closes[end - long + 1 : end + 1])
    return s * long > l_ * short


def cross_dates(bars: list[Bar], short: int = 5, long: int = 20) -> list[date]:
    """봉 전체에서 단기선이 장기선을 아래에서 위로 넘은 날짜들(오름차순)."""
    asc = [b for b in sort_asc(bars) if b.close is not None]
    closes = [b.close for b in asc]  # type: ignore[misc]
    out: list[date] = []
    for i in range(1, len(asc)):
        prev, cur = _sma_above(closes, i - 1, short, long), _sma_above(closes, i, short, long)
        if prev is False and cur is True:
            out.append(asc[i].date)
    return out


def prepare(prior: list[Bar], short: int = 5, long: int = 20, within: int = 3) -> CrossPrep | None:
    """오늘을 뺀 지난 봉(prior)으로 장중 판정 준비. 자료가 장기선 길이보다 적으면 None."""
    asc = [b for b in sort_asc(prior) if b.close is not None]
    if len(asc) < long:
        return None
    closes = [b.close for b in asc]  # type: ignore[misc]
    last = len(asc) - 1
    prev_above = _sma_above(closes, last, short, long)

    recent: date | None = None
    for k in range(0, within - 1):  # 어제(k=0), 그제(k=1) …
        i = last - k
        a, b = _sma_above(closes, i, short, long), _sma_above(closes, i - 1, short, long)
        if a is True and b is False:
            recent = asc[i].date
            break

    return CrossPrep(
        short=short,
        long=long,
        sum_short=sum(closes[last - (short - 1) + 1 : last + 1]) if short > 1 else 0,
        sum_long=sum(closes[last - (long - 1) + 1 : last + 1]),
        prev_below=prev_above is False,
        recent_cross_dt=recent,
        last_date=asc[-1].date,
    )


def always_above(threshold: float | None) -> bool:
    """경계가 0 이하이면 어떤 가격(1원 이상)이어도 오늘 단기선 > 장기선이다(화면에 '이미 위'로 표시)."""
    return threshold is not None and threshold <= 0


def threshold_text(threshold: float | None) -> str:
    """화면 표시용 경계 문구."""
    if threshold is None:
        return "자료 부족"
    if always_above(threshold):
        return "이미 위(어떤 가격이어도 5일선 > 20일선)"
    return f"{threshold:,.0f}원 초과"


def is_above(prep: CrossPrep, price: int) -> bool:
    """현재가를 오늘 종가로 볼 때 오늘 단기선 > 장기선."""
    return price * (prep.long - prep.short) > prep.short * prep.sum_long - prep.long * prep.sum_short


def passes(prep: CrossPrep, price: int) -> bool:
    """골든크로스 조건 통과: 지금 위에 있고, 교차가 오늘(어제 아래였음) 또는 어제·그제에 있었다."""
    return is_above(prep, price) and (prep.prev_below or prep.recent_cross_dt is not None)


def passes_on_close(bars: list[Bar], short: int = 5, long: int = 20, within: int = 3) -> bool | None:
    """마지막 봉을 '오늘'로 보고 종가 기준 판정(장 마감 후 태그용). 자료가 모자라면 None."""
    asc = [b for b in sort_asc(bars) if b.close is not None]
    if len(asc) < long + 1:
        return None
    prep = prepare(asc[:-1], short, long, within)
    return None if prep is None else passes(prep, asc[-1].close)  # type: ignore[arg-type]
