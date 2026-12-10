"""재료: 공시 분류, 재료 기간·판정, 중요 공시 판정(순수 함수, 입출력 없음).

- 분류 규칙은 config.yaml `material.rules`(위에서부터 처음 맞는 규칙). 기본값은 DEFAULT_RULES와 같다.
- 규칙: any 중 하나 + (also가 있으면 also 중 하나도) 있고 not이 하나도 없으면 맞음. demote 규칙(자회사 공시 등)은
  분류 규칙과 따로, 제목에 맞으면 good·bad를 그 규칙의 cat(hold)으로 낮추고 상태 공시가 아니게 한다.
- 제목 비교는 공백·가운뎃점(ㆍ·・∙)을 지운 글자로 한다. 앞의 [기재정정]·[첨부정정] 같은 대괄호는 떼고 정정 표시.
- 공시 시각: DART 응답에는 접수 시각이 없어 처음 본 시각(first_seen_at)을 쓴다. 앱이 60초 조회로 직접 보지 못한
  공시(앱 시작·밤·--date 수집, 또는 접수일 뒤에 처음 본 것)는 min(처음 본 시각, 접수일 23:59:59)으로 보고 '시각 추정'.
- 재료 = 전 거래일 15:30 뒤부터 지금까지 good·hold 공시가 1건 이상(none은 안 셈). good·hold 없이 bad만 → bad_only.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time

from goldkey.logic.session import previous_trading_day

CATEGORIES = ("good", "bad", "hold", "none")
DETAILS = ("piic", "cb", "bw", "tsstk", "contract")   # 숫자를 더 읽는 공시 종류(dart/disclosure.py)
_DOTS = re.compile(r"[\sㆍ·・∙•]+")
_PREFIX = re.compile(r"^\s*\[([^\]]*)\]\s*")


@dataclass(frozen=True)
class Rule:
    name: str
    cat: str                              # good / bad / hold / none
    any: tuple[str, ...]                  # 이 중 하나라도 제목에 있으면
    not_: tuple[str, ...] = ()            # 이 중 하나라도 있으면 이 규칙은 건너뜀
    status: bool = False                  # 상태 공시(매매거래정지·관리종목 등): 알림 종류 status
    periodic: bool = False                # 정기공시: 그날 밤 재무 다시 받기
    detail: str = ""                      # piic(유상증자 방식) / cb / bw / tsstk / contract
    also: tuple[str, ...] = ()            # 있으면 이 중 하나도 제목에 있어야 맞음(any와 함께, AND)
    demote: bool = False                  # 낮춤 규칙: 맞으면 good·bad → cat, 상태 공시 아님(분류 규칙으로는 안 씀)

    def matches(self, key: str) -> bool:
        return (any(_norm(k) in key for k in self.any)
                and (not self.also or any(_norm(k) in key for k in self.also))
                and not any(_norm(k) in key for k in self.not_))


def rule_from_dict(d: Mapping) -> Rule:
    cat = str(d.get("cat", "none"))
    if cat not in CATEGORIES:
        raise ValueError(f"material.rules '{d.get('name')}': cat은 {CATEGORIES} 중 하나 (받은 값 {cat!r})")
    detail = str(d.get("detail") or "")
    if detail and detail not in DETAILS:
        raise ValueError(f"material.rules '{d.get('name')}': detail은 {DETAILS} 중 하나 (받은 값 {detail!r})")
    anys = tuple(str(x) for x in (d.get("any") or ()))
    if not anys:
        raise ValueError(f"material.rules '{d.get('name')}': any가 비었습니다")
    return Rule(str(d.get("name") or anys[0]), cat, anys, tuple(str(x) for x in (d.get("not") or ())),
                bool(d.get("status", False)), bool(d.get("periodic", False)), detail,
                tuple(str(x) for x in (d.get("also") or ())), bool(d.get("demote", False)))


def _R(name, cat, any_, not_=(), **kw) -> Rule:
    return Rule(name, cat, tuple(any_), tuple(not_), **kw)


# config.yaml material.rules 기본값과 같다(순서가 중요: 위가 먼저).
DEFAULT_RULES: tuple[Rule, ...] = (
    _R("결과·상황·변동 보고", "none", ["결과보고서", "상황보고서", "거래계획보고서", "실적보고서", "소유주식변동신고서",
                                   "주주명부폐쇄", "기준일설정", "주주총회소집"]),
    _R("자회사 공시(한 단계 낮춤)", "hold", ["자회사의주요경영사항", "종속회사의주요경영사항"], demote=True),
    _R("지정·정지 해제", "hold", ["지정해제", "정지해제", "거래재개"]),
    _R("기술적 매매거래정지(병합·분할·액면·전자등록)", "none", ["매매거래정지"],
       ["상장적격성", "관리종목", "상장폐지", "불성실공시", "투자경고", "투자위험"],
       also=("병합", "분할", "액면", "전자등록")),
    _R("우선주 상태 공시", "none", ["우선주", "종류주"],
       also=("매매거래정지", "관리종목", "상장적격성", "불성실공시", "투자경고", "투자위험", "단기과열", "투자주의환기",
             "상장폐지")),
    _R("회생·파산", "bad", ["회생절차", "파산", "재산보전처분", "포괄금지명령"], status=True),
    _R("상태 공시", "bad", ["매매거래정지", "관리종목지정", "상장적격성실질심사", "불성실공시법인지정", "투자경고종목지정",
                        "투자위험종목지정", "단기과열종목지정", "단기과열완화장치", "투자주의환기종목지정", "상장폐지"],
       status=True),
    _R("감사의견 비적정", "bad", ["의견거절", "부적정의견", "한정의견", "감사의견거절", "감사의견부적정", "감사의견한정"]),
    _R("정기공시", "none", ["사업보고서", "반기보고서", "분기보고서", "감사보고서"], ["증권신고서", "투자설명서"],
       periodic=True),
    _R("공급계약 해지", "bad", ["공급계약해지"]),
    _R("감자", "bad", ["감자결정"]),
    _R("자기주식 처분", "bad", ["자기주식처분결정"]),
    _R("전환사채 발행", "bad", ["전환사채권발행결정"], detail="cb"),
    _R("신주인수권부사채 발행", "bad", ["신주인수권부사채권발행결정"], detail="bw"),
    _R("교환사채 발행", "bad", ["교환사채권발행결정"]),
    _R("전환청구권 행사", "bad", ["전환청구권행사"]),
    _R("유상증자", "hold", ["유상증자결정", "유무상증자결정"], detail="piic"),   # 방식(piicDecsn ic_mthn)으로 다시 나눔
    _R("공급계약 체결", "good", ["공급계약체결"], detail="contract"),
    _R("자기주식 취득", "good", ["자기주식취득결정"], detail="tsstk"),
    _R("자기주식 취득(신탁계약)", "good", ["자기주식취득신탁계약체결"]),
    _R("주식 소각", "good", ["주식소각결정"]),
    _R("특허 취득", "good", ["특허권취득"]),
    _R("무상증자", "hold", ["무상증자결정"]),
    _R("경영진 변경", "hold", ["대표이사변경", "최대주주변경"]),
    _R("소송", "hold", ["소송등의제기", "소송등의판결"]),
    _R("잠정실적", "hold", ["(잠정)실적", "잠정실적", "매출액또는손익구조"]),
    _R("배당결정(증감은 제목으로 모름)", "hold", ["현금현물배당결정", "현금배당결정"]),
    _R("투자판단 주요경영사항", "hold", ["투자판단관련주요경영사항"]),
    _R("기타 경영사항", "hold", ["기타경영사항", "기타주요경영사항"]),
    _R("합병·분할·양수도·지분 취득", "hold", ["회사합병결정", "회사분할결정", "분할합병결정", "영업양수결정", "영업양도결정",
                                     "타법인주식및출자증권취득결정"]),
    _R("조회공시 답변·풍문 해명", "hold", ["에대한답변", "에대한해명", "풍문또는보도"]),
)


def _norm(s: str) -> str:
    return _DOTS.sub("", s or "")


def split_prefix(report_nm: str) -> tuple[str, tuple[str, ...]]:
    """'[기재정정]단일판매ㆍ공급계약체결' → ('단일판매ㆍ공급계약체결', ('기재정정',))."""
    prefixes = []
    s = report_nm or ""
    while True:
        m = _PREFIX.match(s)
        if not m:
            break
        prefixes.append(m.group(1).strip())
        s = s[m.end():]
    return s.strip(), tuple(prefixes)


def clean_title(report_nm: str) -> str:
    """표시용: 응답 끝에 붙어 오는 공백 덩어리를 한 칸으로."""
    return re.sub(r"\s{2,}", " ", (report_nm or "").strip())


@dataclass(frozen=True)
class Verdict:
    category: str
    rule: str
    correction: bool = False
    status: bool = False
    periodic: bool = False
    detail: str = ""                      # 더 읽을 숫자 종류(규칙의 detail)


def piic_category(method: str | None) -> tuple[str, str]:
    """유상증자 방식(piicDecsn ic_mthn) → (분류, 규칙 이름). 주주배정·일반공모는 악재, 제3자배정은 보류."""
    m = _norm(method or "")
    if "제3자" in m:
        return "hold", "유상증자 제3자배정"
    if "주주배정" in m or "일반공모" in m:
        return "bad", "유상증자 주주배정·일반공모"
    return "hold", "유상증자(방식 확인 불가)"


def classify(report_nm: str, rules: Sequence[Rule] = DEFAULT_RULES, *, piic_method: str | None = None) -> Verdict:
    body, prefixes = split_prefix(report_nm)
    correction = any("정정" in p for p in prefixes)
    key = _norm(body)
    demote = next((r for r in rules if r.demote and r.matches(key)), None)
    for r in rules:
        if not r.demote and r.matches(key):
            cat, name, status = r.cat, r.name, r.status
            if r.detail == "piic":
                cat, name = piic_category(piic_method)
            if demote is not None and cat != "none":
                if cat in ("good", "bad"):
                    cat = demote.cat
                name, status = f"{name}(자회사)", False
            return Verdict(cat, name, correction, status, r.periodic, r.detail)
    return Verdict("none", "", correction)


# ------------------------------------------------------------------ 재료 기간·판정
def period_start(now: datetime, close: time, holidays: Iterable[date] = ()) -> datetime:
    """재료 기간 시작 = 오늘 앞 거래일의 15:30(주말·휴장일이면 마지막 거래일 15:30). 장 마감 뒤에도 같은 시작을 써서
    오늘 장중 공시와 마감 뒤 공시를 함께 보여 준다."""
    d = previous_trading_day(now.date(), set(holidays))
    return datetime.combine(d, close, now.tzinfo)


def event_time(first_seen_at: datetime, rcept_dt: date, seen_src: str) -> tuple[datetime, bool]:
    """(공시 시각, 시각 추정 여부). 접수일보다 늦게 처음 봤거나 60초 조회(live)가 아니면 추정."""
    end_of_day = datetime.combine(rcept_dt, time(23, 59, 59), first_seen_at.tzinfo)
    estimated = seen_src != "live" or first_seen_at.date() > rcept_dt
    return min(first_seen_at, end_of_day), estimated


@dataclass(frozen=True)
class Disc:
    """판정·화면용 공시 한 건(DB 줄에서 만든다)."""
    rcept_no: str
    code: str
    corp_name: str
    title: str
    rcept_dt: date
    at: datetime                          # event_time
    estimated: bool
    category: str
    rule: str
    correction: bool = False
    status: bool = False


@dataclass(frozen=True)
class MaterialMark:
    has_material: bool
    bad_only: bool
    titles: tuple[str, ...] = ()          # 툴팁: 기간 안 good·hold·bad 공시 제목(최신 먼저)
    estimated: bool = False               # 재료로 센 공시 중 시각 추정이 있음
    news: int = 0


def in_period(d: Disc, start: datetime, now: datetime) -> bool:
    return start < d.at <= now


def judge(discs: Iterable[Disc], start: datetime, now: datetime, *, news_count: int = 0,
          use_news: bool = False) -> MaterialMark:
    inside = [d for d in discs if in_period(d, start, now) and d.category != "none"]
    inside.sort(key=lambda d: d.at, reverse=True)
    goodhold = [d for d in inside if d.category in ("good", "hold")]
    bads = [d for d in inside if d.category == "bad"]
    has = bool(goodhold) or (use_news and news_count > 0)
    bad_only = bool(bads) and not goodhold
    tag = {"good": "호재", "hold": "보류", "bad": "악재"}
    titles = tuple(f"[{tag[d.category]}] {d.title}" + (" (시각 추정)" if d.estimated else "") for d in inside)
    return MaterialMark(has, bad_only, titles, any(d.estimated for d in goodhold), news_count)


def judge_all(discs: Iterable[Disc], start: datetime, now: datetime, *, news_counts: Mapping[str, int] = {},
              use_news: bool = False) -> dict[str, MaterialMark]:
    by: dict[str, list[Disc]] = {}
    for d in discs:
        by.setdefault(d.code, []).append(d)
    codes = set(by) | ({c for c, n in news_counts.items() if n} if use_news else set())
    out = {}
    for c in codes:
        m = judge(by.get(c, []), start, now, news_count=news_counts.get(c, 0), use_news=use_news)
        if m.has_material or m.bad_only:
            out[c] = m
    return out


# ------------------------------------------------------------------ 중요 공시
@dataclass(frozen=True)
class Importance:
    important: bool
    kind: str                             # good / hold / bad / status / none (소리·색)
    reasons: tuple[str, ...] = ()         # visible / contract / dilution / status
    notify: bool = False                  # 알림·소리를 낼지(정정·시작 때 수집·시간대 밖이면 False)


@dataclass(frozen=True)
class SizeFacts:
    """공시 숫자(dart/disclosure 상세에서). 없으면 None."""
    contract_amount: int | None = None
    recent_sales: int | None = None
    sales_pct: float | None = None        # 계약금액 / 최근 매출액 %
    issue_amount: int | None = None       # CB·BW 권면총액, 자기주식 취득예정금액
    mcap: int | None = None               # 시가총액(원)
    mcap_pct: float | None = None         # 발행 규모 / 시가총액 %


def alert_kind(v: Verdict) -> str:
    if v.status:
        return "status"
    return v.category


def importance(v: Verdict, *, visible: bool, top: bool, size: SizeFacts, contract_sales_pct: float,
               dilution_mcap_pct: float, live: bool, now: datetime, hours: tuple[time, time],
               enabled: bool = True) -> Importance:
    """중요 공시: ① 주도센터에 보이는 종목·거래대금 상위 30의 good·hold·bad ② 공급계약 ≥ 매출 × N%
    ③ 유상증자·CB·BW 규모 ≥ 시총 × N% ④ 주도센터 종목의 상태 공시."""
    kind = alert_kind(v)
    reasons = []
    if (visible or top) and v.category in ("good", "hold", "bad"):
        reasons.append("visible")
    if v.detail == "contract" and size.sales_pct is not None and size.sales_pct >= contract_sales_pct:
        reasons.append("contract")
    if v.detail in ("piic", "cb", "bw") and size.mcap_pct is not None and size.mcap_pct >= dilution_mcap_pct:
        reasons.append("dilution")
    if v.status and visible:
        reasons.append("status")
    important = bool(reasons)
    in_hours = hours[0] <= now.time() < hours[1]
    notify = important and enabled and live and not v.correction and in_hours
    return Importance(important, kind, tuple(reasons), notify)


REASON_TEXT = {"visible": "주도센터·거래대금 상위 종목", "contract": "계약금액이 최근 매출의 기준 이상",
               "dilution": "발행 규모가 시가총액의 기준 이상", "status": "주도센터 종목 상태 공시"}


def pct(part: float | None, whole: float | None) -> float | None:
    if part is None or not whole:
        return None
    return round(part / whole * 100, 1)


def next_bar_after(dates: Sequence[date], d: date) -> int | None:
    for i, x in enumerate(dates):
        if x > d:
            return i
    return None


@dataclass(frozen=True)
class Reaction:
    n: int
    gap_avg: float | None = None          # 다음 거래일 시가 갭 평균(%)
    close_avg: float | None = None        # 다음 거래일 종가 등락 평균(%)
    up_ratio: float | None = None         # 종가 등락 > 0 비율(%)


def past_reaction(events: Iterable[tuple[str, date]], bars: Mapping[str, Sequence], *, min_n: int = 5) -> Reaction:
    """같은 유형 공시들(종목, 접수일) 뒤 다음 거래일 시가 갭·종가 등락. 건수가 min_n 미만이면 평균 없이 n만."""
    gaps, closes = [], []
    for code, d in events:
        bs = bars.get(code) or []
        dates = [b.date for b in bs]
        i = next_bar_after(dates, d)
        if i is None or i == 0:
            continue
        prev, nxt = bs[i - 1], bs[i]
        if not prev.close or nxt.open is None or nxt.close is None:
            continue
        gaps.append((nxt.open / prev.close - 1) * 100)
        closes.append((nxt.close / prev.close - 1) * 100)
    n = len(closes)
    if n < min_n:
        return Reaction(n)
    return Reaction(n, round(sum(gaps) / n, 2), round(sum(closes) / n, 2),
                    round(sum(1 for c in closes if c > 0) / n * 100, 1))


def size_bucket(size: SizeFacts, edges: Sequence[float] = (10, 30)) -> str:
    v = size.sales_pct if size.sales_pct is not None else size.mcap_pct
    if v is None:
        return ""
    lo = 0.0
    for e in edges:
        if v < e:
            return f"{lo:g}~{e:g}%"
        lo = e
    return f"{lo:g}%+"


__all__ = ["Rule", "DEFAULT_RULES", "Verdict", "classify", "split_prefix", "clean_title", "piic_category",
           "period_start", "event_time", "Disc", "MaterialMark", "judge", "judge_all", "Importance", "SizeFacts",
           "importance", "past_reaction", "Reaction", "size_bucket", "pct", "rule_from_dict", "REASON_TEXT"]
