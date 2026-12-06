"""계산에 쓰는 봉(일봉·월봉) 형식. DB와 키움 응답 모두 이 형식으로 바꿔서 넘긴다."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class Bar:
    date: date
    open: int | None
    high: int | None
    low: int | None
    close: int | None
    volume: int | None
    value_krw: int | None


def sort_asc(bars: list[Bar]) -> list[Bar]:
    """날짜 오름차순(과거 → 최근)으로 정렬하고 같은 날짜는 하나만 남긴다."""
    seen: dict[date, Bar] = {}
    for b in bars:
        seen[b.date] = b
    return [seen[d] for d in sorted(seen)]
