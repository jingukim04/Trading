"""주도 테마 옛 규칙(top30)과 새 규칙(theme_wide)을 DB 일봉으로 나란히 본다. 키움 호출 없음, DB는 읽기만.

  uv run python scripts/check_leading.py [--dates 20261208,20261209,20261210] [--cards 12]

일봉: 정규장 종가(close)·전일 종가·거래대금(9/14 뒤 애프터마켓 포함). 평소 거래대금 = 그날 전 20거래일 평균.
거래정지는 지금 종목 목록 상태 기준. 상한가는 등락률 ≥ limit_up_chg(일봉에 상한가 값이 없음).
"""

from __future__ import annotations

import argparse
from dataclasses import replace
from datetime import datetime

from _common import setup_logging
from goldkey.config import load_config
from goldkey.db.store import Store
from goldkey.logic.themes import MyThemeRule, Quote, make_board


def quote(r: dict) -> Quote | None:
    prev, close = r["prev"], r["close"]
    if not prev or close is None:
        return None
    return Quote(r["code"], r["name"], close, round((close / prev - 1) * 100, 2), r["value_krw"], open=r["open"],
                 base_price=prev)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dates", default="20261208,20261209,20261210")
    ap.add_argument("--cards", type=int, default=12)
    args = ap.parse_args()
    setup_logging()
    cfg = load_config()
    with Store.open(cfg) as st:
        kinds = st.stock_kinds()
        stock_themes, names = st.stock_themes(), st.theme_names()
        rules = [MyThemeRule(r["code"], r["theme_name"], r["action"]) for r in st.my_themes()]
        links, sectors = st.theme_links(), st.stock_sectors()
        codes = st.theme_codes()
        halted = st.halted_codes()
        print(f"테마 구성 합집합 {len(codes)}종목 · 거래정지 {len(halted)}")
        for ds in args.dates.split(","):
            day = datetime.strptime(ds.strip(), "%Y%m%d").date()
            dt, top_rows = st.top_value_bars(day, cfg.leader.rank_top * 2)
            if dt != day:
                print(f"\n{day}: 일봉 없음(마지막 {dt})")
                continue
            top = [x for x in (quote(r) for r in top_rows) if x]
            _, rows = st.day_quotes(day, codes)
            tq = {x.code: x for x in (quote(r) for r in rows) if x}
            avg = st.value_avg(list(tq) + [x.code for x in top], day, cfg.leader.avg_value_days)
            common = dict(kinds=kinds, stock_themes=stock_themes, theme_names=names, rules=rules, links=links,
                          avg_value=avg)
            old = make_board(top, tq, cfg=replace(cfg.leader, rule="top30"), sectors=sectors, **common)
            new = make_board(top, tq, cfg=replace(cfg.leader, rule="theme_wide", max_cards=args.cards),
                             halted=halted, **common)
            plain = make_board(top, tq, cfg=replace(cfg.leader, rule="theme_wide", merge_overlap=False, max_cards=999),
                               halted=halted, **common)
            by_name = {c.name: c for c in plain.cards}
            print(f"\n===== {day} =====")
            print(f"[옛 규칙 top30] 주도 {len(old.leading)}개: " + (", ".join(
                f"{c.name}(대장 {c.leader.quote.name} {c.leader.quote.change_rate:+.1f}%, +5% {c.up_strong})"
                for c in old.leading) or "없음"))
            print(f"[새 규칙 theme_wide] 주도 {len(new.leading)}개, 카드 {len(new.cards)}")
            for c in new.cards:
                tag = "주도" if c.is_leading else "    "
                m = f"{c.multiple:.1f}배" if c.multiple is not None else "-"
                lv = " (대장 100억 미만)" if c.leader_low_value else ""
                print(f"  {tag} {c.name[:22]:22} n {c.n:3} · {c.value_sum_krw / 1e8:7,.0f}억 · 평소 {m:>6} · "
                      f"R {c.wrate:+5.1f}% · 상승 {round((c.up_ratio or 0) * 100):3}% · +5% {c.up_strong:2} · "
                      f"상한가 {c.limit_up} · 대장 {c.leader.quote.name} {c.leader.quote.change_rate:+.1f}%{lv}")
                if c.also_moved:
                    print(f"       같이 움직인 테마: {', '.join(c.also_moved)}")
                    for nm in c.also_moved:
                        o = by_name.get(nm)
                        if o:
                            om = f"{o.multiple:.1f}배" if o.multiple is not None else "-"
                            print(f"         · {nm[:20]:20} n {o.n:3} · {o.value_sum_krw / 1e8:7,.0f}억 · 평소 {om:>6} · "
                                  f"R {o.wrate:+5.1f}% · 상승 {round((o.up_ratio or 0) * 100):3}% · +5% {o.up_strong:2}"
                                  f" · {'주도 기준 충족' if o.is_leading else '미달: ' + ' · '.join(o.misses)}")
                if c.misses:
                    print(f"       미달: {' · '.join(c.misses)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
