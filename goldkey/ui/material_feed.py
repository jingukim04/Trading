"""뉴스·공시 패널(선택한 카드·종목)과 공시 피드 탭. DB만 읽는다(DART·네이버 호출은 작업 스레드)."""

from __future__ import annotations

import html
from datetime import date, datetime

from PySide6.QtCore import QUrl
from PySide6.QtGui import QColor, QDesktopServices, QFont
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from goldkey.dart.disclosure import viewer_url
from goldkey.db.store import Store
from goldkey.logic import material as mt
from goldkey.ui.widgets import muted

CAT_TEXT = {"good": "호재", "hold": "보류", "bad": "악재", "none": "-"}
CAT_COLOR = {"good": "#2e7d32", "hold": "#ef6c00", "bad": "#c62828", "none": "#888888"}
REASON_SHORT = {"visible": "주도센터", "contract": "계약≥매출10%", "dilution": "희석≥시총10%", "status": "상태"}


def _at(r: dict) -> tuple[datetime, bool]:
    seen = datetime.fromisoformat(r["first_seen_at"])
    return mt.event_time(seen, date.fromisoformat(r["rcept_dt"]), r["seen_src"])


def _hm(r: dict, today: date | None = None) -> tuple[str, bool]:
    at, est = _at(r)
    t = f"{at:%H:%M}" if today is not None and at.date() == today else f"{at:%m/%d %H:%M}"
    return ("~" + t if est else t), est


def _news_time(s: str | None) -> str:
    if not s:
        return ""
    try:
        return f"{datetime.fromisoformat(s):%m/%d %H:%M}"
    except ValueError:
        return ""


class MaterialPanel(QTextBrowser):
    """선택한 테마 카드(또는 종목)의 재료 기간 공시·뉴스. 링크를 누르면 브라우저로 연다."""

    def __init__(self) -> None:
        super().__init__()
        self.setOpenExternalLinks(True)
        self.codes: list[str] = []
        self.status_line = ""

    def show_codes(self, store: Store, codes: list[str], names: dict[str, str], since: datetime,
                   status: str = "") -> None:
        self.codes, self.status_line = list(codes), status
        discs = [r for r in store.disclosures(since=since.date(), codes=codes)
                 if r["category"] != "none" and mt.in_period(_disc(r), since, datetime.max.replace(tzinfo=since.tzinfo))]
        news = store.news_for(codes, since=since.isoformat(timespec="seconds"), limit=60)
        out = [f"<div style='color:{muted()}'>{html.escape(status)} · 전 거래일 15:30 이후</div>"]
        out.append("<h4 style='margin:4px 0'>공시</h4>")
        if not discs:
            out.append(f"<div style='color:{muted()}'>없음</div>")
        for r in discs[:60]:
            t, _ = _hm(r)
            c = r["category"]
            fix = " <span style='color:#888'>[정정]</span>" if r["correction"] else ""
            imp = " <b>★</b>" if r.get("important") else ""
            out.append(f"<div style='margin-top:4px'>{t} <span style='color:{CAT_COLOR[c]}'>●{CAT_TEXT[c]}</span>{imp} "
                       f"<b>{html.escape(names.get(r['code'], r.get('corp_name') or ''))}</b> "
                       f"<a href='{viewer_url(r['rcept_no'])}'>{html.escape(mt.clean_title(r['report_nm']))}</a>{fix}</div>")
            if r.get("comment"):
                body = "<br>".join(html.escape(x) for x in r["comment"].split("\n"))
                out.append(f"<div style='margin-left:14px;color:{muted()};font-size:small'>{body}</div>")
        out.append("<h4 style='margin:8px 0 4px'>뉴스</h4>")
        if not news:
            out.append(f"<div style='color:{muted()}'>없음</div>")
        for n in news:
            out.append(f"<div>{_news_time(n['pub_at'] or n['fetched_at'])} "
                       f"<b>{html.escape(names.get(n['code'], ''))}</b> "
                       f"<a href='{html.escape(n['link'], quote=True)}'>{html.escape(n['title'])}</a></div>")
        self.setHtml("".join(out))


def _disc(r: dict) -> mt.Disc:
    from goldkey.app.materials import disc_from_row
    return disc_from_row(r)


