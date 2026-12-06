"""종목 종류 판정: 3박자·주도센터 대상(보통주)과 그 밖(ETF·ETN·스팩·우선주 등)을 가른다.

기준은 ka10099 실제 응답(2026-12-06)으로 확인했다.
- marketCode: '0' 거래소(코스피), '10' 코스닥만 주식. 코스피 목록(mrkt_tp=0)에는
  ETF('8'), ETN('60'·'70'·'90'), 리츠('6'), 인프라('2'), 뮤추얼펀드('4')가 섞여 온다.
- 우선주: 종목코드 끝자리가 '0'이 아님(005935, 00088K, 37550L …). 이름 끝 '우'와 정확히 일치했다.
  이름으로 거르면 '에코글로우', '성우' 같은 보통주가 잘못 걸린다.
- 스팩: companyClassName == '스팩' 또는 이름 규칙(스팩N호, 제N호스팩, 기업인수목적).
  분류값만으로는 '유진스팩10호' 등 4개가 빠지고, '스팩'이 들어간 일반 기업명(아인스팩씨엔에스)은 남겨야 한다.
"""

from __future__ import annotations

import re

STOCK_MARKETS = {"0": "KOSPI", "10": "KOSDAQ"}

_NON_STOCK_MARKETS = {
    "8": "etf",
    "60": "etn", "70": "etn", "90": "etn",
    "6": "reit",
    "2": "infra",
    "4": "fund",
}

_SPAC_NAME = re.compile(r"스팩\s*\d+\s*호|제\s*\d+\s*호\s*스팩|기업인수목적")

KINDS = ("common", "preferred", "spac", "etf", "etn", "reit", "infra", "fund", "other")


def classify(code: str, name: str, market_code: str, company_class: str = "") -> str:
    """종목 종류: common(보통주) / preferred / spac / etf / etn / reit / infra / fund / other."""
    if market_code in _NON_STOCK_MARKETS:
        return _NON_STOCK_MARKETS[market_code]
    if market_code not in STOCK_MARKETS:
        return "other"
    if company_class == "스팩" or _SPAC_NAME.search(name):
        return "spac"
    if not code or code[-1] != "0":
        return "preferred"
    return "common"


def market_of(market_code: str) -> str:
    return STOCK_MARKETS.get(market_code, "OTHER")
