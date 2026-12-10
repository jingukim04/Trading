"""매일 자동 실행(`python -m goldkey auto morning|night`). 맥은 launchd(deploy/macos), 윈도우는 작업 스케줄러.

- 장 운영일이 아니면(주말, config market.holidays) 아무것도 하지 않는다.
- morning: ① job stocks(종목 목록 ka10099: 관리종목·새 상장) ② job finance --screen-only(재무 판정, DB만)
           ③ job daily(밤에 맥이 자고 있어 빠진 전날 봉 채우기 + 새 상장 백필)
           ④ job base-close(아직 오늘 기준가가 없으면 auto.base_close_retry_min마다, auto.base_close_until까지)
           ⑤ 주도센터 앱(`run --auto`)으로 이 프로세스를 바꾼다(exec). 맥이 잠들지 않게 하는 caffeinate는 plist가 감싼다.
- night:   job daily → job disclosures(그날 공시 전체·분류, 21일 지난 뉴스 삭제) → 그 주 마지막 장 운영일(보통 금요일)이면
           job finance(DART 재무 전체), 아니면 job finance --queued(정기공시를 본 종목만). 실패해도 다음 단계는 한다.
- 아침·밤 작업이 겹치지 않게 data/auto.lock을 잡는다(늦게 온 쪽이 auto.lock_wait_min까지 기다림).
- 단계가 실패하면 platform_utils.notify로 알린다(키·토큰은 넣지 않는다).
흐름은 OS와 무관하다. OS 전용 내용(launchd, caffeinate)은 deploy/macos에만 둔다.
"""

from __future__ import annotations

import contextlib
import logging
import os
import sys
import time as _time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from goldkey import platform_utils
from goldkey.clock import now_kst
from goldkey.config import ROOT, Config
from goldkey.logging_setup import RedactingFormatter
from goldkey.logic.session import is_last_trading_day_of_week, is_trading_day

log = logging.getLogger("goldkey.auto")

TITLE = "황금키 자동 실행"
LOG_DIR = ROOT / "logs"
LOCK_PATH = ROOT / "data" / "auto.lock"


def _run_cli(argv: list[str]) -> int:
    from goldkey.__main__ import main
    return main(argv)


def _launch_app(argv: list[str]) -> None:
    """이 프로세스를 앱으로 바꾼다. 같은 pid라 plist의 caffeinate가 앱이 끝날 때까지 맥을 깨워 둔다."""
    sys.stdout.flush()
    sys.stderr.flush()
    os.execv(sys.executable, [sys.executable, "-m", "goldkey", *argv])


def _app_running() -> bool:
    from goldkey.app.applock import app_running
    return app_running()


@dataclass
class Deps:
    run_cli: Callable[[list[str]], int] = _run_cli
    notify: Callable[[str, str], None] = platform_utils.notify
    now: Callable[[], datetime] = now_kst
    sleep: Callable[[float], None] = _time.sleep
    launch_app: Callable[[list[str]], None] = _launch_app
    app_running: Callable[[], bool] = _app_running
    lock_path: Path = LOCK_PATH
    log_hint: str = ""                       # 알림에 붙일 로그 파일 위치
    calls: list[list[str]] = field(default_factory=list)


def _lock(deps: Deps, wait_min: int):
    """auto.lock을 잡아 열린 파일을 돌려준다. wait_min 안에 못 잡으면 None."""
    deps.lock_path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(deps.lock_path, "a+")
    deadline = deps.now() + timedelta(minutes=wait_min)
    while not platform_utils.try_lock_file(fh):
        if deps.now() >= deadline:
            fh.close()
            return None
        log.info("다른 자동 작업이 도는 중: 10초 뒤 다시")
        deps.sleep(10)
    return fh


def _unlock(fh) -> None:
    if fh is not None:
        platform_utils.unlock_file(fh)
        fh.close()


def _step(name: str, argv: list[str], deps: Deps) -> int:
    deps.calls.append(argv)
    log.info("시작: %s", name)
    try:
        rc = deps.run_cli(argv)
    except SystemExit as exc:            # argparse 등
        rc = exc.code if isinstance(exc.code, int) else 1
    except Exception as exc:             # 단계가 죽어도 다음 단계와 알림은 이어 간다
        log.exception("%s 예외", name)
        deps.notify(TITLE, f"{name}: 오류로 멈춤({type(exc).__name__}){deps.log_hint}")
        return 1
    log.info("끝: %s rc=%s", name, rc)
    return rc


def _notify_rc(name: str, rc: int, deps: Deps, what: str) -> None:
    if rc != 0:
        deps.notify(TITLE, f"{name}: {what}{deps.log_hint}")


