"""MarketService를 별도 스레드(자체 asyncio 루프)에서 돌리고 결과를 Qt 시그널로 화면에 넘긴다.

화면 스레드는 키움을 부르지 않는다. 화면 → 작업 스레드 명령은 run_coroutine_threadsafe / call_soon_threadsafe.
"""

from __future__ import annotations

import asyncio
import logging

from PySide6.QtCore import QThread, Signal

from goldkey.app.service import MarketService
from goldkey.app.state import Snapshot
from goldkey.config import Config, load_kiwoom_credentials
from goldkey.db.store import Store
from goldkey.kiwoom import KiwoomClient

log = logging.getLogger("goldkey.worker")


class MarketWorker(QThread):
    snapshot = Signal(object)            # Snapshot
    alert = Signal(str, str, str)        # 제목, 내용, 소리 종류
    failed = Signal(str)

    def __init__(self, cfg: Config, parent=None) -> None:
        super().__init__(parent)
        self.cfg = cfg
        self._loop: asyncio.AbstractEventLoop | None = None
        self._service: MarketService | None = None

    def run(self) -> None:  # QThread 안
        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._main())
        except Exception as exc:  # 키·설정 오류 등
            log.exception("작업 스레드 종료")
            self.failed.emit(str(exc))
        finally:
            loop.close()
            self._loop = None

    async def _main(self) -> None:
        creds = load_kiwoom_credentials()
        with Store(self.cfg.db_path) as store:
            async with KiwoomClient(creds, self.cfg.kiwoom, exchange=self.cfg.exchange) as client:
                svc = MarketService(client, store, self.cfg, emit=self._emit, alert=self.alert.emit)
                self._service = svc
                await svc.run()

    def _emit(self, snap: Snapshot) -> None:
        self.snapshot.emit(snap)

    # ----- 화면에서 부름 -----
    def request_rebuild(self) -> None:
        """내 테마 사전을 바꾼 뒤: 규칙을 다시 읽고 다시 묶는다."""
        if self._loop and self._service:
            self._loop.call_soon_threadsafe(self._service.rebuild_now)

    def request_refresh(self) -> None:
        if self._loop and self._service:
            asyncio.run_coroutine_threadsafe(self._service.refresh_all(), self._loop)

    def stop(self) -> None:
        if self._loop and self._service:
            self._loop.call_soon_threadsafe(self._service.stop)
        self.wait(5000)
