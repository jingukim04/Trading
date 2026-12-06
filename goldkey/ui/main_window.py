"""주도센터 창(영웅문 옆에 두는 창). `uv run python -m goldkey run`.

- 데이터 수집은 MarketWorker(별도 스레드)가 하고, 이 창은 스냅샷을 받아 그리기만 한다.
- 항상 위·알림·소리 토글, 창 크기·위치는 data/ui_state.json에 기억한다.
- 알림·소리는 platform_utils(OS 전용 코드)로 낸다.
"""

from __future__ import annotations

import logging
import sys

from PySide6.QtCore import Qt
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
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from goldkey import platform_utils
from goldkey.app.state import Snapshot
from goldkey.config import ROOT, Config, load_config
from goldkey.db.store import Store
from goldkey.ui.leader_center import UNTHEMED_KEY, CardsPanel, MarketStrip, MemberTable, NewsPanel, closed_day_text
from goldkey.ui.theme_dict_dialog import ThemeDictDialog
from goldkey.ui.widgets import LEAD, MUTED, UiState

log = logging.getLogger("goldkey.ui")

RT_COLOR = {"connected": "#2e7d32", "connecting": "#f9a825", "reconnecting": "#f9a825", "off": "#9e9e9e",
            "stopped": "#c62828"}
RT_TEXT = {"connected": "실시간 연결", "connecting": "실시간 연결 중", "reconnecting": "실시간 다시 연결 중",
           "off": "실시간 꺼짐(장 시간 아님)", "stopped": "실시간 끊김"}


class MainWindow(QMainWindow):
    def __init__(self, cfg: Config, *, ui_state_path=None, start_worker: bool = True) -> None:
        super().__init__()
        self.cfg = cfg
        self.setWindowTitle("황금키 주도센터")
        self.state = UiState(ui_state_path or ROOT / "data" / "ui_state.json",
                             {"always_on_top": cfg.ui.always_on_top, "alerts": cfg.ui.alerts,
                              "sound": cfg.ui.sound})
        self.store = Store(cfg.db_path)      # 화면 스레드 전용 연결(내 테마 사전 쓰기·종목 이름)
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
        btn = QPushButton("내 테마 사전")
        btn.clicked.connect(self.open_dict)
        top.addWidget(btn)
        lay.addLayout(top)

        self.strip = MarketStrip()
        lay.addWidget(self.strip)

        self.rest = QLabel()
        self.rest.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.rest.setStyleSheet(f"font-size:18px; font-weight:bold; color:{LEAD}; padding:4px;")
        self.rest.hide()
        lay.addWidget(self.rest)

        self.notice = QLabel()
        self.notice.setStyleSheet(f"color:{MUTED};")
        lay.addWidget(self.notice)

        split = QSplitter(Qt.Orientation.Vertical)
        self.cards = CardsPanel()
        self.cards.selected.connect(lambda k: self._on_select())
        split.addWidget(self.cards)
        bottom = QSplitter(Qt.Orientation.Horizontal)
        self.table = MemberTable()
        self.table.customContextMenuRequested.connect(self._table_menu)
        bottom.addWidget(self.table)
        self.news = NewsPanel()
        bottom.addWidget(self.news)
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
        self.guide.setText(guide)
        upd = snap.updated_at.strftime("%H:%M:%S") if snap.updated_at else "-"
        cache = f"테마 캐시 {snap.theme_cache_dt:%m/%d}" if snap.theme_cache_dt else "테마 캐시 없음"
        rt_tip = RT_TEXT.get(snap.realtime, snap.realtime) + (f" — {snap.realtime_msg}" if snap.realtime_msg else "")
        self.status.setText(f"마지막 갱신 {upd} · {cache} · "
                            f"<span style='color:{RT_COLOR.get(snap.realtime, MUTED)}'>●</span> {rt_tip}")
        self.notice.setText(snap.notice)
        self.notice.setVisible(bool(snap.notice))
        if snap.board.top and not snap.board.leading:
            self.rest.setText("오늘은 쉬는 날 (주도 테마 없음)" if s.live else
                              f"쉬는 날 — 주도 테마 없음 ({closed_day_text(s.data_day)})")
            self.rest.show()
        else:
            self.rest.hide()
        self.strip.update_from(snap)
        self.cards.update_from(snap, three)
        self._show_members()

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
            self.cards.update_from(self.snap, self.cfg.ui.show_three_beat_badge)   # 선택 테두리
            self._show_members()

    # ------------------------------------------------------------ 알림
    def on_alert(self, title: str, body: str, kind: str) -> None:
        if self.chk_alert.isChecked():
            platform_utils.notify(title, body)
        if self.chk_sound.isChecked():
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
        a_assign = menu.addAction("이 종목을 다른 테마로 넣기…")
        a_excl = None
        card_name = next((c.name for c in self.snap.board.cards if c.key == self.cards.current
                          and c.kind == "kiwoom"), None)
        if card_name:
            a_excl = menu.addAction(f"'{card_name}' 키움 테마에서 빼기")
        a_open = menu.addAction("내 테마 사전 열기")
        act = menu.exec(self.table.viewport().mapToGlobal(pos))
        if act is a_assign:
            names = sorted(set(self.snap.theme_names.values()))
            name, ok = QInputDialog.getItem(self, "테마 넣기", f"{code}을(를) 넣을 테마(새 이름도 가능):",
                                            names, 0, True)
            if ok and name.strip():
                self.store.add_my_theme(code, name.strip(), "assign")
                self._dict_changed()
        elif a_excl is not None and act is a_excl:
            self.store.add_my_theme(code, card_name, "exclude")
            self._dict_changed()
        elif act is a_open:
            self.open_dict()

    def open_dict(self) -> None:
        dlg = ThemeDictDialog(self.store, self.snap.theme_names if self.snap else {}, self)
        dlg.exec()
        if dlg.changed:
            self._dict_changed()

    def _dict_changed(self) -> None:
        if self.worker:
            self.worker.request_rebuild()


def run_app() -> int:
    from goldkey.app.applock import AppAlreadyRunning, AppLock

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    app = QApplication.instance() or QApplication(sys.argv)
    lock = AppLock()
    try:
        lock.acquire()      # 앱은 하나만(두 번째 앱이 첫 앱의 실시간 연결을 끊지 않게)
    except AppAlreadyRunning:
        QMessageBox.warning(None, "주도센터", "주도센터 앱이 이미 켜져 있습니다.")
        return 1
    try:
        win = MainWindow(load_config())
        win.show()
        return app.exec()
    finally:
        lock.release()
