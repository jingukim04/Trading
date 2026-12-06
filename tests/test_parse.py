import pytest

from goldkey.kiwoom.parse import (base_code, hundred_million_to_won, million_to_won, price, thousand_to_unit,
                                  to_float, to_int)


@pytest.mark.parametrize("raw, expected", [
    ("+12,345", 12345),
    ("-12,345", -12345),
    ("12345", 12345),
    ("-0", 0),
    ("+0", 0),
    ("--30000", -30000),   # 명세 예시에 실제로 있는 형식
    ("0000000123759593", 123759593),
    ("", None),
    (None, None),
    ("  ", None),
])
def test_to_int(raw, expected):
    assert to_int(raw) == expected


@pytest.mark.parametrize("raw, expected", [
    ("+0.08", 0.08),
    ("-29.99", -29.99),
    ("0.00", 0.0),
    ("-0.00", 0.0),
    ("+157.80", 157.8),
    ("1,995.22", 1995.22),
    ("", None),
])
def test_to_float(raw, expected):
    assert to_float(raw) == expected


def test_to_int_rejects_garbage():
    with pytest.raises(ValueError):
        to_int("12.5")
    with pytest.raises(ValueError):
        to_int("abc")


def test_price_drops_direction_sign():
    assert price("-152000") == 152000
    assert price("+512,000") == 512000
    assert price("") is None


def test_units():
    assert million_to_won("5308092") == 5_308_092_000_000
    assert hundred_million_to_won("-65670") == -6_567_000_000_000
    assert thousand_to_unit("5,846,279") == 5_846_279_000


def test_base_code():
    assert base_code("005930_AL") == "005930"
    assert base_code("005930_NX") == "005930"
    assert base_code("005930") == "005930"