def run_morning(cfg: Config, deps: Deps) -> int:
    now = deps.now()
    if not is_trading_day(now.date(), cfg.market.holidays):
        log.info("%s는 장 운영일이 아님: 아무것도 안 함", now.date())
        return 0
    fh = _lock(deps, cfg.auto.lock_wait_min)
    if fh is None:
        deps.notify(TITLE, f"아침 작업: 다른 자동 작업이 {cfg.auto.lock_wait_min}분 넘게 끝나지 않아 건너뜀{deps.log_hint}")
        return 1
    worst = 0
    try:
        # ① 종목 목록(ka10099): 관리종목·새 상장 반영. 실패해도 알림만 내고 계속(어제 목록으로)
        rc = _step("job stocks", ["job", "stocks"], deps)
        _notify_rc("job stocks", rc, deps, f"종목 목록 갱신 실패(rc {rc}), 어제 목록으로 계속")
        worst = max(worst, rc)
        # ② 재무 판정을 DB만으로 다시(새 관리종목 반영, DART 호출 없음)
        rc = _step("job finance --screen-only", ["job", "finance", "--screen-only"], deps)
        _notify_rc("job finance --screen-only", rc, deps, f"재무 판정 실패(rc {rc})")
        worst = max(worst, rc)
        # ③ 빠진 전날 봉 + 새 상장 종목 백필
        rc = _step("job daily", ["job", "daily"], deps)
        _notify_rc("job daily", rc, deps, "실패 종목이 있음" if rc == 2 else f"실패(rc {rc})")
        worst = max(worst, rc)
        rc = _step("job base-close", ["job", "base-close"], deps)
        until = datetime.combine(deps.now().date(), cfg.auto.base_close_until, deps.now().tzinfo)
        wait = timedelta(minutes=cfg.auto.base_close_retry_min)
        while rc == 2 and deps.now() + wait <= until:
            log.info("아직 오늘 기준가 없음: %d분 뒤 다시", cfg.auto.base_close_retry_min)
            deps.sleep(wait.total_seconds())
            rc = _step("job base-close", ["job", "base-close"], deps)
        if rc == 2:
            deps.notify(TITLE, f"base-close 못 함({cfg.auto.base_close_until:%H:%M}까지 오늘 기준가 없음): "
                               f"09:00 뒤 직접 실행{deps.log_hint}")
        else:
            _notify_rc("job base-close", rc, deps, f"실패(rc {rc})")
        worst = max(worst, rc)
    finally:
        _unlock(fh)
    if deps.now().time() >= cfg.schedule.close:
        log.info("장 마감 뒤라 앱은 띄우지 않음")
        return worst
    if deps.app_running():
        log.info("주도센터 앱이 이미 켜져 있음")
        return worst
    log.info("주도센터 앱 실행")
    deps.calls.append(["run", "--auto"])
    deps.launch_app(["run", "--auto"])
    return worst


def run_night(cfg: Config, deps: Deps) -> int:
    now = deps.now()
    if not is_trading_day(now.date(), cfg.market.holidays):
        log.info("%s는 장 운영일이 아님: 아무것도 안 함", now.date())
        return 0
    fh = _lock(deps, cfg.auto.lock_wait_min)
    if fh is None:
        deps.notify(TITLE, f"밤 작업: 다른 자동 작업이 {cfg.auto.lock_wait_min}분 넘게 끝나지 않아 건너뜀{deps.log_hint}")
        return 1
    try:
        rc = _step("job daily", ["job", "daily"], deps)
        _notify_rc("job daily", rc, deps, "실패 종목이 있음" if rc == 2 else f"실패(rc {rc})")
        worst = rc
        rc = _step("job disclosures", ["job", "disclosures"], deps)
        _notify_rc("job disclosures", rc, deps, "쪽 상한·DART 호출 멈춤선" if rc == 2 else f"실패(rc {rc})")
        worst = max(worst, rc)
        # 그 주 마지막 장 운영일 밤(보통 금요일, 금요일이 휴장이면 목요일): DART 재무·감사의견 전체 수집과 판정
        if is_last_trading_day_of_week(now.date(), cfg.market.holidays):
            argv = ["job", "finance"]
        else:                                          # 다른 날은 정기공시를 본 종목만
            argv = ["job", "finance", "--queued"]
        name = " ".join(argv)
        rc = _step(name, argv, deps)
        _notify_rc(name, rc, deps, "일부 실패 또는 DART 호출 멈춤선" if rc == 2 else f"실패(rc {rc})")
        return max(worst, rc)
    finally:
        _unlock(fh)


class _Tee:
    """print 출력을 원래 stdout(launchd 로그)과 logs/auto-YYYYMMDD.log 양쪽에 쓴다."""

    def __init__(self, *streams) -> None:
        self.streams = streams

    def write(self, s: str) -> int:
        for st in self.streams:
            st.write(s)
        return len(s)

    def flush(self) -> None:
        for st in self.streams:
            st.flush()


def main(kind: str, cfg: Config) -> int:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    path = LOG_DIR / f"auto-{now_kst():%Y%m%d}.log"
    with open(path, "a", encoding="utf-8") as f:
        handler = logging.StreamHandler(f)          # 화면(stderr)은 __main__의 basicConfig가 맡음
        handler.setFormatter(RedactingFormatter("%(asctime)s %(levelname)s %(name)s %(message)s"))  # 키 가림
        root = logging.getLogger()
        root.addHandler(handler)
        root.setLevel(logging.INFO)
        logging.getLogger("httpx").setLevel(logging.WARNING)
        deps = Deps(log_hint=f" (로그 logs/{path.name})")
        log.info("===== auto %s =====", kind)
        with contextlib.redirect_stdout(_Tee(sys.stdout, f)):
            try:
                return run_morning(cfg, deps) if kind == "morning" else run_night(cfg, deps)
            finally:
                log.info("===== auto %s 끝 =====", kind)
                root.removeHandler(handler)
