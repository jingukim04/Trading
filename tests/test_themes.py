from goldkey.config import LeaderConfig
from goldkey.logic.themes import AlertGate, MyThemeRule, Quote, build_board, changes, is_rest_day

NAMES = {"T1": "반도체장비", "T2": "HBM", "T3": "전선", "T4": "원전"}


def q(code, chg, value_eok, name=None):
    return Quote(code, name or f"종목{code}", 1000, chg, value_eok * 100_000_000)


def board(quotes, themes, kinds=None, rules=(), cfg=LeaderConfig()):
    return build_board(quotes, kinds=kinds or {}, stock_themes=themes, theme_names=NAMES, rules=rules, cfg=cfg)


def test_only_common_top30_and_min_change():
    quotes = [q(f"{i:06d}", 5.0, 1000 - i) for i in range(35)] + [q("069500", 9.0, 5000, "KODEX 200")]
    b = board(quotes, {}, kinds={"069500": "etf"})
    assert len(b.top) == 30 and b.top[0].quote.code == "000000" and b.excluded == ("069500",)
    assert all(m.quote.code != "069500" for m in b.top)
    b2 = board([q("A", 3.99, 100), q("B", 4.0, 90)], {"A": ["T1"], "B": ["T1"]})
    assert [m.quote.code for m in b2.cards[0].members] == ["B"]


def test_multi_theme_goes_to_theme_with_most_co_risers_then_value():
    themes = {"A": ["T1", "T2"], "B": ["T2"], "C": ["T2"], "D": ["T1"]}
    b = board([q("A", 6, 100), q("B", 6, 50), q("C", 6, 40), q("D", 6, 30)], themes)
    by = {c.key: [m.quote.code for m in c.members] for c in b.cards}
    assert by == {"T2": ["A", "B", "C"], "T1": ["D"]}          # T2(3개) > T1(2개)
    # 함께 든 수가 같으면 합산 거래대금 큰 테마
    b = board([q("A", 6, 100), q("B", 6, 10), q("D", 6, 50)], {"A": ["T1", "T2"], "B": ["T2"], "D": ["T1"]})
    assert {c.key: [m.quote.code for m in c.members] for c in b.cards}["T1"] == ["A", "D"]


def test_leader_tie_by_value_and_leading_boundary():
    themes = {c: ["T1"] for c in "ABCD"}
    b = board([q("A", 7.0, 100), q("B", 7.0, 200), q("C", 5.0, 50), q("D", 4.5, 50)], themes)
    card = b.cards[0]
    assert card.leader.quote.code == "B" and card.up_strong == 3 and card.is_leading
    b = board([q("A", 7.0, 100), q("B", 7.0, 200), q("C", 4.99, 50)], themes)
    assert not b.cards[0].is_leading and is_rest_day(b)


def test_cards_sorted_by_value_sum_and_unthemed():
    b = board([q("A", 6, 100), q("B", 6, 300), q("X", 9, 999)], {"A": ["T1"], "B": ["T3"]})
    assert [c.key for c in b.cards] == ["T3", "T1"]
    assert [m.quote.code for m in b.unthemed] == ["X"]


def test_my_dict_assign_exclude_and_new_name():
    themes = {"A": ["T1"], "B": ["T1", "T4"], "C": ["T1"]}
    rules = [MyThemeRule("A", "원전", "assign"), MyThemeRule("B", "반도체장비", "exclude"),
             MyThemeRule("C", "로봇", "assign")]
    b = board([q("A", 6, 100), q("B", 6, 90), q("C", 6, 80)], themes, rules=rules)
    by = {c.key: [m.quote.code for m in c.members] for c in b.cards}
    assert by == {"T4": ["A", "B"], "my:로봇": ["C"]}
    assert [c.name for c in b.cards if c.key == "my:로봇"] == ["로봇"]
    assert all(m.by_my_dict for m in b.top)


def test_min_card_members():
    b = board([q("A", 6, 100), q("B", 6, 90), q("C", 6, 80)], {"A": ["T1"], "B": ["T1"], "C": ["T3"]},
              cfg=LeaderConfig(min_card_members=2))
    assert [c.key for c in b.cards] == ["T1"]


def test_changes_and_cooldown():
    themes = {c: ["T1"] for c in "ABC"}
    b0 = board([q("A", 6, 100), q("B", 6, 90), q("C", 4, 80)], themes)
    b1 = board([q("A", 6, 100), q("B", 6, 90), q("C", 6, 80)], themes)
    b2 = board([q("A", 6, 100), q("B", 9, 90), q("C", 6, 80)], themes)
    assert changes(None, b1) == []
    assert [c.kind for c in changes(b0, b1)] == ["leading_new"]
    ch = changes(b1, b2)
    assert [c.kind for c in ch] == ["leader_change"] and "종목A → 종목B" in ch[0].message
    assert [c.kind for c in changes(b2, b0)] == ["leading_gone"]
    gate = AlertGate(60)
    assert gate.allow("k", 0) and not gate.allow("k", 59) and gate.allow("k", 60) and gate.allow("j", 1)
