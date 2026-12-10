"""주도센터 창(영웅문 옆에 두는 창). `uv run python -m goldkey run`.

- 데이터 수집은 MarketWorker(별도 스레드)가 하고, 이 창은 스냅샷을 받아 그리기만 한다.
- 항상 위·알림·소리 토글, 창 크기·위치는 data/ui_state.json에 기억한다.
- 알림·소리는 platform_utils(OS 전용 코드)로 낸다.
"""

from __future__ import annotations

import logging
import sys
from datetime import datetime, time, timedelta

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QSplitter,
    QFileDialog,
    QSystemTrayIcon,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from goldkey import platform_utils
from goldkey.app.materials import OVERNIGHT_PREFIX
from goldkey.app.state import Snapshot
from goldkey.clock import now_kst
from goldkey.config import ROOT, Config, load_config
from goldkey.db.store import Store
from goldkey.logic.session import is_trading_day
from goldkey.ui.leader_center import (
    UNTHEMED_KEY,
    CardsPanel,
    MarketStrip,
    MemberTable,
    UnclassifiedPanel,
    closed_day_text,
)
from goldkey.ui.material_feed import DisclosureFeed, MaterialPanel
from goldkey.ui.theme_dict_dialog import ThemeDictDialog
from goldkey.ui.widgets import UiState, lead, muted

log = logging.getLogger("goldkey.ui")

RT_COLOR = {"connected": "#2e7d32", "connecting": "#f9a825", "reconnecting": "#f9a825", "off": "#9e9e9e",
            "stopped": "#c62828"}
RT_TEXT = {"connected": "실시간 연결", "connecting": "실시간 연결 중", "reconnecting": "실시간 다시 연결 중",
           "off": "실시간 꺼짐(장 시간 아님)", "stopped": "실시간 끊김"}


