"""SQLite 저장소(data/market.db). 연결, 스키마 생성, 테이블별 저장·조회."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from goldkey.clock import KST
from goldkey.logic.bars import Bar
from goldkey.logic.regular_close import AFTERMARKET_START, FixedBar, initial_src
from goldkey.logic.highs import BreakEvent, LadderStep, RecentBreak
from goldkey.logic.finance import AuditOpinion, FinReport

SCHEMA_PATH = Path(__file__).with_name("schema.sql")

# 이미 만들어진 DB에 나중에 추가된 컬럼(CREATE TABLE IF NOT EXISTS는 컬럼을 더하지 않음)
ADDED_COLUMNS: dict[str, list[tuple[str, str]]] = {
    "stocks": [("active", "INTEGER NOT NULL DEFAULT 1")],   # 마지막 ka10099 목록에 있으면 1(없어지면 0, 상장폐지 등)
    "daily_bars": [("close_ext", "INTEGER"), ("close_src", "TEXT")],
    "chart_stats": [
        ("hist_days", "INTEGER"), ("brk_dt", "TEXT"), ("brk_close", "INTEGER"), ("brk_peak", "INTEGER"),
        ("brk_peak_dt", "TEXT"), ("brk_hold_price", "REAL"), ("brk_n_years", "INTEGER"),
        ("brk_is_ath", "INTEGER"), ("brk_last_dt", "TEXT"), ("brk_count", "INTEGER"),
    ],
}


def now_iso() -> str:
    return datetime.now(KST).isoformat(timespec="seconds")


def _d(s: str | None) -> date | None:
    return date.fromisoformat(s) if s else None


@dataclass(frozen=True)
class StockRow:
    code: str
    name: str
    market: str
    market_code: str
    kind: str
    listed_dt: date | None = None
    list_count: int | None = None
    state: str = ""
    audit_info: str = ""
    order_warning: str = ""
    up_name: str = ""
    company_class: str = ""
    is_managed: bool = False


@dataclass(frozen=True)
class ChartStats:
    code: str
    calc_dt: date
    prev_close: int | None
    m2: int | None
    m2_dt: date | None
    m2_days: int | None
    near_price: float | None
    ath: int | None
    ath_dt: date | None
    gc_sum_short: int | None
    gc_sum_long: int | None
    gc_price: float | None
    gc_prev_below: bool | None
    gc_recent_dt: date | None
    vol_avg20: float | None
    hist_days: int | None = None
    brk_dt: date | None = None
    brk_close: int | None = None
    brk_peak: int | None = None
    brk_peak_dt: date | None = None
    brk_hold_price: float | None = None
    brk_n_years: int | None = None
    brk_is_ath: bool | None = None
    brk_last_dt: date | None = None
    brk_count: int | None = None
    kki: bool | None = None
    kki_dt: date | None = None

    def recent_break(self) -> RecentBreak | None:
        """저장된 값으로 highs.RecentBreak를 다시 만든다(장중 판정용). 돌파가 없으면 None."""
        if self.brk_dt is None or self.brk_peak is None:
            return None
        first = BreakEvent(self.brk_dt, self.brk_close or 0, self.brk_peak, self.brk_peak_dt or self.brk_dt,
                           None if self.brk_is_ath else self.brk_n_years, bool(self.brk_is_ath))
        return RecentBreak(first=first, last_dt=self.brk_last_dt or self.brk_dt, count=self.brk_count or 1,
                           best_n_years=self.brk_n_years, best_is_ath=bool(self.brk_is_ath))


class Store:
    def __init__(self, path: Path | str, *, aftermarket_start: date = AFTERMARKET_START) -> None:
        self.path = Path(path)
        self.aftermarket_start = aftermarket_start
        if str(path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path))
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        if str(path) != ":memory:":
            self.conn.execute("PRAGMA journal_mode = WAL")
            self.conn.execute("PRAGMA synchronous = NORMAL")
        self.init_schema()

    @classmethod
    def open(cls, cfg) -> "Store":
        """config의 DB 경로·애프터마켓 시작일로 연다."""
        return cls(cfg.db_path, aftermarket_start=cfg.backfill.aftermarket_start)

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def init_schema(self) -> None:
        self.conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        added: set[tuple[str, str]] = set()
        for table, cols in ADDED_COLUMNS.items():
            have = {r["name"] for r in self.conn.execute(f"PRAGMA table_info({table})")}
            for name, typ in cols:
                if name not in have:
                    self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {typ}")
                    added.add((table, name))
        if ("daily_bars", "close_ext") in added:
            self.fill_close_meta()
        self.conn.commit()

    def fill_close_meta(self) -> int:
        """close_ext가 빈 일봉을 채운다: close_ext = close, close_src = 9/14 전 regular / 그 뒤 ext.
        (열을 처음 추가할 때 한 번. 다시 불러도 빈 줄만 채우므로 결과가 같다.)"""
        cur = self.conn.execute(
            "UPDATE daily_bars SET close_ext = close, close_src = CASE WHEN dt < ? THEN 'regular' ELSE 'ext' END "
            "WHERE close_ext IS NULL", (self.aftermarket_start.isoformat(),))
        return cur.rowcount

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self.conn:
            yield self.conn

    # ------------------------------------------------------------ stocks
    def upsert_stocks(self, rows: Iterable[StockRow]) -> int:
        ts = now_iso()
        data = [(r.code, r.name, r.market, r.market_code, r.kind,
                 r.listed_dt.isoformat() if r.listed_dt else None, r.list_count, r.state, r.audit_info,
                 r.order_warning, r.up_name, r.company_class, int(r.is_managed), ts) for r in rows]
        with self.conn:
            self.conn.executemany(
                """INSERT INTO stocks (code, name, market, market_code, kind, listed_dt, list_count, state,
                       audit_info, order_warning, up_name, company_class, is_managed, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(code) DO UPDATE SET
                       name=excluded.name, market=excluded.market, market_code=excluded.market_code,
                       kind=excluded.kind, listed_dt=excluded.listed_dt, list_count=excluded.list_count,
                       state=excluded.state, audit_info=excluded.audit_info, order_warning=excluded.order_warning,
                       up_name=excluded.up_name, company_class=excluded.company_class,
                       is_managed=excluded.is_managed, updated_at=excluded.updated_at, active=1""",
                data,
            )
        return len(data)

    def deactivate_missing(self, present: Iterable[str]) -> list[str]:
        """마지막 목록(present)에 없는 활성 종목을 active=0으로. 바뀐 종목코드를 돌려준다."""
        keep = set(present)
        gone = [r["code"] for r in self.conn.execute("SELECT code FROM stocks WHERE active = 1")
                if r["code"] not in keep]
        with self.conn:
            self.conn.executemany("UPDATE stocks SET active = 0 WHERE code = ?", [(c,) for c in gone])
        return gone

    def stock_codes(self) -> set[str]:
        return {r["code"] for r in self.conn.execute("SELECT code FROM stocks")}

    def stock(self, code: str) -> StockRow | None:
        r = self.conn.execute("SELECT * FROM stocks WHERE code = ?", (code,)).fetchone()
        return None if r is None else self._stock_row(r)

    def universe(self) -> list[StockRow]:
        """3박자·주도센터 대상: 코스피·코스닥 보통주(ETF·ETN·스팩·우선주·리츠 등 제외)."""
        rows = self.conn.execute(
            "SELECT * FROM stocks WHERE kind = 'common' AND market IN ('KOSPI', 'KOSDAQ') AND active = 1 ORDER BY code"
        ).fetchall()
        return [self._stock_row(r) for r in rows]

    def kind_counts(self) -> dict[tuple[str, str], int]:
        rows = self.conn.execute("SELECT market, kind, COUNT(*) n FROM stocks GROUP BY market, kind").fetchall()
        return {(r["market"], r["kind"]): r["n"] for r in rows}

    @staticmethod
    def _stock_row(r: sqlite3.Row) -> StockRow:
        return StockRow(code=r["code"], name=r["name"], market=r["market"], market_code=r["market_code"],
                        kind=r["kind"], listed_dt=_d(r["listed_dt"]), list_count=r["list_count"],
                        state=r["state"] or "", audit_info=r["audit_info"] or "",
                        order_warning=r["order_warning"] or "", up_name=r["up_name"] or "",
                        company_class=r["company_class"] or "", is_managed=bool(r["is_managed"]))

    # ------------------------------------------------------------ 봉
    @staticmethod
    def _bar_tuple(code: str, b: Bar) -> tuple:
        return (code, b.date.isoformat(), b.open, b.high, b.low, b.close, b.volume, b.value_krw)

    def _daily_tuple(self, code: str, b: Bar | FixedBar) -> tuple:
        if isinstance(b, FixedBar):
            bar, ext, src = b.bar, b.close_ext, b.close_src
        else:
            bar, ext, src = b, b.close, initial_src(b.date, self.aftermarket_start)
        return self._bar_tuple(code, bar) + (ext, src)

    _DAILY_INSERT = ("INSERT INTO daily_bars (code, dt, open, high, low, close, volume, value_krw, close_ext, close_src) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)")

    def replace_daily(self, code: str, bars: Iterable[Bar | FixedBar], conn: sqlite3.Connection | None = None) -> int:
        """한 종목 일봉을 통째로 바꾼다(수정주가가 바뀌면 과거 값도 달라지므로).
        Bar로 주면 close_ext = close, close_src는 날짜로(9/14 전 regular, 뒤 ext)."""
        data = [self._daily_tuple(code, b) for b in bars]
        c = conn or self.conn
        c.execute("DELETE FROM daily_bars WHERE code = ?", (code,))
        c.executemany(self._DAILY_INSERT, data)
        return len(data)

    def insert_new_daily(self, code: str, bars: Iterable[Bar | FixedBar], conn: sqlite3.Connection | None = None) -> int:
        """DB에 없는 날짜만 넣는다(옛 봉은 그대로)."""
        c = conn or self.conn
        before = c.total_changes
        c.executemany(self._DAILY_INSERT.replace("INSERT", "INSERT OR IGNORE", 1),
                      [self._daily_tuple(code, b) for b in bars])
        return c.total_changes - before

    def daily_close_meta(self, code: str) -> dict[date, tuple[int | None, int | None, str | None, int | None, int | None]]:
        """날짜 → (close, close_ext, close_src, low, high)."""
        return {date.fromisoformat(r["dt"]): (r["close"], r["close_ext"], r["close_src"], r["low"], r["high"])
                for r in self.conn.execute("SELECT dt, close, close_ext, close_src, low, high FROM daily_bars "
                                           "WHERE code = ?", (code,))}

    def set_daily_close(self, code: str, d: date, close: int, src: str,
                        conn: sqlite3.Connection | None = None) -> None:
        """판정용 종가만 바꾼다(close_ext는 그대로)."""
        (conn or self.conn).execute("UPDATE daily_bars SET close = ?, close_src = ? WHERE code = ? AND dt = ?",
                                    (close, src, code, d.isoformat()))

    def replace_monthly(self, code: str, bars: Iterable[Bar], conn: sqlite3.Connection | None = None) -> int:
        data = [self._bar_tuple(code, b) for b in bars]
        c = conn or self.conn
        c.execute("DELETE FROM monthly_bars WHERE code = ?", (code,))
        c.executemany("INSERT INTO monthly_bars (code, dt, open, high, low, close, volume, value_krw) "
                      "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", data)
        return len(data)

    def daily(self, code: str, *, until: date | None = None, limit: int | None = None) -> list[Bar]:
        """일봉 오름차순. until을 주면 그날까지, limit을 주면 최근 limit개."""
        sql = "SELECT * FROM daily_bars WHERE code = ?"
        args: list = [code]
        if until is not None:
            sql += " AND dt <= ?"
            args.append(until.isoformat())
        sql += " ORDER BY dt DESC"
        if limit is not None:
            sql += " LIMIT ?"
            args.append(limit)
        rows = self.conn.execute(sql, args).fetchall()
        return [self._bar(r) for r in reversed(rows)]

    def monthly(self, code: str) -> list[Bar]:
        rows = self.conn.execute("SELECT * FROM monthly_bars WHERE code = ? ORDER BY dt", (code,)).fetchall()
        return [self._bar(r) for r in rows]

    @staticmethod
    def _bar(r: sqlite3.Row) -> Bar:
        return Bar(date=date.fromisoformat(r["dt"]), open=r["open"], high=r["high"], low=r["low"],
                   close=r["close"], volume=r["volume"], value_krw=r["value_krw"])

    # ------------------------------------------------------------ 고가 계단·지표
    def replace_ladder(self, code: str, steps: Iterable[LadderStep], conn: sqlite3.Connection | None = None) -> None:
        c = conn or self.conn
        c.execute("DELETE FROM high_ladder WHERE code = ?", (code,))
        c.executemany("INSERT INTO high_ladder (code, level_price, last_dt, source) VALUES (?, ?, ?, ?)",
                      [(code, s.level, s.last_dt.isoformat(), s.source) for s in steps])

    def ladder(self, code: str) -> list[LadderStep]:
        """최근 → 과거 순서(값이 커지는 순서)."""
        rows = self.conn.execute("SELECT * FROM high_ladder WHERE code = ? ORDER BY level_price",
                                 (code,)).fetchall()
        return [LadderStep(level=r["level_price"], last_dt=date.fromisoformat(r["last_dt"]), source=r["source"])
                for r in rows]

    def save_chart_stats(self, s: ChartStats, conn: sqlite3.Connection | None = None) -> None:
        def iso(d: date | None) -> str | None:
            return d.isoformat() if d else None

        c = conn or self.conn
        c.execute(
            """INSERT OR REPLACE INTO chart_stats (code, calc_dt, prev_close, m2, m2_dt, m2_days, near_price,
                   ath, ath_dt, gc_sum_short, gc_sum_long, gc_price, gc_prev_below, gc_recent_dt, vol_avg20,
                   hist_days, brk_dt, brk_close, brk_peak, brk_peak_dt, brk_hold_price, brk_n_years, brk_is_ath,
                   brk_last_dt, brk_count, kki, kki_dt, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (s.code, s.calc_dt.isoformat(), s.prev_close, s.m2, iso(s.m2_dt), s.m2_days, s.near_price,
             s.ath, iso(s.ath_dt), s.gc_sum_short, s.gc_sum_long, s.gc_price,
             None if s.gc_prev_below is None else int(s.gc_prev_below), iso(s.gc_recent_dt), s.vol_avg20,
             s.hist_days, iso(s.brk_dt), s.brk_close, s.brk_peak, iso(s.brk_peak_dt), s.brk_hold_price,
             s.brk_n_years, None if s.brk_is_ath is None else int(s.brk_is_ath), iso(s.brk_last_dt),
             s.brk_count, None if s.kki is None else int(s.kki), iso(s.kki_dt), now_iso()),
        )

    def chart_stats(self, code: str) -> ChartStats | None:
        r = self.conn.execute("SELECT * FROM chart_stats WHERE code = ?", (code,)).fetchone()
        if r is None:
            return None
        return ChartStats(code=r["code"], calc_dt=date.fromisoformat(r["calc_dt"]), prev_close=r["prev_close"],
                          m2=r["m2"], m2_dt=_d(r["m2_dt"]), m2_days=r["m2_days"], near_price=r["near_price"],
                          ath=r["ath"], ath_dt=_d(r["ath_dt"]), gc_sum_short=r["gc_sum_short"],
                          gc_sum_long=r["gc_sum_long"], gc_price=r["gc_price"],
                          gc_prev_below=None if r["gc_prev_below"] is None else bool(r["gc_prev_below"]),
                          gc_recent_dt=_d(r["gc_recent_dt"]), vol_avg20=r["vol_avg20"],
                          hist_days=r["hist_days"], brk_dt=_d(r["brk_dt"]), brk_close=r["brk_close"],
                          brk_peak=r["brk_peak"], brk_peak_dt=_d(r["brk_peak_dt"]),
                          brk_hold_price=r["brk_hold_price"], brk_n_years=r["brk_n_years"],
                          brk_is_ath=None if r["brk_is_ath"] is None else bool(r["brk_is_ath"]),
                          brk_last_dt=_d(r["brk_last_dt"]), brk_count=r["brk_count"],
                          kki=None if r["kki"] is None else bool(r["kki"]), kki_dt=_d(r["kki_dt"]))

    # ------------------------------------------------------------ 테마 캐시
    def replace_themes(self, themes: list[tuple[str, str, int | None]],
                       members: dict[str, list[tuple[str, str]]], updated: date) -> None:
        """themes: (theme_cd, 이름, 종목 수). members: theme_cd → [(code, name)]. 한 트랜잭션으로 통째로 바꾼다."""
        d = updated.isoformat()
        with self.transaction() as c:
            c.execute("DELETE FROM theme_members")
            c.execute("DELETE FROM themes")
            c.executemany("INSERT INTO themes (theme_cd, name, stock_cnt, updated_dt) VALUES (?, ?, ?, ?)",
                          [(cd, nm, cnt, d) for cd, nm, cnt in themes])
            c.executemany("INSERT OR IGNORE INTO theme_members (theme_cd, code, name, updated_dt) VALUES (?, ?, ?, ?)",
                          [(cd, code, nm, d) for cd, rows in members.items() for code, nm in rows])

    def themes_updated(self) -> date | None:
        r = self.conn.execute("SELECT MIN(updated_dt) AS d, COUNT(*) AS n FROM themes").fetchone()
        return _d(r["d"]) if r["n"] else None

    def theme_names(self) -> dict[str, str]:
        return {r["theme_cd"]: r["name"] for r in self.conn.execute("SELECT theme_cd, name FROM themes")}

    def stock_themes(self) -> dict[str, list[str]]:
        """종목코드 → 키움 테마코드 목록."""
        out: dict[str, list[str]] = {}
        for r in self.conn.execute("SELECT code, theme_cd FROM theme_members ORDER BY code, theme_cd"):
            out.setdefault(r["code"], []).append(r["theme_cd"])
        return out

    # ------------------------------------------------------------ 내 테마 사전
    def add_my_theme(self, code: str, theme_name: str, action: str, memo: str = "") -> None:
        if action not in ("assign", "exclude"):
            raise ValueError("action은 assign 또는 exclude")
        with self.transaction() as c:
            c.execute("""INSERT INTO my_theme_dict (code, theme_name, action, memo, updated_at) VALUES (?, ?, ?, ?, ?)
                         ON CONFLICT(code, theme_name, action) DO UPDATE SET memo = excluded.memo,
                         updated_at = excluded.updated_at""", (code, theme_name.strip(), action, memo, now_iso()))

    def import_my_themes(self, rows: list[tuple[str, str, str, str]], *, replace: bool = False) -> None:
        """(code, theme_name, action, memo) 여러 줄을 한 번에. replace면 기존 사전을 지우고 넣는다."""
        with self.transaction() as c:
            if replace:
                c.execute("DELETE FROM my_theme_dict")
            c.executemany("""INSERT INTO my_theme_dict (code, theme_name, action, memo, updated_at) VALUES (?, ?, ?, ?, ?)
                             ON CONFLICT(code, theme_name, action) DO UPDATE SET memo = excluded.memo,
                             updated_at = excluded.updated_at""",
                          [(cd, nm.strip(), act, memo, now_iso()) for cd, nm, act, memo in rows])

    def stock_names_kinds(self) -> dict[str, tuple[str, str]]:
        return {r["code"]: (r["name"], r["kind"]) for r in self.conn.execute("SELECT code, name, kind FROM stocks")}

    # ------------------------------------------------------------ 키움 테마 연결표
    def set_theme_link(self, kiwoom_name: str, action: str, my_theme: str | None = None, memo: str = "") -> None:
        if action not in ("link", "hide"):
            raise ValueError("action은 link 또는 hide")
        if action == "link" and not (my_theme or "").strip():
            raise ValueError("연결할 내 테마가 비어 있음")
        with self.transaction() as c:
            c.execute("INSERT INTO theme_links (kiwoom_name, action, my_theme, memo, updated_at) VALUES (?, ?, ?, ?, ?) "
                      "ON CONFLICT(kiwoom_name) DO UPDATE SET action = excluded.action, my_theme = excluded.my_theme, "
                      "memo = excluded.memo, updated_at = excluded.updated_at",
                      (kiwoom_name.strip(), action, (my_theme or "").strip() or None, memo, now_iso()))

    def delete_theme_link(self, kiwoom_name: str) -> None:
        with self.transaction() as c:
            c.execute("DELETE FROM theme_links WHERE kiwoom_name = ?", (kiwoom_name,))

    def theme_links(self) -> dict[str, tuple[str, str | None]]:
        """키움 테마명 → (link|hide, 내 테마)."""
        return {r["kiwoom_name"]: (r["action"], r["my_theme"])
                for r in self.conn.execute("SELECT kiwoom_name, action, my_theme FROM theme_links")}

    def theme_link_rows(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            "SELECT kiwoom_name, action, my_theme, memo, updated_at FROM theme_links ORDER BY kiwoom_name")]

    def import_theme_links(self, rows: list[tuple[str, str, str | None, str]], *, replace: bool = False) -> None:
        with self.transaction() as c:
            if replace:
                c.execute("DELETE FROM theme_links")
            c.executemany("INSERT INTO theme_links (kiwoom_name, action, my_theme, memo, updated_at) "
                          "VALUES (?, ?, ?, ?, ?) ON CONFLICT(kiwoom_name) DO UPDATE SET action = excluded.action, "
                          "my_theme = excluded.my_theme, memo = excluded.memo, updated_at = excluded.updated_at",
                          [(k, a, m, memo, now_iso()) for k, a, m, memo in rows])

    def theme_name_counts(self) -> list[tuple[str, int]]:
        return [(r["name"], r["n"]) for r in self.conn.execute(
            "SELECT t.name, COUNT(m.code) AS n FROM themes t LEFT JOIN theme_members m USING (theme_cd) "
            "GROUP BY t.theme_cd ORDER BY t.name")]

    # ------------------------------------------------------------ 분류 필요
    def add_classify_needed(self, dt: date, rows: list[tuple[str, str, int, float | None, int | None, str]]) -> None:
        """(code, name, rank, chg, value_krw, hint). 같은 날 같은 종목은 최고 순위·최고 등락률로 갱신."""
        with self.transaction() as c:
            c.executemany(
                "INSERT INTO classify_needed (dt, code, name, first_seen, best_rank, max_chg, value_krw, hint) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(dt, code) DO UPDATE SET "
                "best_rank = MIN(best_rank, excluded.best_rank), "
                "max_chg = MAX(COALESCE(max_chg, excluded.max_chg), COALESCE(excluded.max_chg, max_chg)), "
                "value_krw = MAX(COALESCE(value_krw, 0), COALESCE(excluded.value_krw, 0)), hint = excluded.hint",
                [(dt.isoformat(), code, name, now_iso(), rank, chg, val, hint) for code, name, rank, chg, val, hint in rows])

    def classify_needed(self, dt: date, *, exclude_classified: bool = True) -> list[dict]:
        """그날 쌓인 분류 필요 종목(순위순). exclude_classified면 이미 내 테마(assign)가 생긴 종목은 뺀다."""
        sql = "SELECT * FROM classify_needed WHERE dt = ?"
        if exclude_classified:
            sql += " AND code NOT IN (SELECT code FROM my_theme_dict WHERE action = 'assign')"
        return [dict(r) for r in self.conn.execute(sql + " ORDER BY best_rank, code", (dt.isoformat(),))]

    def delete_my_theme(self, row_id: int) -> None:
        with self.transaction() as c:
            c.execute("DELETE FROM my_theme_dict WHERE id = ?", (row_id,))

    def my_themes(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            "SELECT id, code, theme_name, action, memo, updated_at FROM my_theme_dict ORDER BY code, id")]

    def kki_map(self) -> dict[str, date]:
        """끼가 있는 종목 → 가장 최근 끼 날짜."""
        return {r["code"]: date.fromisoformat(r["kki_dt"]) for r in self.conn.execute(
            "SELECT code, kki_dt FROM chart_stats WHERE kki = 1 AND kki_dt IS NOT NULL")}

    def stock_sectors(self) -> dict[str, str]:
        """종목코드 → 업종명(stocks.up_name). 업종 카드용."""
        return {r["code"]: r["up_name"] for r in self.conn.execute(
            "SELECT code, up_name FROM stocks WHERE up_name IS NOT NULL AND up_name != ''")}

    def top_value_bars(self, day: date, n: int) -> tuple[date | None, list[dict]]:
        """day 또는 그 전 마지막 일봉 날짜의 보통주 거래대금 상위 n개(전일 종가 포함). 장 전 순위가 빈 값일 때 쓴다."""
        row = self.conn.execute("SELECT MAX(dt) FROM daily_bars WHERE dt <= ?", (day.isoformat(),)).fetchone()
        if not row or not row[0]:
            return None, []
        dt = row[0]
        rows = self.conn.execute(
            "SELECT d.code, s.name, d.open, d.close, d.value_krw, "
            "(SELECT p.close FROM daily_bars p WHERE p.code = d.code AND p.dt < d.dt ORDER BY p.dt DESC LIMIT 1) AS prev "
            "FROM daily_bars d JOIN stocks s USING (code) WHERE d.dt = ? AND s.kind = 'common' "
            "ORDER BY d.value_krw DESC LIMIT ?", (dt, n)).fetchall()
        return date.fromisoformat(dt), [dict(r) for r in rows]

    # ------------------------------------------------------------ 테마 전체 지표(6-2단계)
    def theme_codes(self) -> list[str]:
        """테마 구성 합집합: 키움 테마 구성 종목 + 내 테마(assign) 종목 중 보통주."""
        return [r[0] for r in self.conn.execute(
            "SELECT code FROM (SELECT code FROM theme_members UNION SELECT code FROM my_theme_dict WHERE action = 'assign') "
            "JOIN stocks USING (code) WHERE stocks.kind = 'common' ORDER BY code")]

    def halted_codes(self) -> set[str]:
        """종목 목록(ka10099) 상태에 '거래정지'가 있는 종목."""
        return {r[0] for r in self.conn.execute("SELECT code FROM stocks WHERE state LIKE '%거래정지%'")}

    def day_quotes(self, day: date, codes: Iterable[str]) -> tuple[date | None, list[dict]]:
        """day 또는 그 전 마지막 일봉 날짜의 codes 시세(정규장 종가 close, 전일 종가 prev, 거래대금, 이름)."""
        row = self.conn.execute("SELECT MAX(dt) FROM daily_bars WHERE dt <= ?", (day.isoformat(),)).fetchone()
        if not row or not row[0]:
            return None, []
        dt = row[0]
        out = []
        cs = list(codes)
        for i in range(0, len(cs), 500):
            part = cs[i:i + 500]
            out += [dict(r) for r in self.conn.execute(
                "SELECT d.code, s.name, d.open, d.close, d.value_krw, "
                "(SELECT p.close FROM daily_bars p WHERE p.code = d.code AND p.dt < d.dt ORDER BY p.dt DESC LIMIT 1) AS prev "
                f"FROM daily_bars d JOIN stocks s USING (code) WHERE d.dt = ? AND d.code IN ({','.join('?' * len(part))})",
                (dt, *part))]
        return date.fromisoformat(dt), out

    def value_avg(self, codes: Iterable[str], before: date, days: int = 20) -> dict[str, float]:
        """종목별 before 전 마지막 days거래일 평균 거래대금(원). 일봉이 없으면 빠진다."""
        out: dict[str, float] = {}
        cs = list(codes)
        for i in range(0, len(cs), 500):
            part = cs[i:i + 500]
            for r in self.conn.execute(
                    "SELECT code, AVG(value_krw) FROM (SELECT code, value_krw, ROW_NUMBER() OVER "
                    "(PARTITION BY code ORDER BY dt DESC) AS rn FROM daily_bars WHERE dt < ? "
                    f"AND code IN ({','.join('?' * len(part))})) WHERE rn <= ? AND value_krw IS NOT NULL GROUP BY code",
                    (before.isoformat(), *part, days)):
                if r[1]:
                    out[r[0]] = float(r[1])
        return out

    def drop_classify_seen_after(self, dt: date) -> int:
        """dt의 분류 필요 중 그다음 날 이후에 쌓인 줄(장 전 응답 등)을 지운다. 그날 장중·장 마감에 쌓인 줄은 둔다."""
        with self.transaction() as c:
            return c.execute("DELETE FROM classify_needed WHERE dt = ? AND substr(first_seen, 1, 10) > ?",
                             (dt.isoformat(), dt.isoformat())).rowcount

    # ------------------------------------------------------------ 장 마감 스냅샷
    def save_close_snapshot(self, dt: date, src: str, quotes: list[dict], indices: list[dict],
                            flows: list[dict]) -> None:
        """그날 15:30 정규장 마지막 값을 저장한다(같은 날 다시 저장하면 바꿈)."""
        with self.transaction() as c:
            c.execute("INSERT OR REPLACE INTO close_snapshots (dt, saved_at, src, quotes_json, indices_json, flows_json) "
                      "VALUES (?, ?, ?, ?, ?, ?)",
                      (dt.isoformat(), now_iso(), src, json.dumps(quotes, ensure_ascii=False),
                       json.dumps(indices, ensure_ascii=False), json.dumps(flows, ensure_ascii=False)))

    def close_snapshot(self, dt: date) -> dict | None:
        """{dt, saved_at, src, quotes, indices, flows} 또는 None."""
        r = self.conn.execute("SELECT * FROM close_snapshots WHERE dt = ?", (dt.isoformat(),)).fetchone()
        if r is None:
            return None
        return {"dt": date.fromisoformat(r["dt"]), "saved_at": r["saved_at"], "src": r["src"],
                "quotes": json.loads(r["quotes_json"]), "indices": json.loads(r["indices_json"]),
                "flows": json.loads(r["flows_json"])}

    _THEME_Q = ("code", "name", "price", "change_rate", "value_krw", "open", "base_price", "upper_limit")

    def save_close_theme_quotes(self, dt: date, rows: list[dict]) -> None:
        """그날 테마 구성 합집합의 15:30 정규장 마지막 값(같은 날 다시 저장하면 바꿈)."""
        with self.transaction() as c:
            c.execute("DELETE FROM close_theme_quotes WHERE dt = ?", (dt.isoformat(),))
            c.executemany(f"INSERT INTO close_theme_quotes (dt, {', '.join(self._THEME_Q)}) VALUES (?{', ?' * 8})",
                          [(dt.isoformat(), *(r.get(k) for k in self._THEME_Q)) for r in rows])

    def close_theme_quotes(self, dt: date) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            f"SELECT {', '.join(self._THEME_Q)} FROM close_theme_quotes WHERE dt = ?", (dt.isoformat(),))]

    def purge_empty_classify_needed(self) -> int:
        """장 전 빈 순위(값이 모두 0)로 잘못 쌓인 분류 필요 줄을 지운다."""
        with self.transaction() as c:
            return c.execute("DELETE FROM classify_needed WHERE COALESCE(value_krw, 0) = 0 "
                             "AND COALESCE(max_chg, 0) = 0").rowcount

    def stock_kinds(self) -> dict[str, str]:
        return {r["code"]: r["kind"] for r in self.conn.execute("SELECT code, kind FROM stocks")}

    # ------------------------------------------------------------ 백필 진행
    def backfill_done_codes(self) -> set[str]:
        rows = self.conn.execute("SELECT code FROM backfill_progress WHERE done_at IS NOT NULL").fetchall()
        return {r["code"] for r in rows}

    def mark_backfill_done(self, code: str, *, daily_rows: int, monthly_rows: int, first_daily: date | None,
                           first_monthly: date | None, conn: sqlite3.Connection | None = None) -> None:
        ts = now_iso()
        c = conn or self.conn
        c.execute(
            """INSERT INTO backfill_progress (code, daily_rows, monthly_rows, first_daily_dt, first_monthly_dt,
                   done_at, error, attempts, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, NULL, 1, ?)
               ON CONFLICT(code) DO UPDATE SET daily_rows=excluded.daily_rows,
                   monthly_rows=excluded.monthly_rows, first_daily_dt=excluded.first_daily_dt,
                   first_monthly_dt=excluded.first_monthly_dt, done_at=excluded.done_at, error=NULL,
                   attempts=backfill_progress.attempts + 1, updated_at=excluded.updated_at""",
            (code, daily_rows, monthly_rows, first_daily.isoformat() if first_daily else None,
             first_monthly.isoformat() if first_monthly else None, ts, ts),
        )

    def mark_backfill_error(self, code: str, error: str) -> None:
        ts = now_iso()
        with self.conn:
            self.conn.execute(
                """INSERT INTO backfill_progress (code, error, attempts, updated_at) VALUES (?, ?, 1, ?)
                   ON CONFLICT(code) DO UPDATE SET error=excluded.error,
                       attempts=backfill_progress.attempts + 1, updated_at=excluded.updated_at""",
                (code, error[:500], ts),
            )

    def reset_backfill(self, codes: Iterable[str] | None = None) -> None:
        with self.conn:
            if codes is None:
                self.conn.execute("DELETE FROM backfill_progress")
            else:
                self.conn.executemany("DELETE FROM backfill_progress WHERE code = ?", [(c,) for c in codes])

    # ------------------------------------------------------------ 작업 기록
    def job_start(self, job: str, trade_dt: date | None = None) -> int:
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO job_runs (job, trade_dt, started_at, status) VALUES (?, ?, ?, 'running')",
                (job, trade_dt.isoformat() if trade_dt else None, now_iso()))
        return int(cur.lastrowid)

    def job_finish(self, run_id: int, status: str, message: str = "") -> None:
        with self.conn:
            self.conn.execute("UPDATE job_runs SET finished_at = ?, status = ?, message = ? WHERE id = ?",
                              (now_iso(), status, message[:1000], run_id))

    # ------------------------------------------------------------ DART 재무
    def api_usage_add(self, day: date, source: str, n: int = 1) -> int:
        """그날 호출 수를 n 올리고 새 값을 돌려준다."""
        with self.conn:
            self.conn.execute(
                "INSERT INTO api_usage (day, source, count) VALUES (?, ?, ?) "
                "ON CONFLICT(day, source) DO UPDATE SET count = count + excluded.count",
                (day.isoformat(), source, n))
        return self.api_usage(day, source)

    def api_usage(self, day: date, source: str) -> int:
        r = self.conn.execute("SELECT count FROM api_usage WHERE day = ? AND source = ?",
                              (day.isoformat(), source)).fetchone()
        return int(r["count"]) if r else 0

    def replace_corp_map(self, rows: Iterable[tuple[str, str, str, str]]) -> int:
        """(code, corp_code, corp_name, modify_date) 목록으로 통째로 바꾼다."""
        ts = now_iso()
        data = [(c, cc, nm, md, ts) for c, cc, nm, md in rows]
        with self.conn:
            self.conn.execute("DELETE FROM corp_map")
            self.conn.executemany("INSERT OR REPLACE INTO corp_map (code, corp_code, corp_name, modify_date, "
                                  "updated_at) VALUES (?, ?, ?, ?, ?)", data)
        return len(data)

    def corp_map(self) -> dict[str, str]:
        return {r["code"]: r["corp_code"] for r in self.conn.execute("SELECT code, corp_code FROM corp_map")}

    def upsert_financials(self, reports: Iterable[FinReport]) -> int:
        ts = now_iso()
        data = [(r.code, r.bsns_year, r.reprt_code, r.period_end.isoformat() if r.period_end else None, r.rcept_no,
                 r.fs_div_op, r.fs_div_bs, r.revenue, r.op_income, r.op_income_prev, r.net_income, r.total_equity,
                 r.capital_stock, ts) for r in reports]
        with self.conn:
            self.conn.executemany(
                """INSERT OR REPLACE INTO financials (code, bsns_year, reprt_code, period_end, rcept_no, fs_div_op,
                       fs_div_bs, revenue, op_income, op_income_prev, net_income, total_equity, capital_stock,
                       fetched_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""", data)
        return len(data)

    def financials(self, codes: Iterable[str] | None = None) -> dict[str, list[FinReport]]:
        sql, args = "SELECT * FROM financials", ()
        if codes is not None:
            cs = list(codes)
            sql += f" WHERE code IN ({','.join('?' * len(cs))})"
            args = tuple(cs)
        out: dict[str, list[FinReport]] = {}
        for r in self.conn.execute(sql, args):
            out.setdefault(r["code"], []).append(FinReport(
                code=r["code"], bsns_year=r["bsns_year"], reprt_code=r["reprt_code"], period_end=_d(r["period_end"]),
                rcept_no=r["rcept_no"], fs_div_op=r["fs_div_op"], fs_div_bs=r["fs_div_bs"], revenue=r["revenue"],
                op_income=r["op_income"], op_income_prev=r["op_income_prev"], net_income=r["net_income"],
                total_equity=r["total_equity"], capital_stock=r["capital_stock"]))
        return out

    def upsert_audits(self, rows: Iterable[AuditOpinion]) -> int:
        ts = now_iso()
        data = [(a.code, a.bsns_year, a.rcept_no, a.opinion_raw, a.opinion, int(a.going_concern), a.auditor, ts)
                for a in rows]
        with self.conn:
            self.conn.executemany(
                """INSERT OR REPLACE INTO audit_opinions (code, bsns_year, rcept_no, opinion_raw, opinion,
                       going_concern, auditor, fetched_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""", data)
        return len(data)

    def audits(self, codes: Iterable[str] | None = None) -> dict[str, list[AuditOpinion]]:
        sql, args = "SELECT * FROM audit_opinions", ()
        if codes is not None:
            cs = list(codes)
            sql += f" WHERE code IN ({','.join('?' * len(cs))})"
            args = tuple(cs)
        out: dict[str, list[AuditOpinion]] = {}
        for r in self.conn.execute(sql, args):
            out.setdefault(r["code"], []).append(AuditOpinion(
                code=r["code"], bsns_year=r["bsns_year"], rcept_no=r["rcept_no"], opinion_raw=r["opinion_raw"] or "",
                opinion=r["opinion"], going_concern=bool(r["going_concern"]), auditor=r["auditor"] or ""))
        return out

    def replace_finance_screen(self, trade_dt: date, rows: Iterable[tuple[str, bool, str, dict]]) -> int:
        """(code, passed, status, reasons) 목록. 그 trade_dt의 기존 줄은 지우고 넣는다."""
        data = [(trade_dt.isoformat(), c, int(p), st, json.dumps(rs, ensure_ascii=False)) for c, p, st, rs in rows]
        with self.conn:
            self.conn.execute("DELETE FROM finance_screen WHERE trade_dt = ?", (trade_dt.isoformat(),))
            self.conn.executemany("INSERT INTO finance_screen (trade_dt, code, passed, status, reasons) "
                                  "VALUES (?, ?, ?, ?, ?)", data)
        return len(data)

    def finance_screen(self, trade_dt: date | None = None) -> tuple[date | None, dict[str, dict]]:
        """(trade_dt, 코드 → {passed, status, reasons}). trade_dt가 없으면 가장 최근 것."""
        if trade_dt is None:
            r = self.conn.execute("SELECT MAX(trade_dt) d FROM finance_screen").fetchone()
            if not r or not r["d"]:
                return None, {}
            trade_dt = date.fromisoformat(r["d"])
        rows = self.conn.execute("SELECT code, passed, status, reasons FROM finance_screen WHERE trade_dt = ?",
                                 (trade_dt.isoformat(),))
        return trade_dt, {r["code"]: {"passed": bool(r["passed"]), "status": r["status"],
                                      "reasons": json.loads(r["reasons"])} for r in rows}

    def finance_fail_texts(self) -> dict[str, str]:
        """가장 최근 판정에서 탈락한 종목 → 사유 한 줄(주도센터 '재무✕' 툴팁)."""
        from goldkey.logic.finance import reason_text
        _, rows = self.finance_screen()
        return {c: reason_text(v["reasons"]) for c, v in rows.items() if not v["passed"]}

    # ------------------------------------------------------------ 5단계: 공시·뉴스·알림
    def add_disclosures(self, rows: Iterable[dict]) -> list[str]:
        """새 공시만 넣고(INSERT OR IGNORE, first_seen_at은 첫 값 유지) 새로 들어간 rcept_no를 돌려준다."""
        rows = list(rows)
        if not rows:
            return []
        have = self.known_rcept_nos(r["rcept_no"] for r in rows)
        new = [r for r in rows if r["rcept_no"] not in have]
        cols = ("rcept_no", "corp_code", "code", "corp_name", "corp_cls", "report_nm", "rcept_dt", "flr_nm", "rm",
                "first_seen_at", "seen_src", "category", "rule", "correction", "status", "periodic", "detail")
        with self.conn:
            self.conn.executemany(
                f"INSERT OR IGNORE INTO disclosures ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                [tuple(_disc_value(r, c) for c in cols) for r in new])
        return [r["rcept_no"] for r in new]

    def known_rcept_nos(self, nos: Iterable[str]) -> set[str]:
        nos = list(dict.fromkeys(nos))
        out: set[str] = set()
        for i in range(0, len(nos), 500):
            part = nos[i:i + 500]
            out |= {r[0] for r in self.conn.execute(
                f"SELECT rcept_no FROM disclosures WHERE rcept_no IN ({','.join('?' * len(part))})", part)}
        return out

    def disclosure_count(self, day: date, corp_cls: str) -> int:
        r = self.conn.execute("SELECT COUNT(*) FROM disclosures WHERE rcept_dt = ? AND corp_cls = ?",
                              (day.isoformat(), corp_cls)).fetchone()
        return int(r[0])

    def set_disclosure_class(self, rcept_no: str, *, category: str, rule: str, correction: bool, status: bool,
                             periodic: bool, detail: dict | None = None) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE disclosures SET category = ?, rule = ?, correction = ?, status = ?, periodic = ?, "
                "detail = COALESCE(?, detail) WHERE rcept_no = ?",
                (category, rule, int(correction), int(status), int(periodic),
                 json.dumps(detail, ensure_ascii=False) if detail is not None else None, rcept_no))

    def disclosures(self, *, since: date | None = None, day: date | None = None, codes: Iterable[str] | None = None,
                    universe_only: bool = False, limit: int | None = None) -> list[dict]:
        """공시 줄(최신 먼저) + alerts(중요·코멘트) + universe 여부(in_universe)."""
        where, args = [], []
        if since is not None:
            where.append("d.rcept_dt >= ?")
            args.append(since.isoformat())
        if day is not None:
            where.append("d.rcept_dt = ?")
            args.append(day.isoformat())
        if codes is not None:
            cs = list(codes)
            if not cs:
                return []
            where.append(f"d.code IN ({','.join('?' * len(cs))})")
            args += cs
        if universe_only:
            where.append("s.code IS NOT NULL")
        sql = ("SELECT d.*, a.important, a.reasons, a.comment, a.kind AS alert_kind, "
               "CASE WHEN s.code IS NULL THEN 0 ELSE 1 END AS in_universe FROM disclosures d "
               "LEFT JOIN alerts a ON a.rcept_no = d.rcept_no "
               "LEFT JOIN stocks s ON s.code = d.code AND s.kind = 'common' AND s.active = 1 "
               "AND s.market IN ('KOSPI', 'KOSDAQ')"
               + (" WHERE " + " AND ".join(where) if where else "")
               + " ORDER BY d.first_seen_at DESC, d.rcept_no DESC" + (f" LIMIT {int(limit)}" if limit else ""))
        out = []
        for r in self.conn.execute(sql, args):
            d = dict(r)
            d["detail"] = json.loads(d["detail"]) if d.get("detail") else {}
            d["reasons"] = json.loads(d["reasons"]) if d.get("reasons") else []
            out.append(d)
        return out

    def rule_events(self, rule: str, before: date) -> list[dict]:
        """같은 규칙의 지난 공시(과거 반응 계산용, 정정 제외, universe 종목만)."""
        rows = self.conn.execute(
            "SELECT d.code, d.rcept_dt, d.detail FROM disclosures d JOIN stocks s ON s.code = d.code "
            "WHERE d.rule = ? AND d.rcept_dt < ? AND d.correction = 0 AND s.kind = 'common'",
            (rule, before.isoformat()))
        return [{"code": r["code"], "rcept_dt": date.fromisoformat(r["rcept_dt"]),
                 "detail": json.loads(r["detail"]) if r["detail"] else {}} for r in rows]

    def queue_finance(self, code: str, rcept_no: str, report_nm: str) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO finance_refresh (code, rcept_no, report_nm, queued_at, done_at) VALUES (?, ?, ?, ?, NULL) "
                "ON CONFLICT(code) DO UPDATE SET rcept_no = excluded.rcept_no, report_nm = excluded.report_nm, "
                "queued_at = excluded.queued_at, done_at = NULL", (code, rcept_no, report_nm, now_iso()))

    def queued_finance(self) -> list[str]:
        return [r[0] for r in self.conn.execute(
            "SELECT code FROM finance_refresh WHERE done_at IS NULL ORDER BY queued_at, code")]

    def mark_finance_done(self, codes: Iterable[str] | None = None) -> int:
        with self.conn:
            if codes is None:
                cur = self.conn.execute("UPDATE finance_refresh SET done_at = ? WHERE done_at IS NULL", (now_iso(),))
            else:
                cur = self.conn.executemany("UPDATE finance_refresh SET done_at = ? WHERE code = ? AND done_at IS NULL",
                                            [(now_iso(), c) for c in codes])
        return cur.rowcount

    def add_news(self, code: str, items: Iterable[tuple[str, str, str | None]], fetched_at: str | None = None) -> int:
        """(title, link, pub_at) 목록을 넣고 새로 들어간 수를 돌려준다."""
        ts = fetched_at or now_iso()
        before = self.conn.total_changes
        with self.conn:
            self.conn.executemany("INSERT OR IGNORE INTO news (code, title, link, pub_at, fetched_at) "
                                  "VALUES (?, ?, ?, ?, ?)", [(code, t, ln, p, ts) for t, ln, p in items])
        return self.conn.total_changes - before

    def news_for(self, codes: Iterable[str], since: str | None = None, limit: int = 200) -> list[dict]:
        cs = list(codes)
        if not cs:
            return []
        sql = f"SELECT code, title, link, pub_at, fetched_at FROM news WHERE code IN ({','.join('?' * len(cs))})"
        args: list = list(cs)
        if since:
            sql += " AND COALESCE(pub_at, fetched_at) > ?"
            args.append(since)
        sql += f" ORDER BY COALESCE(pub_at, fetched_at) DESC LIMIT {int(limit)}"
        return [dict(r) for r in self.conn.execute(sql, args)]

    def news_counts(self, since: str) -> dict[str, int]:
        return {r[0]: r[1] for r in self.conn.execute(
            "SELECT code, COUNT(*) FROM news WHERE COALESCE(pub_at, fetched_at) > ? GROUP BY code", (since,))}

    def purge_news(self, before: str) -> int:
        """fetched_at이 before보다 오래된 뉴스를 지운다(네이버 약관 21일)."""
        with self.conn:
            return self.conn.execute("DELETE FROM news WHERE fetched_at < ?", (before,)).rowcount

    def save_alert(self, rcept_no: str, code: str, *, kind: str, important: bool, reasons: Iterable[str],
                   comment: str, notified: bool, muted: bool) -> bool:
        """처음이면 넣고 True, 이미 있으면(같은 공시) False."""
        with self.conn:
            cur = self.conn.execute(
                "INSERT OR IGNORE INTO alerts (rcept_no, code, created_at, kind, important, reasons, comment, notified, "
                "muted) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (rcept_no, code, now_iso(), kind, int(important), json.dumps(list(reasons)), comment, int(notified),
                 int(muted)))
        return cur.rowcount == 1

    def alert_row(self, rcept_no: str) -> dict | None:
        r = self.conn.execute("SELECT * FROM alerts WHERE rcept_no = ?", (rcept_no,)).fetchone()
        if r is None:
            return None
        d = dict(r)
        d["reasons"] = json.loads(d["reasons"]) if d.get("reasons") else []
        return d

    def replace_alert(self, rcept_no: str, *, kind: str, important: bool, reasons: Iterable[str], comment: str) -> bool:
        """알림이 아직 안 나간(notified=0) 기록만 새 판정·코멘트로 바꾼다. 바꿨으면 True."""
        with self.conn:
            cur = self.conn.execute(
                "UPDATE alerts SET kind = ?, important = ?, reasons = ?, comment = ?, created_at = ? "
                "WHERE rcept_no = ? AND notified = 0",
                (kind, int(important), json.dumps(list(reasons)), comment, now_iso(), rcept_no))
        return cur.rowcount == 1

    def mark_alerts_notified(self, rcept_nos: Iterable[str]) -> None:
        with self.conn:
            self.conn.executemany("UPDATE alerts SET notified = 1 WHERE rcept_no = ?", [(x,) for x in rcept_nos])

    def delete_unnotified_alert(self, rcept_no: str) -> bool:
        with self.conn:
            cur = self.conn.execute("DELETE FROM alerts WHERE rcept_no = ? AND notified = 0", (rcept_no,))
        return cur.rowcount == 1

    def has_alert(self, rcept_no: str) -> bool:
        return self.conn.execute("SELECT 1 FROM alerts WHERE rcept_no = ?", (rcept_no,)).fetchone() is not None


def _disc_value(r: dict, col: str):
    v = r.get(col)
    if col == "detail":
        return json.dumps(v, ensure_ascii=False) if v else None
    if col in ("correction", "status", "periodic"):
        return int(bool(v))
    if col == "category":
        return v or "none"
    if col == "code":
        return v or ""
    return v
