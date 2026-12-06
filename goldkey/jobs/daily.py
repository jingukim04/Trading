"""밤 일봉 갱신(`job daily`): 평일 20:10 뒤 보통주마다 ka10081 1쪽을 받아 새 봉만 넣고,
전날까지 종가를 정규장 종가로 고친 뒤 지표를 다시 계산한다.

- 옛 봉은 지우거나 통째로 바꾸지 않는다(INSERT OR IGNORE + ext 봉만 next_day로).
- 이미 있는 날짜의 원래 종가가 DB close_ext와 다르면 수정주가가 바뀐 것: 손대지 않고 '다시 백필' 목록으로.
- 20:10 전에 돌리면 오늘 봉은 넣지 않는다(애프터마켓이 20:00까지라 덜 끝난 값).
- 다음 날 아침 `job base-close`가 마지막 봉(오늘)을 기준가로 고친다.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime

from goldkey.clock import now_kst
from goldkey.config import Config
from goldkey.db.store import Store
from goldkey.jobs import indicators
from goldkey.jobs.regular_close import adj_mismatch, apply_fixes, to_raw
from goldkey.kiwoom import KiwoomClient, KiwoomError
from goldkey.kiwoom.rest import daily_bars
from goldkey.logic.regular_close import Issue, fix_series
from goldkey.logic.session import is_trading_day, previous_trading_day


@dataclass
class DailyResult:
    target_day: date | None = None          # 이번에 채울 마지막 봉 날짜
    today_excluded: bool = False            # 20:10 전이라 오늘 봉을 넣지 않음
    targets: int = 0
    done: int = 0
    skipped_done: int = 0
    new_bars: int = 0
    fixed_bars: int = 0
    issues: list[Issue] = field(default_factory=list)
    adj_changed: list[str] = field(default_factory=list)
    need_backfill: list[str] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    recomputed: int = 0
    calls: int = 0
    seconds: float = 0.0


def last_complete_day(now: datetime, cfg: Config) -> tuple[date, bool]:
    """(채울 수 있는 마지막 봉 날짜, 오늘 봉을 20:10 전이라 뺐는지)."""
    today = now.date()
    hol = cfg.market.holidays
    if is_trading_day(today, hol):
        if now.time() >= cfg.backfill.bar_complete_after:
            return today, False
        return previous_trading_day(today, hol), True
    return previous_trading_day(today, hol), False


async def run_daily(client: KiwoomClient, store: Store, cfg: Config, *, codes: list[str] | None = None,
                    redo: bool = False, now: Callable[[], datetime] = now_kst,
                    progress_every: int = 250, recompute: bool = True) -> DailyResult:
    start = cfg.backfill.aftermarket_start
    t_now = now()
    target, excluded = last_complete_day(t_now, cfg)
    res = DailyResult(target_day=target, today_excluded=excluded)
    targets = codes or [s.code for s in store.universe() if s.kind == "common"]
    res.targets = len(targets)
    calls0, t0 = client.request_count, time.monotonic()
    for i, code in enumerate(targets, 1):
        meta = store.daily_close_meta(code)
        if not meta:
            res.need_backfill.append(code)
            continue
        if not redo and max(meta) >= target:
            res.skipped_done += 1                   # 이어받기: 이미 채움
            continue
        try:
            rows = await daily_bars(client, code, base_dt=t_now.date(), max_pages=1)
        except KiwoomError as exc:
            res.failed.append((code, str(exc)))
            continue
        fixed, issues = fix_series(to_raw(rows), start, code)   # 오늘 덜 끝난 봉도 전날 정규장 종가 계산엔 쓸 수 있음
        if adj_mismatch(fixed, meta):
            res.adj_changed.append(code)
            continue
        new = [fb for fb in fixed if fb.bar.date not in meta and fb.bar.date <= target]
        with store.transaction() as conn:
            added = store.insert_new_daily(code, new, conn)
            fixed_n = apply_fixes(store, code, fixed, meta, conn=conn)
        res.new_bars += added
        res.fixed_bars += fixed_n
        res.issues += [x for x in issues if x.date <= target]
        if added or fixed_n:
            res.changed.append(code)
        res.done += 1
        if progress_every and i % progress_every == 0:
            print(f"[{i}/{len(targets)}] {time.monotonic() - t0:.0f}초", flush=True)
    res.calls = client.request_count - calls0
    if recompute and res.changed:
        res.recomputed, _ = indicators.recompute_all(store, cfg, res.changed, progress_every=0)
    res.seconds = time.monotonic() - t0
    return res
