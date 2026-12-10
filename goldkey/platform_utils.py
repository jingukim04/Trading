"""OS 전용 코드는 이 파일에만 둔다(CLAUDE.md). 지금은 알림과 소리.

- macOS(개발): osascript 알림, afplay 시스템 소리. 둘 다 기다리지 않고 백그라운드로 띄운다.
- Windows(실행): 알림은 앱이 등록한 Qt 트레이 아이콘(showMessage), 소리는 winsound.
- 그 밖: 로그만 남긴다.
알림 문구에 키·토큰을 넣지 않는다(부르는 쪽은 종목·테마 이름만 넘긴다).
"""

from __future__ import annotations

import logging
import subprocess
import sys
from collections.abc import Callable

log = logging.getLogger("goldkey.platform")

MAC_SOUNDS = {"alert": "/System/Library/Sounds/Glass.aiff", "info": "/System/Library/Sounds/Ping.aiff"}

# Windows 알림용: 앱이 QSystemTrayIcon.showMessage를 넣어 둔다(Qt 의존을 이 모듈에 두지 않으려고).
_tray_notifier: Callable[[str, str], None] | None = None
_popen = subprocess.Popen


def set_tray_notifier(fn: Callable[[str, str], None] | None) -> None:
    global _tray_notifier
    _tray_notifier = fn


def _osascript_quote(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def notify(title: str, body: str, *, platform: str | None = None) -> None:
    plat = platform or sys.platform
    try:
        if plat == "darwin":
            script = f"display notification {_osascript_quote(body)} with title {_osascript_quote(title)}"
            _popen(["osascript", "-e", script], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif plat == "win32" and _tray_notifier is not None:
            _tray_notifier(title, body)
        else:
            log.info("알림: %s — %s", title, body)
    except Exception as exc:  # 알림 실패로 앱이 멈추면 안 된다
        log.warning("알림 실패: %s", type(exc).__name__)


def play_sound(kind: str = "alert", *, platform: str | None = None) -> None:
    plat = platform or sys.platform
    try:
        if plat == "darwin":
            _popen(["afplay", MAC_SOUNDS.get(kind, MAC_SOUNDS["alert"])],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif plat == "win32":
            import winsound  # type: ignore[import-not-found]
            winsound.MessageBeep(winsound.MB_ICONASTERISK if kind == "info" else winsound.MB_ICONEXCLAMATION)
        else:
            log.info("소리: %s", kind)
    except Exception as exc:
        log.warning("소리 실패: %s", type(exc).__name__)


def play_named(mac: str, win: str, *, platform: str | None = None) -> None:
    """이름으로 시스템 소리(공시 알림: 호재·보류·악재·상태마다 다르게, config alert.sounds).
    맥은 /System/Library/Sounds/<이름>.aiff, 윈도우는 winsound 시스템 소리 별칭(SystemAsterisk 등)."""
    plat = platform or sys.platform
    try:
        if plat == "darwin":
            _popen(["afplay", f"/System/Library/Sounds/{mac}.aiff"], stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL)
        elif plat == "win32":
            import winsound  # type: ignore[import-not-found]
            winsound.PlaySound(win, winsound.SND_ALIAS | winsound.SND_ASYNC)
        else:
            log.info("소리: %s/%s", mac, win)
    except Exception as exc:
        log.warning("소리 실패: %s", type(exc).__name__)


# ------------------------------------------------------------ 파일 잠금(앱 한 개만, data/app.lock)
def try_lock_file(fh) -> bool:
    """열린 파일에 배타 잠금을 기다리지 않고 건다. 잡으면 True, 다른 프로세스가 쥐고 있으면 False.
    프로세스가 끝나면(비정상 종료 포함) OS가 잠금을 풀어 준다."""
    if sys.platform == "win32":
        import msvcrt  # type: ignore[import-not-found]
        try:
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False
    import fcntl
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def unlock_file(fh) -> None:
    try:
        if sys.platform == "win32":
            import msvcrt  # type: ignore[import-not-found]
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass
