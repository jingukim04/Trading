"""주도센터 화면 조각: 시장 요약 띠, 테마 카드, 소속 종목 표, 뉴스·공시 칸(spec.md 4장)."""

from __future__ import annotations

from datetime import date

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from goldkey.app.state import Snapshot
from goldkey.logic.themes import Member, ThemeCard, key_name
from goldkey.ui.widgets import LEAD, color_for, eok, muted, pct, won

UNTHEMED_KEY = "__unthemed__"
FIN_BADGE = "재무✕"
MATERIAL_BADGE = "재료"
BAD_BADGE = "악재"
BADGE_COLOR = {"끼": "#ef6c00", FIN_BADGE: "#c62828", MATERIAL_BADGE: "#2e7d32", BAD_BADGE: "#c62828"}


def badge_html(text: str, color: str, tip: str = "") -> str:
    return (f'<span style="background:{color};color:white;border-radius:3px;padding:0 3px;" '
            f'title="{tip}">&nbsp;{text}&nbsp;</span>')


def member_badges(m: Member, snap: Snapshot, show_three_beat: bool) -> list[tuple[str, str]]:
    """(배지, 설명). 3박자는 7단계 전까지 숨김."""
    out = []
    kd = snap.kki.get(m.quote.code)
    if kd:
        out.append(("끼", f"끼: {kd:%Y-%m-%d} ({snap.kki_rule})"))
    g = snap.gaps.get(m.quote.code)
    if g and g.watching:
        out.append(("갭", f"갭 관찰: 시가 {g.rate:+.1f}% 출발, 장 시작 후 1시간"))
    why = snap.fin_fail.get(m.quote.code)
    if why is not None:
        out.append((FIN_BADGE, f"재무 탈락: {why}" if why else "재무 탈락"))
    mk = snap.materials.get(m.quote.code)
    if mk is not None and (mk.has_material or mk.bad_only):
        head = "재료(전 거래일 15:30 이후 호재·보류 공시" + (" 또는 뉴스" if mk.news else "") + ")" if mk.has_material \
            else "악재 공시만 있음(전 거래일 15:30 이후)"
        tip = "\n".join([head + (" · 시각 추정 포함" if mk.estimated else "")] + [f"· {t}" for t in mk.titles[:6]])
        out.append((MATERIAL_BADGE if mk.has_material else BAD_BADGE, tip))
    # 3박자 배지(show_three_beat)는 7단계에서 3박자 결과가 생기면 붙인다. 그 전에는 항상 숨김.
    return out


class MarketStrip(QFrame):
    """코스피·코스닥 지수와 투자자별 순매수."""

    def __init__(self) -> None:
        super().__init__()
        self.setFrameShape(QFrame.Shape.StyledPanel)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 4, 8, 4)
        self.labels = {k: QLabel("-") for k in ("001", "101", "KOSPI", "KOSDAQ")}
        for k in ("001", "101"):
            lay.addWidget(self.labels[k])
        lay.addStretch(1)
        for k in ("KOSPI", "KOSDAQ"):
            self.labels[k].setTextFormat(Qt.TextFormat.RichText)
            lay.addWidget(self.labels[k])

    def update_from(self, snap: Snapshot) -> None:
        # 장 전: 오늘 지수 등락률·순매수는 0으로 온다. 마지막 거래일 장 마감 값이 있으면 그 날짜를, 없으면 '장 시작 전'
        day = f" <span style='color:{muted()}'>({snap.market_day.month}/{snap.market_day.day})</span>" \
            if snap.preopen and snap.market_day else ""
        before = snap.preopen and snap.market_day is None
        wait = f"<span style='color:{muted()}'>장 시작 전</span>"
        for iv in snap.indices:
            v = "-" if iv.value is None else f"{iv.value:,.2f}"
            rate = wait if before else f'<span style="color:{color_for(iv.change_rate)}">{pct(iv.change_rate)}</span>'
            self.labels[iv.code].setText(f"<b>{iv.name}</b> {v} {rate}{day}")
        if before:
            for k, label in (("KOSPI", "코스피"), ("KOSDAQ", "코스닥")):
                self.labels[k].setText(f"<b>{label} 순매수</b> {wait}&nbsp;&nbsp;")
            return
        for f in snap.flows:
            parts = []
            for name, v in (("외국인", f.foreign_krw), ("기관", f.inst_krw), ("개인", f.indiv_krw)):
                c = color_for(v / 1e8 if v else 0)
                parts.append(f'{name} <span style="color:{c}">{eok(v, signed=True)}</span>')
            label = "코스피" if f.market == "KOSPI" else "코스닥"
            self.labels[f.market].setText(f"<b>{label} 순매수</b> " + " ".join(parts) + day + "&nbsp;&nbsp;")


