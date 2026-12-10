"""DART 공시 수집(공시검색 list.json)과 숫자 상세(주요사항보고서 API·공시 원문).

공식 개발가이드(2026-12-10 확인, docs/design.md 4장):
- list.json: bgn_de·end_de(YYYYMMDD), corp_cls(Y/K/N/E 한 값), page_no, page_count(최대 100), sort=date·desc 기본.
  응답 total_count(전체 건수; 가이드 설명은 '총 페이지 수'로 잘못 적혀 있으나 실제는 건수), total_page, list[...].
- 실제 응답(2026-12-10): 한 쪽 안 순서는 rcept_no 순이 아니라 접수 시각 순으로 보인다(거래소 …80…·…90…과
  금감원 …00…이 섞여 내려감). 그래도 늦게 보이는 공시를 놓치지 않도록, 60초 조회는 '새 건수 = total_count −
  DB에 있는 그날 건수'만큼 처음 보는 rcept_no를 찾을 때까지 쪽을 넘긴다(상한 material.max_pages_live).
- 유가·코스닥 공시는 universe 밖(우선주·리츠·ETF 등)도 모두 저장한다(그날 건수를 맞추려고). 판정·화면은 universe만.
- 상세(새 공시가 그 유형이고 universe 종목일 때만 1회): piicDecsn(유상증자 방식·신주 수), cvbdIsDecsn·bdwtIsDecsn(권면총액·
  전환/행사가·주식총수 대비), tsstkAqDecsn(취득예정금액), 공급계약은 API가 없어 document.xml 원문 표에서 읽는다.
  주요사항보고서 API의 bgn_de·end_de는 '최초접수일' 기준이라 정정공시는 그날로 찾으면 없다 → 접수일 365일 전부터 찾고,
  rcept_no가 같은 줄, 없으면 가장 최근 줄을 쓴다(2026-12-10 MSDI 정정 유상증자: 원 공시 12/9).
"""

from __future__ import annotations

import html
import io
import logging
import re
import zipfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from html.parser import HTMLParser

from goldkey.config import Config
from goldkey.dart.client import DartClient, DartError, DartLimitReached
from goldkey.db.store import Store
from goldkey.logic import material as mt

log = logging.getLogger("goldkey.disclosure")

VIEWER_URL = "https://dart.fss.or.kr/dsaf001/main.do?rcpNo={}"
DETAIL_API = {"piic": "piicDecsn.json", "cb": "cvbdIsDecsn.json", "bw": "bdwtIsDecsn.json", "tsstk": "tsstkAqDecsn.json"}
DETAIL_LOOKBACK_DAYS = 365


def viewer_url(rcept_no: str) -> str:
    return VIEWER_URL.format(rcept_no)


def to_int(v) -> int | None:
    s = str(v or "").replace(",", "").strip()
    if not s or s == "-":
        return None
    try:
        return int(float(s))
    except ValueError:
        return None


def to_float(v) -> float | None:
    s = str(v or "").replace(",", "").replace("%", "").strip()
    if not s or s == "-":
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _text(v) -> str | None:
    s = str(v or "").strip()
    return None if not s or s == "-" else s


def ymd(d: date) -> str:
    return d.strftime("%Y%m%d")


def parse_ymd(s: str) -> date:
    return datetime.strptime(s, "%Y%m%d").date()


@dataclass
class ListPage:
    rows: list[dict]
    total_count: int
    total_page: int


async def fetch_page(dart: DartClient, bgn: date, end: date, corp_cls: str, page_no: int,
                     page_count: int = 100) -> ListPage:
    data = await dart.get_json("list.json", {"bgn_de": ymd(bgn), "end_de": ymd(end), "corp_cls": corp_cls,
                                             "page_no": str(page_no), "page_count": str(page_count)})
    rows = [r for r in (data.get("list") or []) if isinstance(r, dict) and r.get("rcept_no")]
    return ListPage(rows, int(data.get("total_count") or 0), int(data.get("total_page") or 0))


def to_row(r: dict, *, now: datetime, src: str, rules) -> dict:
    v = mt.classify(r.get("report_nm", ""), rules)
    return {"rcept_no": r["rcept_no"], "corp_code": r.get("corp_code"), "code": (r.get("stock_code") or "").strip(),
            "corp_name": r.get("corp_name"), "corp_cls": r.get("corp_cls"), "report_nm": r.get("report_nm", ""),
            "rcept_dt": parse_ymd(r["rcept_dt"]).isoformat(), "flr_nm": r.get("flr_nm"), "rm": r.get("rm"),
            "first_seen_at": now.isoformat(timespec="seconds"), "seen_src": src, "category": v.category,
            "rule": v.rule, "correction": v.correction, "status": v.status, "periodic": v.periodic,
            "_verdict": v}


