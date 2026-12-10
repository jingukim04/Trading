import plistlib
import shutil
import subprocess
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path

import pytest

from goldkey.clock import KST
from goldkey.config import AutoConfig, Config, KiwoomConfig, MarketConfig
from goldkey.jobs import auto

ROOT = Path(__file__).resolve().parents[1]
CFG = Config(kiwoom=KiwoomConfig(), market=MarketConfig(holidays=frozenset({date(2026, 12, 25)})))


class Clock:
    def __init__(self, t):
        self.t = t

    def now(self):
        return self.t

    def sleep(self, sec):
        self.t += timedelta(seconds=sec)


def deps(tmp_path, start, rcs=None, app_running=False):
    """rcs: 명령(공백으로 이은 문자열) → 차례로 돌려줄 rc 목록."""
    clock = Clock(start)
    notes, launched = [], []
    rcs = {k: list(v) for k, v in (rcs or {}).items()}

    def run_cli(argv):
        q = rcs.get(" ".join(argv))
        return q.pop(0) if q else 0

    d = auto.Deps(run_cli=run_cli, notify=lambda t, b: notes.append(b), now=clock.now, sleep=clock.sleep,
                  launch_app=launched.append, app_running=lambda: app_running, lock_path=tmp_path / "auto.lock")
    return d, clock, notes, launched


@pytest.mark.parametrize("day", [datetime(2026, 12, 12, 8, 10, tzinfo=KST),     # 토요일
                                 datetime(2026, 12, 25, 8, 10, tzinfo=KST)])    # 휴장일(금)
def test_non_trading_day_does_nothing(tmp_path, day):
    d, _, notes, launched = deps(tmp_path, day)
    assert auto.run_morning(CFG, d) == 0 and auto.run_night(CFG, d) == 0
    assert d.calls == [] and notes == [] and launched == []


def test_morning_order_and_base_close_retry(tmp_path):
    d, clock, notes, launched = deps(tmp_path, datetime(2026, 12, 9, 8, 10, tzinfo=KST),
                                     {"job base-close": [2, 2, 0]})
    assert auto.run_morning(CFG, d) == 0
    assert d.calls == [["job", "stocks"], ["job", "finance", "--screen-only"], ["job", "daily"],
                       ["job", "base-close"], ["job", "base-close"], ["job", "base-close"], ["run", "--auto"]]
    assert clock.t == datetime(2026, 12, 9, 8, 20, tzinfo=KST)          # 5분 간격 두 번 기다림
    assert notes == [] and launched == [["run", "--auto"]]


def test_base_close_gives_up_at_0855_and_still_launches_app(tmp_path):
    d, clock, notes, launched = deps(tmp_path, datetime(2026, 12, 9, 8, 40, tzinfo=KST),
                                     {"job base-close": [2] * 10})
    auto.run_morning(CFG, d)
    assert [c for c in d.calls if c == ["job", "base-close"]].__len__() == 4   # 08:40, 45, 50, 55
    assert clock.t.time() == time(8, 55)
    assert len(notes) == 1 and "base-close 못 함" in notes[0] and launched == [["run", "--auto"]]


def test_failures_notify(tmp_path):
    d, _, notes, launched = deps(tmp_path, datetime(2026, 12, 9, 8, 10, tzinfo=KST),
                                 {"job daily": [2], "job base-close": [1]})
    assert auto.run_morning(CFG, d) == 2
    assert any("job daily: 실패 종목이 있음" in n for n in notes)
    assert any("job base-close: 실패(rc 1)" in n for n in notes)

    def boom(argv):
        raise RuntimeError("x")
    d2, _, notes2, _ = deps(tmp_path, datetime(2026, 12, 9, 20, 30, tzinfo=KST))
    d2.run_cli = boom
    assert auto.run_night(CFG, d2) == 1 and "오류로 멈춤(RuntimeError)" in notes2[0]


def test_app_not_launched_when_running_or_after_close(tmp_path):
    d, _, _, launched = deps(tmp_path, datetime(2026, 12, 9, 8, 10, tzinfo=KST), app_running=True)
    auto.run_morning(CFG, d)
    assert launched == []
    d, _, _, launched = deps(tmp_path, datetime(2026, 12, 9, 17, 0, tzinfo=KST))   # 맥이 늦게 깨어남
    auto.run_morning(CFG, d)
    assert launched == [] and ["job", "daily"] in d.calls


def test_night_runs_daily(tmp_path):
    d, _, notes, _ = deps(tmp_path, datetime(2026, 12, 9, 20, 30, tzinfo=KST))
    assert auto.run_night(CFG, d) == 0 and d.calls == [["job", "daily"], ["job", "disclosures"], ["job", "finance", "--queued"]] and notes == []


def test_morning_stocks_failure_notifies_and_continues(tmp_path):
    d, _, notes, launched = deps(tmp_path, datetime(2026, 12, 9, 8, 10, tzinfo=KST), {"job stocks": [1]})
    assert auto.run_morning(CFG, d) == 1
    assert ["job", "daily"] in d.calls and launched == [["run", "--auto"]]
    assert any("종목 목록 갱신 실패" in n for n in notes)


