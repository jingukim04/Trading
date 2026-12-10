"""자동 코멘트(규칙 + 우리 DB, AI·외부 API 없음). 확인된 사실과 계산값만 2~4줄로 쓴다.

줄 순서: ① 핵심 숫자(공시 유형별 틀) ② 영향 범위(테마·같은 테마 종목·주도·대장) ③ 종목 상태 ④ 과거 반응.
값이 없는 줄은 뺀다. 문장 틀은 config comment.templates, '매수'·'매도' 같은 지시 표현은 금지어로 막는다.
"""

from __future__ import annotations

import string
from collections.abc import Mapping
from dataclasses import dataclass, field

from goldkey.logic.material import Reaction


def krw(v: int | float | None) -> str | None:
    """원 → '607.7억', '7,000억', '1.23조'."""
    if v is None:
        return None
    eok = v / 1e8
    if abs(eok) >= 10000:
        return f"{eok / 10000:,.2f}조"
    if abs(eok) >= 100:
        return f"{eok:,.0f}억"
    if abs(eok) >= 1:
        return f"{eok:,.1f}억"
    return f"{v / 1e4:,.0f}만원"


def pct_text(v: float | None, signed: bool = False) -> str | None:
    if v is None:
        return None
    return f"{v:+.1f}%" if signed else f"{v:.1f}%"


def num(v: int | None) -> str | None:
    return None if v is None else f"{v:,}"


@dataclass(frozen=True)
class Peer:
    name: str
    change_rate: float | None
    value_krw: int | None


@dataclass(frozen=True)
class CommentFacts:
    detail_kind: str = ""                      # contract / piic / cb / bw / tsstk / ''
    detail: Mapping = field(default_factory=dict)
    mcap: int | None = None                    # 시가총액(원)
    theme: str | None = None                   # 내 테마 우선
    theme_leading: bool | None = False      # None = 모름(앱 없이 DB로 만든 코멘트)
    is_leader: bool = False
    peers: tuple[Peer, ...] = ()               # 같은 테마 다른 종목(등락 큰 순)
    fin_fail: str | None = None                # 재무 탈락 사유(없으면 None)
    kki: str | None = None                     # 끼 날짜
    high: str | None = None                    # '역사적 신고가', '3년 신고가 유지', '신고가 근접' 등
    golden_cross: bool = False
    change_rate: float | None = None
    value_krw: int | None = None
    rule: str = ""
    bucket: str = ""
    reaction: Reaction | None = None


def _fill(template: str, values: Mapping[str, str | None]) -> str | None:
    """틀의 {이름}이 모두 값이 있으면 채운 문장, 하나라도 없으면 None."""
    names = [f for _, f, _, _ in string.Formatter().parse(template) if f]
    if any(values.get(n) in (None, "") for n in names):
        return None
    return template.format(**{n: values[n] for n in names})


def number_line(f: CommentFacts, templates: Mapping[str, str]) -> str | None:
    d, k = f.detail or {}, f.detail_kind
    if not k or not d or k not in templates:
        return None
    mcap_pct = None
    if k in ("cb", "bw", "tsstk") and d.get("amount") and f.mcap:
        mcap_pct = d["amount"] / f.mcap * 100
    vals = {
        "contract": {"amount": krw(d.get("amount")), "sales_pct": pct_text(d.get("sales_pct")),
                     "party": d.get("party"), "period": " ~ ".join(x for x in (d.get("start"), d.get("end")) if x) or None},
        "piic": {"method": d.get("method"), "shares": num(d.get("shares")), "ratio": pct_text(d.get("ratio_pct")),
                 "fund": krw(d.get("fund"))},
        "cb": {"amount": krw(d.get("amount")), "mcap_pct": pct_text(mcap_pct), "price": num(d.get("price")),
               "method": d.get("method")},
        "bw": {"amount": krw(d.get("amount")), "mcap_pct": pct_text(mcap_pct), "price": num(d.get("price")),
               "method": d.get("method")},
        "tsstk": {"amount": krw(d.get("amount")), "mcap_pct": pct_text(mcap_pct), "method": d.get("method")},
    }[k]
    line = _fill(templates[k], vals)
    if line is None:          # 일부 값이 없으면 있는 값만 이어 붙인다(틀 순서대로)
        parts = [v for v in vals.values() if v]
        line = " · ".join(parts) if parts else None
    return line


def theme_line(f: CommentFacts, templates: Mapping[str, str]) -> str | None:
    if not f.theme:
        return None
    peers = ", ".join(f"{p.name} {pct_text(p.change_rate, True) or '-'}" + (f"({krw(p.value_krw)})" if p.value_krw else "")
                      for p in f.peers[:3]) or "없음"
    return _fill(templates["theme"], {"theme": f.theme, "leading": {True: " (주도)", False: " (주도 아님)"}.get(f.theme_leading, " "),
                                      "leader": " · 이 종목이 대장" if f.is_leader else " ", "peers": peers})


def state_line(f: CommentFacts, templates: Mapping[str, str]) -> str | None:
    parts = []
    if f.change_rate is not None or f.value_krw is not None:
        parts.append("오늘 " + " ".join(x for x in (pct_text(f.change_rate, True), krw(f.value_krw)) if x))
    if f.high:
        parts.append(f.high)
    if f.golden_cross:
        parts.append("골든크로스")
    if f.kki:
        parts.append(f"끼({f.kki})")
    if f.fin_fail is not None:
        parts.append("재무✕" + (f"({f.fin_fail})" if f.fin_fail else ""))
    if not parts:
        return None
    return _fill(templates["state"], {"state": " · ".join(parts)})


def past_line(f: CommentFacts, templates: Mapping[str, str]) -> str:
    r = f.reaction
    if r is None or r.close_avg is None:
        return templates["past_none"]
    return _fill(templates["past"], {"rule": f.rule, "bucket": f" {f.bucket}" if f.bucket else " ",
                                     "gap": pct_text(r.gap_avg, True), "close": pct_text(r.close_avg, True),
                                     "up": pct_text(r.up_ratio), "n": str(r.n)}) or templates["past_none"]


def build(f: CommentFacts, templates: Mapping[str, str]) -> list[str]:
    """2~4줄. 틀의 지시 표현은 config 로드 때 금지어로 막는다(값은 DART·DB의 사실 그대로)."""
    lines = [x for x in (number_line(f, templates), theme_line(f, templates), state_line(f, templates),
                         past_line(f, templates)) if x]
    return [" ".join(ln.split()) for ln in lines][:4]
