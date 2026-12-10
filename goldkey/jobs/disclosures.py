"""`job disclosures [--date YYYYMMDD] [--reclassify [--days N]]`: 그날 유가·코스닥 공시 전체 쪽 받기(밤 auto night),
21일 지난 뉴스 지우기. --reclassify는 규칙(config material.rules)을 바꾼 뒤 DART 호출 없이 다시 분류한다.

- 밤 수집분은 seen_src='night'(--date는 'manual'): 앱이 16:00에 닫힌 뒤 16:00~20:30 공시를 남긴다. 알림은 내지 않는다.
- 정기공시(사업·반기·분기보고서, 감사보고서)를 본 종목은 finance_refresh에 넣고, auto night가 job finance --queued로
  그 종목 재무를 다시 받는다.
"""

from __future__ import annotations

import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from goldkey.config import Config
from goldkey.dart.client import DartClient
from goldkey.dart.disclosure import CollectResult, Collector
from goldkey.db.store import Store
from goldkey.logic import material as mt


@dataclass
class DisclosureJobResult:
    day: date | None = None
    collect: CollectResult = field(default_factory=CollectResult)
    total_day: int = 0
    by_category: dict[str, int] = field(default_factory=dict)
    news_purged: int = 0
    calls: int = 0
    seconds: float = 0.0


def purge_news(store: Store, cfg: Config, now: datetime) -> int:
    return store.purge_news((now - timedelta(days=cfg.news.keep_days)).isoformat(timespec="seconds"))


async def run_disclosures(dart: DartClient, store: Store, cfg: Config, *, day: date, src: str,
                          now) -> DisclosureJobResult:
    t0 = time.monotonic()
    res = DisclosureJobResult(day=day)
    col = Collector(dart, store, cfg, now=now)
    res.collect = await col.collect_all(day, day, src)
    rows = store.disclosures(day=day, universe_only=True)
    res.total_day = len(rows)
    res.by_category = dict(Counter(r["category"] for r in rows))
    res.news_purged = purge_news(store, cfg, now())
    res.calls = dart.request_count
    res.seconds = time.monotonic() - t0
    return res


def reclassify(store: Store, cfg: Config, *, since: date, now: datetime | None = None) -> tuple[Counter, Counter]:
    """저장된 공시를 지금 규칙으로 다시 분류(유상증자는 저장된 방식 detail.method). (바뀐 전 → 후 수, alerts 처리 수).

    분류가 바뀐 우리 종목 공시의 alerts:
    - 알림이 이미 나간 것(notified=1)은 그때의 기록이라 그대로 둔다.
    - 안 나간 것은 새 분류로 중요 판정·코멘트를 다시 만든다(none이 되면 지움). 앱 없이 DB로만 만들므로 가격은 전일 종가,
      오늘 등락·같은 테마 종목·주도 여부는 빠진다. 주도센터에 보였는지는 기존 이유로 이어받는다
      ('status' 이유가 있었으면 보이는 종목, 'visible'만 있었으면 상위 30 종목으로 본다).
    - alerts가 없던 공시가 none 아닌 분류가 되면 새로 만든다(알림 없음, 보였는지 모름 → ①④ 없이 ②③만).
    """
    from goldkey.app.materials import DbContext, MaterialService
    from goldkey.clock import now_kst

    now = now or now_kst()
    changed: Counter = Counter()
    alerts: Counter = Counter()
    ctx = None
    svc = None
    uni = {s.code for s in store.universe()}
    for r in store.disclosures(since=since):
        v = mt.classify(r["report_nm"], cfg.material.rules, piic_method=(r.get("detail") or {}).get("method"))
        if (v.category, v.rule, v.correction, v.status, v.periodic) == (
                r["category"], r["rule"] or "", bool(r["correction"]), bool(r["status"]), bool(r["periodic"])):
            continue
        store.set_disclosure_class(r["rcept_no"], category=v.category, rule=v.rule, correction=v.correction,
                                   status=v.status, periodic=v.periodic)
        changed[f"{r['category']}→{v.category}"] += 1
        if r["code"] not in uni:
            continue
        old = store.alert_row(r["rcept_no"])
        if old is not None and old["notified"]:
            alerts["알림 나감 → 그대로"] += 1
            continue
        if v.category == "none":
            if old is not None and store.delete_unnotified_alert(r["rcept_no"]):
                alerts["none이 되어 지움"] += 1
            continue
        if svc is None:
            ctx = DbContext(store, cfg, now.date())
            svc = MaterialService(store, cfg, dart=None, news=None, ctx=ctx, alert=lambda *a: None, now=lambda: now)
        reasons = set(old["reasons"]) if old else set()
        ctx.seen[r["code"]] = ("status" in reasons, "visible" in reasons and "status" not in reasons)
        imp, text = svc.evaluate(r, v, live=False)
        if old is None:
            store.save_alert(r["rcept_no"], r["code"], kind=imp.kind, important=imp.important, reasons=imp.reasons,
                             comment=text, notified=False, muted=False)
            alerts["새로 만듦"] += 1
        elif store.replace_alert(r["rcept_no"], kind=imp.kind, important=imp.important, reasons=imp.reasons,
                                 comment=text):
            alerts["다시 만듦"] += 1
    return changed, alerts


def summary_lines(r: DisclosureJobResult, names: dict[str, str]) -> list[str]:
    c = r.collect
    cat = {"good": "호재", "hold": "보류", "bad": "악재", "none": "없음"}
    out = [f"{r.day} 공시: 새로 저장 {len(c.new)}건(유가·코스닥 전부) · 우리 종목 그날 {r.total_day}건 "
           f"({', '.join(f'{cat.get(k, k)} {v}' for k, v in sorted(r.by_category.items())) or '-'}) · "
           f"상세 {c.details}건 · 쪽 {c.pages} · DART {r.calls}회 · {r.seconds:.0f}초"]
    if c.queued:
        out.append(f"정기공시 → 재무 다시 받기 대기 {len(set(c.queued))}종목: "
                   + ", ".join(f"{x} {names.get(x, '')}".strip() for x in sorted(set(c.queued))[:20]))
    if c.missing:
        out.append(f"쪽 상한 때문에 못 받은 건수: {c.missing} (material.max_pages_all)")
    if c.errors:
        out.append(f"상세 실패 {len(c.errors)}건: " + "; ".join(c.errors[:5]))
    if c.limit_hit:
        out.append(f"멈춤: {c.limit_hit}")
    if r.news_purged:
        out.append(f"21일 지난 뉴스 {r.news_purged}건 삭제")
    return out
