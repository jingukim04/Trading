"""`job finance`: DART 재무·감사의견 수집과 재무 탈락 판정(docs/design.md 3장).

1. 고유번호(corpCode.xml, 7일마다) → corp_map
2. 다중회사 주요계정: 100개씩 × request_plan(사업 3개 연도 + 분기·반기·1분기 2개 연도) → financials
3. 감사의견: 처음(표가 비었을 때)·--full-audit이면 전체, 그 뒤엔 최근 사업보고서 rcept_no가 바뀐 종목만
4. 판정(logic/finance.screen) → finance_screen, data/finance_report.csv

--screen-only면 1~3을 건너뛰고 DB만으로 4번(DART 호출 0).
"""

from __future__ import annotations

import csv
import logging
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from goldkey.config import ROOT, Config
from goldkey.dart.api import audit_rows, multi_accounts
from goldkey.dart.client import DartAuthError, DartClient, DartError, DartLimitReached
from goldkey.dart.corpcode import DART_DIR, load_corp_codes
from goldkey.db.store import Store
from goldkey.logic import finance as fin
from goldkey.logic.session import applies_to_day

log = logging.getLogger("goldkey.finance")

REPORT_PATH = ROOT / "data" / "finance_report.csv"
MAX_CONSECUTIVE_ERRORS = 5


@dataclass
class FinanceResult:
    trade_dt: object = None
    targets: int = 0
    corp_mapped: int = 0
    corp_downloaded: bool = False
    report_rows: int = 0
    audit_targets: int = 0
    audit_saved: int = 0
    calls: int = 0
    seconds: float = 0.0
    limit_hit: str = ""
    failed: list[tuple[str, str]] = field(default_factory=list)
    screens: list[fin.Screen] = field(default_factory=list)

    @property
    def counts(self) -> dict[str, int]:
        return dict(Counter(s.status for s in self.screens))


async def run_finance(dart: DartClient | None, store: Store, cfg: Config, *, now: datetime,
                      codes: list[str] | None = None, screen_only: bool = False, full_audit: bool = False,
                      dart_dir: Path = DART_DIR, report_path: Path | None = REPORT_PATH,
                      progress: Callable[[str], None] | None = None) -> FinanceResult:
    started = time.monotonic()
    res = FinanceResult()
    say = progress or (lambda m: print(m, flush=True))
    universe = store.universe()
    if codes:
        want = set(codes)
        universe = [s for s in universe if s.code in want]
    targets = [s.code for s in universe]
    res.targets = len(targets)

    if not screen_only:
        if dart is None:
            raise ValueError("DART 클라이언트가 없습니다(--screen-only가 아니면 필요).")
        try:
            await _collect(dart, store, cfg, targets, res, now=now, full_audit=full_audit, dart_dir=dart_dir, say=say)
        except DartLimitReached as exc:
            res.limit_hit = str(exc)
            say(f"멈춤: {exc} — 지금까지 받은 것으로 판정합니다.")
        res.calls = dart.request_count

    # ----- 판정(DB만) -----
    cmap = store.corp_map()
    fins = store.financials(targets)
    auds = store.audits(targets)
    ratio = cfg.finance.capital_impair_min_ratio
    res.screens = [fin.screen(s.code, fins.get(s.code, []), auds.get(s.code, []), managed=s.is_managed,
                              has_corp=s.code in cmap, min_ratio=ratio) for s in universe]
    res.trade_dt = applies_to_day(now, cfg.schedule.close, cfg.market.holidays)
    if codes:   # 일부 종목만 돌렸으면 그날 다른 종목 판정은 남긴다
        _, old = store.finance_screen(res.trade_dt)
        merged = {c: (v["passed"], v["status"], v["reasons"]) for c, v in old.items()}
        merged.update({sc.code: (sc.passed, sc.status, sc.reasons()) for sc in res.screens})
        store.replace_finance_screen(res.trade_dt, [(c, *v) for c, v in merged.items()])
    else:
        store.replace_finance_screen(res.trade_dt, [(sc.code, sc.passed, sc.status, sc.reasons())
                                                    for sc in res.screens])
    if report_path is not None:
        write_report(report_path, res.screens, {s.code: (s.name, s.market) for s in universe})
    res.seconds = time.monotonic() - started
    return res


