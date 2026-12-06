"""키움 테마 캐시 확인: 테마 수, 구성종목 수, 종목이 많은 테마 상위 10개, 거래대금 상위 30 중 테마 없는 종목.

실행: uv run python scripts/check_themes.py        (먼저 uv run python -m goldkey job themes)
2026-12-06: 테마 142개, ka90001 2쪽(100+42), ka90002 테마마다 1쪽, 구성종목 897건(639종목), 36초.
"""

from __future__ import annotations

import asyncio

from _common import make_client, setup_logging

from goldkey.config import load_config
from goldkey.db.store import Store
from goldkey.kiwoom.rest import trade_value_top


async def main() -> None:
    setup_logging()
    cfg = load_config()
    with Store(cfg.db_path) as s:
        names = s.theme_names()
        st = s.stock_themes()
        print(f"테마 캐시 {s.themes_updated()}: 테마 {len(names)}개, 테마에 든 종목 {len(st)}개")
        cnt = {}
        for codes in st.values():
            for cd in codes:
                cnt[cd] = cnt.get(cd, 0) + 1
        for cd, n in sorted(cnt.items(), key=lambda x: -x[1])[:10]:
            print(f"  {names.get(cd, cd)}: {n}종목")
        kinds = s.stock_kinds()
        async with make_client() as c:
            rows = await trade_value_top(c, max_pages=3)
        top = [r for r in rows if kinds.get(r.code, "common") == "common"][:30]
        none = [r for r in top if r.code not in st]
        print(f"\n거래대금 상위 보통주 {len(top)}개 중 키움 테마가 없는 종목 {len(none)}개:")
        for r in none[:10]:
            print(f"  {r.code} {r.name} {r.change_rate:+.2f}%")


if __name__ == "__main__":
    asyncio.run(main())
