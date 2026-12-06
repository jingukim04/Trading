"""config.yaml과 .env 읽기.

기준값은 config.yaml에만 두고, 키는 .env에서만 읽는다. 키 값은 repr·로그에 나오지 않는다.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import time
from pathlib import Path

import yaml
from dotenv import load_dotenv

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


@dataclass(frozen=True)
class Config:
    exchange: str = "KRX"
    kiwoom: KiwoomConfig = field(default_factory=KiwoomConfig)
    db_path: Path = ROOT / "data" / "market.db"
    three_beat: ThreeBeatConfig = field(default_factory=ThreeBeatConfig)
    backfill: BackfillConfig = field(default_factory=BackfillConfig)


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
    )
    return Config(exchange=exchange, kiwoom=kiwoom, db_path=db_path, three_beat=three_beat, backfill=backfill)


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
    return KiwoomCredentials(appkey=appkey, secretkey=secretkey)
