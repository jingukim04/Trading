"""밤 일봉 갱신(`job daily`): 평일 20:10 뒤 보통주마다 ka10081 1쪽을 받아 새 봉만 넣고,
전날까지 종가를 정규장 종가로 고친 뒤 지표를 다시 계산한다.

- 옛 봉은 지우거나 통째로 바꾸지 않는다(INSERT OR IGNORE + ext 봉만 next_day로).
- 이미 있는 날짜의 원래 종가가 DB close_ext와 다르면 수정주가가 바뀐 것(권리락·분할·병합): 끝에서 그 종목을
  `run_backfill(--redo와 같음)`으로 일봉 3년·월봉·지표까지 다시 받는다(한 번에 backfill.adj_redo_max개, 2026-12-10).
- 20:10 전에 돌리면 오늘 봉은 넣지 않는다(애프터마켓이 20:00까지라 덜 끝난 값).
- 다음 날 아침 `job base-close`가 마지막 봉(오늘)을 기준가로 고친다.
- 일봉이 없는 종목(새 상장 등, 아침 `job stocks`가 목록에 넣음)은 끝에 `run_backfill`로 일봉 3년·월봉·지표까지
  받는다(한 번에 backfill.new_listing_max개, 종목당 키움 약 4회).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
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
    adj_redone: list[str] = field(default_factory=list)            # 그중 이번에 다시 백필한 종목
    adj_redo_failed: list[tuple[str, str]] = field(default_factory=list)
    need_backfill: list[str] = field(default_factory=list)
    new_listed_done: list[str] = field(default_factory=list)      # 그중 이번에 백필한 종목
    new_listed_failed: list[tuple[str, str]] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)   # 다시 받아도 실패한 (종목, 이유)
    retried: int = 0                        # 첫 바퀴에서 실패해 끝에 다시 받은 종목 수
    retried_ok: int = 0                     # 그중 성공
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
                    progress_every: int = 250, recompute: bool = True, retry_wait_sec: float = 10.0,
                    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                    backfill_new: bool = True, redo_adj: bool = True) -> DailyResult:
    start = cfg.backfill.aftermarket_start
    t_now = now()
    target, excluded = last_complete_day(t_now, cfg)
    res = DailyResult(target_day=target, today_excluded=excluded)
    targets = codes or [s.code for s in store.universe() if s.kind == "common"]
    res.targets = len(targets)
    calls0, t0 = client.request_count, time.monotonic()

    async def one(code: str) -> str | None:
        """한 종목 처리. 실패하면 이유를 돌려준다."""
        meta = store.daily_close_meta(code)
        try:
            rows = await daily_bars(client, code, base_dt=t_now.date(), max_pages=1)
        except KiwoomError as exc:
            return str(exc)
        fixed, issues = fix_series(to_raw(rows), start, code)   # 오늘 덜 끝난 봉도 전날 정규장 종가 계산엔 쓸 수 있음
        if adj_mismatch(fixed, meta):
            res.adj_changed.append(code)
            return None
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
        return None

    failed: list[tuple[str, str]] = []
    for i, code in enumerate(targets, 1):
        meta = store.daily_close_meta(code)
        if not meta:
            res.need_backfill.append(code)
            continue
        if not redo and max(meta) >= target:
            res.skipped_done += 1                   # 이어받기: 이미 채움
            continue
        why = await one(code)
        if why is not None:
            failed.append((code, why))
        if progress_every and i % progress_every == 0:
            print(f"[{i}/{len(targets)}] {time.monotonic() - t0:.0f}초", flush=True)
    if failed:
        # 2026-12-07 밤: 시작 직후 1분 동안 네트워크 오류로 203종목이 빠졌다 → 끝에 한 번 더 받는다
        res.retried = len(failed)
        print(f"실패 {len(failed)}종목을 {retry_wait_sec:g}초 뒤 한 번 더 받습니다", flush=True)
        await sleep(retry_wait_sec)
        for code, _ in failed:
            why = await one(code)
            if why is None:
                res.retried_ok += 1
            else:
                res.failed.append((code, why))
    if backfill_new and res.need_backfill and cfg.backfill.new_listing_max > 0:
        from goldkey.jobs.backfill import BackfillAborted, run_backfill
        todo = res.need_backfill[:cfg.backfill.new_listing_max]
        print(f"일봉이 없는 종목 {len(res.need_backfill)}개 중 {len(todo)}개 백필(새 상장 등)", flush=True)
        try:
            bf = await run_backfill(client, store, cfg, codes=todo, refresh_list=False, now=now,
                                    progress=lambda *a: None)
            failed_codes = {c for c, _ in bf.failed}
            res.new_listed_failed = list(bf.failed)
            res.new_listed_done = [c for c in todo if c not in failed_codes and store.daily_close_meta(c)]
        except BackfillAborted as exc:
            res.new_listed_failed = [(c, str(exc)) for c in todo]
    if redo_adj and res.adj_changed and cfg.backfill.adj_redo_max > 0:
        # 2026-12-10 액트로(290740) 1:1 무상증자 권리락: 옛 봉 수정주가가 바뀌어 통째로 다시 받는다
        from goldkey.jobs.backfill import BackfillAborted, run_backfill
        todo = res.adj_changed[:cfg.backfill.adj_redo_max]
        print(f"수정주가가 바뀐 종목 {len(res.adj_changed)}개 중 {len(todo)}개 다시 백필(권리락·분할·병합 등)", flush=True)
        try:
            bf = await run_backfill(client, store, cfg, codes=todo, redo=True, refresh_list=False, now=now,
                                    progress=lambda *a: None)
            failed_codes = {c for c, _ in bf.failed}
            res.adj_redo_failed = list(bf.failed)
            res.adj_redone = [c for c in todo if c not in failed_codes and c not in bf.not_in_universe]
        except BackfillAborted as exc:
            res.adj_redo_failed = [(c, str(exc)) for c in todo]
    res.calls = client.request_count - calls0
    if recompute and res.changed:
        res.recomputed, _ = indicators.recompute_all(store, cfg, res.changed, progress_every=0)
    res.seconds = time.monotonic() - t0
    return res