class CardWidget(QFrame):
    clicked = Signal(str)
    menu_requested = Signal(str, object)     # 키, 화면 좌표

    def __init__(self, key: str) -> None:
        super().__init__()
        self.key = key
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 6, 8, 6)
        self.title = QLabel()
        self.title.setTextFormat(Qt.TextFormat.RichText)
        self.body = QLabel()
        self.body.setTextFormat(Qt.TextFormat.RichText)
        lay.addWidget(self.title)
        lay.addWidget(self.body)

    def mousePressEvent(self, e) -> None:  # noqa: N802
        self.clicked.emit(self.key)

    def contextMenuEvent(self, e) -> None:  # noqa: N802
        self.menu_requested.emit(self.key, e.globalPos())

    def show_card(self, card: ThemeCard | None, members: tuple[Member, ...], snap: Snapshot,
                  selected: bool, show_three_beat: bool) -> None:
        lead = card.is_leading if card else False
        name = card.name if card else "테마 없음(+4% 이상)"
        tag = badge_html("주도", LEAD) + " " if lead else ""
        if card and card.kind == "sector":
            tag += badge_html("업종", "#607d8b") + " "
            self.setToolTip("키움 테마가 없어 업종(stocks.up_name) 기준으로 묶음. 단위가 커서 관련 없는 종목이 섞일 수 있음"
                            + ("" if lead else " · 주도 판정·알림 제외(leader.sector_can_lead)"))
        elif card and card.kind == "my":
            self.setToolTip("내 테마(직접 넣은 종목 + 연결된 키움 테마)")
        elif card and card.kind == "kiwoom":
            tag += badge_html("키움", "#8d6e63") + " "
            self.setToolTip("내 테마에 연결 안 된 키움 테마(보조). 오른쪽 클릭: 내 테마에 연결 / 숨기기")
        else:
            self.setToolTip("")
        value = sum(m.quote.value_krw or 0 for m in members)
        self.title.setText(f"{tag}<b style='font-size:14px'>{name}</b>")
        if members:
            ld = members[0]
            lb = member_badges(ld, snap, show_three_beat)
            bds = " ".join(badge_html(b, BADGE_COLOR.get(b, "#6a1b9a"), tip) for b, tip in lb)
            for b, tip in lb:   # QLabel 안 span의 title은 마우스를 올려도 안 보여서 카드 툴팁에 한 줄 더함
                if b in (FIN_BADGE, MATERIAL_BADGE, BAD_BADGE):
                    self.setToolTip("\n".join(t for t in (self.toolTip(), f"대장 {ld.quote.name} {tip}") if t))
            if card:
                stats = card_stats_text(card)
                if snap.theme_rule == "theme_wide":
                    judge = ("주도 기준(종목 수·R·상승 비율·+5% 수·거래대금) 모두 충족" if not card.misses
                             else "주도 기준 미달: " + " · ".join(card.misses))
                    self.setToolTip("\n".join(t for t in (self.toolTip(), judge) if t))
            else:
                stats = f"{len(members)}종목 · 합산 {eok(value)}"
            low = (" " + badge_html("100억 미만", "#9e9e9e", "대장 후보(거래대금 100억 이상)가 없어 등락률 1위")
                   if card and card.leader_low_value else "")
            also = (f"<br><span style='color:{muted()}'>같이 움직인 테마: {', '.join(card.also_moved)}</span>"
                    if card and card.also_moved else "")
            self.body.setText(
                f"{stats}<br>대장 <b>{ld.quote.name}</b> "
                f"<span style='color:{color_for(ld.quote.change_rate)}'>{pct(ld.quote.change_rate)}</span>"
                f"{low} {bds}{also}")
        border = "3px solid #1976d2" if selected else ("2px solid " + LEAD if lead else "1px solid #bbb")
        # 배경·글자 모두 시스템 팔레트(Base/Text)를 따른다. 다크 모드에서 흰 배경에 흰 글자가 되지 않게(2026-12-07).
        self.setStyleSheet(f"CardWidget {{ border:{border}; border-radius:6px; background:palette(base); }} "
                           "CardWidget QLabel { color:palette(text); background:transparent; }")


