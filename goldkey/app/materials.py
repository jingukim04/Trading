"""재료 수집·판정(앱 작업 스레드 안, Qt 없음). MarketService.run()이 별도 asyncio 작업으로 돌린다.

- DART: 시작 때 직전 거래일~오늘 전체(src=startup) → 이후 material.poll_sec(60초)마다 오늘 새 공시(src=live).
- 시작 때 주도센터 문맥(순위·테마)이 준비되면 재료 기간(전 거래일 15:30 이후) 우리 종목 공시 중 alerts가 없는 것
  (밤 job disclosures·시작 수집이 먼저 저장한 것)에 중요 판정·코멘트를 만들고, 개별 알림 대신 중요 공시 요약 알림 1번
  ("장 마감 뒤 중요 공시 N건: …", 소리 1번, alert.hours 안일 때). 화면은 공시 피드를 '장 마감 뒤·중요만'으로 연다.
- 새 공시(우리 종목, none 제외)마다 중요 공시 판정 + 자동 코멘트 → alerts 표. 중요하고 알림 조건이 맞으면 alert 콜백.
- 네이버: news.poll_min(5분)마다 주도센터에 보이는 종목(대장주 + 주도 테마 구성, 상한 max_targets),
  종목·테마를 누르면 그 종목들(종목별 cache_min 안에는 다시 안 부름).
- 키가 없으면 그 기능만 꺼지고 상태줄에 '키 없음'.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Protocol

from goldkey.config import Config
from goldkey.dart.client import DartClient, DartError, DartLimitReached
from goldkey.dart.disclosure import Collector
from goldkey.db.store import Store
from goldkey.logic import comment as cm
from goldkey.logic import material as mt
from goldkey.logic.session import previous_trading_day
from goldkey.news.naver import NaverError, NaverNews, NaverStopped, fetch_for

log = logging.getLogger("goldkey.materials")

KIND_TEXT = {"good": "호재", "hold": "보류", "bad": "악재", "status": "상태"}
SEVERITY = ("status", "bad", "hold", "good")          # 요약 알림 소리: 가장 무거운 종류
OVERNIGHT_PREFIX = "disc_overnight_"                  # 요약 알림 소리 종류 앞붙이(화면이 피드를 엶)
SUMMARY_MAX = 5
CONTEXT_WAIT_SEC = 180                               # 시작 때 주도센터 문맥(첫 순위)을 기다리는 최대 시간


@dataclass(frozen=True)
class StockContext:
    """주도센터가 아는 종목 사정(코멘트·중요 판정용)."""
    name: str = ""
    price: int | None = None
    change_rate: float | None = None
    value_krw: int | None = None
    visible: bool = False                   # 대장주 또는 주도 테마 구성
    top: bool = False                       # 거래대금 상위 30
    theme: str | None = None
    theme_leading: bool | None = False      # None = 모름(DbContext)
    is_leader: bool = False
    peers: tuple[cm.Peer, ...] = ()
    fin_fail: str | None = None
    kki: str | None = None
    high: str | None = None
    golden_cross: bool = False


class ContextSource(Protocol):
    def material_context(self, code: str) -> StockContext: ...
    def visible_codes(self) -> list[str]: ...
    # 있으면: 주도센터 문맥(순위·테마)이 준비됐는지. 없으면 바로 준비된 것으로 본다.
    # def context_ready(self) -> bool: ...


Alert = Callable[[str, str, str], None]      # (제목, 내용, 소리 종류 disc_good·disc_hold·disc_bad·disc_status)


class MaterialService:
    def __init__(self, store: Store, cfg: Config, *, dart: DartClient | None, news: NaverNews | None,
                 ctx: ContextSource, alert: Alert, now: Callable[[], datetime],
                 changed: Callable[[], None] = lambda: None) -> None:
        self.store, self.cfg, self.dart, self.news = store, cfg, dart, news
        self.ctx, self._alert, self._now, self._changed = ctx, alert, now, changed
        self.collector = Collector(dart, store, cfg, now=now) if dart else None
        self.version = 0
        self.disc_status = "공시: 키 없음" if dart is None else "공시: 준비 중"
        self.news_status = "뉴스: 키 없음" if news is None else "뉴스: 대기"
        self.muted = False
        self._news_at: dict[str, datetime] = {}
        self._news_wanted: list[str] = []
        self._reaction_cache: dict[tuple[str, str, date], mt.Reaction] = {}
        self._stopping = False
        self.marks: dict[str, mt.MaterialMark] = {}

    # ------------------------------------------------------------ 상태
    def bump(self) -> None:
        self.version += 1
        self.refresh_marks()
        self._changed()

    def refresh_marks(self) -> None:
        now = self._now()
        start = mt.period_start(now, self.cfg.schedule.close, self.cfg.market.holidays)
        rows = self.store.disclosures(since=start.date(), universe_only=True)
        discs = [disc_from_row(r) for r in rows]
        counts = self.store.news_counts(start.isoformat(timespec="seconds")) if self.cfg.material.use_news else {}
        self.marks = mt.judge_all(discs, start, now, news_counts=counts, use_news=self.cfg.material.use_news)

    # ------------------------------------------------------------ 공시
    async def startup(self) -> None:
        purge = self.store.purge_news((self._now() - timedelta(days=self.cfg.news.keep_days)).isoformat())
        if purge:
            log.info("21일 지난 뉴스 %d건 삭제", purge)
        if self.collector is not None:
            today = self._now().date()
            bgn = previous_trading_day(today, self.cfg.market.holidays)
            try:
                res = await self.collector.collect_all(bgn, today, "startup")
                self._set_disc_status(res, prefix="시작 때 수집")
            except DartError as exc:
                log.warning("공시 시작 수집 실패: %s", exc)
                self.disc_status = f"공시: 오류({type(exc).__name__}), 다음 주기에 다시"
        await self._wait_context()
        created = self.fill_missing_alerts()
        self.summarize(created)
        self.bump()

    async def _wait_context(self) -> None:
        ready = getattr(self.ctx, "context_ready", None)
        if ready is None:
            return
        loop = asyncio.get_running_loop()
        end = loop.time() + CONTEXT_WAIT_SEC
        while not ready() and loop.time() < end and not self._stopping:
            await asyncio.sleep(1.0)
        if not ready():
            log.warning("주도센터 문맥이 %d초 안에 준비되지 않아 그대로 중요 판정", CONTEXT_WAIT_SEC)

    def fill_missing_alerts(self) -> list[tuple[dict, mt.Importance]]:
        """재료 기간 우리 종목 공시(none 제외) 중 alerts가 없는 것에 중요 판정·코멘트(알림 없음). 만든 (줄, 판정)."""
        now = self._now()
        start = mt.period_start(now, self.cfg.schedule.close, self.cfg.market.holidays)
        out = []
        for r in sorted(self.store.disclosures(since=start.date(), universe_only=True), key=lambda x: x["first_seen_at"]):
            if r["category"] == "none" or r.get("alert_kind") is not None:
                continue
            if not mt.in_period(disc_from_row(r), start, now):
                continue
            v = mt.classify(r["report_nm"], self.cfg.material.rules, piic_method=(r.get("detail") or {}).get("method"))
            if v.category == "none":
                continue
            try:
                imp, text = self.evaluate(r, v, live=False)
            except Exception:
                log.exception("코멘트 계산 실패 %s", r["rcept_no"])
                continue
            if self.store.save_alert(r["rcept_no"], r["code"], kind=imp.kind, important=imp.important,
                                     reasons=imp.reasons, comment=text, notified=False, muted=self.muted):
                out.append((r, imp))
        return out

    def summarize(self, created: list[tuple[dict, mt.Importance]]) -> bool:
        """시작 때 새로 판정한 공시 중 중요한 것이 있으면 요약 알림 1번(소리 1번). 낸 것은 notified=1."""
        imp_rows = [(r, i) for r, i in created if i.important]
        a = self.cfg.alert
        now = self._now()
        if not imp_rows or not a.enabled or not (a.start <= now.time() < a.end):
            return False
        imp_rows.sort(key=lambda ri: (SEVERITY.index(ri[1].kind) if ri[1].kind in SEVERITY else 9,
                                      ri[0]["first_seen_at"]))
        kind = imp_rows[0][1].kind
        shown = [f"{r.get('corp_name') or r['code']} {mt.clean_title(r['report_nm'])}" for r, _ in imp_rows[:SUMMARY_MAX]]
        more = f" 외 {len(imp_rows) - SUMMARY_MAX}건" if len(imp_rows) > SUMMARY_MAX else ""
        self._alert(f"장 마감 뒤 중요 공시 {len(imp_rows)}건", ", ".join(shown) + more, OVERNIGHT_PREFIX + kind)
        self.store.mark_alerts_notified([r["rcept_no"] for r, _ in imp_rows])
        return True

    async def poll_disclosures(self) -> None:
        if self.collector is None:
            return
        try:
            res = await self.collector.collect_live(self._now().date())
        except DartError as exc:
            log.warning("공시 조회 실패: %s", exc)
            self.disc_status = f"공시: 오류, 다음 주기에 다시 ({self._now():%H:%M})"
            return
        self.process(res.new, live=True)
        self._set_disc_status(res)
        if res.new:
            self.bump()

    def _set_disc_status(self, res, prefix: str = "") -> None:
        if res.limit_hit:
            self.disc_status = "공시: 오늘 DART 호출 멈춤선 — 멈춤"
            return
        miss = f" · 못 받은 {sum(res.missing.values())}건" if res.missing else ""
        self.disc_status = f"공시 {self._now():%H:%M}" + (f" ({prefix} {len(res.new)}건)" if prefix else "") + miss

    def process(self, rows: list[dict], *, live: bool) -> list[str]:
        """새 공시(우리 종목, none 제외) → 중요 판정·코멘트 → alerts. 알림을 낸 rcept_no 목록."""
        uni = self.collector.universe() if self.collector else {s.code for s in self.store.universe()}
        notified = []
        for r in rows:
            v: mt.Verdict = r.get("_verdict") or mt.classify(r["report_nm"], self.cfg.material.rules)
            if r["code"] not in uni or v.category == "none" or self.store.has_alert(r["rcept_no"]):
                continue
            try:
                imp, text = self.evaluate(r, v, live=live)
            except Exception:                       # 코멘트 계산 실패로 수집이 멈추면 안 된다
                log.exception("코멘트 계산 실패 %s", r["rcept_no"])
                continue
            first = self.store.save_alert(r["rcept_no"], r["code"], kind=imp.kind, important=imp.important,
                                          reasons=imp.reasons, comment=text, notified=imp.notify, muted=self.muted)
            if first and imp.notify:
                name = r.get("corp_name") or r["code"]
                title = f"[{KIND_TEXT.get(imp.kind, imp.kind)}] {name}"
                body = mt.clean_title(r["report_nm"]) + ("\n" + "\n".join(text.split("\n")[:2]) if text else "")
                self._alert(title, body, "disc_" + imp.kind)
                notified.append(r["rcept_no"])
        return notified

    def evaluate(self, r: dict, v: mt.Verdict, *, live: bool) -> tuple[mt.Importance, str]:
        c = self.ctx.material_context(r["code"])
        detail = r.get("detail") or {}
        if "error" in detail:
            detail = {}
        st = self.store.stock(r["code"])
        price = c.price
        if price is None:
            cs = self.store.chart_stats(r["code"])
            price = cs.prev_close if cs else None
        mcap = st.list_count * price if st and st.list_count and price else None
        size = size_facts(v.detail, detail, mcap)
        a = self.cfg.alert
        imp = mt.importance(v, visible=c.visible, top=c.top, size=size, contract_sales_pct=a.contract_sales_pct,
                            dilution_mcap_pct=a.dilution_mcap_pct, live=live, now=self._now(),
                            hours=(a.start, a.end), enabled=a.enabled)
        bucket = mt.size_bucket(size, self.cfg.comment.size_edges)
        facts = cm.CommentFacts(detail_kind=v.detail, detail=detail, mcap=mcap, theme=c.theme,
                                theme_leading=c.theme_leading, is_leader=c.is_leader, peers=c.peers,
                                fin_fail=c.fin_fail, kki=c.kki, high=c.high, golden_cross=c.golden_cross,
                                change_rate=c.change_rate, value_krw=c.value_krw, rule=v.rule, bucket=bucket,
                                reaction=self.reaction(v.rule, bucket, date.fromisoformat(r["rcept_dt"])))
        return imp, "\n".join(cm.build(facts, self.cfg.comment.templates))

    def reaction(self, rule: str, bucket: str, before: date) -> mt.Reaction:
        """같은 규칙(·크기 구간) 지난 공시 뒤 다음 날 반응. 과거 공시 채우기는 다음 단계라 지금은 대개 '자료 없음'."""
        key = (rule, bucket, before)
        if key not in self._reaction_cache:
            events = self.store.rule_events(rule, before)
            if bucket:
                events = [e for e in events if mt.size_bucket(size_facts_from_detail(e["detail"]),
                                                              self.cfg.comment.size_edges) == bucket]
            bars = {c: self.store.daily(c) for c in {e["code"] for e in events}}
            self._reaction_cache[key] = mt.past_reaction([(e["code"], e["rcept_dt"]) for e in events], bars,
                                                         min_n=self.cfg.comment.past_min_n)
        return self._reaction_cache[key]

    # ------------------------------------------------------------ 뉴스
    def request_news(self, codes: list[str]) -> None:
        """화면에서 종목·테마를 눌렀을 때(작업 스레드 루프에서 부름)."""
        self._news_wanted = list(dict.fromkeys(codes + self._news_wanted))

    async def poll_news(self, codes: list[str]) -> int:
        if self.news is None:
            return 0
        if self.news.stopped:
            self.news_status = f"뉴스: 오늘 멈춤 — {self.news.stopped_why}"
            return 0
        now = self._now()
        fresh = timedelta(minutes=self.cfg.news.cache_min)
        names = {s.code: s.name for s in (self.store.stock(c) for c in codes) if s}
        added = 0
        for code in codes:
            if code not in names or now - self._news_at.get(code, datetime.min.replace(tzinfo=now.tzinfo)) < fresh:
                continue
            self._news_at[code] = now
            try:
                added += await fetch_for(self.news, self.store, code, names[code])
            except NaverStopped:
                break
            except NaverError as exc:
                log.warning("뉴스 실패 %s: %s", code, exc)
        used = self.store.api_usage(now.date(), "naver")
        self.news_status = (f"뉴스: 오늘 멈춤 — {self.news.stopped_why}" if self.news.stopped
                            else f"뉴스 {now:%H:%M} · 오늘 {used:,}회")
        if added:
            self.bump()
        else:
            self._changed()
        return added

    # ------------------------------------------------------------ 루프
    async def run(self) -> None:
        await self._safe(self.startup())
        last_disc = last_news = -1e9
        loop = asyncio.get_running_loop()
        while not self._stopping:
            t = loop.time()
            if self._news_wanted:
                wanted, self._news_wanted = self._news_wanted, []
                await self._safe(self.poll_news(wanted))
            if t - last_disc >= self.cfg.material.poll_sec:
                last_disc = t
                await self._safe(self.poll_disclosures())
            if t - last_news >= self.cfg.news.poll_min * 60:
                last_news = t
                await self._safe(self.poll_news(self.ctx.visible_codes()[: self.cfg.news.max_targets]))
            await asyncio.sleep(1.0)

    async def _safe(self, coro) -> None:
        try:
            await coro
        except asyncio.CancelledError:
            raise
        except DartLimitReached as exc:
            self.disc_status = f"공시: 멈춤 — {exc}"
        except Exception:
            log.exception("재료 작업 오류(다음 주기에 다시)")

    def stop(self) -> None:
        self._stopping = True


def chart_state(store: Store, cfg: Config, code: str, price: int | None, today: date) -> tuple[str | None, bool]:
    """(장기 신고가 표시, 골든크로스) — chart_stats로. 가격이 없으면 전일 종가."""
    from goldkey.logic import golden_cross, highs

    stats = store.chart_stats(code)
    if stats is None:
        return None, False
    p = price or stats.prev_close
    tb = cfg.three_beat
    high_txt, gc = None, False
    if p and stats.m2:
        st = highs.evaluate(p, highs.M2(stats.m2, stats.m2_dt, stats.m2_days), store.ladder(code), today,
                            tb.near_ratio, history_days=stats.hist_days, min_history_days=tb.min_history_days,
                            recent_break=stats.recent_break())
        high_txt = st.label if st.passed else None
    if p and stats.gc_sum_short is not None and stats.gc_sum_long is not None:
        prep = golden_cross.CrossPrep(tb.gc_short, tb.gc_long, stats.gc_sum_short, stats.gc_sum_long,
                                      bool(stats.gc_prev_below), stats.gc_recent_dt, stats.calc_dt)
        gc = golden_cross.passes(prep, p)
    return high_txt, gc


def theme_label(code: str, cfg: Config, *, stock_themes, theme_names, rules, links, sectors) -> str | None:
    """주도센터 카드 밖 종목의 테마 이름(내 테마 → 연결 → 키움 → 업종, 앞 2개)."""
    from goldkey.logic.themes import key_name, resolve

    keys = resolve(code, stock_themes.get(code, []), theme_names, rules, links=links,
                   theme_source=cfg.leader.theme_source, sector=sectors.get(code) or None,
                   sector_cards=cfg.leader.sector_cards)[0]
    return ", ".join(key_name(k, theme_names) for k in keys[:2]) or None


class DbContext:
    """앱 없이(job disclosures --reclassify) DB만으로 만드는 종목 사정. 시세·주도센터는 없으므로 가격은 전일 종가,
    오늘 등락·같은 테마 종목·주도 여부는 비우고, 보였는지(visible·top)는 부르는 쪽이 정한다(기존 alerts 이유)."""

    def __init__(self, store: Store, cfg: Config, today: date) -> None:
        from goldkey.logic.themes import MyThemeRule

        self.store, self.cfg, self.today = store, cfg, today
        self.stock_themes, self.theme_names = store.stock_themes(), store.theme_names()
        self.rules = [MyThemeRule(r["code"], r["theme_name"], r["action"]) for r in store.my_themes()]
        self.links, self.sectors = store.theme_links(), store.stock_sectors()
        self.kki, self.fin_fail = store.kki_map(), store.finance_fail_texts()
        self.seen: dict[str, tuple[bool, bool]] = {}          # code → (visible, top)

    def visible_codes(self) -> list[str]:
        return []

    def material_context(self, code: str) -> StockContext:
        visible, top = self.seen.get(code, (False, False))
        st = self.store.stock(code)
        high_txt, gc = chart_state(self.store, self.cfg, code, None, self.today)
        kd = self.kki.get(code)
        return StockContext(name=st.name if st else code, visible=visible, top=top,
                            theme=theme_label(code, self.cfg, stock_themes=self.stock_themes,
                                              theme_names=self.theme_names, rules=self.rules, links=self.links,
                                              sectors=self.sectors),
                            theme_leading=None, fin_fail=self.fin_fail.get(code), kki=f"{kd:%Y-%m-%d}" if kd else None,
                            high=high_txt, golden_cross=gc)


def size_facts(kind: str, d: dict, mcap: int | None) -> mt.SizeFacts:
    if kind == "contract":
        return mt.SizeFacts(contract_amount=d.get("amount"), recent_sales=d.get("recent_sales"),
                            sales_pct=d.get("sales_pct"))
    if kind == "piic":           # 신주 수 / 증자 전 주식총수 = 현재가 기준 시가총액 대비 비율
        return mt.SizeFacts(mcap=mcap, mcap_pct=d.get("ratio_pct"))
    if kind in ("cb", "bw", "tsstk"):
        amt = d.get("amount")
        return mt.SizeFacts(issue_amount=amt, mcap=mcap, mcap_pct=mt.pct(amt, mcap))
    return mt.SizeFacts(mcap=mcap)


def size_facts_from_detail(d: dict) -> mt.SizeFacts:
    return mt.SizeFacts(sales_pct=d.get("sales_pct"), mcap_pct=d.get("ratio_pct") or d.get("shares_pct"))


def disc_from_row(r: dict) -> mt.Disc:
    seen = datetime.fromisoformat(r["first_seen_at"])
    at, est = mt.event_time(seen, date.fromisoformat(r["rcept_dt"]), r["seen_src"])
    return mt.Disc(r["rcept_no"], r["code"], r.get("corp_name") or "", mt.clean_title(r["report_nm"]),
                   date.fromisoformat(r["rcept_dt"]), at, est, r["category"], r.get("rule") or "",
                   bool(r.get("correction")), bool(r.get("status")))
