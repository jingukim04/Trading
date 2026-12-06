from datetime import date, datetime, time

from goldkey.clock import KST
from goldkey.config import ScheduleConfig
from goldkey.logic.session import DailyOnce, is_trading_day, previous_trading_day, session_at

S = ScheduleConfig()
HOL = {date(2026, 12, 25), date(2026, 12, 31), date(2027, 1, 1)}


def at(y, m, d, hh, mm):
    return datetime(y, m, d, hh, mm, tzinfo=KST)


def test_holidays_and_empty_list():
    assert not is_trading_day(date(2026, 12, 25), HOL) and is_trading_day(date(2026, 12, 24), HOL)
    assert is_trading_day(date(2026, 12, 25), set())             # 목록이 비면 평일은 장중
    assert not is_trading_day(date(2026, 12, 6))                  # 일요일
    assert previous_trading_day(date(2027, 1, 4), HOL) == date(2026, 12, 30)


def test_phases():
    assert session_at(at(2026, 12, 6, 12, 0), S, HOL).phase == "closed"
    s = session_at(at(2026, 12, 6, 12, 0), S, HOL)
    assert s.data_day == date(2026, 12, 4) and not s.live
    assert session_at(at(2026, 12, 7, 7, 59), S, HOL).data_day == date(2026, 12, 4)
    assert session_at(at(2026, 12, 7, 8, 30), S, HOL).phase == "pre"
    s = session_at(at(2026, 12, 7, 9, 29), S, HOL)
    assert s.phase == "watch" and s.live and s.data_day == date(2026, 12, 7)
    assert session_at(at(2026, 12, 7, 9, 30), S, HOL).phase == "open"
    s = session_at(at(2026, 12, 7, 15, 30), S, HOL)
    assert s.phase == "closed" and s.data_day == date(2026, 12, 7) and not s.live
    assert session_at(at(2026, 12, 25, 10, 0), S, HOL).phase == "closed"
    assert session_at(at(2026, 12, 25, 10, 0), S, set()).phase == "open"


def test_supply_alert_once_per_day():
    once = DailyOnce(S, HOL)
    assert not once.check(at(2026, 12, 7, 9, 49))
    assert once.check(at(2026, 12, 7, 9, 50))
    assert not once.check(at(2026, 12, 7, 10, 0))
    assert once.check(at(2026, 12, 8, 11, 0))                    # 다음 날(늦게 켜도 장중이면 1번)
    assert not DailyOnce(S, HOL).check(at(2026, 12, 25, 9, 50))
    assert not DailyOnce(S, HOL).check(at(2026, 12, 7, 15, 30))
    assert DailyOnce(S, HOL, at=time(11, 0)).check(at(2026, 12, 7, 11, 0))
