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
    # 호출 한도(429·1700~1702)가 이어지면 간격을 늘렸다가 천천히 되돌림(2026-12-10)
    adaptive_hits: int = 2                   # adaptive_window_sec 안에 이만큼 한도에 걸리면 간격을 늘림
    adaptive_window_sec: float = 60.0
    adaptive_factor: float = 1.5             # 늘릴 때 곱하는 값
    adaptive_max_sec: float = 1.0            # 늘려도 이 값까지
    adaptive_recover_calls: int = 100        # 한도에 안 걸리고 이만큼 부르면
    adaptive_recover_step: float = 0.05      # 간격을 이만큼 줄임(min_interval_sec 아래로는 안 감)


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
    # 6-2단계: 주도 테마를 테마 전체 구성 종목으로 판정(logic/themes.py)
    rule: str = "theme_wide"        # theme_wide(테마 전체 종목) | top30(옛 규칙: 상위 30 안 +4% 묶음, +5% leading_cnt개)
    lead_min_n: int = 4             # 계산 대상 구성 종목 수
    lead_r: float = 3.0             # 거래대금 가중 등락률(%)
    lead_b: float = 0.6             # 상승 종목 비율
    lead_s5: int = 2                # +leading_chg 이상 종목 수
    lead_v_krw: int = 100_000_000_000   # 합산 거래대금
    theme_weight_cap: float = 0.25  # R 계산 때 한 종목 가중치 상한
    leader_min_value_krw: int = 10_000_000_000  # 대장 후보 최소 거래대금
    card_sort: str = "value"        # value(V) | multiple(M)
    max_cards: int = 12
    merge_overlap: bool = True      # 대장이 같고 +5% 종목이 절반 이상 겹치는 카드는 V 큰 하나로('같이 움직인 테마')
    avg_value_days: int = 20        # M의 평소 거래대금: 직전 N거래일 평균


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


def _default_rules() -> tuple:
    from goldkey.logic.material import DEFAULT_RULES
    return DEFAULT_RULES


@dataclass(frozen=True)
class MaterialConfig:
    """재료: DART 공시 수집·분류·판정(logic/material.py, dart/disclosure.py)."""
    poll_sec: int = 60                       # 앱이 켜져 있는 동안 오늘 공시를 다시 받는 간격
    corp_cls: tuple[str, ...] = ("Y", "K")   # 유가·코스닥(list.json corp_cls는 한 번에 한 값)
    max_pages_live: int = 5                  # 60초 조회에서 새 건수를 찾으려 넘기는 최대 쪽 수(한 쪽 100건)
    max_pages_all: int = 30                  # 앱 시작·밤 수집의 최대 쪽 수(시장별)
    use_news: bool = False                   # 뉴스 1건 이상도 재료로 셀지(네이버 약관 확인 전 false)
    rules: tuple = field(default_factory=_default_rules)


@dataclass(frozen=True)
class NewsConfig:
    """네이버 뉴스 검색(news/naver.py). 키는 .env NAVER_CLIENT_ID·NAVER_CLIENT_SECRET."""
    provider: str = "apihub"                 # apihub(NAVER Cloud API HUB) / developers(네이버 개발자센터)
    min_interval_sec: float = 0.2
    retry_sleep_sec: float = 2.0
    retry_max: int = 3
    timeout_sec: float = 10.0
    poll_min: int = 5                        # 주도센터에 보이는 종목을 다시 검색하는 간격
    cache_min: int = 5                       # 같은 종목을 이 시간 안에 다시 검색하지 않음
    max_targets: int = 60                    # 5분 검색 대상 상한(대장주 + 주도 테마 구성)
    display: int = 20                        # 한 번에 받는 기사 수(1~100)
    stop_at: int = 23000                     # 하루 호출 수가 이 값에 닿으면 그날 멈춤(한도 25,000)
    keep_days: int = 21                      # 네이버 약관: 저장은 21일까지


