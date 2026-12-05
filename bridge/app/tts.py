"""Text-to-speech for the voice assistant: natural voices instead of the browser's built-in one.

Engines (the app lets the owner pick; keys only ever live in the server's .env):
- edge:       Microsoft's neural voices (the ones Edge's "Read aloud" uses). Free, no key. Default.
- openai:     OpenAI TTS (the ChatGPT voices). Needs OPENAI_API_KEY - a ChatGPT subscription doesn't include it.
- elevenlabs: ElevenLabs multilingual. Needs ELEVENLABS_API_KEY (free tier ~10k characters/month).
- google:     Google Cloud Text-to-Speech. Needs GOOGLE_TTS_API_KEY (free monthly quota, billing account needed).
- browser:    no server audio; the app falls back to the browser's own voice.
All return MP3 bytes.
"""
from __future__ import annotations

import base64
import json
import os
import urllib.request
from typing import Dict, List, Optional

MAX_CHARS = 1500
TIMEOUT = 6.0  # seconds per request; the app falls back to the device's voice rather than keep the user waiting

VOICES: Dict[str, List[Dict]] = {
    "edge": [
        {"id": "sv-SE-SofieNeural", "label": "Sofie"},
        {"id": "sv-SE-MattiasNeural", "label": "Mattias"},
        {"id": "sv-SE-HilleviNeural", "label": "Hillevi"},
    ],
    "openai": [
        {"id": "nova", "label": "Nova"}, {"id": "shimmer", "label": "Shimmer"}, {"id": "coral", "label": "Coral"},
        {"id": "sage", "label": "Sage"}, {"id": "alloy", "label": "Alloy"}, {"id": "echo", "label": "Echo"},
        {"id": "onyx", "label": "Onyx"},
    ],
    "elevenlabs": [
        {"id": "21m00Tcm4TlvDq8ikWAM", "label": "Rachel"},
        {"id": "EXAVITQu4vr4xnSDxMaL", "label": "Sarah"},
        {"id": "pNInz6obpgDQGcFmaJgB", "label": "Adam"},
    ],
    "google": [
        {"id": "sv-SE-Wavenet-A", "label": "Wavenet A"},
        {"id": "sv-SE-Wavenet-C", "label": "Wavenet C"},
        {"id": "sv-SE-Wavenet-E", "label": "Wavenet E"},
    ],
    "browser": [{"id": "", "label": "Enhetens röst"}],
}
LABELS = {"edge": "Microsoft neural (gratis)", "openai": "OpenAI / ChatGPT-röster", "elevenlabs": "ElevenLabs",
          "google": "Google", "browser": "Webbläsarens röst"}
KEYS = {"openai": "OPENAI_API_KEY", "elevenlabs": "ELEVENLABS_API_KEY", "google": "GOOGLE_TTS_API_KEY"}
DEFAULT = {"engine": "edge", "voice": "sv-SE-SofieNeural", "rate": 1.0}


class TTSError(Exception):
    pass


def available(engine: str) -> bool:
    if engine in ("edge", "browser"):
        return True
    return bool(os.getenv(KEYS.get(engine, ""), "").strip())


def options() -> List[Dict]:
    return [{"id": e, "label": LABELS[e], "available": available(e), "voices": VOICES[e],
             "needs": KEYS.get(e)} for e in VOICES]


def normalize(s: Dict) -> Dict:
    out = {**DEFAULT, **{k: v for k, v in (s or {}).items() if k in DEFAULT}}
    if out["engine"] not in VOICES:
        out["engine"] = DEFAULT["engine"]
    if out["voice"] not in {v["id"] for v in VOICES[out["engine"]]}:
        out["voice"] = VOICES[out["engine"]][0]["id"]
    out["rate"] = min(1.5, max(0.7, float(out["rate"])))
    return out


def _post(url: str, body: Dict, headers: Dict, timeout: float = TIMEOUT) -> bytes:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    except urllib.error.HTTPError as e:  # type: ignore[attr-defined]
        raise TTSError(f"{e.code}: {e.read()[:200].decode('utf-8', 'replace')}")


async def _edge(text: str, voice: str, rate: float) -> bytes:
    import edge_tts  # imported lazily: optional dependency
    pct = int(round((rate - 1) * 100))
    # short network timeouts so a blocked connection shows its real error instead of only "no answer in 6 s"
    com = edge_tts.Communicate(text, voice, rate=f"{pct:+d}%", connect_timeout=4, receive_timeout=5)
    chunks = []
    async for ch in com.stream():
        if ch.get("type") == "audio":
            chunks.append(ch["data"])
    if not chunks:
        raise TTSError("Inget ljud från Microsofts röst-tjänst.")
    return b"".join(chunks)


FAIL_PAUSE = 60.0  # after a failure, answer "unavailable" at once for a while instead of making every sentence wait
_down: Dict[str, tuple] = {}  # engine -> (until monotonic time, error)


