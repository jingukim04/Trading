"""테스트 공통: 가짜 키움 서버(httpx.MockTransport)와 가짜 시계."""

from __future__ import annotations

import json
from collections import defaultdict, deque
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from goldkey.config import KiwoomConfig, KiwoomCredentials
from goldkey.kiwoom.auth import KST
from goldkey.kiwoom.client import KiwoomClient

FIXTURES = Path(__file__).parent / "fixtures"
FAKE_APPKEY = "FAKE-APPKEY-xyz"
FAKE_SECRET = "FAKE-SECRET-xyz"


def load_fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


class FakeTime:
    """monotonic·sleep·now를 함께 흉내낸다. sleep하면 시계가 그만큼 간다."""

    def __init__(self, start: datetime | None = None) -> None:
        self.t = 1000.0
        self.start = start or datetime(2025, 12, 7, 8, 30, tzinfo=KST)
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.t

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.t += seconds

    def now(self) -> datetime:
        return self.start + timedelta(seconds=self.t - 1000.0)

    def advance(self, seconds: float) -> None:
        self.t += seconds


class FakeKiwoom:
    """api-id별로 응답을 줄 세워 두고 차례로 돌려준다. 받은 요청을 기록한다."""

    def __init__(self, clock: FakeTime) -> None:
        self.clock = clock
        self.queues: dict[str, deque[httpx.Response]] = defaultdict(deque)
        self.requests: list[dict[str, Any]] = []
        self.token_response = load_fixture("au10001")

    def add(self, api_id: str, body: dict[str, Any] | None = None, *, status: int = 200,
            cont_yn: str = "N", next_key: str = "") -> None:
        headers = {"cont-yn": cont_yn, "next-key": next_key, "api-id": api_id}
        content = json.dumps(body if body is not None else {}).encode()
        self.queues[api_id].append(httpx.Response(status, headers=headers, content=content))

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        api_id = "au10001" if request.url.path == "/oauth2/token" else request.headers.get("api-id", "")
        self.requests.append({
            "api_id": api_id,
            "path": request.url.path,
            "headers": dict(request.headers),
            "body": body,
            "t": self.clock.monotonic(),
        })
        if api_id == "au10001" and not self.queues["au10001"]:
            return httpx.Response(200, json=self.token_response)
        if not self.queues[api_id]:
            raise AssertionError(f"준비되지 않은 호출: {api_id}")
        return self.queues[api_id].popleft()

    def calls(self, api_id: str) -> list[dict[str, Any]]:
        return [r for r in self.requests if r["api_id"] == api_id]


@pytest.fixture
def fake_time() -> FakeTime:
    return FakeTime()


@pytest.fixture
def server(fake_time: FakeTime) -> FakeKiwoom:
    return FakeKiwoom(fake_time)


def make_client(server: FakeKiwoom, fake_time: FakeTime, *, exchange: str = "KRX",
                config: KiwoomConfig | None = None) -> KiwoomClient:
    return KiwoomClient(
        KiwoomCredentials(appkey=FAKE_APPKEY, secretkey=FAKE_SECRET),
        config or KiwoomConfig(),
        exchange=exchange,
        base_url="https://api.kiwoom.com",
        transport=httpx.MockTransport(server.handler),
        clock=fake_time.monotonic,
        sleep=fake_time.sleep,
        now=fake_time.now,
    )


@pytest.fixture
async def client(server: FakeKiwoom, fake_time: FakeTime):
    c = make_client(server, fake_time)
    yield c
    await c.aclose()