def card_stats_text(card: ThemeCard) -> str:
    """'10종목 · 2,894억 · 평소 2.9배 · R +7.8% · 상승 90% · +5%↑ 4 · 상한가 1'."""
    parts = [f"{card.n}종목", eok(card.value_sum_krw)]
    if card.multiple is not None:
        parts.append(f"평소 {card.multiple:.1f}배")
    if card.wrate is not None:
        parts.append(f"R {card.wrate:+.1f}%")
    if card.up_ratio is not None:
        parts.append(f"상승 {round(card.up_ratio * 100)}%")
    parts.append(f"+5%↑ {card.up_strong}")
    if card.limit_up:
        parts.append(f"상한가 {card.limit_up}")
    return " · ".join(parts)


class CardsPanel(QScrollArea):
    selected = Signal(str)
    menu_requested = Signal(str, object)

    def __init__(self, columns: int = 3) -> None:
        super().__init__()
        self.setWidgetResizable(True)
        self.columns = columns
        self.inner = QWidget()
        self.grid = QGridLayout(self.inner)
        self.grid.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.setWidget(self.inner)
        self.cards: dict[str, CardWidget] = {}
        self.current: str | None = None

    def update_from(self, snap: Snapshot, show_three_beat: bool) -> None:
        entries: list[tuple[str, ThemeCard | None, tuple[Member, ...]]] = [
            (c.key, c, c.members) for c in snap.board.cards]
        if snap.board.unthemed:
            entries.append((UNTHEMED_KEY, None, snap.board.unthemed))
        keys = [k for k, *_ in entries]
        for k in list(self.cards):
            if k not in keys:
                w = self.cards.pop(k)
                self.grid.removeWidget(w)
                w.deleteLater()
        for i, (k, card, members) in enumerate(entries):
            w = self.cards.get(k)
            if w is None:
                w = CardWidget(k)
                w.clicked.connect(self._on_click)
                w.menu_requested.connect(self.menu_requested.emit)
                self.cards[k] = w
            self.grid.addWidget(w, i // self.columns, i % self.columns)
            w.show_card(card, members, snap, k == self.current, show_three_beat)
        if self.current not in keys:
            self.current = keys[0] if keys else None

    def _on_click(self, key: str) -> None:
        self.current = key
        self.selected.emit(key)


SOURCE_TAG = {"my": "", "linked": " (연결)", "kiwoom": " (키움)", "sector": "", "none": ""}

COLUMNS = ["순위", "종목", "현재가", "등락률", "거래대금", "배지", "테마"]


class MemberTable(QTableWidget):
    def __init__(self) -> None:
        super().__init__(0, len(COLUMNS))
        self.setHorizontalHeaderLabels(COLUMNS)
        self.verticalHeader().setVisible(False)
        self.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.horizontalHeader().setStretchLastSection(True)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.codes: list[str] = []

    def update_from(self, members: tuple[Member, ...], snap: Snapshot, show_three_beat: bool) -> None:
        self.setRowCount(len(members))
        self.codes = [m.quote.code for m in members]
        for r, m in enumerate(members):
            q = m.quote
            g = snap.gaps.get(q.code)
            mb = member_badges(m, snap, show_three_beat)
            badges = [b for b, _ in mb]
            tips = [t for _, t in mb]
            if g and not g.watching:
                badges.append(f"갭 {g.rate:+.1f}% 출발")
            keys = (m.best_key,) if m.best_key else m.theme_keys     # theme_wide: 그날 가장 강한 테마 하나
            themes = [key_name(k, snap.theme_names) for k in keys]
            theme_txt = ", ".join(themes) + SOURCE_TAG.get(m.source, "")
            if m.halted:
                badges.append("거래정지")
            vals = [str(m.rank) if m.rank else "-", f"{q.name} {q.code}", won(q.price), pct(q.change_rate), eok(q.value_krw),
                    " ".join(badges), theme_txt]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if c in (0, 2, 3, 4):
                    it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if c == 3:
                    it.setForeground(QColor(color_for(q.change_rate)))
                if m.halted:
                    it.setForeground(QColor(muted()))
                if c == 6 and len(m.theme_keys) > 1:
                    it.setToolTip("속한 테마: " + ", ".join(key_name(k, snap.theme_names) for k in m.theme_keys))
                if c == 5 and g and not g.watching and len(badges) == 1:
                    it.setForeground(QColor(muted()))
                if c == 5 and tips:
                    it.setToolTip("\n".join(tips))          # 재무✕ 사유 등
                    if FIN_BADGE in badges or BAD_BADGE in badges:
                        it.setForeground(QColor(BADGE_COLOR[FIN_BADGE]))
                    elif MATERIAL_BADGE in badges:
                        it.setForeground(QColor(BADGE_COLOR[MATERIAL_BADGE]))
                self.setItem(r, c, it)


class NewsPanel(QLabel):
    def __init__(self) -> None:
        super().__init__("뉴스·공시: 5단계 후 표시")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setStyleSheet(f"color:{muted()}; border:1px dashed #bbb; padding:12px;")
        self.setMinimumHeight(80)


def closed_day_text(d: date) -> str:
    return f"마지막 거래일 {d.month}/{d.day} 기준"


class UnclassifiedPanel(QWidget):
    """분류 필요: 그날 거래대금 상위 30에 들었는데 내 테마(직접·연결)가 없는 종목. 오른쪽 클릭으로 바로 넣기."""
    export_requested = Signal()

    COLS = ["최고순위", "종목", "최고등락률", "거래대금", "힌트(키움 테마·업종)"]

    def __init__(self) -> None:
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.table = QTableWidget(0, len(self.COLS))
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        lay.addWidget(self.table)
        row = QHBoxLayout()
        row.addWidget(QLabel("오른쪽 클릭: 내 테마에 넣기"))
        row.addStretch(1)
        btn = QPushButton("CSV 내보내기…")
        btn.clicked.connect(self.export_requested.emit)
        row.addWidget(btn)
        lay.addLayout(row)
        self.codes: list[str] = []

    def update_from(self, snap: Snapshot) -> None:
        rows = snap.unclassified
        self.codes = [r["code"] for r in rows]
        self.table.setRowCount(len(rows))
        for i, r in enumerate(rows):
            chg = r.get("max_chg")
            vals = [str(r.get("best_rank") or ""), f"{r.get('name') or ''} {r['code']}", pct(chg),
                    eok(r.get("value_krw")), r.get("hint") or ""]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if c in (0, 2, 3):
                    it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if c == 2:
                    it.setForeground(QColor(color_for(chg)))
                self.table.setItem(i, c, it)
