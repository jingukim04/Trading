"""재무 탈락 판정(CLAUDE.md '재무 탈락'). 호출 없는 순수 함수.

- 영업손실 2년: 가장 최근 사업보고서(11011) 하나의 당기·전기 영업이익이 둘 다 0 미만.
  '가장 최근'은 bsns_year가 아니라 당기 기말일(thstrm_dt)로 고른다 → 결산월이 12월이 아닌 회사도 같은 규칙.
- 자본잠식: 분기·반기·사업보고서 중 기말일이 가장 늦은(자본총계·자본금이 있는) 보고서에서
  잠식률 = 1 − 자본총계/자본금 > capital_impair_min_ratio 이고 자본총계 < 자본금.
- 감사의견: 최근 사업보고서의 당기 감사의견이 적정이 아니면(한정·부적정·의견거절). 여러 줄이면 하나라도 비적정이면.
  강조사항의 '계속기업'은 탈락이 아니라 경고(going_concern).
- 흑자전환: 영업손실 2년이어도 그 사업보고서 기말일 뒤 가장 최근 분기·반기 보고서의 올해 누적 영업이익이 0보다 크면
  탈락이 아니라 경고(turnaround).
- 감사의견 자료 없음: 받았는데 당기 의견이 없거나 '-'(현대차·대한항공 등)면 확인 불가로 세지 않고 audit: null,
  note '감사의견 자료 없음'. 비적정 의견은 관리종목·매매정지로 이어져 관리종목 검사가 대신 거른다.
- 관리종목: stocks.is_managed.
- 계정은 연결(CFS) 우선, 없으면 별도(OFS).
- 자료가 없거나 모자라면 탈락시키지 않고 status=unknown('재무 확인 불가')으로 통과.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date

ANNUAL, Q3, HALF, Q1 = "11011", "11014", "11012", "11013"
REPORT_NAME = {ANNUAL: "사업보고서", Q3: "3분기", HALF: "반기", Q1: "1분기"}

ACC_REVENUE = "매출액"
ACC_OP = "영업이익"
ACC_NET_PREFIX = "당기순이익"         # 실제 응답은 '당기순이익(손실)'(2026-12-08 삼성전자)
ACC_EQUITY = "자본총계"
ACC_CAPITAL = "자본금"

FAIL_LABEL = {"op_loss_2y": "영업손실 2년", "capital_impair": "자본잠식", "audit": "감사의견 비적정",
              "managed": "관리종목"}
UNKNOWN_LABEL = {"no_corp_code": "DART 고유번호 없음(외국기업 등)", "no_annual": "사업보고서 없음",
                 "no_op_income": "영업이익 없음", "no_capital": "자본총계·자본금 없음",
                 "no_audit": "감사의견 없음"}
NOTE_NO_AUDIT = "감사의견 자료 없음"
WARN_LABEL = {"going_concern": "계속기업 불확실성", "turnaround": "흑자전환"}
BAD_OPINIONS = ("의견거절", "부적정", "한정")     # 앞쪽이 더 나쁨


# ------------------------------------------------------------------ 요청 계획
def request_plan(today: date) -> list[tuple[str, str]]:
    """(bsns_year, reprt_code) 목록. 사업보고서는 올해·작년·재작년, 분기·반기·1분기는 올해·작년.

    1~3월에는 12월 결산 회사의 직전 사업보고서가 재작년 bsns_year(예: 2027-02 → 2025)이고
    직전 3분기 보고서가 작년(2026)이라 이만큼 받아야 빈틈이 없다.
    """
    y = today.year
    plan = [(str(y - i), ANNUAL) for i in range(3)]
    plan += [(str(y - i), r) for i in range(2) for r in (Q3, HALF, Q1)]
    return plan


# ------------------------------------------------------------------ 응답 → 보고서
@dataclass(frozen=True)
class AccountRow:
    """fnlttMultiAcnt 응답 한 줄(필요한 필드만). 금액은 원, 빈 값은 None."""
    stock_code: str
    bsns_year: str
    reprt_code: str
    rcept_no: str
    fs_div: str            # CFS / OFS
    sj_div: str            # BS / IS
    account_nm: str
    thstrm_dt: str
    thstrm_amount: int | None
    thstrm_add_amount: int | None = None
    frmtrm_amount: int | None = None


@dataclass(frozen=True)
class FinReport:
    code: str
    bsns_year: str
    reprt_code: str
    period_end: date | None
    rcept_no: str | None = None
    fs_div_op: str | None = None
    fs_div_bs: str | None = None
    revenue: int | None = None
    op_income: int | None = None
    op_income_prev: int | None = None
    net_income: int | None = None
    total_equity: int | None = None
    capital_stock: int | None = None

    @property
    def sort_end(self) -> date:
        return self.period_end or date(int(self.bsns_year), 12, 31)

    @property
    def label(self) -> str:
        return f"{self.bsns_year} {REPORT_NAME.get(self.reprt_code, self.reprt_code)}"


_AMOUNT_JUNK = re.compile(r"[,\s원]")
_DATE_RE = re.compile(r"(\d{4})[.\-/](\d{1,2})[.\-/](\d{1,2})")


def parse_amount(s: object) -> int | None:
    """'1,234' → 1234, '-1,234'·'(1,234)' → -1234, ''·'-' → None."""
    if s is None:
        return None
    t = _AMOUNT_JUNK.sub("", str(s))
    if t in ("", "-"):
        return None
    neg = t.startswith("(") and t.endswith(")")
    if neg:
        t = t[1:-1]
    try:
        v = int(float(t)) if "." in t else int(t)
    except ValueError:
        return None
    return -v if neg else v


def parse_period_end(s: str | None) -> date | None:
    """'2025.12.31 현재' / '2025.01.01 ~ 2025.12.31' → 마지막 날짜."""
    found = _DATE_RE.findall(s or "")
    if not found:
        return None
    y, m, d = found[-1]
    try:
        return date(int(y), int(m), int(d))
    except ValueError:
        return None


def _pick(rows: list[AccountRow], name: str, *, prefix: bool = False) -> AccountRow | None:
    """연결(CFS) 우선, 없으면 별도(OFS). 값이 비어 있는 줄은 없는 것으로 본다."""
    for fs in ("CFS", "OFS"):
        for r in rows:
            if r.fs_div == fs and (r.account_nm.startswith(name) if prefix else r.account_nm.strip() == name):
                if r.thstrm_amount is not None:
                    return r
    return None


def build_reports(rows: Iterable[AccountRow]) -> list[FinReport]:
    """응답 줄을 (종목, 사업연도, 보고서)별 FinReport로 묶는다."""
    groups: dict[tuple[str, str, str], list[AccountRow]] = {}
    for r in rows:
        if r.stock_code:
            groups.setdefault((r.stock_code, r.bsns_year, r.reprt_code), []).append(r)
    out = []
    for (code, year, reprt), rs in groups.items():
        quarterly = reprt != ANNUAL

        def is_val(r: AccountRow | None) -> int | None:
            if r is None:
                return None
            # 분기·반기 손익은 3개월 값(thstrm)과 누적(thstrm_add)이 있다. 누적을 쓴다
            return r.thstrm_add_amount if quarterly and r.thstrm_add_amount is not None else r.thstrm_amount

        op = _pick(rs, ACC_OP)
        # 자본총계·자본금은 같은 재무제표에서(연결에 둘 다 있으면 연결, 아니면 별도)
        bs_fs = next((fs for fs in ("CFS", "OFS")
                      if any(r.fs_div == fs and r.account_nm.strip() == ACC_EQUITY and r.thstrm_amount is not None
                             for r in rs)
                      and any(r.fs_div == fs and r.account_nm.strip() == ACC_CAPITAL and r.thstrm_amount is not None
                              for r in rs)), None)
        eq = cap = None
        if bs_fs:
            eq = next(r for r in rs if r.fs_div == bs_fs and r.account_nm.strip() == ACC_EQUITY
                      and r.thstrm_amount is not None)
            cap = next(r for r in rs if r.fs_div == bs_fs and r.account_nm.strip() == ACC_CAPITAL
                       and r.thstrm_amount is not None)
        bs_any = next((r for r in rs if r.sj_div == "BS"), None)
        pe = parse_period_end(bs_any.thstrm_dt if bs_any else rs[0].thstrm_dt)
        out.append(FinReport(
            code=code, bsns_year=year, reprt_code=reprt, period_end=pe, rcept_no=rs[0].rcept_no or None,
            fs_div_op=op.fs_div if op else None, fs_div_bs=bs_fs,
            revenue=is_val(_pick(rs, ACC_REVENUE)), op_income=is_val(op),
            op_income_prev=op.frmtrm_amount if (op and not quarterly) else None,
            net_income=is_val(_pick(rs, ACC_NET_PREFIX, prefix=True)),
            total_equity=eq.thstrm_amount if eq else None, capital_stock=cap.thstrm_amount if cap else None,
        ))
    return out


# ------------------------------------------------------------------ 감사의견
@dataclass(frozen=True)
class AuditRow:
    """accnutAdtorNmNdAdtOpinion 응답 한 줄(필요한 필드만)."""
    rcept_no: str
    bsns_year: str          # '제57기 \n(당기)' 같은 문자열
    adtor: str
    adt_opinion: str
    emphs_matter: str = ""
    spcmnt_matter: str = ""


@dataclass(frozen=True)
class AuditOpinion:
    code: str
    bsns_year: str          # 요청한 사업연도
    rcept_no: str | None
    opinion_raw: str
    opinion: str | None     # 적정 / 한정 / 부적정 / 의견거절 / None(확인 불가)
    going_concern: bool = False
    auditor: str = ""


def normalize_opinion(raw: str | None) -> str | None:
    s = re.sub(r"\s", "", raw or "")
    if s in ("", "-"):
        return None
    if "부적정" in s:
        return "부적정"
    if "거절" in s:
        return "의견거절"
    if "한정" in s:
        return "한정"
    if "적정" in s:
        return "적정"
    return None


def combine_audit(code: str, bsns_year: str, rows: Sequence[AuditRow]) -> AuditOpinion | None:
    """당기 행만 본다. 여러 줄(연결·별도 등)이면 하나라도 비적정이면 그 의견(가장 나쁜 것)."""
    cur = [r for r in rows if "당기" in re.sub(r"\s", "", r.bsns_year)]
    if not cur:
        if rows and all(normalize_opinion(r.adt_opinion) is None for r in rows):
            # 줄은 왔는데 모두 '-'(2026-12-08 현대차·대한항공): 자료 없음으로 기록(원문 '-')
            return AuditOpinion(code=code, bsns_year=bsns_year, rcept_no=rows[0].rcept_no or None,
                                opinion_raw="-", opinion=None)
        return None
    ops = [normalize_opinion(r.adt_opinion) for r in cur]
    bad = [o for o in BAD_OPINIONS if o in ops]
    if bad:
        opinion: str | None = bad[0]
    elif "적정" in ops:
        opinion = "적정"
    else:
        opinion = None
    raws = list(dict.fromkeys(r.adt_opinion.strip() for r in cur if r.adt_opinion.strip()))
    gc = any("계속기업" in (r.emphs_matter or "") + (r.spcmnt_matter or "") for r in cur)
    auditors = list(dict.fromkeys(r.adtor.strip() for r in cur if r.adtor.strip()))
    return AuditOpinion(code=code, bsns_year=bsns_year, rcept_no=cur[0].rcept_no or None,
                        opinion_raw=" / ".join(raws), opinion=opinion, going_concern=gc,
                        auditor=" / ".join(auditors))


# ------------------------------------------------------------------ 판정
@dataclass(frozen=True)
class Screen:
    code: str
    status: str                       # pass / fail / unknown
    fails: tuple[str, ...] = ()
    unknowns: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    evidence: dict = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return not self.fails

    def reasons(self) -> dict:
        return {"status": self.status, "fails": list(self.fails), "unknown": list(self.unknowns),
                "warnings": list(self.warnings), **self.evidence}


def latest_annual(reports: Iterable[FinReport]) -> FinReport | None:
    annual = [r for r in reports if r.reprt_code == ANNUAL]
    return max(annual, key=lambda r: (r.sort_end, r.bsns_year), default=None)


def latest_balance(reports: Iterable[FinReport]) -> FinReport | None:
    """자본총계·자본금이 있는 보고서 중 기말일이 가장 늦은 것(같으면 사업보고서 우선)."""
    rank = {ANNUAL: 3, Q3: 2, HALF: 1, Q1: 0}
    ok = [r for r in reports if r.total_equity is not None and r.capital_stock is not None]
    return max(ok, key=lambda r: (r.sort_end, rank.get(r.reprt_code, -1)), default=None)


def latest_interim_after(reports: Iterable[FinReport], after: date) -> FinReport | None:
    """after(사업보고서 기말일) 뒤에 기말이 있는 분기·반기 보고서 중 영업이익이 있는 가장 최근 것."""
    rank = {Q3: 2, HALF: 1, Q1: 0}
    ok = [r for r in reports if r.reprt_code != ANNUAL and r.period_end and r.period_end > after
          and r.op_income is not None]
    return max(ok, key=lambda r: (r.sort_end, rank.get(r.reprt_code, -1)), default=None)


def year_label(d: date | None, fallback: str) -> str:
    """12월 결산은 '2025', 아니면 '2026.03'."""
    if d is None:
        return fallback
    return str(d.year) if d.month == 12 else f"{d.year}.{d.month:02d}"


def screen(code: str, reports: Sequence[FinReport], audits: Sequence[AuditOpinion], *, managed: bool,
           has_corp: bool, min_ratio: float = 0.0) -> Screen:
    fails: list[str] = []
    unknowns: list[str] = []
    warnings: list[str] = []
    ev: dict = {"managed": bool(managed)}
    if managed:
        fails.append("managed")
    if not has_corp:
        unknowns.append("no_corp_code")
        return _done(code, fails, unknowns, warnings, ev)

    annual = latest_annual(reports)
    if annual is None:
        unknowns.append("no_annual")
    else:
        pe = annual.period_end
        y1 = year_label(pe, annual.bsns_year)
        y0 = year_label(date(pe.year - 1, pe.month, 1) if pe else None, str(int(annual.bsns_year) - 1))
        ev["annual"] = {"bsns_year": annual.bsns_year, "rcept_no": annual.rcept_no,
                        "period_end": pe.isoformat() if pe else None}
        ev["op_income"] = {y1: annual.op_income, y0: annual.op_income_prev}
        ev["op_fs"] = annual.fs_div_op
        if annual.op_income is None or annual.op_income_prev is None:
            unknowns.append("no_op_income")
        elif annual.op_income < 0 and annual.op_income_prev < 0:
            q = latest_interim_after(reports, annual.sort_end)
            if q is not None:
                ev["interim"] = {"report": q.label, "reprt_code": q.reprt_code, "rcept_no": q.rcept_no,
                                 "period_end": q.period_end.isoformat() if q.period_end else None,
                                 "op_income_cum": q.op_income, "fs": q.fs_div_op}
            if q is not None and q.op_income > 0:
                warnings.append("turnaround")      # 올해 누적 흑자: 탈락에서 뺌
            else:
                fails.append("op_loss_2y")

    bal = latest_balance(reports)
    if bal is None or not bal.capital_stock or bal.capital_stock <= 0:
        unknowns.append("no_capital")
    else:
        eq, cap = bal.total_equity, bal.capital_stock
        ratio = 1 - eq / cap
        ev["capital"] = {"equity": eq, "capital": cap, "ratio": round(ratio, 4), "report": bal.label,
                         "reprt_code": bal.reprt_code, "rcept_no": bal.rcept_no,
                         "period_end": bal.period_end.isoformat() if bal.period_end else None, "fs": bal.fs_div_bs}
        if eq < cap and ratio > min_ratio:
            fails.append("capital_impair")

    if annual is not None:
        au = next((a for a in audits if a.bsns_year == annual.bsns_year), None)
        if au is None:
            unknowns.append("no_audit")          # 아직 받지 않음
        elif au.opinion is None:
            ev["audit"] = None                   # 받았지만 자료 없음('-' 또는 013): 확인 불가로 세지 않음
            ev["note"] = NOTE_NO_AUDIT
        else:
            ev["audit"] = {"year": au.bsns_year, "opinion": au.opinion, "raw": au.opinion_raw,
                           "auditor": au.auditor, "rcept_no": au.rcept_no}
            if au.opinion != "적정":
                fails.append("audit")
        if au is not None and au.going_concern:
            warnings.append("going_concern")
    return _done(code, fails, unknowns, warnings, ev)


def _done(code, fails, unknowns, warnings, ev) -> Screen:
    status = "fail" if fails else ("unknown" if unknowns else "pass")
    return Screen(code=code, status=status, fails=tuple(fails), unknowns=tuple(unknowns),
                  warnings=tuple(warnings), evidence=ev)


# ------------------------------------------------------------------ 화면 문구
def _eok(v: int | None) -> str:
    if v is None:
        return "-"
    e = round(v / 1e8)
    return f"−{abs(e):,}억" if e < 0 else f"{e:,}억"


_FS = {"CFS": "연결", "OFS": "별도"}


def reason_text(reasons: dict) -> str:
    """finance_screen.reasons(JSON) → 툴팁 한 줄. 예: '영업손실 2년(2025 −120억, 2024 −80억, 연결) · 자본잠식 12.0%(…)'."""
    parts = []
    fails = reasons.get("fails") or []
    if "op_loss_2y" in fails:
        ops = reasons.get("op_income") or {}
        vals = ", ".join(f"{k} {_eok(v)}" for k, v in ops.items())
        parts.append(f"영업손실 2년({vals}, {_FS.get(reasons.get('op_fs'), '?')})")
    if "capital_impair" in fails:
        c = reasons.get("capital") or {}
        parts.append(f"자본잠식 {c.get('ratio', 0) * 100:.1f}%({c.get('report', '')}, 자본총계 {_eok(c.get('equity'))}"
                     f" / 자본금 {_eok(c.get('capital'))})")
    if "audit" in fails:
        a = reasons.get("audit") or {}
        parts.append(f"감사의견 {a.get('opinion')}({a.get('year')})")
    if "managed" in fails:
        parts.append("관리종목")
    if "going_concern" in (reasons.get("warnings") or []):
        parts.append("계속기업 불확실성(경고)")
    if "turnaround" in (reasons.get("warnings") or []):
        it = reasons.get("interim") or {}
        parts.append(f"흑자전환({it.get('report', '')} 누적 {_eok(it.get('op_income_cum'))}, 영업손실 2년 제외)")
    return " · ".join(parts)