class MainWindow(QMainWindow):
    def __init__(self, cfg: Config, *, ui_state_path=None, start_worker: bool = True,
                 auto_quit: time | None = None, started_at: datetime | None = None) -> None:
        super().__init__()
        self.cfg = cfg
        self.auto_quit = auto_quit                   # 자동 실행으로 띄웠을 때만(손으로 켠 앱은 안 닫힘)
        self.started_at = started_at or now_kst()
        self.setWindowTitle("황금키 주도센터")
        self.state = UiState(ui_state_path or ROOT / "data" / "ui_state.json",
                             {"always_on_top": cfg.ui.always_on_top, "alerts": cfg.ui.alerts,
                              "sound": cfg.ui.sound})
        self.store = Store.open(cfg)      # 화면 스레드 전용 연결(내 테마 사전 쓰기·종목 이름)
        self.snap: Snapshot | None = None
        self._build()
        geo = self.state.get_bytes("geometry")
        if geo:
            self.restoreGeometry(geo)
        else:
            self.resize(980, 760)
        self._apply_on_top(self.state.get("always_on_top"))
        self.worker = None
        if start_worker:
            from goldkey.app.worker import MarketWorker
            self.worker = MarketWorker(cfg, self)
            self.worker.snapshot.connect(self.on_snapshot)
            self.worker.alert.connect(self.on_alert)
            self.worker.failed.connect(self.on_failed)
            self.worker.start()
        self._setup_tray()
        if self.auto_quit is not None:
            self._quit_timer = QTimer(self)
            self._quit_timer.timeout.connect(lambda: self.check_auto_quit(now_kst()))
            self._quit_timer.start(30_000)

    def check_auto_quit(self, now: datetime) -> bool:
        """자동 실행으로 띄운 앱: 장 운영일 auto.quit_at 뒤, 그날 장 마감 스냅샷이 저장됐으면 닫는다
        (저장이 안 됐어도 30분 더 지나면 닫음). 닫히면 caffeinate가 풀려 맥이 다시 잠들 수 있다."""
        q = self.auto_quit
        if q is None or not is_trading_day(now.date(), self.cfg.market.holidays) or now.time() < q:
            return False
        if self.started_at.date() == now.date() and self.started_at.time() >= self.cfg.schedule.close:
            return False                     # 장 마감 뒤에 띄운 앱은 장 마감 값을 보려는 것: 닫지 않음
        late = now >= datetime.combine(now.date(), q, now.tzinfo) + timedelta(minutes=30)
        if self.store.close_snapshot(now.date()) is None and not late:
            return False
        logging.getLogger("goldkey.ui").info("자동 종료(%s): 장 마감 스냅샷 저장 뒤", q.strftime("%H:%M"))
        self.close()
        return True

    # ------------------------------------------------------------ 구성
    def _build(self) -> None:
        root = QWidget()
        lay = QVBoxLayout(root)
        lay.setContentsMargins(6, 6, 6, 6)

        top = QHBoxLayout()
        self.guide = QLabel()
        self.guide.setTextFormat(Qt.TextFormat.RichText)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.RichText)
        top.addWidget(self.guide)
        top.addStretch(1)
        top.addWidget(self.status)
        self.chk_top = QCheckBox("항상 위")
        self.chk_alert = QCheckBox("알림")
        self.chk_sound = QCheckBox("소리")
        for chk, key in ((self.chk_top, "always_on_top"), (self.chk_alert, "alerts"), (self.chk_sound, "sound")):
            chk.setChecked(bool(self.state.get(key)))
            chk.toggled.connect(lambda v, k=key: self._toggle(k, v))
            top.addWidget(chk)
        # 음소거 = 소리 끄기(알림 배너·기록은 그대로). 단축키는 config alert.mute_shortcut(맥은 Ctrl이 ⌘)
        self.chk_sound.setToolTip(f"소리 켜기/끄기(음소거) — {self.cfg.alert.mute_shortcut}")
        self.chk_sound.toggled.connect(self._sync_muted)
        self.mute_key = QShortcut(QKeySequence(self.cfg.alert.mute_shortcut), self)
        self.mute_key.activated.connect(lambda: self.chk_sound.setChecked(not self.chk_sound.isChecked()))
        btn = QPushButton("내 테마 사전")
        btn.clicked.connect(self.open_dict)
        top.addWidget(btn)
        lay.addLayout(top)

        self.strip = MarketStrip()
        lay.addWidget(self.strip)

        self.rest = QLabel()
        self.rest.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.rest.setStyleSheet(f"font-size:18px; font-weight:bold; color:{lead()}; padding:4px;")
        self.rest.hide()
        lay.addWidget(self.rest)

        self.notice = QLabel()
        self.notice.setStyleSheet(f"color:{muted()};")
        lay.addWidget(self.notice)

        split = QSplitter(Qt.Orientation.Vertical)
        self.cards = CardsPanel()
        self.cards.selected.connect(lambda k: self._on_select())
        self.cards.menu_requested.connect(self._card_menu)
        split.addWidget(self.cards)
        bottom = QSplitter(Qt.Orientation.Horizontal)
        self.table = MemberTable()
        self.table.customContextMenuRequested.connect(self._table_menu)
        bottom.addWidget(self.table)
        self.table.itemSelectionChanged.connect(self._on_row)
        self.news = MaterialPanel()
        self.unclassified = UnclassifiedPanel()
        self.unclassified.table.customContextMenuRequested.connect(self._unclassified_menu)
        self.unclassified.export_requested.connect(self.export_unclassified)
        self.feed = DisclosureFeed()
        self.side = QTabWidget()
        self.side.addTab(self.news, "뉴스·공시")
        self.side.addTab(self.unclassified, "분류 필요")
        self.side.addTab(self.feed, "공시 피드")
        self.side.currentChanged.connect(lambda _i: self._refresh_materials(force=True))
        self._mat_key: tuple = ()
        self._row_code: str | None = None
        bottom.addWidget(self.side)
        bottom.setSizes([640, 300])
        split.addWidget(bottom)
        split.setSizes([360, 360])
        lay.addWidget(split, 1)
        self.setCentralWidget(root)
        self.guide.setText("준비 중…")

    def _setup_tray(self) -> None:
        self.tray = None
        if sys.platform == "win32" and QSystemTrayIcon.isSystemTrayAvailable():
            self.tray = QSystemTrayIcon(self.windowIcon(), self)
            self.tray.show()
            platform_utils.set_tray_notifier(lambda t, b: self.tray.showMessage(t, b))

    # ------------------------------------------------------------ 토글·창 상태
    def _toggle(self, key: str, value: bool) -> None:
        self.state.set(key, value)
        self.state.save()
        if key == "always_on_top":
            self._apply_on_top(value)

    def _apply_on_top(self, on: bool) -> None:
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, bool(on))
        if self.isVisible():
            self.show()

    def closeEvent(self, e) -> None:  # noqa: N802
        self.state.set_bytes("geometry", bytes(self.saveGeometry()))
        self.state.save()
        if self.worker:
            self.worker.stop()
        self.store.close()
        super().closeEvent(e)

    # ------------------------------------------------------------ 스냅샷
    def on_snapshot(self, snap: Snapshot) -> None:
        self.snap = snap
        s = snap.session
        three = self.cfg.ui.show_three_beat_badge
        if s.phase == "closed":
            guide = f"<b>장 마감</b> · {closed_day_text(s.data_day)}"
        elif s.phase == "watch":
            guide = "<b style='color:#ef6c00'>관망 구간</b> (9:00~9:30)"
        else:
            guide = f"<b>{s.label}</b>"
        if snap.data_src == "db":
            d = snap.data_src_day or s.data_day
            head = "<b>장 마감</b>" if s.phase == "closed" else f"<b>{s.label}</b>"
            guide = f"{head} · 마지막 거래일({d.month}/{d.day}) · DB 기준"
        elif snap.data_src == "close":
            d = snap.data_src_day or s.data_day
            head = "<b>장 마감</b>" if s.phase == "closed" else f"<b>{s.label}</b>"
            guide = f"{head} · 15:30 장 마감 값({d.month}/{d.day})"
            if snap.close_src == "minute":
                guide += f" <span style='color:{muted()}'>· 거래대금은 애프터마켓 포함</span>"
        if snap.theme_rule == "theme_wide" and snap.theme_src == "db" and snap.theme_src_day:
            td = snap.theme_src_day
            if td != (snap.data_src_day or s.data_day):
                guide += f" <span style='color:{muted()}'>· 테마 지표는 {td.month}/{td.day} 일봉</span>"
            elif snap.data_src == "close":
                guide += f" <span style='color:{muted()}'>· 테마 지표는 일봉(애프터마켓 포함 거래대금)</span>"
        self.guide.setText(guide)
        upd = snap.updated_at.strftime("%H:%M:%S") if snap.updated_at else "-"
        cache = f"테마 캐시 {snap.theme_cache_dt:%m/%d}" if snap.theme_cache_dt else "테마 캐시 없음"
        rt_tip = RT_TEXT.get(snap.realtime, snap.realtime) + (f" — {snap.realtime_msg}" if snap.realtime_msg else "")
        self.status.setText(f"마지막 갱신 {upd} · {cache} · "
                            f"<span style='color:{RT_COLOR.get(snap.realtime, muted())}'>●</span> {rt_tip}"
                            + "".join(f" · {x}" for x in (snap.disc_status, snap.news_status) if x))
        self.notice.setText(snap.notice)
        self.notice.setVisible(bool(snap.notice))
        if snap.board.top and not snap.board.leading:
            self.rest.setText("오늘은 쉬는 날 (주도 테마 없음)" if s.live else
                              f"쉬는 날 — 주도 테마 없음 ({closed_day_text(s.data_day)})")
            self.rest.show()
        else:
            self.rest.hide()
        self.strip.update_from(snap)
        self.unclassified.update_from(snap)
        self.side.setTabText(1, f"분류 필요 ({len(snap.unclassified)})")
        self.cards.update_from(snap, three)
        self._show_members()
        self._refresh_materials()

    def _current_members(self):
        if not self.snap:
            return ()
        key = self.cards.current
        if key == UNTHEMED_KEY:
            return self.snap.board.unthemed
        for c in self.snap.board.cards:
            if c.key == key:
                return c.members
        return ()

    def _show_members(self) -> None:
        if self.snap:
            self.table.update_from(self._current_members(), self.snap, self.cfg.ui.show_three_beat_badge)

    def _on_select(self) -> None:
        if self.snap:
            self._row_code = None
            self.cards.update_from(self.snap, self.cfg.ui.show_three_beat_badge)   # 선택 테두리
            self._show_members()
            self._request_news()
            self._refresh_materials(force=True)

    def _on_row(self) -> None:
        rows = {i.row() for i in self.table.selectedItems()}
        code = self.table.codes[min(rows)] if rows and min(rows) < len(self.table.codes) else None
        if code != self._row_code:
            self._row_code = code
            self._request_news()
            self._refresh_materials(force=True)

    # ------------------------------------------------------------ 재료(뉴스·공시)
    def _panel_codes(self) -> list[str]:
        if self._row_code:
            return [self._row_code]
        return [m.quote.code for m in self._current_members()]

    def _request_news(self) -> None:
        if self.worker and hasattr(self.worker, "request_news"):
            self.worker.request_news(self._panel_codes()[: self.cfg.news.max_targets])

    def _center_codes(self) -> set[str]:
        if not self.snap:
            return set()
        codes = {c.leader.quote.code for c in self.snap.board.cards}
        for c in self.snap.board.cards:
            if c.is_leading:
                codes |= {m.quote.code for m in c.members}
        return codes

    def _refresh_materials(self, force: bool = False) -> None:
        """공시·뉴스 DB가 바뀌었거나(material_ver) 선택이 바뀌면 보이는 탭만 다시 읽는다."""
        if not self.snap:
            return
        from goldkey.logic.material import period_start
        now = now_kst()
        codes = self._panel_codes()
        key = (self.snap.material_ver, tuple(codes), self.side.currentIndex())
        if not force and key == self._mat_key:
            return
        self._mat_key = key
        names = {m.quote.code: m.quote.name for m in self._current_members()}
        try:
            if self.side.currentWidget() is self.news:
                since = period_start(now, self.cfg.schedule.close, self.cfg.market.holidays)
                status = " · ".join(x for x in (self.snap.disc_status, self.snap.news_status) if x)
                self.news.show_codes(self.store, codes, names, since, status)
            elif self.side.currentWidget() is self.feed:
                since = period_start(now, self.cfg.schedule.close, self.cfg.market.holidays)
                open_at = datetime.combine(now.date(), self.cfg.schedule.open, now.tzinfo)
                self.feed.reload(self.store, since, now, self._center_codes(), open_at)
        except Exception:      # 화면 갱신 실패로 창이 멈추지 않게
            logging.getLogger("goldkey.ui").exception("재료 패널 갱신 실패")

    def _sync_muted(self, sound_on: bool) -> None:
        if self.worker and hasattr(self.worker, "set_muted"):
            self.worker.set_muted(not sound_on)

    # ------------------------------------------------------------ 알림
    def on_alert(self, title: str, body: str, kind: str) -> None:
        if self.chk_alert.isChecked():
            platform_utils.notify(title, body)
        overnight = kind.startswith(OVERNIGHT_PREFIX)
        if overnight:                       # 시작 때 '장 마감 뒤 중요 공시 N건' 요약: 피드를 장 마감 뒤·중요만으로 연다
            kind = "disc_" + kind.removeprefix(OVERNIGHT_PREFIX)
            self.side.setCurrentWidget(self.feed)
            self._refresh_materials(force=True)
            self.feed.show_overnight_important()
        if self.chk_sound.isChecked():
            snd = self.cfg.alert.sounds.get(kind.removeprefix("disc_")) if kind.startswith("disc_") else None
            if snd:
                platform_utils.play_named(snd["mac"], snd["win"])
            else:
                platform_utils.play_sound(kind)
        self.notice.setText(f"{title}: {body}")
        self.notice.show()

    def on_failed(self, msg: str) -> None:
        QMessageBox.warning(self, "주도센터", f"데이터 수집을 시작하지 못했습니다.\n{msg}")

    # ------------------------------------------------------------ 내 테마 사전
    def _table_menu(self, pos) -> None:
        row = self.table.rowAt(pos.y())
        if row < 0 or row >= len(self.table.codes) or not self.snap:
            return
        code = self.table.codes[row]
        menu = QMenu(self)
        a_assign = menu.addAction("이 종목을 내 테마에 넣기…")
        a_excl = None
        card_name = next((c.name for c in self.snap.board.cards if c.key == self.cards.current
                          and c.kind == "kiwoom"), None)
        if card_name:
            a_excl = menu.addAction(f"'{card_name}' 키움 테마에서 빼기")
        a_open = menu.addAction("내 테마 사전 열기")
        act = menu.exec(self.table.viewport().mapToGlobal(pos))
        if act is a_assign:
            self.assign_my_theme(code)
        elif a_excl is not None and act is a_excl:
            self.store.add_my_theme(code, card_name, "exclude")
            self._dict_changed()
        elif act is a_open:
            self.open_dict()

    def assign_my_theme(self, code: str, name: str | None = None) -> None:
        """종목을 내 테마에 넣는다(name이 없으면 묻는다: 내 테마 목록에서 고르거나 새 이름)."""
        if name is None:
            names = list(self.snap.my_themes) if self.snap else []
            st = self.store.stock(code)
            name, ok = QInputDialog.getItem(self, "내 테마에 넣기",
                                            f"{st.name if st else ''} {code}을(를) 넣을 내 테마(새 이름도 가능):",
                                            names, 0, True)
            if not ok:
                return
        if name and name.strip():
            self.store.add_my_theme(code, name.strip(), "assign")
            self._dict_changed()

    def _unclassified_menu(self, pos) -> None:
        t = self.unclassified.table
        row = t.rowAt(pos.y())
        if row < 0 or row >= len(self.unclassified.codes):
            return
        menu = QMenu(self)
        a = menu.addAction("내 테마에 넣기…")
        if menu.exec(t.viewport().mapToGlobal(pos)) is a:
            self.assign_my_theme(self.unclassified.codes[row])

    def _card_menu(self, key: str, global_pos) -> None:
        if not self.snap:
            return
        card = next((c for c in self.snap.board.cards if c.key == key), None)
        if card is None or card.kind != "kiwoom":
            return
        menu = QMenu(self)
        a_link = menu.addAction(f"'{card.name}'을(를) 내 테마에 연결…")
        a_hide = menu.addAction(f"'{card.name}' 숨기기")
        act = menu.exec(global_pos)
        if act is a_link:
            name, ok = QInputDialog.getItem(self, "내 테마에 연결", f"키움 '{card.name}'을(를) 연결할 내 테마:",
                                            list(self.snap.my_themes) or [card.name], 0, True)
            if ok and name.strip():
                self.store.set_theme_link(card.name, "link", name.strip())
                self._dict_changed()
        elif act is a_hide:
            self.store.set_theme_link(card.name, "hide")
            self._dict_changed()

    def export_unclassified(self, path=None) -> None:
        from goldkey.logic.my_theme_csv import export_unclassified

        if not self.snap:
            return
        day = self.snap.session.data_day
        default = ROOT / "data" / "themes" / f"unclassified_{day:%Y%m%d}.csv"
        if path is None:
            default.parent.mkdir(parents=True, exist_ok=True)
            path, _ = QFileDialog.getSaveFileName(self, "분류 필요 CSV", str(default), "CSV (*.csv)")
        if path:
            from pathlib import Path
            Path(path).write_text(export_unclassified(self.snap.unclassified), encoding="utf-8-sig")

    def open_dict(self) -> None:
        dlg = ThemeDictDialog(self.store, self.snap.theme_names if self.snap else {}, self)
        dlg.exec()
        if dlg.changed:
            self._dict_changed()

    def _dict_changed(self) -> None:
        if self.worker:
            self.worker.request_rebuild()


def run_app(auto: bool = False) -> int:
    from goldkey.app.applock import AppAlreadyRunning, AppLock

    from goldkey.logging_setup import setup_logging
    setup_logging()     # 키·토큰 가림 포매터 포함
    app = QApplication.instance() or QApplication(sys.argv)
    lock = AppLock()
    try:
        lock.acquire()      # 앱은 하나만(두 번째 앱이 첫 앱의 실시간 연결을 끊지 않게)
    except AppAlreadyRunning:
        if auto:                # 자동 실행: 창을 띄우지 않고 로그만
            logging.getLogger("goldkey.ui").info("주도센터 앱이 이미 켜져 있어 자동 실행은 끝냄")
            return 0
        QMessageBox.warning(None, "주도센터", "주도센터 앱이 이미 켜져 있습니다.")
        return 1
    try:
        cfg = load_config()
        win = MainWindow(cfg, auto_quit=cfg.auto.quit_at if auto else None)
        win.show()
        return app.exec()
    finally:
        lock.release()
