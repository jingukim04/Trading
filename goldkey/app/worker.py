"""MarketService를 별도 스레드(자체 asyncio 루프)에서 돌리고 결과를 Qt 시그널로 화면에 넘긴다.

화면 스레드는 키움을 부르지 않는다. 화면 → 작업 스레드 명령은 run_coroutine_threadsafe / call_soon_threadsafe.
"""

from __future__ import annotations

import asyncio
import logging

from PySide6.QtCore import QThread, Signal

from goldkey.app.materials import MaterialService
from goldkey.app.service import MarketService
from goldkey.clock import now_kst
from goldkey.app.state import Snapshot
from goldkey.config import Config, ConfigError, load_dart_key, load_kiwoom_credentials, load_naver_key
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
        self._materials: MaterialService | None = None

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
        with Store.open(self.cfg) as store:
            async with KiwoomClient(creds, self.cfg.kiwoom, exchange=self.cfg.exchange) as client:
                svc = MarketService(client, store, self.cfg, emit=self._emit, alert=self.alert.emit)
                self._service = svc
                dart, news = open_material_clients(self.cfg, store)
                try:
                    svc.materials = MaterialService(store, self.cfg, dart=dart, news=news, ctx=svc,
                                                    alert=self.alert.emit, now=now_kst, changed=svc.mark_dirty)
                    self._materials = svc.materials
                    await svc.run()
                finally:
                    if dart is not None:
                        await dart.aclose()
                    if news is not None:
                        await news.aclose()

    def _emit(self, snap: Snapshot) -> None:
        self.snapshot.emit(snap)

    # ----- 화면에서 부름 -----
    def request_rebuild(self) -> None:
        """내 테마 사전을 바꾼 뒤: 규칙을 다시 읽고 다시 묶는다."""
        if self._loop and self._service:
            self._loop.call_soon_threadsafe(self._service.rebuild_now)

    def request_news(self, codes: list[str]) -> None:
        """종목·테마를 눌렀을 때 그 종목들 뉴스(5분 캐시)."""
        if self._loop and self._materials:
            self._loop.call_soon_threadsafe(self._materials.request_news, list(codes))

    def set_muted(self, muted: bool) -> None:
        if self._loop and self._materials:
            self._loop.call_soon_threadsafe(setattr, self._materials, "muted", bool(muted))

    def request_refresh(self) -> None:
        if self._loop and self._service:
            asyncio.run_coroutine_threadsafe(self._service.refresh_all(), self._loop)

    def stop(self) -> None:
        if self._loop and self._service:
            self._loop.call_soon_threadsafe(self._service.stop)
        self.wait(5000)


def open_material_clients(cfg: Config, store: Store):
    """DART·네이버 클라이언트. 키가 없으면 None(그 기능만 꺼지고 앱은 정상)."""
    from goldkey.dart.client import DartClient
    from goldkey.news.naver import NaverNews

    try:
        dart = DartClient(load_dart_key(), cfg.dart, usage=lambda d: store.api_usage_add(d, "dart"))
    except ConfigError:
        log.info("DART_API_KEY 없음: 공시 기능 꺼짐")
        dart = None
    key = load_naver_key()
    news = NaverNews(key, cfg.news, usage=lambda d: store.api_usage_add(d, "naver")) if key else None
    if news is None:
        log.info("NAVER_CLIENT_ID·SECRET 없음: 뉴스 기능 꺼짐")
    return dart, news