async def _collect(dart: DartClient, store: Store, cfg: Config, targets: list[str], res: FinanceResult, *,
                   now: datetime, full_audit: bool, dart_dir: Path, say: Callable[[str], None]) -> None:
    entries, res.corp_downloaded = await load_corp_codes(dart, refresh_days=cfg.dart.corp_code_refresh_days,
                                                         dir_=dart_dir)
    if res.corp_downloaded or not store.corp_map():
        store.replace_corp_map((e.stock_code, e.corp_code, e.corp_name, e.modify_date) for e in entries)
    cmap = store.corp_map()
    mapped = [c for c in targets if c in cmap]
    res.corp_mapped = len(mapped)
    target_set = set(targets)
    say(f"고유번호 {len(entries)}개({'새로 받음' if res.corp_downloaded else '저장본'}) · 대상 {len(targets)} 중 "
        f"연결 {len(mapped)}")

    # ----- 주요계정 -----
    plan = fin.request_plan(now.date())
    batch = cfg.dart.multi_batch
    errors = 0
    for year, reprt in plan:
        got = 0
        for i in range(0, len(mapped), batch):
            chunk = mapped[i:i + batch]
            try:
                rows = await multi_accounts(dart, [cmap[c] for c in chunk], year, reprt)
                errors = 0
            except (DartAuthError, DartLimitReached):
                raise
            except DartError as exc:
                errors += 1
                res.failed.append((f"{year}/{reprt}/{i // batch + 1}", str(exc)))
                if errors >= MAX_CONSECUTIVE_ERRORS:
                    raise
                continue
            reps = [r for r in fin.build_reports(rows) if r.code in target_set]
            got += store.upsert_financials(reps)
        res.report_rows += got
        say(f"  주요계정 {year} {fin.REPORT_NAME[reprt]}: {got}종목")

    # ----- 감사의견 -----
    fins = store.financials(mapped)
    auds = store.audits(mapped)
    first = not auds
    todo = []
    for code in mapped:
        annual = fin.latest_annual(fins.get(code, []))
        if annual is None:
            continue
        have = next((a for a in auds.get(code, []) if a.bsns_year == annual.bsns_year), None)
        if full_audit or first or have is None or have.rcept_no != annual.rcept_no:
            todo.append((code, annual))
    res.audit_targets = len(todo)
    say(f"감사의견 대상 {len(todo)}종목" + (" (처음: 전체)" if first else "") + (" (--full-audit)" if full_audit else ""))
    errors = 0
    for n, (code, annual) in enumerate(todo, 1):
        try:
            rows = await audit_rows(dart, cmap[code], annual.bsns_year)
            errors = 0
        except (DartAuthError, DartLimitReached):
            raise
        except DartError as exc:
            errors += 1
            res.failed.append((code, str(exc)))
            if errors >= MAX_CONSECUTIVE_ERRORS:
                raise
            continue
        op = fin.combine_audit(code, annual.bsns_year, rows)
        # 다시 받을지는 '최근 사업보고서 rcept_no'로 정한다 → 자료가 없어도 그 rcept_no로 기록해 매주 다시 부르지 않음
        rec = fin.AuditOpinion(code=code, bsns_year=annual.bsns_year, rcept_no=annual.rcept_no,
                               opinion_raw=op.opinion_raw if op else "", opinion=op.opinion if op else None,
                               going_concern=op.going_concern if op else False, auditor=op.auditor if op else "")
        res.audit_saved += store.upsert_audits([rec])
        if n % 250 == 0:
            say(f"  감사의견 {n}/{len(todo)}")


# ------------------------------------------------------------------ 보고서
REPORT_COLUMNS = ["code", "name", "market", "status", "passed", "fails", "unknown", "warnings",
                  "op_year1", "op_income1", "op_year0", "op_income0", "op_fs", "annual_rcept_no",
                  "cap_report", "cap_period_end", "total_equity", "capital_stock", "impair_ratio", "cap_fs",
                  "turnaround", "interim_report", "interim_period_end", "interim_op_income_cum", "interim_fs",
                  "audit_year", "audit_opinion", "audit_raw", "going_concern", "note", "managed", "reason_text"]


