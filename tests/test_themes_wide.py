"""주도 테마 theme_wide 규칙(6-2단계): 테마 전체 구성 종목으로 V·M·R·B·S5 → 주도, 대장, 겹침 묶기, 카드 순서."""

from dataclasses import replace

import pytest

from goldkey.config import LeaderConfig
from goldkey.logic import themes as th
from goldkey.logic.themes import MyThemeRule, Quote

EOK = 100_000_000
CFG = LeaderConfig(rule="theme_wide")


def q(code, rate, value_eok, upper=None, price=10000):
    return Quote(code, f"종목{code}", price, rate, int(value_eok * EOK), upper_limit=upper)


def board(quotes, stock_themes, *, cfg=CFG, top=(), rules=(), links=None, halted=(), avg=None, names=None):
    names = names or {k: k for ks in stock_themes.values() for k in ks}
    return th.build_board_wide(list(top), {x.code: x for x in quotes}, kinds={}, stock_themes=stock_themes,
                               theme_names=names, rules=rules, cfg=cfg, links=links, halted=halted, avg_value=avg)


def leading_theme(n=5, rate=6.0, value=300):
    """n종목 모두 +rate%, 각 value억 → 주도(V = n×value억)."""
    return [q(f"A{i:05d}", rate, value) for i in range(n)]


def themes_for(quotes, key="T"):
    return {x.code: [key] for x in quotes}


# ------------------------------------------------------------------ 가중치 상한
def test_capped_weights_cut_a_big_stock_to_cap():
    w = th.capped_weights([90, 2, 2, 2, 2, 1, 1], 0.25)
    assert w[0] == pytest.approx(0.25) and sum(w) == pytest.approx(1)
    assert w[1] == pytest.approx(0.75 * 2 / 10)                 # 나머지는 거래대금 비례
    w = th.capped_weights([90, 4, 3, 2, 1], 0.25)                # 나눠 준 뒤 또 넘는 종목도 상한(반복)
    assert w[:2] == pytest.approx([0.25, 0.25]) and sum(w) == pytest.approx(1)
    assert th.capped_weights([90, 10, 5], 0.25) == pytest.approx([1 / 3] * 3)   # 상한 × 3 < 1 → 같은 가중치
    assert th.capped_weights([], 0.25) == []


def test_big_stock_does_not_dominate_r():
    qs = [q("A00000", -3.0, 900)] + [q(f"A0000{i}", 8.0, 25) for i in range(1, 5)]
    c = board(qs, themes_for(qs)).cards[0]
    # 가중치 상한 없으면 R ≈ (−3×900 + 8×100)/1000 = −1.9, 상한 25%면 −3×0.25 + 8×0.75 = 5.25
    assert c.wrate == pytest.approx(5.25)


# ------------------------------------------------------------------ 주도 경계값
@pytest.mark.parametrize("field, ok, bad", [
    ("lead_r", 6.0, 6.01),           # R = 6.0
    ("lead_b", 1.0, 1.01),           # B = 100%
    ("lead_s5", 5, 6),               # S5 = 5
    ("lead_v_krw", 1500 * EOK, 1500 * EOK + 1),   # V = 1,500억
    ("lead_min_n", 5, 6),            # n = 5
])
def test_leading_thresholds(field, ok, bad):
    qs = leading_theme()
    assert board(qs, themes_for(qs), cfg=replace(CFG, **{field: ok})).cards[0].is_leading
    c = board(qs, themes_for(qs), cfg=replace(CFG, **{field: bad})).cards[0]
    assert not c.is_leading and c.misses


def test_small_theme_needs_min_n():
    qs = [q("A00001", 9.0, 600), q("A00002", 8.0, 600), q("A00003", 1.0, 100)]
    c = board(qs, themes_for(qs)).cards[0]
    assert not c.is_leading and c.misses == ("종목 3<4",)
    assert board(qs, themes_for(qs), cfg=replace(CFG, lead_min_n=3)).cards[0].is_leading


def test_up_ratio_and_s5_and_limit_up():
    qs = [q("A1", 30.0, 500, upper=13000, price=13000), q("A2", 5.0, 300), q("A3", 0.0, 300), q("A4", -1.0, 300),
          q("A5", 29.6, 100)]
    c = board(qs, themes_for(qs)).cards[0]
    assert c.up_ratio == pytest.approx(0.6) and c.up_strong == 3 and c.limit_up == 2 and c.n == 5


# ------------------------------------------------------------------ 거래정지·M
def test_halted_and_zero_value_excluded_from_calc():
    qs = leading_theme(4) + [q("H1", -10.0, 500), q("Z1", -5.0, 0)]
    c = board(qs, themes_for(qs), halted={"H1"}).cards[0]
    assert c.n == 4 and c.up_ratio == 1.0 and c.is_leading
    assert [m.quote.code for m in c.members][-2:] and {m.quote.code for m in c.members if m.halted} == {"H1"}


