import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from datetime import date, datetime  # noqa: E402

import pytest  # noqa: E402

from goldkey.app.state import FlowView, IndexView, Snapshot  # noqa: E402
from goldkey.clock import KST  # noqa: E402
from goldkey.config import Config, KiwoomConfig  # noqa: E402
from goldkey.logic.badges import Gap  # noqa: E402
from goldkey.logic.session import Session  # noqa: E402
from goldkey.logic.themes import Quote, build_board  # noqa: E402

QtWidgets = pytest.importorskip("PySide6.QtWidgets")


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def snapshot(leading=True):
    chg = [7.0, 6.0, 5.5] if leading else [7.0, 4.2, 4.1]
    quotes = [Quote(f"00000{i}", f"종목{i}", 10000, c, (9 - i) * 10**11, 10300, 10000) for i, c in enumerate(chg)]
    quotes.append(Quote("000009", "무테마", 10000, 9.0, 10**10))
    board = build_board(quotes, kinds={}, stock_themes={q.code: ["T1"] for q in quotes[:3]},
                        theme_names={"T1": "반도체"})
    return Snapshot(board=board, session=Session("closed", False, False, date(2026, 12, 4)),
                    indices=(IndexView("001", "코스피", 5241.55, -5.01), IndexView("101", "코스닥", 711.39, -5.92)),
                    flows=(FlowView("KOSPI", -981_200_000_000, 565_600_000_000, -506_900_000_000),),
                    kki={"000000": date(2026, 11, 3)}, gaps={"000001": Gap(3.0, False)},
                    updated_at=datetime(2026, 12, 6, 14, 0, tzinfo=KST), theme_cache_dt=date(2026, 12, 6),
                    theme_names={"T1": "반도체"})


def test_window_renders_snapshot(app, tmp_path):
    from goldkey.ui.main_window import MainWindow
    cfg = Config(kiwoom=KiwoomConfig(), db_path=tmp_path / "m.db")
    w = MainWindow(cfg, ui_state_path=tmp_path / "ui.json", start_worker=False)
    w.on_snapshot(snapshot())
    assert len(w.cards.cards) == 2                                 # 반도체 + 테마 없음
    assert w.table.rowCount() == 3 and w.table.item(0, 1).text().startswith("종목0")
    assert "끼" in w.table.item(0, 5).text()
    assert "갭 +3.0% 출발" in w.table.item(1, 5).text()          # 장 마감: 배지 대신 정보
    assert "3박자" not in "".join(w.table.item(r, 5).text() for r in range(3))
    assert "공시" in w.news.toPlainText() and "없음" in w.news.toPlainText()
    assert "마지막 거래일 12/4" in w.guide.text() and w.rest.isHidden()
    assert "코스피" in w.strip.labels["001"].text() and "-9,812억" in w.strip.labels["KOSPI"].text()
    w.on_snapshot(snapshot(leading=False))
    assert not w.rest.isHidden() and "쉬는 날" in w.rest.text()
    w.close()
    assert (tmp_path / "ui.json").exists()


def test_eok_format():
    from goldkey.ui.widgets import eok
    assert eok(981_200_000_000, signed=True) == "+9,812억"
    assert eok(-1_234_500_000_000) == "-1.23조" and eok(None) == "-"


def test_sector_card_badge_and_csv_import_dialog(app, tmp_path):
    from goldkey.db.store import StockRow, Store
    from goldkey.ui.main_window import MainWindow
    from goldkey.ui.theme_dict_dialog import ThemeDictDialog
    quotes = [Quote("000001", "가", 10000, 9.0, 10**11), Quote("000002", "나", 10000, 8.0, 10**11)]
    board = build_board(quotes, kinds={}, stock_themes={}, theme_names={}, sectors={"000001": "IT 서비스",
                                                                                      "000002": "IT 서비스"})
    snap = Snapshot(board=board, session=Session("closed", False, False, date(2026, 12, 4)))
    cfg = Config(kiwoom=KiwoomConfig(), db_path=tmp_path / "m.db")
    w = MainWindow(cfg, ui_state_path=tmp_path / "ui.json", start_worker=False)
    w.on_snapshot(snap)
    card = next(iter(w.cards.cards.values()))
    assert "업종: IT 서비스" in card.title.text() and "주도 판정·알림 제외" in card.toolTip()
    assert w.table.item(0, 6).text() == "업종: IT 서비스"
    w.close()
    with Store(tmp_path / "m.db") as st:
        st.upsert_stocks([StockRow("000001", "가", "KOSPI", "0", "common")])
        dlg = ThemeDictDialog(st, {})
        seen = []
        assert dlg.import_text("종목코드,테마\n가,로봇\n없음,X\n", replace=False,
                               confirm=lambda m: seen.append(m) or True)
        assert "추가 1" in seen[0] and "3번째 줄" in seen[0]
        assert dlg.table.rowCount() == 1 and dlg.changed