async def synthesize(text: str, engine: str, voice: str, rate: float = 1.0, force: bool = False) -> bytes:
    """MP3 bytes for `text`, within TIMEOUT seconds. Raises TTSError (the app then uses the device's voice).
    `force` (the settings page's test) tries even if the engine failed a moment ago."""
    import asyncio
    import time
    until, why = _down.get(engine, (0.0, ""))
    if not force and time.monotonic() < until:
        raise TTSError(why)
    try:
        out = await asyncio.wait_for(_synthesize(text, engine, voice, rate), TIMEOUT)
        _down.pop(engine, None)
        return out
    except asyncio.TimeoutError:
        err = TTSError(f"{LABELS.get(engine, engine)} svarade inte inom {TIMEOUT:.0f} s (servern når troligen inte tjänsten).")
    except TTSError as e:
        err = e
    if engine != "browser" and available(engine):
        _down[engine] = (time.monotonic() + FAIL_PAUSE, str(err))
    raise err


async def _synthesize(text: str, engine: str, voice: str, rate: float = 1.0) -> bytes:
    import asyncio
    text = " ".join(text.split())[:MAX_CHARS]
    if not text:
        raise TTSError("Ingen text.")
    if not available(engine) or engine == "browser":
        raise TTSError(f"Rösten {LABELS.get(engine, engine)} är inte tillgänglig på servern.")
    try:
        if engine == "edge":
            return await _edge(text, voice, rate)
        if engine == "openai":
            return await asyncio.to_thread(_post, "https://api.openai.com/v1/audio/speech", {
                "model": "gpt-4o-mini-tts", "voice": voice, "input": text, "response_format": "mp3", "speed": rate,
                "instructions": "Tala naturlig, avslappnad svenska som en erfaren tradingkollega."},
                {"Authorization": f"Bearer {os.getenv('OPENAI_API_KEY', '').strip()}"})
        if engine == "elevenlabs":
            return await asyncio.to_thread(_post, f"https://api.elevenlabs.io/v1/text-to-speech/{voice}?output_format=mp3_44100_128",
                                           {"text": text, "model_id": "eleven_multilingual_v2"},
                                           {"xi-api-key": os.getenv("ELEVENLABS_API_KEY", "").strip()})
        if engine == "google":
            raw = await asyncio.to_thread(
                _post, f"https://texttospeech.googleapis.com/v1/text:synthesize?key={os.getenv('GOOGLE_TTS_API_KEY', '').strip()}",
                {"input": {"text": text}, "voice": {"languageCode": "sv-SE", "name": voice},
                 "audioConfig": {"audioEncoding": "MP3", "speakingRate": rate}}, {})
            return base64.b64decode(json.loads(raw)["audioContent"])
    except TTSError:
        raise
    except Exception as e:  # network, missing package ...
        raise TTSError(f"{LABELS.get(engine, engine)}: {type(e).__name__}: {e}".rstrip(": "))
    raise TTSError("Okänd röstmotor.")


EDGE_HOST = "speech.platform.bing.com"


async def diagnose(voice: str = "sv-SE-SofieNeural") -> List[Dict]:
    """Step by step: why can't the server reach Microsoft's voices? (Shown on the settings page.)"""
    import asyncio
    import email.utils
    import socket
    import ssl
    import time

    steps: List[Dict] = []

    async def step(name: str, coro, timeout: float):
        t0 = time.perf_counter()
        try:
            detail = await asyncio.wait_for(coro, timeout)
            steps.append({"step": name, "ok": True, "ms": round((time.perf_counter() - t0) * 1000), "detail": detail or ""})
            return True
        except asyncio.TimeoutError:
            why = f"inget svar inom {timeout:.0f} s"
        except Exception as e:  # report whatever went wrong
            why = f"{type(e).__name__}: {e}"
        steps.append({"step": name, "ok": False, "ms": round((time.perf_counter() - t0) * 1000), "detail": why})
        return False

    async def dns():
        infos = await asyncio.get_running_loop().getaddrinfo(EDGE_HOST, 443, type=socket.SOCK_STREAM)
        return ", ".join(sorted({i[4][0] for i in infos})[:4])

    async def tls():
        r, w = await asyncio.open_connection(EDGE_HOST, 443, ssl=ssl.create_default_context())
        w.close()
        return "ok"

    def clock():
        req = urllib.request.Request(f"https://{EDGE_HOST}/", method="HEAD")
        try:
            with urllib.request.urlopen(req, timeout=6) as r:
                date = r.headers.get("Date")
        except urllib.error.HTTPError as e:  # type: ignore[attr-defined]
            date = e.headers.get("Date")
        if not date:
            return "ingen tid i svaret"
        skew = time.time() - email.utils.parsedate_to_datetime(date).timestamp()
        if abs(skew) > 60:
            raise TTSError(f"serverns klocka går {skew:+.0f} s fel – Microsoft kräver rätt tid. Synka klockan i Windows.")
        return f"klockan stämmer ({skew:+.0f} s)"

    async def synth():
        audio = await _edge("Hej, det här är ett test.", voice, 1.0)
        return f"{len(audio) // 1024} kB ljud"

    if await step("Namnuppslag (DNS)", dns(), 5) and await step("Krypterad anslutning (443)", tls(), 6):
        await step("Serverns klocka", asyncio.to_thread(clock), 8)
        await step("Microsoft-rösten", synth(), 20)
    return steps
