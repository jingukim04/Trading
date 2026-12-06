"""내 테마 사전: 키움 테마가 틀린 종목을 화면에서 고친다(키움 테마보다 먼저 적용).

- assign(넣기): 이 종목은 이 테마로 묶는다(키움 테마 이름이면 그 테마, 아니면 새 이름 테마).
- exclude(빼기): 이 종목을 이 키움 테마에서 뺀다.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from goldkey.db.store import Store
from goldkey.logic import my_theme_csv as mc

ACTION_LABEL = {"assign": "넣기", "exclude": "빼기"}


class ThemeDictDialog(QDialog):
    def __init__(self, store: Store, names: dict[str, str], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("내 테마 사전")
        self.resize(560, 360)
        self.store, self.names = store, names
        self.changed = False
        lay = QVBoxLayout(self)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["종목", "종목명", "동작", "테마", "메모"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        lay.addWidget(self.table)
        row = QHBoxLayout()
        delete = QPushButton("선택한 줄 지우기")
        delete.clicked.connect(self._delete)
        row.addWidget(delete)
        row.addStretch(1)
        imp = QPushButton("CSV 가져오기…")
        imp.clicked.connect(self._import)
        exp = QPushButton("CSV 내보내기…")
        exp.clicked.connect(self._export)
        self.chk_replace = QCheckBox("가져올 때 기존 사전 지우기")
        row.addWidget(self.chk_replace)
        row.addWidget(imp)
        row.addWidget(exp)
        lay.addLayout(row)
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        box.rejected.connect(self.reject)
        lay.addWidget(box)
        self._rows: list[dict] = []
        self.reload()

    def reload(self) -> None:
        self._rows = self.store.my_themes()
        self.table.setRowCount(len(self._rows))
        for r, d in enumerate(self._rows):
            st = self.store.stock(d["code"])
            vals = [d["code"], st.name if st else "", ACTION_LABEL[d["action"]], d["theme_name"], d["memo"] or ""]
            for c, v in enumerate(vals):
                self.table.setItem(r, c, QTableWidgetItem(v))

    def _delete(self) -> None:
        rows = sorted({i.row() for i in self.table.selectedIndexes()}, reverse=True)
        for r in rows:
            self.store.delete_my_theme(self._rows[r]["id"])
        if rows:
            self.changed = True
            self.reload()

    # ----- CSV -----
    def preview_text(self, pv: mc.Preview, replace: bool) -> str:
        lines = [f"추가 {len(pv.add)}, 이미 있음(메모만 덮어씀) {len(pv.update)}, 오류 {len(pv.errors)}"]
        if replace:
            lines.append("기존 사전을 모두 지우고 넣습니다.")
        lines += [f"{e.line}번째 줄: {e.reason}" for e in pv.errors[:20]]
        if len(pv.errors) > 20:
            lines.append(f"…오류 {len(pv.errors) - 20}줄 더")
        return "\n".join(lines)

    def import_text(self, text: str, *, replace: bool, confirm=None) -> bool:
        """CSV 글을 읽어 미리보기를 보이고 확인을 받으면 저장. confirm(text) -> bool (테스트용)."""
        rows, errors = mc.parse(text, self.store.stock_names_kinds())
        pv = mc.preview(rows, errors, self.store.my_themes(), replace=replace)
        msg = self.preview_text(pv, replace)
        if not rows:
            QMessageBox.warning(self, "CSV 가져오기", msg + "\n\n넣을 줄이 없습니다.")
            return False
        ok = confirm(msg) if confirm else QMessageBox.question(self, "CSV 가져오기", msg + "\n\n저장할까요?") \
            == QMessageBox.StandardButton.Yes
        if not ok:
            return False
        self.store.import_my_themes([(r.code, r.theme_name, r.action, r.memo) for r in rows], replace=replace)
        self.changed = True
        self.reload()
        return True

    def _import(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "내 테마 사전 CSV", "", "CSV (*.csv);;모든 파일 (*)")
        if path:
            self.import_text(mc.decode(Path(path).read_bytes()), replace=self.chk_replace.isChecked())

    def _export(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "내 테마 사전 CSV로 저장", "my_themes.csv", "CSV (*.csv)")
        if path:
            Path(path).write_text(mc.export(self.store.my_themes()), encoding="utf-8-sig")
