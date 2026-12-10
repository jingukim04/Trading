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


def reclassify(store: Store, cfg: Config, *, since: date) -> Counter:
    """저장된 공시를 지금 규칙으로 다시 분류(유상증자는 저장된 방식 detail.method). 바뀐 (전 → 후) 수."""
    changed: Counter = Counter()
    for r in store.disclosures(since=since):
        v = mt.classify(r["report_nm"], cfg.material.rules, piic_method=(r.get("detail") or {}).get("method"))
        if (v.category, v.rule, v.correction, v.status, v.periodic) != (
                r["category"], r["rule"] or "", bool(r["correction"]), bool(r["status"]), bool(r["periodic"])):
            store.set_disclosure_class(r["rcept_no"], category=v.category, rule=v.rule, correction=v.correction,
                                       status=v.status, periodic=v.periodic)
            changed[f"{r['category']}→{v.category}"] += 1
    return changed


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
