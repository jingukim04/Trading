"""저장된 일봉·월봉으로 고가 계단과 chart_stats를 계산한다(백필 끝, 밤 작업에서 공통으로 씀)."""

from __future__ import annotations

from goldkey.config import ThreeBeatConfig
from goldkey.db.store import ChartStats
from goldkey.logic import golden_cross, highs, volume
from goldkey.logic.bars import Bar, sort_asc


def compute(code: str, daily: list[Bar], monthly: list[Bar],
            cfg: ThreeBeatConfig) -> tuple[ChartStats | None, list[highs.LadderStep]]:
    """daily는 완성된 일봉만(오늘 장중 봉 제외). 다음 거래일 장중 판정에 쓸 값을 만든다."""
    d = sort_asc(daily)
    ladder = highs.build_ladder(d, monthly)
    if not d:
        return None, ladder

    m2 = highs.compute_m2(d, cfg.m2_days)
    ath = highs.all_time_high(ladder)
    prep = golden_cross.prepare(d, cfg.gc_short, cfg.gc_long, cfg.gc_within)
    avg = volume.avg_volume(d, cfg.vol_avg_days)

    stats = ChartStats(
        code=code,
        calc_dt=d[-1].date,
        prev_close=d[-1].close,
        m2=m2.price if m2 else None,
        m2_dt=m2.date if m2 else None,
        m2_days=m2.days_used if m2 else None,
        near_price=m2.price * cfg.near_ratio if m2 else None,
        ath=ath.level if ath else None,
        ath_dt=ath.last_dt if ath else None,
        gc_sum_short=prep.sum_short if prep else None,
        gc_sum_long=prep.sum_long if prep else None,
        gc_price=prep.threshold if prep else None,
        gc_prev_below=prep.prev_below if prep else None,
        gc_recent_dt=prep.recent_cross_dt if prep else None,
        vol_avg20=avg,
    )
    return stats, ladder
