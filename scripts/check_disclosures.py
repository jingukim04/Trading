"""오늘(또는 --date) 유가·코스닥 공시를 DART에서 받아 분류를 보여 준다. DB는 쓰지 않는다. 키는 출력하지 않는다.

  uv run python scripts/check_disclosures.py [--date YYYYMMDD] [--n 5]

출력: corp_cls별 total_count·쪽 수, 정렬 확인(rcept_no 순서가 아닌 줄 수), 분류별 건수, 분류(규칙)별 예시 n개
(제목·규칙·뷰어 링크). DART 사이트에서 링크를 열어 분류가 맞는지 사람이 확인한다.
"""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter, defaultdict
from datetime import datetime

from _common import setup_logging
from goldkey.clock import now_kst
from goldkey.config import load_config, load_dart_key
from goldkey.dart import DartClient
from goldkey.dart.disclosure import fetch_page, viewer_url
from goldkey.logic import material as mt

CAT = {"good": "호재", "hold": "보류", "bad": "악재", "none": "없음"}


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date")
    ap.add_argument("--n", type=int, default=5)
    args = ap.parse_args()
    setup_logging()
    cfg = load_config()
    day = datetime.strptime(args.date, "%Y%m%d").date() if args.date else now_kst().date()
    rows: list[dict] = []
    async with DartClient(load_dart_key(), cfg.dart) as dart:
        for cls in cfg.material.corp_cls:
            p = await fetch_page(dart, day, day, cls, 1)
            got = list(p.rows)
            for no in range(2, min(p.total_page, cfg.material.max_pages_all) + 1):
                got += (await fetch_page(dart, day, day, cls, no)).rows
            inv = sum(1 for a, b in zip(got, got[1:]) if a["rcept_no"] < b["rcept_no"])
            print(f"{cls}: total_count {p.total_count} · total_page {p.total_page} · 받은 {len(got)}건 · "
                  f"rcept_no 내림차순이 아닌 자리 {inv}곳(0이 아니면 접수번호순 아님)")
            rows += got
        print(f"DART 호출 {dart.request_count}회")
    by_cat: Counter = Counter()
    ex: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for r in rows:
        v = mt.classify(r.get("report_nm", ""), cfg.material.rules)
        by_cat[v.category] += 1
        ex[(v.category, v.rule)].append(r)
    print(f"\n{day} 공시 {len(rows)}건: " + ", ".join(f"{CAT[k]} {by_cat[k]}" for k in ("good", "hold", "bad", "none")))
    for (cat, rule), items in sorted(ex.items(), key=lambda kv: ("good", "hold", "bad", "none").index(kv[0][0])):
        print(f"\n[{CAT[cat]}] {rule or '(규칙 없음)'} — {len(items)}건")
        for r in items[: args.n]:
            print(f"  {r.get('stock_code') or '------'} {r.get('corp_name', '')[:12]:12} "
                  f"{mt.clean_title(r.get('report_nm', ''))[:50]}  {viewer_url(r['rcept_no'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
