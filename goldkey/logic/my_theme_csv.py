"""내 테마 사전 CSV 가져오기·내보내기(순수 함수, 입출력은 부르는 쪽).

형식: 종목코드,테마,동작,메모 (첫 줄 머리글은 있어도 없어도 됨)
- 동작: 넣기/빼기 또는 assign/exclude. 비우면 넣기.
- 종목코드 대신 종목명을 써도 된다. 이름이 정확히 같은 보통주가 하나일 때만 받는다.
- 인코딩: UTF-8(엑셀 BOM 포함)을 먼저, 안 되면 CP949.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

ACTIONS = {"넣기": "assign", "assign": "assign", "": "assign", "빼기": "exclude", "exclude": "exclude"}
ACTION_KO = {"assign": "넣기", "exclude": "빼기"}
HEADER = ["종목코드", "테마", "동작", "메모"]


@dataclass(frozen=True)
class Row:
    line: int
    code: str
    theme_name: str
    action: str     # assign / exclude
    memo: str


@dataclass(frozen=True)
class RowError:
    line: int
    reason: str
    skip: bool = False      # 오류가 아니라 건너뜀(예: 분류 필요 CSV에서 테마 칸을 아직 안 채운 줄)


@dataclass(frozen=True)
class Preview:
    add: list[Row]        # 새 규칙
    update: list[Row]     # 같은 규칙이 있음(메모만 바뀜 또는 그대로)
    errors: list[RowError]
    skipped: list[RowError] = field(default_factory=list)   # 테마 칸이 빈 줄(건너뜀)


def decode(raw: bytes) -> str:
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp949")


def parse(text: str, stocks: Mapping[str, tuple[str, str]]) -> tuple[list[Row], list[RowError]]:
    """stocks: 종목코드 → (종목명, kind). 결과는 (좋은 줄, 잘못된 줄)."""
    by_name: dict[str, list[str]] = {}
    for code, (name, kind) in stocks.items():
        if kind == "common":
            by_name.setdefault(name, []).append(code)
    rows: list[Row] = []
    errors: list[RowError] = []
    seen: set[tuple[str, str, str]] = set()
    for i, rec in enumerate(csv.reader(io.StringIO(text)), start=1):
        cells = [c.strip() for c in rec] + ["", "", "", ""]
        if not any(cells):
            continue
        who, theme, act, memo = cells[:4]
        if i == 1 and who in ("종목코드", "종목", "code") and theme in ("테마", "theme", "theme_name"):
            continue
        if not who:
            errors.append(RowError(i, "종목코드(또는 종목명)가 비어 있음"))
            continue
        if not theme:
            errors.append(RowError(i, "테마 칸이 비어 있어 건너뜀", skip=True))
            continue
        action = ACTIONS.get(act.lower())
        if action is None:
            errors.append(RowError(i, f"동작 '{act}'을(를) 모름(넣기/빼기)"))
            continue
        code = who.zfill(6) if who.isdigit() else who
        if code not in stocks:
            cands = by_name.get(who, [])
            if len(cands) == 1:
                code = cands[0]
            elif len(cands) > 1:
                errors.append(RowError(i, f"이름 '{who}'인 보통주가 {len(cands)}개: 종목코드로 적어 주세요"))
                continue
            else:
                errors.append(RowError(i, f"'{who}'은(는) 종목 목록에 없음"))
                continue
        key = (code, theme, action)
        if key in seen:
            errors.append(RowError(i, "앞 줄과 같은 규칙(중복)"))
            continue
        seen.add(key)
        rows.append(Row(i, code, theme, action, memo))
    return rows, errors


def preview(rows: list[Row], errors: list[RowError], existing: Iterable[Mapping], *, replace: bool) -> Preview:
    have = set() if replace else {(e["code"], e["theme_name"], e["action"]) for e in existing}
    add = [r for r in rows if (r.code, r.theme_name, r.action) not in have]
    upd = [r for r in rows if (r.code, r.theme_name, r.action) in have]
    return Preview(add, upd, [e for e in errors if not e.skip], [e for e in errors if e.skip])


def export(existing: Iterable[Mapping]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(HEADER)
    for e in existing:
        w.writerow([e["code"], e["theme_name"], ACTION_KO[e["action"]], e.get("memo") or ""])
    return buf.getvalue()


def export_unclassified(rows: Iterable[Mapping]) -> str:
    """분류 필요 종목을 가져오기 형식으로(테마 칸은 비움, 메모에 참고 정보)."""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(HEADER)
    for r in rows:
        chg = r.get("max_chg")
        memo = " · ".join(x for x in (r.get("name") or "", f"최고 {r.get('best_rank')}위",
                                      f"최고 {chg:+.2f}%" if chg is not None else "", r.get("hint") or "") if x)
        w.writerow([r["code"], "", "넣기", memo])
    return buf.getvalue()
