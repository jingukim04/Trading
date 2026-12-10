"""화면에 넘기는 스냅샷(바꿀 수 없는 값). 작업 스레드가 만들고 화면 스레드는 그리기만 한다."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime

from goldkey.logic.badges import Gap
from goldkey.logic.material import MaterialMark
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
    fin_fail: dict[str, str] = field(default_factory=dict)   # 재무 탈락 종목 → 사유 한 줄(finance_screen 최근 판정)
    gaps: dict[str, Gap] = field(default_factory=dict)
    updated_at: datetime | None = None          # 마지막으로 값이 바뀐 시각(REST 또는 실시간)
    realtime: str = "off"                       # off / connecting / connected / reconnecting
    realtime_msg: str = ""
    theme_cache_dt: date | None = None
    notice: str = ""                            # 진행 상황·오류 안내
    theme_names: dict[str, str] = field(default_factory=dict)
    stock_themes: dict[str, list[str]] = field(default_factory=dict)
    kki_rule: str = "거래대금 1,000억 이상 +29% 이상"   # 끼 툴팁(config 값으로 만든다)
    data_src: str = "rank"                     # rank: 키움 순위(ka10032) / db: 마지막 거래일 일봉 DB
                                               # close: 장 마감 스냅샷(close_snapshots, 15:30 정규장 마지막 값)
    data_src_day: date | None = None           # db·close일 때 그 거래일
    close_src: str = ""                        # close일 때 live(실시간으로 받음) / minute(ka10080 15:30 봉)
    preopen: bool = False                      # 장 운영일 09:00 전(지수·순매수는 오늘 값이 아직 없음)
    market_day: date | None = None             # 장 전에 지수·순매수가 가리키는 거래일(장 마감 스냅샷에서). 없으면 None
    unclassified: tuple[dict, ...] = ()        # 그날 분류 필요 종목(classify_needed, 지금도 내 테마가 없는 것)
    my_themes: tuple[str, ...] = ()            # 내 테마 이름 목록(넣기 메뉴용)
    links: dict[str, tuple[str, str | None]] = field(default_factory=dict)   # 키움 테마명 → (link|hide, 내 테마)
    materials: dict[str, MaterialMark] = field(default_factory=dict)   # 재료 배지(호재·보류 / 악재만)
    disc_status: str = ""                      # '공시 HH:MM' / '공시: 키 없음' 등
    news_status: str = ""                      # '뉴스 HH:MM · 오늘 N회' / '뉴스: 키 없음'
    material_ver: int = 0                      # 공시·뉴스 DB가 바뀌면 +1(패널·피드 다시 읽기)
    theme_rule: str = "top30"                  # 주도 판정 규칙(config leader.rule)
    theme_src: str = ""                        # theme_wide 테마 구성 시세: live(ka10095·실시간) / close(15:30 저장) / db(일봉)
    theme_src_day: date | None = None          # theme_src가 db·close일 때 그 거래일
