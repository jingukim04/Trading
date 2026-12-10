"""명령 진입점.

  uv run python -m goldkey init-db
  uv run python -m goldkey job backfill [--limit N] [--codes 005930,000660] [--redo] [--no-list]
  uv run python -m goldkey job indicators [--codes 005930,000660]   # 키움 호출 없이 지표만 다시 계산
  uv run python -m goldkey job themes      # 키움 테마 캐시(ka90001 → ka90002) 다시 받기
  uv run python -m goldkey job daily       # 밤 일봉 갱신(평일 20:10 뒤, 약 11분)
  uv run python -m goldkey job base-close  # 아침: 마지막 봉 종가를 ka10095 기준가(정규장 종가)로
  uv run python -m goldkey job regular-close  # 한 번: 2026-09-14 이후 일봉 종가를 정규장 종가로
  uv run python -m goldkey job stocks      # 종목 목록(ka10099)만 갱신, 없어진 종목은 active=0
  uv run python -m goldkey job finance [--codes …] [--screen-only] [--full-audit] [--queued]   # DART 재무·감사의견 → 재무 탈락 판정
  uv run python -m goldkey job disclosures [--date YYYYMMDD] [--reclassify [--days N]]   # 그날 공시 전체·뉴스 21일 삭제
  uv run python -m goldkey run             # 주도센터 창
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from goldkey.config import ROOT, ConfigError, load_config, load_kiwoom_credentials
from goldkey.dart.client import DartError
from goldkey.db.store import Store
from goldkey.kiwoom import KiwoomClient, KiwoomError
from goldkey.logging_setup import redact, setup_logging

THEMES_DIR = ROOT / "data" / "themes"     # 테마 CSV(개인 용도, git 제외)


def _setup_logging() -> None:
    setup_logging()     # 비밀값(crtfc_key·appkey·secretkey·토큰) 가림 포매터 포함


async def _stocks() -> int:
    from goldkey.jobs.backfill import refresh_stock_list

    cfg = load_config()
    with Store.open(cfg) as store:
        run_id = store.job_start("stocks")
        status, message = "failed", ""
        try:
            new, gone = [], []
            async with KiwoomClient(load_kiwoom_credentials(), cfg.kiwoom, exchange=cfg.exchange) as client:
                counts = await refresh_stock_list(client, store, deactivate=True, new_codes=new, gone_codes=gone)
            print(f"종목 목록 갱신: {', '.join(f'{k} {v}' for k, v in sorted(counts.items()))}")
            desc = [(c, store.stock(c)) for c in new]
            print(f"  새로 생긴 종목 {len(new)}개" + (": " + ", ".join(f"{c} {s.name}({s.kind})" if s else c
                                                         for c, s in desc[:30]) if new else ""))
            print(f"  목록에서 없어진 종목 {len(gone)}개(active=0)" + (": " + ", ".join(gone[:30]) if gone else ""))
            status, message = "ok", f"new={len(new)} gone={len(gone)}"
            return 0
        finally:
            store.job_finish(run_id, status, message)


async def _finance(args: argparse.Namespace) -> int:
    from goldkey.clock import now_kst
    from goldkey.config import load_dart_key
    from goldkey.dart import DartClient
    from goldkey.jobs.finance import REPORT_PATH, run_finance, summary_lines

    cfg = load_config()
    codes = [c.strip() for c in args.codes.split(",") if c.strip()] if args.codes else None
    with Store.open(cfg) as store:
        if args.queued:      # 정기공시를 본 종목만(5단계, auto night)
            codes = store.queued_finance()
            if not codes:
                print("재무 다시 받기 대기 종목 없음")
                return 0
            print(f"정기공시를 본 {len(codes)}종목 재무 다시 받기: {', '.join(codes[:30])}")
        run_id = store.job_start("finance")
        status, message = "failed", ""
        try:
            if args.screen_only:
                res = await run_finance(None, store, cfg, now=now_kst(), codes=codes, screen_only=True)
            else:
                async with DartClient(load_dart_key(), cfg.dart,
                                      usage=lambda d: store.api_usage_add(d, "dart")) as dart:
                    res = await run_finance(dart, store, cfg, now=now_kst(), codes=codes,
                                            full_audit=args.full_audit)
            print()
            for line in summary_lines(res):
                print(line)
            if not args.screen_only:
                print(f"DART 호출 {res.calls}회(오늘 누계 {store.api_usage(now_kst().date(), 'dart')}) · "
                      f"주요계정 {res.report_rows}건 · 감사의견 {res.audit_saved}/{res.audit_targets} · "
                      f"실패 {len(res.failed)} · {res.seconds / 60:.1f}분")
                for what, why in res.failed[:20]:
                    print(f"  실패 {what}: {why}")
            else:
                print(f"DB만으로 판정(DART 호출 없음) · {res.seconds:.1f}초")
            print(f"  → {REPORT_PATH}")
            c = res.counts
            message = (f"pass={c.get('pass', 0)} fail={c.get('fail', 0)} unknown={c.get('unknown', 0)} "
                       f"calls={res.calls} failed={len(res.failed)}" + (" limit" if res.limit_hit else ""))
            rc = 2 if (res.failed or res.limit_hit) else 0
            if rc == 0 and not args.screen_only and (args.queued or not codes):
                store.mark_finance_done(codes if args.queued else None)   # 전체 실행이면 대기도 모두 끝
            status = "ok" if rc == 0 else "partial"
            return rc
        except (asyncio.CancelledError, KeyboardInterrupt):
            status, message = "stopped", "사용자 중단"
            print("\n중단: 받은 것은 저장됐습니다. 같은 명령으로 다시 실행하면 감사의견은 남은 종목만 받습니다.")
            return 130
        finally:
            store.job_finish(run_id, status, redact(message))


async def _disclosures(args: argparse.Namespace) -> int:
    from datetime import datetime, timedelta

    from goldkey.clock import now_kst
    from goldkey.config import load_dart_key
    from goldkey.dart import DartClient
    from goldkey.jobs.disclosures import reclassify, run_disclosures, summary_lines

    cfg = load_config()
    with Store.open(cfg) as store:
        if args.reclassify:
            since = now_kst().date() - timedelta(days=args.days)
            changed, alerts = reclassify(store, cfg, since=since)
            print(f"{since} 이후 공시 다시 분류(DART 호출 없음): 바뀜 {sum(changed.values())}건 "
                  + (", ".join(f"{k} {v}" for k, v in sorted(changed.items())) or ""))
            if alerts:
                print("중요 판정·코멘트(alerts): " + ", ".join(f"{k} {v}" for k, v in sorted(alerts.items())))
            return 0
        day = datetime.strptime(args.date, "%Y%m%d").date() if args.date else now_kst().date()
        src = "manual" if args.date else "night"
        run_id = store.job_start("disclosures", day)
        status, message = "failed", ""
        try:
            async with DartClient(load_dart_key(), cfg.dart, usage=lambda d: store.api_usage_add(d, "dart")) as dart:
                r = await run_disclosures(dart, store, cfg, day=day, src=src, now=now_kst)
            names = {s.code: s.name for s in store.universe()}
            for line in summary_lines(r, names):
                print(line)
            c = r.collect
            message = f"new={len(c.new)} day={r.total_day} queued={len(set(c.queued))} calls={r.calls}"
            rc = 2 if (c.limit_hit or c.missing) else 0
            status = "ok" if rc == 0 else "partial"
            return rc
        finally:
            store.job_finish(run_id, status, redact(message))


async def _backfill(args: argparse.Namespace) -> int:
    from goldkey.jobs.backfill import BackfillAborted, run_backfill

    cfg = load_config()
    codes = [c.strip() for c in args.codes.split(",") if c.strip()] if args.codes else None
    with Store.open(cfg) as store:
        run_id = store.job_start("backfill")
        status, message = "failed", ""
        try:
            async with KiwoomClient(load_kiwoom_credentials(), cfg.kiwoom, exchange=cfg.exchange) as client:
                res = await run_backfill(client, store, cfg, codes=codes, limit=args.limit, redo=args.redo,
                                         refresh_list=not args.no_list)
            status = "ok" if not res.failed else "partial"
            message = f"done={res.done} failed={len(res.failed)} calls={res.calls}"
            for code, err in res.failed[:20]:
                print(f"  실패 {code}: {err}")
            return 0 if not res.failed else 2
        except BackfillAborted as exc:
            message = str(exc)
            print(f"멈춤: {exc}\n끝난 종목은 저장됐습니다. 원인을 고친 뒤 같은 명령으로 다시 실행하면 이어서 받습니다.")
            return 1
        except (asyncio.CancelledError, KeyboardInterrupt):
            status, message = "stopped", "사용자 중단"
            print("\n중단: 끝난 종목은 저장됐습니다. 같은 명령으로 다시 실행하면 이어서 받습니다.")
            return 130
        finally:
            store.job_finish(run_id, status, message)


def _indicators(args: argparse.Namespace) -> int:
    import time

    from goldkey.jobs.indicators import recompute_all

    cfg = load_config()
    codes = [c.strip() for c in args.codes.split(",") if c.strip()] if args.codes else None
    with Store.open(cfg) as store:
        run_id = store.job_start("indicators")
        started = time.monotonic()
        try:
            done, skipped = recompute_all(store, cfg, codes)
        except BaseException as exc:
            store.job_finish(run_id, "failed", str(exc))
            raise
        store.job_finish(run_id, "ok", f"done={done} skipped={skipped}")
    print(f"끝: 계산 {done}종목, 일봉 없어 건너뜀 {skipped}종목, {time.monotonic() - started:.0f}초 (키움 호출 없음)")
    return 0


async def _themes() -> int:
    from goldkey.clock import now_kst
    from goldkey.jobs.themes import print_progress, refresh_themes

    cfg = load_config()
    with Store.open(cfg) as store:
        run_id = store.job_start("themes")
        try:
            async with KiwoomClient(load_kiwoom_credentials(), cfg.kiwoom, exchange=cfg.exchange) as client:
                res = await refresh_themes(client, store, cfg, today=now_kst().date(), progress=print_progress)
        except BaseException as exc:
            store.job_finish(run_id, "failed", str(exc))
            raise
        store.job_finish(run_id, "ok" if not res.failed else "partial",
                         f"themes={res.themes} members={res.members} failed={len(res.failed)} calls={res.calls}")
    print(f"끝: 테마 {res.themes}개, 구성종목 {res.members}건, 실패 {len(res.failed)}, "
          f"키움 호출 {res.calls}회, {res.seconds:.0f}초")
    return 0 if not res.failed else 2


def _print_issues(issues, names: dict[str, str]) -> None:
    from goldkey.jobs.regular_close import ISSUES_PATH, write_issues

    if not issues:
        return
    write_issues(issues, names=names)
    print(f"정규장 종가로 못 고친 봉 {len(issues)}개(저가~고가 밖, 그대로 둠) → {ISSUES_PATH}")
    for i in issues[:30]:
        print(f"  {i.code} {names.get(i.code, '')} {i.date} 원래 {i.close_ext} 추정 {i.estimate} "
              f"범위 {i.low}~{i.high}")


async def _close_job(args: argparse.Namespace) -> int:
    from goldkey.jobs import indicators
    from goldkey.jobs.daily import run_daily
    from goldkey.jobs.regular_close import run_adj_close, run_base_close, run_regular_close, write_adj_report

    cfg = load_config()
    codes = [c.strip() for c in args.codes.split(",") if c.strip()] if getattr(args, "codes", None) else None
    with Store.open(cfg) as store:
        names = {s.code: s.name for s in store.universe()}
        run_id = store.job_start(args.job)
        status, message, rc = "failed", "", 1
        try:
            async with KiwoomClient(load_kiwoom_credentials(), cfg.kiwoom, exchange=cfg.exchange) as client:
                if args.job == "daily":
                    r = await run_daily(client, store, cfg, codes=codes, redo=args.redo)
                    print(f"\n끝: 마지막 봉 {r.target_day}"
                          + (" (20:10 전이라 오늘 봉은 넣지 않음)" if r.today_excluded else "")
                          + f" · 대상 {r.targets} · 처리 {r.done} · 이미 채움 {r.skipped_done} · 새 봉 {r.new_bars} · "
                          f"정규장 종가로 고침 {r.fixed_bars} · 지표 다시 계산 {r.recomputed} · 실패 {len(r.failed)} · "
                          f"키움 호출 {r.calls}회 · {r.seconds / 60:.1f}분")
                    if client.rate_limited:
                        print(f"키움 호출 한도 오류(429·1700~1702) {client.rate_limited}번 · 간격 최대 "
                              f"{client.max_interval_seen:.3f}초 · 끝날 때 {client.interval:.3f}초")
                    if r.retried:
                        print(f"첫 바퀴 실패 {r.retried}종목을 다시 받음 · 그중 성공 {r.retried_ok}")
                    if r.failed:
                        print(f"실패 종목 {len(r.failed)}개(다시 받아도 실패):")
                        for code, why in r.failed:
                            print(f"  {code} {names.get(code, '')} {why}")
                    if r.adj_changed:
                        print(f"수정주가가 바뀐 종목 {len(r.adj_changed)}개 · 다시 백필 {len(r.adj_redone)}"
                              + (f": {', '.join(f'{c} {names.get(c, "")}'.strip() for c in r.adj_redone[:20])}"
                                 if r.adj_redone else "")
                              + (f" · 실패 {len(r.adj_redo_failed)}" if r.adj_redo_failed else ""))
                        for code, why in r.adj_redo_failed[:20]:
                            print(f"  다시 백필 실패 {code} {names.get(code, '')} {why}")
                        rest = [c for c in r.adj_changed if c not in r.adj_redone]
                        if rest:
                            print(f"  남은 {len(rest)}개 → job backfill --codes {','.join(rest[:20])} --redo --no-list")
                    if r.need_backfill:
                        print(f"일봉이 없는 종목 {len(r.need_backfill)}개(새 상장 등) · 백필 {len(r.new_listed_done)}"
                              + (f": {', '.join(f'{c} {names.get(c, "")}'.strip() for c in r.new_listed_done[:20])}"
                                 if r.new_listed_done else "")
                              + (f" · 백필 실패 {len(r.new_listed_failed)}" if r.new_listed_failed else ""))
                        rest = len(r.need_backfill) - len(r.new_listed_done) - len(r.new_listed_failed)
                        if rest > 0:
                            print(f"  남은 {rest}개는 다음 job daily 또는 job backfill로")
                    _print_issues(r.issues, names)
                    message = f"new={r.new_bars} fixed={r.fixed_bars} failed={len(r.failed)} calls={r.calls}"
                    rc = 0 if not r.failed else 2
                elif args.job == "adj-close":
                    r = await run_adj_close(client, store, cfg, codes=codes, apply=args.apply)
                    write_adj_report(r, names)
                    kinds = {}
                    for c in r.changes:
                        k = f"{c.old_src}→{c.new_src}"
                        kinds[k] = kinds.get(k, 0) + 1
                    print(f"\n끝: 대상 {r.targets} · 조회 {r.scanned} · 수정 이벤트 종목 {len(r.events)} · "
                          f"바뀔 봉 {len(r.changes)} ({', '.join(f'{k} {v}' for k, v in sorted(kinds.items())) or '-'}) · "
                          f"새 식으로도 범위 밖 {len(r.still_out)} · 다시 백필 필요 {len(r.adj_changed)} · "
                          f"실패 {len(r.failed)} · 키움 호출 {r.calls}회 · {r.seconds / 60:.1f}분")
                    print("  → data/adj_close_report.csv" + ("" if args.apply else " (조사만, DB는 그대로)"))
                    for code, why in r.failed:
                        print(f"  실패 {code} {names.get(code, '')} {why}")
                    if r.adj_changed:
                        print(f"  수정주가가 DB와 다름(job backfill --codes {','.join(r.adj_changed[:20])} --redo)")
                    if args.apply and r.changes:
                        changed = sorted({c.code for c in r.changes})
                        done, _ = indicators.recompute_all(store, cfg, changed, progress_every=0)
                        print(f"반영 {r.applied}봉 · 지표 다시 계산 {done}종목")
                    message = f"events={len(r.events)} changes={len(r.changes)} applied={r.applied}"
                    rc = 0 if not r.failed else 2
                elif args.job == "regular-close":
                    r = await run_regular_close(client, store, cfg, codes=codes, redo=args.redo)
                    print(f"\n끝: 대상 {r.targets} · 처리 {r.done} · 이미 고침 {r.skipped_done} · "
                          f"정규장 종가로 고친 봉 {r.fixed_bars} · 실패 {len(r.failed)} · 키움 호출 {r.calls}회 · "
                          f"{r.seconds / 60:.1f}분")
                    if r.adj_changed:
                        print(f"수정주가가 바뀐 종목 {len(r.adj_changed)}개(손대지 않음): {', '.join(r.adj_changed[:30])}")
                    _print_issues(r.issues, names)
                    print("지표 다시 계산 중…", flush=True)
                    done, _ = indicators.recompute_all(store, cfg)
                    print(f"지표 다시 계산 {done}종목")
                    message = f"fixed={r.fixed_bars} adj={len(r.adj_changed)} issues={len(r.issues)}"
                    rc = 0 if not r.failed else 2
                else:  # base-close
                    r = await run_base_close(client, store, cfg)
                    if r.nothing_today:
                        print(f"아직 오늘({r.today}) 기준가가 없습니다(ka10095 일자: {r.not_today_dates}). "
                              "아무것도 바꾸지 않았습니다. 09:00 뒤에 다시 실행하세요.")
                        message, rc = "not today", 2
                    else:
                        print(f"끝: {r.prev_day} 종가를 기준가로 고침 {r.applied} · 이미 고침 {r.already} · "
                              f"오늘 일자 아님 {r.not_today} · 마지막 봉이 {r.prev_day}가 아님 {len(r.last_bar_mismatch)} · "
                              f"범위 밖 {len(r.issues)} · 키움 호출 {r.calls}회 · {r.seconds:.0f}초")
                        if r.last_bar_mismatch:
                            print(f"  마지막 봉이 {r.prev_day}가 아닌 종목(밤 job daily 확인): "
                                  f"{', '.join(r.last_bar_mismatch[:20])}")
                        _print_issues(r.issues, names)
                        if r.snap_src:
                            if r.snap_diffs:
                                print(f"장 마감 스냅샷({r.prev_day}, {r.snap_src}) 15:30 값이 오늘 기준가와 다른 종목 "
                                      f"{len(r.snap_diffs)}/{r.snap_checked}:")
                                for code, nm, sv, b in r.snap_diffs:
                                    sv_txt = "-" if sv is None else f"{sv:,}"
                                    print(f"  {code} {nm} 스냅샷 {sv_txt} 기준가 {b:,}")
                            else:
                                print(f"장 마감 스냅샷({r.prev_day}, {r.snap_src}) {r.snap_checked}종목 모두 기준가와 같음")
                        else:
                            print(f"장 마감 스냅샷({r.prev_day}) 없음: 비교 생략")
                        done, _ = indicators.recompute_all(store, cfg, r.changed or None, progress_every=0) \
                            if r.changed else (0, 0)
                        print(f"지표 다시 계산 {done}종목")
                        for code in ("263860", "356680"):
                            print("  " + indicators.chart1_line(store, cfg, code))
                        message, rc = f"applied={r.applied} issues={len(r.issues)}", 0
            status = "ok" if rc == 0 else "partial"
            return rc
        except ValueError as exc:
            message = str(exc)
            print(redact(f"실패: {exc}"))
            return 1
        except (asyncio.CancelledError, KeyboardInterrupt):
            status, message = "stopped", "사용자 중단"
            print("\n중단: 끝난 종목은 저장됐습니다. 같은 명령으로 다시 실행하면 이어서 합니다.")
            return 130
        finally:
            store.job_finish(run_id, status, message)


def _mythemes(args) -> int:
    from pathlib import Path

    from goldkey.logic import my_theme_csv as mc

    cfg = load_config()
    path = Path(args.path) if args.path else THEMES_DIR / "my_themes.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    with Store.open(cfg) as store:
        if args.action == "export":
            rows = store.my_themes()
            path.write_text(mc.export(rows), encoding="utf-8-sig")   # 엑셀에서 바로 열리게 BOM
            print(f"내보냄: {path} ({len(rows)}줄)")
            return 0
        rows, errors = mc.parse(mc.decode(path.read_bytes()), store.stock_names_kinds())
        pv = mc.preview(rows, errors, store.my_themes(), replace=args.replace)
        print(f"추가 {len(pv.add)}, 이미 있음(메모만 덮어씀) {len(pv.update)}, 오류 {len(pv.errors)}"
              + (f", 테마 빈칸 건너뜀 {len(pv.skipped)}" if pv.skipped else "")
              + (" — 기존 사전을 모두 지우고 넣음" if args.replace else ""))
        for e in pv.errors:
            print(f"  {e.line}번째 줄: {e.reason}")
        if not rows:
            print("넣을 줄이 없습니다.")
            return 1
        if not args.yes and input("저장할까요? [y/N] ").strip().lower() != "y":
            print("취소했습니다.")
            return 1
        store.import_my_themes([(r.code, r.theme_name, r.action, r.memo) for r in rows], replace=args.replace)
        print(f"저장: {len(rows)}줄. 켜져 있는 앱은 [내 테마 사전]을 열었다 닫으면 다시 묶습니다.")
    return 0


def _themelinks(args) -> int:
    from pathlib import Path

    from goldkey.logic import my_theme_csv as mc
    from goldkey.logic import theme_links_csv as lc

    cfg = load_config()
    path = Path(args.path) if args.path else THEMES_DIR / "theme_links.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    with Store.open(cfg) as store:
        if args.action == "export":
            rows = store.theme_link_rows()
            path.write_text(lc.export(rows), encoding="utf-8-sig")
            print(f"내보냄: {path} ({len(rows)}줄)")
            return 0
        knames = [n for n, _ in store.theme_name_counts()]
        if not knames:
            print("테마 캐시가 비어 있습니다. 먼저 job themes를 돌리세요.")
            return 1
        rows, errors = lc.parse(mc.decode(path.read_bytes()), knames)
        have = set() if args.replace else set(store.theme_links())
        print(f"새로 {sum(r.kiwoom_name not in have for r in rows)}, 덮어씀 {sum(r.kiwoom_name in have for r in rows)}, "
              f"오류 {len(errors)}" + (" — 기존 연결표를 모두 지우고 넣음" if args.replace else ""))
        for e in errors:
            print(f"  {e.line}번째 줄: {e.reason}")
        if not rows:
            print("넣을 줄이 없습니다.")
            return 1
        if not args.yes and input("저장할까요? [y/N] ").strip().lower() != "y":
            print("취소했습니다.")
            return 1
        store.import_theme_links([(r.kiwoom_name, r.action, r.my_theme, r.memo) for r in rows], replace=args.replace)
        print(f"저장: {len(rows)}줄.")
    return 0


def _unclassified(args) -> int:
    from datetime import date

    from goldkey.logic import my_theme_csv as mc
    from goldkey.clock import now_kst
    from goldkey.logic.session import session_at

    cfg = load_config()
    with Store.open(cfg) as store:
        day = date.fromisoformat(args.date) if args.date else session_at(now_kst(), cfg.schedule, cfg.market.holidays).data_day
        rows = store.classify_needed(day)
        path = THEMES_DIR / f"unclassified_{day:%Y%m%d}.csv"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(mc.export_unclassified(rows), encoding="utf-8-sig")
        print(f"{day} 분류 필요 {len(rows)}종목 → {path}")
        print("테마 칸을 채운 뒤 'job mythemes import 경로'로 넣으세요(빈 줄은 건너뜀).")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="goldkey")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init-db", help="data/market.db 스키마 만들기")
    job = sub.add_parser("job", help="일괄 작업")
    jobs = job.add_subparsers(dest="job", required=True)
    bf = jobs.add_parser("backfill", help="전 종목 일봉 3년·월봉 상장 이후 받기(이어받기 가능)")
    bf.add_argument("--limit", type=int, help="이번에 받을 최대 종목 수(시험용)")
    bf.add_argument("--codes", help="쉼표로 구분한 종목코드만 받기")
    bf.add_argument("--redo", action="store_true", help="이미 받은 종목도 다시 받기")
    bf.add_argument("--no-list", action="store_true", help="종목 목록(ka10099) 갱신 생략")
    jobs.add_parser("themes", help="키움 테마 캐시 다시 받기(ka90001 → ka90002, 장 전에 한 번)")
    rn = sub.add_parser("run", help="주도센터 창 띄우기")
    rn.add_argument("--auto", action="store_true",
                    help="자동 실행용: 이미 켜져 있으면 창 없이 끝내고, auto.quit_at에 장 마감 스냅샷 뒤 스스로 닫힘")
    au = sub.add_parser("auto", help="매일 자동 실행(launchd·작업 스케줄러가 부름). 장 운영일이 아니면 아무것도 안 함")
    au.add_argument("kind", choices=["morning", "night"],
                    help="morning: job daily → base-close(오늘 기준가 나올 때까지) → 앱 / night: job daily")
    dj = jobs.add_parser("daily", help="밤 일봉 갱신: 새 봉 추가, 전날 종가를 정규장 종가로, 지표 계산(평일 20:10 뒤)")
    dj.add_argument("--codes", help="쉼표로 구분한 종목코드만")
    dj.add_argument("--redo", action="store_true", help="이미 채운 종목도 다시")
    rc = jobs.add_parser("regular-close", help="한 번: 애프터마켓 시작일 이후 일봉 종가를 정규장 종가로 고침")
    rc.add_argument("--codes", help="쉼표로 구분한 종목코드만")
    rc.add_argument("--redo", action="store_true", help="이미 고친 종목도 다시")
    ac = jobs.add_parser("adj-close", help="수정 이벤트(증자·분할·병합) 종목의 정규장 종가를 수정 전 종가로 다시 계산"
                                          "(기본은 조사만, data/adj_close_report.csv)")
    ac.add_argument("--codes", help="쉼표로 구분한 종목코드만")
    ac.add_argument("--apply", action="store_true", help="DB에 반영하고 바뀐 종목 지표 다시 계산")
    jobs.add_parser("base-close", help="아침: 마지막 봉 종가를 ka10095 기준가(정규장 종가)로, 지표 계산")
    tl = jobs.add_parser("themelinks", help="키움 테마 연결표 CSV(키움테마,내테마,동작,메모)")
    tl.add_argument("action", choices=["import", "export"])
    tl.add_argument("path", nargs="?", help="CSV 경로(기본 data/themes/theme_links.csv)")
    tl.add_argument("--replace", action="store_true", help="가져오기 전에 기존 연결표를 모두 지움")
    tl.add_argument("--yes", action="store_true", help="묻지 않고 저장")
    uc = jobs.add_parser("unclassified", help="분류 필요 종목 CSV 내보내기(data/themes/unclassified_YYYYMMDD.csv)")
    uc.add_argument("action", choices=["export"])
    uc.add_argument("--date", help="YYYY-MM-DD (기본: 마지막 거래일)")
    mt = jobs.add_parser("mythemes", help="내 테마 사전 CSV 가져오기·내보내기(종목코드,테마,동작,메모)")
    mt.add_argument("action", choices=["import", "export"])
    mt.add_argument("path", nargs="?", help="CSV 파일 경로(기본 data/themes/my_themes.csv)")
    mt.add_argument("--replace", action="store_true", help="가져오기 전에 기존 사전을 모두 지움")
    mt.add_argument("--yes", action="store_true", help="미리보기 뒤 묻지 않고 바로 저장")
    jobs.add_parser("stocks", help="종목 목록(ka10099)만 갱신, 목록에서 없어진 종목은 active=0")
    fj = jobs.add_parser("finance", help="DART 재무·감사의견 받기 → 재무 탈락 판정(finance_screen, data/finance_report.csv)")
    fj.add_argument("--codes", help="쉼표로 구분한 종목코드만")
    fj.add_argument("--screen-only", action="store_true", help="DART를 부르지 않고 DB만으로 다시 판정")
    fj.add_argument("--full-audit", action="store_true", help="감사의견을 전체 다시 받기(기본은 새 사업보고서 종목만)")
    fj.add_argument("--queued", action="store_true", help="정기공시를 본 종목(finance_refresh 대기)만 다시 받기")
    dc = jobs.add_parser("disclosures", help="그날 유가·코스닥 공시 전체 받기·분류(DART), 21일 지난 뉴스 삭제")
    dc.add_argument("--date", help="YYYYMMDD (기본 오늘)")
    dc.add_argument("--reclassify", action="store_true", help="DART 호출 없이 저장된 공시를 지금 규칙으로 다시 분류")
    dc.add_argument("--days", type=int, default=30, help="--reclassify 범위(오늘부터 거꾸로 며칠, 기본 30)")
    ind = jobs.add_parser("indicators", help="저장된 일봉·월봉으로 고가 계단·chart_stats 다시 계산(키움 호출 없음)")
    ind.add_argument("--codes", help="쉼표로 구분한 종목코드만")
    args = parser.parse_args(argv)

    _setup_logging()
    try:
        if args.cmd == "init-db":
            cfg = load_config()
            with Store.open(cfg):
                print(f"스키마 준비 완료: {cfg.db_path}")
            return 0
        if args.cmd == "run":
            from goldkey.ui.main_window import run_app
            return run_app(auto=args.auto)
        if args.cmd == "auto":
            from goldkey.jobs import auto
            return auto.main(args.kind, load_config())
        if args.cmd == "job" and args.job == "stocks":
            return asyncio.run(_stocks())
        if args.cmd == "job" and args.job == "finance":
            return asyncio.run(_finance(args))
        if args.cmd == "job" and args.job == "disclosures":
            return asyncio.run(_disclosures(args))
        if args.cmd == "job" and args.job == "themes":
            return asyncio.run(_themes())
        if args.cmd == "job" and args.job in ("daily", "regular-close", "base-close", "adj-close"):
            return asyncio.run(_close_job(args))
        if args.cmd == "job" and args.job == "themelinks":
            return _themelinks(args)
        if args.cmd == "job" and args.job == "unclassified":
            return _unclassified(args)
        if args.cmd == "job" and args.job == "mythemes":
            return _mythemes(args)
        if args.cmd == "job" and args.job == "indicators":
            return _indicators(args)
        if args.cmd == "job" and args.job == "backfill":
            try:
                return asyncio.run(_backfill(args))
            except KeyboardInterrupt:
                print("\n중단: 같은 명령으로 다시 실행하면 이어서 받습니다.")
                return 130
    except (ConfigError, KiwoomError, DartError) as exc:
        print(redact(f"실패: {exc}"), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
