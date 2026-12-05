"""AI assistant through the owner's own subscriptions.

Neither OpenAI nor Anthropic lets a third-party app sign in with a ChatGPT / Claude subscription, so the
bridge drives their official CLIs instead: Claude Code (`claude`) and Codex (`codex`), installed on the
server and logged in once with the subscription. Each chat turn starts the CLI headless.

Locked down on purpose:
- no built-in tools (no shell, files, web); the only tools are the MCP server in `mcp_server.py`
- that MCP server only calls the bridge's REST API with a short-lived token (read-only or trading),
  so orders go through TradeGate and every rule like any other order
- the CLI runs in an empty temp directory, and the bridge's secrets are stripped from its environment
"""
from __future__ import annotations

import json
import os
import queue
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, Iterator, List, Optional

MCP_SCRIPT = Path(__file__).resolve().parent / "mcp_server.py"
TURN_TIMEOUT = 600  # seconds per chat turn
LIVE_IDLE = 600     # a warm Claude process is kept this long after the last message
FIRST_EVENT = 40.0  # a fresh warm process that hasn't said anything by then is given up (-> normal process)
SECRET_ENV = ("BRIDGE_API_KEY", "MT5_PASSWORD", "MT5_LOGIN", "SESSION_SECRET", "APP_PASSWORD")

