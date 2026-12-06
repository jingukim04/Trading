"""내 테마 사전 창(탭 두 개).

[종목→내 테마]
- assign(넣기): 이 종목을 이 내 테마로 묶는다(내 테마 목록 = assign 줄의 테마 이름들).
- exclude(빼기): 이 종목을 이 키움 테마에서 뺀다.
[키움 테마 연결]
- 키움 테마를 내 테마에 연결하거나 숨긴다(theme_links). 이름이 같은 키움 테마는 자동 연결.
CSV 기본 위치는 data/themes/ (git 제외, 개인 용도).
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QMenu,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from goldkey.config import ROOT
from goldkey.db.store import Store
from goldkey.logic import my_theme_csv as mc
from goldkey.logic import theme_links_csv as lc
from goldkey.logic.themes import MyThemeRule, my_theme_names

ACTION_LABEL = {"assign": "넣기", "exclude": "빼기"}
THEMES_DIR = ROOT / "data" / "themes"


def _table(headers: list[str]) -> QTableWidget:
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
    t.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
    t.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    t.verticalHeader().setVisible(False)
    return t


class ThemeDictDialog(QDialog):
    def __init__(self, store: Store, names: dict[str, str], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("내 테마 사전")
        self.resize(640, 460)
        self.store, self.names = store, names
        self.changed = False
        lay = QVBoxLayout(self)
        self.tabs = QTabWidget()
        lay.addWidget(self.tabs)

        # ---- 탭 1: 종목 → 내 테마
        page = QWidget()
        pl = QVBoxLayout(page)
        self.table = _table(["종목", "종목명", "동작", "테마", "메모"])
        pl.addWidget(self.table)
        row = QHBoxLayout()
        delete = QPushButton("선택한 줄 지우기")
        delete.clicked.connect(self._delete)
        row.addWidget(delete)
        row.addStretch(1)
        self.chk_replace = QCheckBox("가져올 때 기존 사전 지우기")
        row.addWidget(self.chk_replace)
        imp = QPushButton("CSV 가져오기…")
        imp.clicked.connect(self._import)
        exp = QPushButton("CSV 내보내기…")
        exp.clicked.connect(self._export)
        row.addWidget(imp)
        row.addWidget(exp)
        pl.addLayout(row)
        self.tabs.addTab(page, "종목→내 테마")

        # ---- 탭 2: 키움 테마 연결
        page2 = QWidget()
        pl2 = QVBoxLayout(page2)
        self.links_table = _table(["키움 테마", "종목 수", "연결된 내 테마 / 숨김"])
        self.links_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.links_table.customContextMenuRequested.connect(self._link_menu)
        pl2.addWidget(self.links_table)
        row2 = QHBoxLayout()
        row2.addWidget(QLabel("오른쪽 클릭: 연결·숨김·해제"))
        row2.addStretch(1)
        self.chk_replace_links = QCheckBox("가져올 때 기존 연결표 지우기")
        row2.addWidget(self.chk_replace_links)
        imp2 = QPushButton("CSV 가져오기…")
        imp2.clicked.connect(self._import_links)
        exp2 = QPushButton("CSV 내보내기…")
        exp2.clicked.connect(self._export_links)
        row2.addWidget(imp2)
        row2.addWidget(exp2)
        pl2.addLayout(row2)
        self.tabs.addTab(page2, "키움 테마 연결")

        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        box.rejected.connect(self.reject)
        lay.addWidget(box)
        self._rows: list[dict] = []
        self._knames: list[str] = []
        self.reload()

    # ------------------------------------------------------------ 표
    def reload(self) -> None:
        self._rows = self.store.my_themes()
        self.table.setRowCount(len(self._rows))
        for r, d in enumerate(self._rows):
            st = self.store.stock(d["code"])
            vals = [d["code"], st.name if st else "", ACTION_LABEL[d["action"]], d["theme_name"], d["memo"] or ""]
            for c, v in enumerate(vals):
                self.table.setItem(r, c, QTableWidgetItem(v))
        links = self.store.theme_links()
        mine = self._my_names(links)
        counts = self.store.theme_name_counts()
        self._knames = [n for n, _ in counts]
        self.links_table.setRowCount(len(counts))
        for r, (name, n) in enumerate(counts):
            act, target = links.get(name, (None, None))
            state = ("숨김" if act == "hide" else f"→ {target}" if act == "link"
                     else f"→ {name} (이름 같음, 자동)" if name in mine else "")
            for c, v in enumerate([name, str(n), state]):
                self.links_table.setItem(r, c, QTableWidgetItem(v))

    def _my_names(self, links) -> set[str]:
        rules = [MyThemeRule(d["code"], d["theme_name"], d["action"]) for d in self.store.my_themes()]
        return my_theme_names(rules, links)

    def _delete(self) -> None:
        rows = sorted({i.row() for i in self.table.selectedIndexes()}, reverse=True)
        for r in rows:
            self.store.delete_my_theme(self._rows[r]["id"])
        if rows:
            self.changed = True
            self.reload()

    def _link_menu(self, pos) -> None:
        row = self.links_table.rowAt(pos.y())
        if row < 0 or row >= len(self._knames):
            return
        kname = self._knames[row]
        menu = QMenu(self)
        a_link = menu.addAction("내 테마에 연결…")
        a_hide = menu.addAction("숨기기")
        a_clear = menu.addAction("연결·숨김 해제")
        act = menu.exec(self.links_table.viewport().mapToGlobal(pos))
        if act is a_link:
            names = sorted(self._my_names(self.store.theme_links())) or [kname]
            name, ok = QInputDialog.getItem(self, "내 테마에 연결", f"키움 '{kname}'을(를) 연결할 내 테마:", names, 0, True)
            if not (ok and name.strip()):
                return
            self.store.set_theme_link(kname, "link", name.strip())
        elif act is a_hide:
            self.store.set_theme_link(kname, "hide")
        elif act is a_clear:
            self.store.delete_theme_link(kname)
        else:
            return
        self.changed = True
        self.reload()

    # ------------------------------------------------------------ CSV: 종목→내 테마
    def preview_text(self, pv: mc.Preview, replace: bool, what: str = "사전") -> str:
        lines = [f"추가 {len(pv.add)}, 이미 있음(덮어씀) {len(pv.update)}, 오류 {len(pv.errors)}"
                 + (f", 테마 빈칸 건너뜀 {len(pv.skipped)}" if pv.skipped else "")]
        if replace:
            lines.append(f"기존 {what}을(를) 모두 지우고 넣습니다.")
        lines += [f"{e.line}번째 줄: {e.reason}" for e in pv.errors[:20]]
        if len(pv.errors) > 20:
            lines.append(f"…오류 {len(pv.errors) - 20}줄 더")
        return "\n".join(lines)

    def _confirm(self, msg: str, n: int, confirm) -> bool:
        if not n:
            QMessageBox.warning(self, "CSV 가져오기", msg + "\n\n넣을 줄이 없습니다.")
            return False
        if confirm:
            return confirm(msg)
        return QMessageBox.question(self, "CSV 가져오기", msg + "\n\n저장할까요?") == QMessageBox.StandardButton.Yes

    def import_text(self, text: str, *, replace: bool, confirm=None) -> bool:
        """CSV 글을 읽어 미리보기를 보이고 확인을 받으면 저장. confirm(text) -> bool (테스트용)."""
        rows, errors = mc.parse(text, self.store.stock_names_kinds())
        pv = mc.preview(rows, errors, self.store.my_themes(), replace=replace)
        if not self._confirm(self.preview_text(pv, replace), len(rows), confirm):
            return False
        self.store.import_my_themes([(r.code, r.theme_name, r.action, r.memo) for r in rows], replace=replace)
        self.changed = True
        self.reload()
        return True

    def _open_path(self, title: str) -> str:
        THEMES_DIR.mkdir(parents=True, exist_ok=True)
        path, _ = QFileDialog.getOpenFileName(self, title, str(THEMES_DIR), "CSV (*.csv);;모든 파일 (*)")
        return path

    def _save_path(self, title: str, name: str) -> str:
        THEMES_DIR.mkdir(parents=True, exist_ok=True)
        path, _ = QFileDialog.getSaveFileName(self, title, str(THEMES_DIR / name), "CSV (*.csv)")
        return path

    def _import(self) -> None:
        path = self._open_path("내 테마 사전 CSV")
        if path:
            self.import_text(mc.decode(Path(path).read_bytes()), replace=self.chk_replace.isChecked())

    def _export(self) -> None:
        path = self._save_path("내 테마 사전 CSV로 저장", "my_themes.csv")
        if path:
            Path(path).write_text(mc.export(self.store.my_themes()), encoding="utf-8-sig")

    # ------------------------------------------------------------ CSV: 키움 테마 연결
    def import_links_text(self, text: str, *, replace: bool, confirm=None) -> bool:
        rows, errors = lc.parse(text, self._knames)
        have = set() if replace else set(self.store.theme_links())
        pv = mc.Preview([r for r in rows if r.kiwoom_name not in have], [r for r in rows if r.kiwoom_name in have],
                        errors)
        if not self._confirm(self.preview_text(pv, replace, "연결표"), len(rows), confirm):
            return False
        self.store.import_theme_links([(r.kiwoom_name, r.action, r.my_theme, r.memo) for r in rows], replace=replace)
        self.changed = True
        self.reload()
        return True

    def _import_links(self) -> None:
        path = self._open_path("키움 테마 연결표 CSV")
        if path:
            self.import_links_text(mc.decode(Path(path).read_bytes()), replace=self.chk_replace_links.isChecked())

    def _export_links(self) -> None:
        path = self._save_path("키움 테마 연결표 CSV로 저장", "theme_links.csv")
        if path:
            Path(path).write_text(lc.export(self.store.theme_link_rows()), encoding="utf-8-sig")
