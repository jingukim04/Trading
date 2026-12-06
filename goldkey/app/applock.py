"""주도센터 앱이 켜져 있는지 표시하는 잠금(data/app.lock).

앱이 장중 실시간(WebSocket) 연결의 주인이다. 같은 앱키로 WebSocket에 두 번째 LOGIN하면
앞 연결이 끊기므로(실측 2026-12-06), 앱이 켜져 있으면 실시간을 여는 스크립트는 실행을 거부하고
앱을 두 번 띄우지도 않는다. 잠금은 OS 파일 잠금이라 앱이 죽으면 자동으로 풀린다.
"""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

from goldkey import platform_utils
from goldkey.config import ROOT

DEFAULT_PATH = ROOT / "data" / "app.lock"


class AppAlreadyRunning(RuntimeError):
    pass


class AppLock:
    def __init__(self, path: Path = DEFAULT_PATH) -> None:
        self.path = path
        self._fh = None

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self.path, "a+")
        if not platform_utils.try_lock_file(fh):
            fh.close()
            raise AppAlreadyRunning("주도센터 앱이 이미 켜져 있습니다.")
        fh.seek(0)
        fh.truncate()
        fh.write(f"pid={os.getpid()} started={datetime.now():%Y-%m-%d %H:%M:%S}\n")
        fh.flush()
        self._fh = fh

    def release(self) -> None:
        if self._fh is not None:
            platform_utils.unlock_file(self._fh)
            self._fh.close()
            self._fh = None

    def __enter__(self) -> "AppLock":
        self.acquire()
        return self

    def __exit__(self, *exc) -> None:
        self.release()


def app_running(path: Path = DEFAULT_PATH) -> bool:
    """앱이 잠금을 쥐고 있으면 True. 파일만 남아 있고 잠금이 없으면 False."""
    if not path.exists():
        return False
    with open(path, "a+") as fh:
        if platform_utils.try_lock_file(fh):
            platform_utils.unlock_file(fh)
            return False
        return True