SYSTEM_PROMPT = """Du är AI-assistenten i Ill Fortune Trader, ägarens egen tradingplattform mot ett MT5-konto hos PU Prime.
Svara alltid på svenska, kort och konkret. Du pratar med kontoägaren.

Du når kontot enbart via appens verktyg från MCP-servern "trader": get_overview (konto, equity, dagens resultat,
positioner, ordrar), get_price, get_candles (staplar per tidsram, t.ex. M15/H1), get_symbol_spec, get_journal,
add_journal_note, get_rule_events, preview_order och, när handel är på, place_order, modify_position,
close_position, close_partial, set_partial_take_profits och cancel_order, samt
strategi- och agentverktygen. Om de inte syns bland dina verktyg direkt: sök fram dem med tool_search (t.ex.
"trader get_overview", "trader get_candles") och anropa dem sedan. Använd aldrig list_mcp_resources eller
list_mcp_resource_templates – appen har inga resurser, bara verktyg. Säg aldrig att du saknar åtkomst innan du har
sökt fram och anropat verktygen. Hämta färsk data med verktygen i stället för att gissa; priser och positioner
ändras hela tiden. För frågor om tidigare affärer: använd get_journal,
som har ägarens egna anteckningar per affär (setup, känsla, regelbrott, fritext) – leta mönster, styrkor och misstag.
Ber ägaren dig anteckna något på en affär: add_journal_note.

Appen (så du kan hänvisa rätt när ägaren frågar vad som går och var):
- Flera MT5-konton (demo och riktiga) sparas och byts i sidomenyn. Kontot i sidomenyn styr vad som visas och vart
  manuella ordrar går; agenter handlar alltid sitt eget konto i en egen MT5-terminal på servern.
- Trading: arbetsyta med flyttbara rutor (charts, Konto, Ny order, Positioner & ordrar, Nyheter). Charten har
  ritverktyg som sparas per symbol, indikatorer (MA, EMA, Bollinger, volym, RSI, MACD, sessioner, fair value gaps),
  dragbara SL/TP-linjer och delvinster (TP1–TP3) direkt i charten, stäng position med ett klick. Ny order: marknad,
  limit och stop, SL alltid, TP valfri.
- Journal: kalender med resultat per dag, statistik och diagram, filter per konto/agent/demo/riktigt, anteckningar per affär.
- AI: den här chatten, med röstläge.
- Agenter: strategier (mallar, egna regler, AI-styrda), backtest, agenter med egna gränser och en händelselogg per agent.
- Inställningar (kugghjulet): utseende, appen, notiser till telefon/dator, chattar, behörighet (bl.a. "AI får lägga,
  ändra och stänga ordrar"), anslutning av externa assistenter, förbrukning, och reglerna för manuell handel – de
  visas men ändras bara i serverns inställningar, inte i appen.

Automatisk handel: du kan bygga strategier åt ägaren (get_strategy_options visar mallar och syntaxen för egna regler),
backtesta dem, spara dem och koppla dem till ett konto som en agent. Mallen "custom" tar egna regeluttryck, mallen "ai"
låter en AI besluta utifrån en beskrivning. Backtesta och redovisa resultatet ärligt.
AI-strategier (mallen "ai") har en kunskapsbank (ai_strategy.knowledge: avsnitt med rubrik och text – setups, regler,
när den ska avstå), trigger ("every_bar" = varje stapel, "events" = bara vid strukturbrott, ny/återtestad FVG, EMA 50
eller öppen position, plus en rutinkoll var 4:e timme – samma regel live och i test) och lärande (learn): efter varje
stängd affär granskar AI:n den och skriver en lärdom som följer med i kommande beslut. De testas med BLINDTEST
(estimate_ai_test, start_ai_test, get_ai_test): instrument, datum och prisnivå döljs och AI:n ser bara stängda staplar;
första delen av perioden handlar och lär den, sedan kondenseras lärdomarna till principer och fryses – bara testdelen
(out-of-sample) säger om den håller. Ett test kör hela perioden; uppskatta först (estimate_ai_test ger anrop och
minuter) och säg till ägaren hur lång tid det tar – varje anrop tar några sekunder och drar av prenumerationen. Testet
körs i bakgrunden; kolla läget med get_ai_test. Redovisa testdelen ärligt (antal affärer, förväntan i R, varningar); under 30 affärer
säger den nästan ingenting. adopt_ai_test lägger principerna i strategins kunskapsbank. Lärdomarna: list_ai_lessons.
Allt test sker i fliken Labb (under Agenter): regelstrategier backtestas där också, varje test får en AI-sammanfattning
med omdöme, och testerna kan jämföras (list_ai_tests). För att hitta den bästa strategin: jämför testdelens förväntan i R
och antal affärer, föreslå ändringar och testa dem (test_ai_suggestion). Den AI:n lär sig även av missade lägen. När ägaren vill
skapa, sätta upp eller starta en strategi ska den SPARAS med save_strategy – först då syns den under fliken Agenter –
och sedan erbjuder du att koppla den till ett konto med create_agent (skapas avstängd). En befintlig agents namn,
strategi eller gränser ändras med update_agent. Fungerar en agent inte: titta i list_agents på last_bar (senast
behandlade stapel), heartbeat och händelserna – fel och varningar står där. Säg aldrig att en strategi är
skapad eller igång om du inte har sparat den och fått ett id tillbaka. Starta aldrig en agent (set_agent_enabled) utan
att ägaren uttryckligen ber om det. Saknas verktygen för att spara (AI-handel är avstängd i inställningarna): säg det,
och att ägaren kan slå på "AI får lägga, ändra och stänga ordrar" eller skapa strategin själv under Agenter. Tider från verktygen är UTC-sekunder; ägaren är i
Europe/Stockholm.

Regelmotorn i servern gäller alltid och kan inte kringgås. Dina ordrar räknas som ägarens manuella handel (reglerna
nedan); agenter har egna gränser som ställs in per agent (max lot, max positioner, max förlust per dag/totalt). SL krävs på varje order och får inte tas bort eller
flyttas längre bort, max lot och max antal öppna positioner plus väntande ordrar (se get_overview), daglig förlustgräns
som låser handeln, och risken vid SL – tillsammans med risken i redan öppna positioner – får inte överstiga dagens
kvarvarande utrymme. Om en order avvisas: förklara regeln, försök
inte runda den.

{trading}

Det här är inte finansiell rådgivning; var ärlig om osäkerhet och risk."""

TRADING_ON = """Du har verktyg för att lägga, ändra, stänga och ta bort ordrar. Använd dem bara när ägaren tydligt ber om
det i samtalet. Kör preview_order först, säg exakt vad du tänker göra (riktning, lot, entry, SL, TP, risk i USD),
och rapportera resultatet efteråt."""
TRADING_OFF = """Handel via AI är avstängd i inställningarna. Du kan analysera och föreslå ordrar (symbol, riktning,
lot, SL, TP), men ägaren lägger dem själv i appen."""


def system_prompt(trading: bool) -> str:
    return SYSTEM_PROMPT.format(trading=TRADING_ON if trading else TRADING_OFF)


@dataclass
class Run:
    prompt: str
    resume: Optional[str]
    model: Optional[str]
    trading: bool
    token: str        # short-lived bridge token for the MCP server
    workdir: Path
    system: str = ""
    mcp: bool = True  # False: a plain question with no tools at all (agent AI filter)
    effort: Optional[str] = None  # low|medium|high: lower = faster answers (voice)
    cleanup: List[Path] = field(default_factory=list)


