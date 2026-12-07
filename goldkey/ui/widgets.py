"""화면 공통: 숫자 형식, 색, 창 상태 저장(data/ui_state.json)."""

from __future__ import annotations

import base64
import json
import logging
from pathlib import Path

log = logging.getLogger("goldkey.ui")

UP = "#d32f2f"      # 상승(빨강, 국내 관례)
DOWN = "#1565c0"    # 하락(파랑)
FLAT = "#555555"
LEAD = "#c62828"
MUTED = "#888888"
# 다크 모드(팔레트 Base가 어두움)에서는 회색·파랑이 배경에 묻혀 밝은 색을 쓴다(2026-12-07)
DARK = {UP: "#ef5350", DOWN: "#64b5f6", FLAT: "#bdbdbd", MUTED: "#a0a0a0", LEAD: "#ef5350"}


def is_dark() -> bool:
    """지금 앱 팔레트의 Base(입력·카드 배경)가 어두우면 다크 모드."""
    try:
        from PySide6.QtGui import QPalette
        from PySide6.QtWidgets import QApplication
    except ImportError:      # 화면 없이(테스트·작업) 쓸 때
        return False
    app = QApplication.instance()
    if app is None:
        return False
    return app.palette().color(QPalette.ColorRole.Base).lightness() < 128


def themed(color: str) -> str:
    """밝은 모드 색 → 지금 팔레트에 맞는 색."""
    return DARK.get(color, color) if is_dark() else color


def up() -> str:
    return themed(UP)


def down() -> str:
    return themed(DOWN)


def flat() -> str:
    return themed(FLAT)


def muted() -> str:
    return themed(MUTED)


def lead() -> str:
    return themed(LEAD)


def color_for(rate: float | None) -> str:
    if rate is None or abs(rate) < 1e-9:
        return flat()
    return up() if rate > 0 else down()


def pct(rate: float | None) -> str:
    return "-" if rate is None else f"{rate:+.2f}%"


def won(v: int | None) -> str:
    return "-" if v is None else f"{v:,}"


def eok(v: int | None, *, signed: bool = False) -> str:
    """원 → '1.23조' / '3,400억'."""
    if v is None:
        return "-"
    sign = "+" if signed and v > 0 else ("-" if v < 0 else "")
    a = abs(v)
    if a >= 1_000_000_000_000:
        return f"{sign}{a / 1_000_000_000_000:,.2f}조"
    return f"{sign}{a / 100_000_000:,.0f}억"


class UiState:
    """창 크기·위치·토글을 data/ui_state.json에 기억한다(git 제외 폴더)."""

    def __init__(self, path: Path, defaults: dict) -> None:
        self.path = path
        self.data = dict(defaults)
        try:
            if path.exists():
                self.data.update(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            log.warning("ui_state.json을 읽지 못해 기본값을 씀")

    def get(self, key: str, default=None):
        return self.data.get(key, default)

    def set(self, key: str, value) -> None:
        self.data[key] = value

    def set_bytes(self, key: str, raw: bytes) -> None:
        self.data[key] = base64.b64encode(raw).decode()

    def get_bytes(self, key: str) -> bytes | None:
        v = self.data.get(key)
        return base64.b64decode(v) if v else None

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.data, ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError:
            log.warning("ui_state.json 저장 실패")
