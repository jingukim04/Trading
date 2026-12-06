"""키움 테마 연결표 CSV(키움 테마 → 내 테마 / 숨김). 순수 함수.

형식: 키움테마,내테마,동작,메모 (머리글은 있어도 없어도 됨)
- 동작: 연결/숨김 또는 link/hide. 비우면 연결(이때 내테마가 비면 오류).
- 키움테마는 테마 캐시에 있는 이름이어야 한다.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from goldkey.logic.my_theme_csv import RowError

ACTIONS = {"연결": "link", "link": "link", "": "link", "숨김": "hide", "hide": "hide"}
ACTION_KO = {"link": "연결", "hide": "숨김"}
HEADER = ["키움테마", "내테마", "동작", "메모"]


@dataclass(frozen=True)
class LinkRow:
    line: int
    kiwoom_name: str
    action: str           # link / hide
    my_theme: str | None
    memo: str


def parse(text: str, kiwoom_names: Iterable[str]) -> tuple[list[LinkRow], list[RowError]]:
    known = set(kiwoom_names)
    rows: list[LinkRow] = []
    errors: list[RowError] = []
    seen: set[str] = set()
    for i, rec in enumerate(csv.reader(io.StringIO(text)), start=1):
        cells = [c.strip() for c in rec] + ["", "", "", ""]
        if not any(cells):
            continue
        kname, mine, act, memo = cells[:4]
        if i == 1 and kname in ("키움테마", "kiwoom_name") and mine in ("내테마", "my_theme"):
            continue
        action = ACTIONS.get(act.lower())
        if not kname:
            errors.append(RowError(i, "키움테마가 비어 있음"))
        elif kname not in known:
            errors.append(RowError(i, f"키움 테마 '{kname}'이(가) 테마 캐시에 없음"))
        elif action is None:
            errors.append(RowError(i, f"동작 '{act}'을(를) 모름(연결/숨김)"))
        elif action == "link" and not mine:
            errors.append(RowError(i, "연결할 내테마가 비어 있음"))
        elif kname in seen:
            errors.append(RowError(i, "앞 줄과 같은 키움 테마(중복)"))
        else:
            seen.add(kname)
            rows.append(LinkRow(i, kname, action, mine if action == "link" else None, memo))
    return rows, errors


def export(rows: Iterable[Mapping]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(HEADER)
    for r in rows:
        w.writerow([r["kiwoom_name"], r.get("my_theme") or "", ACTION_KO[r["action"]], r.get("memo") or ""])
    return buf.getvalue()
