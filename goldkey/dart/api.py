"""DART API별 얇은 함수. 응답 필드는 공식 개발가이드(2026-12-08 확인, docs/design.md 4장)와 실제 응답 기준.

- fnlttMultiAcnt.json(다중회사 주요계정): corp_code 쉼표로 최대 100, bsns_year, reprt_code.
  응답에 corp_code가 없어 stock_code로 종목을 잇는다. 금액은 '1,234' 문자열(원).
- accnutAdtorNmNdAdtOpinion.json(회계감사인의 명칭 및 감사의견): 회사 1개씩. bsns_year 필드는
  '제57기 \\n(당기)'처럼 당기·전기·전전기를 구분하는 문자열.
"""

from __future__ import annotations

from collections.abc import Sequence

from goldkey.dart.client import DartClient
from goldkey.logic.finance import AccountRow, AuditRow, parse_amount

MULTI_ACNT = "fnlttMultiAcnt.json"
AUDIT = "accnutAdtorNmNdAdtOpinion.json"
CORP_CODE = "corpCode.xml"


async def multi_accounts(client: DartClient, corp_codes: Sequence[str], bsns_year: str,
                         reprt_code: str) -> list[AccountRow]:
    if not 1 <= len(corp_codes) <= 100:
        raise ValueError("corp_code는 1~100개(status 021)")
    rows = await client.get(MULTI_ACNT, {"corp_code": ",".join(corp_codes), "bsns_year": bsns_year,
                                         "reprt_code": reprt_code})
    return [AccountRow(
        stock_code=str(r.get("stock_code") or "").strip(),
        bsns_year=str(r.get("bsns_year") or bsns_year).strip(),
        reprt_code=str(r.get("reprt_code") or reprt_code).strip(),
        rcept_no=str(r.get("rcept_no") or "").strip(),
        fs_div=str(r.get("fs_div") or "").strip().upper(),
        sj_div=str(r.get("sj_div") or "").strip().upper(),
        account_nm=str(r.get("account_nm") or "").strip(),
        thstrm_dt=str(r.get("thstrm_dt") or ""),
        thstrm_amount=parse_amount(r.get("thstrm_amount")),
        thstrm_add_amount=parse_amount(r.get("thstrm_add_amount")),
        frmtrm_amount=parse_amount(r.get("frmtrm_amount")),
    ) for r in rows]


async def audit_rows(client: DartClient, corp_code: str, bsns_year: str,
                     reprt_code: str = "11011") -> list[AuditRow]:
    rows = await client.get(AUDIT, {"corp_code": corp_code, "bsns_year": bsns_year, "reprt_code": reprt_code})
    return [AuditRow(
        rcept_no=str(r.get("rcept_no") or "").strip(),
        bsns_year=str(r.get("bsns_year") or ""),
        adtor=str(r.get("adtor") or ""),
        adt_opinion=str(r.get("adt_opinion") or ""),
        emphs_matter=str(r.get("emphs_matter") or ""),
        spcmnt_matter=str(r.get("adt_reprt_spcmnt_matter") or ""),
    ) for r in rows]