def test_unclassified_tab_kiwoom_badge_and_link_tab(app, tmp_path):
    from dataclasses import replace

    from goldkey.db.store import Store
    from goldkey.ui.main_window import MainWindow
    from goldkey.ui.theme_dict_dialog import ThemeDictDialog
    cfg = Config(kiwoom=KiwoomConfig(), db_path=tmp_path / "m.db")
    w = MainWindow(cfg, ui_state_path=tmp_path / "ui.json", start_worker=False)
    snap = replace(snapshot(), unclassified=({"code": "000009", "name": "무테마", "best_rank": 4, "max_chg": 9.0,
                                              "value_krw": 10**10, "hint": "업종: 화학"},))
    w.on_snapshot(snap)
    assert w.side.tabText(1) == "분류 필요 (1)" and w.unclassified.table.item(0, 1).text() == "무테마 000009"
    card = w.cards.cards["T1"]
    assert "키움" in card.title.text()                               # 연결 안 된 키움 테마 = 보조
    out = tmp_path / "u.csv"
    w.export_unclassified(out)
    assert out.read_text(encoding="utf-8-sig").splitlines()[1].startswith("000009,,넣기,무테마")
    w.close()
    with Store(":memory:") as s:
        s.conn.execute("INSERT INTO themes (theme_cd, name, stock_cnt, updated_dt) VALUES ('1', '반도체', 1, '2026-12-06')")
        dlg = ThemeDictDialog(s, {})
        assert dlg.tabs.count() == 2 and dlg.links_table.rowCount() == 1
        assert dlg.import_links_text("반도체,반도체주,연결,\n", replace=False, confirm=lambda m: True)
        assert dlg.links_table.item(0, 2).text() == "→ 반도체주"
        dlg.close()


def test_db_source_guide_text(app, tmp_path):
    from dataclasses import replace

    from goldkey.ui.main_window import MainWindow
    cfg = Config(kiwoom=KiwoomConfig(), db_path=tmp_path / "m.db")
    w = MainWindow(cfg, ui_state_path=tmp_path / "ui.json", start_worker=False)
    w.on_snapshot(replace(snapshot(), data_src="db", data_src_day=date(2026, 12, 4)))
    assert "마지막 거래일(12/4) · DB 기준" in w.guide.text()
    w.close()


def _ink_pixels(widget, bg) -> int:
    """위젯 그림에서 배경색과 밝기가 크게 다른 픽셀 수."""
    img = widget.grab().toImage()
    lum = lambda c: 0.299 * c.red() + 0.587 * c.green() + 0.114 * c.blue()   # noqa: E731
    b = lum(bg)
    return sum(1 for x in range(0, img.width(), 2) for y in range(0, img.height(), 2)
               if abs(lum(img.pixelColor(x, y)) - b) > 80)


