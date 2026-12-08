"""일봉 종가를 정규장 종가로 고치는 작업(키움 조회만, logic/regular_close 규칙).

- `job regular-close`: 과거 한 번. 보통주마다 ka10081 1쪽 → 9/14 이후 ext 봉을 next_day로.
- `job base-close`: 매일 아침. ka10095 기준가(= 전 거래일 정규장 종가)로 마지막 봉을 base로.
- 백필·`job daily`도 같은 규칙(fix_series)을 쓴다.
"""

from __future__ import annotations

import csv
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from pathlib import Path

from goldkey.clock import now_kst
from goldkey.config import ROOT, Config
from goldkey.db.store import Store
from goldkey.jobs.backfill import to_bar
from goldkey.kiwoom import KiwoomClient, KiwoomError
from goldkey.kiwoom.rest import DailyBar, daily_bars, watch_info
from goldkey.logic.regular_close import FixedBar, Issue, RawBar, fix_series, in_range
from goldkey.logic.session import is_trading_day, previous_trading_day

log = logging.getLogger("goldkey.regular_close")

ISSUES_PATH = ROOT / "data" / "regular_close_issues.csv"
Meta = dict[date, tuple]


def to_raw(rows: list[DailyBar]) -> list[RawBar]:
    return [RawBar(to_bar(b), b.change) for b in rows]


def adj_mismatch(fixed: list[FixedBar], meta: Meta) -> list[date]:
    """DB에 이미 있는 날짜인데 받은 원래 종가가 DB close_ext와 다르면(수정주가 변화) 그 날짜들."""
    out = []
    for fb in fixed:
        m = meta.get(fb.bar.date)
        if m is not None and m[1] is not None and fb.close_ext is not None and m[1] != fb.close_ext:
            out.append(fb.bar.date)
    return out


def keep_base(fixed: list[FixedBar], meta: Meta) -> list[FixedBar]:
    """통째로 다시 쓸 때: DB에서 이미 기준가(base)로 고친 봉은 원래 종가가 같으면 그 값을 유지한다."""
    out = []
    for fb in fixed:
        m = meta.get(fb.bar.date)
        if fb.close_src == "ext" and m is not None and m[2] == "base" and m[1] == fb.close_ext and m[0]:
            fb = FixedBar(replace(fb.bar, close=m[0]), fb.close_ext, "base")
        out.append(fb)
    return out


def apply_fixes(store: Store, code: str, fixed: list[FixedBar], meta: Meta, *, redo: bool = False,
                conn=None) -> int:
    """DB에 있는 봉 중 아직 못 고친(ext) 봉을 next_day 값으로 바꾼다. base·regular는 손대지 않는다."""
    n = 0
    for fb in fixed:
        m = meta.get(fb.bar.date)
        if m is None or fb.close_src != "next_day" or fb.bar.close is None:
            continue
        if m[2] == "ext" or (redo and m[2] == "next_day"):
            if m[0] != fb.bar.close or m[2] != "next_day":
                store.set_daily_close(code, fb.bar.date, fb.bar.close, "next_day", conn)
                n += 1
    return n


def write_issues(issues: list[Issue], path: Path = ISSUES_PATH, names: dict[str, str] | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["종목코드", "종목명", "날짜", "원래종가(close_ext)", "추정 정규장 종가", "저가", "고가", "이유"])
        for i in issues:
            w.writerow([i.code, (names or {}).get(i.code, ""), i.date.isoformat(), i.close_ext, i.estimate,
                        i.low, i.high, i.reason])


# ---------------------------------------------------------------- job regular-close
@dataclass
class RegularCloseResult:
    targets: int = 0
    done: int = 0
    skipped_done: int = 0
    fixed_bars: int = 0
    issues: list[Issue] = field(default_factory=list)
    adj_changed: list[str] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)
    calls: int = 0
    seconds: float = 0.0


async def run_regular_close(client: KiwoomClient, store: Store, cfg: Config, *, codes: list[str] | None = None,
                            redo: bool = False, now: Callable[[], datetime] = now_kst,
                            progress_every: int = 250) -> RegularCloseResult:
    res = RegularCloseResult()
    start = cfg.backfill.aftermarket_start
    today = now().date()
    targets = codes or [s.code for s in store.universe() if s.kind == "common"]
    res.targets = len(targets)
    calls0, t0 = client.request_count, time.monotonic()
    for i, code in enumerate(targets, 1):
        meta = store.daily_close_meta(code)
        if not meta:
            continue
        if not redo and any(m[2] == "next_day" for d, m in meta.items() if d >= start):
            res.skipped_done += 1
            continue
        try:
            rows = await daily_bars(client, code, base_dt=today, max_pages=1)
            raw = await daily_bars(client, code, base_dt=today, adjusted=False, max_pages=1)
        except KiwoomError as exc:
            res.failed.append((code, str(exc)))
            continue
        fixed, issues = fix_series(to_raw(rows), start, code, unadj=unadj_map(raw))   # pred_pre는 수정 전 값
        if adj_mismatch([fb for fb in fixed if fb.bar.date in meta], meta):
            res.adj_changed.append(code)
            continue
        with store.transaction() as conn:
            res.fixed_bars += apply_fixes(store, code, fixed, meta, redo=redo, conn=conn)
        res.issues += [x for x in issues if x.date in meta]
        res.done += 1
        if progress_every and i % progress_every == 0:
            print(f"[{i}/{len(targets)}] {time.monotonic() - t0:.0f}초", flush=True)
    res.calls = client.request_count - calls0
    res.seconds = time.monotonic() - t0
    return res


