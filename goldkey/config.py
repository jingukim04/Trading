"""config.yaml과 .env 읽기.

기준값은 config.yaml에만 두고, 키는 .env에서만 읽는다. 키 값은 repr·로그에 나오지 않는다.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import date, time
from pathlib import Path

import yaml
from dotenv import load_dotenv

from goldkey.logging_setup import register_secret

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config.yaml"
ENV_PATH = ROOT / ".env"

EXCHANGES = ("KRX", "SOR")


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class KiwoomConfig:
    min_interval_sec: float = 0.25
    retry_sleep_sec: float = 2.0
    retry_max: int = 3
    retry_return_codes: tuple[int, ...] = (1700, 1701, 1702)
    token_refresh_before_min: int = 60
    timeout_sec: float = 10.0
    max_pages: int = 10
    watch_batch: int = 100
    auth_error_codes: tuple[int, ...] = (8005, 8031, 8103)
    ws_ping_timeout_sec: float = 90.0
    ws_backoff_max_sec: float = 30.0


@dataclass(frozen=True)
class LeaderConfig:
    rank_top: int = 30
    rank_max_pages: int = 3
    min_chg: float = 4.0
    leading_chg: float = 5.0
    leading_cnt: int = 3
    min_card_members: int = 1
    kki_value_krw: int = 100_000_000_000
    kki_chg: float = 10.0
    kki_days: int = 250
    gap_min_chg: float = 2.0
    gap_watch_min: int = 60
    alert_cooldown_sec: int = 60
    sector_cards: bool = True       # 키움·내 사전 테마가 없는 후보를 업종(stocks.up_name)으로 묶어 카드로 보임
    sector_can_lead: bool = False   # 업종 카드도 주도 판정·알림·'쉬는 날' 판정에 넣을지(업종은 단위가 커서 기본 끔)
    theme_source: str = "my_first"  # my_first: 내 테마 → 연결된 키움 → 연결 안 된 키움 → 업종 / my_only: 연결 안 된 키움 안 씀
    limit_up_chg: float = 29.5      # 이 등락률 이상(상한가)끼리는 같은 등락률로 보고 거래대금 큰 쪽이 대장
    rank_min_sum_krw: int = 10_000_000_000  # 장중 보통주 상위 30 거래대금 합이 이보다 작으면 장 전 값으로 보고 안 씀


@dataclass(frozen=True)
class ScheduleConfig:
    premarket_open: time = time(8, 0)
    open: time = time(9, 0)
    rank_start: time = time(9, 1)   # 개장 직후 이 시각 전에는 ka10032가 장 전 값을 줘서 쓰지 않음(2026-12-07 09:00:02 실측)
    watch_until: time = time(9, 30)
    supply_alert: time = time(9, 50)
    close: time = time(15, 30)
    close_grace_sec: int = 60       # 15:30 뒤 이만큼 실시간을 더 받아 종가 단일가 체결을 반영하고 장 마감 스냅샷 저장
    rank_poll_sec: int = 30
    flows_poll_min: int = 5
    closed_poll_min: int = 5
    ui_batch_ms: int = 200


@dataclass(frozen=True)
class MarketConfig:
    holidays: frozenset = frozenset()   # set[date]


@dataclass(frozen=True)
class UiConfig:
    always_on_top: bool = True
    alerts: bool = True
    sound: bool = True
    show_three_beat_badge: bool = False


@dataclass(frozen=True)
class ThreeBeatConfig:
    m2_days: int = 490
    near_ratio: float = 0.95
    min_history_days: int = 490
    recent_break_days: int = 10
    gc_short: int = 5
    gc_long: int = 20
    gc_within: int = 3
    vol_mult: float = 2.0
    vol_avg_days: int = 20
    value_min_krw: int = 10_000_000_000


@dataclass(frozen=True)
class BackfillConfig:
    daily_years: int = 3
    daily_max_pages: int = 10
    monthly_max_pages: int = 30
    bar_complete_after: time = time(20, 10)
    max_consecutive_errors: int = 5
    aftermarket_start: date = date(2026, 9, 14)   # 이날부터 ka10081 종가에 애프터마켓이 섞임 → 정규장 종가로 고침
    new_listing_max: int = 50                     # job daily가 일봉 없는 새 종목을 한 번에 백필하는 최대 수
    adj_redo_max: int = 20                        # job daily가 수정주가가 바뀐 종목을 한 번에 다시 백필하는 최대 수


@dataclass(frozen=True)
class AutoConfig:
    """매일 자동 실행(`python -m goldkey auto morning|night`, 맥은 launchd, 윈도우는 작업 스케줄러)."""
    base_close_retry_min: int = 5           # base-close가 아직 오늘 기준가가 없으면(rc 2) 이 간격으로 다시
    base_close_until: time = time(8, 55)    #   이 시각까지
    quit_at: time | None = time(16, 0)      # 자동으로 띄운 앱을 장 마감 스냅샷 뒤 이 시각에 닫음(None이면 안 닫음)
    lock_wait_min: int = 30                 # 아침·밤 작업이 겹치면 뒤에 온 쪽이 기다리는 최대 시간


@dataclass(frozen=True)
class DartConfig:
    """DART OpenAPI(opendart.fss.or.kr). 호출 간격·재시도·하루 한도."""
    base_url: str = "https://opendart.fss.or.kr/api"
    min_interval_sec: float = 0.2
    retry_sleep_sec: float = 2.0
    retry_max: int = 3
    timeout_sec: float = 20.0
    daily_limit: int = 20000
    stop_ratio: float = 0.5           # 그날 호출 수가 daily_limit × stop_ratio에 닿으면 멈춤
    corp_code_refresh_days: int = 7   # corpCode.xml을 다시 받는 간격
    multi_batch: int = 100            # fnlttMultiAcnt 한 번에 넣는 회사 수(최대 100, status 021)

    @property
    def stop_at(self) -> int:
        return int(self.daily_limit * self.stop_ratio)


@dataclass(frozen=True)
class FinanceConfig:
    """재무 탈락 기준(CLAUDE.md '재무 탈락')."""
    capital_impair_min_ratio: float = 0.0   # 잠식률(1 − 자본총계/자본금)이 이 값보다 크면 탈락. 0.0 = 조금이라도 잠식이면


@dataclass(frozen=True)
class Config:
    exchange: str = "KRX"
    kiwoom: KiwoomConfig = field(default_factory=KiwoomConfig)
    db_path: Path = ROOT / "data" / "market.db"
    three_beat: ThreeBeatConfig = field(default_factory=ThreeBeatConfig)
    backfill: BackfillConfig = field(default_factory=BackfillConfig)
    leader: LeaderConfig = field(default_factory=LeaderConfig)
    schedule: ScheduleConfig = field(default_factory=ScheduleConfig)
    market: MarketConfig = field(default_factory=MarketConfig)
    ui: UiConfig = field(default_factory=UiConfig)
    auto: AutoConfig = field(default_factory=AutoConfig)
    dart: DartConfig = field(default_factory=DartConfig)
    finance: FinanceConfig = field(default_factory=FinanceConfig)


@dataclass(frozen=True)
class KiwoomCredentials:
    appkey: str = field(repr=False)
    secretkey: str = field(repr=False)


def load_config(path: Path | None = None) -> Config:
    path = path or CONFIG_PATH
    with path.open(encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}

    exchange = str(raw.get("exchange", "KRX")).upper()
    if exchange not in EXCHANGES:
        raise ConfigError(f"exchange는 {EXCHANGES} 중 하나여야 합니다: {exchange}")

    k = raw.get("kiwoom") or {}
    kiwoom = KiwoomConfig(
        min_interval_sec=float(k.get("min_interval_sec", 0.25)),
        retry_sleep_sec=float(k.get("retry_sleep_sec", 2)),
        retry_max=int(k.get("retry_max", 3)),
        retry_return_codes=tuple(int(c) for c in k.get("retry_return_codes", (1700, 1701, 1702))),
        token_refresh_before_min=int(k.get("token_refresh_before_min", 60)),
        timeout_sec=float(k.get("timeout_sec", 10)),
        max_pages=int(k.get("max_pages", 10)),
        watch_batch=int(k.get("watch_batch", 100)),
        auth_error_codes=tuple(int(c) for c in k.get("auth_error_codes", (8005, 8031, 8103))),
        ws_ping_timeout_sec=float(k.get("ws_ping_timeout_sec", 90)),
        ws_backoff_max_sec=float(k.get("ws_backoff_max_sec", 30)),
    )
    if kiwoom.min_interval_sec < 0.25:
        raise ConfigError("kiwoom.min_interval_sec는 0.25초보다 작을 수 없습니다(CLAUDE.md 규칙).")
    if not 1 <= kiwoom.watch_batch <= 100:
        raise ConfigError("kiwoom.watch_batch는 1~100(ka10095 한 번 최대 100종목).")

    paths = raw.get("paths") or {}
    db_path = ROOT / Path(str(paths.get("db", "data/market.db")))

    t = raw.get("three_beat") or {}
    three_beat = ThreeBeatConfig(
        m2_days=int(t.get("m2_days", 490)),
        near_ratio=float(t.get("near_ratio", 0.95)),
        min_history_days=int(t.get("min_history_days", 490)),
        recent_break_days=int(t.get("recent_break_days", 10)),
        gc_short=int(t.get("gc_short", 5)),
        gc_long=int(t.get("gc_long", 20)),
        gc_within=int(t.get("gc_within", 3)),
        vol_mult=float(t.get("vol_mult", 2.0)),
        vol_avg_days=int(t.get("vol_avg_days", 20)),
        value_min_krw=int(t.get("value_min_krw", 10_000_000_000)),
    )
    if not 1 <= three_beat.gc_short < three_beat.gc_long:
        raise ConfigError("three_beat.gc_short는 1 이상이고 gc_long보다 작아야 합니다.")
    if three_beat.min_history_days < 1 or three_beat.recent_break_days < 1:
        raise ConfigError("three_beat.min_history_days와 recent_break_days는 1 이상.")
    if three_beat.gc_within < 1:
        raise ConfigError("three_beat.gc_within는 1 이상.")

    b = raw.get("backfill") or {}
    hh, mm = str(b.get("bar_complete_after", "20:10")).split(":")
    backfill = BackfillConfig(
        daily_years=int(b.get("daily_years", 3)),
        daily_max_pages=int(b.get("daily_max_pages", 10)),
        monthly_max_pages=int(b.get("monthly_max_pages", 30)),
        bar_complete_after=time(int(hh), int(mm)),
        max_consecutive_errors=int(b.get("max_consecutive_errors", 5)),
        aftermarket_start=date.fromisoformat(str(b.get("aftermarket_start", "2026-09-14"))),
        new_listing_max=int(b.get("new_listing_max", 50)),
        adj_redo_max=int(b.get("adj_redo_max", 20)),
    )
    ld = raw.get("leader") or {}
    leader = LeaderConfig(**{f: type(getattr(LeaderConfig(), f))(ld[f]) for f in LeaderConfig.__dataclass_fields__
                             if f in ld})
    if leader.theme_source not in ("my_first", "my_only"):
        raise ConfigError(f"leader.theme_source는 my_first 또는 my_only (받은 값 {leader.theme_source!r})")
    sc = raw.get("schedule") or {}
    sched_kw = {}
    for f in ScheduleConfig.__dataclass_fields__:
        if f in sc:
            default = getattr(ScheduleConfig(), f)
            sched_kw[f] = _hhmm(sc[f]) if isinstance(default, time) else int(sc[f])
    schedule = ScheduleConfig(**sched_kw)
    mk = raw.get("market") or {}
    market = MarketConfig(holidays=frozenset(date.fromisoformat(str(d)) for d in (mk.get("holidays") or [])))
    u = raw.get("ui") or {}
    ui = UiConfig(**{f: bool(u[f]) for f in UiConfig.__dataclass_fields__ if f in u})
    a = raw.get("auto") or {}
    q = a.get("quit_at", "16:00")
    auto = AutoConfig(
        base_close_retry_min=int(a.get("base_close_retry_min", 5)),
        base_close_until=_hhmm(a.get("base_close_until", "08:55")),
        quit_at=_hhmm(q) if q not in (None, "", False) else None,
        lock_wait_min=int(a.get("lock_wait_min", 30)),
    )
    if auto.base_close_retry_min < 1:
        raise ConfigError("auto.base_close_retry_min는 1 이상.")
    dr = raw.get("dart") or {}
    dart = DartConfig(**{f: type(getattr(DartConfig(), f))(dr[f]) for f in DartConfig.__dataclass_fields__ if f in dr})
    if dart.min_interval_sec < 0.1:
        raise ConfigError("dart.min_interval_sec는 0.1초 이상.")
    if not 1 <= dart.multi_batch <= 100:
        raise ConfigError("dart.multi_batch는 1~100(fnlttMultiAcnt 최대 100개, status 021).")
    if not 0 < dart.stop_ratio <= 1:
        raise ConfigError("dart.stop_ratio는 0보다 크고 1 이하.")
    fn = raw.get("finance") or {}
    finance = FinanceConfig(capital_impair_min_ratio=float(fn.get("capital_impair_min_ratio", 0.0)))
    if not 0 <= finance.capital_impair_min_ratio < 1:
        raise ConfigError("finance.capital_impair_min_ratio는 0 이상 1 미만.")
    return Config(exchange=exchange, kiwoom=kiwoom, db_path=db_path, three_beat=three_beat, backfill=backfill,
                  leader=leader, schedule=schedule, market=market, ui=ui, auto=auto, dart=dart, finance=finance)


def _hhmm(value: object) -> time:
    hh, mm = str(value).split(":")
    return time(int(hh), int(mm))


def load_kiwoom_credentials(env_path: Path | None = None) -> KiwoomCredentials:
    """.env에서 키움 키를 읽는다. 실전 키(KIWOOM_MODE=real)만 허용한다."""
    load_dotenv(env_path or ENV_PATH, override=False)
    mode = os.getenv("KIWOOM_MODE", "").strip().lower()
    if mode != "real":
        raise ConfigError("KIWOOM_MODE=real 이어야 합니다(.env 확인).")
    appkey = os.getenv("KIWOOM_APPKEY", "").strip()
    secretkey = os.getenv("KIWOOM_SECRETKEY", "").strip()
    missing = [name for name, v in (("KIWOOM_APPKEY", appkey), ("KIWOOM_SECRETKEY", secretkey)) if not v]
    if missing:
        raise ConfigError(f".env에 값이 없습니다: {', '.join(missing)}")
    register_secret(appkey)
    register_secret(secretkey)
    return KiwoomCredentials(appkey=appkey, secretkey=secretkey)


class DartKey:
    """DART 인증키. 값은 repr·str에 나오지 않는다."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    @property
    def value(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return "DartKey(***)"

    __str__ = __repr__


def load_dart_key(env_path: Path | None = None) -> DartKey:
    """.env의 DART_API_KEY(40자)를 읽는다. 값은 가림 목록에 등록한다."""
    load_dotenv(env_path or ENV_PATH, override=False)
    key = os.getenv("DART_API_KEY", "").strip()
    if not key:
        raise ConfigError(".env에 값이 없습니다: DART_API_KEY")
    register_secret(key)
    return DartKey(key)
