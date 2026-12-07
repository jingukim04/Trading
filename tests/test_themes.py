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
    assert by == {"my:원전": ["A", "B"], "my:로봇": ["C"]}      # B는 키움 '원전'이 내 테마 '원전'에 자동 연결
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


SECT = {"S1": "IT 서비스", "S2": "IT 서비스", "S3": "IT 서비스", "S4": "IT 서비스", "K1": "전기/전자"}


def test_unthemed_go_to_sector_card_not_leading_by_default():
    quotes = [q("S1", 22.0, 900), q("S2", 10.0, 800), q("S3", 6.0, 700), q("NX", 7.0, 600), q("K1", 5.0, 500)]
    b = build_board(quotes, kinds={}, stock_themes={"K1": ["T1"]}, theme_names={"T1": "반도체"},
                    sectors=SECT | {"NX": ""})
    names = {c.name: c for c in b.cards}
    sec = names["업종: IT 서비스"]
    assert sec.kind == "sector" and len(sec.members) == 3 and sec.up_strong == 3
    assert not sec.is_leading and not b.leading and is_rest_day(b)       # 기본: 주도·알림·쉬는 날 판정 제외
    assert names["반도체"].kind == "kiwoom"                               # 키움 테마가 있으면 업종보다 먼저
    assert [m.quote.code for m in b.unthemed] == ["NX"]                   # 업종도 없으면 테마 없음
    prev = build_board([q("S1", 1.0, 900)], kinds={}, stock_themes={}, theme_names={}, sectors=SECT)
    assert changes(prev, b) == []                                         # 업종 카드는 알림 없음


def test_sector_can_lead_and_switch_off():
    quotes = [q("S1", 22.0, 900), q("S2", 10.0, 800), q("S3", 6.0, 700)]
    on = build_board(quotes, kinds={}, stock_themes={}, theme_names={}, sectors=SECT,
                     cfg=LeaderConfig(sector_can_lead=True))
    assert on.leading and on.leading[0].name == "업종: IT 서비스"
    off = build_board(quotes, kinds={}, stock_themes={}, theme_names={}, sectors=SECT,
                      cfg=LeaderConfig(sector_cards=False))
    assert off.cards == () and len(off.unthemed) == 3


def test_exclude_all_kiwoom_themes_falls_back_to_sector():
    quotes = [q("K1", 6.0, 900)]
    b = build_board(quotes, kinds={}, stock_themes={"K1": ["T1"]}, theme_names={"T1": "반도체"},
                    rules=[MyThemeRule("K1", "반도체", "exclude")], sectors=SECT)
    assert [c.name for c in b.cards] == ["업종: 전기/전자"]


def test_tiers_my_first():
    # A: 내 테마 직접, B: 키움 T1(반도체장비)을 내 테마 '반도체'에 연결, C: 연결 안 된 키움 T3, D: 숨긴 키움 T2 → 업종
    themes = {"B": ["T1"], "C": ["T3"], "D": ["T2"], "E": []}
    rules = [MyThemeRule("A", "반도체", "assign")]
    links = {"반도체장비": ("link", "반도체"), "HBM": ("hide", None)}
    quotes = [q("A", 6, 100), q("B", 6, 90), q("C", 6, 80), q("D", 6, 70), q("E", 6, 60)]
    b = build_board(quotes, kinds={}, stock_themes=themes, theme_names=NAMES, rules=rules, links=links,
                    sectors={"D": "화학"})
    src = {m.quote.code: m.source for m in b.top}
    assert src == {"A": "my", "B": "linked", "C": "kiwoom", "D": "sector", "E": "none"}
    by = {c.key: [m.quote.code for m in c.members] for c in b.cards}
    assert by == {"my:반도체": ["A", "B"], "T3": ["C"], "sector:화학": ["D"]}
    assert [m.quote.code for m in b.unclassified] == ["C", "D", "E"]


def test_my_only_skips_unlinked_kiwoom():
    themes = {"B": ["T1"], "C": ["T3"]}
    links = {"반도체장비": ("link", "반도체")}
    b = build_board([q("B", 6, 90), q("C", 6, 80)], kinds={}, stock_themes=themes, theme_names=NAMES,
                    links=links, sectors={"C": "전기"}, cfg=LeaderConfig(theme_source="my_only"))
    assert {m.quote.code: m.source for m in b.top} == {"B": "linked", "C": "sector"}


def test_unclassified_ignores_change_rate():
    b = build_board([q("A", 1.0, 100)], kinds={}, stock_themes={}, theme_names=NAMES)
    assert [m.quote.code for m in b.unclassified] == ["A"] and b.cards == ()


def test_theme_source_must_be_known(tmp_path):
    import pytest as _pt
    import yaml

    from goldkey.config import CONFIG_PATH, ConfigError, load_config
    raw = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    raw["leader"]["theme_source"] = "kiwoom_first"
    p = tmp_path / "c.yaml"
    p.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    with _pt.raises(ConfigError):
        load_config(p)
    raw["leader"]["theme_source"] = "my_only"
    p.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    assert load_config(p).leader.theme_source == "my_only"


def test_limit_up_leader_by_value():
    # 2026-12-07: 파이오링크 +30.00%(131억)와 한국정보인증 +29.93%(2,462억) → 상한가끼리는 거래대금 큰 쪽이 대장
    themes = {"170790": ["T1"], "053300": ["T1"], "C": ["T1"]}
    b = board([q("170790", 30.00, 131, "파이오링크"), q("053300", 29.93, 2462, "한국정보인증"), q("C", 12.0, 5000)],
              themes)
    assert [m.quote.name for m in b.cards[0].members][:2] == ["한국정보인증", "파이오링크"]
    assert b.cards[0].members[2].quote.code == "C"              # 상한가 아래는 거래대금이 커도 뒤
    # 상한가 미만끼리는 등락률 순 그대로
    b = board([q("A", 29.4, 10), q("B", 20.0, 9999)], {"A": ["T1"], "B": ["T1"]})
    assert b.cards[0].leader.quote.code == "A"
    # 기준값은 config
    b = board([q("A", 30.0, 10), q("B", 25.0, 9999)], {"A": ["T1"], "B": ["T1"]}, cfg=LeaderConfig(limit_up_chg=25.0))
    assert b.cards[0].leader.quote.code == "B"
