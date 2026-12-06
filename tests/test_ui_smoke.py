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
    assert w.news.text() == "뉴스·공시: 5단계 후 표시"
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