@dataclass(frozen=True)
class AlertConfig:
    """중요 공시 알림·소리(logic/material.importance)."""
    enabled: bool = True
    start: time = time(8, 0)                 # 이 시각부터
    end: time = time(16, 0)                  #   이 시각 전까지만 알림·소리(밖이면 기록만)
    contract_sales_pct: float = 10.0         # 공급계약 금액이 최근 매출액의 이 % 이상이면 중요
    dilution_mcap_pct: float = 10.0          # 유상증자·CB·BW 규모가 시가총액의 이 % 이상이면 중요
    sounds: dict = field(default_factory=lambda: {
        "good": {"mac": "Glass", "win": "SystemAsterisk"},
        "hold": {"mac": "Pop", "win": "SystemDefault"},
        "bad": {"mac": "Basso", "win": "SystemHand"},
        "status": {"mac": "Sosumi", "win": "SystemExclamation"}})
    mute_shortcut: str = "Ctrl+Shift+M"
    visible_per_theme: int = 5               # 중요 공시 ①·뉴스 대상: 주도 테마마다 등락률 상위 N종목


DEFAULT_TEMPLATES = {
    "contract": "계약 {amount} · 최근 매출 대비 {sales_pct} · 상대 {party} · {period}",
    "piic": "{method} · 신주 {shares}주(기존 대비 {ratio}) · 조달 목적 합계 {fund}",
    "cb": "권면 {amount}(시총 대비 {mcap_pct}) · 전환가 {price} · {method}",
    "bw": "권면 {amount}(시총 대비 {mcap_pct}) · 행사가 {price} · {method}",
    "tsstk": "취득 예정 {amount}(시총 대비 {mcap_pct}) · {method}",
    "theme": "테마 {theme}{leading}{leader} · 같은 테마 {peers}",
    "state": "{state}",
    "past": "과거 '{rule}'{bucket} 뒤 다음 날: 시가 갭 평균 {gap}, 종가 평균 {close}, 상승 {up} ({n}건)",
    "past_none": "과거 자료 없음",
}


@dataclass(frozen=True)
class CommentConfig:
    """자동 코멘트(logic/comment.py): 확인된 사실·계산값만. 지시 표현 금지."""
    templates: dict = field(default_factory=lambda: dict(DEFAULT_TEMPLATES))
    past_min_n: int = 5                      # 과거 반응은 이 건수 이상일 때만 평균을 보임
    size_edges: tuple[float, ...] = (10.0, 30.0)   # 크기 구간(매출·시총 대비 %)
    banned_words: tuple[str, ...] = ("매수", "매도", "사라", "팔아", "사세요", "파세요", "추천")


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
    material: MaterialConfig = field(default_factory=MaterialConfig)
    news: NewsConfig = field(default_factory=NewsConfig)
    alert: AlertConfig = field(default_factory=AlertConfig)
    comment: CommentConfig = field(default_factory=CommentConfig)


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
        adaptive_hits=int(k.get("adaptive_hits", 2)),
        adaptive_window_sec=float(k.get("adaptive_window_sec", 60)),
        adaptive_factor=float(k.get("adaptive_factor", 1.5)),
        adaptive_max_sec=float(k.get("adaptive_max_sec", 1.0)),
        adaptive_recover_calls=int(k.get("adaptive_recover_calls", 100)),
        adaptive_recover_step=float(k.get("adaptive_recover_step", 0.05)),
    )
    if kiwoom.min_interval_sec < 0.25:
        raise ConfigError("kiwoom.min_interval_sec는 0.25초보다 작을 수 없습니다(CLAUDE.md 규칙).")
    if kiwoom.adaptive_factor < 1 or kiwoom.adaptive_max_sec < kiwoom.min_interval_sec or kiwoom.adaptive_hits < 1:
        raise ConfigError("kiwoom.adaptive_*: factor ≥ 1, max_sec ≥ min_interval_sec, hits ≥ 1")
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
    if leader.rule not in ("theme_wide", "top30"):
        raise ConfigError(f"leader.rule은 theme_wide 또는 top30 (받은 값 {leader.rule!r})")
    if leader.card_sort not in ("value", "multiple"):
        raise ConfigError(f"leader.card_sort는 value 또는 multiple (받은 값 {leader.card_sort!r})")
    if not 0 < leader.theme_weight_cap <= 1:
        raise ConfigError("leader.theme_weight_cap은 0보다 크고 1 이하")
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
    material, news, alert, comment = _load_material(raw)
    return Config(exchange=exchange, kiwoom=kiwoom, db_path=db_path, three_beat=three_beat, backfill=backfill,
                  leader=leader, schedule=schedule, market=market, ui=ui, auto=auto, dart=dart, finance=finance,
                  material=material, news=news, alert=alert, comment=comment)


