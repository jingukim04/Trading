"""접근토큰(au10001) 보관과 갱신 시점 판단.

실제 발급 요청은 client.py가 보낸다(호출 간격·재시도 규칙을 같이 따르도록).
토큰 값은 repr·로그에 나오지 않는다.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9), "KST")

TOKEN_API_ID = "au10001"
TOKEN_PATH = "/oauth2/token"


@dataclass(frozen=True)
class Token:
    value: str = field(repr=False)
    expires_at: datetime
    issued_at: datetime

    def refresh_due(self, before: timedelta) -> datetime:
        """새로 받아야 하는 시각: 만료 `before` 전.

        토큰 수명이 `before`보다 짧으면 수명의 절반 지점으로 당겨서,
        발급 직후부터 매번 다시 발급하는 일이 없게 한다.
        """
        lifetime = self.expires_at - self.issued_at
        margin = min(before, lifetime / 2) if lifetime > timedelta(0) else timedelta(0)
        return self.expires_at - margin

    def needs_refresh(self, now: datetime, before: timedelta) -> bool:
        return now >= self.refresh_due(before)


def parse_expires_dt(value: str) -> datetime:
    """'20241107083713' (KST) → aware datetime."""
    return datetime.strptime(value.strip(), "%Y%m%d%H%M%S").replace(tzinfo=KST)


def token_request_body(appkey: str, secretkey: str) -> dict[str, str]:
    return {"grant_type": "client_credentials", "appkey": appkey, "secretkey": secretkey}
