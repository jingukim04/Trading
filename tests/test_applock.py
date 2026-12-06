import subprocess
import sys
import textwrap

import pytest

from goldkey.app.applock import AppAlreadyRunning, AppLock, app_running


def test_lock_and_release(tmp_path):
    p = tmp_path / "app.lock"
    assert not app_running(p)
    with AppLock(p):
        assert "pid=" in p.read_text()
    assert p.exists() and not app_running(p)                # 파일만 남으면 꺼진 것으로 봄


def test_other_process_sees_lock_and_second_lock_fails(tmp_path):
    p = tmp_path / "app.lock"
    code = textwrap.dedent(f"""
        import sys
        from pathlib import Path
        from goldkey.app.applock import AppLock
        lk = AppLock(Path({str(p)!r}))
        lk.acquire()
        print("locked", flush=True)
        sys.stdin.read()
    """)
    proc = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert proc.stdout.readline().strip() == "locked"
        assert app_running(p)
        with pytest.raises(AppAlreadyRunning):
            AppLock(p).acquire()
    finally:
        proc.stdin.close()
        proc.wait(10)
    assert not app_running(p)                               # 프로세스가 끝나면 잠금이 풀림
