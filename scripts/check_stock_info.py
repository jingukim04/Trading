"""ka10001(주식기본정보) 실제 응답이 명세 표와 맞는지 확인한다. (설계서 7장 7번)

실행:  uv run python scripts/check_stock_info.py               # 005930
       uv run python scripts/check_stock_info.py 000660

명세 응답 예시는 필드 값이 한 칸씩 밀려 있어 믿을 수 없다. 원래 응답을 필드마다 보여 주고,
같은 종목의 ka10095 값과 맞춰 보며 단위(억원·천주 등)를 확인한다.
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from _common import lpad, make_client, setup_logging
from goldkey.config import ConfigError
from goldkey.kiwoom import KiwoomError
from goldkey.kiwoom.parse import to_int
from goldkey.kiwoom.rest import stock_info, watch_info

# 명세 표(kiwoom-spec spec_show ka10001)의 필드 순서·한글명·단위
SPEC = [
    ("stk_cd", "종목코드", ""), ("stk_nm", "종목명", ""), ("setl_mm", "결산월", ""), ("fav", "액면가", "원"),
    ("cap", "자본금", "억원"), ("flo_stk", "상장주식", "천원(오기)"), ("crd_rt", "신용비율", "%"),
    ("oyr_hgst", "연중최고", "원"), ("oyr_lwst", "연중최저", "원"), ("mac", "시가총액", "억원"),
    ("mac_wght", "시가총액비중", ""), ("for_exh_rt", "외인소진률", "%"), ("repl_pric", "대용가", "원"),
    ("per", "PER", ""), ("eps", "EPS", ""), ("roe", "ROE", ""), ("pbr", "PBR", ""), ("ev", "EV", ""),
    ("bps", "BPS", ""), ("sale_amt", "매출액", "억원"), ("bus_pro", "영업이익", "억원"),
    ("cup_nga", "당기순이익", "억원"), ("250hgst", "250최고", "원"), ("250lwst", "250최저", "원"),
    ("high_pric", "고가", "원"), ("open_pric", "시가", "원"), ("low_pric", "저가", "원"),
    ("upl_pric", "상한가", "원"), ("lst_pric", "하한가", "원"), ("base_pric", "기준가", "원"),
    ("exp_cntr_pric", "예상체결가", ""), ("exp_cntr_qty", "예상체결수량", ""),
    ("250hgst_pric_dt", "250최고가일", "YYYYMMDD"), ("250hgst_pric_pre_rt", "250최고가대비율", "%"),
    ("250lwst_pric_dt", "250최저가일", "YYYYMMDD"), ("250lwst_pric_pre_rt", "250최저가대비율", "%"),
    ("cur_prc", "현재가", "원"), ("pre_sig", "대비기호", "1~5"), ("pred_pre", "전일대비", "원"),
    ("flu_rt", "등락율", "%"), ("trde_qty", "거래량", "주"), ("trde_pre", "거래대비", "%"),
    ("fav_unit", "액면가단위", ""), ("dstr_stk", "유통주식", "주(명세)"), ("dstr_rt", "유통비율", "%"),
]


def check(label: str, ok: bool, detail: str) -> None:
    print(f"  [{'맞음' if ok else '확인'}] {label}: {detail}")


async def main(code: str) -> int:
    async with make_client() as client:
        raw = (await client.call("ka10001", {"stk_cd": client.stock_code(code)}))[0]
        info = await stock_info(client, code)
        w = (await watch_info(client, [code]) or [None])[0]
        w_page = (await client.call("ka10095", {"stk_cd": client.stock_code(code)}))[0]
        w_raw = (w_page.get("atn_stk_infr") or [{}])[0]

    print(f"\n[ka10001 원래 응답] {code}  거래소 구분 {client.exchange}")
    print(f"  {lpad('필드', 20)}  {lpad('한글명', 16)}  {lpad('명세 단위', 10)}  값")
    for key, name, unit in SPEC:
        print(f"  {lpad(key, 20)}  {lpad(name, 16)}  {lpad(unit, 10)}  {raw.get(key, '(없음)')!r}")
    extra = sorted(set(raw) - {k for k, _, _ in SPEC} - {"return_code", "return_msg"})
    if extra:
        print(f"  명세 표에 없는 필드: {', '.join(extra)}")

    print("\n[맞춰 보기] (ka10095 같은 종목 값과 비교)")
    if w is None:
        print("  ka10095 응답 없음")
        return 0
    check("현재가", info.price == w.price, f"ka10001 {info.price} / ka10095 {w.price}")
    check("기준가(전일 종가)", info.base_price == w.base_price, f"{info.base_price} / {w.base_price}")
    check("고가·저가", (info.high, info.low) == (w.high, w.low), f"{info.high},{info.low} / {w.high},{w.low}")
    check("상한가·하한가", (info.upper_limit, info.lower_limit) == (w.upper_limit, w.lower_limit),
          f"{info.upper_limit},{info.lower_limit} / {w.upper_limit},{w.lower_limit}")
    check("거래량", info.volume == w.volume, f"{info.volume} / {w.volume}")

    stkcnt = to_int(w_raw.get("stkcnt"))  # ka10095 주식수(명세 1주, 실제 천주)
    w_mac = to_int(w_raw.get("mac"))      # ka10095 시가총액(억원)
    w_cap = to_int(w_raw.get("cap"))      # ka10095 자본금(억원)
    if info.listed_shares and info.price and info.market_cap_krw:
        # 상장주식을 천주로 읽었을 때 주식수×현재가가 시가총액(억원)과 맞아야 한다
        est = info.listed_shares * info.price / 100_000_000
        resp = info.market_cap_krw / 100_000_000
        check("상장주식 천주 단위(주식수×현재가 ≈ 시가총액)", abs(est - resp) / resp < 0.02,
              f"계산 {est:,.0f}억 / 응답 {resp:,.0f}억 (flo_stk {raw.get('flo_stk')!r} × 1,000주)")
    if stkcnt and info.listed_shares:
        check("ka10095 주식수(stkcnt)도 천주", stkcnt * 1000 == info.listed_shares,
              f"stkcnt {stkcnt:,} × 1,000 = {stkcnt * 1000:,}주 / ka10001 {info.listed_shares:,}주")
    if w_mac is not None and info.market_cap_krw is not None:
        check("시가총액(mac, 억원)", info.market_cap_krw == w_mac * 100_000_000,
              f"ka10001 {info.market_cap_krw // 100_000_000:,}억 / ka10095 {w_mac:,}억")
    if w_cap is not None and info.capital_krw is not None:
        check("자본금(cap, 억원)", info.capital_krw == w_cap * 100_000_000,
              f"ka10001 {info.capital_krw // 100_000_000:,}억 / ka10095 {w_cap:,}억")
    check("250최고가일 형식", info.high_250_date is not None, f"{raw.get('250hgst_pric_dt')!r} → {info.high_250_date}")
    check("재무(억원)", info.revenue_krw is not None and info.op_income_krw is not None,
          f"매출 {raw.get('sale_amt')!r}, 영업이익 {raw.get('bus_pro')!r}, 순이익 {raw.get('cup_nga')!r} "
          "(영웅문 기업정보의 최근 연간 값과 비교)")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("code", nargs="?", default="005930")
    args = parser.parse_args()
    setup_logging()
    try:
        sys.exit(asyncio.run(main(args.code)))
    except (ConfigError, KiwoomError) as exc:
        print(f"실패: {exc}", file=sys.stderr)
        sys.exit(1)
