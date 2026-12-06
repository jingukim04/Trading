"""명령 진입점.

  uv run python -m goldkey init-db
  uv run python -m goldkey job backfill [--limit N] [--codes 005930,000660] [--redo] [--no-list]
  uv run python -m goldkey job indicators [--codes 005930,000660]   # 키움 호출 없이 지표만 다시 계산
  uv run python -m goldkey job themes      # 키움 테마 캐시(ka90001 → ka90002) 다시 받기
  uv run python -m goldkey run             # 주도센터 창
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from goldkey.config import ConfigError, load_config, load_kiwoom_credentials
from goldkey.db.store import Store
from goldkey.kiwoom import KiwoomClient, KiwoomError


def _setup_logging() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)


async def _backfill(args: argparse.Namespace) -> int:
    from goldkey.jobs.backfill import BackfillAborted, run_backfill

    cfg = load_config()
    codes = [c.strip() for c in args.codes.split(",") if c.strip()] if args.codes else None
    with Store(cfg.db_path) as store:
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
    with Store(cfg.db_path) as store:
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
    with Store(cfg.db_path) as store:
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


def _mythemes(args) -> int:
    from pathlib import Path

    from goldkey.logic import my_theme_csv as mc

    cfg = load_config()
    path = Path(args.path)
    with Store(cfg.db_path) as store:
        if args.action == "export":
            rows = store.my_themes()
            path.write_text(mc.export(rows), encoding="utf-8-sig")   # 엑셀에서 바로 열리게 BOM
            print(f"내보냄: {path} ({len(rows)}줄)")
            return 0
        rows, errors = mc.parse(mc.decode(path.read_bytes()), store.stock_names_kinds())
        pv = mc.preview(rows, errors, store.my_themes(), replace=args.replace)
        print(f"추가 {len(pv.add)}, 이미 있음(메모만 덮어씀) {len(pv.update)}, 오류 {len(pv.errors)}"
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
    sub.add_parser("run", help="주도센터 창 띄우기")
    mt = jobs.add_parser("mythemes", help="내 테마 사전 CSV 가져오기·내보내기(종목코드,테마,동작,메모)")
    mt.add_argument("action", choices=["import", "export"])
    mt.add_argument("path", help="CSV 파일 경로")
    mt.add_argument("--replace", action="store_true", help="가져오기 전에 기존 사전을 모두 지움")
    mt.add_argument("--yes", action="store_true", help="미리보기 뒤 묻지 않고 바로 저장")
    ind = jobs.add_parser("indicators", help="저장된 일봉·월봉으로 고가 계단·chart_stats 다시 계산(키움 호출 없음)")
    ind.add_argument("--codes", help="쉼표로 구분한 종목코드만")
    args = parser.parse_args(argv)

    _setup_logging()
    try:
        if args.cmd == "init-db":
            cfg = load_config()
            with Store(cfg.db_path):
                print(f"스키마 준비 완료: {cfg.db_path}")
            return 0
        if args.cmd == "run":
            from goldkey.ui.main_window import run_app
            return run_app()
        if args.cmd == "job" and args.job == "themes":
            return asyncio.run(_themes())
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
    except (ConfigError, KiwoomError) as exc:
        print(f"실패: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