def _load_material(raw: dict) -> tuple[MaterialConfig, NewsConfig, AlertConfig, CommentConfig]:
    from goldkey.logic.material import rule_from_dict

    m = raw.get("material") or {}
    try:
        rules = tuple(rule_from_dict(r) for r in m["rules"]) if m.get("rules") else _default_rules()
    except (ValueError, TypeError) as exc:
        raise ConfigError(f"material.rules: {exc}") from exc
    material = MaterialConfig(
        poll_sec=int(m.get("poll_sec", 60)),
        corp_cls=tuple(str(c) for c in m.get("corp_cls", ("Y", "K"))),
        max_pages_live=int(m.get("max_pages_live", 5)),
        max_pages_all=int(m.get("max_pages_all", 30)),
        use_news=bool(m.get("use_news", False)),
        rules=rules)
    if material.poll_sec < 10:
        raise ConfigError("material.poll_sec는 10초 이상.")
    if not set(material.corp_cls) <= {"Y", "K", "N", "E"}:
        raise ConfigError("material.corp_cls는 Y·K·N·E 중에서.")
    n = raw.get("news") or {}
    news = NewsConfig(**{f: type(getattr(NewsConfig(), f))(n[f]) for f in NewsConfig.__dataclass_fields__ if f in n})
    if news.provider not in ("apihub", "developers"):
        raise ConfigError(f"news.provider는 apihub 또는 developers (받은 값 {news.provider!r})")
    if not 1 <= news.display <= 100:
        raise ConfigError("news.display는 1~100.")
    if news.min_interval_sec < 0.1:
        raise ConfigError("news.min_interval_sec는 0.1초 이상.")
    a = raw.get("alert") or {}
    hours = a.get("hours") or ["08:00", "16:00"]
    sounds = dict(AlertConfig().sounds)
    for k, v in (a.get("sounds") or {}).items():
        sounds[str(k)] = {**sounds.get(str(k), {}), **(v or {})}
    alert = AlertConfig(enabled=bool(a.get("enabled", True)), start=_hhmm(hours[0]), end=_hhmm(hours[1]),
                        contract_sales_pct=float(a.get("contract_sales_pct", 10.0)),
                        dilution_mcap_pct=float(a.get("dilution_mcap_pct", 10.0)),
                        sounds=sounds, mute_shortcut=str(a.get("mute_shortcut", "Ctrl+Shift+M")),
                        visible_per_theme=int(a.get("visible_per_theme", 5)))
    c = raw.get("comment") or {}
    templates = {**DEFAULT_TEMPLATES, **{str(k): str(v) for k, v in (c.get("templates") or {}).items()}}
    comment = CommentConfig(templates=templates, past_min_n=int(c.get("past_min_n", 5)),
                            size_edges=tuple(float(x) for x in c.get("size_edges", (10, 30))),
                            banned_words=tuple(str(x) for x in c.get("banned_words", CommentConfig().banned_words)))
    for k, t in templates.items():
        bad = [w for w in comment.banned_words if w in t]
        if bad:
            raise ConfigError(f"comment.templates.{k}에 쓰지 않는 표현이 있습니다: {', '.join(bad)}")
    return material, news, alert, comment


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


class NaverKey:
    """네이버 검색 키(NAVER Cloud API HUB 또는 개발자센터 Client ID·Secret). 값은 repr·str에 나오지 않는다."""

    __slots__ = ("client_id", "client_secret")

    def __init__(self, client_id: str, client_secret: str) -> None:
        self.client_id = client_id
        self.client_secret = client_secret

    def __repr__(self) -> str:
        return "NaverKey(***)"

    __str__ = __repr__


def load_naver_key(env_path: Path | None = None) -> NaverKey | None:
    """.env의 NAVER_CLIENT_ID·NAVER_CLIENT_SECRET. 하나라도 비어 있으면 None(뉴스 기능 꺼짐, 앱은 정상)."""
    load_dotenv(env_path or ENV_PATH, override=False)
    cid = os.getenv("NAVER_CLIENT_ID", "").strip()
    sec = os.getenv("NAVER_CLIENT_SECRET", "").strip()
    if not cid or not sec:
        return None
    register_secret(cid)
    register_secret(sec)
    return NaverKey(cid, sec)
