"""주도 테마 묶기(spec.md 4장 '주도 테마 카드'·'대장주').

1. 거래대금 상위에서 보통주만(ETF·ETN·스팩·우선주 제외) 거래대금 순 rank_top(30)개.
2. 그중 등락률 ≥ min_chg(+4%) 종목을 테마로 묶는다.
3. 테마 배정(2026-12-07, 내 테마 목록 중심): 앞 단계에 하나라도 있으면 그 단계만 쓴다.
   ① 내 테마(my_theme_dict assign) → ② 내 테마에 연결된 키움 테마(theme_links link, 또는 이름이 같은 키움 테마)
   → ③ 연결 안 된 키움 테마(theme_source=my_first일 때만, 숨김·exclude 제외) → ④ 업종 → ⑤ 테마 없음.
   ①②는 같은 'my:이름' 키라 한 카드로 합쳐진다.
   한 단계 안에서 여러 테마면 오늘 후보 중 같은 테마에 함께 든 종목이 가장 많은 테마로.
   동률이면 그 테마 후보 합산 거래대금이 큰 쪽, 그다음 테마 키 순.
4. 카드: 종목 수, 합산 거래대금, 대장주(등락률 1위, 동률이면 거래대금), +leading_chg(5%) 이상 수.
   leading_cnt(3)개 이상이면 '주도'. 카드는 합산 거래대금 순.
키움·내 사전 테마가 모두 없는 후보는 업종(stocks.up_name)으로 '업종: OOO' 카드에 묶는다(sector_cards).
업종 카드는 sector_can_lead가 true일 때만 주도 판정(→ 알림·'쉬는 날')에 들어간다(기본 false).
업종도 없으면 '테마 없음'으로 따로 두고 주도 판정에서 뺀다.
배정 순서: 내 사전 assign → 키움 테마(exclude 적용) → 업종 → 테마 없음.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from goldkey.config import LeaderConfig

MY_PREFIX = "my:"
SECTOR_PREFIX = "sector:"


def key_kind(key: str) -> str:
    """테마 키 종류: kiwoom / my / sector."""
    if key.startswith(MY_PREFIX):
        return "my"
    if key.startswith(SECTOR_PREFIX):
        return "sector"
    return "kiwoom"


def key_name(key: str, names: Mapping[str, str]) -> str:
    """화면에 보일 테마 이름."""
    kind = key_kind(key)
    if kind == "my":
        return key[len(MY_PREFIX):]
    if kind == "sector":
        return "업종: " + key[len(SECTOR_PREFIX):]
    return names.get(key, key)


@dataclass(frozen=True)
class Quote:
    """한 종목의 지금 값(ka10032 + 실시간 체결 + ka10095 시가)."""
    code: str
    name: str
    price: int | None
    change_rate: float | None   # %
    value_krw: int | None       # 누적 거래대금(원)
    open: int | None = None
    base_price: int | None = None  # 기준가(전일 종가)


@dataclass(frozen=True)
class MyThemeRule:
    code: str
    theme_name: str
    action: str                 # assign / exclude


@dataclass(frozen=True)
class Member:
    quote: Quote
    rank: int                   # 보통주 기준 거래대금 순위(1부터)
    theme_keys: tuple[str, ...]  # 이 종목이 걸린 테마 키들(사전 적용 뒤)
    by_my_dict: bool            # 내 테마 사전(직접·연결·빼기)이 영향을 줬는지
    source: str = "none"        # my / linked / kiwoom / sector / none

    @property
    def classified(self) -> bool:
        """내 테마(직접 또는 연결)로 정해졌는지. 아니면 '분류 필요'."""
        return self.source in ("my", "linked")


@dataclass(frozen=True)
class ThemeCard:
    key: str                    # 키움 테마코드 또는 'my:이름'
    name: str
    members: tuple[Member, ...]  # 등락률 높은 순
    value_sum_krw: int
    up_strong: int              # +leading_chg 이상 종목 수
    is_leading: bool

    @property
    def kind(self) -> str:
        return key_kind(self.key)

    @property
    def leader(self) -> Member:
        return self.members[0]


@dataclass(frozen=True)
class Board:
    top: tuple[Member, ...]           # 보통주 거래대금 상위 rank_top
    cards: tuple[ThemeCard, ...]      # 합산 거래대금 순
    unthemed: tuple[Member, ...]      # +4% 이상인데 테마가 없는 종목
    excluded: tuple[str, ...] = field(default=())  # 상위에서 뺀 비보통주 코드(확인용)

    @property
    def leading(self) -> tuple[ThemeCard, ...]:
        return tuple(c for c in self.cards if c.is_leading)

    @property
    def unclassified(self) -> tuple[Member, ...]:
        """거래대금 상위(등락률 무관) 중 내 테마(직접·연결)가 없는 종목."""
        return tuple(m for m in self.top if not m.classified)


def leader_key(m: Member, limit_up_chg: float = 29.5) -> tuple:
    """대장 순서: 등락률 큰 순 → 거래대금 큰 순. 상한가(limit_up_chg 이상)끼리는 같은 등락률로 본다."""
    rate = m.quote.change_rate or 0.0
    if rate >= limit_up_chg - 1e-9:
        rate = limit_up_chg
    return (-rate, -(m.quote.value_krw or 0), m.quote.code)


Links = Mapping[str, tuple[str, str | None]]     # 키움 테마명 → (link|hide, 내 테마)


def my_theme_names(rules: Iterable[MyThemeRule], links: Links = {}) -> set[str]:
    """내 테마 목록: 직접 넣은(assign) 테마 이름 + 연결표의 연결 대상."""
    out = {r.theme_name for r in rules if r.action == "assign"}
    out |= {m for a, m in links.values() if a == "link" and m}
    return out


def resolve(code: str, kiwoom: Iterable[str], names: Mapping[str, str], rules: Iterable[MyThemeRule], *,
            links: Links = {}, theme_source: str = "my_first", mine_names: set[str] | None = None,
            sector: str | None = None, sector_cards: bool = True) -> tuple[tuple[str, ...], str, bool]:
    """이 종목의 (테마 키들, source, 사전 영향 여부). 단계 규칙은 모듈 설명 3."""
    rules = [r for r in rules if r.code == code]
    mine_names = mine_names if mine_names is not None else my_theme_names(rules, links)
    assigns = [r.theme_name for r in rules if r.action == "assign"]
    excludes = {r.theme_name for r in rules if r.action == "exclude"}
    if assigns:
        return tuple(dict.fromkeys(MY_PREFIX + n for n in assigns)), "my", True
    linked, unlinked = [], []
    for k in kiwoom:
        nm = names.get(k, k)
        if nm in excludes or k in excludes:
            continue
        act, target = links.get(nm, (None, None))
        if act == "hide":
            continue
        if act == "link" and target:
            linked.append(MY_PREFIX + target)
        elif nm in mine_names:                       # 이름이 같은 키움 테마는 자동 연결
            linked.append(MY_PREFIX + nm)
        else:
            unlinked.append(k)
    touched = bool(excludes)
    if linked:
        return tuple(dict.fromkeys(linked)), "linked", True
    if unlinked and theme_source == "my_first":
        return tuple(unlinked), "kiwoom", touched
    if sector_cards and sector:
        return (SECTOR_PREFIX + sector,), "sector", touched
    return (), "none", touched


def build_board(quotes: Iterable[Quote], *, kinds: Mapping[str, str], stock_themes: Mapping[str, list[str]],
                theme_names: Mapping[str, str], rules: Iterable[MyThemeRule] = (),
                cfg: LeaderConfig = LeaderConfig(), sectors: Mapping[str, str] | None = None,
                links: Links | None = None) -> Board:
    rules = list(rules)
    links = links or {}
    mine_names = my_theme_names(rules, links)
    commons, excluded = [], []
    for q in quotes:
        if kinds.get(q.code, "common") == "common":   # 목록에 없는 새 종목은 보통주로 본다
            commons.append(q)
        else:
            excluded.append(q.code)
    commons.sort(key=lambda q: (-(q.value_krw or 0), q.code))
    top_quotes = commons[: cfg.rank_top]

    members: list[Member] = []
    for i, q in enumerate(top_quotes, start=1):
        keys, source, touched = resolve(q.code, stock_themes.get(q.code, []), theme_names, rules, links=links,
                                        theme_source=cfg.theme_source, mine_names=mine_names,
                                        sector=(sectors or {}).get(q.code) or None, sector_cards=cfg.sector_cards)
        members.append(Member(q, i, keys, touched, source))

    cands = [m for m in members if (m.quote.change_rate or 0.0) >= cfg.min_chg - 1e-9]
    count: dict[str, int] = {}
    value: dict[str, int] = {}
    for m in cands:
        for k in m.theme_keys:
            count[k] = count.get(k, 0) + 1
            value[k] = value.get(k, 0) + (m.quote.value_krw or 0)

    groups: dict[str, list[Member]] = {}
    unthemed: list[Member] = []
    for m in cands:
        if not m.theme_keys:
            unthemed.append(m)
            continue
        best = min(m.theme_keys, key=lambda k: (-count[k], -value[k], k))
        groups.setdefault(best, []).append(m)

    def lkey(m: Member) -> tuple:
        return leader_key(m, cfg.limit_up_chg)

    cards = []
    for key, ms in groups.items():
        if len(ms) < cfg.min_card_members:
            continue
        ms_sorted = tuple(sorted(ms, key=lkey))
        up = sum(1 for m in ms if (m.quote.change_rate or 0.0) >= cfg.leading_chg - 1e-9)
        can_lead = key_kind(key) != "sector" or cfg.sector_can_lead
        cards.append(ThemeCard(key, key_name(key, theme_names), ms_sorted, sum(m.quote.value_krw or 0 for m in ms),
                               up, can_lead and up >= cfg.leading_cnt))
    cards.sort(key=lambda c: (-c.value_sum_krw, c.key))
    return Board(tuple(members), tuple(cards), tuple(sorted(unthemed, key=lkey)), tuple(excluded))


# ---------------------------------------------------------------- 바뀜 알림
@dataclass(frozen=True)
class Change:
    kind: str        # leading_new / leading_gone / leader_change
    key: str         # 같은 알림을 묶는 키
    message: str


def changes(prev: Board | None, cur: Board) -> list[Change]:
    """직전 화면과 비교해 주도 테마가 새로 생기거나 빠졌는지, 주도 테마 대장주가 바뀌었는지."""
    if prev is None:
        return []
    out: list[Change] = []
    p = {c.key: c for c in prev.leading}
    n = {c.key: c for c in cur.leading}
    for k, c in n.items():
        if k not in p:
            out.append(Change("leading_new", f"new:{k}",
                              f"주도 테마 등장: {c.name} (대장 {c.leader.quote.name} {c.leader.quote.change_rate:+.1f}%)"))
        elif p[k].leader.quote.code != c.leader.quote.code:
            out.append(Change("leader_change", f"leader:{k}:{c.leader.quote.code}",
                              f"{c.name} 대장 바뀜: {p[k].leader.quote.name} → {c.leader.quote.name} "
                              f"({c.leader.quote.change_rate:+.1f}%)"))
    for k, c in p.items():
        if k not in n:
            out.append(Change("leading_gone", f"gone:{k}", f"주도 테마에서 빠짐: {c.name}"))
    return out


class AlertGate:
    """같은 키의 알림은 cooldown 초 안에 다시 내지 않는다."""

    def __init__(self, cooldown_sec: float) -> None:
        self.cooldown = cooldown_sec
        self._last: dict[str, float] = {}

    def allow(self, key: str, t: float) -> bool:
        last = self._last.get(key)
        if last is not None and t - last < self.cooldown:
            return False
        self._last[key] = t
        return True


def is_rest_day(board: Board) -> bool:
    """주도 테마가 없으면 '쉬는 날'."""
    return not board.leading