def test_night_friday_runs_finance(tmp_path):
    d, _, notes, _ = deps(tmp_path, datetime(2026, 12, 11, 20, 30, tzinfo=KST))          # 금요일
    assert auto.run_night(CFG, d) == 0 and d.calls == [["job", "daily"], ["job", "disclosures"], ["job", "finance"]]
    d, _, notes, _ = deps(tmp_path, datetime(2026, 12, 11, 20, 30, tzinfo=KST), {"job finance": [2]})
    assert auto.run_night(CFG, d) == 2 and "job finance" in notes[0]


def test_night_thursday_runs_finance_when_friday_is_holiday(tmp_path):
    d, _, _, _ = deps(tmp_path, datetime(2026, 12, 24, 20, 30, tzinfo=KST))   # 12/25(금) 휴장 → 목요일
    auto.run_night(CFG, d)
    assert d.calls == [["job", "daily"], ["job", "disclosures"], ["job", "finance"]]
    d, _, _, _ = deps(tmp_path, datetime(2026, 12, 23, 20, 30, tzinfo=KST))   # 수요일은 안 함
    auto.run_night(CFG, d)
    assert d.calls == [["job", "daily"], ["job", "disclosures"], ["job", "finance", "--queued"]]


def test_lock_waits_then_gives_up(tmp_path):
    from goldkey import platform_utils
    holder = open(tmp_path / "auto.lock", "a+")
    assert platform_utils.try_lock_file(holder)
    try:
        cfg = Config(kiwoom=KiwoomConfig(), auto=AutoConfig(lock_wait_min=1))
        d, clock, notes, _ = deps(tmp_path, datetime(2026, 12, 9, 20, 30, tzinfo=KST))
        if sys.platform == "win32":
            pytest.skip("같은 프로세스 안 잠금 동작이 다름")
        assert auto.run_night(cfg, d) == 1
        assert d.calls == [] and "1분 넘게" in notes[0] and clock.t >= datetime(2026, 12, 9, 20, 31, tzinfo=KST)
    finally:
        platform_utils.unlock_file(holder)
        holder.close()
    d, _, notes, _ = deps(tmp_path, datetime(2026, 12, 9, 20, 30, tzinfo=KST))
    assert auto.run_night(CFG, d) == 0 and d.calls[0] == ["job", "daily"]        # 풀리면 바로 실행


def render(kind):
    text = (ROOT / "deploy" / "macos" / f"com.goldkey.{kind}.plist.in").read_text(encoding="utf-8")
    return (text.replace("{{UV}}", "/opt/uv").replace("{{ROOT}}", "/work/Trading")
            .replace("{{LOGS}}", "/work/Trading/logs"))


@pytest.mark.parametrize("kind,hour,minute,flags", [("morning", 8, 10, ["-d", "-i", "-s"]),
                                                    ("night", 20, 30, ["-i", "-s"])])
def test_plist_templates(kind, hour, minute, flags, tmp_path):
    text = render(kind)
    assert "{{" not in text
    p = plistlib.loads(text.encode())
    assert p["Label"] == f"com.goldkey.{kind}" and p["WorkingDirectory"] == "/work/Trading"
    args = p["ProgramArguments"]
    assert args[0] == "/usr/bin/caffeinate" and args[1:1 + len(flags)] == flags
    assert args[1 + len(flags):] == ["/opt/uv", "run", "--project", "/work/Trading", "python", "-m", "goldkey",
                                     "auto", kind]
    assert [(c["Weekday"], c["Hour"], c["Minute"]) for c in p["StartCalendarInterval"]] == \
        [(w, hour, minute) for w in range(1, 6)]
    assert p["StandardOutPath"] == f"/work/Trading/logs/launchd-{kind}.log"
    if shutil.which("plutil"):
        f = tmp_path / f"{kind}.plist"
        f.write_text(text, encoding="utf-8")
        assert subprocess.run(["plutil", "-lint", str(f)], capture_output=True).returncode == 0


def test_auto_config_loads(tmp_path):
    from goldkey.config import load_config
    y = tmp_path / "c.yaml"
    y.write_text('auto: {base_close_retry_min: 3, base_close_until: "08:50", quit_at: ""}\n', encoding="utf-8")
    a = load_config(y).auto
    assert (a.base_close_retry_min, a.base_close_until, a.quit_at) == (3, time(8, 50), None)


def test_night_disclosures_failure_still_runs_finance(tmp_path):
    d, _, notes, _ = deps(tmp_path, datetime(2026, 12, 9, 20, 30, tzinfo=KST), {"job disclosures": [1]})
    assert auto.run_night(CFG, d) == 1
    assert d.calls[-1] == ["job", "finance", "--queued"] and "job disclosures" in notes[0]
