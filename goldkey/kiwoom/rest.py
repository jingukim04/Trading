"""API별 조회 함수. 입력값·응답 필드·단위는 kiwoom-spec MCP(spec_show)로 확인했다.

돌려주는 값은 모두 숫자로 바꾼다.
- 가격(현재가·시가·고가·저가·호가)은 부호를 버린 원 단위 정수
- 전일대비·순매수처럼 부호가 의미 있는 값은 부호 유지
- 등락률·수익률은 % 실수
- 거래대금 등 금액은 원 단위 정수(백만원·억원을 원으로 바꿈)
- 종목코드는 거래소 접미사(_AL, _NX)를 뗀 6자리
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from collections.abc import Callable
from typing import Any, Literal

from goldkey.kiwoom.client import KiwoomClient
from goldkey.kiwoom.parse import (
    base_code,
    hundred_million_to_won,
    thousand_to_unit,
    million_to_won,
    price,
    text,
    to_float,
    to_int,
)


def _records(pages: list[dict[str, Any]], key: str, fields: tuple[str, ...]) -> list[dict[str, Any]]:
    """쪽들에서 목록 필드를 모은다. 목록 원소가 배열로 오는 경우 필드 순서대로 짝짓는다."""
    out: list[dict[str, Any]] = []
    for page in pages:
        items = page.get(key) or []
        if not isinstance(items, list):
            continue
        for item in items:
            if isinstance(item, dict):
                out.append(item)
            elif isinstance(item, (list, tuple)):
                out.append(dict(zip(fields, item)))
    return out


def _yyyymmdd(d: date | str) -> str:
    if isinstance(d, date):
        return d.strftime("%Y%m%d")
    s = str(d).replace("-", "")
    if len(s) != 8 or not s.isdigit():
        raise ValueError(f"날짜는 YYYYMMDD: {d!r}")
    return s


def _to_date(s: object) -> date | None:
    t = text(s)
    if len(t) != 8 or not t.isdigit():
        return None
    return date(int(t[:4]), int(t[4:6]), int(t[6:]))


# ---------------------------------------------------------------- ka10032 거래대금상위
@dataclass(frozen=True)
class RankRow:
    rank: int | None
    prev_rank: int | None
    code: str
    name: str
    price: int | None          # 현재가(원)
    change: int | None         # 전일대비(원, 부호 유지)
    change_sign: str           # 1 상한가, 2 상승, 3 보합, 4 하한가, 5 하락
    change_rate: float | None  # 등락률(%)
    volume: int | None         # 현재거래량(주)
    prev_volume: int | None    # 전일거래량(주)
    value_krw: int | None      # 거래대금(원) ← 명세 단위 백만원
    ask: int | None            # 매도호가(원)
    bid: int | None            # 매수호가(원)


_KA10032_FIELDS = ("stk_cd", "now_rank", "pred_rank", "stk_nm", "cur_prc", "pred_pre_sig", "pred_pre",
                   "flu_rt", "sel_bid", "buy_bid", "now_trde_qty", "pred_trde_qty", "trde_prica")


async def trade_value_top(
    client: KiwoomClient,
    *,
    market: Literal["000", "001", "101"] = "000",
    include_managed: bool = False,
    max_pages: int = 1,
    enough: Callable[[list[str]], bool] | None = None,
) -> list[RankRow]:
    """거래대금상위요청(ka10032). market: 000 전체, 001 코스피, 101 코스닥.

    enough: 지금까지 받은 종목코드 목록을 보고 True면 연속조회를 멈춘다(예: 보통주 30개가 찼을 때).
    """
    body = {
        "mrkt_tp": market,
        "mang_stk_incls": "1" if include_managed else "0",
        "stex_tp": client.stex_tp,
    }
    seen: list[str] = []

    def stop(page: dict[str, Any]) -> bool:
        seen.extend(base_code(r.get("stk_cd")) for r in page.get("trde_prica_upper") or [])
        return enough is not None and enough(seen)

    pages = await client.call("ka10032", body, max_pages=max_pages, stop=stop if enough else None)
    return [
        RankRow(
            rank=to_int(r.get("now_rank")),
            prev_rank=to_int(r.get("pred_rank")),
            code=base_code(r.get("stk_cd")),
            name=text(r.get("stk_nm")),
            price=price(r.get("cur_prc")),
            change=to_int(r.get("pred_pre")),
            change_sign=text(r.get("pred_pre_sig")),
            change_rate=to_float(r.get("flu_rt")),
            volume=to_int(r.get("now_trde_qty")),
            prev_volume=to_int(r.get("pred_trde_qty")),
            value_krw=million_to_won(r.get("trde_prica")),
            ask=price(r.get("sel_bid")),
            bid=price(r.get("buy_bid")),
        )
        for r in _records(pages, "trde_prica_upper", _KA10032_FIELDS)
    ]


# ---------------------------------------------------------------- ka90001 테마그룹별
@dataclass(frozen=True)
class ThemeGroup:
    theme_cd: str
    name: str
    stock_count: int | None
    change_sign: str
    change_rate: float | None    # 등락율(%)
    rising_count: int | None
    falling_count: int | None
    period_return: float | None  # 기간수익률(%), date_tp 일 기준
    main_stock: str              # 주요종목(종목명)


_KA90001_FIELDS = ("thema_grp_cd", "thema_nm", "stk_num", "flu_sig", "flu_rt", "rising_stk_num",
                   "fall_stk_num", "dt_prft_rt", "main_stk")


async def theme_groups(
    client: KiwoomClient,
    *,
    query_type: Literal["0", "1", "2"] = "0",
    days: int = 1,
    sort: Literal["1", "2", "3", "4"] = "3",
    theme_name: str = "",
    stock_code: str = "",
    max_pages: int | None = None,
) -> list[ThemeGroup]:
    """테마그룹별요청(ka90001).

    query_type: 0 전체, 1 테마검색(theme_name), 2 종목검색(stock_code)
    days: date_tp, n일 전(1~99) 기간수익률 기준
    sort: flu_pl_amt_tp, 1 상위기간수익률, 2 하위기간수익률, 3 상위등락률, 4 하위등락률
    """
    if not 1 <= days <= 99:
        raise ValueError("days는 1~99")
    body = {
        "qry_tp": query_type,
        "stk_cd": client.stock_code(stock_code) if stock_code else "",
        "date_tp": str(days),
        "thema_nm": theme_name,
        "flu_pl_amt_tp": sort,
        "stex_tp": client.stex_tp,
    }
    pages = await client.call("ka90001", body, max_pages=max_pages or client.default_max_pages)
    return [
        ThemeGroup(
            theme_cd=text(r.get("thema_grp_cd")),
            name=text(r.get("thema_nm")),
            stock_count=to_int(r.get("stk_num")),
            change_sign=text(r.get("flu_sig")),
            change_rate=to_float(r.get("flu_rt")),
            rising_count=to_int(r.get("rising_stk_num")),
            falling_count=to_int(r.get("fall_stk_num")),
            period_return=to_float(r.get("dt_prft_rt")),
            main_stock=text(r.get("main_stk")),
        )
        for r in _records(pages, "thema_grp", _KA90001_FIELDS)
    ]


# ---------------------------------------------------------------- ka90002 테마구성종목
@dataclass(frozen=True)
class ThemeMember:
    code: str
    name: str
    price: int | None
    change: int | None
    change_sign: str
    change_rate: float | None
    volume: int | None           # 누적거래량(주)
    ask: int | None
    ask_qty: int | None
    bid: int | None
    bid_qty: int | None
    period_return: float | None  # 기간수익률n(%)


@dataclass(frozen=True)
class ThemeDetail:
    theme_cd: str
    change_rate: float | None    # 테마 등락률(%)
    period_return: float | None  # 테마 기간수익률(%)
    members: list[ThemeMember]


_KA90002_FIELDS = ("stk_cd", "stk_nm", "cur_prc", "flu_sig", "pred_pre", "flu_rt", "acc_trde_qty",
                   "sel_bid", "sel_req", "buy_bid", "buy_req", "dt_prft_rt_n")


async def theme_members(
    client: KiwoomClient,
    theme_cd: str,
    *,
    days: int | None = None,
    max_pages: int | None = None,
) -> ThemeDetail:
    """테마구성종목요청(ka90002). days(date_tp)는 선택 입력(1~99)."""
    if not theme_cd:
        raise ValueError("theme_cd 필수")
    body: dict[str, str] = {"thema_grp_cd": theme_cd, "stex_tp": client.stex_tp}
    if days is not None:
        if not 1 <= days <= 99:
            raise ValueError("days는 1~99")
        body["date_tp"] = str(days)
    pages = await client.call("ka90002", body, max_pages=max_pages or client.default_max_pages)
    first = pages[0] if pages else {}
    members = [
        ThemeMember(
            code=base_code(r.get("stk_cd")),
            name=text(r.get("stk_nm")),
            price=price(r.get("cur_prc")),
            change=to_int(r.get("pred_pre")),
            change_sign=text(r.get("flu_sig")),
            change_rate=to_float(r.get("flu_rt")),
            volume=to_int(r.get("acc_trde_qty")),
            ask=price(r.get("sel_bid")),
            ask_qty=to_int(r.get("sel_req")),
            bid=price(r.get("buy_bid")),
            bid_qty=to_int(r.get("buy_req")),
            period_return=to_float(r.get("dt_prft_rt_n")),
        )
        for r in _records(pages, "thema_comp_stk", _KA90002_FIELDS)
    ]
    return ThemeDetail(
        theme_cd=theme_cd,
        change_rate=to_float(first.get("flu_rt")),
        period_return=to_float(first.get("dt_prft_rt")),
        members=members,
    )


# ---------------------------------------------------------------- ka10065 장중투자자별매매상위
@dataclass(frozen=True)
class InvestorRankRow:
    rank: int        # 응답 순서(1부터)
    code: str
    name: str
    sell: int | None  # 매도(원 또는 주, 절댓값)
    buy: int | None   # 매수(원 또는 주, 절댓값)
    net: int | None   # 순매수(원 또는 주, 부호 유지)
    unit: Literal["krw", "shares"]


_KA10065_FIELDS = ("stk_cd", "stk_nm", "sel_qty", "buy_qty", "netslmt")

INVESTORS = {
    "9000": "외국인", "9100": "외국계", "1000": "금융투자", "3000": "투신", "5000": "기타금융",
    "4000": "은행", "2000": "보험", "6000": "연기금", "7000": "국가", "7100": "기타법인", "9999": "기관계",
}


async def investor_trade_top(
    client: KiwoomClient,
    *,
    investor: str = "9000",
    side: Literal["1", "2"] = "1",
    market: Literal["000", "001", "101"] = "000",
    unit: Literal["amount", "qty"] = "amount",
    max_pages: int = 1,
) -> list[InvestorRankRow]:
    """장중투자자별매매상위요청(ka10065).

    investor(orgn_tp): 9000 외국인, 9999 기관계 등(INVESTORS 참고)
    side(trde_tp): 1 순매수, 2 순매도
    unit(amt_qty_tp): amount면 원(명세 백만원), qty면 주
    """
    if investor not in INVESTORS:
        raise ValueError(f"investor(orgn_tp) 값 확인: {investor}")
    body = {
        "trde_tp": side,
        "mrkt_tp": market,
        "orgn_tp": investor,
        "amt_qty_tp": "1" if unit == "amount" else "2",
    }
    pages = await client.call("ka10065", body, max_pages=max_pages)
    conv = million_to_won if unit == "amount" else to_int

    def _abs(v: int | None) -> int | None:
        return None if v is None else abs(v)

    return [
        InvestorRankRow(
            rank=i,
            code=base_code(r.get("stk_cd")),
            name=text(r.get("stk_nm")),
            sell=_abs(conv(r.get("sel_qty"))),
            buy=_abs(conv(r.get("buy_qty"))),
            net=conv(r.get("netslmt")),
            unit="krw" if unit == "amount" else "shares",
        )
        for i, r in enumerate(_records(pages, "opmr_invsr_trde_upper", _KA10065_FIELDS), start=1)
    ]


# ---------------------------------------------------------------- ka10081 일봉
@dataclass(frozen=True)
class DailyBar:
    date: date
    open: int | None
    high: int | None
    low: int | None
    close: int | None            # 현재가(=그날 종가)
    volume: int | None           # 주
    value_krw: int | None        # 원 ← 명세 단위 백만원
    change: int | None           # 전일대비(원, 부호 유지)
    change_sign: str
    turnover_rate: float | None  # 거래회전율(%)


_KA10081_FIELDS = ("cur_prc", "trde_qty", "trde_prica", "dt", "open_pric", "high_pric", "low_pric",
                   "pred_pre", "pred_pre_sig", "trde_tern_rt")


async def daily_bars(
    client: KiwoomClient,
    code: str,
    *,
    base_dt: date | str,
    adjusted: bool = True,
    since: date | None = None,
    max_pages: int | None = None,
) -> list[DailyBar]:
    """주식일봉차트조회요청(ka10081). base_dt부터 과거로, 최근 날짜가 앞에 온다.

    since를 주면 그 날짜보다 오래된 봉이 나온 쪽에서 연속조회를 멈추고, since 이후만 돌려준다.
    수정주가(adjusted=True)는 base_dt가 권리발생일 이후여야 과거까지 적용된다(명세 설명).
    """
    if not code:
        raise ValueError("code 필수")
    body = {
        "stk_cd": client.stock_code(code),
        "base_dt": _yyyymmdd(base_dt),
        "upd_stkpc_tp": "1" if adjusted else "0",
    }

    def _reached_since(page: dict[str, Any]) -> bool:
        if since is None:
            return False
        dates = [_to_date(r.get("dt")) for r in _records([page], "stk_dt_pole_chart_qry", _KA10081_FIELDS)]
        dates = [d for d in dates if d is not None]
        return bool(dates) and min(dates) < since

    pages = await client.call("ka10081", body, max_pages=max_pages or client.default_max_pages, stop=_reached_since)
    bars: list[DailyBar] = []
    for r in _records(pages, "stk_dt_pole_chart_qry", _KA10081_FIELDS):
        d = _to_date(r.get("dt"))
        if d is None or (since is not None and d < since):
            continue
        bars.append(DailyBar(
            date=d,
            open=price(r.get("open_pric")),
            high=price(r.get("high_pric")),
            low=price(r.get("low_pric")),
            close=price(r.get("cur_prc")),
            volume=to_int(r.get("trde_qty")),
            value_krw=million_to_won(r.get("trde_prica")),
            change=to_int(r.get("pred_pre")),
            change_sign=text(r.get("pred_pre_sig")),
            turnover_rate=to_float(r.get("trde_tern_rt")),
        ))
    return bars


# ---------------------------------------------------------------- ka10080 분봉
@dataclass(frozen=True)
class MinuteBar:
    at: str                      # 체결시간 YYYYMMDDHHmmss
    open: int | None
    high: int | None
    low: int | None
    close: int | None            # 현재가(그 분의 종가)
    volume: int | None           # 주
    change: int | None           # 전일대비(원, 부호 유지) = 현재가 - 전일종가(기준가)


_KA10080_FIELDS = ("cur_prc", "trde_qty", "cntr_tm", "open_pric", "high_pric", "low_pric", "pred_pre", "pred_pre_sig")


def _minute_rows(pages: list[dict[str, Any]]) -> list[MinuteBar]:
    out = []
    for r in _records(pages, "stk_min_pole_chart_qry", _KA10080_FIELDS):
        at = text(r.get("cntr_tm"))
        if len(at) != 14 or not at.isdigit():
            continue
        out.append(MinuteBar(at, price(r.get("open_pric")), price(r.get("high_pric")), price(r.get("low_pric")),
                             price(r.get("cur_prc")), to_int(r.get("trde_qty")), to_int(r.get("pred_pre"))))
    return out


async def minute_bar_at(client: KiwoomClient, code: str, day: date, until: str = "153000",
                        *, max_pages: int = 5) -> MinuteBar | None:
    """주식분봉차트조회요청(ka10080, 1분, 수정주가). day의 체결시간이 until(HHmmss) 이하인 마지막 봉.

    최근 봉이 앞에 온다. 장 마감 뒤에는 애프터마켓 봉이 앞쪽에 있어, until 이하 봉이 나올 때까지 연속조회한다.
    """
    if not code:
        raise ValueError("code 필수")
    ymd = _yyyymmdd(day)
    limit = ymd + until

    def _found(page: dict[str, Any]) -> bool:
        return any(b.at <= limit for b in _minute_rows([page]))

    body = {"stk_cd": client.stock_code(code), "tic_scope": "1", "upd_stkpc_tp": "1", "base_dt": ymd}
    pages = await client.call("ka10080", body, max_pages=max_pages, stop=_found)
    cands = [b for b in _minute_rows(pages) if b.at[:8] == ymd and b.at <= limit]
    return max(cands, key=lambda b: b.at) if cands else None


# ---------------------------------------------------------------- ka10001 주식기본정보
@dataclass(frozen=True)
class StockInfo:
    code: str
    name: str
    settle_month: str
    face_value: int | None              # 액면가(원)
    capital_krw: int | None             # 자본금(원) ← 억원
    listed_shares: int | None           # 상장주식(주) ← 실제 응답 천주 단위(명세 '천원'은 오기, 2026-12-06 확인)
    float_shares: int | None            # 유통주식(주) ← 실제 응답 천주 단위(명세 '1주'와 다름, 2026-12-06 확인)
    float_rate: float | None            # 유통비율(%)
    market_cap_krw: int | None          # 시가총액(원) ← 억원
    credit_rate: float | None           # 신용비율(%)
    foreign_exhaust_rate: float | None  # 외인소진률(%)
    per: float | None
    eps: float | None
    roe: float | None
    pbr: float | None
    ev: float | None
    bps: float | None
    revenue_krw: int | None             # 매출액(원) ← 억원
    op_income_krw: int | None           # 영업이익(원) ← 억원
    net_income_krw: int | None          # 당기순이익(원) ← 억원
    year_high: int | None               # 연중최고
    year_low: int | None                # 연중최저
    high_250: int | None
    high_250_date: date | None
    high_250_gap_rate: float | None     # 250최고가대비율(%)
    low_250: int | None
    low_250_date: date | None
    low_250_gap_rate: float | None
    price: int | None
    change: int | None
    change_sign: str
    change_rate: float | None
    volume: int | None
    open: int | None
    high: int | None
    low: int | None
    upper_limit: int | None
    lower_limit: int | None
    base_price: int | None              # 기준가(전일 종가)


async def stock_info(client: KiwoomClient, code: str) -> StockInfo:
    """주식기본정보요청(ka10001).

    명세의 응답 예시는 필드 값이 한 칸씩 밀려 있지만, 실제 응답(2026-12-06, scripts/check_stock_info.py)은
    명세 표의 필드 이름과 맞았다. 단위는 상장주식·유통주식만 명세와 달리 천주였다.
    매출·영업이익·순이익은 억원, 최근 사업연도 값이다.
    재무 값(매출·영업이익·순이익)은 한 해치만 있어 2년 연속 적자 판단에는 DART를 쓴다.
    """
    if not code:
        raise ValueError("code 필수")
    pages = await client.call("ka10001", {"stk_cd": client.stock_code(code)})
    r = pages[0]
    return StockInfo(
        code=base_code(r.get("stk_cd")) or code,
        name=text(r.get("stk_nm")),
        settle_month=text(r.get("setl_mm")),
        face_value=price(r.get("fav")),
        capital_krw=hundred_million_to_won(r.get("cap")),
        listed_shares=thousand_to_unit(r.get("flo_stk")),
        float_shares=thousand_to_unit(r.get("dstr_stk")),
        float_rate=to_float(r.get("dstr_rt")),
        market_cap_krw=hundred_million_to_won(r.get("mac")),
        credit_rate=to_float(r.get("crd_rt")),
        foreign_exhaust_rate=to_float(r.get("for_exh_rt")),
        per=to_float(r.get("per")),
        eps=to_float(r.get("eps")),
        roe=to_float(r.get("roe")),
        pbr=to_float(r.get("pbr")),
        ev=to_float(r.get("ev")),
        bps=to_float(r.get("bps")),
        revenue_krw=hundred_million_to_won(r.get("sale_amt")),
        op_income_krw=hundred_million_to_won(r.get("bus_pro")),
        net_income_krw=hundred_million_to_won(r.get("cup_nga")),
        year_high=price(r.get("oyr_hgst")),
        year_low=price(r.get("oyr_lwst")),
        high_250=price(r.get("250hgst")),
        high_250_date=_to_date(r.get("250hgst_pric_dt")),
        high_250_gap_rate=to_float(r.get("250hgst_pric_pre_rt")),
        low_250=price(r.get("250lwst")),
        low_250_date=_to_date(r.get("250lwst_pric_dt")),
        low_250_gap_rate=to_float(r.get("250lwst_pric_pre_rt")),
        price=price(r.get("cur_prc")),
        change=to_int(r.get("pred_pre")),
        change_sign=text(r.get("pre_sig")),
        change_rate=to_float(r.get("flu_rt")),
        volume=to_int(r.get("trde_qty")),
        open=price(r.get("open_pric")),
        high=price(r.get("high_pric")),
        low=price(r.get("low_pric")),
        upper_limit=price(r.get("upl_pric")),
        lower_limit=price(r.get("lst_pric")),
        base_price=price(r.get("base_pric")),
    )


# ---------------------------------------------------------------- ka10095 지정종목 정보(여러 종목)
WATCH_MAX = 100  # 2026-12-06 확인: 101개부터 return_code 5 "허용된 요청 개수를 초과[1634]"


@dataclass(frozen=True)
class WatchRow:
    code: str
    name: str
    date: date | None            # 일자
    time: str                    # 체결시간 HHmmss
    price: int | None            # 현재가
    base_price: int | None       # 기준가(전일 종가)
    change: int | None           # 전일대비(부호 유지)
    change_sign: str
    change_rate: float | None
    open: int | None
    high: int | None
    low: int | None
    close: int | None            # 종가
    volume: int | None           # 거래량(주)
    value_krw: int | None        # 거래대금(원) ← 명세 단위 백만원
    strength: float | None       # 체결강도(%)
    upper_limit: int | None
    lower_limit: int | None


async def watch_info(client: KiwoomClient, codes: list[str]) -> list[WatchRow]:
    """지정종목 정보요청(ka10095). 종목코드를 '|'로 묶어 한 번에 조회한다.

    한 번에 최대 100종목(명세에는 없음, scripts/check_watch.py로 확인). 묶음 크기는
    config(kiwoom.watch_batch)를 쓰고, 이 함수를 부르는 쪽에서 나눠 부른다.
    """
    if not codes:
        return []
    if len(codes) > WATCH_MAX:
        raise ValueError(f"ka10095는 한 번에 최대 {WATCH_MAX}종목(받은 수 {len(codes)}). 나눠서 부르세요.")
    body = {"stk_cd": "|".join(client.stock_code(c) for c in codes)}
    pages = await client.call("ka10095", body)
    return [
        WatchRow(
            code=base_code(r.get("stk_cd")),
            name=text(r.get("stk_nm")),
            date=_to_date(r.get("dt")),
            time=text(r.get("cntr_tm")),
            price=price(r.get("cur_prc")),
            base_price=price(r.get("base_pric")),
            change=to_int(r.get("pred_pre")),
            change_sign=text(r.get("pred_pre_sig")),
            change_rate=to_float(r.get("flu_rt")),
            open=price(r.get("open_pric")),
            high=price(r.get("high_pric")),
            low=price(r.get("low_pric")),
            close=price(r.get("close_pric")),
            volume=to_int(r.get("trde_qty")),
            value_krw=million_to_won(r.get("trde_prica")),
            strength=to_float(r.get("cntr_str")),
            upper_limit=price(r.get("upl_pric")),
            lower_limit=price(r.get("lst_pric")),
        )
        for r in _records(pages, "atn_stk_infr", ())
    ]


# ---------------------------------------------------------------- ka10099 종목정보 리스트
@dataclass(frozen=True)
class ListedStock:
    code: str
    name: str
    market_code: str          # 0 거래소, 10 코스닥, 8 ETF, 60·70·90 ETN, 6 리츠, 2 인프라, 4 뮤추얼펀드 …
    market_name: str
    listed_dt: date | None
    list_count: int | None    # 상장주식수(주)
    last_price: int | None    # 전일종가(원)
    state: str                # 예: '증거금40%|담보대출|신용가능', '관리종목', '증거금100%|거래정지'
    audit_info: str           # 감리구분: 정상, 관리종목, 거래정지, 투자주의 …
    order_warning: str        # 0 해당없음, 2 정리매매, 3 단기과열, 4 투자위험, 5 투자경고
    up_name: str              # 업종명
    up_size_name: str         # 대형주·중형주·소형주
    company_class: str        # 코스닥만: 우량기업, 벤처기업, 스팩, 외국기업 …
    nxt_enable: bool


_KA10099_FIELDS = ("code", "name", "listCount", "auditInfo", "regDay", "lastPrice", "state", "marketCode",
                   "marketName", "upName", "upSizeName", "companyClassName", "orderWarning", "nxtEnable")


async def stock_list(client: KiwoomClient, market: str = "0", *, max_pages: int = 20) -> list[ListedStock]:
    """종목정보 리스트(ka10099). market(mrkt_tp): 0 코스피, 10 코스닥, 8 ETF, 60 ETN 등.

    실제 응답(2026-12-06): mrkt_tp=0에는 ETF·ETN·리츠 등도 섞여 오고 marketCode로 구분된다.
    """
    pages = await client.call("ka10099", {"mrkt_tp": market}, max_pages=max_pages)
    return [
        ListedStock(
            code=base_code(r.get("code")),
            name=text(r.get("name")),
            market_code=text(r.get("marketCode")),
            market_name=text(r.get("marketName")),
            listed_dt=_to_date(r.get("regDay")),
            list_count=to_int(r.get("listCount")),
            last_price=price(r.get("lastPrice")),
            state=text(r.get("state")),
            audit_info=text(r.get("auditInfo")),
            order_warning=text(r.get("orderWarning")),
            up_name=text(r.get("upName")),
            up_size_name=text(r.get("upSizeName")),
            company_class=text(r.get("companyClassName")),
            nxt_enable=text(r.get("nxtEnable")).upper() == "Y",
        )
        for r in _records(pages, "list", _KA10099_FIELDS)
    ]


# ---------------------------------------------------------------- ka10083 월봉
_KA10083_FIELDS = _KA10081_FIELDS


async def monthly_bars(
    client: KiwoomClient,
    code: str,
    *,
    base_dt: date | str,
    adjusted: bool = True,
    max_pages: int = 30,
) -> list[DailyBar]:
    """주식월봉차트조회요청(ka10083). base_dt부터 과거로(상장 이후 끝까지 연속조회), 최근 월이 앞.

    돌려주는 형식은 일봉과 같은 DailyBar이고 date는 그 달 첫 거래일이다.
    거래대금은 명세상 '원' 단위(일봉의 백만원과 다름)라 그대로 둔다.
    """
    if not code:
        raise ValueError("code 필수")
    body = {
        "stk_cd": client.stock_code(code),
        "base_dt": _yyyymmdd(base_dt),
        "upd_stkpc_tp": "1" if adjusted else "0",
    }
    pages = await client.call("ka10083", body, max_pages=max_pages)
    bars: list[DailyBar] = []
    for r in _records(pages, "stk_mth_pole_chart_qry", _KA10083_FIELDS):
        d = _to_date(r.get("dt"))
        if d is None:
            continue
        bars.append(DailyBar(
            date=d,
            open=price(r.get("open_pric")),
            high=price(r.get("high_pric")),
            low=price(r.get("low_pric")),
            close=price(r.get("cur_prc")),
            volume=to_int(r.get("trde_qty")),
            value_krw=to_int(r.get("trde_prica")),
            change=to_int(r.get("pred_pre")),
            change_sign=text(r.get("pred_pre_sig")),
            turnover_rate=to_float(r.get("trde_tern_rt")),
        ))
    return bars


# ---------------------------------------------------------------- ka20001 업종현재가(지수)
@dataclass(frozen=True)
class IndexQuote:
    code: str                    # 001 코스피, 101 코스닥
    value: float | None          # 지수(소수, 부호 떼고)
    change: float | None         # 전일대비(부호 유지)
    change_rate: float | None    # 등락률(%)
    value_krw: int | None        # 거래대금(원) ← 명세 백만원
    rising: int | None
    falling: int | None


INDEX_MARKET = {"001": "0", "101": "1"}  # ka20001 mrkt_tp: 0 코스피, 1 코스닥


async def sector_price(client: KiwoomClient, code: Literal["001", "101"]) -> IndexQuote:
    """업종현재가요청(ka20001). 2026-12-06 실제 응답: cur_prc '-5241.55', flu_rt '-5.01'(명세와 같음)."""
    page = (await client.call("ka20001", {"mrkt_tp": INDEX_MARKET[code], "inds_cd": code}))[0]
    v = to_float(page.get("cur_prc"))
    return IndexQuote(
        code=code,
        value=abs(v) if v is not None else None,
        change=to_float(page.get("pred_pre")),
        change_rate=to_float(page.get("flu_rt")),
        value_krw=million_to_won(page.get("trde_prica")),
        rising=to_int(page.get("rising")),
        falling=to_int(page.get("fall")),
    )


# ---------------------------------------------------------------- ka10051 업종별투자자순매수
@dataclass(frozen=True)
class InvestorFlow:
    market: str                  # KOSPI / KOSDAQ
    foreign_krw: int | None      # 외국인 순매수(원) ← 억원
    inst_krw: int | None         # 기관계
    indiv_krw: int | None        # 개인
    etc_corp_krw: int | None     # 기타법인


FLOW_MARKET = {"KOSPI": ("0", "001"), "KOSDAQ": ("1", "101")}


async def sector_investors(client: KiwoomClient, market: Literal["KOSPI", "KOSDAQ"]) -> InvestorFlow | None:
    """업종별투자자순매수요청(ka10051), 금액 기준. 종합 행(001/101, 통합이면 001_AL)만 쓴다.

    2026-12-06 실제 응답: 순매수는 억원(코스피 외국인 '-9812'). 이 응답의 cur_prc('-524155')·flu_rt('-501')는
    ×100 정수라 쓰지 않는다(지수는 ka20001).
    """
    mrkt_tp, total_cd = FLOW_MARKET[market]
    pages = await client.call("ka10051", {"mrkt_tp": mrkt_tp, "amt_qty_tp": "0", "stex_tp": client.stex_tp})
    for r in (pages[0].get("inds_netprps") or []) if pages else []:
        if base_code(r.get("inds_cd")) == total_cd:
            return InvestorFlow(
                market=market,
                foreign_krw=hundred_million_to_won(r.get("frgnr_netprps")),
                inst_krw=hundred_million_to_won(r.get("orgn_netprps")),
                indiv_krw=hundred_million_to_won(r.get("ind_netprps")),
                etc_corp_krw=hundred_million_to_won(r.get("etc_corp_netprps")),
            )
    return None