# ---------------------------------------------------------------- job base-close
@dataclass
class BaseCloseResult:
    today: date | None = None
    prev_day: date | None = None
    targets: int = 0
    applied: int = 0
    already: int = 0
    not_today: int = 0
    not_today_dates: dict[str, int] = field(default_factory=dict)
    last_bar_mismatch: list[str] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    calls: int = 0
    seconds: float = 0.0
    snap_src: str = ""                       # 전 거래일 장 마감 스냅샷(close_snapshots)이 있으면 live/minute
    snap_checked: int = 0                    # 스냅샷 종목 중 오늘 기준가와 비교한 수
    snap_diffs: list[tuple[str, str, int | None, int]] = field(default_factory=list)  # (코드, 이름, 스냅샷 값, 기준가)

    @property
    def nothing_today(self) -> bool:
        return self.targets > 0 and self.not_today == self.targets


def compare_snapshot(res: BaseCloseResult, snap: dict | None, base: dict[str, int]) -> None:
    """전 거래일 장 마감 스냅샷의 15:30 값과 오늘 기준가(= 전 거래일 정규장 종가)를 종목별로 비교한다.
    다른 종목만 res.snap_diffs에 남긴다. DB는 바꾸지 않는다."""
    if not snap:
        return
    res.snap_src = snap["src"]
    for q in snap["quotes"]:
        b = base.get(q["code"])
        if b is None:
            continue
        res.snap_checked += 1
        if q.get("price") != b:
            res.snap_diffs.append((q["code"], q.get("name") or "", q.get("price"), b))


async def run_base_close(client: KiwoomClient, store: Store, cfg: Config, *,
                         now: Callable[[], datetime] = now_kst) -> BaseCloseResult:
    today = now().date()
    res = BaseCloseResult(today=today)
    hol = cfg.market.holidays
    if not is_trading_day(today, hol):
        raise ValueError(f"{today}는 장 운영일이 아닙니다(주말·휴장일). 다음 장 운영일 아침에 실행하세요.")
    prev = previous_trading_day(today, hol)
    res.prev_day = prev
    codes = [s.code for s in store.universe() if s.kind == "common"]
    res.targets = len(codes)
    calls0, t0 = client.request_count, time.monotonic()
    batch = cfg.kiwoom.watch_batch
    rows = []
    for i in range(0, len(codes), batch):
        rows += await watch_info(client, codes[i:i + batch])
    got = {r.code for r in rows}
    res.not_today += len([c for c in codes if c not in got])
    pending: list[tuple[str, int]] = []
    for r in rows:
        if r.date != today:
            res.not_today += 1
            k = r.date.isoformat() if r.date else "없음"
            res.not_today_dates[k] = res.not_today_dates.get(k, 0) + 1
            continue
        pending.append((r.code, r.base_price))
    if res.nothing_today:
        res.calls, res.seconds = client.request_count - calls0, time.monotonic() - t0
        return res                                  # 하나도 바꾸지 않음
    compare_snapshot(res, store.close_snapshot(prev), dict(pending))
    with store.transaction() as conn:
        for code, base in pending:
            last = store.daily(code, limit=1)
            if not last or last[-1].date != prev:
                res.last_bar_mismatch.append(code)
                continue
            b = last[-1]
            meta = store.daily_close_meta(code).get(b.date)
            if meta and meta[2] == "base" and meta[0] == base:
                res.already += 1
                continue
            if not in_range(base, b):
                res.issues.append(Issue(code, b.date, meta[1] if meta else b.close, base, b.low, b.high,
                                        "기준가가 그날 저가~고가 밖(권리락 등 기준가 조정)"))
                continue
            store.set_daily_close(code, b.date, base, "base", conn)
            res.applied += 1
            res.changed.append(code)
    res.calls, res.seconds = client.request_count - calls0, time.monotonic() - t0
    return res


# ---------------------------------------------------------------- job adj-close
ADJ_REPORT_PATH = ROOT / "data" / "adj_close_report.csv"


