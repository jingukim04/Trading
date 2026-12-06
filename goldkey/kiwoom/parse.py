"""키움 응답 문자열을 숫자로 바꾼다.

키움 응답의 숫자는 모두 문자열이고 앞에 부호가 붙는다.
- 전일대비·순매수처럼 부호가 실제 값인 필드: to_int / to_float (부호 유지)
- 현재가·고가·호가처럼 부호가 '전일 대비 방향' 표시일 뿐인 가격 필드: price (절댓값)
- "--30000"처럼 부호가 두 번 붙은 값도 명세 예시에 있어 음수로 읽는다.
- 단위는 명세대로 원으로 바꾼다: 백만원 × 1,000,000, 억원 × 100,000,000.
"""

from __future__ import annotations

MILLION = 1_000_000
HUNDRED_MILLION = 100_000_000

_EXCHANGE_SUFFIXES = ("_AL", "_NX")


def _split_sign(value: object) -> tuple[bool, str] | None:
    if value is None:
        return None
    s = str(value).strip().replace(",", "")
    if not s:
        return None
    negative = s[0] == "-"
    digits = s.lstrip("+-")
    if not digits:
        return None
    return negative, digits


def to_int(value: object) -> int | None:
    """'+12,345' → 12345, '-0' → 0, '--30000' → -30000, '' → None."""
    split = _split_sign(value)
    if split is None:
        return None
    negative, digits = split
    if not digits.isdigit():
        raise ValueError(f"정수가 아닌 값: {value!r}")
    n = int(digits)
    return -n if negative else n


def to_float(value: object) -> float | None:
    """'+0.08' → 0.08, '-29.99' → -29.99, '' → None."""
    split = _split_sign(value)
    if split is None:
        return None
    negative, digits = split
    try:
        x = float(digits)
    except ValueError:
        raise ValueError(f"실수가 아닌 값: {value!r}") from None
    if negative and x != 0:
        x = -x
    return x


def price(value: object) -> int | None:
    """가격 필드: 부호는 등락 방향 표시이므로 버린다. '-152000' → 152000."""
    n = to_int(value)
    return None if n is None else abs(n)


def million_to_won(value: object) -> int | None:
    n = to_int(value)
    return None if n is None else n * MILLION


def hundred_million_to_won(value: object) -> int | None:
    n = to_int(value)
    return None if n is None else n * HUNDRED_MILLION


def thousand_to_unit(value: object) -> int | None:
    """천주·천원 단위 → 1 단위. '5,846,279'(천주) → 5,846,279,000."""
    n = to_int(value)
    return None if n is None else n * 1000


def base_code(code: object) -> str:
    """'005930_AL' → '005930'. 응답 종목코드에서 거래소 접미사를 뗀다."""
    s = str(code or "").strip()
    for suffix in _EXCHANGE_SUFFIXES:
        if s.endswith(suffix):
            return s[: -len(suffix)]
    return s


def text(value: object) -> str:
    return str(value or "").strip()
