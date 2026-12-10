"""네이버 뉴스 검색 응답 확인(config news.provider). 키는 출력하지 않는다. DB는 쓰지 않는다.

  uv run python scripts/check_naver.py [종목명 …]     # 기본 삼성전자

각 종목: 받은 기사 수, 제목에 종목명이 든 기사 수, 앞 10건(시각·제목·링크, 제목 필터 통과 표시).
"""

from __future__ import annotations

import asyncio
import sys

from _common import setup_logging
from goldkey.config import load_config, load_naver_key
from goldkey.news.naver import NaverError, NaverNews, title_has_name


async def main(names: list[str]) -> int:
    setup_logging()
    cfg = load_config()
    key = load_naver_key()
    if key is None:
        print(".env에 NAVER_CLIENT_ID·NAVER_CLIENT_SECRET이 없습니다(뉴스 기능 꺼짐).")
        return 2
    news = NaverNews(key, cfg.news)
    print(f"공급자: {cfg.news.provider}")
    try:
        for name in names:
            try:
                items = await news.search(name)
            except NaverError as exc:
                print(f"{name}: 실패 — {exc}")
                return 3
            keep = [i for i in items if title_has_name(i.title, name)]
            print(f"\n{name}: 받은 {len(items)}건 · 제목에 종목명 {len(keep)}건")
            for i in items[:10]:
                print(f"  {'O' if title_has_name(i.title, name) else '-'} {i.pub_at or '-'}  {i.title[:60]}  {i.link}")
    finally:
        await news.aclose()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main(sys.argv[1:] or ["삼성전자"])))