@dataclass
class AdjChange:
    code: str
    date: date
    old_close: int | None
    old_src: str | None
    new_close: int | None
    new_src: str
    close_ext: int | None
    low: int | None
    high: int | None


@dataclass
class AdjCloseResult:
    targets: int = 0
    scanned: int = 0
    events: list[str] = field(default_factory=list)          # 9/14 무렵 이후 수정 이벤트가 있는 종목
    changes: list[AdjChange] = field(default_factory=list)
    still_out: list[Issue] = field(default_factory=list)       # 새 식으로도 저가~고가 밖
    adj_changed: list[str] = field(default_factory=list)      # 받은 수정 종가가 DB close_ext와 다름(다시 백필 필요)
    failed: list[tuple[str, str]] = field(default_factory=list)
    applied: int = 0
    calls: int = 0
    seconds: float = 0.0


def unadj_map(rows: list[DailyBar]) -> dict[date, int | None]:
    return {b.date: b.close for b in rows}


async def run_adj_close(client: KiwoomClient, store: Store, cfg: Config, *, codes: list[str] | None = None,
                        apply: bool = False, now: Callable[[], datetime] = now_kst,
                        progress_every: int = 250) -> AdjCloseResult:
    """수정 이벤트(증자·분할·병합)가 있던 종목의 정규장 종가를 수정 전 종가로 다시 계산한다.

    1) 종목마다 ka10081 upd_stkpc_tp=0 1쪽. aftermarket_start 이틀 전부터 DB close_ext(수정 종가)와 다른 날이
       있으면 수정 이벤트 종목.
    2) 그 종목은 수정주가 1쪽을 다시 받아 fix_series(unadj=…)로 계산하고 DB next_day·ext 봉과 비교한다.
       base·regular 봉은 건드리지 않는다. apply=False(기본)면 DB를 바꾸지 않는다.
    """
    res = AdjCloseResult()
    start = cfg.backfill.aftermarket_start
    since = start - timedelta(days=3)
    today = now().date()
    targets = codes or [s.code for s in store.universe() if s.kind == "common"]
    res.targets = len(targets)
    calls0, t0 = client.request_count, time.monotonic()
    for i, code in enumerate(targets, 1):
        if progress_every and i % progress_every == 0:
            print(f"[{i}/{len(targets)}] {time.monotonic() - t0:.0f}초 · 수정 이벤트 {len(res.events)}종목", flush=True)
        meta = store.daily_close_meta(code)
        if not meta:
            continue
        try:
            raw = await daily_bars(client, code, base_dt=today, adjusted=False, max_pages=1)
        except KiwoomError as exc:
            res.failed.append((code, str(exc)))
            continue
        res.scanned += 1
        unadj = unadj_map(raw)
        if not any(d >= since and d in meta and meta[d][1] is not None and c is not None and c != meta[d][1]
                   for d, c in unadj.items()):
            continue
        res.events.append(code)
        try:
            adj = await daily_bars(client, code, base_dt=today, max_pages=1)
        except KiwoomError as exc:
            res.failed.append((code, str(exc)))
            continue
        fixed, issues = fix_series(to_raw(adj), start, code, unadj=unadj)
        if adj_mismatch([fb for fb in fixed if fb.bar.date in meta], meta):
            res.adj_changed.append(code)
            continue
        out_dates = {x.date for x in issues}
        res.still_out += [x for x in issues if x.date in meta and meta[x.date][2] in ("next_day", "ext")]
        mine: list[AdjChange] = []
        for fb in fixed:
            m = meta.get(fb.bar.date)
            if m is None or fb.bar.date < start or m[2] not in ("next_day", "ext"):
                continue
            if fb.close_src == "next_day":
                new = (fb.bar.close, "next_day")
            elif fb.bar.date in out_dates:
                new = (m[1], "ext")                  # 새 식으로도 범위 밖: 원래 종가(ext)로 돌림
            else:
                continue                             # 마지막 봉 등: 그대로
            if (m[0], m[2]) != new:
                mine.append(AdjChange(code, fb.bar.date, m[0], m[2], new[0], new[1], m[1], m[3], m[4]))
        res.changes += mine
        if apply and mine:
            with store.transaction() as conn:
                for c in mine:
                    store.set_daily_close(code, c.date, c.new_close, c.new_src, conn)
            res.applied += len(mine)
    res.calls = client.request_count - calls0
    res.seconds = time.monotonic() - t0
    return res


def write_adj_report(res: AdjCloseResult, names: dict[str, str], path: Path = ADJ_REPORT_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["종목코드", "종목명", "날짜", "지금 종가", "지금 출처", "새 종가", "새 출처", "원래종가(close_ext)",
                    "저가", "고가"])
        for c in res.changes:
            w.writerow([c.code, names.get(c.code, ""), c.date.isoformat(), c.old_close, c.old_src, c.new_close,
                        c.new_src, c.close_ext, c.low, c.high])
