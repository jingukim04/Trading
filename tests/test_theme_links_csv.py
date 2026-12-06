from goldkey.logic import theme_links_csv as lc

KIWOOM = ["반도체_생산", "2차전지", "코스닥_라이징스타"]


def test_parse_link_hide_and_errors():
    text = ("키움테마,내테마,동작,메모\n"
            "반도체_생산,반도체,연결,a\n"
            "코스닥_라이징스타,,숨김,\n"
            "없는테마,X,연결,\n"
            "2차전지,,연결,\n"
            "2차전지,배터리,몰라,\n"
            "반도체_생산,반도체,,\n")
    rows, errs = lc.parse(text, KIWOOM)
    assert [(r.kiwoom_name, r.action, r.my_theme) for r in rows] == [
        ("반도체_생산", "link", "반도체"), ("코스닥_라이징스타", "hide", None)]
    assert [e.line for e in errs] == [4, 5, 6, 7]


def test_export_roundtrip():
    out = lc.export([{"kiwoom_name": "반도체_생산", "action": "link", "my_theme": "반도체", "memo": ""},
                     {"kiwoom_name": "2차전지", "action": "hide", "my_theme": None, "memo": "m"}])
    rows, errs = lc.parse(out, KIWOOM)
    assert not errs and [(r.action, r.my_theme) for r in rows] == [("link", "반도체"), ("hide", None)]
