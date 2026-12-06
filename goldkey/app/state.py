"""화면에 넘기는 스냅샷(바꿀 수 없는 값). 작업 스레드가 만들고 화면 스레드는 그리기만 한다."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime

from goldkey.logic.badges import Gap
from goldkey.logic.session import Session
from goldkey.logic.themes import Board


@dataclass(frozen=True)
class IndexView:
    code: str               # 001 / 101
    name: str               # 코스피 / 코스닥
    value: float | None
    change_rate: float | None


@dataclass(frozen=True)
class FlowView:
    market: str             # KOSPI / KOSDAQ
    foreign_krw: int | None
    inst_krw: int | None
    indiv_krw: int | None


@dataclass(frozen=True)
class Snapshot:
    board: Board
    session: Session
    indices: tuple[IndexView, ...] = ()
    flows: tuple[FlowView, ...] = ()
    kki: dict[str, date] = field(default_factory=dict)
    gaps: dict[str, Gap] = field(default_factory=dict)
    updated_at: datetime | None = None          # 마지막으로 값이 바뀐 시각(REST 또는 실시간)
    realtime: str = "off"                       # off / connecting / connected / reconnecting
    realtime_msg: str = ""
    theme_cache_dt: date | None = None
    notice: str = ""                            # 진행 상황·오류 안내
    theme_names: dict[str, str] = field(default_factory=dict)
    stock_themes: dict[str, list[str]] = field(default_factory=dict)