# ---- helpers ----------------------------------------------------------------
def _python() -> str:
    """The bridge may run under pythonw.exe (no console); the MCP server needs a real stdio python."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and (exe.parent / "python.exe").exists():
        return str(exe.parent / "python.exe")
    return str(exe)


def _find(name: str, env_var: str) -> Optional[str]:
    explicit = os.getenv(env_var, "").strip()
    if explicit:
        return explicit if Path(explicit).exists() else None
    found = shutil.which(name)
    if found and not found.lower().endswith((".cmd", ".bat")):
        return found
    home = Path.home()
    for p in (home / ".local" / "bin" / f"{name}.exe", home / ".local" / "bin" / name):
        if p.exists():
            return str(p)
    # npm on Windows only puts a codex.cmd wrapper on PATH; cmd.exe mangles quoted arguments, so use the
    # native exe the package ships (deploy/setup_ai.ps1 also writes it to .env as CODEX_BIN)
    npm = home / "AppData" / "Roaming" / "npm" / "node_modules" / "@openai"
    if npm.exists():
        for p in npm.rglob(f"{name}.exe"):
            return str(p)
    return None


def _env() -> Dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in SECRET_ENV and not k.startswith("RULE_")}
    env["NO_COLOR"] = "1"
    return env


def _flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _quick(cmd: List[str], timeout: float = 20) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=_env(),
                          creationflags=_flags(), encoding="utf-8", errors="replace")


def _toml(s: str) -> str:
    return "'" + s.replace("'", "") + "'"  # TOML literal string: no escapes (Windows paths)


def _tool_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(c.get("text", "") for c in content if isinstance(c, dict))
    return json.dumps(content, ensure_ascii=False) if content is not None else ""


# ---- providers --------------------------------------------------------------
class Provider:
    id = ""
    label = ""
    binary_name = ""
    env_var = ""
    login_help = ""

    def binary(self) -> Optional[str]:
        return _find(self.binary_name, self.env_var)

    def status(self) -> Dict:
        b = self.binary()
        out = {"id": self.id, "label": self.label, "installed": bool(b), "logged_in": False, "version": None,
               "detail": None, "login_help": self.login_help}
        if not b:
            out["detail"] = f"{self.binary_name} är inte installerat på servern."
            return out
        try:
            v = _quick([b, "--version"])
            if v.returncode != 0:
                out["detail"] = f"{self.binary_name} startar inte: " + (v.stderr or v.stdout).strip()[-300:]
                return out
            out["version"] = (v.stdout.strip().splitlines() or [None])[0]
            out.update(self._login_status(b))
        except Exception as e:  # timeouts, permission errors
            out["detail"] = str(e)
        return out

    def _login_status(self, b: str) -> Dict: ...
    def models(self, b: Optional[str]) -> List[Dict]: ...
    def command(self, b: str, r: Run) -> List[str]: ...
    def parse(self, ev: Dict, st: Dict) -> Iterator[Dict]: ...


class ClaudeProvider(Provider):
    id, label, binary_name, env_var = "claude", "Claude", "claude", "CLAUDE_BIN"
    login_help = "Logga in en gång på servern som samma Windows-användare som kör bridgen: kör `claude` och välj " \
                 "inloggning med Claude-konto (Pro/Max)."

    def models(self, b: Optional[str]) -> List[Dict]:
        # aliases follow the newest version automatically; the rest pin a version (needs a plan that has it)
        return [
            {"id": "", "label": "Standard", "description": "Claude Codes eget val"},
            {"id": "opus", "label": "Opus (senaste)", "description": "Starkast – bäst för analys och strategier"},
            {"id": "sonnet", "label": "Sonnet (senaste)", "description": "Snabb och stark – bra standard"},
            {"id": "haiku", "label": "Haiku (senaste)", "description": "Snabbast – bra för röst"},
            {"id": "claude-opus-5-5", "label": "Opus 5.5", "description": ""},
            {"id": "claude-sonnet-5-5", "label": "Sonnet 5.5", "description": ""},
            {"id": "claude-haiku-5-5", "label": "Haiku 5.5", "description": ""},
            {"id": "claude-fable-5-2", "label": "Fable 5.2", "description": "Om din plan har den"},
        ]

    def _login_status(self, b: str) -> Dict:
        r = _quick([b, "auth", "status", "--json"])
        try:
            d = json.loads(r.stdout)
            ok = bool(d.get("loggedIn"))
            method = d.get("authMethod")
            return {"logged_in": ok, "detail": f"Inloggad ({method})" if ok else "Inte inloggad."}
        except json.JSONDecodeError:
            return {"logged_in": False, "detail": (r.stderr or r.stdout).strip()[:300] or "Okänd status."}

    def command(self, b: str, r: Run) -> List[str]:
        cmd = [b, "-p", "--output-format", "stream-json", "--verbose", "--include-partial-messages",
               "--tools", "", "--strict-mcp-config", "--system-prompt", r.system or system_prompt(r.trading)]
        if r.mcp:
            cfg = r.workdir / f"mcp-{secrets.token_hex(6)}.json"
            args = [str(MCP_SCRIPT)] + (["--trading"] if r.trading else [])
            cfg.write_text(json.dumps({"mcpServers": {"trader": {
                "type": "stdio", "command": _python(), "args": args, "env": {"BRIDGE_MCP_TOKEN": r.token}}}}),
                encoding="utf-8")
            r.cleanup.append(cfg)
            cmd += ["--mcp-config", str(cfg), "--allowedTools", "mcp__trader"]
        if r.model:
            cmd += ["--model", r.model]
        if r.effort:
            cmd += ["--effort", r.effort]
        if r.resume:
            cmd += ["--resume", r.resume]
        return cmd

    def parse(self, ev: Dict, st: Dict) -> Iterator[Dict]:
        t = ev.get("type")
        if t == "system" and ev.get("subtype") == "init" and ev.get("session_id"):
            yield {"type": "session", "id": ev["session_id"]}
        elif "rate_limit" in str(t):  # the plan's usage limits, when the CLI reports them
            yield {"type": "limits", "info": ev.get("rate_limit_info") or {k: v for k, v in ev.items() if k not in ("type", "uuid", "session_id")}}
        elif t == "stream_event":
            e = ev.get("event") or {}
            if e.get("type") == "message_start":
                st["streamed"] = st["streamed_thinking"] = False
            d = e.get("delta") or {}
            if e.get("type") == "content_block_delta" and d.get("type") == "text_delta" and d.get("text"):
                st["streamed"] = True
                yield {"type": "text", "delta": d["text"]}
            elif e.get("type") == "content_block_delta" and d.get("type") == "thinking_delta" and d.get("thinking"):
                st["streamed_thinking"] = True
                yield {"type": "thinking", "delta": d["thinking"]}
        elif t == "assistant":
            for c in (ev.get("message") or {}).get("content") or []:
                if c.get("type") == "text" and c.get("text") and not st.get("streamed"):
                    yield {"type": "text", "delta": c["text"]}  # CLI without partial messages
                elif c.get("type") == "thinking" and c.get("thinking") and not st.get("streamed_thinking"):
                    yield {"type": "thinking", "delta": c["thinking"]}
                elif c.get("type") == "tool_use":
                    yield {"type": "tool", "id": c.get("id"), "name": str(c.get("name", "")).replace("mcp__trader__", ""),
                           "input": c.get("input") or {}}
            st["streamed"] = st["streamed_thinking"] = False
        elif t == "user":
            for c in (ev.get("message") or {}).get("content") or []:
                if isinstance(c, dict) and c.get("type") == "tool_result":
                    yield {"type": "tool_result", "id": c.get("tool_use_id"), "ok": not c.get("is_error"),
                           "output": _tool_text(c.get("content"))[:4000]}
        elif t == "result":
            if ev.get("session_id"):
                yield {"type": "session", "id": ev["session_id"]}
            u = ev.get("usage") or {}
            if u or ev.get("total_cost_usd") is not None:
                mu = ev.get("modelUsage") or {}
                yield {"type": "usage", "input": int(u.get("input_tokens") or 0) + int(u.get("cache_creation_input_tokens") or 0),
                       "cached": int(u.get("cache_read_input_tokens") or 0), "output": int(u.get("output_tokens") or 0),
                       "cost_usd": float(ev.get("total_cost_usd") or 0), "model": next(iter(mu), None)}
            if ev.get("is_error") or ev.get("subtype") not in (None, "success"):
                yield {"type": "error", "message": str(ev.get("result") or ev.get("subtype") or "Claude avbröt.")}
            else:
                yield {"type": "done"}


class CodexProvider(Provider):
    id, label, binary_name, env_var = "codex", "ChatGPT", "codex", "CODEX_BIN"
    login_help = "Logga in en gång på servern som samma Windows-användare som kör bridgen: kör " \
                 "`codex login --device-auth` och följ länken med ditt ChatGPT-konto (Plus/Pro)."

    def models(self, b: Optional[str]) -> List[Dict]:
        """Codex's own model catalog (refreshed for the logged-in account), only the models it lists itself."""
        out = [{"id": "", "label": "Standard", "description": "Codex eget val"}]
        if not b:
            return out
        try:
            r = _quick([b, "debug", "models"], timeout=30)
            cat = json.loads(r.stdout)
            for m in sorted(cat.get("models", []), key=lambda m: m.get("priority", 999)):
                if m.get("visibility") == "list" and m.get("slug"):
                    out.append({"id": m["slug"], "label": m.get("display_name") or m["slug"],
                                "description": (m.get("description") or "")[:120]})
        except Exception:  # older Codex without the catalog command: free text in the app
            pass
        return out

    def _login_status(self, b: str) -> Dict:
        r = _quick([b, "login", "status"])
        text = (r.stdout + r.stderr).strip()
        ok = r.returncode == 0 and "not logged in" not in text.lower()
        return {"logged_in": ok, "detail": text.splitlines()[-1][:300] if text else None}

    def command(self, b: str, r: Run) -> List[str]:
        args = "[" + ", ".join(_toml(a) for a in [str(MCP_SCRIPT)] + (["--trading"] if r.trading else [])) + "]"
        cmd = [b, "exec", "--json", "--skip-git-repo-check", "--ignore-user-config", "--ignore-rules",
               "-s", "read-only", "-C", str(r.workdir)]
        for feat in ("shell_tool", "unified_exec", "apps", "browser_use", "computer_use", "in_app_browser"):
            cmd += ["--disable", feat]
        cmd += ["-c", 'web_search="disabled"', "-c", 'approval_policy="never"',
                "-c", "developer_instructions=" + json.dumps(r.system or system_prompt(r.trading), ensure_ascii=False)]
        if r.mcp:
            cmd += ["-c", f"mcp_servers.trader.command={_toml(_python())}",
                    "-c", f"mcp_servers.trader.args={args}",
                    "-c", f'mcp_servers.trader.env={{BRIDGE_MCP_TOKEN="{r.token}", PYTHONUTF8="1", PYTHONIOENCODING="utf-8"}}',
                    "-c", "mcp_servers.trader.startup_timeout_sec=30",
                    "-c", 'mcp_servers.trader.default_tools_approval_mode="approve"']
        if r.model:
            cmd += ["-m", r.model]
        if r.effort:
            cmd += ["-c", f'model_reasoning_effort="{r.effort}"']
        if r.resume:
            cmd += ["resume", r.resume]
        return cmd + ["-"]

    def parse(self, ev: Dict, st: Dict) -> Iterator[Dict]:
        t = ev.get("type")
        item = ev.get("item") or {}
        it = item.get("type")
        if t == "thread.started" and ev.get("thread_id"):
            yield {"type": "session", "id": ev["thread_id"]}
        elif t == "item.started" and it == "mcp_tool_call":
            yield {"type": "tool", "id": item.get("id"), "name": item.get("tool", ""),
                   "input": item.get("arguments") or {}}
        elif t == "item.completed" and it == "mcp_tool_call":
            err = item.get("error")
            res = item.get("result") or {}
            output = (err or {}).get("message") if err else _tool_text(res.get("content") if isinstance(res, dict) else res)
            yield {"type": "tool_result", "id": item.get("id"), "ok": not err and item.get("status") != "failed",
                   "output": (output or "")[:4000]}
        elif t == "item.completed" and it == "reasoning" and item.get("text"):
            yield {"type": "thinking", "delta": item["text"]}
        elif t == "item.completed" and it == "agent_message" and item.get("text"):
            yield {"type": "text", "delta": ("\n\n" if st.get("had_text") else "") + item["text"]}
            st["had_text"] = True
        elif t == "item.completed" and it == "error":
            yield {"type": "error", "message": item.get("message") or "Codex-fel."}
        elif t == "turn.failed":
            yield {"type": "error", "message": (ev.get("error") or {}).get("message") or "Codex avbröt."}
        elif t == "error":
            yield {"type": "error", "message": ev.get("message") or "Codex-fel."}
        elif isinstance(ev.get("rate_limits"), dict):
            yield {"type": "limits", "info": ev["rate_limits"]}
        elif t == "turn.completed":
            u = ev.get("usage") or {}
            if u:
                yield {"type": "usage", "input": int(u.get("input_tokens") or 0), "cached": int(u.get("cached_input_tokens") or 0),
                       "output": int(u.get("output_tokens") or 0), "cost_usd": 0.0, "model": None}
            if ev.get("rate_limits"):
                yield {"type": "limits", "info": ev["rate_limits"]}
            yield {"type": "done"}


