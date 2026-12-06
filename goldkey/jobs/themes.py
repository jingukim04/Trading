"""키움 테마 캐시: ka90001(전체 테마) → ka90002(테마별 구성종목) → themes·theme_members.

CLAUDE.md: 테마 구성종목은 장 전에 한 번 받아 캐시하고 장중에는 다시 부르지 않는다.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

from goldkey.config import Config
from goldkey.db.store import Store
from goldkey.kiwoom import KiwoomClient, KiwoomError
from goldkey.kiwoom.rest import theme_groups, theme_members
from goldkey.logic.session import Session

log = logging.getLogger("goldkey.themes")

Progress = Callable[[int, int, str], None]


@dataclass
class ThemeRefreshResult:
    themes: int
    members: int
    failed: list[str]
    calls: int
    seconds: float


def needs_refresh(store: Store, session: Session, today: date) -> bool:
    """캐시가 없으면 받는다. 오늘 것이 아니면 장중(실시간 시간)이 아닐 때만 받는다."""
    updated = store.themes_updated()
    if updated is None:
        return True
    return updated < today and not session.live


async def refresh_themes(client: KiwoomClient, store: Store, cfg: Config, *, today: date,
                         progress: Progress | None = None) -> ThemeRefreshResult:
    started, calls0 = time.monotonic(), client.request_count
    groups = await theme_groups(client, query_type="0", days=1, sort="3")
    members: dict[str, list[tuple[str, str]]] = {}
    failed: list[str] = []
    for i, g in enumerate(groups, start=1):
        try:
            detail = await theme_members(client, g.theme_cd)
            members[g.theme_cd] = [(m.code, m.name) for m in detail.members if m.code]
        except KiwoomError as exc:
            failed.append(g.theme_cd)
            log.warning("테마 %s %s 구성종목 실패: %s", g.theme_cd, g.name, exc)
        if progress:
            progress(i, len(groups), g.name)
    store.replace_themes([(g.theme_cd, g.name, g.stock_count) for g in groups], members, today)
    return ThemeRefreshResult(len(groups), sum(len(v) for v in members.values()), failed,
                              client.request_count - calls0, time.monotonic() - started)


def print_progress(i: int, n: int, name: str) -> None:
    if i == n or i % 25 == 0:
        print(f"[{i}/{n}] {name}", flush=True)
