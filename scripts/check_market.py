"""시장 요약 띠 확인: ka20001(지수)·ka10051(투자자별 순매수) 실제 응답 원문과 해석값. 영웅문과 비교용.

실행: uv run python scripts/check_market.py
2026-12-06 확인: ka20001 지수·등락률은 명세대로 소수('-5241.55', '-5.01').
ka10051 순매수는 억원. 같은 응답의 cur_prc('-524155')·flu_rt('-501')는 ×100 정수라 쓰지 않는다.
"""

from __future__ import annotations

import asyncio

from _common import make_client, setup_logging

from goldkey.kiwoom.rest import sector_investors, sector_price


async def main() -> None:
    setup_logging()
    async with make_client() as c:
        for code in ("001", "101"):
            raw = (await c.call("ka20001", {"mrkt_tp": "0" if code == "001" else "1", "inds_cd": code}))[0]
            q = await sector_price(c, code)  # type: ignore[arg-type]
            print(f"[ka20001 {code}] 원문 cur_prc={raw.get('cur_prc')} flu_rt={raw.get('flu_rt')} "
                  f"trde_prica={raw.get('trde_prica')}(백만원)")
            print(f"   해석 지수 {q.value:,.2f}  등락률 {q.change_rate:+.2f}%  거래대금 {q.value_krw / 1e12:,.2f}조  "
                  f"상승 {q.rising} 하락 {q.falling}")
        for mk in ("KOSPI", "KOSDAQ"):
            f = await sector_investors(c, mk)  # type: ignore[arg-type]
            if f is None:
                print(f"[ka10051 {mk}] 종합 행 없음")
                continue
            eok = lambda v: f"{v / 1e8:+,.0f}억"  # noqa: E731
            print(f"[ka10051 {mk}] 외국인 {eok(f.foreign_krw)}  기관계 {eok(f.inst_krw)}  개인 {eok(f.indiv_krw)}  "
                  f"기타법인 {eok(f.etc_corp_krw)}")
    print("\n영웅문 [0796] 투자자별 매매동향(시장 종합, 금액)과 같은지 비교하세요.")


if __name__ == "__main__":
    asyncio.run(main())
