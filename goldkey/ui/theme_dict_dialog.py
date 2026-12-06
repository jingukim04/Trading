"""내 테마 사전: 키움 테마가 틀린 종목을 화면에서 고친다(키움 테마보다 먼저 적용).

- assign(넣기): 이 종목은 이 테마로 묶는다(키움 테마 이름이면 그 테마, 아니면 새 이름 테마).
- exclude(빼기): 이 종목을 이 키움 테마에서 뺀다.
"""

from __future__ import annotations

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from goldkey.db.store import Store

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
