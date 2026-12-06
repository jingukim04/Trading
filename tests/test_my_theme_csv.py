from goldkey.logic import my_theme_csv as mc

STOCKS = {"005930": ("삼성전자", "common"), "000660": ("SK하이닉스", "common"),
          "111111": ("동명", "common"), "222222": ("동명", "common"), "005935": ("삼성전자우", "preferred")}


def test_parse_header_names_actions_and_errors():
    text = ("종목코드,테마,동작,메모\n"
            "5930,반도체,넣기,메모1\n"          # 앞자리 0 빠진 코드
            "SK하이닉스,HBM,,\n"                # 이름, 동작 빈칸 → 넣기
            "000660,반도체_생산,빼기,\n"
            "동명,X,넣기,\n"                    # 동명이인
            "없는종목,X,넣기,\n"
            "005930,,넣기,\n"
            "005930,반도체,몰라,\n"
            "5930,반도체,assign,\n"            # 중복
            "\n")
    rows, errs = mc.parse(text, STOCKS)
    assert [(r.code, r.theme_name, r.action, r.memo) for r in rows] == [
        ("005930", "반도체", "assign", "메모1"), ("000660", "HBM", "assign", ""), ("000660", "반도체_생산", "exclude", "")]
    want = [(5, "이름 '동명'"), (6, "'없는종목'"), (7, "테마 칸이 비어"), (8, "동작 '몰라'"), (9, "앞 줄과 같은")]
    assert [e.line for e in errs if e.skip] == [7]                  # 빈 테마는 오류가 아니라 건너뜀
    pv = mc.preview(rows, errs, [], replace=False)
    assert len(pv.errors) == 4 and [e.line for e in pv.skipped] == [7]
    assert [e.line for e in errs] == [w[0] for w in want]
    assert all(e.reason.startswith(w[1]) for e, w in zip(errs, want))


def test_decode_bom_and_cp949():
    assert mc.decode("﻿종목코드".encode("utf-8")) == "종목코드"
    assert mc.decode("종목코드,테마".encode("cp949")) == "종목코드,테마"


def test_preview_and_export_roundtrip():
    rows, errs = mc.parse("005930,반도체,넣기,a\n000660,HBM,넣기,\n", STOCKS)
    existing = [{"code": "005930", "theme_name": "반도체", "action": "assign", "memo": ""}]
    pv = mc.preview(rows, errs, existing, replace=False)
    assert len(pv.add) == 1 and len(pv.update) == 1
    assert len(mc.preview(rows, errs, existing, replace=True).add) == 2
    out = mc.export([{"code": "005930", "theme_name": "반도체", "action": "exclude", "memo": "m"}])
    assert out == "종목코드,테마,동작,메모\n005930,반도체,빼기,m\n"
    back, _ = mc.parse(out, STOCKS)
    assert back[0].action == "exclude"


def test_export_unclassified_then_import_skips_blank():
    out = mc.export_unclassified([{"code": "005930", "name": "삼성전자", "best_rank": 2, "max_chg": -4.9,
                                   "hint": "키움: 반도체_생산"}])
    assert out.splitlines()[1] == "005930,,넣기,삼성전자 · 최고 2위 · 최고 -4.90% · 키움: 반도체_생산"
    rows, errs = mc.parse(out, STOCKS)
    assert rows == [] and [e.skip for e in errs] == [True]
