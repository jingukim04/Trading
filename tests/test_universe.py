import pytest

from goldkey.logic.universe import classify, market_of


@pytest.mark.parametrize("code, name, market_code, cls, kind", [
    # 2026-12-06 ka10099 실제 응답에서 본 예
    ("005930", "삼성전자", "0", "", "common"),
    ("0120G0", "삼양바이오팜", "0", "", "common"),          # 새 형식(영문 섞인) 보통주 코드
    ("0001A0", "덕양에너젠", "10", "중견기업", "common"),
    ("005935", "삼성전자우", "0", "", "preferred"),
    ("000087", "하이트진로2우B", "0", "", "preferred"),
    ("00088K", "한화3우B", "0", "", "preferred"),
    ("37550L", "DL이앤씨2우(전환)", "0", "", "preferred"),
    ("03481K", "해성산업1우", "10", "", "preferred"),
    ("159910", "에코글로우", "10", "", "common"),          # 이름이 '우'로 끝나도 보통주
    ("458650", "성우", "10", "", "common"),
    ("0004Y0", "디비금융제14호스팩", "10", "스팩", "spac"),
    ("468760", "유진스팩10호", "10", "", "spac"),          # 분류값이 비어 있는 스팩
    ("473000", "에스케이증권제12호스팩", "10", "", "spac"),
    ("477380", "미래에셋비전스팩4호", "10", "", "spac"),
    ("0205H0", "에스케이증권제14호기업인수목적", "10", "스팩", "spac"),
    ("206400", "아인스팩씨엔에스", "10", "", "common"),     # 일반 기업
    ("0000D0", "TIGER 엔비디아미국채커버드콜밸런스(합성)", "8", "", "etf"),
    ("500067", "신한 레버리지 10년 국채선물 ETN", "60", "", "etn"),
    ("123456", "변동성 ETN", "90", "", "etn"),
    ("123457", "손실제한 ETN", "70", "", "etn"),
    ("088980", "맥쿼리인프라", "2", "", "infra"),
    ("123458", "어떤리츠", "6", "", "reit"),
    ("123459", "뮤추얼", "4", "", "fund"),
    ("123460", "코넥스", "50", "", "other"),
])
def test_classify(code, name, market_code, cls, kind):
    assert classify(code, name, market_code, cls) == kind


def test_market_of():
    assert market_of("0") == "KOSPI" and market_of("10") == "KOSDAQ" and market_of("8") == "OTHER"
