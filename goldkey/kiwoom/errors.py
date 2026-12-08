"""키움 호출 오류. 메시지에 토큰·키를 넣지 않는다."""

from __future__ import annotations

import re

from goldkey.logging_setup import redact


class KiwoomError(Exception):
    def __init__(self, message: str, *, api_id: str = "", return_code: int | None = None,
                 status: int | None = None):
        self.api_id = api_id
        self.return_code = return_code
        self.status = status
        parts = [f"[{api_id}]" if api_id else "", message]
        if return_code is not None:
            parts.append(f"(return_code={return_code})")
        if status is not None:
            parts.append(f"(HTTP {status})")
        super().__init__(redact(" ".join(p for p in parts if p)))   # 서버 return_msg에 키가 섞여도 가림


class KiwoomAuthError(KiwoomError):
    """토큰을 새로 받아 다시 보내도 인증 오류(8005 등)가 난 경우."""


_EMBEDDED_CODE_RE = re.compile(r"\[(\d{3,5}):|CODE=(\d{3,5})")


def embedded_code(msg: object) -> int | None:
    """return_msg 안의 '[8005:…]'(REST) 또는 'CODE=8005'(WebSocket)에서 코드를 꺼낸다(키움 공식 SDK 방식)."""
    m = _EMBEDDED_CODE_RE.search(str(msg or ""))
    return int(m.group(1) or m.group(2)) if m else None


def is_auth_error(code: object, msg: object, codes: tuple[int, ...]) -> bool:
    try:
        c = int(code)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        c = None
    return c in codes or embedded_code(msg) in codes


class OrderApiBlocked(KiwoomError):
    """kt로 시작하는 주문 API 호출 시도. 이 프로그램은 조회 전용이다."""
