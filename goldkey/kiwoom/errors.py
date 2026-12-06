"""키움 호출 오류. 메시지에 토큰·키를 넣지 않는다."""

from __future__ import annotations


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
        super().__init__(" ".join(p for p in parts if p))


class OrderApiBlocked(KiwoomError):
    """kt로 시작하는 주문 API 호출 시도. 이 프로그램은 조회 전용이다."""
