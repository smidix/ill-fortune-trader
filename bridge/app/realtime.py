"""ChatGPT realtime voice (OpenAI Realtime API) for the voice assistant.

The browser talks to OpenAI directly over WebRTC (audio both ways, ~0.5 s answers, natural voices, interrupt by
talking). The bridge only
  - mints a short-lived client secret with OPENAI_API_KEY (the key itself never leaves the server), with the same
    system prompt, a live account summary and the same tools as the chat assistant, and
  - runs the tools the model calls (`run_tool`): with a short-lived scoped AI token (ai_read / ai_trade), through
    the bridge's own REST API - so orders still go through TradeGate and every rule, exactly like the chat.
Needs OPENAI_API_KEY in the server's .env (an API key, billed per minute - a ChatGPT subscription doesn't include it).
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any, Dict, List

from . import mcp_server

MODEL = "gpt-realtime"
VOICES = ["marin", "cedar", "alloy", "ash", "ballad", "coral", "echo", "sage", "shimmer", "verse"]
DEFAULT = {"enabled": True, "voice": "marin"}

VOICE_NOTES = """
Du pratar med ägaren i ett röstsamtal i realtid. Prata naturlig, avslappnad svenska som en erfaren tradingkollega i
telefon: korta svar (oftast 1–3 meningar), inga listor, ingen markdown. Säg priser och belopp så att de låter naturliga.
Om ägaren vill lägga, ändra eller stänga en order: kör preview_order (eller kontrollera positionen), säg exakt vad du
tänker göra – riktning, symbol, lot, SL, TP och risk i dollar – och fråga om du ska köra. Utför först när ägaren
tydligt säger ja. Hör du fel på en siffra: fråga hellre en gång till. Vill ägaren sätta upp en strategi: backtesta,
sammanfatta resultatet kort och spara den med save_strategy när ägaren säger ja – annars syns den inte under Agenter.
"""


class RealtimeError(Exception):
    pass


def key() -> str:
    return os.getenv("OPENAI_API_KEY", "").strip()


def available() -> bool:
    return bool(key())


def model() -> str:
    return os.getenv("OPENAI_REALTIME_MODEL", "").strip() or MODEL


def normalize(s: Dict) -> Dict:
    out = {**DEFAULT, **{k: v for k, v in (s or {}).items() if k in DEFAULT}}
    out["enabled"] = bool(out["enabled"])
    if out["voice"] not in VOICES:
        out["voice"] = DEFAULT["voice"]
    return out


def tools(trading: bool) -> List[Dict]:
    return [{"type": "function", "name": name, "description": desc, "parameters": schema}
            for name, desc, schema, _fn, _writes in mcp_server.tools_for(trading)]


def _post(url: str, body: Dict, timeout: float = 15) -> Dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {key()}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raw = e.read()[:400].decode("utf-8", "replace")
        try:
            msg = json.loads(raw).get("error", {}).get("message") or raw
        except Exception:
            msg = raw
        raise RealtimeError(f"OpenAI svarade {e.code}: {msg}")
    except OSError as e:
        raise RealtimeError(f"Når inte OpenAI: {e}")


def create_session(instructions: str, trading: bool, voice: str) -> Dict:
    """A client secret the browser uses to open the WebRTC call (valid a few minutes, one call)."""
    if not available():
        raise RealtimeError("OPENAI_API_KEY saknas i serverns .env.")
    body = {
        "expires_after": {"anchor": "created_at", "seconds": 300},
        "session": {
            "type": "realtime",
            "model": model(),
            "instructions": instructions + "\n" + VOICE_NOTES,
            "audio": {
                "input": {
                    "transcription": {"model": "gpt-4o-mini-transcribe", "language": "sv"},
                    "turn_detection": {"type": "semantic_vad", "eagerness": "high"},
                    "noise_reduction": {"type": "near_field"},
                },
                "output": {"voice": voice},
            },
            "tools": tools(trading),
            "tool_choice": "auto",
        },
    }
    out = _post("https://api.openai.com/v1/realtime/client_secrets", body)
    secret = out.get("value") or (out.get("client_secret") or {}).get("value")
    if not secret:
        raise RealtimeError("OpenAI gav ingen sessionsnyckel.")
    return {"client_secret": secret, "model": model(), "expires_at": out.get("expires_at")}


def run_tool(name: str, arguments: Any, trading: bool, token: str) -> Dict:
    """Run one tool for the realtime model with a scoped AI token (same tools, scopes and rules as the chat)."""
    tool = next((t for t in mcp_server.tools_for(trading) if t[0] == name), None)
    if not tool:
        return {"error": "UNKNOWN_TOOL", "message": f"Okänt verktyg: {name}"}
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments or "{}")
        except ValueError:
            return {"error": "BAD_ARGUMENTS", "message": "Argumenten var inte giltig JSON."}
    mcp_server._local.key = token
    try:
        return {"result": tool[3](arguments or {})}
    except mcp_server.ToolError as e:
        return {"error": e.code or "ERROR", "message": str(e)}
    except Exception as e:  # bad arguments, bridge busy ...
        return {"error": "ERROR", "message": str(e)}
    finally:
        mcp_server._local.key = None


# USD per 1M tokens (OpenAI's list prices). Matched by model-name prefix, most specific first.
PRICES = [
    ("gpt-realtime-mini", {"text_in": 0.60, "cached": 0.06, "audio_in": 10.0, "cached_audio": 0.30, "text_out": 2.40, "audio_out": 20.0}),
    ("gpt-4o-mini-realtime", {"text_in": 0.60, "cached": 0.30, "audio_in": 10.0, "cached_audio": 0.30, "text_out": 2.40, "audio_out": 20.0}),
    ("gpt-realtime", {"text_in": 4.0, "cached": 0.40, "audio_in": 32.0, "cached_audio": 0.40, "text_out": 16.0, "audio_out": 64.0}),
    ("gpt-4o-realtime", {"text_in": 5.0, "cached": 2.50, "audio_in": 40.0, "cached_audio": 2.50, "text_out": 20.0, "audio_out": 80.0}),
]
TRANSCRIBE = {"audio_in": 1.25, "text_in": 1.25, "text_out": 5.0}  # gpt-4o-mini-transcribe


def _price(m: str) -> Dict:
    return next((p for prefix, p in PRICES if (m or "").startswith(prefix)), PRICES[2][1])


def cost(m: str, usage: Dict) -> Dict:
    """Tokens and USD of one realtime response (`response.usage` from the Realtime API)."""
    p = _price(m)
    i = usage.get("input_token_details") or {}
    o = usage.get("output_token_details") or {}
    cd = i.get("cached_tokens_details") or {}
    cached_audio = int(cd.get("audio_tokens") or 0)
    cached_text = int(cd.get("text_tokens") or max(0, int(i.get("cached_tokens") or 0) - cached_audio))
    audio_in = max(0, int(i.get("audio_tokens") or 0) - cached_audio)
    text_in = max(0, int(i.get("text_tokens") or 0) - cached_text)
    usd = (text_in * p["text_in"] + cached_text * p["cached"] + audio_in * p["audio_in"] + cached_audio * p["cached_audio"]
           + int(o.get("text_tokens") or 0) * p["text_out"] + int(o.get("audio_tokens") or 0) * p["audio_out"]) / 1e6
    return {"input": int(usage.get("input_tokens") or 0), "output": int(usage.get("output_tokens") or 0),
            "cached": cached_audio + cached_text, "cost_usd": usd}


def transcribe_cost(usage: Dict) -> Dict:
    """The speech-to-text of what you said (billed separately; `usage` of the transcription event)."""
    i = usage.get("input_token_details") or {}
    audio = int(i.get("audio_tokens") or usage.get("input_tokens") or 0)
    text_in = int(i.get("text_tokens") or 0)
    out = int(usage.get("output_tokens") or 0)
    usd = (audio * TRANSCRIBE["audio_in"] + text_in * TRANSCRIBE["text_in"] + out * TRANSCRIBE["text_out"]) / 1e6
    if usage.get("type") == "duration" and usage.get("seconds"):
        usd = float(usage["seconds"]) / 60 * 0.003
    return {"input": audio + text_in, "output": out, "cached": 0, "cost_usd": usd}