@dataclass
class CollectResult:
    new: list[dict] = field(default_factory=list)       # 새로 저장한 줄(_verdict 포함, universe 밖도)
    pages: int = 0
    expected_new: dict[str, int] = field(default_factory=dict)   # 시장별 total_count − 이미 본 건수(60초 조회)
    missing: dict[str, int] = field(default_factory=dict)        # 쪽 상한 때문에 못 찾은 건수
    details: int = 0
    queued: list[str] = field(default_factory=list)              # 재무 다시 받기 대기에 넣은 종목
    errors: list[str] = field(default_factory=list)
    limit_hit: str = ""


class Collector:
    """공시를 받아 저장·분류하고, 필요한 공시만 숫자를 더 읽는다(DART 호출은 dart 하나로)."""

    def __init__(self, dart: DartClient, store: Store, cfg: Config, *, now: Callable[[], datetime]) -> None:
        self.dart, self.store, self.cfg, self.now = dart, store, cfg, now
        self._universe: set[str] | None = None

    def universe(self) -> set[str]:
        if self._universe is None:
            self._universe = {s.code for s in self.store.universe()}
        return self._universe

    def reload_universe(self) -> None:
        self._universe = None

    # ------------------------------------------------------------ 목록
    async def collect_live(self, day: date) -> CollectResult:
        """60초 조회: 시장별 1쪽 → 새 건수만큼 찾을 때까지 다음 쪽(상한 max_pages_live)."""
        res = CollectResult()
        mc = self.cfg.material
        try:
            for cls in mc.corp_cls:
                known = self.store.disclosure_count(day, cls)
                first = await fetch_page(self.dart, day, day, cls, 1)
                res.pages += 1
                want = max(0, first.total_count - known)
                res.expected_new[cls] = want
                found = self._save(first.rows, "live", res)
                page = 1
                while found < want and page < min(first.total_page, mc.max_pages_live):
                    page += 1
                    nxt = await fetch_page(self.dart, day, day, cls, page)
                    res.pages += 1
                    found += self._save(nxt.rows, "live", res)
                if found < want:
                    res.missing[cls] = want - found
            await self._after_save(res)
        except DartLimitReached as exc:
            res.limit_hit = str(exc)
        return res

    async def collect_all(self, bgn: date, end: date, src: str) -> CollectResult:
        """앱 시작·밤·--date: 기간 전체 쪽(시장별 상한 max_pages_all)."""
        res = CollectResult()
        mc = self.cfg.material
        try:
            for cls in mc.corp_cls:
                first = await fetch_page(self.dart, bgn, end, cls, 1)
                res.pages += 1
                self._save(first.rows, src, res)
                for page in range(2, min(first.total_page, mc.max_pages_all) + 1):
                    nxt = await fetch_page(self.dart, bgn, end, cls, page)
                    res.pages += 1
                    self._save(nxt.rows, src, res)
                if first.total_page > mc.max_pages_all:
                    res.missing[cls] = first.total_count - mc.max_pages_all * 100
            await self._after_save(res)
        except DartLimitReached as exc:
            res.limit_hit = str(exc)
        return res

    def _save(self, raw: Iterable[dict], src: str, res: CollectResult) -> int:
        rows = [to_row(r, now=self.now(), src=src, rules=self.cfg.material.rules) for r in raw]
        new = set(self.store.add_disclosures(rows))
        added = [r for r in rows if r["rcept_no"] in new]
        res.new += added
        return len(added)

    async def _after_save(self, res: CollectResult) -> None:
        uni = self.universe()
        for r in res.new:
            if r["code"] not in uni:
                continue
            v: mt.Verdict = r["_verdict"]
            if v.periodic:
                self.store.queue_finance(r["code"], r["rcept_no"], r["report_nm"])
                res.queued.append(r["code"])
            if v.detail:
                try:
                    detail = await fetch_detail(self.dart, v.detail, r["corp_code"], r["rcept_no"],
                                                date.fromisoformat(r["rcept_dt"]))
                    res.details += 1
                except DartLimitReached:
                    raise
                except (DartError, zipfile.BadZipFile, ValueError, KeyError) as exc:   # 상세 실패는 숫자 없이 진행
                    res.errors.append(f"{r['rcept_no']} {v.detail}: {type(exc).__name__} {exc}")
                    detail = {}
                r["detail"] = detail
                if v.detail == "piic":
                    v = mt.classify(r["report_nm"], self.cfg.material.rules, piic_method=detail.get("method"))
                    r["_verdict"], r["category"], r["rule"] = v, v.category, v.rule
                self.store.set_disclosure_class(r["rcept_no"], category=v.category, rule=v.rule,
                                                correction=v.correction, status=v.status, periodic=v.periodic,
                                                detail=detail or {"error": "원문 확인 못 함"})


# ------------------------------------------------------------------ 상세 숫자
def pick_row(rows: list[dict], rcept_no: str) -> dict | None:
    for r in rows:
        if r.get("rcept_no") == rcept_no:
            return r
    return max(rows, key=lambda r: r.get("rcept_no", "")) if rows else None


