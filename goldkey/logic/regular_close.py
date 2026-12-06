"""일봉 종가를 정규장 종가로 맞추는 규칙(순수 함수).

KRX 애프터마켓(16:00~20:00)이 2026-09-14에 시작된 뒤 ka10081 일봉 종가는 20시 마지막 체결가다.
차트 판정에 쓰는 종가는 정규장 종가(= 다음 날 기준가)다.
- d일 정규장 종가 = d+1일 (현재가 − 전일대비 pred_pre). 전일대비가 기준가(전날 정규장 종가) 대비라서.
- 그 값이 d일 저가~고가 밖이면(권리락 등 기준가 조정) 고치지 않고 문제 목록에 넣는다.
- 마지막 봉은 다음 날이 없어 고칠 수 없다(ext). 다음 날 아침 ka10095 기준가로 고친다(base).
고가·저가·시가·거래량은 정규장 값을 알 수 없어 그대로 둔다.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date
from typing import Literal

from goldkey.logic.bars import Bar

AFTERMARKET_START = date(2026, 9, 14)

CloseSrc = Literal["regular", "next_day", "base", "ext"]
FIXED_SRCS = ("regular", "next_day", "base")


@dataclass(frozen=True)
class RawBar:
    """ka10081 한 줄(종가는 애프터마켓 포함 원래 값)."""
    bar: Bar
    change: int | None      # 전일대비(pred_pre, 부호 유지)


@dataclass(frozen=True)
class FixedBar:
    bar: Bar                # close = 판정용 종가
    close_ext: int | None   # ka10081 원래 종가
    close_src: CloseSrc


@dataclass(frozen=True)
class Issue:
    code: str
    date: date
    close_ext: int | None
    estimate: int | None
    low: int | None
    high: int | None
    reason: str


def initial_src(d: date, start: date = AFTERMARKET_START) -> CloseSrc:
    return "regular" if d < start else "ext"


def in_range(price: int | None, b: Bar) -> bool:
    return price is not None and b.low is not None and b.high is not None and b.low <= price <= b.high


def fix_series(raw: list[RawBar], start: date = AFTERMARKET_START, code: str = "") -> tuple[list[FixedBar], list[Issue]]:
    """받은 일봉(순서 무관)을 날짜 오름차순 FixedBar로. start 이후 봉은 다음 봉으로 정규장 종가를 구한다."""
    asc = sorted({r.bar.date: r for r in raw}.values(), key=lambda r: r.bar.date)
    out: list[FixedBar] = []
    issues: list[Issue] = []
    for i, r in enumerate(asc):
        b = r.bar
        if b.date < start:
            out.append(FixedBar(b, b.close, "regular"))
            continue
        nxt = asc[i + 1] if i + 1 < len(asc) else None
        if nxt is None or nxt.change is None or not nxt.bar.close:
            out.append(FixedBar(b, b.close, "ext"))
            continue
        est = nxt.bar.close - nxt.change
        if in_range(est, b):
            out.append(FixedBar(replace(b, close=est), b.close, "next_day"))
        else:
            out.append(FixedBar(b, b.close, "ext"))
            issues.append(Issue(code, b.date, b.close, est, b.low, b.high, "다음 날 기준가가 그날 저가~고가 밖"))
    return out, issues