def test_multiple_skips_stocks_without_average():
    qs = [q("A1", 6, 400), q("A2", 6, 400), q("NEW", 6, 400)]
    c = board(qs, themes_for(qs), avg={"A1": 100 * EOK, "A2": 300 * EOK}).cards[0]
    assert c.multiple == pytest.approx(2.0)                      # (400+400)/(100+300), 새 종목은 양쪽에서 뺌
    assert board(qs, themes_for(qs)).cards[0].multiple is None


# ------------------------------------------------------------------ 대장
def test_leader_limit_up_tie_by_value_and_min_value():
    qs = [q("A1", 29.9, 200, upper=13000, price=13000), q("A2", 30.0, 900, upper=13000, price=13000),
          q("A3", 31.0, 50), q("A4", 5.0, 300)]                   # A3 등락률 1위지만 100억 미만
    c = board(qs, themes_for(qs)).cards[0]
    assert c.leader.quote.code == "A2" and not c.leader_low_value
    small = [q("S1", 9.0, 50), q("S2", 7.0, 80)]
    c = board(small, themes_for(small)).cards[0]
    assert c.leader.quote.code == "S1" and c.leader_low_value     # 전원 100억 미만 → 1위 + 표시


# ------------------------------------------------------------------ 테마 구성·여러 테마
def test_stock_in_several_my_themes_counts_in_each_and_row_shows_strongest():
    rules = [MyThemeRule("A00000", "강함", "assign"), MyThemeRule("A00000", "약함", "assign")]
    strong = leading_theme(5)
    weak = [q(f"W{i}", -1.0, 100) for i in range(4)]
    rules += [MyThemeRule(x.code, "강함", "assign") for x in strong[1:]]
    rules += [MyThemeRule(x.code, "약함", "assign") for x in weak]
    b = board(strong + weak, {}, rules=rules, top=[strong[0]], cfg=replace(CFG, merge_overlap=False))
    cards = {c.name: c for c in b.cards}
    assert "A00000" in {m.quote.code for m in cards["강함"].members} | {m.quote.code for m in cards["약함"].members}
    assert any(m.quote.code == "A00000" for m in cards["약함"].members)       # 두 테마 모두에 들어감
    assert b.top[0].best_key == "my:강함"


def test_my_first_uses_kiwoom_only_for_stocks_without_my_theme_and_my_only_drops_it():
    qs = leading_theme(5)
    rules = [MyThemeRule("A00000", "내테마", "assign")]
    b = board(qs, {x.code: ["K1"] for x in qs}, rules=rules, names={"K1": "키움1"})
    names = {c.name: c for c in b.cards}
    assert names["키움1"].n == 4 and names["내테마"].n == 1                 # 내 테마 종목은 키움 테마에서 빠짐
    b = board(qs, {x.code: ["K1"] for x in qs}, rules=rules, names={"K1": "키움1"},
              cfg=replace(CFG, theme_source="my_only"))
    assert [c.name for c in b.cards] == ["내테마"]


def test_no_sector_cards_and_unthemed_top_stock():
    t = q("X1", 9.0, 900)
    b = th.build_board_wide([t], {}, kinds={}, stock_themes={}, theme_names={}, cfg=CFG)
    assert b.cards == () and [m.quote.code for m in b.unthemed] == ["X1"]


# ------------------------------------------------------------------ 카드 순서·상한·겹침
def test_card_order_leading_then_positive_by_value_then_negative():
    lead = leading_theme(5, value=300)                                         # V 1,500억, 주도
    pos_small = [q(f"P{i}", 1.0, 100) for i in range(4)]                      # R +1, V 400억
    neg_big = [q(f"N{i}", -2.0, 2000) for i in range(4)]                      # R −2, V 8,000억
    pos_big = [q(f"B{i}", 0.5, 500) for i in range(4)]                        # R +0.5, V 2,000억
    st = {**themes_for(lead, "L"), **themes_for(pos_small, "PS"), **themes_for(neg_big, "NB"),
          **themes_for(pos_big, "PB")}
    b = board(lead + pos_small + neg_big + pos_big, st)
    assert [c.key for c in b.cards] == ["L", "PB", "PS", "NB"]
    b = board(lead + pos_small + neg_big + pos_big, st, cfg=replace(CFG, max_cards=2))
    assert [c.key for c in b.cards] == ["L", "PB"]
    avg = {x.code: 10 * EOK for x in pos_small} | {x.code: 1000 * EOK for x in pos_big}
    b = board(lead + pos_small + neg_big + pos_big, st, avg=avg, cfg=replace(CFG, card_sort="multiple"))
    assert [c.key for c in b.cards][:3] == ["L", "PS", "PB"]                   # M: PS 10배 > PB 0.5배


def overlap_quotes():
    common = [q("C0", 15.0, 800)] + [q(f"C{i}", 7.0, 200) for i in range(1, 4)]   # 대장 C0, +5% 4종목
    extra = [q("E1", 6.0, 300), q("E2", 1.0, 300)]
    return common, extra


