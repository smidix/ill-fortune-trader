"""Text-to-speech endpoints with the engines faked (no network in tests). Run: pytest -q"""
import sys
import types

import pytest

from app import tts
from tests.test_ai import H, env  # noqa: F401


def test_options_and_settings(env, monkeypatch):
    c, _, _ = env
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    d = c.get("/tts/options", headers=H).json()
    eng = {e["id"]: e for e in d["engines"]}
    assert eng["edge"]["available"] and not eng["openai"]["available"] and eng["openai"]["needs"] == "OPENAI_API_KEY"
    assert d["settings"]["engine"] == "edge"
    s = c.put("/tts/settings", json={"engine": "edge", "voice": "sv-SE-MattiasNeural", "rate": 9}, headers=H).json()
    assert s["voice"] == "sv-SE-MattiasNeural" and s["rate"] == 1.5
    assert c.put("/tts/settings", json={"engine": "nope"}, headers=H).json()["engine"] == "edge"
    tok = __import__("app.main", fromlist=["S"]).S.ai.issue_token(trading=True)
    assert c.post("/tts", json={"text": "hej"}, headers={"Authorization": f"Bearer {tok}"}).status_code == 403


def test_edge_synthesis(env, monkeypatch):
    c, _, _ = env
    seen = {}

    class Communicate:
        def __init__(self, text, voice, rate="+0%", **k):
            seen.update(text=text, voice=voice, rate=rate)

        async def stream(self):
            yield {"type": "WordBoundary"}
            yield {"type": "audio", "data": b"ID3abc"}
            yield {"type": "audio", "data": b"def"}

    monkeypatch.setitem(sys.modules, "edge_tts", types.SimpleNamespace(Communicate=Communicate))
    c.put("/tts/settings", json={"voice": "sv-SE-HilleviNeural", "rate": 1.1}, headers=H)
    r = c.post("/tts", json={"text": "Hej   där"}, headers=H)
    assert r.status_code == 200 and r.headers["content-type"] == "audio/mpeg" and r.content == b"ID3abcdef"
    assert seen == {"text": "Hej där", "voice": "sv-SE-HilleviNeural", "rate": "+10%"}


def test_keyed_engines_and_errors(env, monkeypatch):
    c, _, _ = env
    assert "inte tillgänglig" in c.post("/tts", json={"text": "hej", "engine": "openai"}, headers=H).json()["detail"]
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    calls = []

    def post(url, body, headers, timeout=30):
        calls.append((url, body, headers))
        return b"MP3"

    monkeypatch.setattr(tts, "_post", post)
    r = c.post("/tts", json={"text": "hej", "engine": "openai"}, headers=H)
    assert r.content == b"MP3" and calls[0][1]["voice"] == "nova" and calls[0][2]["Authorization"] == "Bearer sk-test"

    def broken(*a, **k):
        raise OSError("dns")

    monkeypatch.setattr(tts, "_post", broken)
    r = c.post("/tts", json={"text": "hej", "engine": "openai"}, headers=H)
    assert r.status_code == 503 and "dns" in r.json()["detail"]


def test_slow_engine_times_out_fast(env, monkeypatch):
    import asyncio
    c, _, _ = env
    monkeypatch.setattr(tts, "TIMEOUT", 0.2)

    class Hang:
        def __init__(self, *a, **k):
            pass

        async def stream(self):
            await asyncio.sleep(5)
            yield {"type": "audio", "data": b"x"}

    monkeypatch.setitem(sys.modules, "edge_tts", types.SimpleNamespace(Communicate=Hang))
    import time
    t0 = time.time()
    r = c.post("/tts", json={"text": "hej"}, headers=H)
    assert r.status_code == 503 and "svarade inte" in r.json()["detail"] and time.time() - t0 < 2
    tts._down.clear()


def test_failed_engine_fails_fast_until_tested(env, monkeypatch):
    import asyncio
    import time
    c, _, _ = env
    monkeypatch.setattr(tts, "TIMEOUT", 0.3)
    tts._down.clear()
    calls = []

    class Hang:
        def __init__(self, *a, **k):
            calls.append(1)

        async def stream(self):
            await asyncio.sleep(5)
            yield {"type": "audio", "data": b"x"}

    monkeypatch.setitem(sys.modules, "edge_tts", types.SimpleNamespace(Communicate=Hang))
    assert c.post("/tts", json={"text": "hej"}, headers=H).status_code == 503
    t0 = time.time()
    r = c.post("/tts", json={"text": "igen"}, headers=H)  # no new attempt: answers at once with the same reason
    assert r.status_code == 503 and "svarade inte" in r.json()["detail"] and time.time() - t0 < 0.2 and len(calls) == 1
    assert c.post("/tts", json={"text": "test", "test": True}, headers=H).status_code == 503 and len(calls) == 2
    tts._down.clear()


def test_diagnose_reports_the_failing_step(env, monkeypatch):
    import socket
    c, _, _ = env

    def no_dns(*a, **k):
        raise socket.gaierror(-2, "Name or service not known")

    monkeypatch.setattr(socket, "getaddrinfo", no_dns)
    steps = c.get("/tts/diagnose", headers=H).json()["steps"]
    assert len(steps) == 1 and steps[0]["ok"] is False and "gaierror" in steps[0]["detail"]
