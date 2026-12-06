"""KST 시각. 장 운영일 판정(휴장일)은 다음 단계에서 추가한다."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9), "KST")


def now_kst() -> datetime:
    return datetime.now(KST)