def parse_detail(kind: str, r: dict) -> dict:
    """주요사항보고서 API 한 줄 → 우리 숫자(금액 원, 비율 %). 값이 '-'면 None."""
    out: dict = {"src_rcept_no": r.get("rcept_no")}
    if kind == "piic":
        shares, before = to_int(r.get("nstk_ostk_cnt")), to_int(r.get("bfic_tisstk_ostk"))
        funds = [to_int(r.get(k)) for k in ("fdpp_fclt", "fdpp_bsninh", "fdpp_op", "fdpp_dtrp", "fdpp_ocsa", "fdpp_etc")]
        out.update(method=_text(r.get("ic_mthn")), shares=shares, before_shares=before,
                   ratio_pct=mt.pct(shares, before), fund=sum(f for f in funds if f) or None)
    elif kind in ("cb", "bw"):
        out.update(amount=to_int(r.get("bd_fta")), method=_text(r.get("bdis_mthn")), bond_kind=_text(r.get("bd_knd")),
                   price=to_int(r.get("cv_prc") if kind == "cb" else r.get("ex_prc")),
                   shares_pct=to_float(r.get("cvisstk_tisstk_vs") if kind == "cb" else r.get("nstk_isstk_tisstk_vs")),
                   refix_floor=to_int(r.get("act_mktprcfl_cvprc_lwtrsprc")))
    elif kind == "tsstk":
        out.update(amount=to_int(r.get("aqpln_prc_ostk")), shares=to_int(r.get("aqpln_stk_ostk")),
                   method=_text(r.get("aq_mth")), purpose=_text(r.get("aq_pp")),
                   period=" ~ ".join(x for x in (_text(r.get("aqexpd_bgd")), _text(r.get("aqexpd_edd"))) if x) or None)
    return out


async def fetch_detail(dart: DartClient, kind: str, corp_code: str | None, rcept_no: str, rcept_dt: date) -> dict:
    if kind == "contract":
        data = await dart.get_bytes("document.xml", {"rcept_no": rcept_no})
        return parse_contract_zip(data)
    if kind not in DETAIL_API or not corp_code:
        return {}
    rows = await dart.get(DETAIL_API[kind], {"corp_code": corp_code,
                                             "bgn_de": ymd(rcept_dt - timedelta(days=DETAIL_LOOKBACK_DAYS)),
                                             "end_de": ymd(rcept_dt)})
    r = pick_row(rows, rcept_no)
    return parse_detail(kind, r) if r else {}


class _Rows(HTMLParser):
    """원문 XML(HTML 형식)의 표 줄 → 칸 글자 목록."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[list[str]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []
        elif tag == "br" and self._cell is not None:
            self._cell.append(" ")

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._row is not None and self._cell is not None:
            self._row.append(re.sub(r"\s+", " ", "".join(self._cell)).strip())
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if self._row:
                self.rows.append(self._row)
            self._row = None

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)


def _decode(b: bytes) -> str:
    for enc in ("utf-8", "cp949"):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            continue
    return b.decode("utf-8", "replace")


def _label(s: str) -> str:
    return re.sub(r"[\sㆍ·\-]", "", s)


def parse_contract_doc(text: str) -> dict:
    """단일판매ㆍ공급계약체결 원문 표(2026-12-10 실제 파일 확인): '1. 판매ㆍ공급계약 내용'으로 시작하는 마지막 표에서
    계약금액 총액(원)(옛 양식 '계약금액(원)')·최근 매출액(원)(첫 번째, 둘째는 계약상대방의 것)·매출액 대비(%)·
    3. 계약상대방·시작일·종료일. 정정공시는 앞에 정정 전/후 표가 있고 본 양식이 뒤에 온다."""
    p = _Rows()
    p.feed(html.unescape(text) if "&lt;" in text[:2000] else text)
    rows = p.rows
    starts = [i for i, r in enumerate(rows) if r and _label(r[0]).startswith("1.판매공급계약")]
    if not starts:
        return {}
    out: dict = {}
    for r in rows[starts[-1]:]:
        if len(r) < 2:
            continue
        lab, val = _label(r[-2]), r[-1]
        if lab.startswith("계약금액총액") or (lab.startswith("계약금액") and "amount" not in out and "조건부" not in lab
                                          and "확정" not in lab):
            out["amount"] = to_int(val)
        elif lab.startswith("최근매출액") and "recent_sales" not in out and not r[-2].strip().startswith("-"):
            out["recent_sales"] = to_int(val)
        elif lab.startswith("매출액대비"):
            out["sales_pct"] = to_float(val)
        elif lab.startswith("3.계약상대") and "party" not in out:
            out["party"] = _text(val)
        elif lab == "시작일" and "start" not in out:
            out["start"] = _text(val)
        elif lab == "종료일" and "end" not in out:
            out["end"] = _text(val)
        if lab.startswith("6.") or lab.startswith("7."):
            break
    if out.get("sales_pct") is None and out.get("amount") and out.get("recent_sales"):
        out["sales_pct"] = mt.pct(out["amount"], out["recent_sales"])
    return out


def parse_contract_zip(data: bytes) -> dict:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for name in z.namelist():
            got = parse_contract_doc(_decode(z.read(name)))
            if got:
                return got
    return {}
