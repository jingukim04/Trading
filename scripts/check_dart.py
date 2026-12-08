"""DART 키·응답 확인. 키는 출력하지 않는다.

  uv run python scripts/check_dart.py            # 키 확인 + 계정명 확인 + 예시 종목 숫자
  uv run python scripts/check_dart.py 005930 …   # 이 종목들만 숫자 출력

1. 키 동작: 삼성전자 2025 사업보고서 주요계정 1회(status 000이면 '키 정상').
2. 계정명: 판정에 쓰는 account_nm(영업이익·자본총계·자본금)이 사업보고서·3분기 응답에 그대로 있는지.
   없으면 [다름]을 출력하고 rc 3 — 코드를 고치기 전에 사람이 확인한다.
3. 삼성전자, 관리종목 1개, 영업손실·자본잠식·감사의견 탈락 각 1개(finance_screen 최근 판정)에서 고른 종목을
   DART에서 다시 받아 연도별 영업이익, 자본총계·자본금·잠식률, 감사의견 원문, 보고서 링크를 출력한다.
   DART 사이트(dart.fss.or.kr)에서 같은 보고서를 열어 비교한다.
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from _common import setup_logging
from goldkey.clock import now_kst
from goldkey.config import ConfigError, load_config, load_dart_key
from goldkey.dart import DartClient, DartError
from goldkey.dart.api import audit_rows, multi_accounts
from goldkey.db.store import Store
from goldkey.logic import finance as fin

NEED = (fin.ACC_OP, fin.ACC_EQUITY, fin.ACC_CAPITAL)
VIEWER = "https://dart.fss.or.kr/dsaf001/main.do?rcpNo="


def eok(v: int | None) -> str:
    return "-" if v is None else f"{v / 1e8:,.1f}억"


async def check_accounts(dart: DartClient, corp: str, year: str, reprt: str) -> bool:
    rows = await multi_accounts(dart, [corp], year, reprt)
    if not rows:
        print(f"  [확인] {year} {fin.REPORT_NAME[reprt]}: 자료 없음(013)")
        return True
    names = {r.account_nm for r in rows}
    ok = True
    for n in NEED:
        hit = n in names
        ok &= hit
        print(f"  [{'맞음' if hit else '다름'}] {year} {fin.REPORT_NAME[reprt]} account_nm '{n}'")
    print(f"         받은 계정명: {', '.join(sorted(names))}")
    return ok


async def show(dart: DartClient, store: Store, cfg, code: str, label: str) -> None:
    s = store.stock(code)
    corp = store.corp_map().get(code)
    print(f"\n[{label}] {code} {s.name if s else ''}" + (" · 관리종목" if s and s.is_managed else ""))
    if not corp:
        print("  DART 고유번호 없음(외국기업 등) → 재무 확인 불가")
        return
    rows = []
    for year, reprt in fin.request_plan(now_kst().date()):
        rows += await multi_accounts(dart, [corp], year, reprt)
    reps = fin.build_reports(rows)
    an = fin.latest_annual(reps)
    if an:
        pe = an.period_end
        print(f"  최근 사업보고서 {an.bsns_year}(기말 {pe}) {VIEWER}{an.rcept_no}")
        print(f"    영업이익({an.fs_div_op}) 당기 {eok(an.op_income)} ({an.op_income:,}원)" if an.op_income is not None
              else "    영업이익 없음")
        if an.op_income_prev is not None:
            print(f"    영업이익({an.fs_div_op}) 전기 {eok(an.op_income_prev)} ({an.op_income_prev:,}원)")
    else:
        print("  사업보고서 없음")
    bal = fin.latest_balance(reps)
    if bal:
        ratio = 1 - bal.total_equity / bal.capital_stock if bal.capital_stock else None
        print(f"  자본: {bal.label}(기말 {bal.period_end}, {bal.fs_div_bs}) {VIEWER}{bal.rcept_no}")
        print(f"    자본총계 {eok(bal.total_equity)} ({bal.total_equity:,}원) · 자본금 {eok(bal.capital_stock)} "
              f"({bal.capital_stock:,}원) · " + ("잠식률 -" if ratio is None else
                                            f"잠식률 {ratio * 100:.1f}%" if ratio > 0 else "잠식 없음"))
    if an:
        arows = await audit_rows(dart, corp, an.bsns_year)
        cur = [r for r in arows if "당기" in "".join(r.bsns_year.split())]
        print(f"  감사의견({an.bsns_year} 사업보고서 당기 행 {len(cur)}줄):")
        for r in cur:
            em = " ".join(r.emphs_matter.split())[:80]
            print(f"    {r.adtor} · {r.adt_opinion} · 강조사항: {em}")
        a = fin.combine_audit(code, an.bsns_year, arows)
        sc = fin.screen(code, reps, [a] if a else [], managed=bool(s and s.is_managed), has_corp=True,
                        min_ratio=cfg.finance.capital_impair_min_ratio)
    else:
        sc = fin.screen(code, reps, [], managed=bool(s and s.is_managed), has_corp=True,
                        min_ratio=cfg.finance.capital_impair_min_ratio)
    print(f"  → 판정 {sc.status}" + (f" · 탈락: {fin.reason_text(sc.reasons())}" if sc.fails else "")
          + (f" · 확인 불가: {', '.join(fin.UNKNOWN_LABEL.get(u, u) for u in sc.unknowns)}" if sc.unknowns else "")
          + (" · 경고: 계속기업" if sc.warnings else ""))


def pick_examples(store: Store) -> list[tuple[str, str]]:
    out = [("005930", "삼성전자")]
    _, rows = store.finance_screen()
    corp = store.corp_map()
    managed = next((s.code for s in store.universe() if s.is_managed and s.code in corp
                    and "거래정지" not in s.audit_info), None)
    if managed:
        out.append((managed, "관리종목"))
    if not rows:
        print("finance_screen이 비어 있습니다. 탈락 예시는 job finance를 돌린 뒤에 나옵니다.")
        return out
    for key, label in (("op_loss_2y", "영업손실 2년 탈락"), ("capital_impair", "자본잠식 탈락"), ("audit", "감사의견 탈락")):
        # 그 사유 하나로만 탈락한 종목을 먼저(관리종목이 아닌 것)
        cands = sorted(c for c, v in rows.items() if key in v["reasons"]["fails"])
        alone = [c for c in cands if rows[c]["reasons"]["fails"] == [key]]
        if alone or cands:
            out.append(((alone or cands)[0], label))
        else:
            print(f"{label} 종목 없음")
    return out


async def main(codes: list[str]) -> int:
    cfg = load_config()
    with Store.open(cfg) as store:
        async with DartClient(load_dart_key(), cfg.dart, usage=lambda d: store.api_usage_add(d, "dart")) as dart:
            print("[키 확인]")
            rows = await multi_accounts(dart, ["00126380"], "2025", fin.ANNUAL)
            print(f"  키 정상(삼성전자 2025 사업보고서 주요계정 {len(rows)}줄)")
            print("[계정명 확인]")
            ok = await check_accounts(dart, "00126380", "2025", fin.ANNUAL)
            ok &= await check_accounts(dart, "00126380", str(now_kst().year), fin.Q3)
            if not ok:
                print("\n계정명이 예상과 다릅니다. 코드를 고치기 전에 확인이 필요합니다.")
                return 3
            if not store.corp_map():
                print("corp_map이 비어 있습니다. job finance를 먼저 돌리세요.")
                return 1
            examples = [(c, "지정") for c in codes] if codes else pick_examples(store)
            for code, label in examples:
                await show(dart, store, cfg, code, label)
            print(f"\nDART 호출 {dart.request_count}회(오늘 누계 {store.api_usage(now_kst().date(), 'dart')})")
    return 0


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("codes", nargs="*")
    a = p.parse_args()
    setup_logging()
    try:
        sys.exit(asyncio.run(main(a.codes)))
    except (ConfigError, DartError) as exc:
        print(f"실패: {exc}", file=sys.stderr)
        sys.exit(1)
