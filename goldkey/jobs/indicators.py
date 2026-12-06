"""저장된 일봉·월봉으로 고가 계단과 chart_stats를 계산한다(백필 끝, 밤 작업, `job indicators`에서 공통으로 씀)."""

from __future__ import annotations

import time
from collections.abc import Iterable

from goldkey.config import Config, LeaderConfig, ThreeBeatConfig
from goldkey.db.store import ChartStats, Store
from goldkey.logic import badges, golden_cross, highs, volume
from goldkey.logic.bars import Bar, sort_asc


def compute(code: str, daily: list[Bar], monthly: list[Bar], cfg: ThreeBeatConfig,
            leader: LeaderConfig | None = None) -> tuple[ChartStats | None, list[highs.LadderStep]]:
    """daily는 완성된 일봉만(오늘 장중 봉 제외). 다음 거래일 장중 판정에 쓸 값을 만든다.

    최근 돌파는 마지막 완성 봉을 포함한 (recent_break_days − 1)개 봉에서 찾는다.
    다음 거래일(장중)까지 치면 '오늘 포함 최근 recent_break_days거래일'이 된다.
    """
    d = sort_asc(daily)
    ladder = highs.build_ladder(d, monthly)
    if not d:
        return None, ladder

    m2 = highs.compute_m2(d, cfg.m2_days)
    ath = highs.all_time_high(ladder)
    prep = golden_cross.prepare(d, cfg.gc_short, cfg.gc_long, cfg.gc_within)
    avg = volume.avg_volume(d, cfg.vol_avg_days)
    ld = leader or LeaderConfig()
    kki_dt = badges.kki_date(d, days=ld.kki_days, value_min_krw=ld.kki_value_krw, chg_min=ld.kki_chg)
    rb = highs.summarize_breaks(highs.find_breaks(d, monthly, cfg.m2_days, cfg.recent_break_days - 1))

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
        hist_days=len(d),
        brk_dt=rb.first.dt if rb else None,
        brk_close=rb.first.close if rb else None,
        brk_peak=rb.first.old_peak if rb else None,
        brk_peak_dt=rb.first.old_peak_dt if rb else None,
        brk_hold_price=rb.hold_price(cfg.near_ratio) if rb else None,
        brk_n_years=rb.best_n_years if rb else None,
        brk_is_ath=rb.best_is_ath if rb else None,
        brk_last_dt=rb.last_dt if rb else None,
        brk_count=rb.count if rb else None,
        kki=kki_dt is not None,
        kki_dt=kki_dt,
    )
    return stats, ladder


def recompute_all(store: Store, cfg: Config, codes: Iterable[str] | None = None, *,
                  progress_every: int = 250) -> tuple[int, int]:
    """키움을 부르지 않고 저장된 봉으로 high_ladder·chart_stats를 다시 만든다. (계산한 수, 봉이 없어 건너뛴 수)"""
    targets = list(codes) if codes else [s.code for s in store.universe()]
    done = skipped = 0
    started = time.monotonic()
    for i, code in enumerate(targets, start=1):
        daily = store.daily(code)
        if not daily:
            skipped += 1
            continue
        stats, ladder = compute(code, daily, store.monthly(code), cfg.three_beat, cfg.leader)
        with store.transaction() as conn:
            store.replace_ladder(code, ladder, conn)
            if stats is not None:
                store.save_chart_stats(stats, conn)
        done += 1
        if progress_every and i % progress_every == 0:
            print(f"[{i}/{len(targets)}] 계산 중… {time.monotonic() - started:.0f}초", flush=True)
    return done, skipped


def chart1_line(store: Store, cfg: Config, code: str) -> str:
    """마지막 종가를 다음 거래일 현재가로 넣어 본 차트① 판정 한 줄(check_highs와 같은 방식)."""
    from goldkey.logic import highs

    stock = store.stock(code)
    stats = store.chart_stats(code)
    daily = store.daily(code)
    if stats is None or not daily:
        return f"{code} {stock.name if stock else ''}: 일봉 없음"
    tb = cfg.three_beat
    last = daily[-1]
    m2 = highs.M2(stats.m2, stats.m2_dt, stats.m2_days) if stats.m2 else None
    st = highs.evaluate(last.close, m2, store.ladder(code), last.date, tb.near_ratio,
                        history_days=stats.hist_days or len(daily), min_history_days=tb.min_history_days,
                        recent_break=stats.recent_break())
    src = store.daily_close_meta(code).get(last.date, (None, None, None))[2]
    rb = stats.recent_break()
    brk = (f" · 최근 돌파 첫 {rb.first.dt:%m/%d}(옛 고점 {rb.first.old_peak:,}) 마지막 {rb.last_dt:%m/%d} {rb.count}회"
           if rb else " · 최근 10일 종가 돌파 없음")
    return (f"{code} {stock.name if stock else ''}: {last.date:%m/%d} 종가 {last.close:,}({src}) "
            f"M2 {stats.m2:,} → {st.state or '탈락'} {st.label if st.state else ''}{brk}")
