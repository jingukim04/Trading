"""일봉 종가를 정규장 종가로 맞추는 규칙(순수 함수).

KRX 애프터마켓(16:00~20:00)이 2026-09-14에 시작된 뒤 ka10081 일봉 종가는 20시 마지막 체결가다.
차트 판정에 쓰는 종가는 정규장 종가(= 다음 날 기준가)다.
- d일 정규장 종가 = d+1일 (현재가 − 전일대비 pred_pre). 전일대비가 기준가(전날 정규장 종가) 대비라서.
- 그 값이 d일 저가~고가 밖이면(권리락 등 기준가 조정) 고치지 않고 문제 목록에 넣는다.
- 마지막 봉은 다음 날이 없어 고칠 수 없다(ext). 다음 날 아침 ka10095 기준가로 고친다(base).
고가·저가·시가·거래량은 정규장 값을 알 수 없어 그대로 둔다.

수정주가(2026-12-08 실측): ka10081 upd_stkpc_tp=1의 종가·고가·저가는 수정되지만 pred_pre는 수정 전 값이다
(케이아이이 9/28 수정 10,875·원래 21,750, 전일대비는 둘 다 −400). 그래서 증자·분할·병합 전 날짜는
수정 전 종가(upd_stkpc_tp=0)로 기준가를 구한 뒤 그날의 수정 비율(수정 종가 / 수정 전 종가)을 곱한다.
"""

from __future__ import annotations

from collections.abc import Mapping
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


def next_day_estimate(close_next: int, change_next: int, unadj_next: int | None = None) -> int:
    """d+1 봉으로 d일 정규장 종가. unadj_next(d+1 수정 전 종가)가 있고 수정 종가와 다르면 비율로 바꾼다."""
    if unadj_next and unadj_next != close_next:
        return int((unadj_next - change_next) * close_next / unadj_next + 0.5)
    return close_next - change_next


def fix_series(raw: list[RawBar], start: date = AFTERMARKET_START, code: str = "",
               unadj: Mapping[date, int | None] | None = None) -> tuple[list[FixedBar], list[Issue]]:
    """받은 일봉(순서 무관)을 날짜 오름차순 FixedBar로. start 이후 봉은 다음 봉으로 정규장 종가를 구한다.
    unadj: 날짜 → 수정 전 종가(ka10081 upd_stkpc_tp=0). 주면 수정 이벤트 전 날짜도 맞게 계산한다."""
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
        est = next_day_estimate(nxt.bar.close, nxt.change, (unadj or {}).get(nxt.bar.date))
        if in_range(est, b):
            out.append(FixedBar(replace(b, close=est), b.close, "next_day"))
        else:
            out.append(FixedBar(b, b.close, "ext"))
            issues.append(Issue(code, b.date, b.close, est, b.low, b.high, "다음 날 기준가가 그날 저가~고가 밖"))
    return out, issues
