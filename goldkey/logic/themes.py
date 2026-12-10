"""주도 테마 묶기(spec.md 4장 '주도 테마 카드'·'대장주').

규칙은 config leader.rule.
■ theme_wide(6-2단계, 기본): 테마의 전체 구성 종목으로 판정한다.
  - 구성: 테마 구성 합집합(키움 theme_members + 내 테마) 각 종목을 resolve()(아래 3 ①②③, 업종 없음)해 키별로 뒤집는다.
    여러 테마에 걸린 종목은 각 테마에 모두 넣는다. 계산 대상 = 보통주, 거래정지 아님, 거래대금 > 0.
  - 지표: n(계산 대상 수), V(합산 거래대금), M(V / 직전 N거래일 평균 거래대금 합, 평균 없는 종목은 양쪽에서 뺌),
    R(거래대금 가중 등락률, 한 종목 가중치 ≤ theme_weight_cap), B(상승 비율), S5(+leading_chg 이상 수), 상한가 수.
  - 주도: n ≥ lead_min_n, R ≥ lead_r, B ≥ lead_b, S5 ≥ lead_s5, V ≥ lead_v_krw.
  - 대장: 등락률 1위(상한가 동률이면 거래대금) 중 거래대금 ≥ leader_min_value_krw. 없으면 등락률 1위 + 미달 표시.
  - 겹침 묶기(merge_overlap): 대장이 같고 +5% 종목이 (작은 쪽 S5의) 절반 이상 겹치면 카드 하나로, 나머지는
    '같이 움직인 테마'. 남는 카드는 주도 테마 먼저, 그다음 V 큰 쪽(주도 아닌 큰 테마가 주도 테마를 삼켜 기준 미달
    숫자로 '주도'가 보이지 않게, 2026-12-10 check_leading 12/10 코스닥_라이징스타).
  - 카드 순서: 주도 → R ≥ 0(card_sort: V 또는 M 순) → R < 0, 위에서 max_cards개. 업종 카드는 없다.
  - 종목 줄의 테마(best_key)는 그 종목 테마 중 가장 강한 하나(주도 > R > V).
■ top30(옛 규칙): 아래 1~4.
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
from dataclasses import dataclass, field, replace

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
    upper_limit: int | None = None  # 상한가(ka10095)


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
    best_key: str | None = None  # 종목 줄에 보일 테마 하나(그날 가장 강한 테마). None이면 theme_keys 첫째
    halted: bool = False        # 거래정지(계산에서 뺌, 화면 회색)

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
    up_strong: int              # +leading_chg 이상 종목 수(S5)
    is_leading: bool
    n: int = 0                  # 계산 대상 종목 수
    multiple: float | None = None   # M: 평소(직전 N일 평균) 대비 거래대금 배수
    wrate: float | None = None      # R: 거래대금 가중 등락률(%)
    up_ratio: float | None = None   # B: 상승 종목 비율(0~1)
    limit_up: int = 0
    leader_low_value: bool = False  # 대장 거래대금이 leader_min_value_krw 미만(후보가 없어 등락률 1위)
    also_moved: tuple[str, ...] = ()  # 겹쳐 묶인 테마 이름
    misses: tuple[str, ...] = ()     # 주도 기준 못 미친 항목(화면 툴팁·확인 스크립트)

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
                links: Links | None = None, avg_value: Mapping[str, float] | None = None) -> Board:
    """top30(옛 규칙). 카드 지표(R·B·M 등)는 카드에 든 상위 30 종목으로만 계산해 화면에 보인다."""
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
        st = theme_stats(list(ms), avg_value or {}, cfg)
        cards.append(ThemeCard(key, key_name(key, theme_names), ms_sorted, sum(m.quote.value_krw or 0 for m in ms),
                               up, can_lead and up >= cfg.leading_cnt, n=st["n"], multiple=st["m"], wrate=st["r"],
                               up_ratio=st["b"], limit_up=st["limit_up"]))
    cards.sort(key=lambda c: (-c.value_sum_krw, c.key))
    return Board(tuple(members), tuple(cards), tuple(sorted(unthemed, key=lkey)), tuple(excluded))


# ---------------------------------------------------------------- theme_wide(6-2단계)
def capped_weights(values: list[float], cap: float) -> list[float]:
    """거래대금 비례 가중치, 한 종목 ≤ cap. 넘친 몫은 나머지에 거래대금 비례로 다시 나눈다(반복).
    cap × 종목 수 < 1이면(상한을 지킬 수 없음) 같은 가중치."""
    n = len(values)
    if n == 0:
        return []
    total = sum(v for v in values if v > 0)
    if total <= 0 or cap * n < 1 - 1e-12:
        return [1 / n] * n
    w = [max(v, 0) / total for v in values]
    fixed: set[int] = set()
    for _ in range(n):
        over = [i for i in range(n) if i not in fixed and w[i] > cap + 1e-12]
        if not over:
            break
        fixed |= set(over)
        rest = [i for i in range(n) if i not in fixed]
        free = 1 - cap * len(fixed)
        base = sum(max(values[i], 0) for i in rest)
        for i in fixed:
            w[i] = cap
        for i in rest:
            w[i] = free * max(values[i], 0) / base if base > 0 else free / len(rest)
    return w


def is_limit_up(q: Quote, limit_up_chg: float) -> bool:
    if q.upper_limit and q.price:
        return q.price >= q.upper_limit
    return (q.change_rate or 0.0) >= limit_up_chg - 1e-9


def theme_stats(calc: list[Member], avg_value: Mapping[str, float], cfg: LeaderConfig) -> dict:
    """계산 대상 구성 종목으로 n·V·M·R·B·S5·상한가 수."""
    n = len(calc)
    vals = [float(m.quote.value_krw or 0) for m in calc]
    rates = [m.quote.change_rate or 0.0 for m in calc]
    v = int(sum(vals))
    with_avg = [(val, avg_value[m.quote.code]) for m, val in zip(calc, vals) if avg_value.get(m.quote.code)]
    mult = round(sum(a for a, _ in with_avg) / sum(b for _, b in with_avg), 2) if with_avg else None
    w = capped_weights(vals, cfg.theme_weight_cap)
    r = round(sum(wi * ri for wi, ri in zip(w, rates)), 2) if n else None
    b = round(sum(1 for x in rates if x > 0) / n, 4) if n else None
    s5 = sum(1 for x in rates if x >= cfg.leading_chg - 1e-9)
    lu = sum(1 for m in calc if is_limit_up(m.quote, cfg.limit_up_chg))
    return {"n": n, "v": v, "m": mult, "r": r, "b": b, "s5": s5, "limit_up": lu}


def lead_misses(st: dict, cfg: LeaderConfig) -> tuple[str, ...]:
    """주도 기준 못 미친 항목(비면 주도)."""
    out = []
    if st["n"] < cfg.lead_min_n:
        out.append(f"종목 {st['n']}<{cfg.lead_min_n}")
    if st["r"] is None or st["r"] < cfg.lead_r - 1e-9:
        out.append(f"R {st['r'] if st['r'] is not None else '-'}%<{cfg.lead_r}%")
    if st["b"] is None or st["b"] < cfg.lead_b - 1e-9:
        out.append(f"상승 {round((st['b'] or 0) * 100)}%<{round(cfg.lead_b * 100)}%")
    if st["s5"] < cfg.lead_s5:
        out.append(f"+{cfg.leading_chg:g}% {st['s5']}<{cfg.lead_s5}")
    if st["v"] < cfg.lead_v_krw:
        out.append(f"V {st['v'] / 1e8:,.0f}억<{cfg.lead_v_krw / 1e8:,.0f}억")
    return tuple(out)


def _overlap_merge(cards: list[ThemeCard], cfg: LeaderConfig) -> list[ThemeCard]:
    """대장이 같고 +leading_chg 종목이 작은 쪽 S5의 절반 이상 겹치면 카드 하나로(주도 먼저, 그다음 V 큰 쪽)."""
    def strong(c: ThemeCard) -> set[str]:
        return {m.quote.code for m in c.members if (m.quote.change_rate or 0.0) >= cfg.leading_chg - 1e-9
                and not m.halted}
    kept: list[ThemeCard] = []
    for c in sorted(cards, key=lambda c: (not c.is_leading, -c.value_sum_krw, c.key)):
        sc = strong(c)
        for i, k in enumerate(kept):
            sk = strong(k)
            if k.leader.quote.code != c.leader.quote.code or not sc or not sk:
                continue
            if len(sc & sk) * 2 >= min(len(sc), len(sk)):
                kept[i] = replace(k, also_moved=k.also_moved + (c.name,) + c.also_moved)
                break
        else:
            kept.append(c)
    return kept


def _card_order(cards: list[ThemeCard], cfg: LeaderConfig) -> list[ThemeCard]:
    def sort_val(c: ThemeCard) -> float:
        return float(c.multiple or 0) if cfg.card_sort == "multiple" else float(c.value_sum_krw)
    return sorted(cards, key=lambda c: (0 if c.is_leading else 1 if (c.wrate or 0) >= 0 else 2, -sort_val(c), c.key))


def build_board_wide(top_quotes_all: Iterable[Quote], theme_quotes: Mapping[str, Quote], *,
                     kinds: Mapping[str, str], stock_themes: Mapping[str, list[str]], theme_names: Mapping[str, str],
                     rules: Iterable[MyThemeRule] = (), cfg: LeaderConfig = LeaderConfig(),
                     links: Links | None = None, halted: Iterable[str] = (),
                     avg_value: Mapping[str, float] | None = None) -> Board:
    """theme_wide 규칙(모듈 설명). top_quotes_all = ka10032 순서 시세, theme_quotes = 테마 구성 합집합 시세."""
    rules = list(rules)
    links = links or {}
    halted = set(halted)
    avg_value = avg_value or {}
    mine_names = my_theme_names(rules, links)

    def keys_of(code: str) -> tuple[tuple[str, ...], str, bool]:
        keys, source, touched = resolve(code, stock_themes.get(code, []), theme_names, rules, links=links,
                                        theme_source=cfg.theme_source, mine_names=mine_names, sector_cards=False)
        return keys, source, touched

    commons, excluded = [], []
    for q in top_quotes_all:
        if kinds.get(q.code, "common") == "common":
            commons.append(q)
        else:
            excluded.append(q.code)
    commons.sort(key=lambda q: (-(q.value_krw or 0), q.code))
    rank = {q.code: i for i, q in enumerate(commons[: cfg.rank_top], start=1)}

    quotes = dict(theme_quotes)
    for q in commons[: cfg.rank_top]:
        quotes[q.code] = q            # 상위 30은 ka10032·실시간 값이 더 새로움
    info: dict[str, tuple[tuple[str, ...], str, bool]] = {}
    groups: dict[str, list[Member]] = {}
    for code, q in quotes.items():
        if kinds.get(code, "common") != "common":
            continue
        keys, source, touched = keys_of(code)
        info[code] = (keys, source, touched)
        m = Member(q, rank.get(code, 0), keys, touched, source, halted=code in halted)
        for k in keys:
            groups.setdefault(k, []).append(m)

    def lkey(m: Member) -> tuple:
        return leader_key(m, cfg.limit_up_chg)

    cards: list[ThemeCard] = []
    for key, ms in groups.items():
        calc = [m for m in ms if not m.halted and (m.quote.value_krw or 0) > 0]
        if not calc:
            continue
        st = theme_stats(calc, avg_value, cfg)
        ordered = sorted(calc, key=lkey)
        cands = [m for m in ordered if (m.quote.value_krw or 0) >= cfg.leader_min_value_krw]
        leader = cands[0] if cands else ordered[0]
        rest = [m for m in ordered if m is not leader] + sorted([m for m in ms if m not in calc], key=lkey)
        misses = lead_misses(st, cfg)
        cards.append(ThemeCard(key, key_name(key, theme_names), tuple([leader] + rest), st["v"], st["s5"],
                               not misses, n=st["n"], multiple=st["m"], wrate=st["r"], up_ratio=st["b"],
                               limit_up=st["limit_up"], leader_low_value=not cands, misses=misses))
    if cfg.merge_overlap:
        cards = _overlap_merge(cards, cfg)
    strength = {c.key: (0 if c.is_leading else 1, -(c.wrate or 0), -c.value_sum_krw) for c in cards}
    cards = _card_order(cards, cfg)[: cfg.max_cards]

    def best(keys: tuple[str, ...]) -> str | None:
        ks = [k for k in keys if k in strength]
        return min(ks, key=lambda k: strength[k]) if ks else (keys[0] if keys else None)

    def finish(m: Member) -> Member:
        return replace(m, best_key=best(m.theme_keys))

    cards = [replace(c, members=tuple(finish(m) for m in c.members)) for c in cards]
    top_members = []
    for q in commons[: cfg.rank_top]:
        keys, source, touched = info.get(q.code) or keys_of(q.code)
        top_members.append(finish(Member(q, rank[q.code], keys, touched, source, halted=q.code in halted)))
    unthemed = [m for m in top_members if not m.theme_keys and (m.quote.change_rate or 0.0) >= cfg.min_chg - 1e-9]
    return Board(tuple(top_members), tuple(cards), tuple(sorted(unthemed, key=lkey)), tuple(excluded))


def make_board(top_quotes: Iterable[Quote], theme_quotes: Mapping[str, Quote] | None = None, *,
               kinds: Mapping[str, str], stock_themes: Mapping[str, list[str]], theme_names: Mapping[str, str],
               rules: Iterable[MyThemeRule] = (), cfg: LeaderConfig = LeaderConfig(),
               sectors: Mapping[str, str] | None = None, links: Links | None = None, halted: Iterable[str] = (),
               avg_value: Mapping[str, float] | None = None) -> Board:
    """config leader.rule에 따라 theme_wide 또는 top30."""
    if cfg.rule == "top30":
        return build_board(top_quotes, kinds=kinds, stock_themes=stock_themes, theme_names=theme_names, rules=rules,
                           cfg=cfg, sectors=sectors, links=links, avg_value=avg_value)
    return build_board_wide(top_quotes, theme_quotes or {}, kinds=kinds, stock_themes=stock_themes,
                            theme_names=theme_names, rules=rules, cfg=cfg, links=links, halted=halted,
                            avg_value=avg_value)


def visible_codes(board: Board, per_theme: int) -> list[str]:
    """중요 공시 ①·뉴스 대상: 카드 대장 + 주도 테마마다 등락률 상위 per_theme + 거래대금 상위 30."""
    codes = [c.leader.quote.code for c in board.cards]
    for c in board.cards:
        if c.is_leading:
            live = [m for m in c.members if not m.halted]
            live.sort(key=lambda m: -(m.quote.change_rate or 0.0))
            codes += [m.quote.code for m in live[:per_theme]]
    codes += [m.quote.code for m in board.top]
    return list(dict.fromkeys(codes))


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
