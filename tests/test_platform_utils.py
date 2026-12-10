from goldkey import platform_utils as pu


class Rec:
    def __init__(self):
        self.calls = []

    def __call__(self, args, **kw):
        self.calls.append(args)


def test_mac_notify_and_sound(monkeypatch):
    rec = Rec()
    monkeypatch.setattr(pu, "_popen", rec)
    pu.notify('주도 "반도체"', "대장 바뀜", platform="darwin")
    pu.play_sound("alert", platform="darwin")
    assert rec.calls[0][:2] == ["osascript", "-e"]
    assert 'with title "주도 \\"반도체\\""' in rec.calls[0][2]
    assert rec.calls[1] == ["afplay", pu.MAC_SOUNDS["alert"]]


def test_windows_uses_tray_notifier(monkeypatch):
    got = []
    pu.set_tray_notifier(lambda t, b: got.append((t, b)))
    try:
        pu.notify("t", "b", platform="win32")
    finally:
        pu.set_tray_notifier(None)
    assert got == [("t", "b")]


def test_failures_do_not_raise(monkeypatch):
    def boom(*a, **k):
        raise OSError("no osascript")
    monkeypatch.setattr(pu, "_popen", boom)
    pu.notify("t", "b", platform="darwin")
    pu.play_sound(platform="darwin")
    pu.notify("t", "b", platform="linux")


def test_named_sounds_mac_and_windows(monkeypatch):
    import sys
    import types
    rec = Rec()
    monkeypatch.setattr(pu, "_popen", rec)
    pu.play_named("Basso", "SystemHand", platform="darwin")
    assert rec.calls == [["afplay", "/System/Library/Sounds/Basso.aiff"]]
    played = []
    fake = types.SimpleNamespace(SND_ALIAS=1, SND_ASYNC=2, PlaySound=lambda name, flags: played.append((name, flags)))
    monkeypatch.setitem(sys.modules, "winsound", fake)
    pu.play_named("Pop", "SystemDefault", platform="win32")
    assert played == [("SystemDefault", 3)]
    monkeypatch.setattr(pu, "_popen", lambda *a, **k: (_ for _ in ()).throw(OSError("x")))
    pu.play_named("Glass", "SystemAsterisk", platform="darwin")      # 실패해도 예외 없음
