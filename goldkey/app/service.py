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
from datetime import date, datetime

from goldkey.app.state import FlowView, IndexView, Snapshot
from goldkey.clock import now_kst
from goldkey.config import Config
from goldkey.db.store import Store
from goldkey.kiwoom import KiwoomClient, KiwoomError
from goldkey.kiwoom.realtime import IndexTick, RealtimeClient, Tick
from goldkey.kiwoom.rest import sector_investors, sector_price, trade_value_top, watch_info
from goldkey.logic import badges
from goldkey.logic.session import DailyOnce, Session, session_at
from goldkey.logic.themes import AlertGate, Board, MyThemeRule, Quote, build_board, changes, my_theme_names, resolve

log = logging.getLogger("goldkey.service")

INDEX_NAMES = {"001": "코스피", "101": "코스닥"}

Emit = Callable[[Snapshot], None]
Alert = Callable[[str, str, str], None]          # (제목, 내용, 소리 종류)
RealtimeFactory = Callable[..., RealtimeClient]


def kki_rule(ld) -> str:
    return f"최근 {ld.kki_days}거래일 안 거래대금 {ld.kki_value_krw / 1e8:,.0f}억 이상 +{ld.kki_chg:g}% 이상"


def rank_usable(rows, top: int) -> bool:
    """ka10032 응답을 쓸 수 있는지. 장 전에는 오늘 날짜로 값이 모두 0인 행을 준다(2026-12-07 07:35 실측)."""
    head = [r for r in rows if r.code][:top]
    if not head or sum(r.value_krw or 0 for r in rows) == 0:
        return False
    return any((r.value_krw or 0) > 0 or (r.price or 0) > 0 and (r.change_rate or 0) != 0 for r in head)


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
        self.data_src, self.data_src_day = "rank", None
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
        return Snapshot(
            board=self.board, session=s,
            indices=tuple(self.indices[c] for c in ("001", "101") if c in self.indices),
            flows=tuple(self.flows[m] for m in ("KOSPI", "KOSDAQ") if m in self.flows),
            kki=self.kki, gaps=gaps, updated_at=self.updated_at, realtime=self.rt_status,
            realtime_msg=self.rt_msg, theme_cache_dt=self.store.themes_updated(), notice=self.notice,
            theme_names=self.theme_names, stock_themes=self.stock_themes,
            kki_rule=kki_rule(self.cfg.leader), data_src=self.data_src, data_src_day=self.data_src_day,
            unclassified=tuple(self.unclassified_rows(s.data_day)),
            my_themes=tuple(sorted(my_theme_names(self.rules, self.links))), links=dict(self.links))

    def publish(self) -> None:
        self._emit(self.snapshot())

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
        self.reload_rules()

    def reload_rules(self) -> None:
        self.rules = [MyThemeRule(r["code"], r["theme_name"], r["action"]) for r in self.store.my_themes()]
        self.links = self.store.theme_links()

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
        if s.trading_day and not s.live and self._now().time() < self.cfg.schedule.open:
            # 장 전(09:00 전)에는 ka10032를 쓰지 않는다: 08:00 뒤에는 오늘 날짜 0 값, 08:30 뒤에는 장전 시간외
            # 종가매매로 거래대금만 있고 등락률은 0%가 온다(2026-12-07 실측). 항상 마지막 거래일 일봉 DB로.
            self.load_rank_from_db(replace_after=True)
            return
        rows = await trade_value_top(self.client, max_pages=ld.rank_max_pages, enough=enough)
        if not rank_usable(rows, ld.rank_top):
            if self.session().live:
                log.warning("ka10032 값이 모두 0: 이번 회차 건너뜀")     # 직전 화면 유지, 분류 필요·알림 없음
            else:
                self.load_rank_from_db()
            return
        self.data_src, self.data_src_day = "rank", None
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

    def load_rank_from_db(self, replace_after: bool = False) -> None:
        """장 전·장 마감 모드에서 순위가 빈 값이면 마지막 거래일 일봉 DB로 상위를 만든다.
        분류 필요는 그 일봉 날짜(마지막 거래일)로 쌓고, 알림은 내지 않는다."""
        ld = self.cfg.leader
        day, rows = self.store.top_value_bars(self.session().data_day, ld.rank_top)
        order, fresh = [], {}
        for r in rows:
            prev, close = r["prev"], r["close"]
            rate = round((close / prev - 1) * 100, 2) if prev and close is not None else None
            fresh[r["code"]] = Quote(r["code"], r["name"], close, rate, r["value_krw"], open=r["open"], base_price=prev)
            order.append(r["code"])
        self.quotes, self.order = fresh, order
        self.data_src, self.data_src_day = "db", day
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
        for t in ticks:
            if isinstance(t, IndexTick):
                old = self.indices.get(t.code)
                self.indices[t.code] = IndexView(t.code, INDEX_NAMES.get(t.code, t.code),
                                                 t.value if t.value is not None else (old.value if old else None),
                                                 t.change_rate)
            else:
                q = self.quotes.get(t.code)
                if q is None:
                    continue
                self.quotes[t.code] = replace(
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
        new = build_board(quotes, kinds=self.kinds, stock_themes=self.stock_themes,
                          theme_names=self.theme_names, rules=self.rules, cfg=self.cfg.leader,
                          sectors=self.sectors, links=self.links)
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
        try:
            while not self._stopping:
                await self.step()
                await asyncio.sleep(1.0)
        finally:
            batch_task.cancel()
            await self.stop_realtime()

    async def step(self) -> None:
        s = self.session()
        t = self._mono()
        sc = self.cfg.schedule
        try:
            if s.live:
                if self._rt_task is None:
                    await self._safe(self.poll_indices)
                    await self._safe(self.poll_flows)
                    await self._safe(self.poll_rank)
                    self._last_rank = self._last_flows = t
                    await self.start_realtime()
                    self.publish()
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

    async def _batch_loop(self) -> None:
        while True:
            await asyncio.sleep(self.cfg.schedule.ui_batch_ms / 1000)
            if self._dirty:
                self._dirty = False
                self._rebuild()
                self.publish()

    def stop(self) -> None:
        self._stopping = True