@pytest.mark.parametrize("dark", [False, True])
def test_card_text_visible_in_light_and_dark(app, dark):
    from PySide6.QtGui import QColor, QPalette

    from goldkey.ui.leader_center import CardWidget
    old = app.palette()
    pal = QPalette(old)
    if dark:
        for role, col in [(QPalette.ColorRole.Window, "#1e1e1e"), (QPalette.ColorRole.Base, "#232323"),
                          (QPalette.ColorRole.Text, "#f0f0f0"), (QPalette.ColorRole.WindowText, "#f0f0f0")]:
            pal.setColor(role, QColor(col))
    app.setPalette(pal)
    try:
        snap = snapshot()
        card = snap.board.cards[0]
        w = CardWidget(card.key)
        w.resize(320, 90)
        w.show_card(card, card.members, snap, selected=False, show_three_beat=False)
        w.show()
        app.processEvents()
        bg = w.grab().toImage().pixelColor(5, w.height() // 2)
        text = w.title.palette().color(QPalette.ColorRole.Text)
        assert abs(bg.lightness() - text.lightness()) > 100              # 배경과 글자색이 다름
        assert _ink_pixels(w.title, bg) > 30 and _ink_pixels(w.body, bg) > 30   # 테마명·본문 글자가 실제로 보임
        w.close()
    finally:
        app.setPalette(old)


def _contrast(a, b) -> float:
    def rl(c):
        def ch(v):
            v /= 255
            return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
        return 0.2126 * ch(c.red()) + 0.7152 * ch(c.green()) + 0.0722 * ch(c.blue())
    hi, lo = sorted((rl(a), rl(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


@pytest.mark.parametrize("dark", [False, True])
def test_gray_and_blue_readable_in_dark(app, dark):
    from PySide6.QtGui import QColor, QPalette

    from goldkey.ui import widgets as wd
    old = app.palette()
    pal = QPalette(old)
    base = "#232323" if dark else "#ffffff"
    pal.setColor(QPalette.ColorRole.Base, QColor(base))
    app.setPalette(pal)
    try:
        assert wd.is_dark() == dark
        if dark:
            for c in (wd.flat(), wd.muted(), wd.down(), wd.color_for(0.0), wd.color_for(-1.0)):
                assert _contrast(QColor(c), QColor(base)) >= 4.5, c       # 다크 배경에서 읽힘
        else:
            assert (wd.flat(), wd.muted(), wd.down()) == (wd.FLAT, wd.MUTED, wd.DOWN)   # 밝은 모드는 그대로
    finally:
        app.setPalette(old)


def test_preopen_bar_and_close_guide(app, tmp_path):
    from dataclasses import replace

    from goldkey.ui.main_window import MainWindow
    cfg = Config(kiwoom=KiwoomConfig(), db_path=tmp_path / "m.db")
    w = MainWindow(cfg, ui_state_path=tmp_path / "ui.json", start_worker=False)
    pre = Session("pre", True, False, date(2026, 12, 4))
    w.on_snapshot(replace(snapshot(), session=pre, preopen=True))          # 스냅샷 없음 → 장 시작 전
    assert "장 시작 전" in w.strip.labels["001"].text() and "+0.00%" not in w.strip.labels["001"].text()
    assert "장 시작 전" in w.strip.labels["KOSPI"].text() and "억" not in w.strip.labels["KOSPI"].text()
    w.on_snapshot(replace(snapshot(), session=pre, preopen=True, market_day=date(2026, 12, 4),
                          data_src="close", data_src_day=date(2026, 12, 4), close_src="live"))
    assert "-5.01%" in w.strip.labels["001"].text() and "(12/4)" in w.strip.labels["001"].text()
    assert "-9,812억" in w.strip.labels["KOSPI"].text()
    assert "15:30 장 마감 값(12/4)" in w.guide.text() and "애프터마켓" not in w.guide.text()
    w.on_snapshot(replace(snapshot(), data_src="close", data_src_day=date(2026, 12, 7), close_src="minute"))
    assert "15:30 장 마감 값(12/7)" in w.guide.text() and "거래대금은 애프터마켓 포함" in w.guide.text()
    w.close()


def test_auto_quit_only_auto_started_after_snapshot(app, tmp_path):
    from datetime import time

    from goldkey.ui.main_window import MainWindow
    cfg = Config(kiwoom=KiwoomConfig(), db_path=tmp_path / "m.db")
    morning = datetime(2026, 12, 9, 8, 15, tzinfo=KST)
    w = MainWindow(cfg, ui_state_path=tmp_path / "ui.json", start_worker=False, auto_quit=time(16, 0),
                   started_at=morning)
    assert not w.check_auto_quit(datetime(2026, 12, 9, 15, 59, tzinfo=KST))       # 16:00 전
    assert not w.check_auto_quit(datetime(2026, 12, 9, 16, 5, tzinfo=KST))        # 스냅샷 아직 없음
    w.store.save_close_snapshot(date(2026, 12, 9), "live", [], [], [])
    assert w.check_auto_quit(datetime(2026, 12, 9, 16, 5, tzinfo=KST))            # 스냅샷 뒤 16:00 → 닫음
    hand = MainWindow(cfg, ui_state_path=tmp_path / "ui2.json", start_worker=False, started_at=morning)
    assert not hand.check_auto_quit(datetime(2026, 12, 9, 17, 0, tzinfo=KST))     # 손으로 켠 앱은 안 닫힘
    hand.close()
    late = MainWindow(cfg, ui_state_path=tmp_path / "ui3.json", start_worker=False, auto_quit=time(16, 0),
                      started_at=datetime(2026, 12, 10, 8, 15, tzinfo=KST))
    assert late.check_auto_quit(datetime(2026, 12, 10, 16, 31, tzinfo=KST))      # 스냅샷 없어도 30분 지나면 닫음


def test_finance_fail_badge_and_tooltip(app, tmp_path):
    from dataclasses import replace

    from goldkey.ui.main_window import MainWindow
    cfg = Config(kiwoom=KiwoomConfig(), db_path=tmp_path / "m.db")
    w = MainWindow(cfg, ui_state_path=tmp_path / "ui.json", start_worker=False)
    why = "영업손실 2년(2025 −120억, 2024 −80억, 연결)"
    w.on_snapshot(replace(snapshot(), fin_fail={"000000": why}))
    row = w.table.codes.index("000000")
    item = w.table.item(row, 5)
    assert "재무✕" in item.text() and why in item.toolTip()
    card = w.cards.cards["T1"]
    assert "재무✕" in card.body.text() and why in card.toolTip()     # 대장(000000)이 재무 탈락
    other = w.table.codes.index("000002")
    assert "재무✕" not in w.table.item(other, 5).text()
    w.close()


def test_material_badges_panel_feed_and_mute(app, tmp_path):
    from dataclasses import replace

    from goldkey.db.store import StockRow, Store
    from goldkey.logic.material import MaterialMark
    from goldkey.ui.main_window import MainWindow
    cfg = Config(kiwoom=KiwoomConfig(), db_path=tmp_path / "m.db")
    today = datetime.now(KST).date().strftime("%Y%m%d")
    with Store(tmp_path / "m.db") as st:
        st.upsert_stocks([StockRow("000000", "종목0", "KOSPI", "0", "common")])
        st.add_disclosures([{"rcept_no": today + "800001", "corp_code": "1", "code": "000000", "corp_name": "종목0",
                             "corp_cls": "Y", "report_nm": "단일판매ㆍ공급계약체결", "rcept_dt": datetime.now(KST).date().isoformat(),
                             "flr_nm": "", "rm": "유", "category": "good", "rule": "공급계약 체결",
                             "first_seen_at": datetime.now(KST).isoformat(timespec="seconds"), "seen_src": "live"}])
        st.save_alert(today + "800001", "000000", kind="good", important=True, reasons=["visible"],
                      comment="계약 60.8억", notified=True, muted=False)
    w = MainWindow(cfg, ui_state_path=tmp_path / "ui.json", start_worker=False)
    snap = replace(snapshot(), materials={"000000": MaterialMark(True, False, ("단일판매ㆍ공급계약체결",)),
                                          "000001": MaterialMark(False, True, ("감자결정",))},
                   disc_status="공시 09:30", news_status="뉴스: 키 없음", material_ver=1)
    w.on_snapshot(snap)
    assert "재료" in w.table.item(0, 5).text() and "공급계약" in w.table.item(0, 5).toolTip()
    assert "악재" in w.table.item(1, 5).text()
    assert "공시 09:30" in w.status.text() and "뉴스: 키 없음" in w.status.text()
    text = w.news.toPlainText()
    assert "단일판매ㆍ공급계약체결" in text and "계약 60.8억" in text
    w.side.setCurrentWidget(w.feed)
    assert w.feed.table.rowCount() == 1 and w.feed.table.item(0, 5).text() == "주도센터"
    w.feed.cat.setCurrentIndex(2)                                    # 악재
    assert w.feed.table.rowCount() == 0
    w.feed.cat.setCurrentIndex(0)
    w.feed.chk_important.setChecked(True)
    assert w.feed.table.rowCount() == 1
    before = w.chk_sound.isChecked()
    w.mute_key.activated.emit()
    assert w.chk_sound.isChecked() is not before
    w.close()


def test_overnight_summary_alert_opens_feed_filtered(app, tmp_path, monkeypatch):
    from datetime import timedelta

    from goldkey import platform_utils
    from goldkey.db.store import StockRow, Store
    from goldkey.ui.main_window import MainWindow
    monkeypatch.setattr(platform_utils, "notify", lambda *a, **k: None)
    played = []
    monkeypatch.setattr(platform_utils, "play_named", lambda mac, win: played.append(mac))
    cfg = Config(kiwoom=KiwoomConfig(), db_path=tmp_path / "m.db")
    now = datetime.now(KST)
    yesterday_eve = (now - timedelta(days=1)).replace(hour=20, minute=35, second=0, microsecond=0)
    with Store(tmp_path / "m.db") as st:
        st.upsert_stocks([StockRow("000000", "종목0", "KOSPI", "0", "common")])
        rows = []
        for no, at, src in (("N1", yesterday_eve, "night"), ("T1", now, "live")):
            rows.append({"rcept_no": no, "corp_code": "1", "code": "000000", "corp_name": "종목0", "corp_cls": "Y",
                         "report_nm": "감자결정", "rcept_dt": at.date().isoformat(), "flr_nm": "", "rm": "",
                         "category": "bad", "rule": "감자", "first_seen_at": at.isoformat(timespec="seconds"),
                         "seen_src": src})
        st.add_disclosures(rows)
        for no in ("N1", "T1"):
            st.save_alert(no, "000000", kind="bad", important=True, reasons=["visible"], comment="", notified=True,
                          muted=False)
    w = MainWindow(cfg, ui_state_path=tmp_path / "ui.json", start_worker=False)
    w.chk_sound.setChecked(True)
    w.on_snapshot(snapshot())
    w.on_alert("장 마감 뒤 중요 공시 1건", "종목0 감자결정", "disc_overnight_bad")
    assert w.side.currentWidget() is w.feed and played == ["Basso"]
    assert w.feed.chk_overnight.isChecked() and w.feed.chk_important.isChecked()
    shown = set(w.feed.rcept)
    if now.time() >= cfg.schedule.open:             # 장 시작 뒤면 오늘 공시는 '장 마감 뒤'가 아님
        assert shown == {"N1"}
    w.feed.chk_overnight.setChecked(False)
    assert {"N1", "T1"} <= set(w.feed.rcept)
    w.close()


def test_theme_wide_card_metrics_merged_and_full_member_table(app, tmp_path):
    from dataclasses import replace

    from goldkey.config import LeaderConfig
    from goldkey.logic.themes import build_board_wide
    from goldkey.ui.main_window import MainWindow
    lead = [Quote("000001", "대장", 10000, 15.0, 8 * 10**10)] + \
        [Quote(f"00000{i}", f"종목{i}", 10000, 7.0, 2 * 10**10) for i in range(2, 5)]
    out = [Quote("000005", "정지", 10000, -3.0, 10**10)]
    st = {q.code: ["T1", "T2"] for q in lead} | {"000005": ["T1"]}
    board = build_board_wide([lead[0]], {q.code: q for q in lead + out}, kinds={}, stock_themes=st,
                             theme_names={"T1": "자동차 전장화", "T2": "그린카"},
                             cfg=LeaderConfig(rule="theme_wide", lead_v_krw=0), halted={"000005"},
                             avg_value={q.code: 10**10 for q in lead})
    snap = replace(snapshot(), board=board, theme_rule="theme_wide", theme_src="db",
                   theme_src_day=date(2026, 12, 3), theme_names={"T1": "자동차 전장화", "T2": "그린카"})
    cfg = Config(kiwoom=KiwoomConfig(), db_path=tmp_path / "m.db")
    w = MainWindow(cfg, ui_state_path=tmp_path / "ui.json", start_worker=False)
    w.on_snapshot(snap)
    card = w.cards.cards["T1"]
    body = card.body.text()
    assert "4종목" in body and "평소 3.5배" in body and "R +" in body and "상승 100%" in body and "+5%↑ 4" in body
    assert "같이 움직인 테마: 그린카" in body and "주도 기준" in card.toolTip()
    assert w.table.rowCount() == 5 and w.table.item(4, 0).text() == "-"            # 상위 30 밖은 순위 '-'
    assert "거래정지" in w.table.item(4, 5).text()
    assert "테마 지표는 12/3 일봉" in w.guide.text()
    w.close()