def report_row(sc: fin.Screen, name: str, market: str) -> dict:
    r = sc.reasons()
    ops = list((r.get("op_income") or {}).items())
    cap = r.get("capital") or {}
    au = r.get("audit") or {}
    it = r.get("interim") or {}
    return {
        "code": sc.code, "name": name, "market": market, "status": sc.status, "passed": int(sc.passed),
        "fails": ";".join(fin.FAIL_LABEL[f] for f in sc.fails),
        "unknown": ";".join(fin.UNKNOWN_LABEL.get(u, u) for u in sc.unknowns),
        "warnings": ";".join(sc.warnings),
        "op_year1": ops[0][0] if ops else "", "op_income1": ops[0][1] if ops else "",
        "op_year0": ops[1][0] if len(ops) > 1 else "", "op_income0": ops[1][1] if len(ops) > 1 else "",
        "op_fs": r.get("op_fs") or "", "annual_rcept_no": (r.get("annual") or {}).get("rcept_no") or "",
        "cap_report": cap.get("report", ""), "cap_period_end": cap.get("period_end") or "",
        "total_equity": cap.get("equity", ""), "capital_stock": cap.get("capital", ""),
        "impair_ratio": cap.get("ratio", ""), "cap_fs": cap.get("fs") or "",
        "turnaround": int("turnaround" in sc.warnings), "interim_report": it.get("report", ""),
        "interim_period_end": it.get("period_end") or "", "interim_op_income_cum": it.get("op_income_cum", ""),
        "interim_fs": it.get("fs") or "",
        "audit_year": au.get("year", ""), "audit_opinion": au.get("opinion") or "", "audit_raw": au.get("raw", ""),
        "going_concern": int("going_concern" in sc.warnings), "note": r.get("note", ""), "managed": int(bool(r.get("managed"))),
        "reason_text": fin.reason_text(r),
    }


def write_report(path: Path, screens: list[fin.Screen], names: dict[str, tuple[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    order = {"fail": 0, "unknown": 1, "pass": 2}
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=REPORT_COLUMNS)
        w.writeheader()
        for sc in sorted(screens, key=lambda s: (order[s.status], s.code)):
            nm, mk = names.get(sc.code, ("", ""))
            w.writerow(report_row(sc, nm, mk))


def summary_lines(res: FinanceResult) -> list[str]:
    c = res.counts
    fails = Counter(f for s in res.screens for f in s.fails)
    unknowns = Counter(u for s in res.screens if s.status == "unknown" for u in s.unknowns)
    warns = Counter(w for s in res.screens for w in s.warnings)
    lines = [f"적용 거래일 {res.trade_dt} · 대상 {res.targets} · 통과 {c.get('pass', 0)} · 탈락 {c.get('fail', 0)} · "
             f"재무 확인 불가(통과) {c.get('unknown', 0)}"]
    lines.append("  탈락 사유별(중복 포함): " + (", ".join(f"{fin.FAIL_LABEL[k]} {fails[k]}"
                                                    for k in fin.FAIL_LABEL if fails.get(k)) or "-"))
    only = Counter(s.fails[0] for s in res.screens if len(s.fails) == 1)
    lines.append("  그 사유 하나로만 탈락: " + (", ".join(f"{fin.FAIL_LABEL[k]} {only[k]}"
                                                  for k in fin.FAIL_LABEL if only.get(k)) or "-"))
    lines.append("  확인 불가 이유별: " + (", ".join(f"{fin.UNKNOWN_LABEL.get(k, k)} {v}"
                                               for k, v in unknowns.most_common()) or "-"))
    ta = [s for s in res.screens if "turnaround" in s.warnings]
    lines.append(f"  흑자전환(영업손실 2년이지만 올해 누적 흑자, 탈락에서 뺌) {len(ta)} · 그중 지금 통과 "
                 f"{sum(s.passed for s in ta)} · 경고: 계속기업 불확실성 {warns.get('going_concern', 0)}")
    lines.append(f"  감사의견 자료 없음(통과 처리, note) {sum(s.evidence.get('note') == fin.NOTE_NO_AUDIT for s in res.screens)}")
    return lines
