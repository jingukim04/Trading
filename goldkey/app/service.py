"""주도센터 데이터 수집·계산(asyncio, Qt 없음). worker.py가 별도 스레드에서 돌린다.

- 장중(09:00~15:30, 장 운영일): ka10032 30초마다 + ka10095(상위 30 시가·기준가) → 테마 묶음,
  0B(상위 30)·0J(코스피·코스닥) 실시간 체결이 오면 그 값으로 바로 다시 묶어 ui_batch_ms마다 화면에 보낸다.
  ka10051 투자자별 순매수는 5분마다.
- 장이 닫힌 시간: 실시간을 끄고 REST로 마지막 거래일 값을 closed_poll_min마다 받는다.
- 시작할 때 종목 목록(ka10099)이 비었으면 받고, 테마 캐시는 jobs/themes.needs_refresh 규칙대로.
- 인증 오류는 KiwoomClient(REST)와 RealtimeClient(WebSocket)가 토큰을 새로 받아 스스로 복구한다.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime, timedelta

from goldkey.app.state import FlowView, IndexView, Snapshot
from goldkey.clock import now_kst
from goldkey.config import Config
from goldkey.db.store import Store
from goldkey.kiwoom import KiwoomClient, KiwoomError
from goldkey.kiwoom.realtime import IndexTick, RealtimeClient, Tick
from goldkey.kiwoom.rest import minute_bar_at, sector_investors, sector_price, trade_value_top, watch_info
from goldkey.logic import badges
from goldkey.logic.session import DailyOnce, Session, previous_trading_day, session_at
from goldkey.logic.themes import (AlertGate, Board, MyThemeRule, Quote, build_board, changes, make_board,
                                  my_theme_names, resolve, visible_codes)

log = logging.getLogger("goldkey.service")

INDEX_NAMES = {"001": "코스피", "101": "코스닥"}

Emit = Callable[[Snapshot], None]
Alert = Callable[[str, str, str], None]          # (제목, 내용, 소리 종류)
RealtimeFactory = Callable[..., RealtimeClient]


def kki_rule(ld) -> str:
    return f"최근 {ld.kki_days}거래일 안 거래대금 {ld.kki_value_krw / 1e8:,.0f}억 이상 +{ld.kki_chg:g}% 이상"


def rank_usable(rows, top: int, min_sum_krw: int = 0, kinds: dict[str, str] | None = None) -> bool:
    """ka10032 응답을 쓸 수 있는지.
    - 장 전에는 오늘 날짜로 값이 모두 0인 행을 준다(2026-12-07 07:35 실측).
    - 개장 직후(09:00:02)에는 장 전 값이 남아 보통주 상위 30 거래대금 합이 작다(2026-12-07 실측) → min_sum_krw."""
    head = [r for r in rows if r.code][:top]
    if not head or sum(r.value_krw or 0 for r in rows) == 0:
        return False
    if not any((r.value_krw or 0) > 0 or (r.price or 0) > 0 and (r.change_rate or 0) != 0 for r in head):
        return False
    if min_sum_krw > 0:
        commons = [r for r in rows if r.code and (kinds or {}).get(r.code, "common") == "common"][:top]
        if sum(r.value_krw or 0 for r in commons) < min_sum_krw:
            return False
    return True


def _hhmmss(t) -> str:
    return t.strftime("%H%M%S")


class MarketService:
    def __init__(self, client: KiwoomClient, store: Store, cfg: Config, *, emit: Emit, alert: Alert,
                 now: Callable[[], datetime] = now_kst, realtime_factory: RealtimeFactory | None = None,
                 monotonic: Callable[[], float] = time.monotonic) -> None:
        self.client, self.store, self.cfg = client, store, cfg
        self._emit, self._alert = emit, alert
        self._now, self._mono = now, monotonic
        self._rt_factory = realtime_factory or self._default_realtime
        self.quotes: dict[str, Quote] = {}
        self.order: list[str] = []                       # ka10032 순서(거래대금 순)
        self.indices: dict[str, IndexView] = {}
        self.flows: dict[str, FlowView] = {}
        self.board: Board = build_board([], kinds={}, stock_themes={}, theme_names={})
        self.kinds: dict[str, str] = {}
        self.sectors: dict[str, str] = {}
        self.stock_themes: dict[str, list[str]] = {}
        self.theme_names: dict[str, str] = {}
        self.rules: list[MyThemeRule] = []
        self.links: dict[str, tuple[str, str | None]] = {}
        self.kki: dict[str, date] = {}
        # theme_wide(6-2단계): 테마 구성 합집합 시세·거래정지·평소 거래대금
        self.theme_codes: list[str] = []
        self.theme_quotes: dict[str, Quote] = {}
        self.theme_src, self.theme_src_day = "", None
        self.halted: set[str] = set()
        self.avg_value: dict[str, float] = {}
        self._avg_day: date | None = None
        self.fin_fail: dict[str, str] = {}
        self.data_src, self.data_src_day = "rank", None
        self.close_src = ""
        self._snap_cache: tuple[date, dict | None] | None = None
        self.updated_at: datetime | None = None
        self.notice = ""
        self.rt: RealtimeClient | None = None
        self._rt_task: asyncio.Task | None = None
        self.rt_status, self.rt_msg = "off", ""
        self._dirty = False
        self._gate = AlertGate(cfg.leader.alert_cooldown_sec)
        self._supply = DailyOnce(cfg.schedule, cfg.market.holidays)
        self._last_rank = self._last_flows = self._last_closed = -1e9
        self._stopping = False
        self.materials = None                       # app/materials.MaterialService(worker가 붙임, 5단계)

    # ------------------------------------------------------------ 상태
    def session(self) -> Session:
        return session_at(self._now(), self.cfg.schedule, self.cfg.market.holidays)

    def snapshot(self) -> Snapshot:
        s = self.session()
        now = self._now() if s.live else None
        gaps = {}
        for m in self.board.top:
            g = badges.gap(m.quote.open, m.quote.base_price, now, min_chg=self.cfg.leader.gap_min_chg,
                           open_time=self.cfg.schedule.open, watch_min=self.cfg.leader.gap_watch_min,
                           trading_day=s.data_day)
            if g:
                gaps[m.quote.code] = g
        indices = tuple(self.indices[c] for c in ("001", "101") if c in self.indices)
        flows = tuple(self.flows[m] for m in ("KOSPI", "KOSDAQ") if m in self.flows)
        preopen = self.is_preopen()
        market_day = None
        if preopen:          # 장 전에는 오늘 지수 등락률·순매수가 0으로 온다 → 마지막 거래일 장 마감 스냅샷 값
            snap = self._close_snapshot(s.data_day)
            if snap and (snap["indices"] or snap["flows"]):
                market_day = s.data_day
                indices = tuple(IndexView(i["code"], i["name"], i["value"], i["change_rate"]) for i in snap["indices"])
                flows = tuple(FlowView(f["market"], f["foreign_krw"], f["inst_krw"], f["indiv_krw"])
                              for f in snap["flows"])
        return Snapshot(
            board=self.board, session=s, indices=indices, flows=flows,
            kki=self.kki, fin_fail=self.fin_fail, gaps=gaps, updated_at=self.updated_at, realtime=self.rt_status,
            realtime_msg=self.rt_msg, theme_cache_dt=self.store.themes_updated(), notice=self.notice,
            theme_names=self.theme_names, stock_themes=self.stock_themes,
            kki_rule=kki_rule(self.cfg.leader), data_src=self.data_src, data_src_day=self.data_src_day,
            close_src=self.close_src, preopen=preopen, market_day=market_day,
            unclassified=tuple(self.unclassified_rows(s.data_day)),
            my_themes=tuple(sorted(my_theme_names(self.rules, self.links))), links=dict(self.links),
            theme_rule=self.cfg.leader.rule, theme_src=self.theme_src if self.wide else "",
            theme_src_day=self.theme_src_day if self.wide else None,
            **self._material_fields())

    def _material_fields(self) -> dict:
        m = self.materials
        if m is None:
            return {}
        return {"materials": dict(m.marks), "disc_status": m.disc_status, "news_status": m.news_status,
                "material_ver": m.version}

    # ------------------------------------------------------------ 재료(5단계) 문맥
    def visible_codes(self) -> list[str]:
        """뉴스 5분 검색·중요 공시 ① 대상: 카드 대장 + 주도 테마마다 등락률 상위 alert.visible_per_theme
        + 거래대금 상위 30(테마 전체 구성으로 넓히지 않음: 알림·소리 과다)."""
        return visible_codes(self.board, self.cfg.alert.visible_per_theme)

    def context_ready(self) -> bool:
        """주도센터 문맥(거래대금 상위·테마 카드)이 한 번이라도 만들어졌는지(시작 때 공시 중요 판정을 기다림)."""
        return bool(self.board.top)

    def material_context(self, code: str):
        from goldkey.app.materials import StockContext, chart_state, theme_label
        from goldkey.logic.comment import Peer

        q = self.quotes.get(code)
        visible = code in set(self.visible_codes())
        top = any(m.quote.code == code for m in self.board.top)
        card = next((c for c in self.board.cards if any(m.quote.code == code for m in c.members)), None)
        theme = leading = None
        is_leader, peers = False, ()
        if card is not None:
            theme, leading, is_leader = card.name, card.is_leading, card.leader.quote.code == code
            peers = tuple(Peer(m.quote.name, m.quote.change_rate, m.quote.value_krw)
                          for m in card.members if m.quote.code != code)
        else:
            theme = theme_label(code, self.cfg, stock_themes=self.stock_themes, theme_names=self.theme_names,
                                rules=self.rules, links=self.links, sectors=self.sectors)
        price = q.price if q else None
        high_txt, gc = chart_state(self.store, self.cfg, code, price, self._now().date())
        kd = self.kki.get(code)
        st_row = self.store.stock(code)
        return StockContext(name=(q.name if q else (st_row.name if st_row else code)), price=price,
                            change_rate=q.change_rate if q else None, value_krw=q.value_krw if q else None,
                            visible=visible, top=top, theme=theme, theme_leading=bool(leading), is_leader=is_leader,
                            peers=peers, fin_fail=self.fin_fail.get(code), kki=f"{kd:%Y-%m-%d}" if kd else None,
                            high=high_txt, golden_cross=gc)

    def publish(self) -> None:
        self._emit(self.snapshot())

    def is_preopen(self) -> bool:
        s = self.session()
        return s.trading_day and not s.live and self._now().time() < self.cfg.schedule.open

    def _after_close(self) -> datetime:
        n = self._now()
        return datetime.combine(n.date(), self.cfg.schedule.close, n.tzinfo) + \
            timedelta(seconds=self.cfg.schedule.close_grace_sec)

    def _close_snapshot(self, day: date) -> dict | None:
        if self._snap_cache is None or self._snap_cache[0] != day or self._snap_cache[1] is None:
            self._snap_cache = (day, self.store.close_snapshot(day))
        return self._snap_cache[1]

    def set_notice(self, text: str) -> None:
        self.notice = text
        self.publish()

    # ------------------------------------------------------------ 준비
    def load_static(self) -> None:
        n = self.store.purge_empty_classify_needed()
        if n:
            log.info("빈 순위로 쌓인 분류 필요 %d줄 지움", n)
        self.kinds = self.store.stock_kinds()
        self.sectors = self.store.stock_sectors()
        self.stock_themes = self.store.stock_themes()
        self.theme_names = self.store.theme_names()
        self.kki = self.store.kki_map()
        self.fin_fail = self.store.finance_fail_texts()
        self.halted = self.store.halted_codes()
        self.reload_rules()

    def reload_rules(self) -> None:
        self.rules = [MyThemeRule(r["code"], r["theme_name"], r["action"]) for r in self.store.my_themes()]
        self.links = self.store.theme_links()
        self.theme_codes = self.store.theme_codes()
        self._avg_day = None

    @property
    def wide(self) -> bool:
        return self.cfg.leader.rule == "theme_wide"

    def _ensure_avg(self, day: date) -> None:
        """평소 거래대금(M 분모): day 전 avg_value_days 거래일 평균. 날짜·구성이 바뀌면 다시."""
        if self.wide and self._avg_day != day:
            self.avg_value = self.store.value_avg(self.theme_codes, day, self.cfg.leader.avg_value_days)
            self._avg_day = day

    def _theme_from_db(self, day: date) -> None:
        """테마 구성 합집합 시세: 그날 15:30 저장값(close_theme_quotes) → 없으면 day 이하 마지막 일봉."""
        if not self.wide:
            return
        rows = self.store.close_theme_quotes(day)
        if rows:
            self.theme_quotes = {r["code"]: Quote(r["code"], r["name"] or "", r["price"], r["change_rate"],
                                                  r["value_krw"], open=r["open"], base_price=r["base_price"],
                                                  upper_limit=r["upper_limit"]) for r in rows}
            self.theme_src, self.theme_src_day = "close", day
        else:
            dt, rows = self.store.day_quotes(day, self.theme_codes)
            qs = {}
            for r in rows:
                prev, close = r["prev"], r["close"]
                rate = round((close / prev - 1) * 100, 2) if prev and close is not None else None
                qs[r["code"]] = Quote(r["code"], r["name"], close, rate, r["value_krw"], open=r["open"],
                                      base_price=prev)
            self.theme_quotes = qs
            self.theme_src, self.theme_src_day = "db", dt
        self._ensure_avg(self.theme_src_day or day)

    async def poll_theme_quotes(self) -> None:
        """장중: 테마 구성 합집합을 ka10095로 watch_batch개씩(약 7회). 실패한 묶음은 직전 값 유지."""
        batch = self.cfg.kiwoom.watch_batch
        fresh = dict(self.theme_quotes) if self.theme_src == "live" else {}
        for i in range(0, len(self.theme_codes), batch):
            try:
                rows = await watch_info(self.client, self.theme_codes[i:i + batch])
            except KiwoomError as exc:
                log.warning("ka10095(테마 구성 %d~) 실패: %s", i + 1, exc)
                continue
            for w in rows:
                if w.code:
                    fresh[w.code] = Quote(w.code, w.name, w.price, w.change_rate, w.value_krw, open=w.open,
                                          base_price=w.base_price, upper_limit=w.upper_limit)
        if fresh:
            self.theme_quotes = fresh
            self.theme_src, self.theme_src_day = "live", None
        elif self.theme_src != "live":           # 장중인데 한 번도 못 받음: 지난 거래일 값과 섞지 않는다
            self.theme_quotes, self.theme_src, self.theme_src_day = {}, "", None
        self._ensure_avg(self.session().data_day)

    # ------------------------------------------------------------ 분류 필요
    def _hint(self, code: str) -> str:
        ks = [self.theme_names.get(k, k) for k in self.stock_themes.get(code, [])]
        if ks:
            return "키움: " + ", ".join(ks[:3])
        sec = self.sectors.get(code)
        return f"업종: {sec}" if sec else ""

    def _resolve_source(self, code: str) -> str:
        return resolve(code, self.stock_themes.get(code, []), self.theme_names, self.rules, links=self.links,
                       theme_source=self.cfg.leader.theme_source, sector=self.sectors.get(code) or None,
                       sector_cards=self.cfg.leader.sector_cards)[1]

    def record_unclassified(self, day: date | None = None) -> None:
        """지금 거래대금 상위 중 내 테마가 없는 종목을 그날(기본 data_day) 분류 필요 목록에 쌓는다."""
        rows = [(m.quote.code, m.quote.name, m.rank, m.quote.change_rate, m.quote.value_krw, self._hint(m.quote.code))
                for m in self.board.unclassified]
        if rows:
            self.store.add_classify_needed(day or self.session().data_day, rows)

    def unclassified_rows(self, day: date) -> list[dict]:
        return [r for r in self.store.classify_needed(day) if self._resolve_source(r["code"]) not in ("my", "linked")]

    async def prepare(self) -> None:
        from goldkey.jobs.backfill import refresh_stock_list
        from goldkey.jobs.themes import needs_refresh, refresh_themes

        if not self.store.universe():
            self.set_notice("종목 목록 받는 중(ka10099)…")
            await refresh_stock_list(self.client, self.store)
        s = self.session()
        if needs_refresh(self.store, s, self._now().date()):
            def prog(i: int, n: int, name: str) -> None:
                if i == n or i % 10 == 0:
                    self.set_notice(f"키움 테마 받는 중 {i}/{n}")
            await refresh_themes(self.client, self.store, self.cfg, today=self._now().date(), progress=prog)
        self.load_static()
        self.notice = ""

    # ------------------------------------------------------------ REST
    async def poll_rank(self) -> None:
        ld = self.cfg.leader

        def enough(codes: list[str]) -> bool:
            return sum(1 for c in codes if self.kinds.get(c, "common") == "common") >= ld.rank_top

        s = self.session()
        if not s.live:
            # 장 마감 모드: ka10032 등락률을 직접 쓰지 않는다. 09:00 전에는 오늘 날짜 0 값·장전 시간외 값,
            # 15:30 뒤에는 애프터마켓 가격 기준이다(2026-12-07 실측).
            await self.load_closed(replace_after=self.is_preopen())
            return
        if self._now().time() < self.cfg.schedule.rank_start:
            # 개장 직후에는 ka10032가 장 전 값을 준다(09:00:02 실측) → 마지막 거래일 값 유지, 오늘 분류 필요·알림 없음
            if self.data_src == "rank" or not self.board.top:
                await self.load_closed(day=previous_trading_day(s.data_day, self.cfg.market.holidays))
            return
        rows = await trade_value_top(self.client, max_pages=ld.rank_max_pages, enough=enough)
        if not rank_usable(rows, ld.rank_top, ld.rank_min_sum_krw, self.kinds):
            log.warning("ka10032 값이 비었거나 상위 30 거래대금 합이 %s억 미만: 이번 회차 건너뜀",
                        f"{ld.rank_min_sum_krw / 1e8:,.0f}")
            if self.data_src == "rank" and not self.board.top:
                await self.load_closed(day=previous_trading_day(s.data_day, self.cfg.market.holidays))
            return                                   # 직전 화면 유지, 분류 필요·알림 없음
        self.data_src, self.data_src_day, self.close_src = "rank", None, ""
        order, fresh = [], {}
        for r in rows:
            if not r.code or r.code in fresh:
                continue
            old = self.quotes.get(r.code)
            base = (r.price - r.change) if r.price is not None and r.change is not None else None
            fresh[r.code] = Quote(r.code, r.name, r.price, r.change_rate, r.value_krw,
                                  open=old.open if old else None, base_price=base)
            order.append(r.code)
        self.quotes, self.order = fresh, order
        if self.wide:
            await self.poll_theme_quotes()
        self._rebuild()
        top = [m.quote.code for m in self.board.top]
        if top:
            try:
                for w in await watch_info(self.client, top[: self.cfg.kiwoom.watch_batch]):
                    q = self.quotes.get(w.code)
                    if q:
                        self.quotes[w.code] = replace(q, open=w.open or q.open, base_price=w.base_price or q.base_price)
            except KiwoomError as exc:
                log.warning("ka10095 실패: %s", exc)
        self._rebuild(alert=True)
        self.record_unclassified()
        self.updated_at = self._now()
        if self.rt is not None:
            await self.rt.set_subscriptions(self._wanted_stocks(), ["001", "101"])

    async def load_closed(self, *, day: date | None = None, replace_after: bool = False) -> None:
        """장 마감 모드 화면: 그 거래일 장 마감 스냅샷 → (오늘 15:30 뒤면) ka10080으로 스냅샷 만들기 → 일봉 DB."""
        s = self.session()
        day = day or s.data_day
        snap = self._close_snapshot(day)
        if snap is None and s.trading_day and day == self._now().date() and self._now() >= self._after_close():
            try:
                snap = await self.build_minute_snapshot(day)
            except KiwoomError as exc:
                log.warning("장 마감 스냅샷(ka10080) 실패, 일봉 DB로: %s", exc)
                snap = None
        if snap is not None and snap["quotes"]:
            self.load_snapshot(snap, replace_after=replace_after)
        else:
            self.load_rank_from_db(replace_after=replace_after, day=day)

    def _set_quotes(self, quotes: list[Quote], src: str, day: date | None, close_src: str = "") -> None:
        self.quotes = {q.code: q for q in quotes}
        self.order = [q.code for q in quotes]
        self.data_src, self.data_src_day, self.close_src = src, day, close_src
        if day is not None:
            self._theme_from_db(day)
        self._rebuild(alert=False)
        if day is not None:
            self.updated_at = self._now()

    def load_snapshot(self, snap: dict, replace_after: bool = False) -> None:
        """장 마감 스냅샷(15:30 정규장 마지막 값)으로 화면을 만든다. 분류 필요는 그 거래일로, 알림 없음."""
        day = snap["dt"]
        qs = [Quote(r["code"], r["name"], r["price"], r["change_rate"], r["value_krw"], open=r.get("open"),
                    base_price=r.get("base_price")) for r in sorted(snap["quotes"], key=lambda r: r["rank"])]
        self._set_quotes(qs, "close", day, snap["src"])
        if replace_after:
            self.store.drop_classify_seen_after(day)
        self.record_unclassified(day)

    def _snapshot_rows(self) -> tuple[list[dict], list[dict], list[dict]]:
        quotes = [{"rank": m.rank, "code": m.quote.code, "name": m.quote.name, "price": m.quote.price,
                   "change_rate": m.quote.change_rate, "value_krw": m.quote.value_krw, "open": m.quote.open,
                   "base_price": m.quote.base_price} for m in self.board.top]
        indices = [{"code": v.code, "name": v.name, "value": v.value, "change_rate": v.change_rate}
                   for v in self.indices.values()]
        flows = [{"market": f.market, "foreign_krw": f.foreign_krw, "inst_krw": f.inst_krw, "indiv_krw": f.indiv_krw}
                 for f in self.flows.values()]
        return quotes, indices, flows

    def save_live_snapshot(self) -> bool:
        """A: 15:30 + grace에 실시간으로 받은 상위 30·지수·순매수를 오늘 장 마감 값으로 저장한다."""
        s = self.session()
        if not (s.trading_day and self.data_src == "rank" and self.board.top):
            return False
        quotes, indices, flows = self._snapshot_rows()
        self.store.save_close_snapshot(s.data_day, "live", quotes, indices, flows)
        if self.wide and self.theme_src == "live" and self.theme_quotes:
            self.store.save_close_theme_quotes(s.data_day, [
                {"code": q.code, "name": q.name, "price": q.price, "change_rate": q.change_rate,
                 "value_krw": q.value_krw, "open": q.open, "base_price": q.base_price,
                 "upper_limit": q.upper_limit} for q in self.theme_quotes.values()])
        self._snap_cache = None
        log.info("장 마감 스냅샷 저장(실시간) %s, %d종목", s.data_day, len(quotes))
        return True

    async def build_minute_snapshot(self, day: date) -> dict | None:
        """B: 15:30 뒤에 처음 켰을 때. ka10032로 순서만 받고, 종목마다 ka10080 15:30 이하 마지막 1분봉으로
        정규장 종가·등락률을 만든다. 거래대금은 ka10032 값(애프터마켓 포함)."""
        ld = self.cfg.leader

        def enough(codes: list[str]) -> bool:
            return sum(1 for c in codes if self.kinds.get(c, "common") == "common") >= ld.rank_top

        rows = await trade_value_top(self.client, max_pages=ld.rank_max_pages, enough=enough)
        if not rank_usable(rows, ld.rank_top, kinds=self.kinds):
            return None
        seen: set[str] = set()
        head = []
        for r in rows:
            if r.code and r.code not in seen and self.kinds.get(r.code, "common") == "common":
                seen.add(r.code)
                head.append(r)
        head = head[: ld.rank_top]
        opens: dict[str, tuple[int | None, int | None]] = {}
        try:
            for w in await watch_info(self.client, [r.code for r in head][: self.cfg.kiwoom.watch_batch]):
                opens[w.code] = (w.open, w.base_price)
        except KiwoomError as exc:
            log.warning("ka10095 실패: %s", exc)
        until = _hhmmss(self.cfg.schedule.close)
        quotes, missing = [], []
        for r in head:
            mb = await minute_bar_at(self.client, r.code, day, until)
            if mb is None or mb.close is None or mb.change is None:
                missing.append(r.code)
                continue
            base = mb.close - mb.change
            rate = round(mb.change / base * 100, 2) if base else None
            op, bp = opens.get(r.code, (None, None))
            quotes.append({"rank": len(quotes) + 1, "code": r.code, "name": r.name, "price": mb.close,
                           "change_rate": rate, "value_krw": r.value_krw, "open": op, "base_price": bp or base})
        if missing:
            log.warning("15:30 분봉이 없는 종목 %d개(뺌): %s", len(missing), ", ".join(missing))
        if not quotes:
            return None
        if not self.indices:
            await self.poll_indices()
        if not self.flows:
            await self.poll_flows()
        _, indices, flows = self._snapshot_rows()
        self.store.save_close_snapshot(day, "minute", quotes, indices, flows)
        self._snap_cache = None
        log.info("장 마감 스냅샷 저장(ka10080 15:30 봉) %s, %d종목", day, len(quotes))
        return self._close_snapshot(day)

    def load_rank_from_db(self, replace_after: bool = False, day: date | None = None) -> None:
        """장 전·장 마감 모드에서 스냅샷이 없으면 마지막 거래일 일봉 DB로 상위를 만든다.
        분류 필요는 그 일봉 날짜(마지막 거래일)로 쌓고, 알림은 내지 않는다."""
        ld = self.cfg.leader
        day, rows = self.store.top_value_bars(day or self.session().data_day, ld.rank_top)
        order, fresh = [], {}
        for r in rows:
            prev, close = r["prev"], r["close"]
            rate = round((close / prev - 1) * 100, 2) if prev and close is not None else None
            fresh[r["code"]] = Quote(r["code"], r["name"], close, rate, r["value_krw"], open=r["open"], base_price=prev)
            order.append(r["code"])
        self.quotes, self.order = fresh, order
        self.data_src, self.data_src_day, self.close_src = "db", day, ""
        if day is not None:
            self._theme_from_db(day)
        self._rebuild(alert=False)
        if day is not None:
            if replace_after:                       # 장 전 응답으로 잘못 쌓인 줄을 DB 기준으로 다시 만든다
                self.store.drop_classify_seen_after(day)
            self.record_unclassified(day)
        self.updated_at = self._now()

    async def poll_indices(self) -> None:
        for code in ("001", "101"):
            q = await sector_price(self.client, code)  # type: ignore[arg-type]
            self.indices[code] = IndexView(code, INDEX_NAMES[code], q.value, q.change_rate)

    async def poll_flows(self) -> None:
        for mk in ("KOSPI", "KOSDAQ"):
            f = await sector_investors(self.client, mk)  # type: ignore[arg-type]
            if f:
                self.flows[mk] = FlowView(mk, f.foreign_krw, f.inst_krw, f.indiv_krw)

    async def refresh_all(self) -> None:
        await self.poll_indices()
        await self.poll_flows()
        await self.poll_rank()
        self.publish()

    # ------------------------------------------------------------ 실시간
    def _wanted_stocks(self) -> list[str]:
        codes = [m.quote.code for m in self.board.top]
        for c in self.board.cards:
            codes.append(c.leader.quote.code)
        return list(dict.fromkeys(codes))[:98]

    def _default_realtime(self, **kw) -> RealtimeClient:
        return RealtimeClient(self.client.access_token, self.client.refresh_token, self.cfg.kiwoom,
                              stock_suffix=self.client.stock_code(""), owner=True, **kw)

    def on_ticks(self, ticks: list[Tick | IndexTick]) -> None:
        cutoff = _hhmmss(self._after_close())        # 15:31:00 뒤 체결(애프터마켓)은 버린다
        for t in ticks:
            if getattr(t, "time", "") and len(t.time) == 6 and t.time >= cutoff:
                continue
            if isinstance(t, IndexTick):
                old = self.indices.get(t.code)
                self.indices[t.code] = IndexView(t.code, INDEX_NAMES.get(t.code, t.code),
                                                 t.value if t.value is not None else (old.value if old else None),
                                                 t.change_rate)
            else:
                for book in (self.quotes, self.theme_quotes):
                    q = book.get(t.code)
                    if q is None:
                        continue
                    book[t.code] = replace(
                        q, price=t.price or q.price,
                        change_rate=t.change_rate if t.change_rate is not None else q.change_rate,
                        value_krw=t.value_krw if t.value_krw is not None else q.value_krw,
                        open=t.open or q.open)
        self.updated_at = self._now()
        self._dirty = True

    def on_rt_status(self, status: str, msg: str) -> None:
        self.rt_status, self.rt_msg = status, msg
        self._dirty = True

    async def start_realtime(self) -> None:
        if self._rt_task is not None:
            return
        self.rt = self._rt_factory(on_ticks=self.on_ticks, on_status=self.on_rt_status)
        await self.rt.set_subscriptions(self._wanted_stocks(), ["001", "101"])
        self._rt_task = asyncio.create_task(self.rt.run())

    async def stop_realtime(self) -> None:
        if self.rt is not None:
            await self.rt.stop()
        if self._rt_task is not None:
            self._rt_task.cancel()
            try:
                await self._rt_task
            except (asyncio.CancelledError, Exception):
                pass
        self.rt, self._rt_task = None, None
        self.rt_status, self.rt_msg = "off", ""

    # ------------------------------------------------------------ 계산·알림
    def _rebuild(self, alert: bool = False) -> None:
        quotes = [self.quotes[c] for c in self.order if c in self.quotes]
        new = make_board(quotes, self.theme_quotes, kinds=self.kinds, stock_themes=self.stock_themes,
                         theme_names=self.theme_names, rules=self.rules, cfg=self.cfg.leader,
                         sectors=self.sectors, links=self.links, halted=self.halted, avg_value=self.avg_value)
        if alert or self.session().live:
            for ch in changes(self.board if self.board.top else None, new):
                if self._gate.allow(ch.key, self._mono()):
                    self._alert("주도센터", ch.message, "alert")
        self.board = new

    def rebuild_now(self) -> None:
        """내 테마 사전을 바꾼 뒤 부른다."""
        self.reload_rules()
        self._rebuild()
        self.publish()

    # ------------------------------------------------------------ 메인 루프
    async def run(self) -> None:
        try:
            await self.prepare()
        except KiwoomError as exc:
            self.notice = f"준비 중 오류: {exc}"
            self.load_static()
        batch_task = asyncio.create_task(self._batch_loop())
        mat_task = asyncio.create_task(self.materials.run()) if self.materials is not None else None
        try:
            while not self._stopping:
                await self.step()
                await asyncio.sleep(1.0)
        finally:
            batch_task.cancel()
            if mat_task is not None:
                self.materials.stop()
                mat_task.cancel()
            await self.stop_realtime()

    async def step(self) -> None:
        s = self.session()
        t = self._mono()
        sc = self.cfg.schedule
        try:
            if s.live:
                if self._rt_task is None:
                    # 실시간은 오늘 순위를 처음 쓴 뒤에 시작한다(개장 직후 장 전 값·마지막 거래일 종목에 오늘 체결이 섞이지 않게)
                    if t - self._last_rank >= sc.rank_poll_sec:
                        self._last_rank = t
                        await self._safe(self.poll_indices)
                        if t - self._last_flows >= sc.flows_poll_min * 60:
                            self._last_flows = t
                            await self._safe(self.poll_flows)
                        await self._safe(self.poll_rank)
                        if self.data_src == "rank" and self.board.top:
                            await self.start_realtime()
                        self.publish()
                else:
                    if t - self._last_rank >= sc.rank_poll_sec:
                        self._last_rank = t
                        if self.rt_status != "connected":
                            await self._safe(self.poll_indices)   # 실시간이 끊겼으면 지수도 REST로
                        await self._safe(self.poll_rank)
                        self.publish()
                    if t - self._last_flows >= sc.flows_poll_min * 60:
                        self._last_flows = t
                        await self._safe(self.poll_flows)
                        self.publish()
                if self._supply.check(self._now()):
                    self._alert("수급 확인", "9:50 기관·외국인 가집계 확인 시간입니다", "info")
            else:
                if self._rt_task is not None:
                    if s.trading_day and self._now() < self._after_close() and self._now().time() >= sc.close:
                        return                      # 15:30 종가 단일가 체결을 grace 동안 더 받는다
                    if s.trading_day and self._now().time() >= sc.close:
                        await self._safe(self.poll_flows)
                        self.save_live_snapshot()
                    await self.stop_realtime()
                    self._last_closed = -1e9
                if t - self._last_closed >= sc.closed_poll_min * 60:
                    self._last_closed = t
                    await self._safe(self.refresh_all)
        except asyncio.CancelledError:
            raise

    async def _safe(self, fn) -> None:
        try:
            await fn()
            if self.notice.startswith("조회 오류"):
                self.notice = ""
        except KiwoomError as exc:
            log.warning("조회 실패: %s", exc)
            self.notice = f"조회 오류(다음 주기에 다시): {exc}"

    def mark_dirty(self) -> None:
        """재료(공시·뉴스)가 바뀌면 다음 화면 묶음에 실어 보낸다."""
        self._dirty = True

    async def _batch_loop(self) -> None:
        while True:
            await asyncio.sleep(self.cfg.schedule.ui_batch_ms / 1000)
            if self._dirty:
                self._dirty = False
                self._rebuild()
                self.publish()

    def stop(self) -> None:
        self._stopping = True
