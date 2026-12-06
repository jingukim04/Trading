"""테스트용 봉 만들기."""

from datetime import date, timedelta

from goldkey.logic.bars import Bar


def weekdays(start: date, n: int) -> list[date]:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def bars_from_closes(closes, start=date(2026, 1, 5), highs=None, volumes=None) -> list[Bar]:
    ds = weekdays(start, len(closes))
    return [Bar(date=d, open=c, high=(highs[i] if highs else c), low=c, close=c,
                volume=(volumes[i] if volumes else 1000), value_krw=c * 1000)
            for i, (d, c) in enumerate(zip(ds, closes))]


def bar(d: date, high: int, close: int | None = None) -> Bar:
    c = close if close is not None else high
    return Bar(date=d, open=c, high=high, low=c, close=c, volume=1, value_krw=c)