def test_overlap_merge_same_leader_and_half_strong_overlap():
    common, extra = overlap_quotes()
    st = {x.code: ["BIG", "SMALL"] for x in common} | {"E1": ["BIG"], "E2": ["BIG"]}
    b = board(common + extra, st, names={"BIG": "자동차 전장화", "SMALL": "그린카"})
    assert [c.name for c in b.cards] == ["자동차 전장화"] and b.cards[0].also_moved == ("그린카",)
    off = board(common + extra, st, names={"BIG": "자동차 전장화", "SMALL": "그린카"},
                cfg=replace(CFG, merge_overlap=False))
    assert len(off.cards) == 2


def test_no_merge_when_leader_differs_or_overlap_below_half():
    common, extra = overlap_quotes()
    other = [q("O0", 20.0, 900)] + [q(f"O{i}", 6.0, 200) for i in range(1, 4)]
    st = {x.code: ["BIG"] for x in common + extra} | {x.code: ["SMALL"] for x in other} | {"C1": ["BIG", "SMALL"]}
    b = board(common + extra + other, st)
    assert {c.key for c in b.cards} == {"BIG", "SMALL"}                       # 대장 다름
    st2 = {x.code: ["BIG"] for x in common + extra} | {"C0": ["BIG", "SMALL"]} | \
        {x.code: ["SMALL"] for x in other[1:]}                                # 대장 C0 같음, +5% 겹침 1/4
    b = board(common + extra + other, st2)
    assert {c.key for c in b.cards} == {"BIG", "SMALL"}


def test_merged_cards_use_one_slot_and_keep_leading():
    common, extra = overlap_quotes()
    st = {x.code: ["BIG", "SMALL", "THIRD"] for x in common} | {"E1": ["BIG"], "E2": ["BIG"]}
    others = [q(f"Z{i}", 1.0, 50) for i in range(4)]
    st |= {x.code: ["Z"] for x in others}
    b = board(common + extra + others, st, cfg=replace(CFG, max_cards=2))
    assert [c.key for c in b.cards] == ["BIG", "Z"] and set(b.cards[0].also_moved) == {"SMALL", "THIRD"}
    assert b.cards[0].is_leading


# ------------------------------------------------------------------ 보이는 종목·옛 규칙
def test_visible_codes_leaders_top5_per_leading_theme_and_top30():
    lead = leading_theme(8)
    lead = [replace(x, change_rate=6.0 + i) for i, x in enumerate(lead)]
    other = [q(f"P{i}", 1.0, 100) for i in range(4)]
    top = [q("T1", 2.0, 5000)]
    b = board(lead + other, {**themes_for(lead, "L"), **themes_for(other, "P")}, top=top)
    vis = th.visible_codes(b, 5)
    assert set(vis) == {"A00007", "A00006", "A00005", "A00004", "A00003", b.cards[1].leader.quote.code, "T1"}


def test_make_board_top30_rule_matches_old_build_board():
    qs = [q("A1", 6.0, 900), q("A2", 5.5, 800), q("A3", 5.1, 700)]
    st = {x.code: ["T"] for x in qs}
    old = th.build_board(qs, kinds={}, stock_themes=st, theme_names={"T": "T"}, cfg=LeaderConfig(rule="top30"))
    new = th.make_board(qs, {}, kinds={}, stock_themes=st, theme_names={"T": "T"}, cfg=LeaderConfig(rule="top30"))
    assert [(c.key, c.is_leading, c.up_strong) for c in new.cards] == [(c.key, c.is_leading, c.up_strong)
                                                                     for c in old.cards] == [("T", True, 3)]
    assert new.cards[0].n == 3 and new.cards[0].wrate is not None


def test_csv_import_keeps_one_stock_in_two_my_themes(tmp_path):
    from goldkey.db.store import Store
    from goldkey.logic.my_theme_csv import parse
    with Store(tmp_path / "m.db") as s:
        from goldkey.db.store import StockRow
        s.upsert_stocks([StockRow("005930", "삼성전자", "KOSPI", "0", "common")])
        rows, errors = parse("종목코드,테마,동작\n005930,반도체,넣기\n005930,HBM,넣기\n", s.stock_names_kinds())
        assert errors == []
        s.import_my_themes([(r.code, r.theme_name, r.action, r.memo) for r in rows])
        assert sorted(r["theme_name"] for r in s.my_themes()) == ["HBM", "반도체"]


def test_merge_keeps_leading_card_over_bigger_non_leading():
    """주도 아닌 큰 테마(종목 많고 R 낮음)가 대장이 같은 주도 테마를 삼키지 않는다: 주도 카드가 남는다."""
    lead = [q("L0", 15.0, 800)] + [q(f"L{i}", 7.0, 200) for i in range(1, 4)]      # 주도
    flat = [q(f"F{i}", -0.5, 900) for i in range(10)]                               # 크지만 R < 0
    st = {x.code: ["SMALL", "BIG"] for x in lead} | {x.code: ["BIG"] for x in flat}
    b = board(lead + flat, st, names={"SMALL": "시스템반도체", "BIG": "라이징스타"})
    assert [(c.name, c.is_leading, c.also_moved) for c in b.cards] == [("시스템반도체", True, ("라이징스타",))]
