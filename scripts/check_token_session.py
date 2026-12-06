"""같은 앱키를 여러 프로그램이 쓸 때의 동작 확인. 주도센터 앱을 끈 상태에서 돌린다.

① 토큰 A로 ka10001 → 토큰 B를 새로 받음 → 토큰 A로 다시 ka10001 (새 토큰을 받으면 옛 토큰이 무효가 되는지)
② 토큰으로 WebSocket 연결 1 LOGIN → 연결 2 LOGIN → 연결 1이 끊기는지 관찰
토큰 값은 출력하지 않는다.

실행: uv run python scripts/check_token_session.py
"""

from __future__ import annotations

import asyncio
import json

import httpx
from _common import require_no_app, setup_logging

from goldkey.config import load_config, load_kiwoom_credentials
from goldkey.kiwoom.auth import TOKEN_PATH, token_request_body
from goldkey.kiwoom.client import REAL_BASE_URL
from goldkey.kiwoom.realtime import WS_URL, default_connect

WATCH_SEC = 30


async def issue(http: httpx.AsyncClient, creds) -> str:
    r = await http.post(TOKEN_PATH, json=token_request_body(creds.appkey, creds.secretkey),
                        headers={"api-id": "au10001", "Content-Type": "application/json;charset=UTF-8"})
    return r.json()["token"]


async def ka10001(http: httpx.AsyncClient, token: str) -> str:
    await asyncio.sleep(0.3)
    r = await http.post("/api/dostk/stkinfo", json={"stk_cd": "005930"},
                        headers={"api-id": "ka10001", "authorization": f"Bearer {token}",
                                 "Content-Type": "application/json;charset=UTF-8"})
    d = r.json()
    return f"HTTP {r.status_code} return_code={d.get('return_code')} {str(d.get('return_msg'))[:60]}"


async def login(token: str):
    ws = await default_connect(WS_URL)
    await ws.send(json.dumps({"trnm": "LOGIN", "token": token}))
    while True:
        m = json.loads(await asyncio.wait_for(ws.recv(), 10))
        if m.get("trnm") == "PING":
            await ws.send(json.dumps(m))
            continue
        return ws, f"return_code={m.get('return_code')} {m.get('return_msg')}"


async def watch(ws, sec: float) -> str:
    end = asyncio.get_running_loop().time() + sec
    events = []
    while True:
        left = end - asyncio.get_running_loop().time()
        if left <= 0:
            return "끊기지 않음" + (f" (받은 것: {', '.join(events)})" if events else "")
        try:
            raw = await asyncio.wait_for(ws.recv(), left)
        except asyncio.TimeoutError:
            continue
        except Exception as exc:
            return f"끊김: {type(exc).__name__} {getattr(exc, 'reason', '') or ''}".strip()
        m = json.loads(raw)
        events.append(f"{m.get('trnm')} {m.get('return_code', '')} {m.get('return_msg', '')}".strip())
        if m.get("trnm") == "PING":
            await ws.send(raw)


async def main() -> None:
    require_no_app()   # WebSocket을 연다: 앱이 켜져 있으면 거부
    setup_logging()
    cfg = load_config()
    creds = load_kiwoom_credentials()
    async with httpx.AsyncClient(base_url=REAL_BASE_URL, timeout=30) as http:
        print("① 새 토큰을 받으면 옛 토큰이 무효가 되는가")
        a = await issue(http, creds)
        print("   토큰 A로 조회:", await ka10001(http, a))
        await asyncio.sleep(0.3)
        b = await issue(http, creds)
        print("   토큰 B 발급. A와 같은 값인가:", a == b)
        print("   토큰 A로 다시 조회:", await ka10001(http, a))
        print("   토큰 B로 조회:", await ka10001(http, b))

        print(f"\n② 같은 앱키로 WebSocket에 두 번 LOGIN하면 앞 연결이 끊기는가({WATCH_SEC}초 관찰)")
        ws1, r1 = await login(b)
        print("   연결 1 LOGIN:", r1)
        ws2, r2 = await login(b)
        print("   연결 2 LOGIN(같은 토큰):", r2)
        res1, res2 = await asyncio.gather(watch(ws1, WATCH_SEC), watch(ws2, 1))
        print("   연결 1:", res1)
        await ws1.close()
        c = await issue(http, creds)
        ws3, r3 = await login(c)
        print("   연결 3 LOGIN(새 토큰 C):", r3)
        res2b, res3 = await asyncio.gather(watch(ws2, WATCH_SEC), watch(ws3, 1))
        print("   연결 2(토큰 B):", res2b)
        for w in (ws2, ws3):
            await w.close()
    print(f"\n키움 설정 exchange={cfg.exchange}. 결과를 docs/design.md 0장 '같은 앱키' 항목과 비교하세요.")


if __name__ == "__main__":
    asyncio.run(main())