class DisclosureFeed(QWidget):
    """재료 기간(전 거래일 15:30 이후) 공시 최신순. 분류 필터·주도센터 종목만·중요만 보기·장 마감 뒤만
    (전 거래일 15:30 ~ 오늘 장 시작 전). 두 번 누르면 DART 뷰어."""

    COLS = ["시각", "종목", "분류", "규칙", "제목", "중요"]

    def __init__(self) -> None:
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        bar = QHBoxLayout()
        self.cat = QComboBox()
        for label, key in (("전체", ""), ("호재", "good"), ("악재", "bad"), ("보류", "hold"), ("없음", "none")):
            self.cat.addItem(label, key)
        self.chk_center = QCheckBox("주도센터 종목만")
        self.chk_important = QCheckBox("중요만 보기")
        self.chk_overnight = QCheckBox("장 마감 뒤만")
        self.chk_overnight.setToolTip("전 거래일 15:30 뒤 ~ 오늘 장 시작 전 공시(다음 날 갭 재료)")
        self.count = QLabel()
        bar.addWidget(self.cat)
        bar.addWidget(self.chk_center)
        bar.addWidget(self.chk_important)
        bar.addWidget(self.chk_overnight)
        bar.addStretch(1)
        bar.addWidget(self.count)
        lay.addLayout(bar)
        self.table = QTableWidget(0, len(self.COLS))
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.horizontalHeader().setStretchLastSection(False)
        self.table.cellDoubleClicked.connect(self._open)
        lay.addWidget(self.table, 1)
        self.rcept: list[str] = []
        self._rows: list[dict] = []
        self._center: set[str] = set()
        self._today: date | None = None
        self._open: datetime | None = None
        for w in (self.chk_center, self.chk_important, self.chk_overnight):
            w.toggled.connect(lambda _v: self._render())
        self.cat.currentIndexChanged.connect(lambda _i: self._render())

    def reload(self, store: Store, since: datetime, now: datetime, center_codes: set[str],
               open_at: datetime | None = None) -> None:
        """since(재료 기간 시작) < 공시 시각 ≤ now. open_at = 오늘 장 시작(장 마감 뒤만 필터의 끝)."""
        rows = store.disclosures(since=since.date(), universe_only=True)
        self._rows = [r for r in rows if since < _at(r)[0] <= now]
        self._center = set(center_codes)
        self._today, self._open = now.date(), open_at
        self._render()

    def show_overnight_important(self) -> None:
        """요약 알림(장 마감 뒤 중요 공시)을 받으면: 전체 분류·장 마감 뒤만·중요만."""
        self.cat.setCurrentIndex(0)
        self.chk_center.setChecked(False)
        self.chk_overnight.setChecked(True)
        self.chk_important.setChecked(True)
        self._render()

    def visible_rows(self) -> list[dict]:
        cat = self.cat.currentData()
        rows = self._rows
        if cat:
            rows = [r for r in rows if r["category"] == cat]
        if self.chk_center.isChecked():
            rows = [r for r in rows if r["code"] in self._center]
        if self.chk_important.isChecked():
            rows = [r for r in rows if r.get("important")]
        if self.chk_overnight.isChecked() and self._open is not None:
            rows = [r for r in rows if _at(r)[0] < self._open]
        return rows

    def _render(self) -> None:
        rows = self.visible_rows()
        self.table.setRowCount(len(rows))
        self.rcept = [r["rcept_no"] for r in rows]
        bold = QFont()
        bold.setBold(True)
        for i, r in enumerate(rows):
            t, est = _hm(r, self._today)
            c = r["category"]
            imp = r.get("important")
            vals = [t, f"{r.get('corp_name') or ''} {r['code']}", CAT_TEXT[c] + (" 정정" if r["correction"] else ""),
                    r.get("rule") or "", mt.clean_title(r["report_nm"]),
                    ", ".join(REASON_SHORT.get(x, x) for x in r.get("reasons") or []) if imp else ""]
            for j, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if j == 2:
                    it.setForeground(QColor(CAT_COLOR[c]))
                if imp:
                    it.setFont(bold)
                if j == 0 and est:
                    it.setToolTip("앱이 직접 보지 못한 공시: 시각 추정(접수일 기준)")
                if j == 4 and r.get("comment"):
                    it.setToolTip(r["comment"])
                self.table.setItem(i, j, it)
        self.table.resizeColumnsToContents()
        self.count.setText(f"{len(rows)}/{len(self._rows)}건")

    def _open(self, row: int, _col: int) -> None:
        if 0 <= row < len(self.rcept):
            QDesktopServices.openUrl(QUrl(viewer_url(self.rcept[row])))
