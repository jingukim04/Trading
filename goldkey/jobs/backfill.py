"""최초 설치용 백필: 전 종목 일봉 3년치(ka10081)와 상장 이후 월봉(ka10083)을 받아 저장하고 지표를 계산한다.

- 대상: 코스피·코스닥 보통주(ETF·ETN·스팩·우선주·리츠 등 제외, logic/universe.py)
- 종목 하나를 받을 때마다 일봉·월봉·고가 계단·chart_stats·진행 기록을 한 트랜잭션으로 저장한다.
  중간에 멈추면(Ctrl+C, 오류) 끝난 종목은 남고, 다시 실행하면 남은 종목부터 이어서 받는다.
- 평일 bar_complete_after(20:10) 전이면 오늘 일봉은 덜 끝난 값이라 저장하지 않는다(애프터마켓이 20:00까지).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime

from goldkey.config import Config
from goldkey.clock import now_kst
from goldkey.db.store import StockRow, Store
from goldkey.jobs import indicators
from goldkey.kiwoom import KiwoomClient, KiwoomError
from goldkey.kiwoom.rest import DailyBar, daily_bars, monthly_bars, stock_list
from goldkey.logic.bars import Bar
from goldkey.logic.regular_close import fix_series
from goldkey.logic.universe import classify, market_of

log = logging.getLogger("goldkey.backfill")

LIST_MARKETS = ("0", "10")  # ka10099 mrkt_tp: 코스피 목록(ETF 등 섞임), 코스닥


class BackfillAborted(Exception):
    pass


@dataclass
class BackfillResult:
    targets: int = 0
    skipped_done: int = 0
    done: int = 0
    failed: list[tuple[str, str]] = field(default_factory=list)
    close_issues: list = field(default_factory=list)   # 정규장 종가로 못 고친 봉(logic.regular_close.Issue)
    not_in_universe: list[str] = field(default_factory=list)
    calls: int = 0
    seconds: float = 0.0


def to_bar(b: DailyBar) -> Bar:
    return Bar(date=b.date, open=b.open, high=b.high, low=b.low, close=b.close, volume=b.volume,
               value_krw=b.value_krw)


def years_before(d: date, years: int) -> date:
    try:
        return d.replace(year=d.year - years)
    except ValueError:  # 2월 29일
        return d.replace(year=d.year - years, day=28)


def complete_bars(bars: list[Bar], now: datetime, complete_after) -> list[Bar]:
    """평일 complete_after 전이면 오늘 봉을 뺀다."""
    today = now.date()
    if now.weekday() < 5 and now.time() < complete_after:
        return [b for b in bars if b.date != today]
    return bars


MIN_LIST_ROWS = 1000   # 목록이 이보다 작으면 비정상 응답으로 보고 '없어진 종목' 처리를 하지 않음


async def refresh_stock_list(client: KiwoomClient, store: Store, *, deactivate: bool = False,
                             new_codes: list[str] | None = None, gone_codes: list[str] | None = None,
                             ) -> dict[str, int]:
    """ka10099로 종목 목록을 받아 종류를 판정해 stocks에 저장한다. 종류별 개수를 돌려준다.

    deactivate: 목록에서 없어진 종목을 active=0으로(상장폐지 등, 목록이 MIN_LIST_ROWS 이상일 때만).
    new_codes·gone_codes: 넘기면 새로 생긴 종목·없어진 종목 코드를 채운다.
    """
    before = store.stock_codes()
    rows: list[StockRow] = []
    for mk in LIST_MARKETS:
        for s in await stock_list(client, mk):
            kind = classify(s.code, s.name, s.market_code, s.company_class)
            rows.append(StockRow(
                code=s.code, name=s.name, market=market_of(s.market_code), market_code=s.market_code,
                kind=kind, listed_dt=s.listed_dt, list_count=s.list_count, state=s.state,
                audit_info=s.audit_info, order_warning=s.order_warning, up_name=s.up_name,
                company_class=s.company_class, is_managed="관리종목" in (s.state + s.audit_info),
            ))
    store.upsert_stocks(rows)
    if new_codes is not None:
        new_codes.extend(sorted(r.code for r in rows if r.code not in before))
    if deactivate and len(rows) >= MIN_LIST_ROWS:
        gone = store.deactivate_missing(r.code for r in rows)
        if gone_codes is not None:
            gone_codes.extend(gone)
    counts: dict[str, int] = {}
    for r in rows:
        counts[r.kind] = counts.get(r.kind, 0) + 1
    return counts


def _fmt_secs(sec: float) -> str:
    sec = int(sec)
    return f"{sec // 3600}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


def default_progress(i: int, n: int, stock: StockRow, info: str, elapsed: float, eta: float | None) -> None:
    pct = i / n * 100 if n else 100.0
    eta_s = f"  남은 시간 약 {_fmt_secs(eta)}" if eta is not None else ""
    print(f"[{i:>{len(str(n))}}/{n}] {pct:5.1f}%  {stock.code} {stock.name}  {info}  경과 {_fmt_secs(elapsed)}{eta_s}",
          flush=True)


async def run_backfill(
    client: KiwoomClient,
    store: Store,
    cfg: Config,
    *,
    codes: list[str] | None = None,
    limit: int | None = None,
    redo: bool = False,
    refresh_list: bool = True,
    now: Callable[[], datetime] = now_kst,
    progress: Callable[[int, int, StockRow, str, float, float | None], None] = default_progress,
) -> BackfillResult:
    result = BackfillResult()
    started = time.monotonic()
    calls_before = client.request_count

    if refresh_list or not store.universe():
        counts = await refresh_stock_list(client, store)
        print("종목 목록(ka10099): " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())), flush=True)

    universe = {s.code: s for s in store.universe()}
    if codes:
        targets = []
        for c in codes:
            if c in universe:
                targets.append(universe[c])
            else:
                result.not_in_universe.append(c)
                s = store.stock(c)
                why = f"{s.name}, 종류 {s.kind}" if s else "목록에 없음"
                print(f"건너뜀: {c} ({why}) — 백필 대상은 코스피·코스닥 보통주만", flush=True)
    else:
        targets = list(universe.values())

    if redo:
        store.reset_backfill([t.code for t in targets])
    done = store.backfill_done_codes()
    pending = [t for t in targets if t.code not in done]
    result.skipped_done = len(targets) - len(pending)
    if limit is not None:
        pending = pending[:limit]
    result.targets = len(pending)
    if result.skipped_done:
        print(f"이미 받은 종목 {result.skipped_done}개는 건너뛰고 {len(pending)}개를 받습니다.", flush=True)

    bf = cfg.backfill
    run_now = now()
    today = run_now.date()
    since = years_before(today, bf.daily_years)
    consecutive_errors = 0
    loop_started = time.monotonic()

    for i, stock in enumerate(pending, start=1):
        try:
            d_raw = await daily_bars(client, stock.code, base_dt=today, since=since, max_pages=bf.daily_max_pages)
            # 수정 전 종가 1쪽(600봉, 애프터마켓 시작일 포함): 수정주가 pred_pre가 수정 전 값이라 정규장 종가 계산에 씀
            d_unadj = await daily_bars(client, stock.code, base_dt=today, adjusted=False, max_pages=1)
            m_raw = await monthly_bars(client, stock.code, base_dt=today, max_pages=bf.monthly_max_pages)
        except (KiwoomError, ValueError) as exc:
            consecutive_errors += 1
            result.failed.append((stock.code, str(exc)))
            store.mark_backfill_error(stock.code, str(exc))
            log.warning("%s %s 실패: %s", stock.code, stock.name, exc)
            if consecutive_errors >= bf.max_consecutive_errors:
                raise BackfillAborted(f"연속 {consecutive_errors}번 실패해 멈춤. 마지막 오류: {exc}") from exc
            continue
        consecutive_errors = 0

        # 정규장 종가로 고친다(오늘 덜 끝난 봉도 전날 정규장 종가 계산엔 쓰고, 저장은 complete_bars 기준).
        from goldkey.jobs.regular_close import keep_base, to_raw, unadj_map
        fixed_all, close_issues = fix_series(to_raw(d_raw), bf.aftermarket_start, stock.code,
                                             unadj=unadj_map(d_unadj))
        keep = {b.date for b in complete_bars([fb.bar for fb in fixed_all], run_now, bf.bar_complete_after)}
        fixed = keep_base([fb for fb in fixed_all if fb.bar.date in keep], store.daily_close_meta(stock.code))
        result.close_issues += [x for x in close_issues if x.date in keep]
        daily = [fb.bar for fb in fixed]
        monthly = [to_bar(b) for b in m_raw]
        stats, ladder = indicators.compute(stock.code, daily, monthly, cfg.three_beat, cfg.leader)

        with store.transaction() as conn:
            store.replace_daily(stock.code, fixed, conn)
            store.replace_monthly(stock.code, monthly, conn)
            store.replace_ladder(stock.code, ladder, conn)
            if stats is not None:
                store.save_chart_stats(stats, conn)
            store.mark_backfill_done(
                stock.code, daily_rows=len(daily), monthly_rows=len(monthly),
                first_daily=min((b.date for b in daily), default=None),
                first_monthly=min((b.date for b in monthly), default=None), conn=conn)
        result.done += 1

        elapsed = time.monotonic() - loop_started
        eta = elapsed / i * (len(pending) - i)
        first_m = min((b.date for b in monthly), default=None)
        info = f"일봉 {len(daily)} · 월봉 {len(monthly)}" + (f"(첫 달 {first_m:%Y-%m})" if first_m else "")
        progress(i, len(pending), stock, info, time.monotonic() - started, eta)

    result.calls = client.request_count - calls_before
    result.seconds = time.monotonic() - started
    remaining = len([t for t in targets if t.code not in store.backfill_done_codes()])
    print(f"\n끝: 받음 {result.done}, 실패 {len(result.failed)}, 남은 종목 {remaining}, "
          f"키움 호출 {result.calls}회, 걸린 시간 {_fmt_secs(result.seconds)}", flush=True)
    if result.done:
        per = (time.monotonic() - loop_started) / result.done
        print(f"종목당 평균 {per:.1f}초 → 대상 {len(universe)}종목 전체면 약 {_fmt_secs(per * len(universe))}", flush=True)
    return result
