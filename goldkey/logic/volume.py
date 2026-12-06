"""거래량 조건: 당일 거래량이 직전 20일 평균의 2배 이상, 또는 거래대금 100억 원 이상."""

from __future__ import annotations

from dataclasses import dataclass

from goldkey.logic.bars import Bar, sort_asc


@dataclass(frozen=True)
class VolumeCheck:
    passed: bool
    by_volume: bool           # 평균의 vol_mult배 이상
    by_value: bool            # 거래대금 기준 이상
    ratio: float | None       # 당일 거래량 / 평균(평균을 못 구하면 None)


def avg_volume(prior: list[Bar], days: int = 20) -> float | None:
    """직전 `days`거래일 평균 거래량. prior는 오늘을 뺀 봉. 자료가 days일보다 적으면 None."""
    vols = [b.volume for b in sort_asc(prior) if b.volume is not None][-days:]
    if len(vols) < days:
        return None
    return sum(vols) / days


def check(volume: int | None, value_krw: int | None, avg: float | None, *,
          mult: float = 2.0, value_min_krw: int = 10_000_000_000) -> VolumeCheck:
    ratio = volume / avg if volume is not None and avg else None
    by_volume = ratio is not None and ratio >= mult
    by_value = value_krw is not None and value_krw >= value_min_krw
    return VolumeCheck(by_volume or by_value, by_volume, by_value, ratio)
