"""로그 설정과 비밀값 가림.

DART 인증키(crtfc_key)는 URL 쿼리에 들어가서 httpx 예외 메시지·트레이스백에 그대로 찍힐 수 있다.
키움 appkey·secretkey·토큰도 같은 방식으로 가린다. 로그 포매터(메시지 + 트레이스백 전체),
명령 진입점의 '실패: …' 출력, 잡히지 않은 예외(sys.excepthook)가 모두 redact()를 지난다.
"""

from __future__ import annotations

import logging
import re
import sys
import threading

MASK = "***"

_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # URL 쿼리·폼: crtfc_key=…, appkey=…, secretkey=…, token=…
    (re.compile(r"(?i)\b(crtfc_key|appkey|secretkey|app_key|secret_key|access_token|token)=([^&\s\"'<>]+)"),
     r"\1=" + MASK),
    # JSON·dict: "appkey": "…" / 'token': '…'
    (re.compile(r"""(?i)(["'](?:crtfc_key|appkey|secretkey|app_key|secret_key|access_token|token)["']\s*:\s*["'])"""
                r"""([^"']+)(["'])"""), r"\1" + MASK + r"\3"),
    # 헤더: authorization: Bearer …
    (re.compile(r"(?i)(bearer\s+)([A-Za-z0-9._\-+/=]+)"), r"\1" + MASK),
]

_secrets: set[str] = set()
_lock = threading.Lock()


def register_secret(value: str | None) -> None:
    """.env에서 읽은 비밀값을 등록한다. 등록된 값은 어디에 나오든 가려진다(8자 미만은 무시)."""
    if value and len(value) >= 8:
        with _lock:
            _secrets.add(value)


def redact(text: object) -> str:
    s = str(text)
    for pat, rep in _PATTERNS:
        s = pat.sub(rep, s)
    with _lock:
        secrets = sorted(_secrets, key=len, reverse=True)
    for v in secrets:
        if v in s:
            s = s.replace(v, MASK)
    return s


class RedactingFormatter(logging.Formatter):
    """메시지·인자·트레이스백을 합친 최종 문자열을 가린다."""

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"


def install_redaction(root: logging.Logger | None = None) -> None:
    """root 로거의 모든 핸들러 포매터를 RedactingFormatter로 바꾼다(이미 바뀐 것은 그대로)."""
    root = root or logging.getLogger()
    for h in root.handlers:
        f = h.formatter
        if isinstance(f, RedactingFormatter):
            continue
        fmt = f._fmt if f is not None else FORMAT   # noqa: SLF001 - 표준 Formatter의 형식 문자열
        h.setFormatter(RedactingFormatter(fmt))


def _excepthook(exc_type, exc, tb) -> None:
    import traceback
    sys.stderr.write(redact("".join(traceback.format_exception(exc_type, exc, tb))))


def setup_logging(fmt: str = FORMAT) -> None:
    """basicConfig + httpx 경고 이상만 + 가림 포매터 + excepthook. 여러 번 불러도 된다."""
    logging.basicConfig(level=logging.INFO, format=fmt)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    install_redaction()
    sys.excepthook = _excepthook