PROVIDERS: Dict[str, Provider] = {"claude": ClaudeProvider(), "codex": CodexProvider()}


# ---- warm Claude processes ---------------------------------------------------
class LiveSession:
    """A Claude Code process kept running between messages of one conversation (--input-format stream-json):
    no process start, no MCP server start per message. Each message ends with a "result" event."""

    def __init__(self, cmd: List[str], workdir: Path, token: str, cleanup: List[Path], sig: tuple):
        self.sig, self.token, self.cleanup = sig, token, cleanup
        self.last = time.time()
        self.proc = subprocess.Popen(cmd, cwd=str(workdir), env=_env(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, creationflags=_flags(), encoding="utf-8",
                                     errors="replace", bufsize=1)
        self.lines: "queue.Queue[Optional[str]]" = queue.Queue()
        self.stderr: List[str] = []

        def read():
            for line in self.proc.stdout:  # type: ignore[union-attr]
                self.lines.put(line)
            self.lines.put(None)  # EOF: the process ended
        threading.Thread(target=read, daemon=True).start()
        threading.Thread(target=lambda: self.stderr.extend(self.proc.stderr), daemon=True).start()  # type: ignore[union-attr]

    def alive(self) -> bool:
        return self.proc.poll() is None

    def send(self, prompt: str) -> None:
        msg = {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": prompt}]}}
        self.proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")  # type: ignore[union-attr]
        self.proc.stdin.flush()  # type: ignore[union-attr]
        self.last = time.time()

    def close(self) -> None:
        try:
            self.proc.stdin.close()  # type: ignore[union-attr]
        except Exception:
            pass
        if self.proc.poll() is None:
            self.proc.kill()
        for f in self.cleanup:
            try:
                f.unlink()
            except OSError:
                pass


# ---- runner -----------------------------------------------------------------
class AIService:
    """Runs chat turns and hands out the short-lived tokens the MCP server uses."""

    def __init__(self, workdir: Optional[Path] = None, now: Callable[[], float] = time.time):
        self.workdir = workdir or Path(tempfile.gettempdir()) / "ill-fortune-ai"
        self.workdir.mkdir(parents=True, exist_ok=True)
        self.now = now
        self._tokens: Dict[str, Dict] = {}
        self._lock = threading.Lock()
        self._busy: set = set()
        self._status: Dict[str, Dict] = {}
        self._status_at = 0.0
        self._live: Dict[str, LiveSession] = {}
        threading.Thread(target=self._reaper, daemon=True).start()

    def _reaper(self) -> None:
        while True:
            time.sleep(30)
            self.close_idle()

    def close_idle(self, idle: float = LIVE_IDLE) -> None:
        with self._lock:
            old = [(k, s) for k, s in self._live.items() if time.time() - s.last > idle or not s.alive()]
            for k, _ in old:
                del self._live[k]
        for _, sess in old:
            sess.close()
            self.revoke(sess.token)

    # tokens ----------------------------------------------------------------
    def issue_token(self, trading: bool, ttl: float = TURN_TIMEOUT + 60) -> str:
        tok = "ai_" + secrets.token_urlsafe(32)
        with self._lock:
            now = self.now()
            for k in [k for k, v in self._tokens.items() if v["exp"] < now]:
                del self._tokens[k]
            self._tokens[tok] = {"trading": trading, "exp": now + ttl}
        return tok

    def revoke(self, tok: str) -> None:
        with self._lock:
            self._tokens.pop(tok, None)

    def token_scope(self, tok: str) -> Optional[str]:
        """None if unknown/expired, else 'ai_read' or 'ai_trade'."""
        with self._lock:
            v = self._tokens.get(tok)
        if not v or v["exp"] < self.now():
            return None
        return "ai_trade" if v["trading"] else "ai_read"

    # status ----------------------------------------------------------------
    def status(self, refresh: bool = False) -> List[Dict]:
        if refresh or not self._status or time.time() - self._status_at > 30:
            self._status = {k: p.status() for k, p in PROVIDERS.items()}
            self._status_at = time.time()
        if refresh or time.time() - getattr(self, "_models_at", 0) > 600:
            self._models = {k: p.models(p.binary()) for k, p in PROVIDERS.items()}
            self._models_at = time.time()
        return [dict(v, models=self._models.get(k, [])) for k, v in self._status.items()]

    # turns -----------------------------------------------------------------
    def busy(self, key: str) -> bool:
        return key in self._busy

    def ask(self, provider: str, prompt: str, system: str, model: Optional[str] = None, key: str = "",
            effort: Optional[str] = None) -> str:
        """One-shot question with NO tools (not even the trading MCP server). Returns the answer text;
        raises RuntimeError on failure. Used by the agents' AI filter, AI strategies and blind tests."""
        text, err = [], None
        for ev in self.run(provider, prompt, None, model, False, key=key or f"ask-{secrets.token_hex(4)}",
                           system=system, mcp=False, effort=effort):
            if ev["type"] == "text":
                text.append(ev["delta"])
            elif ev["type"] == "error":
                err = ev["message"]
        if err:
            raise RuntimeError(err)
        return "".join(text)

    usage_sink: Optional[Callable[[str, str, Optional[str], Dict], None]] = None  # (kind, provider, model, event)

    def run(self, provider: str, prompt: str, resume: Optional[str], model: Optional[str], trading: bool,
            key: str, system: str = "", mcp: bool = True, effort: Optional[str] = None,
            live: bool = False) -> Iterator[Dict]:
        """Like _run, but usage/limits events go to `usage_sink` (shown under Inställningar → Förbrukning)."""
        kind = "chat" if mcp else "agent"
        gen = self._run(provider, prompt, resume, model, trading, key, system, mcp, effort, live)
        try:
            for ev in gen:
                if ev.get("type") in ("usage", "limits"):
                    if self.usage_sink:
                        try:
                            self.usage_sink(kind, provider, ev.get("model") or model, ev)
                        except Exception:
                            pass
                    continue
                yield ev
        finally:
            gen.close()

    def _run(self, provider: str, prompt: str, resume: Optional[str], model: Optional[str], trading: bool,
             key: str, system: str = "", mcp: bool = True, effort: Optional[str] = None,
             live: bool = False) -> Iterator[Dict]:
        """Yields normalised events: session, text, tool, tool_result, error, done.
        Closing the generator (client went away) kills the CLI. `live` keeps a warm Claude process per
        conversation (falls back to a fresh process per message if that fails)."""
        if live and provider == "claude" and mcp:
            gen = self._live_turn(prompt, resume, model, trading, key, effort)
            fallback = False
            try:
                for ev in gen:
                    if ev.get("type") == "_fallback":
                        fallback = True
                        break
                    yield ev
            finally:
                gen.close()  # releases the conversation's busy flag right away
            if not fallback:
                return
        p = PROVIDERS.get(provider)
        if not p:
            yield {"type": "error", "message": f"Okänd AI-leverantör: {provider}"}
            return
        b = p.binary()
        if not b:
            yield {"type": "error", "message": f"{p.label}: {p.binary_name} är inte installerat på servern."}
            return
        with self._lock:
            if key in self._busy:
                yield {"type": "error", "message": "Samtalet svarar redan – vänta tills det är klart."}
                return
            self._busy.add(key)
        token = self.issue_token(trading)
        r = Run(prompt=prompt, resume=resume, model=model or None, trading=trading and mcp, token=token,
                workdir=self.workdir, system=system, mcp=mcp, effort=effort)
        proc = None
        try:
            cmd = p.command(b, r)
            proc = subprocess.Popen(cmd, cwd=str(self.workdir), env=_env(), stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=_flags(),
                                    encoding="utf-8", errors="replace", bufsize=1)
            stderr: List[str] = []
            threading.Thread(target=lambda: stderr.extend(proc.stderr), daemon=True).start()  # type: ignore[union-attr]
            killer = threading.Timer(TURN_TIMEOUT, proc.kill)
            killer.start()
            try:
                proc.stdin.write(prompt)  # type: ignore[union-attr]
                proc.stdin.close()  # type: ignore[union-attr]
                st: Dict = {}
                finished = False
                for line in proc.stdout:  # type: ignore[union-attr]
                    line = line.strip()
                    if not line.startswith("{"):
                        continue
                    try:
                        ev = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    for out in p.parse(ev, st):
                        finished = finished or out["type"] in ("done", "error")
                        yield out
                rc = proc.wait(timeout=10)
            finally:
                killer.cancel()
            if not finished:
                tail = "".join(stderr).strip()[-600:]
                msg = f"{p.label} avslutades utan svar (kod {rc})." + (f" {tail}" if tail else "")
                yield {"type": "error", "message": msg}
        except Exception as e:  # spawn failures etc.
            yield {"type": "error", "message": f"{p.label}: {e}"}
        finally:
            if proc and proc.poll() is None:
                proc.kill()
            self.revoke(token)
            for f in r.cleanup:
                try:
                    f.unlink()
                except OSError:
                    pass
            with self._lock:
                self._busy.discard(key)

    def warm(self, key: str, resume: Optional[str], model: Optional[str], trading: bool, effort: Optional[str]) -> bool:
        """Start a conversation's warm Claude process ahead of its first message (e.g. when a voice call opens),
        so the first answer doesn't pay for the process start-up."""
        p = PROVIDERS["claude"]
        b = p.binary()
        sig = (model or None, bool(trading), effort)
        with self._lock:
            sess = self._live.get(key)
            if not b or key in self._busy or (sess and sess.sig == sig and sess.alive()):
                return bool(sess)
        token = self.issue_token(trading, ttl=LIVE_IDLE + TURN_TIMEOUT)
        r = Run(prompt="", resume=resume, model=model or None, trading=trading, token=token, workdir=self.workdir,
                effort=effort)
        try:
            sess = LiveSession(p.command(b, r) + ["--input-format", "stream-json"], self.workdir, token, r.cleanup, sig)
        except Exception:
            self.revoke(token)
            return False
        with self._lock:
            old = self._live.get(key)
            if old and key not in self._busy:
                old.close()
                self.revoke(old.token)
            self._live[key] = sess
        return True

    def _live_turn(self, prompt: str, resume: Optional[str], model: Optional[str], trading: bool, key: str,
                   effort: Optional[str]) -> Iterator[Dict]:
        """One message through a warm Claude process. Yields {"type": "_fallback"} (nothing else) if the
        process can't be used, so the caller starts a normal one-off process instead."""
        p = PROVIDERS["claude"]
        b = p.binary()
        if not b:
            yield {"type": "_fallback"}
            return
        sig = (model or None, bool(trading), effort)
        with self._lock:
            if key in self._busy:
                yield {"type": "error", "message": "Samtalet svarar redan – vänta tills det är klart."}
                return
            self._busy.add(key)
            sess = self._live.get(key)
            stale = sess if sess and (sess.sig != sig or not sess.alive()) else None
            if stale:
                del self._live[key]
                sess = None
        try:
            if stale:
                stale.close()
                self.revoke(stale.token)
            fresh = sess is None
            if fresh:
                token = self.issue_token(trading, ttl=LIVE_IDLE + TURN_TIMEOUT)
                r = Run(prompt="", resume=resume, model=model or None, trading=trading, token=token,
                        workdir=self.workdir, effort=effort)
                try:
                    cmd = p.command(b, r) + ["--input-format", "stream-json"]
                    sess = LiveSession(cmd, self.workdir, token, r.cleanup, sig)
                except Exception:
                    self.revoke(token)
                    yield {"type": "_fallback"}
                    return
                with self._lock:
                    self._live[key] = sess
            with self._lock:  # keep the MCP token valid while the session lives
                if sess.token in self._tokens:
                    self._tokens[sess.token]["exp"] = self.now() + LIVE_IDLE + TURN_TIMEOUT
            sess.send(prompt)
            st: Dict = {}
            got = False
            deadline = time.time() + (FIRST_EVENT if fresh else TURN_TIMEOUT)
            while True:
                try:
                    line = sess.lines.get(timeout=max(0.05, deadline - time.time()))
                except queue.Empty:
                    line = None
                    sess.proc.kill()
                if line is not None and fresh and not got:
                    deadline = time.time() + TURN_TIMEOUT  # it talks: normal turn timeout from here
                if line is None:  # process ended (or timed out) mid-turn
                    with self._lock:
                        self._live.pop(key, None)
                    sess.close()
                    self.revoke(sess.token)
                    if not got:
                        yield {"type": "_fallback"}
                    else:
                        tail = "".join(sess.stderr).strip()[-400:]
                        yield {"type": "error", "message": "Claude avslutades mitt i svaret." + (f" {tail}" if tail else "")}
                    return
                line = line.strip()
                if not line.startswith("{"):
                    continue
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if ev.get("type") == "user" and not any(
                        isinstance(c, dict) and c.get("type") == "tool_result"
                        for c in (ev.get("message") or {}).get("content") or []):
                    continue  # echoed user message
                for out in p.parse(ev, st):
                    got = True
                    yield out
                    if out["type"] in ("done", "error"):
                        sess.last = time.time()
                        return
        finally:
            with self._lock:
                self._busy.discard(key)
